"""tests/conftest.py — 여러 테스트 파일이 공유하는 픽스처 빌더.

dochan/utils/aes.py 는 복호화만 제공한다 (운영 코드에 필요한 게 그것뿐이라서).
배포용 문서 테스트 픽스처를 만들려면 암호화도 필요한데, 그건 테스트 전용이라
운영 코드에는 넣지 않고 여기 모아둔다.
"""
import gc
import struct
import time

from dochan.utils import aes as _aes


def msvc_rand_sequence(seed: int, count: int) -> list:
    """srand(seed) 뒤 rand() 결과 count 개.

    MS Visual C 런타임: 상태 = 상태 × 214013 + 2531011 (mod 2^32), 반환 = 상태의 16~30비트.
    """
    values, state = [], seed % 2 ** 32
    for _ in range(count):
        state = (state * 214013 + 2531011) % 2 ** 32
        values.append(state // 2 ** 16 % 2 ** 15)
    return values


def distdoc_random_array(seed: int) -> list:
    """배포용 문서 명세 2.2절의 256바이트 난수 배열 (테스트 정답지용 독립 작성).

    rand() 를 두 번씩 묶어 (값, 횟수) 로 쓴다. 한 쌍이 최소 1바이트를 채우므로 256쌍이면 충분하다.
    """
    calls = msvc_rand_sequence(seed, 512)
    array = []
    for value, count in zip(calls[0::2], calls[1::2]):
        array.extend([value % 256] * (count % 16 + 1))
        if len(array) >= 256:
            break
    return array[:256]


def _sub_bytes(state):
    for r in range(4):
        for c in range(4):
            state[r][c] = _aes.SBOX[state[r][c]]


def _shift_rows(state):
    for r in range(1, 4):
        state[r] = state[r][r:] + state[r][:r]


def _mix_columns(state):
    for c in range(4):
        a = [state[r][c] for r in range(4)]
        state[0][c] = _aes._gmul(a[0], 2) ^ _aes._gmul(a[1], 3) ^ a[2] ^ a[3]
        state[1][c] = a[0] ^ _aes._gmul(a[1], 2) ^ _aes._gmul(a[2], 3) ^ a[3]
        state[2][c] = a[0] ^ a[1] ^ _aes._gmul(a[2], 2) ^ _aes._gmul(a[3], 3)
        state[3][c] = _aes._gmul(a[0], 3) ^ a[1] ^ a[2] ^ _aes._gmul(a[3], 2)


def aes128_ecb_encrypt(key: bytes, data: bytes) -> bytes:
    """테스트 픽스처 생성 전용 AES-128-ECB 암호화 (운영 코드는 복호화만 필요)."""
    assert len(data) % 16 == 0
    round_keys = _aes._key_expansion(key)
    out = bytearray()
    for block_start in range(0, len(data), 16):
        block = data[block_start:block_start + 16]
        state = [[block[r + 4 * c] for c in range(4)] for r in range(4)]
        _aes._add_round_key(state, round_keys, 0)
        for round_idx in range(1, 10):
            _sub_bytes(state)
            _shift_rows(state)
            _mix_columns(state)
            _aes._add_round_key(state, round_keys, round_idx)
        _sub_bytes(state)
        _shift_rows(state)
        _aes._add_round_key(state, round_keys, 10)
        out.extend(state[r][c] for c in range(4) for r in range(4))
    return bytes(out)


def build_distdoc_view_text_stream(seed: int, aes_key: bytes, plaintext_tail: bytes) -> bytes:
    """ViewText/SectionN 원본(스크램블+암호화된) 스트림 생성 — 픽스처 빌더.

    AES 키를 심는 위치는 실제 알고리즘과 마찬가지로 seed 하위 니블로 정해진다
    (호출자가 별도로 고르지 않는다 — decode_distribution_section() 도 같은
    공식으로 오프셋을 계산하므로 여기서 독립적으로 고르면 어긋난다).
    """
    assert len(aes_key) == 16

    # 2.1절: 저장된 첫 4바이트가 seed. 2.3절: offset = (seed & 0x0F) + 4 에 해시코드(앞 16바이트가 AES 키).
    offset = 4 + (seed & 0x0F)
    merged = bytearray(256)
    merged[offset:offset + 16] = aes_key
    mask = distdoc_random_array(seed)
    seed_block = struct.pack("<I", seed) + bytes(m ^ x for m, x in zip(merged[4:], mask[4:]))

    header = struct.pack("<I", (256 << 20) | (0 << 10) | 28)  # tag=DISTRIBUTE_DOC_DATA size=256

    padded_tail = plaintext_tail + b"\x00" * ((-len(plaintext_tail)) % 16)
    ciphertext = aes128_ecb_encrypt(aes_key, padded_tail)

    return header + seed_block + ciphertext


# --- 시간 복잡도 검사 --------------------------------------------------------------
#
# 느린 공유 CI 러너에서도 흔들리지 않게 재는 공용 틀이다. 벽시계의 절대 한계
# ("5초 안에")나 좁은 N/2N 비율은 러너가 느리거나 바쁘면 코드와 무관하게 실패했다.
#
# - 벽시계 대신 이 프로세스의 CPU 시간을 잰다: 러너의 다른 작업은 포함되지 않는다.
# - 여러 번 재서 최솟값을 쓴다: 방해받지 않은 비용의 추정치다.
# - 절대 시간이 아니라 같은 실행 안의 두 측정의 비율만 본다: 장비 속도가 약분된다.
# - 크기 간격을 넓게 잡아(보통 8배) 선형과 제곱 시간이 한계의 양쪽으로 멀리 떨어지게 한다.
# - 한계를 넘으면 전체를 한 번 다시 잰다: 실제 회귀는 다시 재도 넘는다.
# - 짧은 작업은 CPU 시간이 0.02초가 될 때까지 되풀이해 한 번당 평균을 쓴다: 시계 눈금이
#   굵은 환경에서도 0 이 나오지 않는다. 그래서 작업 함수는 여러 번 불러도 같아야 한다.

_MIN_MEASURED_CPU = 0.02


def _cpu_time_per_call(work):
    gc.collect()
    calls = 0
    started = time.process_time()
    while True:
        work()
        calls += 1
        elapsed = time.process_time() - started
        if elapsed >= _MIN_MEASURED_CPU:
            return elapsed / calls


def best_cpu_time(work, repeats=3):
    """`work()` 한 번의 CPU 시간(초)을 `repeats` 번 잰 최솟값."""
    return min(_cpu_time_per_call(work) for _ in range(repeats))


def cpu_scaling_ratio(prepare, small, large, repeats=3):
    """`prepare(size)()` 의 CPU 시간이 small → large 에서 몇 배가 되는지와 측정값.

    `prepare(size)` 는 입력을 만들어 인자 없는 작업 함수를 돌려준다. 입력을 만드는
    시간은 재지 않는다. 두 크기를 번갈아 재서 한쪽만 일시적 부하를 받지 않게 한다.
    """
    timings = {small: [], large: []}
    for _ in range(repeats):
        for size in (small, large):
            timings[size].append(_cpu_time_per_call(prepare(size)))
    return min(timings[large]) / min(timings[small]), timings


def assert_cpu_scaling(prepare, small, large, limit, repeats=3):
    """small → large 의 CPU 시간 비율이 `limit` 이하인지 확인한다(넘으면 한 번 다시 잰다).

    선형이면 비율이 large/small 근처이고 제곱 시간이면 그 제곱 근처다. `limit` 은 둘의
    기하 평균쯤에 두고, 회귀 코드를 되살려 실제로 실패하는지 확인한 값으로 정한다.
    """
    prepare(small)()  # 측정 전에 한 번 실행해 import·캐시 비용을 뺀다
    ratio, timings = cpu_scaling_ratio(prepare, small, large, repeats)
    attempts = [(round(ratio, 3), timings)]
    if ratio > limit:
        ratio, timings = cpu_scaling_ratio(prepare, small, large, repeats)
        attempts.append((round(ratio, 3), timings))
    report = "CPU time for sizes %s and %s (ratio limit %s): %s" % (small, large, limit, attempts)
    print(report)  # pytest -rP 로 통과한 테스트의 실제 비율을 볼 수 있다
    assert ratio <= limit, report
    return ratio


def assert_cpu_ratio(work, reference, limit, repeats=3):
    """`work()` 의 CPU 시간이 `reference()` 의 `limit` 배 이하인지 확인한다.

    같은 장비·같은 실행에서 잰 기준 작업과 비교하므로 절대 시간 한계가 필요 없다.
    """
    attempts = []
    for _ in range(2):
        work()
        reference()
        measured = {"work": [], "reference": []}
        for _ in range(repeats):
            measured["reference"].append(_cpu_time_per_call(reference))
            measured["work"].append(_cpu_time_per_call(work))
        ratio = min(measured["work"]) / min(measured["reference"])
        attempts.append((round(ratio, 3), measured))
        if ratio <= limit:
            break
    report = "CPU time relative to the reference (ratio limit %s): %s" % (limit, attempts)
    print(report)
    assert ratio <= limit, report
    return ratio
