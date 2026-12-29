"""HWPX 순회 최적화가 예산·제목·수식 판정 결과를 바꾸지 않는지 고정한다."""
import pytest

from dochan.hwpx import parser as hwpx
from dochan.hwpx import revisions
from dochan.utils import safe_xml as xml

HP = hwpx.NS['hp']
BIG = {'bold': False, 'italic': False, 'underline': False, 'strikeout': False,
       'superscript': False, 'subscript': False, 'size_pt': 20.0}


def _section(body):
    return ('<sec xmlns:hp="' + HP + '" xmlns:x="urn:other">' + body + '</sec>').encode()


def _p(body):
    return '<hp:p><hp:run charPrIDRef="1">' + body + '</hp:run></hp:p>'


def _parse(body, **state):
    parser = hwpx.HWPXParser()
    parser._char_shapes_by_id[1] = BIG
    for name, value in state.items():
        setattr(parser, name, value)
    return parser, parser._parse_section_xml(_section(body)).elements


def _switch(body):
    return ('<hp:switch><hp:case required-namespace="unknown">' + _p('<hp:t>hidden</hp:t>') * 5
            + '</hp:case><hp:default>' + body + '</hp:default></hp:switch>')


def test_tag_cache_is_bounded_and_recovers_from_hostile_names():
    tags = pytest.importorskip('dochan.hwpx.tags')
    calls = []
    cache = tags.TagCache(lambda tag: calls.append(tag) or tag)
    long_name = 'x' * (tags.MAX_CACHED_TAG_LENGTH + 1)
    for index in range(tags.MAX_CACHED_TAGS * 2 + 5):
        cache['tag%d' % index]
        assert len(cache) <= tags.MAX_CACHED_TAGS
    assert cache[long_name] == long_name and long_name not in cache
    assert cache[xml.Comment] is xml.Comment and xml.Comment not in cache
    del calls[:]
    assert [cache['run'], cache['run']] == ['run', 'run'] and calls == ['run']


@pytest.mark.parametrize('wrap', [str, _switch])
@pytest.mark.parametrize('spare', [-1, 0, 1])
def test_body_budget_boundary_with_and_without_switch(wrap, spare):
    body = wrap(_p('<hp:t>A</hp:t>') + '<!--c-->' + _p(
        '<hp:ctrl><hp:footNote><hp:subList>' + _p('<hp:t>B</hp:t>') + '</hp:subList></hp:footNote></hp:ctrl>'))
    # 문단 3개와 각주(2자리)
    parser, _ = _parse(body, _body_nodes_remaining=5 + spare)
    assert parser._body_budget_exceeded is (spare < 0)
    assert len(parser.errors) == (spare < 0)
    assert 'hidden' not in parser._body_tail.getvalue()
    if spare >= 0:
        assert parser._body_nodes_remaining == spare


@pytest.mark.parametrize('wrap', [str, _switch])
def test_equation_is_inline_only_beside_text(wrap):
    equation = '<hp:equation><hp:pos treatAsChar="1"/><hp:script>a</hp:script></hp:equation>'
    _, elements = _parse(wrap(_p('<hp:t>x</hp:t>' + equation)))
    assert [type(e).__name__ for e in elements] == ['Paragraph']
    _, elements = _parse(wrap(_p(equation)))
    assert [type(e).__name__ for e in elements] == ['Equation']


def test_font_heading_uses_exact_hp_cell_ancestor():
    text = _p('<hp:t>big</hp:t>')

    def table(cell, inner):
        return _p('<hp:tbl><hp:tr><%s><hp:subList>%s</hp:subList></%s></hp:tr></hp:tbl>' % (cell, inner, cell))

    parser, elements = _parse(text + table('hp:tc', text + table('hp:tc', text)) + text)
    outer = elements[1].rows[0][0].paragraphs
    assert [elements[0].heading_level, elements[2].heading_level] == [1, 1]
    assert [outer[0].heading_level, outer[1].rows[0][0].paragraphs[0].heading_level] == [0, 0]
    # 다른 네임스페이스의 tc 는 셀로 읽지만 제목 제외 조상은 아니다.
    _, elements = _parse(table('x:tc', text))
    assert elements[0].rows[0][0].paragraphs[0].heading_level == 1
    # 표를 거치지 않은 hp:tc 도 조상이면 제외하고, 형제면 제외하지 않는다.
    header = '<hp:header><hp:subList>' + text + '</hp:subList></hp:header>'
    for body, level in (('<hp:tc>' + header + '</hp:tc>', 0), ('<hp:tc/>' + header, 1)):
        _, elements = _parse(_p('<hp:ctrl>' + body + '</hp:ctrl>'))
        assert elements[0].paragraphs[0].heading_level == level


def test_cell_ancestors_do_not_leak_between_sections():
    parser, _ = _parse(_p('<hp:tbl><hp:tr><hp:tc>' + _p('<hp:t>c</hp:t>') + '</hp:tc></hp:tr></hp:tbl>'))
    second = parser._parse_section_xml(_section(_p('<hp:t>big</hp:t>'))).elements
    assert second[0].heading_level == 1


@pytest.mark.parametrize('raw, span, bad', [
    (None, None, 0), ('1', 1, 0), (' 1 ', 1, 0), ('01', 1, 0), ('7', 7, 0), ('0', 1, 1), ('-1', 1, 1), ('', 1, 1)])
def test_table_span_values(raw, span, bad):
    parser = hwpx.HWPXParser()
    assert parser._validated_table_span(raw) == span
    assert len(parser.errors) == bad


@pytest.mark.parametrize('shape, warned', [({}, False), ({'bold': True}, True), ({'link': 'u'}, True),
                                           ({'font_size_pt': 10}, False), ({'font_size_pt': 11.0}, True)])
def test_run_budget_warns_only_when_formatting_is_lost(shape, warned):
    parser = hwpx.HWPXParser()
    parser._text_runs_remaining = 1
    assert parser._budgeted_text('a', **shape).text == 'a' and not parser.errors
    assert parser._budgeted_text('b', **shape) == 'b'
    assert bool(parser.errors) is warned


def test_revision_candidates_include_empty_ids_and_foreign_markers():
    root = xml.fromstring(_section(
        '<hp:p charTcId=""><hp:run/></hp:p><hp:p><!--c--><x:insertBegin/></hp:p><hp:p><hp:run/></hp:p>'))
    first, second, _ = root
    assert revisions._collect_relevant(root) == {root, first, second, second.find('{urn:other}insertBegin')}


def test_text_token_keeps_tails_and_empty_text():
    texts = ['<hp:t/>', '<hp:t>a</hp:t>', '<hp:t>a<hp:tab/>b<!--c-->d</hp:t>']
    root = xml.fromstring(_section(''.join(texts)))
    assert [hwpx._text_of_t(node) for node in root] == ['', 'a', 'a\tbd']


def test_discarded_cell_picture_does_not_mark_a_later_picture_as_placed():
    """버려진 셀의 그림이 해제되면 새 그림이 같은 id 를 받아 문단 "AB" 가 "A", 그림, "B" 로 갈라졌다."""
    def cell(body):
        return ('<hp:tc><hp:cellAddr rowAddr="0" colAddr="0"/><hp:subList>' + body + '</hp:subList></hp:tc>')

    for dropped in (1, 2, 3, 10):
        for before in (0, 1, 5, 30):
            _, elements = _parse(
                _p('<hp:tbl rowCnt="1" colCnt="1"><hp:tr>' + cell(_p('<hp:t>k</hp:t>'))
                   + cell(_p('<hp:t>x</hp:t><hp:pic/>') * dropped) + '</hp:tr></hp:tbl>')
                + _p('<hp:t>z</hp:t>') * before
                + _p('<hp:t>A</hp:t><hp:pic/><hp:t>B</hp:t>') * 20)
            assert [e.text for e in elements if getattr(e, 'text', '') in ('A', 'B', 'AB')] == ['AB'] * 20
