"""iterparse 가 끝나지 않은 토큰을 조각마다 다시 넘기지 않는지 검증한다.

expat 2.6 미만은 끝나지 않은 토큰을 조각이 올 때마다 처음부터 다시 훑는다. 그래서
조각을 그대로 넘기면 큰 토큰 하나가 제곱 시간이 된다. 넘긴 조각 크기를 기록해
expat 판과 무관하게 확인한다.
"""
from io import BytesIO
import random

import pytest

from conftest import assert_cpu_ratio
from dochan.utils import safe_xml as xml

CHUNK = 4096
CHUNKS = 256
FILL = CHUNK * CHUNKS


def _record_feeds(monkeypatch, chunk_size=CHUNK):
    feeds = []

    class Recording(xml._ET.XMLPullParser):
        def feed(self, data):
            feeds.append(len(data))
            super().feed(data)

    monkeypatch.setattr(xml._ET, "XMLPullParser", Recording)
    monkeypatch.setattr(xml, "CHUNK_SIZE", chunk_size)
    return feeds


def _rescanned(feeds):
    """구버전 expat 이 토큰 하나를 다시 훑는 양의 상한: 넘길 때마다 그때까지의 누적."""
    total = seen = 0
    for size in feeds:
        seen += size
        total += seen
    return total


def _events(source, **options):
    return [(event, node.tag) for event, node in
            xml.iterparse(BytesIO(source), events=("start", "end"), **options)]


def _tree(node):
    return (node.tag, dict(node.attrib), node.text, node.tail, [_tree(child) for child in node])


def _streamed(source):
    """이벤트 순서와, 다 읽은 뒤의 트리."""
    events = []
    root = None
    for event, node in xml.iterparse(BytesIO(source), events=("start", "end")):
        root = node if root is None else root
        events.append((event, node.tag))
    return events, _tree(root)


def _whole(source):
    def visit(node):
        yield "start", node.tag
        for child in node:
            if isinstance(child.tag, str):
                yield from visit(child)
        yield "end", node.tag
    root = xml.fromstring(source, xml.XMLParser(remove_comments=True, remove_pis=True))
    return list(visit(root)), _tree(root)


@pytest.mark.parametrize("document", [
    b'<r><row value="' + b"x" * FILL + b'"/></r>',
    b'<r><row value="' + b">" * FILL + b'"/></r>',       # '>' 는 속성값 안에서 합법이다
    b"<r><row value='" + b'"' * FILL + b"'/></r>",        # 다른 종류의 따옴표도 마찬가지다
    b"<r><!--" + b"x" * FILL + b"--><row/></r>",
    b"<r><?pi " + b"x" * FILL + b"?><row/></r>",
    b"<r><![CDATA[" + b"x" * FILL + b"]]><row/></r>",
    b"<r>" + b"x" * FILL + b"<row/></r>",
], ids=["attribute", "attribute-gt", "attribute-quote", "comment", "pi", "cdata", "text"])
def test_unfinished_token_is_not_fed_chunk_by_chunk(document, monkeypatch):
    feeds = _record_feeds(monkeypatch)
    assert [tag for event, tag in _events(document) if event == "end"] == ["row", "r"]
    assert sum(feeds) == len(document)
    # 조각마다 넘기면 누적이 문서 크기의 약 128배가 된다. 묶음을 두 배씩 키우면 약 2~3배다.
    assert _rescanned(feeds) <= 4 * len(document), feeds


def test_unfinished_prolog_token_is_not_checked_chunk_by_chunk(monkeypatch):
    parsers = []
    make = xml._prolog_parser

    class Recording:
        def __init__(self):
            self.parser = make()
            self.calls = []
            parsers.append(self)

        def Parse(self, data, final=False):
            self.calls.append(len(data))
            return self.parser.Parse(data, final)

    monkeypatch.setattr(xml, "_prolog_parser", Recording)
    monkeypatch.setattr(xml, "CHUNK_SIZE", CHUNK)
    document = b"<!--" + b"x" * FILL + b"--><r><row/></r>"
    assert [tag for event, tag in _events(document) if event == "end"] == ["row", "r"]
    # 검사기마다 따로 센다: 루트를 못 본 채 끝나면 check_prolog 가 새 검사기로 전체를 한 번 더 본다.
    assert parsers
    for parser in parsers:
        assert _rescanned(parser.calls) <= 4 * len(document), parser.calls


def test_ordinary_document_is_still_fed_chunk_by_chunk(monkeypatch):
    feeds = _record_feeds(monkeypatch)
    document = b"<r>" + b'<row a="1">text</row>' * 20000 + b"</r>"
    rows = sum(1 for _ in xml.iterparse(BytesIO(document), tag="row", clear=True))
    assert rows == 20000
    assert max(feeds) == CHUNK
    assert len(feeds) == -(-len(document) // CHUNK)


def test_batches_shrink_back_after_a_long_token(monkeypatch):
    feeds = _record_feeds(monkeypatch)
    document = (b'<r><row value="' + b"x" * FILL + b'"/>'
                + b'<row a="1">text</row>' * 20000 + b"</r>")
    assert sum(1 for _ in xml.iterparse(BytesIO(document), tag="row", clear=True)) == 20001
    assert max(feeds) > CHUNK
    assert set(feeds[-50:-1]) == {CHUNK}


def _random_document(rng):
    def element(depth):
        tag = rng.choice(["a", "b", "row", "n:c"])
        attributes = "".join(' k%d="%s"' % (index, rng.choice(["v", ">", "'", "x" * rng.randrange(40)]))
                             for index in range(rng.randrange(3)))
        parts = []
        for _ in range(rng.randrange(4) if depth < 4 else 0):
            kind = rng.randrange(6)
            if kind < 2:
                parts.append(element(depth + 1))
            elif kind == 2:
                parts.append("<!-- %s -->" % ("c" * rng.randrange(30)))
            elif kind == 3:
                parts.append("<![CDATA[%s]]>" % ("<d>" * rng.randrange(10)))
            elif kind == 4:
                parts.append("<?pi %s?>" % ("p" * rng.randrange(30)))
            else:
                parts.append(rng.choice(["text", "한글 &amp; &lt;", " " * rng.randrange(20)]))
        return "<%s%s>%s</%s>" % (tag, attributes, "".join(parts), tag)
    return '<r xmlns:n="urn:n">%s</r>' % "".join(element(0) for _ in range(rng.randrange(1, 6)))


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 7, 64, 1000])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "cp949"])
def test_streamed_events_match_the_whole_document_parse(chunk_size, encoding, monkeypatch):
    monkeypatch.setattr(xml, "CHUNK_SIZE", chunk_size)
    rng = random.Random(20261225)
    for _ in range(40):
        text = _random_document(rng)
        prolog = rng.choice(["", "<!-- lead -->", "<?lead pi?>\n"])
        source = ('<?xml version="1.0" encoding="%s"?>%s%s' % (encoding, prolog, text)).encode(encoding)
        assert _streamed(source) == _whole(source)


@pytest.mark.parametrize("chunk_size", [1, 5, 64])
def test_events_before_a_syntax_error_are_still_delivered(chunk_size, monkeypatch):
    monkeypatch.setattr(xml, "CHUNK_SIZE", chunk_size)
    source = b'<r><a/><b x="' + b"y" * 500 + b'"/><c></r>'
    seen = []
    with pytest.raises(xml.XMLSyntaxError):
        for _event, node in xml.iterparse(BytesIO(source)):
            seen.append(node.tag)
    assert seen == ["a", "b"]


def test_rows_read_before_a_stream_failure_are_still_delivered(monkeypatch):
    # 손상된 압축 스트림은 읽는 도중에 예외를 낸다. 그때까지 읽은 조각은 모아 두던 것까지 파싱해
    # 이미 끝난 행을 내보낸 뒤에 예외를 올린다. expat 2.6 이상은 받은 입력의 파싱을 스스로 미루기도
    # 하므로(재파싱 지연) flush 로 마저 파싱시킨다: expat 판과 무관하게 같은 결과가 나온다.
    monkeypatch.setattr(xml, "CHUNK_SIZE", 64)

    class Failing(BytesIO):
        def read(self, size=-1):
            data = super().read(size)
            if not data:
                raise OSError("truncated stream")
            return data

    rows = b"".join(b'<row n="%d"/>' % index for index in range(5))
    source = Failing(b'<r><row value="' + b"x" * (64 * 6) + b'"/>' + rows)
    seen = []
    with pytest.raises(OSError, match="truncated"):
        for _event, node in xml.iterparse(source, tag="row"):
            seen.append(node.get("n"))
    assert seen == [None, "0", "1", "2", "3", "4"]


def test_rows_read_before_the_size_limit_are_still_delivered(monkeypatch):
    monkeypatch.setattr(xml, "CHUNK_SIZE", 64)
    rows = b"".join(b'<row n="%d"/>' % index for index in range(5))
    head = b'<r><row value="' + b"x" * (64 * 6) + b'"/>' + rows
    padded = head + b" " * (-len(head) % 64)
    seen = []
    with pytest.raises(ValueError, match="size"):
        for _event, node in xml.iterparse(BytesIO(padded + b"<row/>" * 100), tag="row", max_bytes=len(padded)):
            seen.append(node.get("n"))
    assert seen == [None, "0", "1", "2", "3", "4"]


def test_size_limit_applies_while_a_token_is_being_collected(monkeypatch):
    monkeypatch.setattr(xml, "CHUNK_SIZE", CHUNK)

    class Counting(BytesIO):
        served = 0

        def read(self, size=-1):
            data = super().read(size)
            Counting.served += len(data)
            return data

    source = Counting(b'<r><row value="' + b"x" * FILL)
    with pytest.raises(ValueError, match="size"):
        list(xml.iterparse(source, max_bytes=10 * CHUNK))
    assert Counting.served <= 11 * CHUNK


def test_long_token_in_small_chunks_costs_about_one_pass():
    size = 8 * 1024 * 1024
    source = b'<r><row value="' + b"x" * size + b'"/></r>'

    def streamed(chunk_size=64 * 1024):
        previous = xml.CHUNK_SIZE
        xml.CHUNK_SIZE = chunk_size
        try:
            return list(xml.iterparse(BytesIO(source), tag="row"))
        finally:
            xml.CHUNK_SIZE = previous

    assert len(streamed()[0][1].get("value")) == size
    # expat 2.2.8 에서 조각마다 넘기면 fromstring 의 수십 배다. 재탐색 지연이 있는 expat 2.6 이상은 약 1배다.
    assert_cpu_ratio(streamed, lambda: xml.fromstring(source), 5.0)
