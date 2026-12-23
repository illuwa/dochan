from dochan.model.document import Document, Paragraph, Section, TextRun
from dochan.model.table import Cell, Table
from scripts.probe_pdf_nested import compare


def sample(texts, column=0, span=1):
    parent = Table(rows=[[Cell(), Cell()]])
    for text in texts:
        child = Table(rows=[[Cell(paragraphs=[Paragraph(runs=[TextRun(text)])], row_span=span)]])
        parent.rows[0][column].paragraphs.append(child)
    return Document(sections=[Section(elements=[parent])])


def test_child_matches_require_distinct_occurrences_and_keep_location_separate():
    result = compare(sample(['가 나', '가나']), sample(['가나'], column=1))
    assert result['expected'] == 2 and result['actual'] == 1
    assert result['content'] == result['spans'] == 1
    assert result['position'] == result['ordered'] == 0


def test_sibling_order_and_span_are_not_credited_for_equal_text():
    result = compare(sample(['A', 'B']), sample(['B', 'Ａ']))
    assert result['position'] == 2 and result['ordered'] == 0
    result = compare(sample(['A']), sample(['A'], span=2))
    assert result['content'] == 1 and result['spans'] == 0
    assert result['ordered'] == 0


def test_unreadable_or_empty_answer_is_not_a_successful_negative():
    doc = sample([])
    doc.errors.append('ERR: cannot read')
    assert compare(doc, sample([])) == {'excluded': 1}
    assert compare(sample([]), sample(['false']))['negative_false_positives'] == 1
