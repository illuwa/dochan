import random

import pytest

from dochan.pdf import filters


@pytest.fixture(params=["python", "native"])
def png_implementation(request, monkeypatch):
    if request.param == "python":
        monkeypatch.setattr(filters, "_png_undo_row", None)
    elif filters._png_undo_row is None:
        pytest.skip("PNG row acceleration unavailable")


@pytest.mark.parametrize("columns, colors, bits", [
    (3, 1, 1), (9, 1, 8), (85, 3, 8), (128, 1, 16), (129, 1, 16), (401, 3, 8),
])
@pytest.mark.parametrize("ending", ["complete", "truncated", "invalid"])
def test_png_predictor_mixed_rows(png_implementation, columns, colors, bits, ending):
    width = (columns * colors * bits + 7) // 8
    bpp = (colors * bits + 7) // 8
    rng = random.Random(17)
    prev = bytes(width)
    encoded = bytearray()
    expected = bytearray()
    for kind in (2, 0, 2, 2, 1, 3, 4, 2):
        row = bytes(rng.randrange(256) for _ in range(width))
        encoded.append(kind)
        for i, value in enumerate(row):
            left = row[i - bpp] if i >= bpp else 0
            up = prev[i]
            upper_left = prev[i - bpp] if i >= bpp else 0
            paeth = min((left, up, upper_left), key=lambda v: abs(left + up - upper_left - v))
            prediction = (0, left, up, (left + up) // 2, paeth)[kind]
            encoded.append((value - prediction) % 256)
        expected.extend(row)
        prev = row

    warnings = ["기존 경고"]
    expected_warnings = warnings.copy()
    if ending == "truncated":
        encoded.append(255)  # 불완전 행에서는 필터 타입을 검사하지 않는다.
        expected_warnings.append("WARN: PNG Predictor 행이 잘림 — 잔여 데이터 무시")
    elif ending == "invalid":
        encoded.extend(b"\xff" + bytes(width))
        expected.clear()
        expected_warnings.append("WARN: 알 수 없는 PNG Predictor 필터 타입: 255")
    assert filters._apply_png_predictor(bytes(encoded), columns, colors, bits, warnings) == expected
    assert warnings == expected_warnings
