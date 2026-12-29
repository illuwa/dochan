"""OOXML 최적화가 결과·검사·수명을 바꾸지 않는지 확인한다."""
import posixpath
import random
import zipfile

import pytest

from dochan.ooxml import docx, package as package_module
from dochan.ooxml.docx import DOCXReader
from dochan.ooxml.package import OOXMLPackage, QualifiedNames, _validate_part_name
from dochan.ooxml.pptx import A_NS, PPTXReader
from dochan.ooxml.pptx_styles import P, TextStyleResolver
from dochan.utils import safe_xml as etree

W = docx.W_NS
RELS = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="%s" Type="t" Target="x"/></Relationships>')


def _archive(path, parts):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return str(path)


def _reference_part_name(name):
    slash_name = name.replace("\\", "/")
    if ".." in slash_name.split("/"):
        raise ValueError(name)
    normalized = posixpath.normpath(slash_name)
    if normalized.startswith("/"):
        raise ValueError(name)
    return normalized


def test_part_name_fast_path_matches_full_normalization():
    rng = random.Random(7)
    names = ["", ".", "..", "/", "a/", "/a", "a//b", "./a", "a/./b", "a/../b", "_rels/.rels",
             "[Content_Types].xml", "a\\b", "..\\a", "a\n", "...", "a/..b"]
    names += ["".join(rng.choice("ab./\\ \n") for _ in range(rng.randrange(1, 9))) for _ in range(20000)]
    for name in names:
        try:
            expected = _reference_part_name(name)
        except ValueError:
            with pytest.raises(ValueError, match="unsafe package path"):
                _validate_part_name(name)
        else:
            assert _validate_part_name(name) == expected, repr(name)


def test_qualified_names_search_like_prefixed_paths():
    names = {"w": W, "a": A_NS}
    qualified = QualifiedNames(names)
    # 값이 둘째 pPr 에만 있어도 여러 단계 경로는 찾아야 한다.
    root = etree.fromstring(
        '<w:p xmlns:w="%s" xmlns:a="%s"><w:pPr/><w:pPr><w:pStyle w:val="x"/></w:pPr>'
        '<w:r><a:t>1</a:t><w:r><a:t>2</a:t></w:r></w:r></w:p>' % (W, A_NS))
    for path in ("w:pPr", "w:pPr/w:pStyle", ".//a:t", "w:r/a:t", "w:r/w:r/a:t", "a:t"):
        assert root.findall(qualified[path]) == root.findall(path, namespaces=names)
        assert root.find(qualified[path]) is root.find(path, namespaces=names)
    assert root.find(qualified["w:pPr/w:pStyle"]) is not None


def test_relationship_cache_is_bounded_and_released(tmp_path, monkeypatch):
    monkeypatch.setattr(package_module, "MAX_CACHED_RELS_PARTS", 2)
    parts = {"p/_rels/%d.rels" % n: RELS % n for n in range(4)}
    parts["p/_rels/big.rels"] = RELS % ("i" * (package_module.MAX_CACHED_RELS_SIZE + 1))
    parts["p/part.xml"] = "<r/>"
    parts["p/_rels/bad.rels"] = "<r>"
    package = OOXMLPackage(_archive(tmp_path / "a.zip", parts))
    with package:
        first = package.read_xml_part("p/_rels/0.rels")
        assert package.read_xml_part("p\\_rels/./0.rels") is first
        for name in ("p/_rels/big.rels", "p/part.xml"):
            assert package.read_xml_part(name) is not package.read_xml_part(name)
        for _ in range(2):
            with pytest.raises(etree.XMLSyntaxError):
                package.read_xml_part("p/_rels/bad.rels")
        for n in range(4):
            assert package.read_xml_part("p/_rels/%d.rels" % n)[0].get("Id") == str(n)
        assert list(package._rels_roots) == ["p/_rels/2.rels", "p/_rels/3.rels"]
    assert not package._rels_roots


def _styled_docx(path, toggle):
    return _archive(path, {
        "word/document.xml": '<w:document xmlns:w="%s"><w:body><w:p><w:pPr><w:pStyle w:val="S"/></w:pPr>'
                             '<w:r><w:t>a</w:t></w:r><w:r><w:rPr><w:rStyle w:val="C"/></w:rPr><w:t>b</w:t></w:r>'
                             '<w:r><w:t>c</w:t></w:r></w:p></w:body></w:document>' % W,
        "word/styles.xml": '<w:styles xmlns:w="%s"><w:style w:type="paragraph" w:styleId="S"><w:rPr><w:%s/></w:rPr>'
                           '</w:style><w:style w:type="character" w:styleId="C"><w:rPr><w:u w:val="single"/></w:rPr>'
                           '</w:style></w:styles>' % (W, toggle)})


@pytest.mark.parametrize("limit", (0, 4096))
def test_inherited_run_styles_do_not_leak_between_runs_or_documents(tmp_path, monkeypatch, limit):
    monkeypatch.setattr(docx, "MAX_CACHED_RUN_STYLES", limit)
    reader = DOCXReader()
    for toggle, expected in (("b", (True, False)), ("i", (False, True))):
        document = reader.read(_styled_docx(tmp_path / (toggle + ".docx"), toggle))
        assert document.errors == []
        runs = document.sections[0].elements[0].runs
        assert [(run.bold, run.italic) for run in runs] == [expected] * 3
        assert [run.underline for run in runs] == [False, True, False]


def test_drawing_prefilter_keeps_content_in_unexpected_places():
    def text(inner):
        root = etree.fromstring(
            '<w:p xmlns:w="%s" xmlns:wp="%s" xmlns:m="%s"><w:r><w:rPr>%s</w:rPr><w:t>x</w:t></w:r></w:p>'
            % (W, docx.WP_NS, docx.M_NS, inner))
        return "".join(run.text for run in DOCXReader()._parse_runs(root))

    assert text('<w:b/>') == "x"
    assert text('<w:b><wp:docPr descr="alt"/></w:b>') == "altx"
    assert text('<w:del><wp:docPr descr="alt"/></w:del>') == "x"
    assert "y" in text('<m:oMath><m:r><m:t>y</m:t></m:r></m:oMath>')


def test_pptx_paragraph_parsing_leaves_source_tree_unchanged():
    reader = PPTXReader()
    reader._errors = []
    paragraph = etree.fromstring(
        '<a:p xmlns:a="%s"><a:pPr><a:buAutoNum type="arabicPeriod"/></a:pPr>'
        '<a:r><a:rPr b="1"/><a:t>one</a:t></a:r><a:br/><a:r><a:t>two</a:t></a:r></a:p>' % A_NS)
    before = etree.tostring(paragraph)
    first = reader._paragraph_blocks(paragraph, 1, "s.xml", {})
    assert [block.text for block in first] == ["1. one\ntwo"]
    assert reader._paragraph_blocks(paragraph, 1, "s.xml", {}) == first
    assert etree.tostring(paragraph) == before


def test_released_content_tree_leaves_no_style_index():
    presentation = etree.fromstring('<p:presentation xmlns:p="%s"/>' % P)
    slide = etree.fromstring('<p:sldMaster xmlns:p="%s"><p:sp/></p:sldMaster>' % P)
    resolver = TextStyleResolver(None, presentation, [], lambda node: None)
    resolver.context(slide, "slide.xml")
    assert resolver._node_key(slide[0]) == ("slide.xml", 1)
    resolver.release_context(slide)
    assert list(resolver._node_roots) == list(resolver.root_paths) == [presentation]
    assert not resolver._indexes


@pytest.mark.parametrize("body", [
    '<c xmlns="urn:chart"><v/></c>',
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><c><v/></c></Relationships>',
])
def test_only_flat_relationship_trees_are_shared(tmp_path, body):
    """차트에 .rels 이름을 붙여 공유 트리를 만들면 두 번째 참조가 셀 예산 검사를 건너뛰었다."""
    path = tmp_path / "chart.docx"
    _archive(path, {"p/chart.rels": body})
    with OOXMLPackage(str(path), []) as package:
        assert package.read_xml_part("p/chart.rels") is not package.read_xml_part("p/chart.rels")
