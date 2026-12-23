"""DES 프리미티브 — FIPS-46 벡터, 백엔드 계약, C/Python 미러 대조.

test_caes.py(AES)와 같은 패턴: 네이티브 가속기가 있으면 공개 API는 C 경로를
타고, 순수 Python 미러와 결과가 같아야 한다.
"""
import os
import random

import pytest

from dochan.utils import des

# FIPS-46 기지 답 (openssl enc -des-ecb 로도 재현된다).
VECTOR = (bytes.fromhex("133457799BBCDFF1"),
          bytes.fromhex("0123456789ABCDEF"),
          bytes.fromhex("85E813540F0AB405"))
ZERO = (bytes(8), bytes(8), bytes.fromhex("8CA64DE9C1B123A7"))


def test_backend_contract():
    assert des.DES_BACKEND in ("c", "python")
    if os.environ.get("DOCHAN_DISABLE_ACCEL") == "1":
        assert des.DES_BACKEND == "python"


@pytest.mark.parametrize("key,plain,cipher", [VECTOR, ZERO], ids=["fips", "zero"])
def test_fips_vectors(key, plain, cipher):
    assert des.des_ecb_encrypt(key, plain) == cipher
    assert des.des_ecb_decrypt(key, cipher) == plain


def test_block_differential():
    rng = random.Random(20261223)
    for _ in range(60):
        key = bytes(rng.randrange(256) for _ in range(8))
        block = bytes(rng.randrange(256) for _ in range(16))
        schedule = des.des_key_schedule(key)
        expected = b"".join(
            des._encrypt_block_python(block[i:i + 8], schedule) for i in (0, 8))
        assert des.des_ecb_encrypt(key, block) == expected
        assert des.des_ecb_decrypt(key, expected) == block
        expected_back = b"".join(
            des._decrypt_block_python(expected[i:i + 8], schedule) for i in (0, 8))
        assert des.des_ecb_decrypt(key, expected) == expected_back


def test_empty_and_multi_block_round_trip():
    key = bytes(range(8))
    assert des.des_ecb_encrypt(key, b"") == b""
    data = bytes(range(64))
    assert des.des_ecb_decrypt(key, des.des_ecb_encrypt(key, data)) == data


def test_alignment_is_rejected():
    for operation in (des.des_ecb_encrypt, des.des_ecb_decrypt):
        with pytest.raises(ValueError):
            operation(bytes(8), bytes(7))


def test_non_bytes_use_python_contract():
    key, data = bytearray(b"\x01" * 8), bytearray(16)
    schedule = des.des_key_schedule(bytes(key))
    expected = b"".join(
        des._encrypt_block_python(bytes(data)[i:i + 8], schedule) for i in (0, 8))
    assert des.des_ecb_encrypt(key, data) == expected


def test_native_crypt_matches_public_api():
    native = pytest.importorskip("dochan.utils._cdes")
    key, plain, cipher = VECTOR
    assert native.crypt(key, plain, 0) == cipher
    assert native.crypt(key, cipher, 1) == plain
    with pytest.raises(ValueError):
        native.crypt(bytes(7), plain, 0)
    with pytest.raises(ValueError):
        native.crypt(key, bytes(7), 0)


def test_native_block_uses_packed_schedule():
    native = pytest.importorskip("dochan.utils._cdes")
    key, plain, cipher = VECTOR
    packed = des.pack_key_schedule(des.des_key_schedule(key))
    assert len(packed) == 96
    assert native.block(plain, packed, 0) == cipher
    assert native.block(cipher, packed, 1) == plain
    with pytest.raises(ValueError):
        native.block(bytes(7), packed, 0)
    with pytest.raises(ValueError):
        native.block(plain, bytes(95), 0)


@pytest.mark.parametrize("error", (ImportError, RuntimeError))
def test_only_import_error_falls_back(monkeypatch, error):
    import builtins
    import importlib

    original = builtins.__import__

    def intercepted(name, globals=None, locals=None, fromlist=(), level=0):
        if fromlist == ("_cdes",):
            raise error("native loader sentinel")
        return original(name, globals, locals, fromlist, level)

    with monkeypatch.context() as patch:
        patch.delenv("DOCHAN_DISABLE_ACCEL", raising=False)
        patch.setattr(builtins, "__import__", intercepted)
        try:
            if error is ImportError:
                importlib.reload(des)
                assert des.DES_BACKEND == "python"
                assert des.des_ecb_encrypt(VECTOR[0], VECTOR[1]) == VECTOR[2]
            else:
                with pytest.raises(RuntimeError, match="native loader sentinel"):
                    importlib.reload(des)
        finally:
            patch.setattr(builtins, "__import__", original)
            importlib.reload(des)
    importlib.reload(des)
