"""구분선·본문 위첨자·하단 정의가 일치하는 PDF 각주 휴리스틱.

PDF에는 일반적인 각주/미주 번호 관계가 남지 않으므로, 세 증거가 모두 있는
작은 하단 블록만 복원한다. 하단 블록은 footnote로 정규화하고, 명시적인 문서 끝 미주 구역은
별도의 문서 단위 검출기로 endnote로 복원한다. 반환된 정의 조각만 본문에서 빼며 참조 번호는 문서 전체에서 증가한다.
"""
from bisect import bisect_left, bisect_right
from collections import Counter
import math
import os
import re

from ..conversion import Provenance
from ..model.document import Paragraph, TextRun
from ..model.header_footer import Footnote
from .content import Fragment, assemble_lines, writing_direction
from .pagination import HEADER_FOOTER_ZONE

_cnotes = None
NOTES_BACKEND = "python"
if os.environ.get("DOCHAN_DISABLE_ACCEL") != "1":
    try:
        from . import _cnotes
    except ImportError:
        pass
    else:
        NOTES_BACKEND = "c"
_NATIVE_WRITING_DIRECTION = writing_direction

MAX_NOTE_FRAGMENTS = 50000
MAX_NOTE_MARKERS = 1000
MAX_NOTES_PER_PAGE = 100
MAX_NOTE_GEOMETRY_CHECKS = 200000
GEOMETRY_TOLERANCE = 1.5
MIN_BODY_LINE_CHARACTERS = 30
MAX_BODY_LINE_WEIGHT = 1000
BODY_SIZE_QUANTILE = 0.70
# 한글의 하단 구분선과 첫 정의의 기준선 간격은 공개 보고서에서 최대 16.7pt다.
MAX_SEPARATOR_GAP = 17.0
# 표 행 괘선이 쌓인 간격으로 보는 거리(한 행 높이 여유). 각주 구분선 위로는 본문이 온다.
STACKED_RULE_DISTANCE = 48.0
_MARKER = re.compile(r"^\s*(\d{1,3})\)\s*$")
_DEFINITION = re.compile(r"^\s*(\d{1,3})\)\s*\S")
_DIGITS = re.compile(r"^\s*\d{1,3}\s*$")


def _finite_fragment(frag):
    return (math.isfinite(frag.x) and math.isfinite(frag.y)
            and math.isfinite(frag.width) and math.isfinite(frag.size))


_NATIVE_FINITE_FRAGMENT = _finite_fragment


def _horizontal_note_fragments_python(fragments):
    """Share direction classification after extract_page's finite-coordinate filter.

    Both content extraction paths filter non-finite geometry. Standalone note
    calls still validate their own input; only the reader supplies this list.
    """
    if len(fragments) > MAX_NOTE_FRAGMENTS:
        return []
    return [frag for frag in fragments if frag.size > 0 and writing_direction(frag) == "ltr"]


def horizontal_note_fragments(fragments):
    """Use the read-only native classifier for ordinary Fragment lists."""
    if len(fragments) > MAX_NOTE_FRAGMENTS:
        return []
    if _cnotes is not None and writing_direction is _NATIVE_WRITING_DIRECTION:
        try:
            return _cnotes.horizontal(fragments, Fragment)
        except Exception:
            pass
    return _horizontal_note_fragments_python(fragments)


_NATIVE_HORIZONTAL_NOTE_FRAGMENTS = horizontal_note_fragments


def _prepare_notes_python(fragments, bounds, horizontal):
    if horizontal is None and not all(_finite_fragment(frag) for frag in fragments):
        return None
    if not all(math.isfinite(value) for value in bounds):
        return None
    horizontal = (horizontal_note_fragments(fragments)
                  if horizontal is None else horizontal)
    if not horizontal:
        return None
    bottom, top = bounds
    body_fragments = [frag for frag in horizontal
                      if frag.y > bottom + (top - bottom) * 0.25]
    if not body_fragments:
        return None
    definition_limit = round(max(frag.size for frag in horizontal), 3) * 0.9
    if not any(')' in frag.text and frag.size < definition_limit for frag in horizontal):
        return None
    return horizontal, body_fragments


def _prepare_notes(fragments, bounds, horizontal):
    if (_cnotes is not None and writing_direction is _NATIVE_WRITING_DIRECTION
            and horizontal_note_fragments is _NATIVE_HORIZONTAL_NOTE_FRAGMENTS
            and _finite_fragment is _NATIVE_FINITE_FRAGMENT):
        try:
            return _cnotes.prepare(fragments, bounds, horizontal, Fragment)
        except Exception:
            pass
    # Outside the handler: reproduce Python exceptions without C context.
    return _prepare_notes_python(fragments, bounds, horizontal)


def _spend(budget, count, warnings, label="각주"):
    budget[0] -= count
    if budget[0] >= 0:
        return True
    if warnings is not None:
        warnings.append("WARN: PDF %s 기하 검사 수 한도(200000) 초과 — %s 복원 생략" %
                        (label, label))
    return False


def _separator_left(segments, line, budget, warnings, *, indent=0):
    if not _spend(budget, len(segments), warnings):
        return None
    verticals = sorted((segment.x0, min(segment.y0, segment.y1),
                        max(segment.y0, segment.y1)) for segment in segments
                       if all(math.isfinite(value) for value in
                              (segment.x0, segment.y0, segment.x1, segment.y1))
                       and abs(segment.x0 - segment.x1) <= GEOMETRY_TOLERANCE
                       and abs(segment.y0 - segment.y1) > GEOMETRY_TOLERANCE)
    vertical_xs = [item[0] for item in verticals]
    horizontal = sorted(((segment.y0 + segment.y1) / 2, *sorted((segment.x0, segment.x1)))
                        for segment in segments
                        if all(math.isfinite(value) for value in
                               (segment.x0, segment.y0, segment.x1, segment.y1))
                        and abs(segment.y1 - segment.y0) <= GEOMETRY_TOLERANCE)
    horizontal_ys = [item[0] for item in horizontal]
    for segment in segments:
        if not _spend(budget, 1, warnings):
            return None
        if not all(math.isfinite(value) for value in
                   (segment.x0, segment.y0, segment.x1, segment.y1)):
            continue
        if abs(segment.y1 - segment.y0) > GEOMETRY_TOLERANCE:
            continue
        y = (segment.y0 + segment.y1) / 2
        left, right = sorted((segment.x0, segment.x1))
        if not (0 < y - line.y <= MAX_SEPARATOR_GAP
                and -GEOMETRY_TOLERANCE <= line.left - left <= indent + GEOMETRY_TOLERANCE
                and right - left > line.size):
            continue
        # 표 테두리는 각주 구분선이 아니다. 바로 위에 같은 폭의 가로선이 쌓여 있으면
        # (좌우 테두리가 없는 표의 행 괘선) 거부한다.
        low = bisect_right(horizontal_ys, y + GEOMETRY_TOLERANCE)
        high = bisect_right(horizontal_ys, y + STACKED_RULE_DISTANCE)
        if not _spend(budget, high - low, warnings):
            return None
        if any(abs(other_left - left) <= GEOMETRY_TOLERANCE and abs(other_right - right) <= GEOMETRY_TOLERANCE
               for _y, other_left, other_right in horizontal[low:high]):
            continue
        # 끝점에 세로선이 붙어도 표 테두리다.
        nearby = []
        for edge in (left, right):
            low = bisect_left(vertical_xs, edge - GEOMETRY_TOLERANCE)
            high = bisect_right(vertical_xs, edge + GEOMETRY_TOLERANCE)
            if not _spend(budget, high - low, warnings):
                return None
            nearby.extend(verticals[low:high])
        attached = any(low - GEOMETRY_TOLERANCE <= y <= high + GEOMETRY_TOLERANCE
                       for _x, low, high in nearby)
        if not attached:
            return left
    return None


class _Marker:
    """각주 표지 후보. 숫자와 닫는 괄호가 따로 그려졌으면 여러 조각이고, 첫 조각 자리에 참조를 단다."""

    def __init__(self, parts):
        first, last = parts[0], parts[-1]
        self.x, self.y, self.size, self.order = first.x, first.y, first.size, first.order
        self.width = last.x + last.width - first.x
        self.text = "".join(part.text for part in parts)
        self.extra_orders = {part.order for part in parts[1:]}
        self.first = first


def _touching(left, right, size):
    gap = right.x - left.x - left.width
    return (right.order == left.order + 1
            and abs(right.size - size) <= 0.05 * size
            and abs(right.y - left.y) <= 0.1 * size
            and -0.1 * size <= gap <= 0.3 * size)


def _host_gap_matches(host, marker, by_order):
    gap = marker.x - host.x - host.width
    if -max(.1 * host.size, GEOMETRY_TOLERANCE) <= gap <= .5 * host.size:
        return True
    # 글자별 음수 자간으로 조판한 문서는 직전 두 글자에서 같은 간격을
    # 관찰한 경우에만 분할 표지의 깊은 겹침을 허용한다.
    before = by_order.get(host.order - 1)
    return (bool(marker.extra_orders) and host.order + 1 == marker.order
            and before is not None and len(before.text) == len(host.text) == 1
            and abs(before.size - host.size) <= .1 and abs(before.y - host.y) <= .1
            and -.2 * host.size <= gap < 0
            and abs(gap - (host.x - before.x - before.width)) <= .25)


def _marker_candidates(small):
    """작은 조각 중 각주 표지 `n)` 후보. 한 조각이거나, 내용 순서로 이어지고
    같은 기준선·크기에서 맞닿은 숫자 조각과 괄호 조각(최대 4조각)을 합친다.
    앞에 맞닿은 `(`·숫자가 있으면(`(1)`, `12)` 의 뒷부분) 시작점으로 쓰지 않는다."""
    ordered = sorted(small, key=lambda frag: frag.order)
    markers, used = [], set()
    for index, frag in enumerate(ordered):
        match = _MARKER.match(frag.text)
        if match:
            markers.append((_Marker([frag]), match))
            continue
        if frag.order in used or not _DIGITS.match(frag.text):
            continue
        previous = ordered[index - 1] if index else None
        if (previous is not None and _touching(previous, frag, frag.size)
                and (previous.text.strip() == "(" or _DIGITS.match(previous.text))):
            continue
        parts = [frag]
        for following in ordered[index + 1:index + 4]:
            if not _touching(parts[-1], following, frag.size):
                break
            parts.append(following)
            match = _MARKER.match("".join(part.text for part in parts))
            if match:
                markers.append((_Marker(parts), match))
                used.update(part.order for part in parts)
                break
    return markers


def _paragraph(line, page_number, strip_marker=False):
    provenance = Provenance(source_format="pdf", page=page_number)
    runs = []
    skip = 0
    if strip_marker:
        prefix = re.match(r"^\s*\d{1,3}\)\s*", "".join(run[0] for run in line.runs))
        skip = prefix.end() if prefix else 0
    for run in line.runs:
        text, bold, italic = run[:3]
        removed = min(skip, len(text))
        skip -= removed
        text = text[removed:]
        if text:
            runs.append(TextRun(text=text, bold=bold, italic=italic,
                                link=run[3] if len(run) > 3 else "",
                                note_ref=run[4] if len(run) > 4 and (len(run) < 6 or run[5] != "comment") else 0,
                                note_reference_type=(run[5] if len(run) > 5 else "footnote") if len(run) > 4 and run[4] else "",
                                note_reference_number=run[4] if len(run) > 4 and run[4] else None,
                                provenance=provenance))
    return Paragraph(runs=runs, provenance=provenance)


def _raised_notes(horizontal, segments, bounds, page_number, first_number, warnings):
    """본문 끝과 정의 첫머리에 모두 위첨자로 찍힌 숫자를 짝짓는다."""
    empty = ([], set(), {}, first_number)
    bottom, top = bounds
    limit = bottom + (top - bottom) * .25
    if not segments or not any(bottom <= f.y <= limit and _DIGITS.fullmatch(f.text)
                               for f in horizontal):
        return empty
    refs, labels = {}, {}
    for i, frag in enumerate(horizontal):
        if not _DIGITS.fullmatch(frag.text) or frag.note_ref:
            continue
        prev = horizontal[i - 1] if i else None
        following = horizontal[i + 1] if i + 1 < len(horizontal) else None
        label = frag.text.strip()
        if (prev is not None and prev.order + 1 == frag.order
                and .5 * prev.size <= frag.size <= .8 * prev.size
                and .2 * prev.size <= frag.y - prev.y <= .5 * prev.size
                and -.1 * prev.size <= frag.x - prev.x - prev.width <= .5 * prev.size):
            refs.setdefault(label, []).append((frag, prev))
        elif (bottom <= frag.y <= limit and following is not None
              and following.order == frag.order + 1
              and .5 * following.size <= frag.size <= .8 * following.size
              and .2 * following.size <= frag.y - following.y <= .5 * following.size
              and -.1 * following.size <= following.x - frag.x - frag.width <= .5 * following.size):
            labels[following.order] = frag
    if not labels or len(labels) > MAX_NOTES_PER_PAGE or not refs:
        return empty
    # 위첨자가 자체 줄에 있거나 정의와 같은 줄에 섞일 수 있다.
    # 표지를 제외하고 조립하되, 확정된 표지와 줄만 소비한다.
    excluded = {f.order for f in labels.values()}
    lines = assemble_lines([f for f in horizontal if f.order not in excluded])
    budget = [MAX_NOTE_GEOMETRY_CHECKS]
    notes, consumed, references = [], set(), {}
    margin = previous = None
    for line in lines:
        marker = labels.get(line.fragment_orders[0])
        if marker is None and margin is None:
            continue
        if margin is not None:
            if previous.y <= line.y and abs(previous.y - line.y) <= line.size:
                # 수식의 위아래 조각 등은 줄 전체의 범위를 확정할 수 없다.
                return empty
            if not 0 < previous.y - line.y <= line.size * 1.8:
                break
            if abs(line.size - previous.size) > line.size * .05:
                return empty
        if marker is not None:
            label = marker.text.strip()
            if len(refs.get(label, [])) != 1:
                return empty
            ref, host = refs[label][0]
            if (ref.order in references or ref.y <= line.y + host.size
                    or not line.size <= .93 * host.size or not line.text.strip()):
                return empty
            if margin is None:
                margin = _separator_left(segments, line, budget, warnings, indent=3 * line.size)
                if margin is None:
                    return empty
                start = line.left
            elif abs(start - line.left) > GEOMETRY_TOLERANCE:
                return empty
            consumed.add(marker.order)
            number = first_number + len(notes)
            references[ref.order] = number
            notes.append(Footnote(type="footnote", paragraphs=[], number=number))
        elif abs(line.left - margin) > GEOMETRY_TOLERANCE:
            return empty
        notes[-1].paragraphs.append(_paragraph(line, page_number))
        consumed.update(line.fragment_orders)
        previous = line
    if (not notes or not excluded.issubset(consumed) or not consumed.isdisjoint(references)
            or previous.text.rstrip().endswith(("-", "‐", "\u00ad"))):
        return empty
    return notes, consumed, references, first_number + len(notes)


def detect_notes(fragments, segments, bounds, page_number, first_number=1, warnings=None,
                 *, _horizontal=None):
    """(Footnote 목록, 소비 정의 order 집합, 참조 order→번호, 다음 번호)를 반환한다."""
    empty = ([], set(), {}, first_number)
    if not fragments:
        return empty
    if len(fragments) > MAX_NOTE_FRAGMENTS:
        if warnings is not None:
            warnings.append("WARN: PDF 각주 조각 수 한도(50000) 초과 — 각주 복원 생략")
        return empty
    prepared = _prepare_notes(fragments, bounds, _horizontal)
    if prepared is None:
        if (not segments or not all(math.isfinite(v) for v in bounds)
                or (_horizontal is None and not all(_finite_fragment(f) for f in fragments))):
            return empty
        horizontal = horizontal_note_fragments(fragments) if _horizontal is None else _horizontal
        return _raised_notes(horizontal, segments, bounds, page_number, first_number, warnings)
    horizontal, body_fragments = prepared
    bottom, top = bounds
    lines = assemble_lines(horizontal)
    # 짧은 차트 라벨과 표 셀은 조각 수가 많아도 본문 글자 크기를 대표하지
    # 않는다. 긴 줄의 문자량으로 크기 분포를 만들고, 작은 표/차트 글자가
    # 다수인 쪽에서도 본문 쪽의 상위 분위값을 쓴다. 긴 줄이 부족하면
    # 기존 조각 최빈값을 유지해 희소 페이지의 판정을 바꾸지 않는다.
    line_sizes = Counter()
    line_counts = Counter()
    for line in lines:
        if line.y > bottom + (top - bottom) * 0.25:
            if len(line.text.strip()) >= MIN_BODY_LINE_CHARACTERS:
                weight = min(len("".join(line.text.split())), MAX_BODY_LINE_WEIGHT)
                size = round(line.size, 3)
                line_sizes[size] += weight
                line_counts[size] += 1
    # 제목 한 줄만 큰 글씨인 작은 본문에서는 제목 크기를 본문으로 보지 않는다.
    line_sizes = {size: weight for size, weight in line_sizes.items()
                  if line_counts[size] >= 2}
    if line_sizes:
        threshold = sum(line_sizes.values()) * BODY_SIZE_QUANTILE
        cumulative = 0
        for size, weight in sorted(line_sizes.items()):
            cumulative += weight
            if cumulative >= threshold:
                body = size
                break
    else:
        sizes = Counter(round(frag.size, 3) for frag in body_fragments)
        body = sizes.most_common(1)[0][0]
    definitions = [(index, line, _DEFINITION.match(line.text))
                   for index, line in enumerate(lines)
                   if bottom <= line.y <= bottom + (top - bottom) * 0.25
                   and 0 < line.size < body * .95]
    definitions = [(index, line, match) for index, line, match in definitions if match]
    if not definitions:
        return _raised_notes(horizontal, segments, bounds, page_number, first_number, warnings)
    if len(definitions) > MAX_NOTES_PER_PAGE:
        if warnings is not None:
            warnings.append("WARN: PDF 페이지 각주 수 한도(100) 초과 — 각주 복원 생략")
        return empty
    first = max(definitions, key=lambda item: item[1].y)[1]
    budget = [MAX_NOTE_GEOMETRY_CHECKS]
    if _separator_left(segments, first, budget, warnings) is None:
        return empty
    markers = [(f, match) for f, match in _marker_candidates(horizontal)
               if f.size <= body * .8 or f.extra_orders]
    if len(markers) > MAX_NOTE_MARKERS:
        if warnings is not None:
            warnings.append("WARN: PDF 각주 표지 수 한도(1000) 초과 — 각주 복원 생략")
        return empty
    # 각주 정의는 그것을 다는 본문보다 작게 짠다. 쪽의 최빈 크기(제목이 많으면
    # 본문보다 클 수 있다)뿐 아니라 정의 글자보다 뚜렷이 큰 글자도 표지의 바탕이다.
    definition_size = min(line.size for _index, line, _match in definitions)
    host_size = min(body * 0.95, definition_size * 1.1)
    local_size = min(host_size, definition_size * 1.05)
    hosts = sorted((frag for frag in horizontal if frag.size >= local_size), key=lambda frag: frag.y)
    by_order = {frag.order: frag for frag in hosts}
    host_ys = [frag.y for frag in hosts]
    max_size = max((host.size for host in hosts), default=0)
    references = {}
    # 세로 색인으로 가까운 기준선만 본다. 모든 표지와 모든 조각의 직적을 피한다.
    for frag, match in markers:
        nearby = hosts[bisect_left(host_ys, frag.y - 0.3 * max_size):bisect_right(host_ys, frag.y)]
        if not _spend(budget, len(nearby), warnings):
            return empty
        nearby = [host for host in nearby
                  if ((host.size >= host_size and frag.size <= body * .8)
                      or (frag.extra_orders and frag.size <= host.size * .8
                          and host.order + 1 == frag.order))
                  and 0.15 * host.size <= frag.y - host.y <= 0.3 * host.size
                  and _host_gap_matches(host, frag, by_order)]
        # 한 글자씩 그린 문서의 짧은 마지막 글자·구두점은 바로 앞 글자와
        # 같은 표지의 바탕이다. 그리기 순서와 기준선이 모두 맞아야 한다.
        if len(nearby) == 2:
            left, last = sorted(nearby, key=lambda h: h.order)
            if (last.order + 1 == frag.order and len(last.text) == 1
                    and (frag.extra_orders or last.text in ".)。）")
                    and left.order + 1 == last.order and abs(left.size - last.size) <= .1
                    and abs(left.y - last.y) <= .1
                    and -max(.2 * left.size, GEOMETRY_TOLERANCE) <= last.x - left.x - left.width <= .3 * left.size):
                nearby = [last]
        if len(nearby) == 1:
            references.setdefault(match.group(1), []).append(frag)
    counts = Counter(match.group(1) for _index, _line, match in definitions)
    # 블록의 일부 정의만 이동하면 미해결 표지가 남고 본문/각주 경계도 불명확해진다.
    for _index, line, match in definitions:
        refs = references.get(match.group(1), [])
        if len(refs) != 1 or counts[match.group(1)] != 1 or refs[0].y <= line.y + body:
            return empty
        if line.size >= body * .9:
            host = by_order.get(refs[0].order - 1)
            if (not refs[0].extra_orders or host is None or host.size < line.size * 1.05
                    or refs[0].size > host.size * .8):
                return empty
    notes, consumed, reference_numbers = [], set(), {}
    accepted_splits = []
    number = first_number
    for index, line, match in definitions:
        following = next((i for i, _ln, _m in definitions if i > index), len(lines))
        note_lines = [line]
        previous_y = line.y
        observed_gap = None
        left_margins = [line.left]
        # 표지가 독립 조각이면 실제 정의 텍스트의 시작 x도 연속 줄의
        # 내어쓰기 기준으로 쓴다. 글자 수로 들여쓰기 폭을 추정하지 않는다.
        # 글자마다 조각인 줄은 앞 조각들을 이어 붙여 표지를 찾는다.
        prefix = ""
        for position, segment in enumerate(line.segments[:4]):
            prefix += segment.text
            if _MARKER.match(prefix):
                if position + 1 < len(line.segments):
                    start = line.segments[position + 1].x0
                    left_margins.append(start)
                    if 0 <= start - segment.x1 <= line.size * .5:
                        left_margins.extend((segment.x1, (segment.x1 + start) / 2))
                break
        for continuation in lines[index + 1:following]:
            gap = previous_y - continuation.y
            # 하단 영역은 독립 바닥글일 수 있으므로, 위에서 실제로 관찰한
            # 줄간격이 있어야 진입한다. 이어지는 줄도 아래의 간격·내어쓰기
            # 검사를 통과해야 한다. 위치만으로 긴 각주의 끝을 잘라내지 않는다.
            if (continuation.y > line.y or abs(continuation.size - line.size) > 0.1
                    or continuation.y < bottom
                    or (continuation.y <= bottom + HEADER_FOOTER_ZONE
                        and observed_gap is None)
                    or not any(abs(continuation.left - left) <= GEOMETRY_TOLERANCE
                               for left in left_margins)
                    or gap <= 0 or gap > line.size * 2
                    or (observed_gap is not None
                        and abs(gap - observed_gap) > GEOMETRY_TOLERANCE)):
                break
            note_lines.append(continuation)
            if observed_gap is None:
                observed_gap = gap
            previous_y = continuation.y
        paragraphs = [_paragraph(note_line, page_number, offset == 0)
                      for offset, note_line in enumerate(note_lines)]
        if not paragraphs or not any(paragraph.text.strip() for paragraph in paragraphs):
            return empty
        notes.append(Footnote(type="footnote", paragraphs=paragraphs, number=number))
        for note_line in note_lines:
            # 줄 조립 때 보존한 실제 원본만 소비한다. 좌표와 최대 글자 크기로
            # 다시 찾으면 혼합 크기 조각을 남기거나 다른 줄의 조각을 지운다.
            if not _spend(budget, len(note_line.fragment_orders), warnings):
                return empty
            consumed.update(note_line.fragment_orders)
        marker = references[match.group(1)][0]
        reference_numbers[marker.order] = number
        consumed.update(marker.extra_orders)
        if marker.extra_orders:
            accepted_splits.append(marker)
        number += 1
    # 지운 괄호 조각의 자리를 첫 조각이 덮어야 뒤 낱말 앞에 가짜 공백이 생기지 않는다.
    # 모든 검증을 통과한 뒤에만 바꾼다.
    for marker in accepted_splits:
        marker.first.width = marker.width
        marker.first.text = marker.text
        marker.first.char_offsets = ()
    return notes, consumed, reference_numbers, number


_ENDNOTE_HEADING = re.compile(r"^(?:미\s*주|end\s*notes|notes)$", re.IGNORECASE)
_ENDNOTE_DEFINITION = re.compile(r"^\s*(\d{1,3})[.)]\s+\S")
_BARE_ENDNOTE_DEFINITION = re.compile(r"^\s*(\d{1,3})\s+\S")
_ENDNOTE_MARKER = re.compile(r"^\s*(\d{1,3})[.)]?\s*$")
MAX_ENDNOTE_LINES = 200000
MAX_ENDNOTE_CHARACTERS = 4 * 1024 * 1024


def _endnote_references_python(fragments, warnings=None, *, _horizontal=None):
    """앞 페이지의 확실한 위첨자 후보만 보존한다. 본문 전체를 중복 보관하지 않는다."""
    if len(fragments) > MAX_NOTE_FRAGMENTS:
        if warnings is not None:
            warnings.append("WARN: PDF 미주 조각 수 한도 초과 — 참조 복원 생략")
        return []
    horizontal = (_horizontal if _horizontal is not None else
                  [f for f in fragments if _finite_fragment(f) and f.size > 0
                   and writing_direction(f) == "ltr"])
    markers = [(f, match) for f in horizontal
               if not f.note_ref and (match := _ENDNOTE_MARKER.fullmatch(f.text))]
    hosts = sorted(horizontal, key=lambda f: f.y)
    ys = [f.y for f in hosts]
    max_size = max((f.size for f in hosts), default=0)
    budget = [MAX_NOTE_GEOMETRY_CHECKS]
    result = []
    previous_key = None
    vertical_hosts = []
    nearby_count = 0
    for marker, match in markers:
        # Adjacent numeric table cells commonly share baseline and size.
        # Keep just the last query, so storage stays linear even on hostile input.
        key = (marker.y, marker.size)
        if key != previous_key:
            lo, hi = bisect_left(ys, marker.y - max_size), bisect_right(ys, marker.y)
            nearby_count = hi - lo
            vertical_hosts = [h for h in hosts[lo:hi] if marker.size <= h.size * .8
                              and .15 * h.size <= marker.y - h.y
                              <= max(.30 * h.size, h.size - marker.size) + 1e-6]
            previous_key = key
        if not _spend(budget, nearby_count, warnings, "미주"):
            return []
        valid = [h for h in vertical_hosts
                 if -.1 * h.size <= marker.x - h.x - h.width <= .5 * h.size]
        # 커닝으로 나뉜 마지막 글자와 문장부호는 같은 기준선의 한 호스트다.
        if (valid and max(h.y for h in valid) - min(h.y for h in valid) <= .1
                and max(h.size for h in valid) - min(h.size for h in valid) <= .1):
            result.append((marker.order, match.group(1)))
            # 숫자 표 셀도 표지 형태에 맞는다. 한도는 기하 조건을 충족한
            # 실제 참조 후보에 적용한다. 조각·기하 검사 상한은 위에서 유지한다.
            if len(result) > MAX_NOTE_MARKERS:
                if warnings is not None:
                    warnings.append("WARN: PDF 미주 표지 수 한도 초과 — 참조 복원 생략")
                return []
    return result


_NATIVE_ENDNOTE_MARKER = _ENDNOTE_MARKER
_NATIVE_SPEND = _spend


def endnote_references(fragments, warnings=None, *, _horizontal=None):
    """본문에 붙은 첫 위첨자 뒤에서 같은 높이로 이어지는 쉼표 목록을 읽는다."""
    before = len(warnings or ())
    markers = _initial_endnote_references(fragments, warnings, _horizontal=_horizontal)
    # 쪽 끝에서는 다음 문장의 기준선으로 검증할 수 없다. 문장부호와
    # 인접한 마지막 조각만 제한된 높이 범위에서 별도로 확인한다.
    if (markers and len(fragments) >= 2 and len(fragments) <= MAX_NOTE_FRAGMENTS
            and len(warnings or ()) == before and len(markers) < MAX_NOTE_MARKERS):
        host, marker = fragments[-2:]
        match = _ENDNOTE_MARKER.fullmatch(marker.text)
        if (match and not marker.note_ref and host.text.endswith((".", "。", "!", "?"))
                and host.order + 1 == marker.order
                and all(_finite_fragment(f) and writing_direction(f) == "ltr" for f in (host, marker))
                and 0 < .5 * host.size <= marker.size <= .8 * host.size
                and max(.3 * host.size, host.size - marker.size) < marker.y - host.y <= .5 * host.size
                and -.1 * host.size <= marker.x - host.x - host.width <= .3 * host.size
                and all(order != marker.order for order, _ in markers)):
            markers.append((marker.order, match.group(1)))
    if (not markers and len(fragments) <= MAX_NOTE_FRAGMENTS
            and len(warnings or ()) == before and len(fragments) <= MAX_NOTE_GEOMETRY_CHECKS):
        markers = _punctuation_references(fragments)
    if not markers or not any(f.text == "," for f in fragments):
        return markers
    labels = dict(markers)
    for i in range(1, len(fragments) - 1):
        comma = fragments[i]
        if comma.text != "," or comma.note_ref:
            continue
        left, right = fragments[i - 1], fragments[i + 1]
        if (left.order in labels and right.order not in labels and not right.note_ref
                and _DIGITS.fullmatch(left.text) and _DIGITS.fullmatch(right.text)
                and _touching(left, comma, left.size) and _touching(comma, right, left.size)
                and writing_direction(comma) == writing_direction(right) == "ltr"):
            labels[right.order] = right.text.strip()
            if len(labels) > MAX_NOTE_MARKERS:
                if warnings is not None:
                    warnings.append("WARN: PDF 미주 표지 수 한도 초과 — 참조 복원 생략")
                return []
    return sorted(labels.items()) if len(labels) > len(markers) else markers


def _punctuation_references(fragments):
    """본문 높이를 벗어난 위첨자는 문장 끝과 다음 문장이 같은 기준선일 때만 받는다."""
    markers = []
    for i, left in enumerate(fragments):
        if not left.text.endswith((".", "。", "!", "?")) or i + 2 >= len(fragments):
            continue
        f, right = fragments[i + 1], fragments[i + 2]
        if (not f.note_ref and _DIGITS.fullmatch(f.text) and right.text[:1].isalpha()
                and left.order + 1 == f.order == right.order - 1
                and abs(left.y - right.y) <= .1 and abs(left.size - right.size) <= .1
                and 0 < .5 * left.size <= f.size <= .8 * left.size
                and max(.3 * left.size, left.size - f.size) < f.y - left.y <= .5 * left.size
                and -.1 * left.size <= f.x - left.x - left.width <= .3 * left.size
                and 0 <= right.x - f.x - f.width <= .5 * left.size
                and all(_finite_fragment(x) and writing_direction(x) == "ltr" for x in (left, f, right))):
            markers.append((f.order, f.text.strip()))
            if len(markers) > MAX_NOTE_MARKERS:
                return []
    return markers if len(markers) >= 2 else []


def _initial_endnote_references(fragments, warnings=None, *, _horizontal=None):
    """Mirror the geometry in C when the reader supplies validated horizontals."""
    if (_cnotes is not None and _horizontal is not None
            and len(fragments) <= MAX_NOTE_FRAGMENTS
            and _ENDNOTE_MARKER is _NATIVE_ENDNOTE_MARKER and _spend is _NATIVE_SPEND):
        try:
            result, warning = _cnotes.endnotes(
                _horizontal, Fragment, _ENDNOTE_MARKER,
                MAX_NOTE_GEOMETRY_CHECKS, MAX_NOTE_MARKERS)
        except Exception:
            pass
        else:
            if warning and warnings is not None:
                warnings.append(
                    "WARN: PDF 미주 기하 검사 수 한도(200000) 초과 — 미주 복원 생략"
                    if warning == 1 else "WARN: PDF 미주 표지 수 한도 초과 — 참조 복원 생략")
            return result
    return _endnote_references_python(fragments, warnings, _horizontal=_horizontal)


def _endnote_reference_runs(line, order, number, original_runs=None):
    """기존 서식·링크를 보존하면서 한 원본 조각의 run만 미주 참조로 바꾼다."""
    try:
        index = line.fragment_orders.index(order)
    except ValueError:
        return None
    original_runs = line.runs if original_runs is None else original_runs
    text = "".join(run[0] for run in original_runs)
    cursor = 0
    for segment in line.segments[:index + 1]:
        start = text.find(segment.text, cursor)
        if start < 0:
            return None
        cursor = start + len(segment.text)
    end = cursor
    result, cursor = [], 0
    for run in original_runs:
        stop = cursor + len(run[0])
        first, last = max(start, cursor), min(end, stop)
        if first < last:
            if first > cursor:
                result.append((run[0][:first - cursor],) + run[1:])
            result.append((run[0][first - cursor:last - cursor], run[1], run[2],
                           run[3] if len(run) > 3 else "", number, "endnote"))
            if last < stop:
                result.append((run[0][last - cursor:],) + run[1:])
        else:
            result.append(run)
        cursor = stop
    return result


def _definition_margins(line, label):
    """번호·구두점이 따로 그려졌으면 그 뒤 실제 첫 글자도 내어쓰기 기준이다."""
    margins = [line.left]
    prefix = ""
    for index, segment in enumerate(line.segments[:4]):
        prefix += segment.text.strip()
        if prefix not in (label, label + ".", label + ")"):
            continue
        if index + 1 < len(line.segments):
            following = line.segments[index + 1]
            if following.text.strip() not in (".", ")"):
                margins.append(following.x0)
                break
    return margins


def _bibliography_boundary(entries, begin):
    """같은 쪽에서 미주와 같은 모양으로 가운데 정렬한 참고문헌 제목을 찾는다."""
    draft, heading = entries[begin]
    for i in range(begin + 2, len(entries) - 1):
        d, line = entries[i]
        if d is not draft:
            break
        if (line.text.strip().casefold() not in ("bibliography", "참고문헌")
                or abs(line.left + line.right - heading.left - heading.right) > 2 * GEOMETRY_TOLERANCE
                or abs(line.size - heading.size) > .1 or line.y >= heading.y
                or line.left <= entries[begin + 1][1].left or entries[i + 1][1].left >= line.left):
            continue
        # 미주 구역 양쪽에 같은 독립 구분 문단이 있으면 둘 다 본문에 둔다.
        prior = entries[i - 1][1]
        if (begin and entries[begin - 1][0] is d and prior.text == entries[begin - 1][1].text
                and abs(prior.left - entries[begin - 1][1].left) <= GEOMETRY_TOLERANCE
                and entries[i - 2][1].y - prior.y > 2 * prior.size):
            return i - 1
        return i
    return None


def _two_column_endnote_section(section, references):
    """번호·들여쓰기·세로 겹침이 함께 확인된 쪽만 열 순서로 읽는다."""
    if not section or not references or set(references) != {str(i) for i in range(1, len(references) + 1)}:
        return None
    size = section[0][1].size
    pages = []
    for item in section:
        if not pages or pages[-1][0][0] is not item[0]:
            pages.append([])
        pages[-1].append(item)
    result = []
    label_lines = set()
    expected = 1
    for page in pages:
        if expected > len(references):
            break
        candidates = []
        for d, line in page:
            match = _BARE_ENDNOTE_DEFINITION.match(line.text)
            if match and abs(line.size - size) <= .15:
                candidates.append((line.left, line, int(match.group(1))))
        positions = sorted(candidates, key=lambda item: item[0])
        if len(positions) < 4:
            return None
        gaps = [(positions[i + 1][0] - positions[i][0], i) for i in range(len(positions) - 1)]
        gap, split = max(gaps)
        if gap < 8 * size:
            return None
        boundary = (positions[split][0] + positions[split + 1][0]) / 2
        columns = [[], []]
        for candidate in candidates:
            columns[candidate[0] > boundary].append(candidate)
        starts = [min((item[0] for item in col), default=0) for col in columns]
        columns = [[item for item in col if item[0] <= starts[i] + size]
                   for i, col in enumerate(columns)]
        if min(map(len, columns)) < 2:
            return None
        for column in columns:
            column.sort(key=lambda item: -item[1].y)
        ranges = [(min(item[1].y for item in col), max(item[1].y for item in col)) for col in columns]
        if min(ranges[0][1], ranges[1][1]) <= max(ranges[0][0], ranges[1][0]):
            return None
        for column in columns:
            for _x, _line, number in column:
                if number != expected:
                    return None
                label_lines.add(id(_line))
                expected += 1
        starts = [min(item[0] for item in col) for col in columns]
        page_columns = [[], []]
        for item in page:
            d, line = item
            if abs(line.size - size) > .15:
                # 쪽 바닥의 별도 쪽 번호는 미주에 포함하지 않는다.
                if line.y < d.bounds[0] + (d.bounds[1] - d.bounds[0]) * .1:
                    continue
                return None
            col = int(line.left > boundary)
            if not starts[col] - size <= line.left <= starts[col] + 3 * size:
                return None
            page_columns[col].append(item)
        for column in page_columns:
            indents = [line.left for _d, line in column if id(line) not in label_lines]
            if indents and max(indents) - min(indents) > 2 * GEOMETRY_TOLERANCE:
                return None
            result.extend(sorted(column, key=lambda item: -item[1].y))
    return (result, label_lines) if expected == len(references) + 1 else None


def detect_endnotes(drafts, dropped, first_number=1, warnings=None):
    """명시적인 문서 끝 미주 구역을 여러 페이지에 걸쳐 원자적으로 연결한다.

    제목·번호 정의·앞선 위첨자가 모두 일치해야 이동한다. 미주 뒤에
    공간을 두고 따로 배치된 발행처 문단은 본문에 남긴다.
    """
    if sum(len(g) for d in drafts for g in d.groups) > MAX_ENDNOTE_LINES:
        if warnings is not None:
            warnings.append("WARN: PDF 미주 줄 수 한도 초과 — 미주 구역 복원 생략")
        return first_number
    entries = [(d, line) for d in drafts for g in d.groups for line in g
               if id(line) not in dropped.get(d.page_number, set())]
    if sum(len(line.text) for _d, line in entries) > MAX_ENDNOTE_CHARACTERS:
        if warnings is not None:
            warnings.append("WARN: PDF 미주 문자 수 한도 초과 — 미주 구역 복원 생략")
        return first_number
    headings = [i for i, (_d, line) in enumerate(entries)
                if _ENDNOTE_HEADING.fullmatch(line.text.strip())]
    if len(headings) != 1:
        return first_number
    chapter_number = _detect_chapter_endnotes(drafts, entries, headings[0], dropped, first_number, warnings)
    if chapter_number != first_number:
        return chapter_number
    begin = headings[0]
    boundary = _bibliography_boundary(entries, begin)
    section = entries[begin + 1:boundary]
    if not section:
        return first_number
    heading_draft, heading = entries[begin]
    end_drafts = [d for d in drafts if d.page_number >= heading_draft.page_number]
    if any(d.ordered or d.rotation for d in end_drafts):
        return first_number
    references = {}
    source_lines = {}
    budget = [MAX_NOTE_GEOMETRY_CHECKS]
    for d, line in entries[:begin]:
        if not _spend(budget, len(line.fragment_orders), warnings):
            return first_number
        for order in line.fragment_orders:
            source_lines[(d.page_number, order)] = line
    marker_count = sum(len(getattr(d, "note_markers", [])) for d in drafts)
    if marker_count > MAX_NOTE_MARKERS:
        return first_number
    for d in drafts:
        for order, label in getattr(d, "note_markers", []):
            line = source_lines.get((d.page_number, order))
            if line is not None:
                references.setdefault(label, []).append((line, order))
    if len(references) > MAX_NOTE_MARKERS:
        return first_number
    ordered_section = _two_column_endnote_section(section, references)
    if ordered_section is not None:
        section, column_labels = ordered_section
    definitions = []
    bare_numbers = bool(_BARE_ENDNOTE_DEFINITION.match(section[0][1].text))
    # 같은 정의를 여러 번 인용한 경우는 명확한 미주 제목과 최초 등장 순서,
    # 서로 다른 참조 위치까지 확인한다. 일반 Notes 절은 기존의 유일성 조건을 유지한다.
    allow_repeated = (bare_numbers and heading.text.strip().casefold() != "notes"
                      and list(references) == [str(i + 1) for i in range(len(references))])
    seen_markers = set()
    for d, line in section:
        if not (all(math.isfinite(value) for value in (line.size, line.y, line.left, line.right))
                and line.size > 0 and line.direction == "ltr"):
            return first_number
        match = _ENDNOTE_DEFINITION.match(line.text)
        if ordered_section is not None and id(line) not in column_labels:
            match = None
        if bare_numbers:
            if match:
                # 일부 표지에만 마침표가 있는 경우에는 실제 번호 열과
                # 내용 열이 첫 정의의 두 열에 맞아야 한다.
                first = _definition_margins(section[0][1], "1")
                current = _definition_margins(line, match.group(1))
                if (len(first) != 2 or len(current) != 2
                        or any(abs(a - b) > GEOMETRY_TOLERANCE for a, b in zip(first, current))):
                    return first_number
            else:
                match = (_BARE_ENDNOTE_DEFINITION.match(line.text)
                         if ordered_section is None or id(line) in column_labels else None)
            if match and match.group(1) != str(len(definitions) + 1):
                return first_number
        if match:
            if len(definitions) >= MAX_NOTE_MARKERS:
                return first_number
            if any(item[0] == match.group(1) for item in definitions):
                return first_number
            refs = references.get(match.group(1), [])
            if not refs or (not allow_repeated and len(refs) != 1):
                return first_number
            for source, order in refs:
                if (id(source), order) in seen_markers:
                    return first_number
                seen_markers.add((id(source), order))
            definitions.append((match.group(1), [(d, line)]))
        else:
            if not definitions:
                return first_number
            first = definitions[-1][1][0][1]
            previous_draft, previous = definitions[-1][1][-1]
            margins = _definition_margins(first, definitions[-1][0])
            if ordered_section is not None and first.left - first.size <= line.left <= first.left + 3 * first.size:
                margins.append(line.left)
            if boundary is not None:
                body_left = references[definitions[-1][0]][0][0].left
                if first.size <= first.left - body_left <= 4 * first.size:
                    margins.append(body_left)
            # 모든 참조의 정의를 읽고 마지막 쪽에서 별도 단락으로
            # 넘어가면 발행처 글 등을 미주에 섞지 않는다.
            if (bare_numbers and len(definitions) == len(references) and d is drafts[-1]
                    and d is previous_draft and previous.y - line.y > first.size * 4
                    and line.left > max(margins) + GEOMETRY_TOLERANCE):
                break
            if (abs(line.size - first.size) > (.15 if ordered_section is not None else .1)
                    or not any(abs(line.left - left) <= GEOMETRY_TOLERANCE for left in margins)
                    or (d is previous_draft and not 0 < previous.y - line.y <= line.size * 2)):
                return first_number
            definitions[-1][1].append((d, line))
    # 구두점 없는 표지는 일반 문단과 혼동하기 쉽다. 1부터 빠짐없이 이어지는
    # 둘 이상의 정의와 앞선 위첨자 번호 집합이 맞아야 한다.
    if bare_numbers and (len(definitions) < 2 or len(definitions) != len(references)):
        return first_number
    if boundary is not None and (len(definitions) < 2 or len(references) != len(definitions)
                                 or any(label != str(i) for i, (label, _) in enumerate(definitions, 1))):
        return first_number
    planned = []
    reference_updates = {}
    for offset, (label, lines) in enumerate(definitions):
        number = first_number + offset
        for source, order in references[label]:
            if not _spend(budget, len(source.fragment_orders), warnings, "미주"):
                return first_number
            _, original = reference_updates.get(id(source), (source, source.runs))
            runs = _endnote_reference_runs(source, order, number, original)
            if runs is None:
                return first_number
            reference_updates[id(source)] = (source, runs)
        paragraphs = []
        for index, (d, line) in enumerate(lines):
            paragraph = _paragraph(line, d.page_number)
            if index == 0:
                prefix = re.match(r"^\s*\d{1,3}[.)]?\s*", paragraph.text).end()
                for run in paragraph.runs:
                    removed = min(prefix, len(run.text))
                    run.text = run.text[removed:]
                    prefix -= removed
                paragraph.runs = [r for r in paragraph.runs if r.text]
            paragraphs.append(paragraph)
        planned.append((lines, Footnote(type="endnote", paragraphs=paragraphs, number=number)))
    # 판단이 모두 끝난 뒤에만 본문과 참조를 수정한다.
    dropped.setdefault(heading_draft.page_number, set()).add(id(heading))
    for source, runs in reference_updates.values():
        source.runs = runs
    for lines, note in planned:
        lines[0][0].notes.append(note)
        for d, line in lines:
            dropped.setdefault(d.page_number, set()).add(id(line))
    return first_number + len(planned)


def _heading_key(text):
    """목차·본문·미주 제목의 대소문자와 조판 공백만 정규화한다."""
    return "".join(c for c in text.casefold() if not c.isspace())


def _detect_chapter_endnotes(drafts, entries, begin, dropped, first_number, warnings):
    """목차와 본문 제목으로 독립 확인된 장마다 번호를 재시작한다.

    단순 끝 구역과 별개로, 목차의 Notes 다음 제목이 실제 구역 끝을
    증명하고 모든 장의 연속 정의와 위첨자가 일대일인 경우만 이동한다.
    다른 크기 문단도 본문 열에 있으면 포함하며 지면 여백은 보존한다.
    """
    heading_draft, heading = entries[begin]
    # Contents와 Notes 사이의 목차에서 페이지 번호가 붙은 제목만 채택한다.
    contents = [i for i, (_d, line) in enumerate(entries[:begin])
                if _heading_key(line.text) in ("contents", "tableofcontents", "목차")]
    if len(contents) != 1:
        return first_number
    toc = []
    for _d, line in entries[contents[0] + 1:begin]:
        parts = line.text.rsplit(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[0-9]+|[ivxlcdm]+", parts[1], re.I):
            toc.append((_heading_key(parts[0]), line))
    notes_key = _heading_key(heading.text)
    positions = [i for i, (key, _line) in enumerate(toc) if key == notes_key]
    if len(positions) != 1 or positions[0] + 1 >= len(toc):
        return first_number
    toc = toc[:positions[0] + 2]
    stop_key = toc[-1][0]
    stops = [i for i in range(begin + 1, len(entries))
             if _heading_key(entries[i][1].text) == stop_key
             and abs(entries[i][1].size - heading.size) <= .1]
    if len(stops) != 1:
        return first_number
    end = stops[0]
    section = entries[begin + 1:end]
    section_pages = {d.page_number for d, _line in section}
    if any(d.ordered or d.rotation for d in drafts if d.page_number in section_pages):
        return first_number
    toc_keys = {key for key, _line in toc[:-2]}
    # 실물에서 미주 소제목과 본문 장 제목은 같은 문자열이며 크기가 다르다.
    chapter_lines = [(i, d, line, _heading_key(line.text))
                     for i, (d, line) in enumerate(section)
                     if _heading_key(line.text) in toc_keys]
    if len(chapter_lines) < 2:
        return first_number
    keys = [item[3] for item in chapter_lines]
    if len(set(keys)) != len(keys):
        return first_number
    if len(keys) > MAX_NOTE_MARKERS:
        return first_number
    candidates = {}
    for i, (d, line) in enumerate(entries[:begin]):
        candidates.setdefault(_heading_key(line.text), []).append((i, d, line))
    body_headings = {}
    for key, (_start, _d, chapter, _key) in zip(keys, chapter_lines):
        found = [item for item in candidates.get(key, []) if item[2].size > chapter.size]
        if len(found) != 1:
            return first_number
        body_headings[key] = found[0]
    if [body_headings[k][0] for k in keys] != sorted(body_headings[k][0] for k in keys):
        return first_number
    marker_count = sum(len(getattr(d, "note_markers", [])) for d in drafts)
    if marker_count > MAX_NOTE_MARKERS:
        return first_number
    if not _spend([MAX_NOTE_GEOMETRY_CHECKS],
                  sum(len(line.fragment_orders) for _d, line in entries[:begin]), warnings):
        return first_number
    source_lines = {(d.page_number, order): (i, line)
                    for i, (d, line) in enumerate(entries[:begin])
                    for order in line.fragment_orders}
    refs = []
    for d in drafts:
        for order, label in getattr(d, "note_markers", []):
            source = source_lines.get((d.page_number, order))
            if source:
                refs.append((source[0], source[1], order, label))
    planned, updates = [], {}
    for chapter_index, (start, _d, chapter, key) in enumerate(chapter_lines):
        stop = chapter_lines[chapter_index + 1][0] if chapter_index + 1 < len(chapter_lines) else len(section)
        body_start = body_headings[key][0]
        body_stop = (body_headings[keys[chapter_index + 1]][0]
                     if chapter_index + 1 < len(keys) else begin)
        references = {}
        for i, line, order, label in refs:
            if body_start < i < body_stop:
                references.setdefault(label, []).append((line, order))
        definitions = []
        body_bottoms = {}
        body_right = max((line.right for _d, line in section
                          if abs(line.size - chapter.size) <= .1), default=chapter.right)
        for d, line in section[start + 1:stop]:
            if abs(line.size - chapter.size) <= .1:
                body_bottoms[d.page_number] = min(body_bottoms.get(d.page_number, line.y), line.y)
        for index in range(start + 1, stop):
            d, line = section[index]
            if (not all(math.isfinite(v) for v in (line.size, line.y, line.left, line.right))
                    or line.direction != "ltr"):
                return first_number
            if (abs(line.size - chapter.size) > .1
                    and (line.right < chapter.left
                         or line.left < chapter.left - GEOMETRY_TOLERANCE
                         or line.left > body_right + GEOMETRY_TOLERANCE
                         or (_heading_key(re.sub(r"\d+", "", line.text)) in ("", notes_key)
                             and line.y < body_bottoms.get(d.page_number, d.bounds[0])))):
                continue
            at_bottom = line.y <= d.bounds[0] + HEADER_FOOTER_ZONE
            if (abs(line.size - chapter.size) > .1
                    and (at_bottom or line.y >= d.bounds[1] - HEADER_FOOTER_ZONE)):
                # 반복 머리말·꼬리말은 detect_running의 dropped로 이미 제외됐다.
                # 남은 여백 줄도 같은 페이지의 인접 줄과 문단이 이어지면 포함한다.
                # 불확실한 줄만 건너뛰면 미주가 잘리므로 구역 전체를 보류한다.
                neighbors = section[max(start + 1, index - 1):index]
                neighbors += section[index + 1:min(stop, index + 2)]
                if not any(other_draft is d
                           and abs(other.size - line.size) <= .1
                           and abs(other.left - line.left) <= GEOMETRY_TOLERANCE
                           and 0 < abs(other.y - line.y) <= line.size * 2
                           for other_draft, other in neighbors):
                    if at_bottom and definitions:
                        previous_draft, previous = definitions[-1][1][-1]
                        # 같은 쪽에서 미주 문단과 분리된 바닥글은 본문에 남긴다.
                        # 앞선 미주가 다른 쪽에 있으면 분리 여부를 확인할 수 없다.
                        if previous_draft is d and previous.y - line.y > line.size * 2:
                            continue
                    return first_number
            match = _ENDNOTE_DEFINITION.match(line.text)
            if match:
                label = match.group(1)
                if int(label) != len(definitions) + 1 or len(references.get(label, [])) != 1:
                    return first_number
                definitions.append((label, [(d, line)]))
            else:
                if not definitions:
                    return first_number
                previous_draft, previous = definitions[-1][1][-1]
                # 이어지는 문단의 들여쓰기는 허용하되 원래 정의의 수평 범위를 벗어나지 않는다.
                first = definitions[-1][1][0][1]
                if (line.left < chapter.left - GEOMETRY_TOLERANCE
                        or line.left > first.right
                        or (d is previous_draft and not 0 < previous.y - line.y <= line.size * 2)):
                    return first_number
                definitions[-1][1].append((d, line))
        if not definitions or set(references) != {label for label, _lines in definitions}:
            return first_number
        for label, lines in definitions:
            number = first_number + len(planned)
            source, order = references[label][0]
            runs = _endnote_reference_runs(source, order, number, updates.get(id(source)))
            if runs is None:
                return first_number
            updates[id(source)] = runs
            paragraphs = []
            for offset, (d, line) in enumerate(lines):
                paragraph = _paragraph(line, d.page_number)
                if offset == 0:
                    prefix = re.match(r"^\s*\d{1,3}[.)]\s*", paragraph.text).end()
                    for run in paragraph.runs:
                        removed = min(prefix, len(run.text))
                        run.text = run.text[removed:]
                        prefix -= removed
                    paragraph.runs = [run for run in paragraph.runs if run.text]
                paragraphs.append(paragraph)
            planned.append((source, lines, Footnote(type="endnote", paragraphs=paragraphs, number=number)))
            if len(planned) > MAX_NOTE_MARKERS:
                return first_number
    for source, lines, note in planned:
        source.runs = updates[id(source)]
        lines[0][0].notes.append(note)
        for d, line in lines:
            dropped.setdefault(d.page_number, set()).add(id(line))
    # 도입문이 있는 Notes 제목은 도입문과 함께 본문에 남긴다.
    return first_number + len(planned)
