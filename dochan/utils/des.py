"""FIPS-46 순수 DES 블록 연산과 ECB (HWP 레거시 열기 암호 전용).

순열·치환 상자 표는 FIPS-46 명세의 데이터다. AES 표 구현과 같이
표 참조 기반이므로 상수 시간 실행을 보장하지 않는다. HWP
EncryptVersion 0(레거시 DES) 스트림 복호화 외에는 쓰지 않는다 —
일반 목적 암호화 라이브러리가 아니다.

네이티브 가속기(`_cdes`)가 있으면 ECB 전체를 한 번에 위임하고,
없으면 아래 표 참조 구현으로 동일한 결과를 내는 미러다.
"""
import os
from typing import List

_IP = (58, 50, 42, 34, 26, 18, 10, 2, 60, 52, 44, 36, 28, 20, 12, 4,
       62, 54, 46, 38, 30, 22, 14, 6, 64, 56, 48, 40, 32, 24, 16, 8,
       57, 49, 41, 33, 25, 17, 9, 1, 59, 51, 43, 35, 27, 19, 11, 3,
       61, 53, 45, 37, 29, 21, 13, 5, 63, 55, 47, 39, 31, 23, 15, 7)
_FP = (40, 8, 48, 16, 56, 24, 64, 32, 39, 7, 47, 15, 55, 23, 63, 31,
       38, 6, 46, 14, 54, 22, 62, 30, 37, 5, 45, 13, 53, 21, 61, 29,
       36, 4, 44, 12, 52, 20, 60, 28, 35, 3, 43, 11, 51, 19, 59, 27,
       34, 2, 42, 10, 50, 18, 58, 26, 33, 1, 41, 9, 49, 17, 57, 25)
_E = (32, 1, 2, 3, 4, 5, 4, 5, 6, 7, 8, 9, 8, 9, 10, 11,
      12, 13, 12, 13, 14, 15, 16, 17, 16, 17, 18, 19, 20, 21, 20, 21,
      22, 23, 24, 25, 24, 25, 26, 27, 28, 29, 28, 29, 30, 31, 32, 1)
_P = (16, 7, 20, 21, 29, 12, 28, 17, 1, 15, 23, 26, 5, 18, 31, 10,
      2, 8, 24, 14, 32, 27, 3, 9, 19, 13, 30, 6, 22, 11, 4, 25)
_PC1 = (57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18, 10, 2,
        59, 51, 43, 35, 27, 19, 11, 3, 60, 52, 44, 36, 63, 55, 47, 39,
        31, 23, 15, 7, 62, 54, 46, 38, 30, 22, 14, 6, 61, 53, 45, 37,
        29, 21, 13, 5, 28, 20, 12, 4)
_PC2 = (14, 17, 11, 24, 1, 5, 3, 28, 15, 6, 21, 10, 23, 19, 12, 4,
        26, 8, 16, 7, 27, 20, 13, 2, 41, 52, 31, 37, 47, 55, 30, 40,
        51, 45, 33, 48, 44, 49, 39, 56, 34, 53, 46, 42, 50, 36, 29, 32)
_SHIFTS = (1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1)

# S-box는 행 00·01·10·11 순서 (FIPS-46 §5.2). 입력 6비트에서
# 행 = (첫 비트, 끝 비트), 열 = 가운데 4비트.
_SBOXES = (
    ((14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7),
     (0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8),
     (4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0),
     (15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13)),
    ((15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10),
     (3, 13, 4, 7, 15, 2, 8, 14, 12, 0, 1, 10, 6, 9, 11, 5),
     (0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15),
     (13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9)),
    ((10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8),
     (13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1),
     (13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7),
     (1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12)),
    ((7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15),
     (13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9),
     (10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4),
     (3, 15, 0, 6, 10, 1, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14)),
    ((2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9),
     (14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6),
     (4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14),
     (11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3)),
    ((12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11),
     (10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8),
     (9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6),
     (4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13)),
    ((4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1),
     (13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6),
     (1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2),
     (6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12)),
    ((13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7),
     (1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2),
     (7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8),
     (2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11)),
)


def _bytes_to_bits(data: bytes) -> List[int]:
    bits = []
    for byte in data:
        for shift in (7, 6, 5, 4, 3, 2, 1, 0):
            bits.append((byte >> shift) & 1)
    return bits


def _bits_to_bytes(bits: List[int]) -> bytes:
    return bytes(sum(bit << (7 - position) for position, bit in enumerate(bits[8 * i:8 * i + 8]))
                 for i in range(len(bits) // 8))


def _permute(bits: List[int], table) -> List[int]:
    return [bits[source - 1] for source in table]


def des_key_schedule(key: bytes) -> List[List[int]]:
    """64비트 키 → 16개의 48비트 라운드 키 (패리티 비트는 PC-1에서 버린다)."""
    if len(key) != 8:
        raise ValueError("DES key must be 8 bytes")
    permuted = _permute(_bytes_to_bits(key), _PC1)
    left, right = permuted[:28], permuted[28:]
    schedule = []
    for shift in _SHIFTS:
        left = left[shift:] + left[:shift]
        right = right[shift:] + right[:shift]
        schedule.append(_permute(left + right, _PC2))
    return schedule


def _sbox_output(value: List[int]) -> List[int]:
    """E 확장과 라운드 키 XOR의 48비트 → 8개의 4비트 S-box 출력."""
    bits = []
    for index in range(8):
        group = value[6 * index:6 * index + 6]
        row = (group[0] << 1) | group[5]
        column = (group[1] << 3) | (group[2] << 2) | (group[3] << 1) | group[4]
        nibble = _SBOXES[index][row][column]
        bits.extend(((nibble >> 3) & 1, (nibble >> 2) & 1,
                     (nibble >> 1) & 1, nibble & 1))
    return bits


def _encrypt_block(block: bytes, schedule: List[List[int]]) -> bytes:
    if len(block) != 8:
        raise ValueError("DES block must be 8 bytes")
    bits = _permute(_bytes_to_bits(block), _IP)
    left, right = bits[:32], bits[32:]
    for round_key in schedule:
        expanded = _permute(right, _E)
        mixed = [a ^ b for a, b in zip(expanded, round_key)]
        permuted = _permute(_sbox_output(mixed), _P)
        left, right = right, [a ^ b for a, b in zip(left, permuted)]
    return _bits_to_bytes(_permute(right + left, _FP))


def _decrypt_block(block: bytes, schedule: List[List[int]]) -> bytes:
    if len(block) != 8:
        raise ValueError("DES block must be 8 bytes")
    bits = _permute(_bytes_to_bits(block), _IP)
    left, right = bits[:32], bits[32:]
    for round_key in reversed(schedule):
        expanded = _permute(right, _E)
        mixed = [a ^ b for a, b in zip(expanded, round_key)]
        permuted = _permute(_sbox_output(mixed), _P)
        left, right = right, [a ^ b for a, b in zip(left, permuted)]
    return _bits_to_bytes(_permute(right + left, _FP))


def des_ecb_encrypt(key: bytes, data: bytes) -> bytes:
    """패딩 없는 DES-ECB 암호화. 길이는 8의 배수여야 한다."""
    if len(data) % 8:
        raise ValueError("DES-ECB data length must be a multiple of 8")
    if _cdes is not None and type(key) is bytes and type(data) is bytes:
        return _cdes.crypt(key, data, 0)
    schedule = des_key_schedule(key)
    return b"".join(_encrypt_block(data[i:i + 8], schedule)
                    for i in range(0, len(data), 8))


def des_ecb_decrypt(key: bytes, data: bytes) -> bytes:
    """패딩 없는 DES-ECB 복호화. 길이는 8의 배수여야 한다."""
    if len(data) % 8:
        raise ValueError("DES-ECB data length must be a multiple of 8")
    if _cdes is not None and type(key) is bytes and type(data) is bytes:
        return _cdes.crypt(key, data, 1)
    schedule = des_key_schedule(key)
    return b"".join(_decrypt_block(data[i:i + 8], schedule)
                    for i in range(0, len(data), 8))


# 네이티브 가속기와의 미량 대조 검증과, C 경로가 받지 않는 입력을 위해
# 순수 Python 미러를 그대로 보존한다.
_encrypt_block_python = _encrypt_block
_decrypt_block_python = _decrypt_block

_cdes = None
if os.environ.get("DOCHAN_DISABLE_ACCEL") != "1":
    try:
        from . import _cdes
    except ImportError:
        pass
DES_BACKEND = "c" if _cdes is not None else "python"


def pack_key_schedule(schedule: List[List[int]]) -> bytes:
    """48비트 라운드 키 목록 → 네이티브 가속기용 96바이트(키당 6바이트, BE)."""
    packed = bytearray()
    for key in schedule:
        value = 0
        for bit in key:
            value = (value << 1) | bit
        packed += value.to_bytes(6, "big")
    return bytes(packed)
