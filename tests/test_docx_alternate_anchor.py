"""선택하지 않은 AlternateContent 갈래가 글상자 줄바꿈에 영향을 주지 않는다."""
import pytest

from dochan.ooxml.docx import DOCXReader
from dochan.output.markdown import to_markdown
from test_docx_remaining import paragraph, write_docx

MC = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
WP = 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing'


def _box(kind, text):
    return '<wp:%s><w:txbxContent>%s</w:txbxContent></wp:%s>' % (kind, paragraph(text), kind)


def _document(tmp_path, name, drawing, direct=False):
    path = tmp_path / name
    content = drawing if direct else '<w:drawing>' + drawing + '</w:drawing>'
    body = ('<w:p><w:r xmlns:mc="%s" xmlns:wp="%s">%s'
            '<w:t>after</w:t></w:r></w:p>') % (MC, WP, content)
    write_docx(path, body)
    return DOCXReader().read(str(path))


@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('direct', [False, True])
def test_unselected_fallback_anchor_cannot_change_inline_textbox(tmp_path, nested, direct):
    selected = _box('inline', 'box')
    if nested:
        selected = ('<mc:AlternateContent><mc:Choice>' + selected + '</mc:Choice>'
                    '<mc:Fallback>' + _box('anchor', 'nested fallback') + '</mc:Fallback>'
                    '</mc:AlternateContent>')
    outer_fallback = _box('inline' if nested else 'anchor', 'unused fallback')
    alternate = ('<mc:AlternateContent><mc:Choice>' + selected + '</mc:Choice>'
                 '<mc:Fallback>' + outer_fallback + '</mc:Fallback>'
                 '</mc:AlternateContent>')
    control = ('<mc:AlternateContent><mc:Choice>' + _box('inline', 'box') + '</mc:Choice>'
               '<mc:Fallback>' + _box('inline', 'unused fallback') + '</mc:Fallback>'
               '</mc:AlternateContent>')
    actual = _document(tmp_path, 'alternate.docx', alternate, direct)
    expected = _document(tmp_path, 'control.docx', control, direct)
    assert actual.sections[0].elements[0].text == expected.sections[0].elements[0].text == 'box after'
    assert to_markdown(actual) == to_markdown(expected)
    assert actual.errors == expected.errors == []


@pytest.mark.parametrize('selected_fallback', [False, True])
@pytest.mark.parametrize('direct', [False, True])
def test_selected_anchor_keeps_its_textbox_break(tmp_path, selected_fallback, direct):
    branch = _box('anchor', 'box')
    selected = ('<mc:Fallback>' + branch + '</mc:Fallback>' if selected_fallback else
                '<mc:Choice>' + branch + '</mc:Choice><mc:Fallback>' + _box('inline', 'unused') + '</mc:Fallback>')
    actual = _document(tmp_path, 'selected.docx',
                       '<mc:AlternateContent>' + selected + '</mc:AlternateContent>', direct)
    control = _document(tmp_path, 'anchor.docx', branch)
    assert actual.sections[0].elements[0].text == control.sections[0].elements[0].text == 'box\nafter'
    assert to_markdown(actual) == to_markdown(control)


def test_anchor_in_later_choice_does_not_affect_first_choice(tmp_path):
    body = ('<mc:AlternateContent><mc:Choice>' + _box('inline', 'box') + '</mc:Choice>'
            '<mc:Choice>' + _box('anchor', 'unused choice') + '</mc:Choice>'
            '<mc:Fallback>' + _box('inline', 'unused fallback') + '</mc:Fallback></mc:AlternateContent>')
    doc = _document(tmp_path, 'choices.docx', body, direct=True)
    assert doc.sections[0].elements[0].text == 'box after'
    assert doc.errors == []
