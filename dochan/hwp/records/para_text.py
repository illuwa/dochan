"""
hwp/records/para_text.py — PARA_TEXT 바이너리 파서
제어 문자 크기 맵(control_char.py) 기반
"""
import re
import struct
from ...control_char import get_advance_bytes, is_extended_ctrl


# Aligned UTF-16LE BMP units, excluding controls and surrogates. Match from
# the current WCHAR boundary only; payload bytes inside controls are skipped
# by the unchanged control path below, never searched as text.
_PLAIN_BMP = re.compile(b'(?:[\x20-\xff][\x00-\xd7\xe0-\xff]|[\x00-\x1f][\x01-\xd7\xe0-\xff])+')


def parse_para_text(data: bytes) -> dict:
    """
    HWPTAG_PARA_TEXT 바이너리 → 텍스트 + 컨트롤 위치 정보

    반환: {
        'text': str,              # 추출된 텍스트
        'ctrl_positions': list,   # 확장 컨트롤 위치 목록 [(char_index, char_code)]
        'field_marks': list,      # 필드 경계 [(text_offset, 'start', ctrlId) | (text_offset, 'end', None)]
        'raw_to_text': list,      # 원시 WCHAR 경계별 반환 텍스트 오프셋
        'terminal_cr': bool,      # 마지막 WCHAR가 실제 문단 종료 코드인 경우
    }

    field_marks 의 text_offset 은 반환 text 문자열 안의 오프셋이다 (char_index 와
    달리 컨트롤 문자를 세지 않는다). 필드 시작(3)은 확장 컨트롤 블록 안에
    ctrlId 4바이트(LE, 예: b'klh%')가 내장되어 있어 그대로 기록한다 — 실측:
    내부 실물 문서 A 의 hexdump.
    """
    text_parts = []
    ctrl_positions = []
    field_marks = []
    field_raw_marks = []
    inline_controls = []
    raw_to_text = [0]
    char_index = 0
    text_offset = 0
    i = 0
    terminal_cr = False
    data_size = len(data)

    while i + 1 < data_size:
        plain = _PLAIN_BMP.match(data, i)
        if plain is not None:
            end = plain.end()
            width = (end - i) // 2
            text_parts.append(bytes(data[i:end]).decode('utf-16-le'))
            raw_to_text.extend(range(text_offset + 1, text_offset + width + 1))
            text_offset += width
            char_index += width
            i = end
            continue
        start_i = i
        start_text_offset = text_offset
        char_code = struct.unpack_from("<H", data, i)[0]

        if char_code >= 32:
            # 일반 문자 (UTF-16LE)
            if 0xD800 <= char_code <= 0xDBFF:
                # High surrogate: 다음 16비트 유닛과 결합해 BMP 밖 코드포인트 복원
                low = struct.unpack_from("<H", data, i + 2)[0] if i + 3 < data_size else None
                if low is not None and 0xDC00 <= low <= 0xDFFF:
                    cp = 0x10000 + (char_code - 0xD800) * 0x400 + (low - 0xDC00)
                    text_parts.append(chr(cp))
                    text_offset += 1
                    char_index += 1
                    i += 4
                    raw_to_text.extend((start_text_offset, text_offset))
                    continue
                # 짝 없는 high surrogate → 대체 문자
                text_parts.append('\ufffd')
            elif 0xDC00 <= char_code <= 0xDFFF:
                # 짝 없는 low surrogate → 대체 문자
                text_parts.append('\ufffd')
            else:
                text_parts.append(chr(char_code))
            text_offset += 1
            char_index += 1
            i += 2

        elif char_code == 13:
            # 문단 끝
            terminal_cr = i + 2 == data_size
            break

        elif char_code == 0:
            # 사용 안 함
            i += 2

        else:
            # 제어 문자 처리
            advance = get_advance_bytes(char_code)

            # 의미 있는 문자로 변환
            if char_code == 10:
                text_parts.append('\n')
            elif char_code == 9:
                text_parts.append('\t')
            elif char_code == 30:
                text_parts.append(' ')   # 묶음 빈칸 → 공백
            elif char_code == 31:
                text_parts.append(' ')   # 고정폭 빈칸 → 공백
            elif char_code == 24:
                text_parts.append('-')   # 하이픈

            if char_code in (10, 9, 30, 31, 24):
                text_offset += 1

            # 필드 경계 기록 — 하이퍼링크(%hlk) 적용 범위 계산용.
            # text_offset counts codepoints, including batched text fragments.
            if char_code == 3 and i + 6 <= data_size:
                field_marks.append((text_offset, 'start', bytes(data[i + 2:i + 6])))
                field_raw_marks.append(((i + advance) // 2, 'start', bytes(data[i + 2:i + 6])))
            elif char_code == 4:
                field_marks.append((text_offset, 'end', None))
                field_raw_marks.append(((i + advance) // 2, 'end', None))

            # 확장 컨트롤은 위치 기록 (나중에 CTRL_HEADER와 매칭)
            if is_extended_ctrl(char_code):
                ctrl_positions.append((char_index, char_code))
                if i + advance <= data_size:
                    inline_controls.append((i // 2, (i + advance) // 2, bytes(data[i + 2:i + 6])))

            char_index += 1
            i += advance

        # 구간 내부의 WCHAR 경계는 출력 전 위치를 가리키고, 마지막
        # 경계는 해당 문자/제어 문자를 소비한 뒤의 출력 위치를 가리킨다.
        raw_width = (i - start_i) // 2
        raw_to_text.extend([start_text_offset] * (raw_width - 1))
        raw_to_text.append(text_offset)

    return {
        'text': ''.join(text_parts),
        'ctrl_positions': ctrl_positions,
        'field_marks': field_marks,
        'field_raw_marks': field_raw_marks,
        'inline_controls': inline_controls,
        'raw_to_text': raw_to_text,
        'terminal_cr': terminal_cr,
    }
