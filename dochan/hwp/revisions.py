"""Conservative text projections of binary HWP change-tracking ranges.

The public HWP 5 specification defines PARA_RANGE_TAG as start/end DWORDs
and an upper-byte kind/lower-24-bit value. Public HWP/HWPX paired documents
establish kinds 0x10=Insert and 0x11=Delete and one-based DocInfo references.
Tracked documents store the full marked text in compressed ViewText, while
BodyText contains the final text. ViewText is not distribution-encrypted
unless FileHeader's independent distribution bit is also set.
"""
from dataclasses import dataclass
from datetime import datetime
import difflib
import struct
import zlib
from collections import Counter, defaultdict

from ..constants import HWPTAG_PARA_HEADER, HWPTAG_PARA_TEXT
from ..utils.safe_decompress import MAX_DECOMPRESSED_SIZE, safe_zlib_decompress


HWPTAG_TRACK_CHANGE = 96
HWPTAG_TRACK_CHANGE_AUTHOR = 97
MAX_REVISION_RANGES = 100_000
MAX_AUTHOR_UNITS = 4096
_KINDS = {0x10: 'Insert', 0x11: 'Delete'}

# 변경 추적 문서의 style 재정렬 추적에는 문단 수 상한을 둔다(정렬 작업량).
MAX_STYLE_REMAP_PARAGRAPHS = 200_000


@dataclass(frozen=True)
class Change:
    kind: str
    author_id: int
    timestamp: tuple
    hidden: bool


@dataclass(frozen=True)
class Author:
    name: str
    mark: int
    color: int


def parse_change(data):
    """Decode the observed 26-byte text-change DocInfo record.

    The timestamp has no timezone in the binary record. Keep its five local
    components instead of inventing a UTC conversion or seconds value.
    Formatting kinds remain unsupported and must produce a parser warning.
    """
    if len(data) != 26:
        raise ValueError('unsupported HWP change record size')
    kind_code = struct.unpack_from('<I', data, 0)[0]
    if kind_code not in _KINDS:
        raise ValueError('unsupported HWP change kind')
    year, month, day, hour, minute, author = struct.unpack_from('<6H', data, 4)
    datetime(year, month, day, hour, minute)  # Reject invalid timestamps.
    hidden = struct.unpack_from('<I', data, 22)[0]
    if hidden not in (0, 1):
        raise ValueError('unsupported HWP change visibility')
    return Change(_KINDS[kind_code], author, (year, month, day, hour, minute), bool(hidden))


def parse_author(data):
    """Decode DWORD-counted UTF-16 name, mark and color fields."""
    if len(data) < 12:
        raise ValueError('truncated HWP change author')
    count = struct.unpack_from('<I', data, 0)[0]
    if count > MAX_AUTHOR_UNITS:
        raise ValueError('HWP change author name exceeds limit')
    end = 4 + count * 2
    if end + 8 != len(data):
        raise ValueError('unsupported HWP change author size')
    name = data[4:end].decode('utf-16-le', errors='replace')
    mark, color = struct.unpack_from('<II', data, end)
    return Author(name, mark, color)


def _removals(text_result, range_records, changes, mode, errors):
    """Validate raw WCHAR ranges and return selected visible-text offsets.

    ``changes`` maps one-based DocInfo record numbers to Change objects.
    Invalid references, overlaps and bounds preserve their text and report
    one warning per problem kind. Non-revision range tags are left alone.
    """
    if mode not in ('preserve', 'final', 'original'):
        raise ValueError('unsupported HWP revision mode')
    if mode == 'preserve' and not changes:
        return []
    problems = set()
    spans = []
    range_count = 0
    raw_map = text_result['raw_to_text']
    # 공백 문단 전체 삽입은 범위에 마지막 CR까지 포함할 수 있다.
    # 일반 문단의 경계 삭제는 이웃 문단 결합이 필요하므로 여기서 추측하지 않는다.
    blank_paragraph = (text_result.get('terminal_cr') and len(raw_map) > 1
                       and len(text_result['text']) == len(raw_map) - 1
                       and not text_result['text'].strip(' '))
    for data in range_records:
        if len(data) % 12:
            problems.add('truncated')
            continue
        range_count += len(data) // 12
        if range_count > MAX_REVISION_RANGES:
            problems.add('range-limit')
            spans = []
            break
        for start, end, tag in struct.iter_unpack('<III', data):
            kind = _KINDS.get(tag >> 24)
            if kind is None:
                continue
            change = changes.get(tag & 0xFFFFFF)
            if not isinstance(change, Change) or change.kind != kind:
                problems.add('reference')
                continue
            if blank_paragraph and kind == 'Insert' and start == 0 and end == len(raw_map):
                end -= 1
            if start >= end or end >= len(raw_map):
                problems.add('bounds')
                continue
            a, b = raw_map[start], raw_map[end]
            if a >= b:
                problems.add('empty-range')
                continue
            spans.append([a, b, kind, True])
    spans.sort(key=lambda span: (span[0], span[1]))
    # Compare against the furthest previous end, not merely the immediate
    # predecessor: an invalid long span can enclose several later ranges.
    active = []
    for span in spans:
        active = [previous for previous in active if previous[1] > span[0]]
        if active:
            problems.add('overlap')
            span[3] = False
            for previous in active:
                previous[3] = False
        active.append(span)
        # Bound hostile mutually overlapping ranges independently of count.
        if len(active) > 128:
            problems.add('overlap-limit')
            for previous in spans:
                previous[3] = False
            break
    for problem in sorted(problems):
        severity = 'WARN' if mode == 'preserve' else 'ERR'
        warning = '{}: HWP revision partial [{}]; revision_mode={}; unresolved content preserved'.format(severity, problem, mode)
        if warning not in errors:
            errors.append(warning)
    if problems or mode == 'preserve':
        return []
    remove_kind = 'Delete' if mode == 'final' else 'Insert'
    return [(a, b) for a, b, kind, valid in spans if valid and kind == remove_kind]


def project_text_result(text_result, range_records, changes, mode, errors):
    """Project before run creation and remap all visible-text boundaries.

    Raw control positions remain in the unchanged binary paragraph's index
    space. raw_to_text translates their boundaries into the projected text;
    field_marks already use visible-text offsets and are remapped directly.
    """
    removals = _removals(text_result, range_records, changes, mode, errors)
    if not removals:
        return text_result
    text = text_result['text']
    offsets = [0]
    kept = []
    range_index = 0
    for index, char in enumerate(text):
        while range_index < len(removals) and removals[range_index][1] <= index:
            range_index += 1
        removed = range_index < len(removals) and removals[range_index][0] <= index < removals[range_index][1]
        if not removed:
            kept.append(char)
        offsets.append(len(kept))
    result = dict(text_result)
    result['text'] = ''.join(kept)
    result['raw_to_text'] = [offsets[value] for value in text_result['raw_to_text']]
    result['field_marks'] = [(offsets[pos], kind, identity) for pos, kind, identity in text_result.get('field_marks', [])]
    return result


def paragraph_style_texts(data, is_compressed):
    """PARA_HEADER ごとの (style 바이트, 문단 텍스트) — 스트림 간 정렬용.

    텍스트는 자식 PARA_TEXT 바이트를 이어 붙이고 끝 패딩(0x00/CR)을 걷는다.
    출력용이 아니라 BodyText↔ViewText 정렬에만 쓴다. 해제는 실패해도
    빈 목록을 돌려준다(정렬 생략은 기존 동작과 같다).
    """
    if is_compressed:
        try:
            data = safe_zlib_decompress(data, max_size=MAX_DECOMPRESSED_SIZE)
        except (ValueError, zlib.error):
            return []
    paragraphs = []
    pending = None
    index = 0
    total = len(data)
    while index + 4 <= total:
        tag_word, = struct.unpack_from('<I', data, index)
        tag = tag_word & 0x3FF
        size = tag_word >> 20
        index += 4
        if index + size > total:
            break
        body = data[index:index + size]
        index += size
        if tag == HWPTAG_PARA_HEADER:
            pending = [body[10] if len(body) > 10 else 0, []]
            paragraphs.append(pending)
        elif tag == HWPTAG_PARA_TEXT and pending is not None:
            pending[1].append(body.rstrip(b'\x00\r'))
    return [(style, b''.join(chunks)) for style, chunks in paragraphs]


def build_style_remapper(body_paragraphs, view_paragraphs):
    """ViewText 의 낡은 style_id → BodyText style_id 사전(정렬쌍 다수결).

    변경 추적 문서에서 스타일 테이블이 재정렬되면 ViewText 는 옛 번호를
    간직할 수 있다(공개 표본 시장구조조사: 정렬쌍 53,232개 중 view style
    가 복수 body style 에 갈라지는 경우는 0개). 두 스트림의 텍스트가
    완전히 같은 정렬쌍만 쓰고 view style_id 별 다수결로 정하고, 항등
    매핑과 다른 승자만 사전에 넣는다. 재정렬은 문단이 아니라 스타일
    테이블의 성질이므로 삭제분 문단도 같은 낡은 번호의 매핑이 정렬쌍에서
    확인되면 함께 매핑된다. 매핑 없는 낡은 번호(예: 표본의 61)는 유지된다.
    """
    if not body_paragraphs or not view_paragraphs:
        return {}
    if (len(body_paragraphs) > MAX_STYLE_REMAP_PARAGRAPHS
            or len(view_paragraphs) > MAX_STYLE_REMAP_PARAGRAPHS):
        return {}
    matcher = difflib.SequenceMatcher(
        a=[text for _, text in body_paragraphs],
        b=[text for _, text in view_paragraphs],
        autojunk=False)
    votes = defaultdict(Counter)
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            body_style = body_paragraphs[block.a + offset][0]
            view_style = view_paragraphs[block.b + offset][0]
            votes[view_style][body_style] += 1
    remapper = {}
    for view_style, counter in votes.items():
        winner, _ = counter.most_common(1)[0]
        if winner != view_style:
            remapper[view_style] = winner
    return remapper
