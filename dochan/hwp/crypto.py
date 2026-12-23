"""
hwp/crypto.py — HWP 열기 암호 (EncryptVersion 0, 레거시 DES)

한컴 공개 명세에 없는 방식이다. 공개 표본 `password-12345.hwp` 의 바이트
관찰과 ieumoffice 참조 구현(PR #987)으로 다음을 확정했다:

- 키 유도: 비밀번호를 UTF-16LE 바이트로 펴서 7바이트 rolling XOR 레지스터에
  한 바이트씩 XOR·왼쪽 1비트 회전으로 섞고, 섞인 56비트를 MSB-first로
  8바이트 DES 키로 다시 pack한다(패리티 비트는 0).
- 스트림 레이아웃: [DES-ECB 암호문][선택적 푸터 8바이트]. 푸터는
  `38 a4 ce 59`(BE) 매직 + crc32(평문) 리틀엔디다. 읽을 때 CRC 검사로
  오답 암호를 확정한다(참조 구현은 읽기 시 검사하지 않는다).
- 압축 스트림의 평문은 [raw DEFLATE][crc32/ISIZE 8바이트 꼬리] 후 DES 블록
  경계까지 0x00 패딩한다(safe_decompress 의 꼬리 규칙 참조).
- 암호화 스트림(관찰): DocInfo, BodyText/Section*, ViewText/Section*,
  BinData/*, Scripts/*. FileHeader, DocOptions/_LinkDoc, PrvText,
  HwpSummaryInformation 는 평문이다. 명세 표 2 는 DocHistory/VersionLog 도
  압축·암호화 표로 적지만 dochan 은 두 스트림을 읽지 않고, Scripts 는 표에
  없는데 표본에서 암호화됐다 — 관측(표본)을 따르되 모순은 기록에 남긴다.

EncryptVersion 4(한컴 7.0 이후, AES-128-CFB1)와 1~3 은 공개 표본이 없어
지원하지 않는다 — reader 가 기존 ERR 로 거부한다.
"""

import binascii
import io
import re
import struct
import zlib
from typing import Optional, Tuple

from ..constants import HWPTAG_BEGIN
from ..utils.bounded_io import (
    MAX_OLE_DOCUMENT_SIZE,
    MAX_OLE_STREAM_SIZE,
    ByteBudget,
    read_bounded,
)
from ..utils.des import des_ecb_decrypt
from ..utils.safe_decompress import MAX_DECOMPRESSED_SIZE, safe_zlib_decompress

# 푸터 매직 — 암호문 끝 8바이트의 첫 4비트(BE).
FOOTER_MAGIC = 0x38A4CE59

# DES 복호화 작업량 상한. 스트림별·문서별 예산(bounded_io)과 같은 값이라
# 정상 문서는 절대 막히지 않고, 조기 검증 포함 총 작업량을 한 곳에서 자른다.
MAX_DES_BYTES = MAX_OLE_DOCUMENT_SIZE

WRONG_PASSWORD = 'ERR: 암호화된 HWP 문서 — 열기 암호가 맞지 않음'
CORRUPT_STREAM = 'ERR: 암호화된 HWP 문서 — 손상된 암호화 스트림'
DES_BUDGET_EXCEEDED = 'ERR: 암호화된 HWP 문서 — DES 복호화 작업량 상한 초과'


class HWP5CryptoError(ValueError):
    """HWP 열기 암호 실패 — 문체는 hwpx/crypto.py 의 HWPXCryptoError 와 같다."""


_PASSWORD_STREAM = re.compile(
    r"^/?(?:DocInfo$|BodyText/Section\d+$|ViewText/Section\d+$|BinData/|Scripts/)",
    re.IGNORECASE,
)


def legacy_des_key(password: str) -> bytes:
    """비밀번호 → 8바이트 DES 키 (UTF-16LE → rolling XOR → 56비트 pack)."""
    rolling = bytearray(7)
    source = bytearray()
    for char in password:
        unit = ord(char)
        source.append(unit & 0xFF)
        source.append((unit >> 8) & 0xFF)
    for index, byte in enumerate(source):
        slot = index % 7
        value = rolling[slot] ^ byte
        rolling[slot] = ((value << 1) | (value >> 7)) & 0xFF
    key = bytearray(8)
    for bit in range(56):
        src = rolling[bit // 8]
        key[bit // 7] |= ((src >> (7 - (bit % 8))) & 1) << (7 - (bit % 7))
    return bytes(key)


def is_password_stream(name) -> bool:
    """열기 암호로 보호되는 스트림 이름인지 (list 경로도 허용)."""
    if isinstance(name, (list, tuple)):
        name = '/'.join(name)
    return bool(_PASSWORD_STREAM.match(str(name)))


def split_footer(raw: bytes) -> Tuple[bytes, Optional[bytes]]:
    """(DES 암호문, 푸터|None). 푸터는 끝 8바이트 — 매직+_CRC32(평문)."""
    if (len(raw) >= 8 and len(raw) - 8 > 0 and (len(raw) - 8) % 8 == 0
            and struct.unpack('>I', raw[-8:-4])[0] == FOOTER_MAGIC):
        return raw[:-8], raw[-8:]
    return raw, None


def footer_crc_matches(plain: bytes, footer: bytes) -> bool:
    """푸터 끝 4바이트(리틀엔디)가 평문의 crc32 와 같은지."""
    return struct.unpack('<I', footer[4:])[0] == binascii.crc32(plain) & 0xFFFFFFFF


def decrypt_legacy_des(raw: bytes, key: bytes) -> Tuple[bytes, Optional[bool]]:
    """푸터 제거 + DES-ECB 복호화. (평문, crc_ok) — 푸터 없으면 crc_ok None."""
    payload, footer = split_footer(raw)
    plain = des_ecb_decrypt(key, payload)
    if footer is None:
        return plain, None
    return plain, footer_crc_matches(plain, footer)


def _cache_key(name) -> str:
    if isinstance(name, (list, tuple)):
        return '/'.join(name)
    return str(name)


class _DecryptStream(io.RawIOBase):
    """복호화 평문을 잘라 주는 스트림. 첫 read 에서 전체를 복호화해 캐시한다."""

    def __init__(self, proxy: 'LegacyDesOle', name) -> None:
        super().__init__()
        self._proxy = proxy
        self._name = name
        self._data = None
        self._position = 0

    def readable(self):
        return True

    def read(self, size=-1):
        if self._data is None:
            self._data = self._proxy._materialize(self._name)
        data = self._data
        if size is None or size < 0:
            chunk = data[self._position:]
            self._position = len(data)
        else:
            chunk = data[self._position:self._position + size]
            self._position += len(chunk)
        return chunk


class LegacyDesOle:
    """OLE 프록시 — 암호화 스트림을 읽는 시점에 레거시 DES 로 복호화한다.

    하위 파서(DocInfo·Section·BinData·Charts)가 수정되지 않도록 OleFileIO 와
    동일한 읽기 API 를 노출한다. 화이트리스트 밖의 스트림은 그대로 통과시키고,
    복호화한 스트림은 이름별로 한 번만 복호화해 캐시에 둔다(조기 검증이 이미
    읽은 DocInfo 를 다시 복호화하지 않는다).
    """

    def __init__(self, ole, key: bytes, budget: Optional[ByteBudget] = None) -> None:
        self._ole = ole
        self._key = key
        self._budget = budget if budget is not None else ByteBudget(MAX_DES_BYTES)
        self._cache = {}

    @property
    def recovery_issues(self):
        return self._ole.recovery_issues

    @property
    def parsing_issues(self):
        return self._ole.parsing_issues

    def exists(self, path):
        return self._ole.exists(path)

    def get_type(self, path):
        return self._ole.get_type(path)

    def listdir(self, streams=True, storages=False):
        return self._ole.listdir(streams=streams, storages=storages)

    def close(self):
        self._ole.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._ole.close()
        return False

    def get_size(self, path):
        """선언 크기 — 암호화 스트림은 푸터(8바이트)를 뺀 복호화 후 크기."""
        size = self._ole.get_size(path)
        if not is_password_stream(path) or size < 8:
            return size
        stream = self._ole.openstream(path)
        try:
            stream.seek(size - 8)
            tail = stream.read(8)
        finally:
            stream.close()
        if len(tail) == 8 and struct.unpack('>I', tail[:4])[0] == FOOTER_MAGIC:
            return size - 8
        return size

    def openstream(self, path):
        if is_password_stream(path):
            return _DecryptStream(self, path)
        return self._ole.openstream(path)

    def _materialize(self, name, crc_message=CORRUPT_STREAM):
        key = _cache_key(name)
        if key in self._cache:
            return self._cache[key]
        declared = None
        get_size = getattr(self._ole, 'get_size', None)
        if callable(get_size):
            try:
                declared = get_size(name)
            except (AttributeError, KeyError, OSError, TypeError):
                declared = None
        if declared is not None and declared > self._budget.remaining + 8:
            raise HWP5CryptoError(DES_BUDGET_EXCEEDED)
        raw = read_bounded(self._ole.openstream(name), MAX_OLE_STREAM_SIZE,
                           label=key)
        try:
            plain, crc_ok = decrypt_legacy_des(raw, self._key)
        except ValueError:
            # 블록 정렬이 아닌 스트림 — 오답 또는 손상 (판별 불가).
            raise HWP5CryptoError(crc_message) from None
        if crc_ok is False:
            raise HWP5CryptoError(crc_message)
        if len(plain) > self._budget.remaining:
            raise HWP5CryptoError(DES_BUDGET_EXCEEDED)
        self._budget.consume(len(plain), key)
        self._cache[key] = plain
        return plain

    def validate(self, file_header) -> None:
        """DocInfo 복호화+해제로 열기 암호를 조기 검증한다.

        CRC 가 맞지 않거나 (압축 문서면) 해제가 실패하거나 첫 레코드가
        HWPTAG_BEGIN 이 아니면 오답으로 확정한다 — 판정은 ieumoffice 참조
        구현과 같다. 실패는 HWP5CryptoError(오답 메시지)로 raised 된다.
        """
        plain = self._materialize('DocInfo', crc_message=WRONG_PASSWORD)
        if getattr(file_header, 'is_compressed', False):
            try:
                plain = safe_zlib_decompress(plain, max_size=MAX_DECOMPRESSED_SIZE)
            except (ValueError, zlib.error) as exc:
                if 'exceeds limit' in str(exc):
                    raise HWP5CryptoError(DES_BUDGET_EXCEEDED) from None
                raise HWP5CryptoError(WRONG_PASSWORD) from None
        if len(plain) < 4:
            raise HWP5CryptoError(WRONG_PASSWORD)
        tag = struct.unpack_from('<I', plain, 0)[0] & 0x3FF
        if tag != HWPTAG_BEGIN:
            raise HWP5CryptoError(WRONG_PASSWORD)


def open_legacy_des(ole, passwords, file_header, *, budget=None) -> LegacyDesOle:
    """후보 암호별로 DocInfo 를 조기 검증하고 첫 성공 암호의 프록시를 돌려준다.

    모두 실패하면 HWP5CryptoError(오답)를 raise 한다. 예산은 후보가 공유한다
    — 실패한 시도도 DES 작업량은 실제 소모되기 때문이다.
    """
    des_budget = budget if budget is not None else ByteBudget(MAX_DES_BYTES)
    last_error = None
    for password in passwords:
        proxy = LegacyDesOle(ole, legacy_des_key(password), des_budget)
        try:
            proxy.validate(file_header)
            return proxy
        except HWP5CryptoError as exc:
            last_error = exc
    raise last_error
