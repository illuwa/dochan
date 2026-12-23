"""
tests/test_hwp_crypto.py — HWP 레거시 DES 열기 암호 (EncryptVersion 0)

키 유도 벡터, 스트림 화이트리스트, 푸터/CRC 계약, OLE 프록시(가짜 Ole 단위),
예산, 리더 통합(공개 코퍼스 조건부)을 다룬다. 공개 표본은
`corpus/hwp-public/hwp/password-12345.hwp` 하나뿐이라 코퍼스 기반 단정은
DOCHAN_CORPUS 환경일 때만 실행된다.
"""
import binascii
import io
import os
import struct
import types
import zlib
from pathlib import Path

import pytest

from dochan import Dochan
from dochan.constants import HWPTAG_BEGIN
from dochan.hwp import crypto
from dochan.hwp.crypto import (
    CORRUPT_STREAM,
    DES_BUDGET_EXCEEDED,
    HWP5CryptoError,
    WRONG_PASSWORD,
    LegacyDesOle,
    decrypt_legacy_des,
    footer_crc_matches,
    is_password_stream,
    legacy_des_key,
    open_legacy_des,
    split_footer,
)
from dochan.utils import des as des_module
from dochan.utils.bounded_io import ByteBudget
from dochan.utils.des import des_ecb_encrypt

KEY = legacy_des_key("12345")
PLAIN = bytes(range(16))


def _footer(plain: bytes, crc=None) -> bytes:
    if crc is None:
        crc = binascii.crc32(plain) & 0xFFFFFFFF
    return struct.pack(">I", crypto.FOOTER_MAGIC) + struct.pack("<I", crc)


def _encrypted_docinfo(key=KEY, tag=HWPTAG_BEGIN):
    """(암호화된 DocInfo 스트림, 평문). 레코드 0 = BEGIN 태그인 최소 형태."""
    plain = struct.pack("<II", tag, 24) + bytes(24)
    return des_ecb_encrypt(key, plain) + _footer(plain), plain


# ---------------------------------------------------------------------------
# 키 유도
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("password,expected", [
    ("12345", "c434b200063000d0"),
    ("helloworld", "a6de7c7ada5cf662"),
    ("", "0000000000000000"),
])
def test_legacy_des_key_vectors(password, expected):
    assert legacy_des_key(password).hex() == expected


# ---------------------------------------------------------------------------
# 스트림 화이트리스트
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,expected", [
    ("DocInfo", True),
    ("BodyText/Section0", True),
    ("BodyText/Section12", True),
    ("ViewText/Section3", True),
    ("BinData/BIN0001.png", True),
    ("Scripts/DefaultJScript", True),
    (["BodyText", "Section1"], True),
    ("FileHeader", False),
    ("PrvText", False),
    ("DocOptions/_LinkDoc", False),
    ("HwpSummaryInformation", False),
    ("DocHistory/VersionLog", False),
])
def test_password_stream_whitelist(name, expected):
    assert is_password_stream(name) is expected


# ---------------------------------------------------------------------------
# 푸터 / CRC / 복호화
# ---------------------------------------------------------------------------

def test_split_footer_and_crc():
    payload = des_ecb_encrypt(KEY, PLAIN)
    raw = payload + _footer(PLAIN)
    body, footer = split_footer(raw)
    assert body == payload
    assert footer_crc_matches(PLAIN, footer)
    assert not footer_crc_matches(PLAIN, _footer(PLAIN, crc=0xDEADBEEF))


@pytest.mark.parametrize("raw", [b"", bytes(8), bytes(12), bytes(20)])
def test_split_footer_without_magic(raw):
    body, footer = split_footer(raw)
    assert (body, footer) == (raw, None)


def test_split_footer_requires_block_alignment():
    # 끝 8바이트에 매직이 있어도 (len-8) 이 8의 배수가 아니면 푸터가 아니다.
    raw = bytes(4) + struct.pack(">I", crypto.FOOTER_MAGIC) + bytes(4)
    assert split_footer(raw) == (raw, None)


def test_decrypt_legacy_des_footer_states():
    payload = des_ecb_encrypt(KEY, PLAIN)
    assert decrypt_legacy_des(payload, KEY) == (PLAIN, None)
    assert decrypt_legacy_des(payload + _footer(PLAIN), KEY) == (PLAIN, True)
    assert decrypt_legacy_des(payload + _footer(PLAIN, crc=0), KEY) == (PLAIN, False)
    with pytest.raises(ValueError):
        decrypt_legacy_des(bytes(12), KEY)


# ---------------------------------------------------------------------------
# OLE 프록시 (가짜 Ole 단위)
# ---------------------------------------------------------------------------

class FakeOle:
    def __init__(self, streams):
        self.streams = dict(streams)
        self.reads = []

    def exists(self, name):
        return name in self.streams

    def openstream(self, name):
        self.reads.append(name)
        return io.BytesIO(self.streams[name])

    def get_size(self, name):
        return len(self.streams[name])

    def listdir(self, streams=True, storages=False):
        return [name.split("/") for name in self.streams]

    def get_type(self, name):
        return 2

    def close(self):
        pass


def _header(is_compressed=False):
    return types.SimpleNamespace(is_compressed=is_compressed)


def test_proxy_validate_accepts_correct_password():
    docinfo, _ = _encrypted_docinfo()
    proxy = LegacyDesOle(FakeOle({"DocInfo": docinfo}), KEY)
    proxy.validate(_header())  # raised 되지 않아야 함


def test_proxy_validate_rejects_wrong_password():
    docinfo, _ = _encrypted_docinfo()
    proxy = LegacyDesOle(FakeOle({"DocInfo": docinfo}), legacy_des_key("99999"))
    with pytest.raises(HWP5CryptoError) as excinfo:
        proxy.validate(_header())
    assert str(excinfo.value) == WRONG_PASSWORD


def test_proxy_validate_rejects_foreign_tag():
    # CRC 는 맞지만 첫 레코드 태그가 BEGIN 이 아니면 오답으로 확정.
    docinfo, _ = _encrypted_docinfo(tag=HWPTAG_BEGIN + 1)
    proxy = LegacyDesOle(FakeOle({"DocInfo": docinfo}), KEY)
    with pytest.raises(HWP5CryptoError) as excinfo:
        proxy.validate(_header())
    assert str(excinfo.value) == WRONG_PASSWORD


def test_proxy_validate_inflates_compressed_docinfo(monkeypatch):
    content = struct.pack("<II", HWPTAG_BEGIN, 8) + b"payload"
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    deflated = compressor.compress(content) + compressor.flush()
    plain = deflated + struct.pack("<II", binascii.crc32(content) & 0xFFFFFFFF,
                                   len(content))
    plain += bytes((-len(plain)) % 8)
    docinfo = des_ecb_encrypt(KEY, plain) + _footer(plain)
    proxy = LegacyDesOle(FakeOle({"DocInfo": docinfo}), KEY)
    proxy.validate(_header(is_compressed=True))


def test_proxy_validate_compressed_garbage_is_wrong_password():
    plain = bytes(32)  # 정렬이지만 inflate 실패 — CRC 는 푸터로 통과
    docinfo = des_ecb_encrypt(KEY, plain) + _footer(plain)
    proxy = LegacyDesOle(FakeOle({"DocInfo": docinfo}), KEY)
    with pytest.raises(HWP5CryptoError) as excinfo:
        proxy.validate(_header(is_compressed=True))
    assert str(excinfo.value) == WRONG_PASSWORD


def test_proxy_validate_inflate_limit_is_budget_error(monkeypatch):
    content = b"x" * 200
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    deflated = compressor.compress(content) + compressor.flush()
    plain = deflated + struct.pack("<II", binascii.crc32(content) & 0xFFFFFFFF,
                                   len(content))
    plain += bytes((-len(plain)) % 8)
    docinfo = des_ecb_encrypt(KEY, plain) + _footer(plain)
    monkeypatch.setattr(crypto, "MAX_DECOMPRESSED_SIZE", 64)
    proxy = LegacyDesOle(FakeOle({"DocInfo": docinfo}), KEY)
    with pytest.raises(HWP5CryptoError) as excinfo:
        proxy.validate(_header(is_compressed=True))
    assert str(excinfo.value) == DES_BUDGET_EXCEEDED


def test_proxy_materialize_errors_and_cache():
    docinfo, plain = _encrypted_docinfo()
    ole = FakeOle({"DocInfo": docinfo})
    proxy = LegacyDesOle(ole, KEY)
    assert proxy._materialize("DocInfo") == plain
    assert proxy._materialize("DocInfo") == plain
    assert ole.reads.count("DocInfo") == 1  # 이름별 캐시

    broken = FakeOle({"DocInfo": docinfo[:-4] + bytes(4)})  # 푸터 CRC 손상
    with pytest.raises(HWP5CryptoError) as excinfo:
        LegacyDesOle(broken, KEY)._materialize("DocInfo")
    assert str(excinfo.value) == CORRUPT_STREAM

    unaligned = FakeOle({"DocInfo": bytes(12)})  # 블록 정렬 아님
    with pytest.raises(HWP5CryptoError) as excinfo:
        LegacyDesOle(unaligned, KEY)._materialize("DocInfo")
    assert str(excinfo.value) == CORRUPT_STREAM


@pytest.mark.parametrize("limit", [16, 24])
def test_proxy_budget_exceeded(limit):
    docinfo, _ = _encrypted_docinfo()
    proxy = LegacyDesOle(FakeOle({"DocInfo": docinfo}), KEY,
                         budget=ByteBudget(limit))
    with pytest.raises(HWP5CryptoError) as excinfo:
        proxy._materialize("DocInfo")
    assert str(excinfo.value) == DES_BUDGET_EXCEEDED


def test_proxy_get_size_and_passthrough():
    docinfo, plain = _encrypted_docinfo()
    header_bytes = b"H" * 256
    ole = FakeOle({"DocInfo": docinfo, "FileHeader": header_bytes})
    proxy = LegacyDesOle(ole, KEY)
    assert proxy.get_size("DocInfo") == len(docinfo) - 8  # 푸터만큼 차감
    assert proxy.get_size("FileHeader") == len(header_bytes)  # 통과
    stream = proxy.openstream("FileHeader")
    assert not isinstance(stream, crypto._DecryptStream)
    assert stream.read() == header_bytes
    decrypted = proxy.openstream("DocInfo")
    assert isinstance(decrypted, crypto._DecryptStream)
    assert decrypted.read() == plain
    assert decrypted.read() == b""  # 소진
    partial = proxy.openstream("DocInfo")
    assert partial.read(4) == plain[:4]
    assert partial.read() == plain[4:]
    assert ole.reads.count("DocInfo") == 2  # 세 번째는 캐시


def test_open_legacy_des_tries_candidates_in_order():
    docinfo, _ = _encrypted_docinfo()
    ole = FakeOle({"DocInfo": docinfo})
    proxy = open_legacy_des(ole, ("99999", "12345"), _header())
    assert proxy._key == KEY


def test_open_legacy_des_all_candidates_fail():
    docinfo, _ = _encrypted_docinfo()
    ole = FakeOle({"DocInfo": docinfo})
    with pytest.raises(HWP5CryptoError) as excinfo:
        open_legacy_des(ole, ("99999", "88888"), _header())
    assert str(excinfo.value) == WRONG_PASSWORD


def test_open_legacy_des_shares_budget_across_candidates():
    docinfo, _ = _encrypted_docinfo()
    ole = FakeOle({"DocInfo": docinfo})
    with pytest.raises(HWP5CryptoError) as excinfo:
        open_legacy_des(ole, ("99999", "12345"), _header(), budget=ByteBudget(16))
    assert str(excinfo.value) == DES_BUDGET_EXCEEDED


# ---------------------------------------------------------------------------
# 리더 통합 (공개 코퍼스 조건부)
# ---------------------------------------------------------------------------

def _encrypted_corpus_path():
    root = os.environ.get("DOCHAN_CORPUS")
    if not root:
        pytest.skip("DOCHAN_CORPUS is unset")
    path = Path(root) / "hwp-public" / "hwp" / "password-12345.hwp"
    if not path.exists():
        pytest.skip("public encrypted HWP is unavailable")
    return path


def test_public_encrypted_hwp_parses_with_password():
    doc = Dochan(str(_encrypted_corpus_path()), password="12345").doc
    assert not [error for error in doc.errors if error.startswith("ERR:")]
    assert len(doc.sections) == 1
    paragraphs = doc.find_all("paragraph")
    assert [paragraph.text for paragraph in paragraphs] == ["암호로 보호되는 파일"]
    images = doc.find_all("image")
    assert len(images) == 1
    assert images[0].filename == "BIN0001.png"
    assert images[0].image_data.startswith(b"\x89PNG")
    assert len(images[0].image_data) == 496


def test_public_encrypted_hwp_wrong_password_is_fatal():
    for password in (None, "99999"):
        reader = Dochan(str(_encrypted_corpus_path()), password=password)
        assert any(error == WRONG_PASSWORD for error in reader.doc.errors)
        assert not reader.doc.sections
        assert reader.to_plain_text() == ""


def test_public_encrypted_hwp_without_accelerator(monkeypatch):
    monkeypatch.setattr(des_module, "_cdes", None)
    doc = Dochan(str(_encrypted_corpus_path()), password="12345").doc
    assert not [error for error in doc.errors if error.startswith("ERR:")]
    assert len(doc.sections) == 1
    assert [p.text for p in doc.find_all("paragraph")] == ["암호로 보호되는 파일"]
