"""HWPX 순회 최적화가 예산·제목·수식 판정 결과를 바꾸지 않는지 고정한다."""
from dochan.hwpx import parser as hwpx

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
