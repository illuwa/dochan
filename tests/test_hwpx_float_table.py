"""HWPX 떠 있는 표(treatAsChar=0)는 문단을 자르지 않는다.

정답: 같은 이름의 HWP 리더는 표 앞뒤 글자를 한 문단으로 낸다(공개 SQUARE
2건 — 3-09월_교육_통합_2023, 3-10월_교육_통합_2022). 표는 문단 끝에 대기
목록으로 나가므로 요소 순서는 문단 → (각주 등 대기 항목) → 표 가 된다.
"""
import os
import zipfile
from pathlib import Path

import pytest

from dochan import Dochan
from dochan.hwpx.parser import HWPXParser
from dochan.model.document import Paragraph
from dochan.model.table import Table


NS = ('xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
      'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
      'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core" '
      'xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head"')


def _document(tmp_path, paragraph, name="float-table.hwpx"):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/header.xml", '<hh:head %s/>' % NS)
        archive.writestr("Contents/section0.xml", '<hs:sec %s>%s</hs:sec>' % (NS, paragraph))
        archive.writestr("Contents/content.hpf", '<package><manifest/></package>')
    return HWPXParser().parse(path)


def _table(treat_as_char=None):
    pos = ('<hp:pos treatAsChar="%s" flowWithText="1"/>' % treat_as_char
           if treat_as_char is not None else '')
    return ('<hp:tbl rowCnt="1" colCnt="1">%s<hp:tr><hp:tc>'
            '<hp:subList><hp:p><hp:run><hp:t>칸</hp:t></hp:run></hp:p></hp:subList>'
            '<hp:cellAddr rowAddr="0" colAddr="0"/><hp:cellSpan rowSpan="1" colSpan="1"/>'
            '</hp:tc></hp:tr></hp:tbl>') % pos


def _types_and_text(elements):
    return [(type(item), item.text if isinstance(item, Paragraph) else "")
            for item in elements]


def test_floating_table_inside_sentence_keeps_one_paragraph(tmp_path):
    body = ('<hp:p><hp:run><hp:t>앞</hp:t>%s<hp:t>뒤</hp:t></hp:run></hp:p>'
            % _table("0"))
    elements = _document(tmp_path, body).sections[0].elements
    assert _types_and_text(elements) == [(Paragraph, "앞뒤"), (Table, "")]


def test_inline_table_still_splits_paragraph(tmp_path):
    # 회귀 대상: treatAsChar=1(글자처럼 취급)은 기존 분할을 유지한다.
    body = ('<hp:p><hp:run><hp:t>앞</hp:t>%s<hp:t>뒤</hp:t></hp:run></hp:p>'
            % _table("1"))
    elements = _document(tmp_path, body).sections[0].elements
    assert _types_and_text(elements) == [
        (Paragraph, "앞"), (Table, ""), (Paragraph, "뒤")]


def test_table_without_pos_keeps_split(tmp_path):
    # pos 속성이 없으면 기본 동작(분할)을 유지한다 — 명세 기본값을 추정하지 않는다.
    body = ('<hp:p><hp:run><hp:t>앞</hp:t>%s<hp:t>뒤</hp:t></hp:run></hp:p>'
            % _table())
    elements = _document(tmp_path, body).sections[0].elements
    assert _types_and_text(elements) == [
        (Paragraph, "앞"), (Table, ""), (Paragraph, "뒤")]


def test_floating_table_only_paragraph_still_emits_table(tmp_path):
    body = '<hp:p><hp:run>%s</hp:run></hp:p>' % _table("0")
    elements = _document(tmp_path, body).sections[0].elements
    assert _types_and_text(elements) == [(Table, "")]


def test_floating_table_after_whitespace_keeps_table_first(tmp_path):
    # 표 앞에 공백 런만 있으면 그 공백은 패딩일 뿐이다. HWP/PDF 정답(공개
    # 보도자료 156781661 — 떠 있는 표 아래에 뒤 글자)은 표를 먼저 내고 뒤
    # 글자를 내므로 defer 하지 않는다. 공백 문단 자체는 텍스트가 없어 버려진다.
    body = ('<hp:p><hp:run><hp:t> </hp:t>%s<hp:t>뒤</hp:t></hp:run></hp:p>'
            % _table("0"))
    elements = _document(tmp_path, body).sections[0].elements
    assert _types_and_text(elements) == [(Table, ""), (Paragraph, "뒤")]



def test_floating_table_keeps_deferred_encounter_order(tmp_path):
    # 각주(대기 항목)가 표 앞에 나오면 각주가 표보다 먼저 나간다 — HWP 요소
    # 순서(문단 → 각주 → 표)과 같다. 각주 참조 마커 런([1])은 문단 텍스트에
    # 남는다(HWP 바이너리 리더의 각주 마커 규약과 동일).
    footnote = ('<hp:ctrl><hp:footNote footnoteType="EXTENSION" id="1">'
                '<hp:subList><hp:p><hp:run><hp:t>각주</hp:t></hp:run></hp:p>'
                '</hp:subList></hp:footNote></hp:ctrl>')
    body = ('<hp:p><hp:run><hp:t>앞</hp:t>%s<hp:t>중</hp:t>%s<hp:t>뒤</hp:t>'
            '</hp:run></hp:p>') % (footnote, _table("0"))
    elements = _document(tmp_path, body).sections[0].elements
    kinds = [type(item).__name__ for item in elements]
    texts = [item.text if isinstance(item, Paragraph) else "" for item in elements]
    assert kinds[0] == 'Paragraph' and texts[0] == "앞[1]중뒤"
    assert kinds[1:] == ['Footnote', 'Table']


def test_floating_table_in_cell_keeps_cell_paragraph(tmp_path):
    body = ('<hp:p><hp:run><hp:tbl rowCnt="1" colCnt="1">'
            '<hp:pos treatAsChar="0"/><hp:tr><hp:tc>'
            '<hp:subList><hp:p><hp:run><hp:t>셀 앞</hp:t>%s<hp:t>셀 뒤</hp:t></hp:run></hp:p>'
            '</hp:subList><hp:cellAddr rowAddr="0" colAddr="0"/>'
            '<hp:cellSpan rowSpan="1" colSpan="1"/></hp:tc></hp:tr></hp:tbl>'
            '</hp:run></hp:p>') % ('<hp:equation><hp:script>x</hp:script></hp:equation>',)
    doc = _document(tmp_path, body)
    table = doc.sections[0].elements[0]
    assert isinstance(table, Table)


def _find_sentence_paragraph(doc, needle):
    for section in doc.doc.sections:
        for element in section.elements:
            text = getattr(element, 'text', '') or ''
            if needle in text and isinstance(element, Paragraph):
                return text
    return None


@pytest.mark.parametrize('stem', ['3-09월_교육_통합_2023', '3-10월_교육_통합_2022'])
def test_public_square_float_table_matches_hwp_paragraph(stem):
    """공개 SQUARE 2건: HWPX 문단이 같은 이름의 HWP 정답과 글자까지 일치한다."""
    root = os.environ.get('DOCHAN_CORPUS')
    if not root:
        pytest.skip('DOCHAN_CORPUS is unset')
    hwp_path = Path(root) / 'hwp-public' / 'hwp' / (stem + '.hwp')
    hwpx_path = Path(root) / 'hwp-public' / 'hwpx' / (stem + '.hwpx')
    if not (hwp_path.exists() and hwpx_path.exists()):
        pytest.skip('public square float-table pair is unavailable')
    hwp = Dochan(str(hwp_path))
    hwpx = Dochan(str(hwpx_path))
    expected = _find_sentence_paragraph(hwp, '표준정규분포표를')
    actual = _find_sentence_paragraph(hwpx, '표준정규분포표를')
    assert expected is not None and len(expected) > 100
    assert actual == expected