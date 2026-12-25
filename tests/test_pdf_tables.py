"""PDF 괘선 표 복원과 문단 병합 회귀 테스트."""
import pytest

from dochan.pdf.content import ContentTextExtractor, Fragment
from dochan.pdf.reader import PDFReader
from test_pdf_structure import _build_pdf, _minimal_objects


def _grid(cols=2, rows=2, omit=()):
    from dochan.pdf.content import Segment

    segments = []
    for r in range(rows + 1):
        for c in range(cols):
            if ('h', r, c) not in omit:
                segments.append(Segment(c * 50, (rows - r) * 30,
                                        (c + 1) * 50, (rows - r) * 30))
    for c in range(cols + 1):
        for r in range(rows):
            if ('v', r, c) not in omit:
                segments.append(Segment(c * 50, (rows - r - 1) * 30,
                                        c * 50, (rows - r) * 30))
    return segments


def _frag(text, x, y, order=0, width=10):
    return Fragment(x, y, width, 10, text, 5, order=order)


def _boxed_grid(left, bottom, right, top, cols=1, rows=1):
    from dochan.pdf.content import Segment

    xs = [left + (right - left) * c / cols for c in range(cols + 1)]
    ys = [bottom + (top - bottom) * r / rows for r in range(rows + 1)]
    lines = [Segment(left, y, right, y) for y in ys]
    lines.extend(Segment(x, bottom, x, top) for x in xs)
    return lines


def test_nested_flow_columns_keep_centered_arrows_in_merged_cells():
    from dochan.pdf.tables import build_tables

    frame = _boxed_grid(0, 0, 240, 130)
    columns = [s for left in (10, 90, 170) for s in _boxed_grid(left, 20, left + 60, 100, rows=2)]
    frags = [_frag(text, x, y, n) for n, (text, x, y) in enumerate([
        ('a', 20, 75), ('b', 100, 75), ('c', 180, 75), ('d', 20, 30), ('e', 100, 30),
        ('f', 180, 30), ('→', 75, 56), ('→', 155, 56)])]
    # No enclosing cell, a missing connector, or other text between boxes.
    assert len(build_tables(columns, frags)) == 3
    for partial in (frags[:-1], frags + [_frag('x', 75, 30, 8)]):
        outer, = build_tables(frame + columns, partial)
        assert sum(hasattr(b, 'rows') for b in outer.table.rows[0][0].paragraphs) == 3
    outer, = build_tables(frame + columns, frags)
    table, = outer.table.rows[0][0].paragraphs
    assert [[c.text for c in r] for r in table.rows] == [['a', '→', 'b', '→', 'c'], ['d', '', 'e', '', 'f']]
    assert [c.row_span for c in table.rows[0]] == [1, 2, 1, 2, 1]
    assert outer.fragment_orders == set(range(8))


def test_full_grid_text_top_to_bottom_and_provenance():
    from dochan.pdf.tables import build_tables

    frags = [_frag(t, x, y, n) for n, (t, x, y) in enumerate(
        [('a', 10, 40), ('b', 60, 40), ('c', 10, 10), ('d', 60, 10)])]
    candidate, = build_tables(_grid(), frags, page_number=3)
    assert [[c.text for c in row] for row in candidate.table.rows] == [['a', 'b'], ['c', 'd']]
    assert candidate.fragment_orders == {0, 1, 2, 3}
    assert candidate.anchor_order == 0
    cell = candidate.table.rows[0][0]
    assert cell.provenance.page == cell.paragraphs[0].provenance.page == 3
    assert cell.provenance.source_format == 'pdf'


def test_horizontal_merged_cell_has_full_grid_placeholders():
    from dochan.pdf.tables import build_tables

    candidate, = build_tables(_grid(3, omit=(('v', 0, 1), ('v', 0, 2))),
                              [_frag('merged', 65, 40, width=40)])
    top = candidate.table.rows[0]
    assert top[0].col_span == 3
    assert top[0].text == 'merged'
    assert all(c.is_merged_away for c in top[1:])
    assert all(len(row) == 3 for row in candidate.table.rows)


def test_vertical_merge_and_l_shape_row_fallback():
    from dochan.pdf.tables import build_tables

    vertical, = build_tables(_grid(omit=(('h', 1, 0),)), [])
    assert vertical.table.rows[0][0].row_span == 2
    assert vertical.table.rows[1][0].is_merged_away
    shape, = build_tables(_grid(omit=(('h', 1, 0), ('v', 0, 1))), [])
    assert shape.table.rows[0][0].col_span == 2
    assert shape.table.rows[0][0].row_span == 1
    assert not shape.table.rows[1][0].is_merged_away


def test_jitter_and_small_gaps_snap_into_one_grid():
    from dochan.pdf.content import Segment
    from dochan.pdf.tables import build_tables

    lines = _grid()
    lines[0] = Segment(0.3, 60.3, 49.5, 60.3)
    candidate, = build_tables(lines, [])
    assert (candidate.table.row_count, candidate.table.col_count) == (2, 2)


def test_small_empty_box_dropped_but_empty_form_kept():
    from dochan.pdf.tables import build_tables

    assert build_tables(_grid(1, 1), []) == []
    assert len(build_tables(_grid(), [])) == 1


def test_grid_page_and_document_budgets_warn_and_skip():
    from dochan.pdf.tables import build_tables, TableBudget

    warnings = []
    assert build_tables(_grid(224, 224), [], warnings=warnings) == []
    assert len(warnings) == 1
    budget = TableBudget(remaining=4)
    assert len(build_tables(_grid(), [], budget=budget)) == 1
    assert build_tables(_grid(), [], budget=budget, warnings=warnings) == []
    assert any('문서' in w for w in warnings)


@pytest.mark.parametrize('first,second,expected', [
    ('대한민국', '국민이다', '대한민국국민이다'),
    ('대한민국', '제2조 목적', '대한민국\n제2조 목적'),
    ('hello world', 'again', 'hello world again'),
])
def test_wrap_merging(first, second, expected, monkeypatch):
    from dochan.pdf import layout
    from dochan.pdf.layout import merge_lines
    from dochan.pdf.spacing import SpacingModel

    monkeypatch.setattr(layout, 'load_model', lambda: SpacingModel(pairs={'국국': 0.1}))

    lines = ContentTextExtractor()._assemble_lines([
        _frag(first, 10, 100, 0, width=90), _frag(second, 10, 86, 1, width=40)])
    assert '\n'.join(p.text for p in merge_lines(lines)) == expected


def test_cell_lines_sort_by_position_and_keep_wrapped_runs():
    from dochan.pdf.tables import build_tables

    candidate, = build_tables(_grid(1, 1), [
        _frag('again', 5, 3, 0, 20), _frag('hello', 5, 17, 1, 40)])
    assert candidate.table.rows[0][0].text == 'hello again'


def _read(tmp_path, content, objects=None):
    path = tmp_path / 'table.pdf'
    path.write_bytes(_build_pdf(objects or _minimal_objects(content)))
    return PDFReader().read(str(path))


def _table_content():
    return (b'0 0 100 60 re S 50 0 m 50 60 l S 0 30 m 100 30 l S '
            b'BT /F1 10 Tf 10 40 Td (a) Tj 50 0 Td (b) Tj '
            b'-50 -30 Td (c) Tj 50 0 Td (d) Tj ET ')


def test_reader_stream_order_markdown_and_provenance(tmp_path):
    from dochan.output.markdown import to_markdown
    from dochan.model.table import Table

    doc = _read(tmp_path, b'BT /F1 10 Tf 0 100 Td (before) Tj ET '
                + _table_content() + b'BT /F1 10 Tf 0 -30 Td (after) Tj ET')
    before, table, after = doc.sections[0].elements
    assert (before.text, after.text) == ('before', 'after')
    assert isinstance(table, Table)
    assert doc.find_all('table') == [table]
    assert '| a | b |' in to_markdown(doc)
    assert table.rows[0][0].provenance.page == 1
    assert not doc.errors


def test_reader_warns_on_segment_overflow(tmp_path):
    doc = _read(tmp_path, b'0 0 m 10 0 l S ' * 20001 + b'BT (alive) Tj ET')
    assert doc.sections[0].elements[0].text == 'alive'
    assert sum('선분' in e for e in doc.errors) == 1


def test_reader_graphics_state_spans_content_parts(tmp_path):
    objects = _minimal_objects(b'q 1 0 0 1 20 100 cm BT /F1 10 Tf (left) Tj')
    objects[3] = objects[3].replace('/Contents 5 0 R', '/Contents [5 0 R 6 0 R]')
    part = b'40 0 Td (right) Tj ET Q'
    objects[6] = b'<< /Length %d >>\nstream\n%s\nendstream' % (len(part), part)
    doc = _read(tmp_path, b'', objects)
    assert [p.text for p in doc.sections[0].elements] == ['left right']


@pytest.mark.parametrize('encoding', ['/MacRomanEncoding',
                                     '<< /BaseEncoding /MacRomanEncoding >>'])
def test_macroman_quotes(tmp_path, encoding):
    objects = _minimal_objects(b'BT /F1 10 Tf <D261D3> Tj ET')
    objects[4] = '<< /Type /Font /Subtype /Type1 /Encoding %s >>' % encoding
    doc = _read(tmp_path, b'', objects)
    assert doc.sections[0].elements[0].text == '“a”'


def test_detached_nested_table_keeps_only_outer_and_consumes_text():
    from dochan.pdf.tables import build_tables
    from dochan.model.table import Table

    segments = _grid(1, 1) + _boxed_grid(10, 5, 40, 25)
    outer, = build_tables(segments, [_frag('inner', 15, 10, 7)])
    assert (outer.table.row_count, outer.table.col_count) == (1, 1)
    nested, = outer.table.rows[0][0].paragraphs
    assert isinstance(nested, Table)
    assert nested.rows[0][0].text == 'inner'
    assert outer.table.rows[0][0].text == 'inner'
    assert outer.fragment_orders == {7}


def test_detached_two_by_two_is_nested_without_duplicate_text():
    from dochan.model.table import Table
    from dochan.pdf.tables import build_tables

    fragments = [_frag('outer', 10, 40, 5)] + [
        _frag(text, x, y, order, width=5)
        for order, (text, x, y) in enumerate([
            ('A', 58, 49), ('B', 78, 49), ('C', 58, 39), ('D', 78, 39)
        ])
    ]
    outer, = build_tables(_grid() + _boxed_grid(55, 35, 95, 55, 2, 2), fragments)
    assert (outer.table.row_count, outer.table.col_count) == (2, 2)
    owner = outer.table.rows[0][1]
    nested, = owner.paragraphs
    assert isinstance(nested, Table)
    assert [[cell.text for cell in row] for row in nested.rows] == [['A', 'B'], ['C', 'D']]
    assert owner.text.count('A') == owner.text.count('B') == 1
    assert owner.text.count('C') == owner.text.count('D') == 1
    assert outer.fragment_orders == {0, 1, 2, 3, 5}
    assert outer.anchor_order == 0


def test_straddling_inner_component_is_skipped():
    from dochan.model.table import Table
    from dochan.pdf.tables import build_tables

    outer, = build_tables(_grid() + _boxed_grid(40, 35, 60, 55),
                          [_frag('left', 42, 40, 0, 4), _frag('right', 54, 40, 1, 4)])
    assert not any(isinstance(block, Table)
                   for row in outer.table.rows for cell in row for block in cell.paragraphs)
    assert outer.fragment_orders == {0, 1}


def test_inner_can_cross_placeholder_cells_of_one_merged_region():
    from dochan.model.table import Table
    from dochan.pdf.tables import build_tables

    outer, = build_tables(_grid(omit=(('v', 0, 1),))
                          + _boxed_grid(35, 35, 65, 55),
                          [_frag('merged', 40, 42, 0, 5)])
    assert outer.table.rows[0][0].col_span == 2
    assert isinstance(outer.table.rows[0][0].paragraphs[0], Table)
    assert outer.table.rows[0][0].text == 'merged'


def test_cell_paragraphs_order_text_around_nested_table():
    from dochan.model.document import Paragraph
    from dochan.model.table import Table
    from dochan.pdf.tables import build_tables

    fragments = [_frag('above', 10, 80, 3), _frag('below', 10, 10, 4)]
    fragments += [_frag('A', 30, 55, 0, 5), _frag('B', 60, 55, 1, 5)]
    outer, = build_tables(_boxed_grid(0, 0, 100, 100)
                          + _boxed_grid(20, 30, 80, 70, 2, 1), fragments)
    blocks = outer.table.rows[0][0].paragraphs
    assert [type(block) for block in blocks] == [Paragraph, Table, Paragraph]
    assert [block.text for block in blocks if isinstance(block, Paragraph)] == ['above', 'below']


def test_nested_table_breaks_otherwise_joinable_surrounding_lines():
    from dochan.model.document import Paragraph
    from dochan.model.table import Table
    from dochan.pdf.tables import build_tables

    fragments = [_frag('above', 5, 53, 0, 90),
                 _frag('inside', 30, 44, 1, 10),
                 _frag('below', 5, 36, 2, 30)]
    outer, = build_tables(_boxed_grid(0, 0, 100, 100)
                          + _boxed_grid(20, 40, 80, 52), fragments)
    blocks = outer.table.rows[0][0].paragraphs
    assert [type(block) for block in blocks] == [Paragraph, Table, Paragraph]
    assert [block.text for block in blocks if isinstance(block, Paragraph)] == ['above', 'below']


def test_two_levels_of_nesting_and_depth_cap(monkeypatch):
    from dochan.model.table import Table
    from dochan.pdf import tables

    segments = (_boxed_grid(0, 0, 200, 120, 2, 2)
                + _boxed_grid(110, 65, 190, 110, 2, 2)
                + _boxed_grid(115, 90, 145, 105))
    fragments = [_frag('middle', 155, 90, 1), _frag('deep', 120, 92, 0)]
    outer, = tables.build_tables(segments, fragments)
    middle, = [block for block in outer.table.rows[0][1].paragraphs
               if isinstance(block, Table)]
    deep, = [block for row in middle.rows for cell in row
             for block in cell.paragraphs if isinstance(block, Table)]
    assert deep.rows[0][0].text == 'deep'
    assert outer.fragment_orders == {0, 1}

    monkeypatch.setattr(tables, 'MAX_NESTED_DEPTH', 1)
    warnings = []
    capped, = tables.build_tables(segments, fragments, warnings=warnings)
    middle, = [block for block in capped.table.rows[0][1].paragraphs
               if isinstance(block, Table)]
    assert not any(isinstance(block, Table) for row in middle.rows
                   for cell in row for block in cell.paragraphs)
    assert middle.rows[0][0].text == 'deep'
    assert len(warnings) == 1 and '깊이' in warnings[0]


def test_nested_acceptance_filter_keeps_large_text_box_only():
    from dochan.model.table import Table
    from dochan.pdf.tables import build_tables

    outer, = build_tables(_boxed_grid(0, 0, 100, 100, 2, 2)
                          + _boxed_grid(55, 55, 95, 85, 2, 1), [])
    assert not any(isinstance(block, Table) for row in outer.table.rows
                   for cell in row for block in cell.paragraphs)

    large, = build_tables(_boxed_grid(0, 0, 100, 100, 2, 2)
                          + _boxed_grid(55, 55, 95, 85), [_frag('large', 60, 65, 0)])
    assert isinstance(large.table.rows[0][1].paragraphs[0], Table)

    small, = build_tables(_boxed_grid(0, 0, 100, 100, 2, 2)
                          + _boxed_grid(60, 60, 70, 70), [_frag('tiny', 60, 61, 0, 3)])
    assert small.table.rows[0][1].text == 'tiny'
    assert not any(isinstance(block, Table) for block in small.table.rows[0][1].paragraphs)


def test_nested_cells_count_toward_page_and_document_budgets(monkeypatch):
    from dochan.model.table import Table
    from dochan.pdf import tables

    segments = _grid() + _boxed_grid(55, 35, 95, 55, 2, 2)
    fragments = [_frag('inner', 60, 46, 0, 5)]
    monkeypatch.setattr(tables, 'MAX_PAGE_CELLS', 7)
    warnings = []
    outer, = tables.build_tables(segments, fragments, warnings=warnings)
    assert not any(isinstance(block, Table) for row in outer.table.rows
                   for cell in row for block in cell.paragraphs)
    assert outer.table.rows[0][1].text == 'inner'
    assert any('페이지 표 셀 수' in warning for warning in warnings)

    monkeypatch.setattr(tables, 'MAX_PAGE_CELLS', 50_000)
    budget = tables.TableBudget(remaining=8)
    outer, = tables.build_tables(segments, fragments, budget=budget)
    assert isinstance(outer.table.rows[0][1].paragraphs[0], Table)
    assert budget.remaining == 0

    rejected = tables.TableBudget(remaining=7)
    warnings = []
    outer, = tables.build_tables(segments, fragments, budget=rejected, warnings=warnings)
    assert rejected.remaining == 3
    assert outer.table.rows[0][1].text == 'inner'
    assert any('문서 표 셀 수' in warning for warning in warnings)


def test_rejected_middle_table_promotes_its_accepted_child_to_the_grandparent_cell():
    # 폭 30 미만의 1×2 틀은 거부되지만, 그 안에서 채택된 1×1 표는 버리지 않고 조부모 셀로 올린다
    from dochan.model.table import Table
    from dochan.pdf.tables import TableBudget, build_tables

    segments = (_boxed_grid(0, 0, 200, 120, 2, 2)
                + _boxed_grid(110, 65, 190, 110, 2, 1)
                + _boxed_grid(115, 85, 145, 103))
    budget = TableBudget(remaining=7)
    outer, = build_tables(segments, [_frag('deep', 120, 90, 0)], budget=budget)
    assert budget.remaining == 2  # outer 4 + deep 1 — 거부된 중간 틀은 차감하지 않는다
    assert outer.fragment_orders == {0}
    cell = outer.table.rows[0][1]
    nested = [block for block in cell.paragraphs if isinstance(block, Table)]
    assert len(nested) == 1 and nested[0].rows[0][0].text == 'deep'
    assert cell.text == 'deep'


def test_empty_component_does_not_reserve_page_budget_ahead_of_a_real_table(monkeypatch):
    # 텍스트 없는 1×40 띠(40셀)가 먼저 와도 뒤의 2×2 표(4셀)가 한도(42)에 밀려 버려지면 안 된다 (Opus 감수)
    from dochan.pdf import tables

    monkeypatch.setattr(tables, 'MAX_PAGE_CELLS', 42)
    strip = _boxed_grid(0, 200, 800, 220, 40, 1)
    warnings = []
    frags = [_frag('a', 10, 40, 0), _frag('b', 60, 40, 1)]
    candidates = tables.build_tables(strip + _grid(), frags, warnings=warnings)
    assert [c.table.row_count for c in candidates] == [2]
    assert warnings == []


def test_paragraph_whose_baseline_touches_the_nested_table_top_comes_first():
    from dochan.model.table import Table
    from dochan.pdf.tables import build_tables

    segments = _boxed_grid(0, 0, 200, 120, 2, 2) + _boxed_grid(110, 75, 190, 100, 2, 2)
    frags = [_frag('above', 115, 100, 0), _frag('in', 120, 85, 1), _frag('below', 115, 66, 2)]
    outer, = build_tables(segments, frags)
    blocks = outer.table.rows[0][1].paragraphs
    kinds = ['T' if isinstance(b, Table) else b.text for b in blocks]
    assert kinds == ['above', 'T', 'below']


def test_component_cap_drops_smallest_candidates_with_a_warning(monkeypatch):
    from dochan.pdf import tables

    monkeypatch.setattr(tables, 'MAX_PAGE_COMPONENTS', 2)
    segments, frags = [], []
    for i, size in enumerate((100, 80, 60)):
        segments += _boxed_grid(i * 300, 0, i * 300 + size, size, 2, 2)
        frags.append(_frag(f't{i}', i * 300 + 5, 5, i))
    warnings = []
    candidates = tables.build_tables(segments, frags, warnings=warnings)
    assert [c.fragment_orders for c in candidates] == [{0}, {1}]
    assert any('후보 수' in w for w in warnings)


def test_thousands_of_text_boxes_inside_one_frame_stay_fast():
    # Opus 감수: 틀 안 상자 5,000개에서 8초 — 조각을 bbox 범위로 잘라 넘기고 후보 수를 제한한다
    from conftest import assert_cpu_scaling
    from dochan.pdf.tables import build_tables

    def prepare(side):
        segments = _boxed_grid(0, 0, 1500, 1500)
        frags = []
        for r in range(side):
            for c in range(side):
                x0, y0 = 10 + c * 21, 10 + r * 21
                segments += _boxed_grid(x0, y0, x0 + 12, y0 + 12)
                frags.append(_frag('x', x0 + 1, y0 + 3, len(frags), width=6))
        return lambda: build_tables(segments, frags, warnings=[])

    outer, = prepare(70)()
    assert outer.fragment_orders == set(range(70 * 70))  # 상한 밖 상자의 텍스트도 틀 셀이 흡수한다
    # 상자 625 → 4,900개(7.8배)에 시간은 약 5배다: 표 후보를 페이지당 1,000개로 묶기 때문이다.
    # 부모 탐색이 후보 수의 제곱이라, 이 상한이 없으면 약 33배가 된다(실측).
    assert_cpu_scaling(prepare, 25, 70, 12.0)


def test_multiple_tables_share_page_budget(monkeypatch):
    from dochan.pdf import tables
    from dochan.pdf.content import Segment

    monkeypatch.setattr(tables, 'MAX_PAGE_CELLS', 4)
    shifted = [Segment(s.x0 + 200, s.y0, s.x1 + 200, s.y1) for s in _grid()]
    warnings = []
    assert len(tables.build_tables(_grid() + shifted, [], warnings=warnings)) == 1
    assert len(warnings) == 1


def test_component_line_limit_warns_before_allocating_grid():
    from dochan.pdf.tables import build_tables
    from dochan.pdf.content import Segment

    segments = [Segment(0, y * 3, 20, y * 3) for y in range(2001)]
    segments += [Segment(x, 0, x, 6000) for x in (0, 20)]
    warnings = []
    assert build_tables(segments, [], warnings=warnings) == []
    assert len(warnings) == 1 and '선 수' in warnings[0]


def test_reader_grid_limit_warns_without_losing_body(tmp_path, monkeypatch):
    from dochan.pdf import tables

    monkeypatch.setattr(tables, 'MAX_PAGE_CELLS', 3)
    doc = _read(tmp_path, _table_content())
    assert not doc.find_all('table')
    assert 'a b' in doc.sections[0].elements[0].text
    assert sum('셀 수' in e for e in doc.errors) == 1


def test_empty_form_anchor_follows_stream_before_lower_body(tmp_path):
    from dochan.model.table import Table

    doc = _read(tmp_path, b'BT /F1 10 Tf 0 100 Td (before) Tj ET '
                b'0 0 100 60 re S 50 0 m 50 60 l S 0 30 m 100 30 l S '
                b'BT /F1 10 Tf 0 -30 Td (after) Tj ET')
    before, table, after = doc.sections[0].elements
    assert (before.text, after.text) == ('before', 'after')
    assert isinstance(table, Table)


def test_heading_median_excludes_table_fonts(tmp_path):
    body = (b'BT /F1 15 Tf 0 100 Td (Title) Tj ET '
            b'BT /F1 10 Tf 0 70 Td (body) Tj ET ')
    doc = _read(tmp_path, body + _table_content().replace(b'/F1 10 Tf', b'/F1 3 Tf')
                + b'BT /F1 10 Tf 0 -30 Td (tail) Tj ET')
    paragraphs = [p for p in doc.sections[0].elements if hasattr(p, 'text')]
    assert [p.heading_level for p in paragraphs] == [1, 0, 0]


def test_table_failure_warns_and_keeps_body(tmp_path, monkeypatch):
    from dochan.pdf import reader

    def broken(*args, **kwargs):
        raise ValueError('damaged rules')

    monkeypatch.setattr(reader, 'build_tables', broken)
    doc = _read(tmp_path, b'BT /F1 10 Tf (preserved) Tj ET')
    assert doc.sections[0].elements[0].text == 'preserved'
    assert any('표' in e for e in doc.errors)


def test_zero_size_table_text_is_not_duplicated_in_body(tmp_path):
    doc = _read(tmp_path, _table_content().replace(b'/F1 10 Tf ', b''))
    assert len(doc.find_all('table')) == 1
    assert len(doc.sections[0].elements) == 1


def test_wrapped_paragraph_runs_use_exactly_one_separator():
    from dochan.pdf.layout import merge_lines

    lines = ContentTextExtractor()._assemble_lines([
        _frag('hello ', 10, 100, 0, 90), _frag(' world', 10, 86, 1, 40)])
    block, = merge_lines(lines)
    assert block.paragraph(1).text == block.text == 'hello world'


def test_open_sided_table_extends_grid_to_rule_extents():
    # 바깥 세로 괘선이 없는 표(개정 이력 표 등): 가로 괘선이 뻗은 범위까지 열을 만든다
    from dochan.pdf.tables import build_tables

    segments = _grid(3, omit=(('v', 0, 0), ('v', 1, 0), ('v', 0, 3), ('v', 1, 3)))
    frags = [_frag(t, x, y, n) for n, (t, x, y) in enumerate(
        [('연번', 10, 40), ('내용', 60, 40), ('일자', 110, 40),
         ('1', 10, 10), ('제정', 60, 10), ('2007', 110, 10)])]
    candidate, = build_tables(segments, frags)
    assert candidate.table.col_count == 3
    assert [[c.text for c in row] for row in candidate.table.rows] == [
        ['연번', '내용', '일자'], ['1', '제정', '2007']]
    assert candidate.fragment_orders == set(range(6))


def test_number_split_across_lines_is_not_a_block_marker():
    # "[개정 202" / "3.12.19.]" 처럼 줄 끝에서 잘린 숫자는 항목 표식이 아니다
    from dochan.pdf.layout import merge_lines

    ex = ContentTextExtractor()
    lines = ex._assemble_lines([
        _frag('의결한다.[개정 202', 0, 100, 0, width=200),
        _frag('3.12.19.] 다음', 0, 88, 1, width=60),
    ])
    blocks = merge_lines(lines)
    assert [b.text for b in blocks] == ['의결한다.[개정 2023.12.19.] 다음']
    lines = ex._assemble_lines([
        _frag('앞 문단이 꽉 찬 줄이다 끝', 0, 100, 0, width=200),
        _frag('2. 새 항목', 0, 88, 1, width=60),
    ])
    assert [b.text for b in merge_lines(lines)] == ['앞 문단이 꽉 찬 줄이다 끝', '2. 새 항목']


def test_repeated_content_references_are_capped_by_page_byte_budget(tmp_path, monkeypatch):
    # /Contents 배열이 같은 스트림을 수백 번 참조하면 결합 시 메모리가 곱절로 는다 — 합계 상한
    import dochan.pdf.reader as reader_mod

    monkeypatch.setattr(reader_mod, 'MAX_PAGE_CONTENT_BYTES', 120)
    content = b"BT /F1 12 Tf 72 720 Td (part) Tj ET"
    objects = _minimal_objects(content)
    objects[3] = "<< /Type /Page /Parent 2 0 R /Contents [" + " ".join(["5 0 R"] * 40) + "] >>"
    path = tmp_path / "repeat.pdf"
    path.write_bytes(_build_pdf(objects))
    doc = PDFReader().read(str(path))
    assert any('콘텐츠 합계' in e for e in doc.errors)
    assert 'part' in doc.sections[0].elements[0].text


def test_intersection_work_budget_skips_dense_rulings(monkeypatch):
    import dochan.pdf.tables as tables_mod
    from dochan.pdf.tables import build_tables

    monkeypatch.setattr(tables_mod, 'MAX_INTERSECTION_CHECKS', 10)
    warnings = []
    assert build_tables(_grid(5, 5), [], warnings=warnings) == []
    assert any('교차' in w for w in warnings)


def test_rotated_180_text_keeps_writing_direction():
    from test_pdf_layout import _mono

    content = b"-1 0 0 -1 200 700 cm BT /F1 10 Tf (a) Tj (b) Tj (c) Tj ET"
    ex = ContentTextExtractor.from_fonts({"F1": _mono()})
    assert ex.extract(content) == ["abc"]


def test_filled_polygon_rectangle_is_not_a_ruling_but_thin_one_is():
    ex = ContentTextExtractor()
    big = ex.extract_page(b"0 0 m 100 0 l 100 60 l 0 60 l h f")
    assert big.segments == []
    thin = ex.extract_page(b"0 0 m 100 0 l 100 1 l 0 1 l h f")
    assert len(thin.segments) == 2  # 긴 변만
    stroked = ex.extract_page(b"0 0 m 100 0 l 100 60 l 0 60 l h S")
    assert len(stroked.segments) == 4


def test_bowed_curves_do_not_become_rulings():
    ex = ContentTextExtractor()
    bowed = ex.extract_page(b"0 0 m 0 40 100 40 100 0 c S")
    assert bowed.segments == []
    almost_straight = ex.extract_page(b"0 0 m 30 0.2 70 0.2 100 0 c S")
    assert len(almost_straight.segments) == 1


def test_unpainted_subpaths_are_bounded_and_warn():
    # 칠하기 연산자 없이 m/l 만 반복하는 스트림이 메모리를 선형으로 먹지 않아야 한다 (Opus 감수 Critical)
    from dochan.pdf.paths import MAX_SEGMENTS, PathCollector

    collector = PathCollector()
    identity = (1, 0, 0, 1, 0, 0)
    for i in range(MAX_SEGMENTS + 50):
        collector.operate(b"m", [i, i], identity)
        collector.operate(b"l", [i + 5, i], identity)
    assert len(collector._groups) == MAX_SEGMENTS
    assert collector.warnings and '한도' in collector.warnings[0]


def test_vertical_rule_overshoot_does_not_add_a_row():
    # 세로 괘선 하나가 위로 튀어나와도 가짜 첫 행이 생겨 본문을 흡수하면 안 된다 (Opus 감수 Major)
    from dochan.pdf.content import Segment
    from dochan.pdf.tables import build_tables

    segments = _grid() + [Segment(0, 60, 0, 90)]
    frags = [_frag('바깥본문', 10, 75, 0), _frag('a', 10, 40, 1), _frag('b', 60, 40, 2),
             _frag('c', 10, 10, 3), _frag('d', 60, 10, 4)]
    candidate, = build_tables(segments, frags)
    assert candidate.table.row_count == 2
    assert 0 not in candidate.fragment_orders


def test_single_outlier_horizontal_rule_does_not_add_a_column():
    # 가로 괘선 하나만 왼쪽으로 길어도 열을 보태지 않는다 — 두 개 이상이 같은 범위에 닿아야 한다
    from dochan.pdf.content import Segment
    from dochan.pdf.tables import build_tables

    segments = [s for s in _grid() if not (s.y0 == 60 and s.x0 == 0)] + [Segment(-30, 60, 50, 60)]
    candidate, = build_tables(segments, [_frag('a', 10, 40, 0)])
    assert candidate.table.col_count == 2


def test_thin_filled_rectangle_emits_only_its_long_edges():
    ex = ContentTextExtractor()
    thin = ex.extract_page(b"0 40 20 1 re f")
    assert len(thin.segments) == 2
    assert all(s.x1 - s.x0 == 20 for s in thin.segments)


def test_wrap_merge_compares_adjacent_fragment_sizes_not_line_max():
    # 본문(14pt) 줄 끝의 작은 각주형 주석([개정 202, 9pt)이 다음 줄(3.12.19.], 9pt)과 이어져야 한다.
    # 줄의 최대 크기(14)로 비교하면 병합이 막힌다 — 인접한 조각끼리 비교한다.
    from dochan.pdf.layout import merge_lines

    frags = [Fragment(70, 565, 400, 14.0, '소집하여야 한다.', 5, order=0),
             Fragment(470, 565, 60, 9.0, '[개정 202', 4, order=1),
             Fragment(70, 549, 36, 9.0, '3.12.19.]', 4, order=2)]
    lines = ContentTextExtractor()._assemble_lines(frags)
    assert [b.text for b in merge_lines(lines)] == ['소집하여야 한다.[개정 2023.12.19.]']
    # 큰 제목 다음의 본문은 여전히 새 문단
    frags = [Fragment(70, 700, 480, 20.0, '제1장 총칙', 8, order=0),
             Fragment(70, 680, 100, 12.0, '이 규정은', 5, order=1)]
    lines = ContentTextExtractor()._assemble_lines(frags)
    assert [b.text for b in merge_lines(lines)] == ['제1장 총칙', '이 규정은']


def test_vertical_full_columns_merge_but_short_column_stays_separate():
    from dochan.pdf.layout import merge_lines

    frags = [Fragment(x, 700, width, 10, text, 5, order=order,
                      dir_x=0, dir_y=-1)
             for order, (x, width, text) in enumerate([
                 (300, 100, '가나다'), (286, 100, '라마바'), (272, 20, '끝')])]
    lines = ContentTextExtractor()._assemble_lines(frags)
    assert [line.direction for line in lines] == ['down'] * 3
    assert [block.text for block in merge_lines(lines)] == ['가나다라마바', '끝']


def test_rotated_header_reference_point_stays_in_top_left_cell(tmp_path):
    from dochan.model.table import Table

    content = (_table_content().split(b'BT')[0]
               + b'q 0 -1 1 0 42 55 cm BT /F1 10 Tf (abcd) Tj (e) Tj ET Q '
               + b'BT /F1 10 Tf 60 40 Td (R) Tj ET '
               + b'BT /F1 10 Tf 10 10 Td (B) Tj ET')
    doc = _read(tmp_path, content)
    table, = doc.sections[0].elements
    assert isinstance(table, Table)
    assert [[cell.text for cell in row] for row in table.rows] == [
        ['abcde', 'R'], ['B', '']]
    assert not doc.errors


def test_empty_nested_candidate_is_rejected_before_reserving_budget(monkeypatch):
    # 텍스트 없는 2×2 안쪽 상자(4셀)가 예산을 잠정 점유해 뒤의 진짜 표를 밀어내면 안 된다 (codex 리뷰)
    from dochan.pdf import tables

    monkeypatch.setattr(tables, 'MAX_PAGE_CELLS', 9)
    segments = (_boxed_grid(0, 0, 200, 120, 2, 2) + _boxed_grid(110, 65, 190, 115, 2, 2)
                + _boxed_grid(300, 0, 340, 20, 2, 1))
    frags = [_frag('a', 10, 100, 0), _frag('b', 305, 5, 1)]
    warnings = []
    candidates = tables.build_tables(segments, frags, warnings=warnings)
    assert sorted(c.table.row_count * c.table.col_count for c in candidates) == [2, 4]
    assert warnings == []


def test_empty_form_grid_inside_an_empty_frame_is_promoted_to_top_level():
    # 봉투 서식처럼 텍스트 없는 1×1 틀 안의 빈 2×5 격자: 틀은 거부돼도 격자는 살아남아야 한다
    from dochan.pdf.tables import build_tables

    segments = _boxed_grid(100, 370, 510, 520) + _boxed_grid(130, 410, 480, 480, 5, 2)
    # 틀 바로 위(윗변 밖)의 텍스트는 틀 안이 아니다
    frags = [_frag('바깥', 200, 525, 0, width=20)]
    candidates = build_tables(segments, frags)
    assert [(c.table.row_count, c.table.col_count) for c in candidates] == [(2, 5)]
    assert candidates[0].fragment_orders == set()


def test_upside_down_text_just_above_a_box_top_is_assigned_to_the_box():
    # 180° 텍스트는 기준점이 기준선 아래로 내려간다 — y=103 조각의 기준점(99.5)이 상단 100 안이다
    from dochan.pdf.tables import build_tables

    frag = Fragment(60, 103, 20, 10, 'flip', 5, order=0, dir_x=-1.0, dir_y=0.0, up_x=0.0, up_y=-1.0)
    candidate, = build_tables(_boxed_grid(0, 0, 100, 100), [frag])
    assert candidate.table.rows[0][0].text == 'flip'


def test_diagonal_fragment_inside_a_box_is_found():
    from dochan.pdf.tables import _fragment_index, _fragments_inside

    frag = Fragment(20, 90, 200, 10, 'slant', 5, order=0, dir_x=0.866, dir_y=0.5, up_x=-0.5, up_y=0.866)
    index = _fragment_index([frag])
    assert _fragments_inside(index, (0, 100, 400, 300)) == [frag]


def test_mirrored_text_reference_point_uses_the_text_y_axis():
    # 좌우 반사 [-1 0 0 1]: 쓰기 축은 왼쪽, 수직축은 여전히 위 → 기준선 48 의 글자는 경계 50 위의 셀에 속한다
    from dochan.pdf.tables import build_tables

    frag = Fragment(70, 48, 20, 10, 'mirror', 5, order=0, dir_x=-1.0, dir_y=0.0, up_x=0.0, up_y=1.0)
    candidate, = build_tables(_grid(cols=2, rows=2), [frag])  # 행 경계 y=30 (0..60 을 두 행으로)
    assert candidate.table.rows[0][1].text == 'mirror'


def test_vertical_columns_inside_a_cell_keep_reading_order():
    # 글자마다 Tj 를 쓰는 세로 두 열(오른쪽 열 먼저)이 셀 안에서 글자 단위로 흩어지면 안 된다 (Opus 감수)
    from dochan.pdf.tables import build_tables

    frags = []
    n = 0
    for col_x, text in ((80, '가나다'), (66, '라마바')):
        for i, ch in enumerate(text):
            frags.append(Fragment(col_x, 95 - 12 * i, 12, 10, ch, 5, order=n, dir_x=0.0, dir_y=-1.0,
                                  up_x=1.0, up_y=0.0))
            n += 1
    candidate, = build_tables(_boxed_grid(0, 0, 100, 100), frags)
    # 오른쪽 열 → 왼쪽 열 순서로 읽히고, 꽉 찬 두 열은 한 문단으로 이어진다
    assert [p.text for p in candidate.table.rows[0][0].paragraphs] == ['가나다라마바']
