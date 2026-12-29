"""XLS 읽기와 공통 출력·모델 계층의 빠른 경로가 일반 경로와 같은 결과를 내는지 확인한다."""
import struct

import pytest

from dochan.model.document import Document, Paragraph, Section, TextRun
from dochan.model.equation import Equation
from dochan.model.header_footer import Footnote
from dochan.model.table import Cell, Table, flatten_block_texts
from dochan.office_binary import xls
from dochan.output.markdown import _cell_text, to_markdown


def _cell(*runs):
    return Cell(paragraphs=[Paragraph(runs=list(runs))])


@pytest.mark.parametrize('run, expected', [
    (TextRun('a|b\nc\t\rd'), 'a\\|b c d'),
    (TextRun('\r'), ''),
    (TextRun(''), ''),
    (TextRun('굵게', bold=True), '굵게'),
    (TextRun('x', link='https://e.org'), '[x](https://e.org)'),
    (TextRun('', link='https://e.org'), ''),
    (TextRun('1', note_ref=3), '[^3]'),
    (TextRun('', equation=Equation(latex_override='a|b')), '$a\\|b$'),
])
def test_single_run_cell_markdown(run, expected):
    assert _cell_text(_cell(run)) == expected
    # 빈 런을 덧붙이면 일반 경로를 탄다.
    assert _cell_text(_cell(run, TextRun('', bold=not run.bold))) == expected


def test_table_markdown_pads_rows_and_blanks_merged_cells():
    merged = _cell(TextRun('가림'))
    merged.col_span = 0
    nested = Cell(paragraphs=[Table(rows=[[_cell(TextRun('n1')), _cell(TextRun('n2'))]])])
    table = Table(rows=[[_cell(TextRun('a')), merged, nested], [_cell(TextRun('b'))]])
    doc = Document(sections=[Section(elements=[table])])
    assert to_markdown(doc) == '| a |  | n1 / n2 |\n| --- | --- | --- |\n| b |  |  |'


def test_text_properties_match_general_path_and_return_exact_str():
    value = xls._NumericString('1.5', 1.5, '0.0')
    for runs in ([], [TextRun(value)], [TextRun('a'), TextRun(value)]):
        paragraph = Paragraph(runs=runs)
        cell = Cell(paragraphs=[paragraph])
        assert paragraph.text == ''.join(run.text for run in runs)
        assert cell.text == '\n'.join(flatten_block_texts(cell.paragraphs))
        assert type(paragraph.text) is type(cell.text) is str
    note = Cell(paragraphs=[Footnote(paragraphs=[Paragraph(runs=[TextRun('각주')])])])
    assert note.text == ''


def test_find_all_visits_shared_paragraphs_and_equations_once():
    equation = Equation(latex_override='x')
    paragraph = Paragraph(runs=[TextRun(equation=equation), TextRun(equation=equation)])
    note = Footnote(type='endnote', paragraphs=[paragraph])
    table = Table(rows=[[Cell(paragraphs=[paragraph, note])]], caption=[paragraph])
    doc = Document(sections=[Section(elements=[table, paragraph])])
    assert doc.find_all('paragraph') == [paragraph]
    assert doc.find_all('equation') == [equation]
    assert doc.find_all('endnote') == [note] and doc.find_all('footnote') == []


@pytest.mark.parametrize('col, letters', [(0, 'A'), (25, 'Z'), (26, 'AA'), (255, 'IV'), (256, 'IW'), (510, 'SQ')])
def test_cell_references_inside_and_outside_the_column_table(col, letters):
    assert xls._cell_ref(4, col) == letters + '5'
    base = min(col, 255)
    assert xls._formula_cell_ref(4, 0xC000 | base, 1, col - base) == letters + '6'
    if col < 256:
        assert xls._formula_cell_ref(4, col, 9, 9) == '$' + letters + '$5'


def test_formula_reference_before_the_grid_is_an_error():
    assert xls._formula_cell_ref(0, 0x8000, -1) == '#REF!'
    assert xls._formula_cell_ref(0, 0x4000, 0, -1) == '#REF!'


def test_formula_operator_and_reference_tokens():
    ref = b'\x44' + struct.pack('<HH', 0, 0xC001)
    number = b'\x1e' + struct.pack('<H', 7)
    assert xls._decode_formula_token_stream(ref + number + b'\x0a') == 'B1<=7'
    for tokens, message in ((ref + b'\x03', 'operator argument stack underflow'),
                            (ref[:3], 'unsupported or truncated token 0x24')):
        errors = []
        assert xls._decode_formula_token_stream(tokens, errors=errors) == ''
        assert errors == ['WARN: XLS formula ' + message + '; expression omitted']


@pytest.mark.parametrize('flags, encoded', [(0, b'caf\xe9'), (1, 'a\U0001f600b'.encode('utf-16le'))])
def test_sst_string_is_the_same_when_split_by_continue(flags, encoded):
    width = 2 if flags else 1
    record = struct.pack('<HB', len(encoded) // width, flags) + encoded
    expected = encoded.decode('utf-16le' if flags else 'cp1252')
    whole = xls._read_sst_string(xls._SegmentReader([record]))
    assert whole == expected and type(whole) is str
    for cut in range(3 + width, len(record), width):
        reader = xls._SegmentReader([record[:cut], bytes([flags]) + record[cut:]])
        assert xls._read_sst_string(reader) == expected
    damaged = xls._read_sst_string(xls._SegmentReader([record[:-width]]))
    assert damaged.damaged and damaged.format_runs == []


def test_sst_rich_runs_and_truncated_extension_are_kept():
    runs = struct.pack('<HH', 1, 2)
    record = struct.pack('<HBHI', 2, 0x0C, 1, 4) + b'ab' + runs
    whole = xls._read_sst_string(xls._SegmentReader([record + b'\0' * 4]))
    assert (whole, whole.format_runs, whole.damaged) == ('ab', [(1, 2)], False)
    assert xls._read_sst_string(xls._SegmentReader([record])).damaged
