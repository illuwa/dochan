"""구형 expat에서도 본 파싱 전에 선언을 차단한다."""
from io import BytesIO
import time

import pytest

from conftest import assert_cpu_ratio

from dochan.utils import safe_xml as xml


@pytest.mark.parametrize("declaration", [
    '<!DOCTYPE r SYSTEM "https://example.invalid/external.dtd">',
    '<!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]>',
    '<!DOCTYPE r [<!ENTITY % x SYSTEM "https://example.invalid/x">%x;]>',
    '<!DOCTYPE r [<!ENTITY x "' + 'x' * 100000 + '">]>',
    '<!DOCTYPE r [<!ENTITY a "lol">' + ''.join(
        '<!ENTITY e%d "%s">' % (i, ('&a;' if i == 0 else '&e%d;' % (i - 1)) * 10)
        for i in range(10)) + ']>',
])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be", "utf-16-le"])
def test_reject_declarations_before_tree_parser(declaration, encoding, monkeypatch):
    source = (declaration + '<r>&x;</r>').encode(encoding)
    called = []
    monkeypatch.setattr(xml, "_parse_tree", lambda *a, **k: called.append(True))
    started = time.process_time()
    with pytest.raises(xml.ForbiddenDTD):
        xml.fromstring(source)
    assert not called
    # 몇 바이트짜리 입력이 멈추지 않는지만 보는 안전망이다. 러너가 바빠도 늘지 않게 CPU 시간으로 잰다.
    assert time.process_time() - started < 2


@pytest.mark.parametrize("data, expected", [
    (b'<?xml version="1.0"?><!-- c --><p:sec xmlns:p="u"/>', "sec"),
    ('<?xml version="1.0" encoding="UTF-16"?><sec/>'.encode("utf-16"), "sec"),
    (b"\xef\xbb\xbf<sec><other/></sec><junk", "sec"),
    (b"<!--" + b"a" * 5000 + b"--><sec/>", "sec"),  # Expat 2.6+ defers reparsing an unfinished token
    (b"<!DOCTYPE sec><sec/>", None),
    (b"<!--" + b"a" * 200000 + b"--><sec/>", "sec"),
    (b"<!--" + b"a" * 200000, None),
    (b'<?xml version="1.0" encoding="euc-kr"?><sec/>', None),
    (b"<broken", None),
    (b"\x00\x01binary", None),
    (b"", None),
])
def test_root_name(data, expected):
    assert xml.root_name(data) == expected


def test_depth_and_size_limits():
    with pytest.raises(ValueError, match="depth"):
        xml.fromstring(b'<r>' * 10000 + b'</r>' * 10000)
    with pytest.raises(ValueError, match="size"):
        xml.fromstring(b'<r>oversized</r>', max_bytes=5)


@pytest.mark.parametrize("encoding", ["euc-kr", "cp949", "shift_jis"])
def test_multibyte_encoding(encoding):
    value = "한글" if encoding != "shift_jis" else "日本語"
    source = ('<?xml version="1.0" encoding="%s"?><r>%s</r>' % (encoding, value)).encode(encoding)
    assert xml.fromstring(source).text == value


def test_comments_pi_tail_and_parent_map():
    root = xml.fromstring(b'<r>a<!--c-->b<?pi v?>c<t>d</t>e</r>')
    assert root[0].text == 'c'
    assert root[1].text == 'pi v'
    assert ''.join(xml.itertext(root)) == 'abcde'
    assert xml.parent_map(root)[root[2]] is root


def test_namespace_scope_rebinding():
    root = xml.fromstring(b'<r xmlns:q="urn:one"><a xmlns:q="urn:two"><q:x/></a><q:y/></r>', namespaces=True)
    assert xml.namespace_map(root)['q'] == 'urn:one'
    assert xml.namespace_map(root[0][0])['q'] == 'urn:two'
    assert xml.namespace_map(root[1])['q'] == 'urn:one'


def test_large_token_stream_and_dtd_guard():
    size = 24 * 1024 * 1024
    source = b'<r><row value="' + b'x' * size + b'"/></r>'

    def streamed():
        return list(xml.iterparse(BytesIO(source), events=('end',), tag='row'))

    assert streamed()[0][1].get('value') == 'x' * size
    # 구버전 expat(2.6 미만)은 조각이 올 때마다 끝나지 않은 토큰을 처음부터 다시 훑는다.
    # iterparse 는 이벤트가 나오지 않는 동안 조각을 모아 두 배씩 큰 묶음으로 넘기므로, 같은 입력을
    # 한 번에 넘기는 fromstring 과 비슷한 시간이 든다(expat 2.2.8 실측 약 1.2배, 묶지 않으면 약 4배).
    # 조각 크기를 줄인 더 민감한 검사는 test_safe_xml_stream_batching.py 에 있다.
    assert_cpu_ratio(streamed, lambda: xml.fromstring(source), 2.5)
    with pytest.raises(xml.ForbiddenDTD):
        list(xml.iterparse(BytesIO(b'<!DOCTYPE r [<!ENTITY x "boom">]><r>&x;</r>')))


def test_large_vml_gfxdata_and_utf16_streaming_are_accepted():
    payload = 'x' * (3 * 1024 * 1024)
    source = ('<r xmlns:o="urn:schemas-microsoft-com:office:office" '
              'o:gfxdata="%s"><row a="Ģ"/></r>' % payload).encode('utf-16')
    assert xml.fromstring(source).get('{urn:schemas-microsoft-com:office:office}gfxdata') == payload
    assert list(xml.iterparse(BytesIO(source), tag='row'))[0][1].get('a') == 'Ģ'


def test_recovery_still_rejects_dtd():
    with pytest.raises(xml.ForbiddenDTD):
        xml.fromstring(b'<!DOCTYPE r><r><br>', recover=True)
    assert xml.fromstring(b'<r><t>ok</t>', recover=True).findtext('t') == 'ok'


def test_vml_recovery_preserves_images_after_unclosed_br():
    source = b'<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office"><v:shape><div><br>text</div><v:imagedata o:relid="r1" o:title="image"/></v:shape></xml>'
    root = xml.vml_fromstring(source)
    image = root.find('.//{urn:schemas-microsoft-com:vml}imagedata')
    assert image.get('{urn:schemas-microsoft-com:office:office}relid') == 'r1'
    assert image.get('{urn:schemas-microsoft-com:office:office}title') == 'image'
    with pytest.raises(xml.ForbiddenDTD):
        xml.vml_fromstring(b'<!DOCTYPE xml>' + source)


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-16', 'utf-16-be', 'utf-16-le'])
def test_compatibility_sanitization_preserves_safe_text(encoding):
    data = ('<!DOCTYPE r [<!ENTITY x "expanded">]><r>a&x;b&amp;</r>').encode(encoding)
    assert xml.fromstring(xml.sanitize_dtd(data)).text == 'ab&'


def test_non_xml_part_diagnostic_is_stable():
    with pytest.raises(xml.XMLSyntaxError, match="Start tag expected, '<' not found, line 1, column 1"):
        xml.fromstring(b'opaque\x00binary\xff')


def test_namespace_scope_allocation_is_bounded():
    source = b'<r xmlns:a="urn:a" xmlns:b="urn:b"><s xmlns:c="urn:c"/></r>'
    with pytest.raises(ValueError, match='namespace limit'):
        xml.fromstring(source, namespaces=True, max_namespaces=4)


def test_stream_decodes_multibyte_declaration():
    source = '<?xml version="1.0" encoding="EUC-KR"?><r><row>한글</row></r>'.encode('euc-kr')
    assert list(xml.iterparse(BytesIO(source), tag='row'))[0][1].text == '한글'


def test_long_declaration_multibyte_encoding_across_chunks():
    source = ('<?xml version="1.0"' + ' ' * (xml.CHUNK_SIZE + 16) +
              'encoding="EUC-KR"?><r><row>한글</row></r>').encode('euc-kr')
    assert xml.fromstring(source)[0].text == '한글'
    assert list(xml.iterparse(BytesIO(source), tag='row'))[0][1].text == '한글'


def test_vml_namespace_work_is_bounded(monkeypatch):
    monkeypatch.setattr(xml, 'MAX_NAMESPACE_WORK', 5)
    source = b'<xml xmlns:a="urn:a" xmlns:b="urn:b"><br><s xmlns:c="urn:c"><t xmlns:d="urn:d"/></s></xml>'
    with pytest.raises(ValueError, match='namespace limit'):
        xml.vml_fromstring(source)
