"""벡터 괘선으로 PDF 표와 셀 안의 독립 중첩 표를 복원한다."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from math import isclose
import os
import re
from typing import Dict, List, Optional, Set, Tuple

from ..conversion import Provenance
from ..model.table import Cell, Table
from . import content as _table_content, layout as _table_layout
from .content import Fragment, assemble_lines, writing_direction
from .layout import merge_lines
from .paths import MAX_SEGMENTS, Segment
from .connected_tables import SplitBudget, split_connected

MAX_PAGE_CELLS = 50_000
MAX_DOCUMENT_CELLS = 200_000
MAX_COMPONENT_LINES = 2_000
MAX_INTERSECTION_CHECKS = 2_000_000  # 가로×세로 교차 검사 상한 — 촘촘한 괘선의 CPU 폭주 방지
MAX_NESTED_DEPTH = 32
MAX_PAGE_COMPONENTS = 1_000  # 페이지당 표 후보 상한 — 부모 탐색이 후보 수²으로 자라는 것을 막는다


@dataclass
class TableCandidate:
    table: Table
    bbox: Tuple[float, float, float, float]
    fragment_orders: Set[int]
    anchor_order: int
    xs: Tuple[float, ...] = ()
    ys: Tuple[float, ...] = ()


@dataclass
class TableBudget:
    """여러 페이지가 공유하는 남은 셀 수."""
    remaining: int = MAX_DOCUMENT_CELLS


@dataclass
class _TableNode:
    bbox: Tuple[float, float, float, float]
    xs: List[float]
    ys: List[float]
    grid: List[List[Cell]]
    owners: List[int]
    boxes: Dict[int, Tuple[float, float, float, float]]
    cells: int
    parent: Optional['_TableNode'] = None
    owner_key: Optional[int] = None
    depth: int = 0
    fragment_orders: Set[int] = field(default_factory=set)
    anchor_order: int = -1
    children: List['_TableNode'] = field(default_factory=list)


def _warn(warnings, message):
    if warnings is not None and message not in warnings:
        warnings.append(message)


class _Union:
    def __init__(self, count):
        self.parents = list(range(count))
        self.sizes = [1] * count

    def find(self, item):
        while self.parents[item] != item:
            self.parents[item] = self.parents[self.parents[item]]
            item = self.parents[item]
        return item

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a == b:
            return
        if self.sizes[a] < self.sizes[b]:
            a, b = b, a
        self.parents[b] = a
        self.sizes[a] += self.sizes[b]


def _snap_runs(lines, tolerance):
    """(고정 좌표, 시작, 끝)을 군집화하고 공선 조각을 합친다."""
    clusters = []
    for line in sorted(lines):
        if not clusters or line[0] - clusters[-1][0][0] > tolerance:
            clusters.append([])
        clusters[-1].append(line)
    runs = []
    for cluster in clusters:
        coord = sum(v[0] for v in cluster) / len(cluster)
        spans = sorted((v[1], v[2]) for v in cluster)
        start, end = spans[0]
        for lo, hi in spans[1:]:
            if lo <= end + tolerance:
                end = max(end, hi)
            else:
                runs.append((coord, start, end))
                start, end = lo, hi
        runs.append((coord, start, end))
    return runs


def _components(horizontal, vertical, tolerance):
    """가로선과 세로선이 맞닿는 관계로 연결 성분을 만든다. 예산 초과 시 None."""
    union = _Union(len(horizontal) + len(vertical))
    xs = [v[0] for v in vertical]
    checks = 0
    for i, (y, left, right) in enumerate(horizontal):
        lo = bisect_left(xs, left - tolerance)
        hi = bisect_right(xs, right + tolerance)
        checks += hi - lo
        if checks > MAX_INTERSECTION_CHECKS:
            return None
        for j in range(lo, hi):
            _, bottom, top = vertical[j]
            if bottom - tolerance <= y <= top + tolerance:
                union.join(i, len(horizontal) + j)
    groups = defaultdict(lambda: ([], []))
    for i, line in enumerate(horizontal):
        groups[union.find(i)][0].append(line)
    for j, line in enumerate(vertical):
        groups[union.find(len(horizontal) + j)][1].append(line)
    return list(groups.values())


def _covered(runs, lo, hi, tolerance):
    coverage = sum(max(0, min(hi, end + tolerance) - max(lo, start - tolerance))
                   for start, end in runs)
    return coverage >= (hi - lo) * 0.5


def _rectangles(indices, cols):
    """직사각형이 아닌 연결 영역은 행별 연속 구간으로 되돌린다."""
    rows = defaultdict(list)
    for index in indices:
        r, c = divmod(index, cols)
        rows[r].append(c)
    r0, r1 = min(rows), max(rows)
    c0 = min(min(cs) for cs in rows.values())
    c1 = max(max(cs) for cs in rows.values())
    if len(indices) == (r1 - r0 + 1) * (c1 - c0 + 1):
        return [(r0, c0, r1 + 1, c1 + 1)]
    result = []
    for r, cs in sorted(rows.items()):
        start = end = min(cs)
        for c in sorted(cs)[1:]:
            if c != end + 1:
                result.append((r, start, r + 1, end + 1))
                start = c
            end = c
        result.append((r, start, r + 1, end + 1))
    return result


def _make_grid(horizontal, vertical, xs, ys, tolerance, page_number):
    rows, cols = len(ys) - 1, len(xs) - 1
    union = _Union(rows * cols)
    h_runs, v_runs = defaultdict(list), defaultdict(list)
    for coord, lo, hi in horizontal:
        h_runs[coord].append((lo, hi))
    for coord, lo, hi in vertical:
        v_runs[coord].append((lo, hi))
    for r in range(rows):
        for c in range(cols):
            index = r * cols + c
            if c + 1 < cols and not _covered(v_runs[xs[c + 1]], ys[r + 1], ys[r], tolerance):
                union.join(index, index + 1)
            if r + 1 < rows and not _covered(h_runs[ys[r + 1]], xs[c], xs[c + 1], tolerance):
                union.join(index, index + cols)
    regions = defaultdict(list)
    for i in range(rows * cols):
        regions[union.find(i)].append(i)
    provenance = Provenance(source_format='pdf', page=page_number)
    grid = [[Cell(row=r, col=c, row_span=0, col_span=0, provenance=provenance)
             for c in range(cols)] for r in range(rows)]
    owners = [None] * (rows * cols)
    boxes = {}
    for indices in regions.values():
        for r0, c0, r1, c1 in _rectangles(indices, cols):
            cell = Cell(row=r0, col=c0, row_span=r1 - r0, col_span=c1 - c0,
                        provenance=provenance)
            grid[r0][c0] = cell
            key = r0 * cols + c0
            boxes[key] = (xs[c0], ys[r1], xs[c1], ys[r0])
            for r in range(r0, r1):
                for c in range(c0, c1):
                    owners[r * cols + c] = key
    return grid, owners, boxes


def _reading_key(frag):
    direction = writing_direction(frag)
    if direction == 'ltr':
        return -frag.y, frag.x
    if direction == 'rtl':
        return frag.y, -frag.x
    if direction == 'down':
        return -frag.x, -frag.y
    return frag.x, frag.y


def _cell_lines(fragments, cache):
    """Reuse identical ordered inputs; callers only read the cached lines."""
    key = tuple(id(frag) for frag in fragments)
    if cache is not None and key in cache:
        return cache[key]
    lines = assemble_lines(sorted(fragments, key=_reading_key))
    if cache is not None:
        cache[key] = lines
    return lines


def _assign_text(grid, owners, boxes, xs, ys, fragments, page_number, breaks=None, reference_points=None,
                 line_cache=None):
    by_cell = defaultdict(list)
    cols = len(xs) - 1
    ascending_y = list(reversed(ys))
    consumed = set()
    for frag in fragments:
        x, y = (reference_points[id(frag)] if reference_points is not None
                else _reference_point(frag))
        c = bisect_right(xs, x) - 1
        r = len(ys) - 2 - (bisect_right(ascending_y, y) - 1)
        if not (0 <= c < cols and 0 <= r < len(grid)):
            continue
        key = owners[r * cols + c]
        left, bottom, right, top = boxes[key]
        if left + 0.5 <= x <= right - 0.5 and bottom + 0.5 <= y <= top - 0.5:
            by_cell[key].append(frag)
            consumed.add(frag.order)
    events = defaultdict(list)
    for key, frags in by_cell.items():
        # 읽기 순서: 줄 간 좌표 내림차순, 줄 안은 쓰기 축 순 (가로쓰기의 (-y, x) 와 같고 세로쓰기도 맞다)
        lines = _cell_lines(frags, line_cache)
        left, _, right, _ = boxes[key]
        groups = [[]]
        for line in lines:
            # 기준선이 중첩 표 윗변에 닿은 줄은 표 '위'의 줄이다 — 그 다음 줄부터 끊는다
            if groups[-1] and line.direction in ('ltr', 'rtl') and any(
                    line.y < y <= groups[-1][-1].y for y in (breaks or {}).get(key, ())):
                groups.append([])
            groups[-1].append(line)
        for group in groups:
            for block in merge_lines(group, (left + 0.5, right - 0.5)):
                events[key].append((block.y, 0, block.order, block.paragraph(page_number)))
    return consumed, events


_NUMBER = re.compile(r"[+−-]?\d[\d,]*(?:\.\d+)?%?")


def _numeric_row_rules(horizontal, vertical, xs, ys, fragments, tolerance,
                       reference_points=None, line_cache=None):
    """Split a ruled band only when three numeric columns agree on every row.

    No prose-based row inference: all text must align with the same baselines,
    and every internal column edge must be ruled across the complete band.
    """
    if (len(xs) < 4 or len(fragments) * len(ys) > MAX_INTERSECTION_CHECKS
            or len(xs) * len(ys) > MAX_PAGE_CELLS):
        return horizontal, ys
    h_runs, v_runs = defaultdict(list), defaultdict(list)
    for y, lo, hi in horizontal:
        h_runs[y].append((lo, hi))
    for x, lo, hi in vertical:
        v_runs[x].append((lo, hi))
    # Assign each fragment to its original band once, preserving input order.
    # Keep the original workload guard above: it is part of the output contract.
    bands = defaultdict(list)
    ascending_y = list(reversed(ys))
    for fragment in fragments:
        x, y = (reference_points[id(fragment)] if reference_points is not None
                else _reference_point(fragment))
        band = len(ys) - 1 - bisect_right(ascending_y, y)
        if (0 <= band < len(ys) - 1
                and ys[band + 1] + 0.5 < y < ys[band] - 0.5
                and xs[0] + 0.5 < x < xs[-1] - 0.5):
            bands[band].append((bisect_right(xs, x) - 1, fragment))
    additions = []
    for band, (top, bottom) in enumerate(zip(ys, ys[1:])):
        if (not _covered(h_runs[top], xs[0], xs[-1], tolerance)
                or not _covered(h_runs[bottom], xs[0], xs[-1], tolerance)
                or any(not _covered(v_runs[x], bottom, top, tolerance) for x in xs[1:-1])):
            continue
        columns = defaultdict(list)
        for column, fragment in bands[band]:
            columns[column].append(fragment)
        lines = [_cell_lines(columns[c], line_cache)
                 for c in range(len(xs) - 1)]
        numeric = [column for column in lines if len(column) >= 2 and all(
            line.direction == 'ltr' and line.text.split() and all(
                _NUMBER.fullmatch(word) for word in line.text.split()) for line in column)]
        if len(numeric) < 3 or len(numeric) * 2 < len(lines):
            continue
        reference = numeric[0]
        if len(reference) > 500:
            continue
        row_tolerance = min(tolerance, min(line.size for line in reference) * 0.2)
        if row_tolerance <= 0 or any(len(column) != len(reference) or any(
                abs(a.y - b.y) > row_tolerance for a, b in zip(reference, column))
                for column in numeric):
            continue
        baselines = [line.y for line in reference]
        # Labels may be empty, but a wrapped label or spanning text is ambiguous.
        if any(line.direction != 'ltr' or not any(abs(line.y - y) <= row_tolerance
                                                for y in baselines)
               for column in lines for line in column):
            continue
        boundaries = []
        for upper, lower in zip(reference, reference[1:]):
            if upper.y - lower.y < max(upper.size, lower.size) * 1.2:
                break
            boundaries.append((upper.y + lower.y + lower.size) / 2)
        else:
            additions.extend((y, xs[0], xs[-1]) for y in boundaries)
    if not additions:
        return horizontal, ys
    return horizontal + additions, sorted(set(ys) | {y for y, _, _ in additions}, reverse=True)


def _shared_extent(values, tolerance, outermost):
    """두 개 이상의 괘선이 함께 닿는 가장 바깥 좌표. 하나만 튀어나온 이상치는 무시한다."""
    ordered = sorted(values, reverse=outermost)
    for first, second in zip(ordered, ordered[1:]):
        if abs(first - second) <= tolerance:
            return first
    return None


def _extend_to_rule_extents(xs, horizontal, tolerance):
    """바깥 세로 괘선이 없는 표는 가로 괘선이 뻗은 범위까지 열 경계를 보탠다.

    개정 이력 표처럼 좌우 테두리를 생략한 표에서 첫/끝 열의 텍스트가 본문으로 새는
    것을 막는다. 선 끝 오버슈트(선 굵기 수준)는 경계로 보지 않고, 괘선 하나만 길게
    튀어나온 경우도 무시한다. 세로 방향(행)은 확장하지 않는다 — 실측 이득이 없고
    세로선 오버슈트가 본문을 표로 빨아들일 수 있다.
    """
    margin = max(6.0, 4 * tolerance)
    left = _shared_extent([h[1] for h in horizontal], tolerance, outermost=False)
    right = _shared_extent([h[2] for h in horizontal], tolerance, outermost=True)
    if left is not None and xs[0] - left > margin:
        xs.insert(0, left)
    if right is not None and right - xs[-1] > margin:
        xs.append(right)


def _inside(inner, outer):
    return (outer[0] <= inner[0] and outer[1] <= inner[1]
            and inner[2] <= outer[2] and inner[3] <= outer[3])


def _owner_region(bbox, parent):
    """네 모서리가 같은 병합 셀 영역 안에 있으면 그 소유자 키를 돌려준다."""
    left, bottom, right, top = bbox
    xs, ys = parent.xs, parent.ys
    ascending_y = list(reversed(ys))
    columns = (bisect_right(xs, left) - 1, bisect_left(xs, right) - 1)
    rows = (len(ys) - 2 - (bisect_right(ascending_y, bottom) - 1),
            len(ys) - 2 - (bisect_left(ascending_y, top) - 1))
    if any(not 0 <= col < len(xs) - 1 for col in columns):
        return None
    if any(not 0 <= row < len(ys) - 1 for row in rows):
        return None
    keys = {parent.owners[row * (len(xs) - 1) + col]
            for row in rows for col in columns}
    if len(keys) != 1:
        return None
    key = keys.pop()
    return key if _inside(bbox, parent.boxes[key]) else None


def _text_cell_count(node):
    return sum(bool(cell.text) for row in node.grid for cell in row
               if not cell.is_merged_away)


def _area(bbox):
    return (bbox[2] - bbox[0]) * (bbox[3] - bbox[1])


def _reference_axes(frag):
    scale = (frag.dir_x ** 2 + frag.dir_y ** 2) ** 0.5
    dx, dy = (frag.dir_x / scale, frag.dir_y / scale) if scale else (1.0, 0.0)
    up_x, up_y = getattr(frag, 'up_x', 0.0), getattr(frag, 'up_y', 1.0)
    up_scale = (up_x ** 2 + up_y ** 2) ** 0.5
    ux, uy = (up_x / up_scale, up_y / up_scale) if up_scale else (-dy, dx)
    return dx, dy, ux, uy


def _reference_point(frag, axes=None):
    """조각의 셀 배정 기준점 — 쓰기 축으로 폭의 절반, 글자 위쪽 축으로 크기의 0.35 만큼 이동한 점.

    위쪽 축은 텍스트 행렬의 두 번째 기저(up_x, up_y)다. 쓰기 축을 90° 돌린 벡터를 쓰면 좌우
    반사 행렬에서 부호가 뒤집힌다.
    """
    dx, dy, ux, uy = _reference_axes(frag) if axes is None else axes
    return (frag.x + dx * frag.width / 2 + ux * 0.35 * frag.size,
            frag.y + dy * frag.width / 2 + uy * 0.35 * frag.size)


def _fragment_index(fragments):
    """기준점 y 오름차순 색인 — 후보 bbox 범위의 조각만 bisect 로 잘라내기 위해 페이지당 한 번 만든다.

    기준점을 여기서 한 번만 계산해 두므로 후보마다 조각 좌표를 다시 셈하지 않는다.
    """
    points = []
    previous_key = None
    axes = None
    for frag in fragments:
        key = (frag.dir_x, frag.dir_y, getattr(frag, 'up_x', 0.0), getattr(frag, 'up_y', 1.0))
        if key != previous_key:
            axes = _reference_axes(frag)
            previous_key = key
        points.append((_reference_point(frag, axes), frag))
    points.sort(key=lambda item: item[0][1])
    return points, [point[1] for point, _ in points]


def _fragments_inside(index, bbox):
    """기준점이 bbox 안에 있는 조각 (y 는 색인으로 잘라내고 x 는 기준점으로 거른다)."""
    points, ys = index
    lo, hi = bisect_left(ys, bbox[1]), bisect_right(ys, bbox[3])
    return [frag for (x, _), frag in points[lo:hi] if bbox[0] <= x <= bbox[2]]


def _has_fragment_inside(index, bbox):
    """기준점이 bbox 안에 있는 조각이 하나라도 있는가 (조기 거부용, 첫 발견에서 멈춘다)."""
    points, ys = index
    lo, hi = bisect_left(ys, bbox[1]), bisect_right(ys, bbox[3])
    return any(bbox[0] <= x <= bbox[2] for (x, _), _ in points[lo:hi])


def _empty_form(xs, ys, cells):
    """텍스트 없이도 표로 인정하는 빈 서식 격자인가."""
    return len(xs) >= 3 and len(ys) >= 3 and cells >= 6


def _short_dash_runs(segments, tolerance, *, minimum=3, precision=1e-7):
    """같은 길이와 양의 간격이 반복되는 짧은 stroke를 모은다."""
    axes = defaultdict(set)
    for segment in segments or ():
        if segment.x0 == segment.x1:
            if 0 < segment.length < 1:
                axes[('v', segment.x0)].add((segment.y0, segment.y1))
        elif segment.y0 == segment.y1:
            if 0 < segment.length < 1:
                axes[('h', segment.y0)].add((segment.x0, segment.x1))
    result = {'h': defaultdict(list), 'v': defaultdict(list)}
    for (axis, coord), parts in axes.items():
        if len(parts) < minimum:
            continue
        run = []
        gap = None
        for lo, hi in sorted(parts):
            next_gap = lo - run[-1][1] if run else None
            equal = (run and 0 < next_gap <= tolerance
                     and isclose(hi - lo, run[0][1] - run[0][0], abs_tol=precision)
                     and (gap is None or isclose(next_gap, gap, abs_tol=precision)))
            if not equal:
                if len(run) >= minimum:
                    result[axis][coord].append((run[0][0], run[-1][1]))
                run, gap = [], None
            if run:
                gap = next_gap
            run.append((lo, hi))
        if len(run) >= minimum:
            result[axis][coord].append((run[0][0], run[-1][1]))
    return result


def _dotted_lines(short_segments, tolerance):
    """새 축은 긴 점선만 허용하고 소수 셋째 자리의 좌표 반올림을 고려한다."""
    runs = _short_dash_runs(short_segments, tolerance, minimum=8, precision=.002)
    for axis, coords in runs.items():
        for coord, spans in coords.items():
            for lo, hi in spans:
                yield axis == 'v', (coord, lo, hi)


def _flow_connectors(nested, fragments, verticals, tolerance):
    """같은 높이의 열 사이마다 화살표가 하나씩 있을 때 그 칸의 위아래만 잇는다."""
    rows = defaultdict(list)
    for box, xs, h in nested:
        if len(xs) == 2 and len(h) >= 3 and all(
                abs(lo - box[0]) <= tolerance and abs(hi - box[2]) <= tolerance for _, lo, hi in h):
            rows[tuple(y for y, _, _ in h)].append(box)
    if not rows or len(nested) * (len(fragments) + len(verticals)) > MAX_INTERSECTION_CHECKS:
        return
    for levels, boxes in rows.items():
        if len(boxes) < 3:
            continue
        bottom, top = levels[0], levels[-1]
        boxes.sort()
        links = []
        for a, b in zip(boxes, boxes[1:]):
            left, right = a[2], b[0]
            if (right - left <= tolerance or any(left + tolerance < x < right - tolerance
                    and lo < top and hi > bottom for x, lo, hi in verticals)):
                break
            gap = [f for f in fragments if f.text.strip()
                   and _inside_point(_reference_point(f), left, bottom, right, top)]
            if len(gap) != 1 or gap[0].text.strip() != '→':
                break
            x, y = _reference_point(gap[0])
            if (abs(x - (left + right) / 2) > tolerance or abs(y - (bottom + top) / 2) > gap[0].size
                    or gap[0].width > right - left):
                break
            links.extend([(False, (bottom, left, right)), (False, (top, left, right))])
        else:
            yield from links


def _inside_point(point, left, bottom, right, top):
    return left < point[0] < right and bottom < point[1] < top


def _dotted_frame(box, boxes, hs, vs, fragments, tolerance, divider=None):
    """한 셀 안의 상자 또는 짧은 표제 상자와 설명을 함께 감싸는 외곽선."""
    left, bottom, right, top = box

    def clear(lines, a, b, c, d):
        return not any(a - tolerance <= z <= c + tolerance and hi >= b - tolerance and lo <= d + tolerance
                       and (lo <= b + tolerance or hi >= d - tolerance
                            or z <= a + tolerance or z >= c - tolerance)
                       for z, lo, hi in lines)

    if not (clear(hs, bottom, left, top, right) and clear(vs, left, bottom, right, top)):
        return False
    inside = [b for b in boxes if _inside(b, box)]
    if divider is not None:
        # 제목 행 아래에 독립 격자가 통째로 들어가는 경우만 채택한다.
        if (len(inside) != 1 or not bottom + tolerance < divider < top - tolerance
                or inside[0][3] >= divider - tolerance
                or any(bottom < y < top and y >= divider - tolerance and lo < right and hi > left
                       for y, lo, hi in hs)
                or any(left < x < right and hi >= divider - tolerance and lo < top for x, lo, hi in vs)):
            return False
        return any(_inside_point(_reference_point(f), left, divider, right, top) and f.text.strip()
                   for f in fragments)
    if not inside:
        return any(_inside(box, b) for b in boxes)
    if any(b[2] - b[0] >= (right - left) / 2 for b in inside):
        return False
    # 표제 상자만 있고 설명 글이 없으면 독립된 상자들로 유지한다.
    max_x = max(b[2] for b in inside)
    return any(_inside_point(_reference_point(f), max_x, bottom, right, top) and f.text.strip()
               for f in fragments)


def _align_list_markers(fragments, frames):
    """점선 상자 안에서 글머리표와 본문 사이에 올려 찍은 원 숫자를 같은 줄에 둔다."""
    if not frames:
        return fragments
    aligned = list(fragments)
    for i in range(1, len(fragments) - 1):
        mark = fragments[i]
        if not re.fullmatch('[①-⑳❶-❿➀-➓]', mark.text) or mark.note_ref or mark.link_spans:
            continue
        prev, following = fragments[i - 1], fragments[i + 1]
        if (prev.text not in ('·', '•') or not following.text.strip()
                or prev.order + 1 != mark.order or mark.order + 1 != following.order
                or abs(prev.y - following.y) > .1 or abs(prev.size - following.size) > .1
                or not .5 * prev.size <= mark.size <= .8 * prev.size
                or not .2 * prev.size <= mark.y - prev.y <= .5 * prev.size
                or not 0 <= mark.x - prev.x - prev.width <= prev.size
                or abs(following.x - mark.x - mark.width) > mark.size * .5):
            continue
        run = prev, mark, following
        if (all(writing_direction(f) == "ltr" for f in run)
                and any(all(_inside_point(_reference_point(f), *box) for f in run) for box in frames)):
            aligned[i] = replace(mark, y=prev.y)
    return aligned


def _nested_segments(segments, short_segments, fragments, tolerance):
    """포함 관계가 확인되는 격자에 반복 점선과 화살표 칸을 보강한다."""
    if len(segments) < 4 or len(segments) + len(short_segments or ()) > MAX_SEGMENTS:
        return None
    dotted = list(_dotted_lines(short_segments, tolerance)) if short_segments and len(short_segments) >= 8 else []
    # 한 쪽에 외곽선 4개와 2행 이상의 독립 열 3개가 있어야 한다.
    flow = False
    if len(segments) >= 4 + 3 * 5:
        arrows = (f.text == '→' for f in fragments)
        flow = any(arrows) and any(arrows)
    if not (dotted or flow) or len(dotted) > MAX_COMPONENT_LINES:
        return None
    if not all(isinstance(f.text, str) for f in fragments):
        return None
    hs, vs = [], []
    for s in segments:
        if abs(s.y1 - s.y0) <= tolerance:
            hs.append(((s.y0 + s.y1) / 2, s.x0, s.x1))
        elif abs(s.x1 - s.x0) <= tolerance:
            vs.append(((s.x0 + s.x1) / 2, s.y0, s.y1))
    groups = _components(_snap_runs(hs, tolerance), _snap_runs(vs, tolerance), tolerance)
    if not groups:
        return None
    grids = []
    for h, v in groups:
        if len(h) >= 2 and len(v) >= 2:
            xs = sorted({line[0] for line in v})
            _extend_to_rule_extents(xs, h, tolerance)
            grids.append(((xs[0], h[0][0], xs[-1], h[-1][0]), xs, h))
    if not grids or len(grids) > MAX_PAGE_COMPONENTS:
        return None
    # 점선끼리만 닫힌 사각형을 만들거나 이미 중첩된 실선 표 안의 구획을
    # 나누는 경우만 허용한다. 단독 표나 밑줄에는 새 축을 만들지 않는다.
    def encloses(outer, inner):
        return (outer[0] + tolerance < inner[0] and outer[1] + tolerance < inner[1]
                and outer[2] - tolerance > inner[2] and outer[3] - tolerance > inner[3])

    boxes = [box for box, _, _ in grids]
    nested = [g for g in grids if any(encloses(other, g[0]) for other in boxes)]
    dots = [sorted(line for v, line in dotted if v == axis) for axis in (False, True)]
    groups = _components(*dots, tolerance)
    if groups is None or (len(segments) + len(boxes) + len(fragments)) * len(dotted) > MAX_INTERSECTION_CHECKS:
        return None
    additions = set(_flow_connectors(nested, fragments, vs, tolerance)) if flow else set()
    frames = []
    for h, v in groups:
        if len(h) in (2, 3) and len(v) == 2:
            left, bottom, right, top = v[0][0], h[0][0], v[1][0], h[-1][0]
            box = left, bottom, right, top
            divider = h[1][0] if len(h) == 3 else None
            if (right - left >= 30 and top - bottom >= 12
                    and all(abs(lo - left) <= tolerance and abs(hi - right) <= tolerance for _, lo, hi in h)
                    and all(abs(lo - bottom) <= tolerance and abs(hi - top) <= tolerance for _, lo, hi in v)
                    and _dotted_frame(box, boxes, hs, vs, fragments, tolerance, divider)):
                if any(_inside(box, b) for b in boxes):
                    frames.append(box)
                additions.update((False, line) for line in h)
                additions.update((True, line) for line in v)
            continue
        if not h or len(v) > 1:
            continue
        for (left, bottom, right, top), xs, solid_h in nested:
            if len(xs) < 3 or not all(bottom + tolerance < y < top - tolerance and abs(hi - right) <= tolerance
                       and all(abs(y - sy) > tolerance for sy, _, _ in solid_h)
                       for y, _, hi in h):
                continue
            if not v and abs(h[0][1] - left) <= tolerance:
                additions.add((False, h[0]))
            elif len(v) == 1 and len(h) >= 2:
                # 아래쪽 세부 행의 첫 열은 세로로 병합되고 그 위 제목은
                # 두 열에 걸친다. 꺾이는 지점에서만 윗행의 경계를 닫는다.
                x, lo, hi = v[0]
                if (left + tolerance < x < xs[1] - tolerance and abs(lo - bottom) <= tolerance
                        and abs(hi - h[-1][0]) <= tolerance and all(abs(a - x) <= tolerance for _, a, _ in h)
                        and not any(bottom + tolerance < y < hi for y, _, _ in solid_h)):
                    additions.add((True, v[0]))
                    additions.update((False, line) for line in h[:-1])
                    additions.add((False, (h[-1][0], left, right)))
    if not additions:
        return None
    extra = [Segment(z, lo, z, hi) if vertical else Segment(lo, z, hi, z)
             for vertical, (z, lo, hi) in sorted(additions)]
    return list(segments) + extra, _align_list_markers(fragments, frames)


def _supplement_rules(horizontal, vertical, xs, ys, dash_runs):
    """기존 격자 축과 범위만 보강한다. 새 축·성분·테두리를 만들지 않는다."""
    hs, vs = list(horizontal), list(vertical)
    for y in ys[1:-1]:
        for lo, hi in dash_runs['h'].get(y, ()):
            if xs[0] <= lo < hi <= xs[-1]:
                hs.append((y, lo, hi))
    for x in xs[1:-1]:
        for lo, hi in dash_runs['v'].get(x, ()):
            if ys[-1] <= lo < hi <= ys[0]:
                vs.append((x, lo, hi))
    def union_overlaps(rules):
        result = []
        for coord, lo, hi in sorted(rules):
            if result and result[-1][0] == coord and lo <= result[-1][2]:
                result[-1] = (coord, result[-1][1], max(hi, result[-1][2]))
            else:
                result.append((coord, lo, hi))
        return result

    # 좌표를 다시 snap하지 않는다. 같은 축의 겹친 구간만 합쳐 _covered가
    # 원래 괘선과 점선 보강의 동일 피복을 두 번 세지 않게 한다.
    return union_overlaps(hs), union_overlaps(vs)


def _build_tables_python(segments: List[Segment], fragments: List[Fragment], tolerance: float = 1.5,
                 page_number: Optional[int] = None, warnings: Optional[List[str]] = None,
                 budget: Optional[TableBudget] = None,
                 short_segments: Optional[List[Segment]] = None) -> List[TableCandidate]:
    """괘선 연결 성분에서 병합 셀을 갖춘 표 후보를 만든다.

    page_number/warnings/budget은 선택 인자라 기존 두 인자 호출도 가능하다.
    셀 안의 독립 괘선 성분은 해당 셀의 중첩 표로 넣는다.
    """
    horizontal, vertical = [], []
    for s in segments:
        if abs(s.y1 - s.y0) <= tolerance:
            horizontal.append(((s.y0 + s.y1) / 2, s.x0, s.x1))
        elif abs(s.x1 - s.x0) <= tolerance:
            vertical.append(((s.x0 + s.x1) / 2, s.y0, s.y1))
    horizontal = _snap_runs(horizontal, tolerance)
    vertical = _snap_runs(vertical, tolerance)
    components = []
    grouped = _components(horizontal, vertical, tolerance)
    if grouped is None:
        _warn(warnings, 'WARN: PDF 괘선 교차 검사 수 한도(2000000) 초과 — 표 생략')
        return []
    if not grouped:
        return []
    if not any(len(hs) >= 2 and len(vs) >= 2 for hs, vs in grouped):
        return []
    dash_runs = _short_dash_runs(short_segments, tolerance)
    index = _fragment_index(fragments)
    line_cache = {}
    reference_points = {id(frag): point for point, frag in index[0]}
    separated = []
    component_boxes = {}
    split_budget = SplitBudget()
    for i, (hs, vs) in enumerate(grouped):
        if len(hs) >= 2 and len(vs) >= 2:
            xs = sorted(set(v[0] for v in vs))
            _extend_to_rule_extents(xs, hs, tolerance)
            component_boxes[i] = (xs[0], min(h[0] for h in hs), xs[-1], max(h[0] for h in hs))
    for i, (hs, vs) in enumerate(grouped):
        # 독립 성분 안의 연결형은 깊이·부모 셀 채택까지 얽힌다. 그 경우는
        # 기존 경로를 유지하고 최상위 성분만 두 노드로 분리한다.
        eligible = (len(grouped) < MAX_PAGE_COMPONENTS and MAX_NESTED_DEPTH >= 1
                    and i in component_boxes and not any(
                        _inside(component_boxes[i], box)
                        for j, box in component_boxes.items() if i != j))
        split = (split_connected(hs, vs, tolerance, index, warnings=warnings,
                                 split_budget=split_budget, dash_runs=dash_runs,
                                 max_cells=budget.remaining if budget is not None else MAX_PAGE_CELLS)
                 if eligible else [(hs, vs)])
        separated.extend(split)
    if len(separated) > len(grouped):
        # 페이지의 다른 성분까지 합산하여 부모만 예약되고 자식이 탈락하는
        # 부분 적용을 막는다. 부족하면 이 페이지의 분리 전 격자를 유지한다.
        needed = 0
        for hs, vs in separated:
            if len(hs) < 2 or len(vs) < 2:
                continue
            xs = sorted(set(v[0] for v in vs))
            _extend_to_rule_extents(xs, hs, tolerance)
            needed += (len(xs) - 1) * (len(set(h[0] for h in hs)) - 1)
        if (len(separated) > MAX_PAGE_COMPONENTS or needed > MAX_PAGE_CELLS
                or (budget is not None and needed > budget.remaining)):
            separated = grouped
    for hs, vs in separated:
        if len(hs) < 2 or len(vs) < 2:
            continue
        xs, ys = sorted(set(v[0] for v in vs)), sorted(set(h[0] for h in hs), reverse=True)
        _extend_to_rule_extents(xs, hs, tolerance)
        bbox = (xs[0], ys[-1], xs[-1], ys[0])
        if bbox[2] - bbox[0] >= 8 and bbox[3] - bbox[1] >= 8:
            hs, ys = _numeric_row_rules(hs, vs, xs, ys,
                                       _fragments_inside(index, bbox), tolerance, reference_points,
                                       line_cache)
            components.append((bbox, hs, vs, xs, ys))
    components.sort(key=lambda v: -_area(v[0]))
    remaining = MAX_PAGE_CELLS
    reserved = 0  # 1단계 잠정 예약 — 실제 차감은 2단계 채택 시점에만 한다
    nodes = []
    for bbox, hs, vs, xs, ys in components:
        if len(hs) + len(vs) > MAX_COMPONENT_LINES:
            _warn(warnings, 'WARN: PDF 표 연결 성분의 선 수 한도(2000) 초과 — 표 생략')
            continue
        # 텍스트가 없는 작은 성분은 노드가 되기 전에 버린다 — 예산도 부모 탐색 비용도 쓰지 않는다
        has_text = _has_fragment_inside(index, bbox)
        if not has_text and (len(xs) < 3 or len(ys) < 3):
            continue
        if len(nodes) >= MAX_PAGE_COMPONENTS:
            _warn(warnings, 'WARN: PDF 페이지 표 후보 수 한도(1000) 초과 — 작은 후보 생략')
            break
        parent = min((node for node in nodes if _inside(bbox, node.bbox)),
                     key=lambda node: _area(node.bbox), default=None)
        owner_key = _owner_region(bbox, parent) if parent is not None else None
        if parent is not None and owner_key is None:
            continue
        # 중첩 후보는 텍스트 셀이 있거나 빈 서식 격자여야 채택되므로, 둘 다 아니면 예산을 점유하기 전에 버린다
        cells = (len(xs) - 1) * (len(ys) - 1)
        if parent is not None and not has_text and not _empty_form(xs, ys, cells):
            continue
        depth = parent.depth + 1 if parent is not None else 0
        if depth > MAX_NESTED_DEPTH:
            _warn(warnings, 'WARN: PDF 중첩 표 깊이 한도(32) 초과 — 표 생략')
            continue
        if cells > remaining - reserved:
            _warn(warnings, 'WARN: PDF 페이지 표 셀 수 한도(50000) 초과 — 표 생략')
            continue
        if budget is not None and cells > budget.remaining - reserved:
            _warn(warnings, 'WARN: PDF 문서 표 셀 수 한도(200000) 초과 — 표 생략')
            continue
        grid_hs, grid_vs = (_supplement_rules(hs, vs, xs, ys, dash_runs)
                            if has_text else (hs, vs))
        grid, owners, cell_boxes = _make_grid(grid_hs, grid_vs, xs, ys, tolerance, page_number)
        reserved += cells
        nodes.append(_TableNode(bbox, xs, ys, grid, owners, cell_boxes, cells,
                                parent, owner_key, depth))

    used_orders = set()
    result = []
    for node in sorted(nodes, key=lambda item: _area(item.bbox)):
        breaks = defaultdict(list)
        for child in node.children:
            breaks[child.owner_key].append(child.bbox[3])
        own_orders, events = _assign_text(
            node.grid, node.owners, node.boxes, node.xs, node.ys,
            [frag for frag in _fragments_inside(index, node.bbox)
             if frag.order not in used_orders],
            page_number, breaks, reference_points, line_cache)
        for child in node.children:
            events[child.owner_key].append((child.bbox[3], 1, child.anchor_order,
                                            Table(rows=child.grid)))
        for key, blocks in events.items():
            row, col = divmod(key, len(node.xs) - 1)
            node.grid[row][col].paragraphs = [block for _, _, _, block in sorted(
                blocks, key=lambda item: (-item[0], item[1], item[2]))]
        subtree_orders = own_orders.union(*(child.fragment_orders for child in node.children))
        if node.parent is None:
            keep = bool(subtree_orders) or (len(node.xs) >= 3 and len(node.ys) >= 3)
        else:
            text_cells = _text_cell_count(node)
            width = node.bbox[2] - node.bbox[0]
            height = node.bbox[3] - node.bbox[1]
            keep = (text_cells >= 1 and (text_cells >= 2 or node.cells >= 4 or
                                              (node.cells == 1 and width >= 30 and height >= 12))
                    or (text_cells == 0 and _empty_form(node.xs, node.ys, node.cells)))
        if not keep:
            # 거부된 노드의 텍스트는 상위로 돌려주고, 이미 채택된 자식은 조부모 셀(없으면 최상위)로 올린다
            used_orders.difference_update(own_orders)
            for child in node.children:
                child.parent, child.owner_key = node.parent, node.owner_key
                if node.parent is not None:
                    node.parent.children.append(child)
                else:
                    result.append(TableCandidate(Table(rows=child.grid), child.bbox,
                                                 child.fragment_orders, child.anchor_order,
                                                 tuple(child.xs), tuple(child.ys)))
            continue
        if budget is not None:
            budget.remaining -= node.cells
        node.fragment_orders = subtree_orders
        node.anchor_order = min(subtree_orders, default=-1)
        used_orders.update(own_orders)
        if node.parent is None:
            result.append(TableCandidate(Table(rows=node.grid), node.bbox,
                                         subtree_orders, node.anchor_order,
                                         tuple(node.xs), tuple(node.ys)))
        else:
            node.parent.children.append(node)
    return sorted(result, key=lambda candidate: candidate.anchor_order)


_c_build_tables = None
_CTablesBailout = None
TABLE_BACKEND = "python"
# Keep instrumentation and intentional helper replacement observable.
_TABLE_CALLBACKS = {name: globals()[name] for name in (
    '_snap_runs', '_components', '_covered', '_rectangles', '_make_grid',
    '_reading_key', '_cell_lines', '_assign_text', '_numeric_row_rules',
    '_shared_extent', '_extend_to_rule_extents', '_inside', '_owner_region',
    '_text_cell_count', '_area', '_reference_axes', '_reference_point',
    '_fragment_index', '_fragments_inside', '_has_fragment_inside', '_empty_form',
    '_short_dash_runs', '_supplement_rules', '_warn',
    'assemble_lines', 'writing_direction', 'merge_lines',
)}
if os.environ.get("DOCHAN_DISABLE_ACCEL") != "1":
    try:
        from ._ctables import build_tables as _c_build_tables, Bailout as _CTablesBailout
    except ImportError:
        pass
    else:
        TABLE_BACKEND = "c"


def build_tables(segments: List[Segment], fragments: List[Fragment], tolerance: float = 1.5,
                 page_number: Optional[int] = None, warnings: Optional[List[str]] = None,
                 budget: Optional[TableBudget] = None,
                 short_segments: Optional[List[Segment]] = None) -> List[TableCandidate]:
    """Restore a page; unsupported native inputs replay without partial state."""
    enriched = _nested_segments(segments, short_segments, fragments, tolerance)
    if enriched is not None:
        # 보강한 격자가 검사·셀 예산을 초과하면 기존 표와 예산을 온전히 유지한다.
        pending = TableBudget(budget.remaining) if budget is not None else None
        diagnostics = []
        result = _build_page(*enriched, tolerance, page_number, diagnostics, pending, short_segments)
        if not diagnostics:
            if budget is not None:
                budget.remaining = pending.remaining
            return result
    return _build_page(segments, fragments, tolerance, page_number, warnings, budget, short_segments)


def _build_page(segments, fragments, tolerance, page_number, warnings, budget, short_segments):
    native_error = False
    if (_c_build_tables is not None
            and _table_content.assemble_lines is _TABLE_CALLBACKS['assemble_lines']
            and _table_layout.merge_lines is _TABLE_CALLBACKS['merge_lines']
            and all(globals()[name] is original for name, original in _TABLE_CALLBACKS.items())
            and (warnings is None or type(warnings) is list)
            and (budget is None or type(budget) is TableBudget)):
        pending_warnings = None if warnings is None else list(warnings)
        pending_budget = None if budget is None else TableBudget(budget.remaining)
        try:
            result = _c_build_tables(segments, fragments, tolerance, page_number,
                                     pending_warnings, pending_budget, short_segments)
        except _CTablesBailout:
            pass
        except Exception:
            # Replay outside the handler: publish Python partial state and keep
            # its original exception context if the same page fails there too.
            native_error = True
        else:
            if warnings is not None:
                warnings[:] = pending_warnings
            if budget is not None:
                budget.remaining = pending_budget.remaining
            return result
    # Outside the exception handler: Python errors keep their original context.
    result = _build_tables_python(segments, fragments, tolerance, page_number,
                                  warnings, budget, short_segments)
    if native_error:
        _warn(warnings, "WARN: PDF 표 복원 C 가속 불일치 — Python 결과 사용")
    return result
