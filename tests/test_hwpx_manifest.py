"""HWPX content.hpf 해석: 섹션 수 상한과 href 표기.

합성 패키지로 확인한다. 집계한 실물 HWPX 에는 여기서 다루는 표기(./, ../, 패키지 안을 가리키는 역슬래시,
대문자 확장자)와 상한을 넘는 섹션 수가 없다(docs/benchmarks/2026-12-26-hwpx-manifest-section-limit.md).
"""
import io
import zipfile

import pytest

import dochan.hwpx.parser as hwpx_module
from conftest import assert_cpu_scaling
from dochan.hwpx.parser import HWPXParser

_NS = (
    'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
    'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
    'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core"'
)
_PICTURE = '<hp:pic reverse="0"><hc:img binaryItemIDRef="%s" bright="0" contrast="0"/></hp:pic>'


def _section(text, extra=""):
    return '<hs:sec %s><hp:p><hp:run><hp:t>%s</hp:t>%s</hp:run></hp:p></hs:sec>' % (_NS, text, extra)


def _not_section(text):
    """섹션처럼 문단이 들었지만 루트가 sec 이 아닌 XML."""
    return _section(text).replace("hs:sec", "hs:info")


def _numbered(count, folder="Contents/"):
    return {"%ssection%d.xml" % (folder, index): _section("S%d" % index) for index in range(count)}


def _manifest(*items):
    """href 문자열이나 (id, href) 쌍을 받아 content.hpf 를 만든다."""
    rows = []
    for index, item in enumerate(items):
        item_id, href = item if isinstance(item, tuple) else ("item%d" % index, item)
        rows.append('<opf:item id="%s" href="%s" media-type="application/xml"/>' % (item_id, href))
    return ('<opf:package xmlns:opf="http://www.idpf.org/2007/opf/"><opf:manifest>%s</opf:manifest>'
            '</opf:package>' % "".join(rows))


def _package(parts):
    """이름 → 내용 사전으로 HWPX 바이트를 만든다. mimetype 은 맨 앞에 넣는다."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        for name, data in parts.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _parse(parts):
    return HWPXParser().parse(io.BytesIO(_package(parts)))


def _texts(document):
    return [section.elements[0].text for section in document.sections]


# ── 섹션 수 상한 ──


def test_section_count_over_the_limit_rejects_the_document(monkeypatch):
    monkeypatch.setattr(hwpx_module, "MAX_SECTION_COUNT", 3)
    parts = {"Contents/content.hpf": _manifest(*["section%d.xml" % index for index in range(4)])}
    parts.update(_numbered(4))

    document = _parse(parts)

    assert document.sections == []
    assert document.errors == ["ERR: HWPX 파싱 실패: HWPX section count exceeds limit: 4 > 3"]


def test_section_count_error_reports_the_actual_count(monkeypatch):
    monkeypatch.setattr(hwpx_module, "MAX_SECTION_COUNT", 3)
    parts = {"Contents/content.hpf": _manifest(*["section%d.xml" % index for index in range(10)])}
    parts.update(_numbered(10))

    document = _parse(parts)

    assert document.sections == []
    assert document.errors == ["ERR: HWPX 파싱 실패: HWPX section count exceeds limit: 10 > 3"]


def test_section_count_at_the_limit_is_accepted(monkeypatch):
    monkeypatch.setattr(hwpx_module, "MAX_SECTION_COUNT", 3)
    parts = {"Contents/content.hpf": _manifest(*["section%d.xml" % index for index in range(3)])}
    parts.update(_numbered(3))

    document = _parse(parts)

    assert _texts(document) == ["S0", "S1", "S2"]
    assert document.errors == []


def test_section_count_limit_applies_without_a_manifest(monkeypatch):
    monkeypatch.setattr(hwpx_module, "MAX_SECTION_COUNT", 3)

    document = _parse(_numbered(4))

    assert document.sections == []
    assert document.errors == ["ERR: HWPX 파싱 실패: HWPX section count exceeds limit: 4 > 3"]


def test_references_to_one_section_part_count_once(monkeypatch):
    monkeypatch.setattr(hwpx_module, "MAX_SECTION_COUNT", 1)
    parts = {"Contents/content.hpf": _manifest(
        "section0.xml", "./section0.xml", "Contents/section0.xml",
        "Contents\\section0.xml", "../Contents/section0.xml")}
    parts.update(_numbered(1))

    document = _parse(parts)

    assert _texts(document) == ["S0"]
    assert document.errors == []


def test_the_default_limit_is_one_thousand_sections():
    def parse(count):
        parts = {"Contents/content.hpf": _manifest(*["section%d.xml" % index for index in range(count)])}
        parts.update({"Contents/section%d.xml" % index: "<hs:sec %s/>" % _NS for index in range(count)})
        return _parse(parts)

    accepted = parse(1000)
    assert len(accepted.sections) == 1000
    assert accepted.errors == []

    rejected = parse(1001)
    assert rejected.sections == []
    assert rejected.errors == ["ERR: HWPX 파싱 실패: HWPX section count exceeds limit: 1001 > 1000"]


# ── 섹션 href 표기 ──


@pytest.mark.parametrize("href", [
    "./section1.xml",
    ".\\section1.xml",
    "../Contents/section1.xml",
    "..\\Contents\\section1.xml",
    "Contents\\section1.xml",
    "Contents/./section1.xml",
    "Contents/../Contents/section1.xml",
])
def test_section_href_notations_resolve_in_manifest_order(href):
    parts = {"Contents/content.hpf": _manifest("Contents/section0.xml", href, "Contents/section2.xml")}
    parts.update(_numbered(3))

    document = _parse(parts)

    assert _texts(document) == ["S0", "S1", "S2"]
    assert document.errors == []


def test_uppercase_xml_extension_is_a_section():
    document = _parse({
        "Contents/content.hpf": _manifest(
            "Contents/section0.xml", "Contents/section1.XML", "Contents/section2.xml"),
        "Contents/section0.xml": _section("S0"),
        "Contents/section1.XML": _section("S1"),
        "Contents/section2.xml": _section("S2"),
    })

    assert _texts(document) == ["S0", "S1", "S2"]
    assert document.errors == []


def test_root_level_package_follows_manifest_order():
    # 매니페스트와 섹션이 모두 패키지 루트에 있다. 이름을 사전순으로 훑으면 0, 1, 10, 11, 2 … 가 된다.
    parts = {"content.hpf": _manifest(*["section%d.xml" % index for index in range(12)])}
    parts.update(_numbered(12, folder=""))

    document = _parse(parts)

    assert _texts(document) == ["S%d" % index for index in range(12)]
    assert document.errors == []


@pytest.mark.parametrize("prefix", ["./", ".\\", "sub/../"])
def test_root_level_package_accepts_the_same_notations(prefix):
    parts = {"content.hpf": _manifest(*["%ssection%d.xml" % (prefix, index) for index in range(12)])}
    parts.update(_numbered(12, folder=""))

    document = _parse(parts)

    assert _texts(document) == ["S%d" % index for index in range(12)]
    assert document.errors == []


def test_parent_relative_href_reaches_the_package_root():
    document = _parse({
        "Contents/content.hpf": _manifest("../section1.xml", "../section0.xml"),
        "section0.xml": _section("S0"),
        "section1.xml": _section("S1"),
    })

    assert _texts(document) == ["S1", "S0"]
    assert document.errors == []


def test_manifest_order_is_kept_even_when_it_is_not_numeric():
    parts = {"Contents/content.hpf": _manifest("section2.xml", "section0.xml", "section1.xml")}
    parts.update(_numbered(3))

    document = _parse(parts)

    assert _texts(document) == ["S2", "S0", "S1"]
    assert document.errors == []


def test_contents_folder_wins_when_the_same_name_is_at_the_root():
    document = _parse({
        "Contents/content.hpf": _manifest("section0.xml"),
        "section0.xml": _section("ROOT"),
        "Contents/section0.xml": _section("CONTENTS"),
    })

    assert _texts(document) == ["CONTENTS"]
    assert document.errors == []


def test_dot_notation_picks_the_same_part_as_the_plain_href():
    document = _parse({
        "Contents/content.hpf": _manifest("./section0.xml"),
        "section0.xml": _section("ROOT"),
        "Contents/section0.xml": _section("CONTENTS"),
    })

    assert _texts(document) == ["CONTENTS"]
    assert document.errors == []


# ── 찾지 못한 섹션 참조 ──


def test_unresolved_section_references_are_reported():
    parts = {"Contents/content.hpf": _manifest(
        "section0.xml", "section7.xml", "Missing/section8.xml", "section1.xml")}
    parts.update(_numbered(2))

    document = _parse(parts)

    assert _texts(document) == ["S0", "S1"]
    assert document.errors == ["WARN: HWPX content.hpf 의 섹션 참조 2개를 패키지에서 찾지 못함"]


@pytest.mark.parametrize("href", ["../../section1.xml", "Contents/../../../section1.xml", "..\\..\\section1.xml"])
def test_href_that_leaves_the_package_is_not_followed(href):
    parts = {"Contents/content.hpf": _manifest("section0.xml", href)}
    parts.update(_numbered(2))
    parts["section1.xml"] = _section("ROOT")

    document = _parse(parts)

    assert _texts(document) == ["S0"]
    assert document.errors == ["WARN: HWPX content.hpf 의 섹션 참조 1개를 패키지에서 찾지 못함"]


def test_directory_entry_is_not_taken_for_a_section():
    parts = {"Contents/content.hpf": _manifest("section0.xml", "./section1.xml"),
             "Contents/section0.xml": _section("S0"),
             "Contents/section1.xml/": ""}

    document = _parse(parts)

    assert _texts(document) == ["S0"]
    assert document.errors == ["WARN: HWPX content.hpf 의 섹션 참조 1개를 패키지에서 찾지 못함"]


def test_unresolved_references_are_reported_when_the_name_scan_takes_over():
    document = _parse({
        "Contents/content.hpf": _manifest("Body/section0.xml"),
        "Sections/section0.xml": _section("S0"),
    })

    assert _texts(document) == ["S0"]
    assert document.errors == ["WARN: HWPX content.hpf 의 섹션 참조 1개를 패키지에서 찾지 못함"]


# ── 일부만 풀린 매니페스트 ──


@pytest.mark.parametrize("unreadable", [
    "Contents/%73ection1.xml", "Contents/section1.xml ", "/Contents/section1.xml",
])
def test_partly_resolved_manifest_does_not_drop_the_other_sections(unreadable):
    # 앞 표기만 풀리면 이름 탐색이 돌지 않아 section1 이 사라졌다.
    parts = {"Contents/content.hpf": _manifest("./section0.xml", unreadable)}
    parts.update(_numbered(2))

    assert _texts(_parse(parts)) == ["S0", "S1"]


def test_filled_sections_keep_numeric_order():
    parts = {"Contents/content.hpf": _manifest(
        "Contents/%73ection0.xml", *["./section%d.xml" % index for index in range(1, 12)])}
    parts.update(_numbered(12))

    assert _texts(_parse(parts)) == ["S%d" % index for index in range(12)]


@pytest.mark.parametrize("name", [
    "BinData/section_data.xml", "Contents/BinData/section_data.xml", "Custom/section-info.xml",
    "Contents/sectionInfo.xml", "Custom/section9.xml",
])
def test_filling_does_not_take_xml_outside_the_body(name):
    parts = {"Contents/content.hpf": _manifest("./section0.xml", "Contents/%73ection1.xml"),
             name: _not_section("DATA")}
    parts.update(_numbered(2))

    assert _texts(_parse(parts)) == ["S0", "S1"]


@pytest.mark.parametrize("name", ["Contents/BinData/section1.xml", "Custom/Chart/section1.xml", "Body/section_1.xml"])
def test_filling_takes_a_section_wherever_it_is(name):
    parts = {"Contents/content.hpf": _manifest("./section0.xml", "Contents/%73ection1.xml"), name: _section("S1")}
    parts.update(_numbered(1))

    assert sorted(_texts(_parse(parts))) == ["S0", "S1"]


def test_fully_resolved_manifest_does_not_add_unlisted_sections():
    parts = {"Contents/content.hpf": _manifest("./section0.xml")}
    parts.update(_numbered(2))

    assert _texts(_parse(parts)) == ["S0"]


# ── 섹션이 아닌 XML ──


@pytest.mark.parametrize("name, href", [
    ("BinData/section_data.xml", "BinData/section_data.xml"),
    ("BinData/section1.xml", "BinData/section1.xml"),
    ("Chart/section1.xml", "../Chart/section1.xml"),
    ("Custom/section-info.xml", "Custom/section-info.xml"),
    ("Contents/sectionStyles.XML", "Contents/sectionStyles.XML"),
    ("Contents/sectionInfo.xml", "../Contents/sectionInfo.xml"),
])
@pytest.mark.parametrize("data", [_section("DATA"), "<broken"])
def test_xml_that_is_not_a_body_section_is_left_out(name, href, data):
    parts = {"Contents/content.hpf": _manifest("Contents/section0.xml", href), name: data}
    parts.update(_numbered(1))

    document = _parse(parts)

    assert _texts(document) == ["S0"]
    assert document.errors == []


def test_only_a_non_section_reference_leaves_the_name_scan_on():
    parts = {"Contents/content.hpf": _manifest("Extra/sectioninfo.XML"), "Extra/sectioninfo.XML": "<info/>"}
    parts.update(_numbered(2))

    document = _parse(parts)

    assert _texts(document) == ["S0", "S1"]
    assert document.errors == []


def test_non_section_xml_does_not_count_toward_the_limit(monkeypatch):
    monkeypatch.setattr(hwpx_module, "MAX_SECTION_COUNT", 2)
    extra = ["BinData/section_d%d.xml" % index for index in range(3)]
    parts = {"Contents/content.hpf": _manifest("section0.xml", "section1.xml", *extra)}
    parts.update(_numbered(2))
    parts.update({name: "<a/>" for name in extra})

    document = _parse(parts)

    assert _texts(document) == ["S0", "S1"]
    assert document.errors == []


@pytest.mark.parametrize("name, href", [
    ("Contents/section_extra.xml", "./section_extra.xml"),
    ("Sections/section1.xml", "../Sections/section1.xml"),
])
def test_other_body_section_names_are_still_read(name, href):
    parts = {"Contents/content.hpf": _manifest("./section0.xml", href), name: _section("S1")}
    parts.update(_numbered(1))

    assert _texts(_parse(parts)) == ["S0", "S1"]


# ── 이름 탐색과 섹션이 아닌 XML ──


@pytest.mark.parametrize("manifest", [
    None, _manifest("Contents/header.xml"), _manifest("Contents/%73ection0.xml"), _manifest("Body/section0.xml"),
], ids=["no-manifest", "no-section-reference", "unreadable-reference", "missing-reference"])
@pytest.mark.parametrize("name", [
    "BinData/section_data.xml", "BinData/section0.xml", "Chart/section1.xml", "Custom/section-info.xml",
    "BinData\\section_data.xml", "Contents/BinData/section_data.xml", "Contents/sectionInfo.xml",
    "Custom/section1.xml", "bindata/section1.xml",
])
def test_name_scan_leaves_out_xml_outside_the_body(manifest, name):
    parts = {name: _not_section("DATA")}
    if manifest:
        parts["Contents/content.hpf"] = manifest
    parts.update(_numbered(2))

    assert _texts(_parse(parts)) == ["S0", "S1"]


def test_name_scan_does_not_count_non_section_xml_toward_the_limit(monkeypatch):
    monkeypatch.setattr(hwpx_module, "MAX_SECTION_COUNT", 2)
    parts = {"BinData/section_d%d.xml" % index: "<a/>" for index in range(3)}
    parts.update(_numbered(2))

    document = _parse(parts)

    assert _texts(document) == ["S0", "S1"]
    assert document.errors == []


def test_name_scan_reports_a_package_with_only_non_section_xml():
    document = _parse({"BinData/section_data.xml": _section("DATA"), "Chart/section1.xml": _section("CHART")})

    assert document.sections == []
    assert document.errors == ["ERR: HWPX section parts not found"]


@pytest.mark.parametrize("name", [
    "section1.xml", "Contents/section_extra.xml", "Sections/section1.xml", "Package/Contents/SECTION1.xml",
    "Body/section_1.xml", "Custom/sectionA.xml", "Foo/BinData/section1.xml", "Contents/Chart/section1.xml",
    "section/../Contents/body1.xml",
])
def test_name_scan_still_reads_other_body_sections(name):
    parts = {name: _section("S1")}
    parts.update(_numbered(1))

    assert sorted(_texts(_parse(parts))) == ["S0", "S1"]


@pytest.mark.parametrize("name", [
    "Body/section_main.xml", "Foo/BinData/section1.xml", "Contents/Chart/section0.xml", "section/../Contents/body0.xml",
])
def test_name_scan_keeps_the_only_body_next_to_a_non_section_file(name):
    # 본문처럼 보이는 이름의 비섹션 파일이 실제 본문을 밀어내면 안 된다.
    document = _parse({"Contents/sectionInfo.xml": _not_section("INFO"), name: _section("BODY")})

    assert _texts(document) == ["BODY"]
    assert document.errors == []


@pytest.mark.parametrize("prefix", ["", '<?xml version="1.0" encoding="UTF-8"?><!--%s-->' % ("a" * 10000)])
def test_name_scan_finds_the_root_after_a_long_prolog(prefix):
    parts = {"Contents/sectionInfo.xml": prefix + _not_section("INFO"), "Body/section_1.xml": prefix + _section("S1")}

    assert _texts(_parse(parts)) == ["S1"]


@pytest.mark.parametrize("data", ["<broken", "", "<!--" + "a" * 70000 + "-->" + _section("S1")])
def test_name_scan_does_not_drop_a_file_whose_root_is_unknown(data):
    # 루트를 알 수 없으면 조용히 빼지 않는다. 읽어서 본문이 나오거나 오류가 남는다.
    parts = {"Body/section_1.xml": data}
    parts.update(_numbered(1))

    document = _parse(parts)

    assert sorted(_texts(document)) == ["S0", "S1"] or any(
        error.startswith("ERR: 섹션 Body/section_1.xml") for error in document.errors)


def test_name_scan_takes_the_standard_name_without_checking_the_root():
    # 표준 위치의 파일은 이름만으로 본문이다. 루트 이름이 다른 간이 문서도 전처럼 읽는다.
    document = _parse({"Contents/section0.xml": _section("S0").replace("hs:sec", "hs:section")})

    assert _texts(document) == ["S0"]
    assert document.errors == []


def test_name_scan_reads_only_the_start_of_each_candidate():
    reads = []

    class Archive(zipfile.ZipFile):
        def open(self, name, *args, **kwargs):
            stream = super().open(name, *args, **kwargs)
            read = stream.read
            stream.read = lambda size=-1: reads.append(size) or read(size)
            return stream

    big = _not_section("X" * 1000000)
    parser = HWPXParser()
    with Archive(io.BytesIO(_package({"Custom/section-%d.xml" % index: big for index in range(3)}))) as archive:
        parser._part_name_map = {name: name for name in archive.namelist()}
        parser._read_content_hpf(archive)
    parser._body_tail.close()

    assert parser._section_files == []
    assert reads and all(0 < size <= 65536 for size in reads) and sum(reads) <= 3 * 65536


def test_salvage_is_not_blocked_by_non_section_xml_that_is_not_read():
    # 손상 ZIP 복구는 파서가 고른 섹션을 모두 검사한다. 읽지 않을 파일 때문에 거부하지 않는다.
    data = _package({
        "Contents/header.xml": '<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" secCnt="1"/>',
        "Contents/section0.xml": _section("S0"),
        "BinData/section_data.xml": "<broken",
    })

    document = HWPXParser().parse(io.BytesIO(data[:data.index(b"PK\x01\x02")]))

    assert _texts(document) == ["S0"]
    assert [error[:5] for error in document.errors] == ["WARN:"]


def test_salvage_refuses_a_broken_section_with_an_unusual_name():
    data = _package({
        "Contents/header.xml": '<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" secCnt="1"/>',
        "Contents/section0.xml": _section("S0"),
        "Custom/sectionA.xml": _section("SA")[:-20],
    })

    document = HWPXParser().parse(io.BytesIO(data[:data.index(b"PK\x01\x02")]))

    assert document.sections == []
    assert any(error.startswith("ERR: 손상된 ZIP 문서") for error in document.errors)


# ── 그림 href 표기 ──


def _images(document):
    return [(image.filename, image.image_data) for image in document.find_all("image")]


@pytest.mark.parametrize("href", [
    "./BinData/photo.png",
    ".\\BinData\\photo.png",
    "../BinData/photo.png",
    "BinData\\photo.png",
    "BinData/./photo.png",
    "Contents/../BinData/photo.png",
])
def test_binary_href_notations_resolve_to_the_image(href):
    # id 가 파일 이름과 달라 이름 폴백으로는 찾을 수 없다.
    document = _parse({
        "Contents/content.hpf": _manifest(("pic", href), "Contents/section0.xml"),
        "Contents/section0.xml": _section("S0", _PICTURE % "pic"),
        "BinData/photo.png": b"PNG-BYTES",
    })

    assert _images(document) == [("BinData/photo.png", b"PNG-BYTES")]
    assert document.errors == []


def test_root_bindata_wins_over_contents_bindata():
    document = _parse({
        "Contents/content.hpf": _manifest(("pic", "BinData/photo.png"), "Contents/section0.xml"),
        "Contents/section0.xml": _section("S0", _PICTURE % "pic"),
        "BinData/photo.png": b"ROOT",
        "Contents/BinData/photo.png": b"CONTENTS",
    })

    assert _images(document) == [("BinData/photo.png", b"ROOT")]


@pytest.mark.parametrize("order", ["plain-first", "plain-last"])
def test_plain_binary_href_keeps_its_image_when_an_id_repeats(order):
    # 같은 id 가 두 번 나오면, 지금까지 찾던 표기(BinData/…)가 정한 그림이 그대로 남는다.
    items = [("pic", "BinData/plain.png"), ("pic", "./BinData/dotted.png")]
    if order == "plain-last":
        items.reverse()
    document = _parse({
        "Contents/content.hpf": _manifest(*(items + ["Contents/section0.xml"])),
        "Contents/section0.xml": _section("S0", _PICTURE % "pic"),
        "BinData/plain.png": b"PLAIN",
        "BinData/dotted.png": b"DOTTED",
    })

    assert _images(document) == [("BinData/plain.png", b"PLAIN")]


def test_bindata_href_that_leaves_the_folder_is_not_an_image():
    document = _parse({
        "Contents/content.hpf": _manifest(
            ("pic", "BinData/../Contents/section0.xml"), "Contents/section0.xml"),
        "Contents/section0.xml": _section("S0", _PICTURE % "pic"),
    })

    (filename, data), = _images(document)
    assert filename == "pic"
    assert not data
    assert _texts(document) == ["S0"]


def test_directory_entry_is_not_taken_for_an_image():
    document = _parse({
        "Contents/content.hpf": _manifest(("pic", "./BinData/photo.png"), "Contents/section0.xml"),
        "Contents/section0.xml": _section("S0", _PICTURE % "pic"),
        "BinData/photo.png/": "",
    })

    (filename, data), = _images(document)
    assert filename == "pic"
    assert not data
    assert _texts(document) == ["S0"]


# ── 처리 시간 ──


@pytest.mark.parametrize("href, warnings", [
    ("BinData/missing%d.png", []),
    ("section%d.xml", ["WARN: HWPX content.hpf 의 섹션 참조 32개를 패키지에서 찾지 못함"]),
])
def test_manifest_reading_does_not_scan_the_part_list_per_item(href, warnings):
    def package(size):
        # 매니페스트 항목과 패키지 파트를 함께 8배로 키운다. 항목마다 파트 목록을 훑으면 약 64배가 든다.
        # 항목은 모두 패키지에 없는 이름이라, 목록을 훑는 구현은 매번 끝까지 본다.
        parts = {"Contents/content.hpf": _manifest(
            *[("i%d" % index, href % (index + 1)) for index in range(size * 4)])}
        parts.update({"BinData/part%d.bin" % index: "" for index in range(size)})
        parts["Contents/section0.xml"] = _section("S0")
        return _package(parts)

    def prepare(size):
        data = package(size)
        return lambda: HWPXParser().parse(io.BytesIO(data), include_assets=False)

    # 매니페스트를 실제로 읽은 입력인지 먼저 확인한다(읽지 못하면 이름 탐색으로 빠져 빠르게 끝난다).
    document = HWPXParser().parse(io.BytesIO(package(8)), include_assets=False)
    assert _texts(document) == ["S0"]
    assert document.errors == warnings

    assert_cpu_scaling(prepare, 500, 4000, 22.0)
