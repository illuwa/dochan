"""1pt 미만의 실제 stroke 조각도 표 분할 괘선으로 보존한다."""
from dochan.pdf.content import ContentTextExtractor
from dochan.pdf.reader import PDFReader
from test_pdf_structure import _build_pdf, _minimal_objects
from test_pdf_tables import _boxed_grid, _frag
from dochan.model.table import Table
from dochan.pdf.paths import Segment
from dochan.pdf.tables import TableBudget, build_tables


def _dots(start, end, coord, vertical=False):
    # PDF stores rounded endpoints, sometimes painting a shared edge twice.
    result = []
    for n in range(int((end - start) / .8394)):
        a = round(start + .8394 * n, 3)
        b = round(start + .8394 * n + .3597, 3)
        result.append(Segment(coord, a, coord, b) if vertical else Segment(a, coord, b, coord))
    return result


def test_dotted_frame_inside_cell_preserves_sibling_text_and_budget():
    frame = (_dots(10, 90, 20) + _dots(10, 90, 60)
             + _dots(20, 60, 10, True) + _dots(20, 60, 90, True))
    solid = _boxed_grid(0, 0, 100, 90)
    frags = [_frag('above', 20, 74), _frag('inside', 20, 38, 1), _frag('below', 20, 5, 2)]
    for strokes in (frame[:-10], frame[:50], frame[1::3]):
        plain, = build_tables(solid, frags, short_segments=strokes)
        assert not any(isinstance(b, Table) for b in plain.table.rows[0][0].paragraphs)
    budget = TableBudget(2)
    outer, = build_tables(solid, frags, short_segments=frame * 2, budget=budget)
    before, child, after = outer.table.rows[0][0].paragraphs
    assert (before.text, child.rows[0][0].text, after.text) == ('above', 'inside', 'below')
    assert outer.fragment_orders == {0, 1, 2} and budget.remaining == 0


def test_dotted_child_keeps_raised_enclosed_number_between_bullet_and_text():
    frame = (_dots(10, 90, 20) + _dots(10, 90, 60)
             + _dots(20, 60, 10, True) + _dots(20, 60, 90, True))
    solid = _boxed_grid(0, 0, 100, 90)
    marker = _frag('➋', 27, 42.4, 1, 6)
    marker.size = 6.4
    frags = [_frag('·', 20, 38, width=2), marker, _frag('항목', 33, 38, 2)]
    outer, = build_tables(solid, frags, short_segments=frame)
    child, = outer.table.rows[0][0].paragraphs
    assert ''.join(child.rows[0][0].text.split()) == '·➋항목'
    assert marker.y == 42.4


def test_dotted_outer_frame_keeps_closed_labels_with_their_body_text():
    frame = (_dots(0, 180, 0) + _dots(0, 180, 120)
             + _dots(0, 120, 0, True) + _dots(0, 120, 180, True))
    solid = _boxed_grid(8, 80, 50, 102) + _boxed_grid(8, 30, 50, 52)
    frags = [_frag('A', 14, 86), _frag('first', 56, 70, 1),
             _frag('B', 14, 36, 2), _frag('second', 56, 20, 3)]
    assert build_tables(solid, frags, short_segments=frame[:-30]) == build_tables(solid, frags)
    outer, = build_tables(solid, frags, short_segments=frame)
    a, first, b, second = outer.table.rows[0][0].paragraphs
    assert [a.rows[0][0].text, first.text, b.rows[0][0].text, second.text] == ['A', 'first', 'B', 'second']
    assert outer.fragment_orders == {0, 1, 2, 3}


def test_two_row_dotted_frame_requires_separate_title_above_inner_grid():
    frame = (_dots(0, 180, 0) + _dots(0, 180, 120)
             + _dots(0, 120, 0, True) + _dots(0, 120, 180, True))
    grid = _boxed_grid(10, 10, 170, 85, cols=3, rows=3)
    frags = [_frag('title', 15, 104), _frag('a', 20, 67, 1), _frag('b', 80, 42, 2)]
    for divider, text in [(65, frags), (95, frags[1:])]:
        assert build_tables(grid, text, short_segments=frame + _dots(0, 180, divider)) == build_tables(grid, text)
    parent, = build_tables(grid, frags, short_segments=frame + _dots(0, 180, 95))
    assert parent.table.rows[0][0].text == 'title'
    child, = parent.table.rows[1][0].paragraphs
    assert (child.row_count, child.col_count) == (3, 3)
    assert child.rows[0][0].text == 'a' and child.rows[1][1].text == 'b'
    assert parent.fragment_orders == {0, 1, 2}


def test_nested_dotted_rows_and_partial_column_preserve_spans():
    solid = _boxed_grid(0, 0, 140, 130) + _boxed_grid(10, 10, 130, 110, cols=3)
    solid.append(Segment(10, 85, 130, 85))
    dots = _dots(30, 130, 60) + _dots(30, 130, 35) + _dots(10, 60, 30, True)
    frags = [_frag(str(n), x, y, n) for n, (x, y) in enumerate(
        [(20, 94), (60, 94), (20, 69), (60, 69), (32, 45), (60, 45), (32, 18), (60, 18)])]
    outer, = build_tables(solid, frags, short_segments=dots)
    child, = outer.table.rows[0][0].paragraphs
    assert (child.row_count, child.col_count) == (4, 4)
    assert child.rows[0][0].col_span == child.rows[1][0].col_span == 2
    assert child.rows[2][0].row_span == 2
    assert [child.rows[r][1].text for r in (2, 3)] == ['4', '6']
    assert outer.fragment_orders == set(range(8))


def test_dotted_full_inner_row_only_splits_an_already_nested_grid():
    grid = _boxed_grid(10, 10, 130, 100, cols=3, rows=2)
    dots = _dots(10, 130, 32)
    frags = [_frag('A', 22, 40), _frag('B', 22, 18, 1)]
    standalone, = build_tables(grid, frags, short_segments=dots)
    assert standalone.table.row_count == 2
    outer, = build_tables(grid + _boxed_grid(0, 0, 140, 120), frags, short_segments=dots)
    child, = outer.table.rows[0][0].paragraphs
    assert child.row_count == 3
    assert [r[0].text for r in child.rows] == ['', 'A', 'B']


def test_dotted_underline_and_frame_crossing_cells_do_not_redraw_the_grid():
    grid = _boxed_grid(10, 10, 130, 100, cols=3, rows=2)
    solid = grid + _boxed_grid(0, 0, 140, 120)
    frags = [_frag('A', 22, 40), _frag('B', 22, 18, 1)]
    assert build_tables(solid, frags, short_segments=_dots(18, 120, 32)) == build_tables(solid, frags)
    frame = (_dots(20, 110, 18) + _dots(20, 110, 45)
             + _dots(18, 45, 20, True) + _dots(18, 45, 110, True))
    assert build_tables(solid, frags, short_segments=frame) == build_tables(solid, frags)


def test_dotted_child_does_not_displace_original_grid_on_budget_exhaustion():
    solid = _boxed_grid(0, 0, 140, 120) + _boxed_grid(10, 10, 130, 100, cols=3, rows=2)
    frags = [_frag('A', 22, 40), _frag('B', 22, 18, 1)]
    budget = TableBudget(7)
    assert build_tables(solid, frags, short_segments=_dots(10, 130, 32), budget=budget) == build_tables(
        solid, frags)
    assert budget.remaining == 0


def _dashed_pdf(vertical=True, irregular=False):
    content = [b'0 0 m 100 0 l 100 60 l 0 60 l h S']
    if vertical:
        content.append(b'0 30 m 100 30 l S 50 30 m 50 60 l S')
        for i in range(42):
            start = i * .72 + (i % 2 * .12 if irregular else 0)
            content.append(('50 %.2f m 50 %.2f l S' % (start, start + .36)).encode())
    else:
        content.append(b'50 0 m 50 60 l S 0 30 m 50 30 l S')
        content.extend(('%.2f 30 m %.2f 30 l S' % (50 + i * .72, 50 + i * .72 + .36)).encode()
                       for i in range(69))
    for x, y, text in [(10, 40, 'a'), (60, 40, 'b'), (10, 10, 'c'), (60, 10, 'd')]:
        content.append(('BT /F1 10 Tf %d %d Td (%s) Tj ET' % (x, y, text)).encode())
    return _build_pdf(_minimal_objects(b'\n'.join(content)))


def test_subpoint_vertical_dash_pdf_preserves_four_cells(tmp_path):
    source = tmp_path / 'vertical-dashes.pdf'
    source.write_bytes(_dashed_pdf())
    doc = PDFReader().read(str(source))
    table, = doc.find_all('table')
    assert [[cell.text for cell in row] for row in table.rows] == [['a', 'b'], ['c', 'd']]
    assert all(cell.row_span == cell.col_span == 1 for row in table.rows for cell in row)


def test_subpoint_horizontal_dash_pdf_preserves_four_cells(tmp_path):
    source = tmp_path / 'horizontal-dashes.pdf'
    source.write_bytes(_dashed_pdf(vertical=False))
    doc = PDFReader().read(str(source))
    table, = doc.find_all('table')
    assert [[cell.text for cell in row] for row in table.rows] == [['a', 'b'], ['c', 'd']]


def test_irregular_short_strokes_do_not_split_existing_merged_cell(tmp_path):
    source = tmp_path / 'irregular-short-strokes.pdf'
    source.write_bytes(_dashed_pdf(irregular=True))
    doc = PDFReader().read(str(source))
    table, = doc.find_all('table')
    assert table.rows[1][0].col_span == 2
    assert table.rows[1][0].text == 'c d'


def test_overlapping_short_and_long_rules_do_not_double_count_coverage(tmp_path):
    content = [b'0 0 m 100 0 l 100 60 l 0 60 l h S',
               b'0 30 m 100 30 l S 50 30 m 50 60 l S 50 0 m 50 8 l S',
               b'BT /F1 10 Tf 10 10 Td (left) Tj 50 0 Td (right) Tj ET']
    content.extend(('50 %.2f m 50 %.2f l S' % (i * .72, i * .72 + .36)).encode()
                   for i in range(11))
    source = tmp_path / 'overlapping-dash-support.pdf'
    source.write_bytes(_build_pdf(_minimal_objects(b'\n'.join(content))))
    doc = PDFReader().read(str(source))
    table, = doc.find_all('table')
    assert table.rows[1][0].col_span == 2
    assert table.rows[1][0].text == 'left right'


def test_zero_length_and_subpoint_diagonal_are_not_table_rules():
    content = ContentTextExtractor({}).extract_page(
        b'0 0 m 0 0 l S 1 1 m 1.36 1.36 l S 2 2 m 2 2.36 l S')
    assert not content.segments
    assert len(content.short_segments) == 1
    assert content.short_segments[0].y1 - content.short_segments[0].y0 > 0


def test_subpoint_strokes_keep_segment_budget(monkeypatch):
    from dochan.pdf import paths

    monkeypatch.setattr(paths, 'MAX_SEGMENTS', 4)
    content = ContentTextExtractor({}).extract_page(
        b' '.join(b'0 0 m 0 .36 l S' for _ in range(10)) + b' 0 0 m 100 0 l S')
    assert len(content.segments) == 1
    assert not content.short_segments
    assert not content.warnings


def test_subpoint_strokes_cannot_create_new_table_axes(tmp_path):
    content = b'0 0 m 100 0 l 100 60 l 0 60 l h S BT /F1 10 Tf 10 40 Td (text) Tj ET '
    content += b' '.join(('50 %.2f m 50 %.2f l S' % (i * .72, i * .72 + .36)).encode()
                         for i in range(84))
    source = tmp_path / 'no-established-divider.pdf'
    source.write_bytes(_build_pdf(_minimal_objects(content)))
    doc = PDFReader().read(str(source))
    table, = doc.find_all('table')
    assert (table.row_count, table.col_count) == (1, 1)


def test_short_strokes_do_not_spend_long_path_edge_budget(monkeypatch):
    from dochan.pdf import paths

    monkeypatch.setattr(paths, 'MAX_SEGMENTS', 4)
    content = ContentTextExtractor({}).extract_page(
        b'0 0 m ' + b'0 .36 l 0 0 l ' * 5 + b'100 0 l S')
    assert len(content.segments) == 1
    assert not content.short_segments
    assert not content.warnings
