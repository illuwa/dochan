"""두 소스 트리의 손상 ZIP 복구 출력을 대조하는 도구의 계약."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from dochan.utils import safe_xml
from scripts import compare_zip_salvage_trees as tool
from test_zip_salvage import _docx_parts, _hwpx_parts, _zip

REPO = Path(__file__).resolve().parents[1]
_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_REL_ATTR_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _docx_with_unlinked_footer():
    """관계 속성이 있는데 .rels 가 없는 부품: 관계 참조 검사 호출부를 거치게 한다."""
    parts = _docx_parts([("footer", "footer1.xml", False)])
    parts["word/footer1.xml"] = ('<w:ftr xmlns:w="%s" xmlns:r="%s"><w:p><w:hyperlink r:id="rId9"/>'
                                 '</w:p></w:ftr>' % (_WORD_NS, _REL_ATTR_NS))
    return _zip(parts)


def _corpus(tmp_path, hwpx=True, docx=True):
    corpus = tmp_path / "corpus"
    (corpus / "hwp-public" / "hwpx").mkdir(parents=True)
    (corpus / "poi-src" / "test-data" / "document").mkdir(parents=True)
    if hwpx:
        (corpus / "hwp-public" / "hwpx" / "sample.hwpx").write_bytes(_zip(_hwpx_parts()))
    if docx:
        (corpus / "poi-src" / "test-data" / "document" / "sample.docx").write_bytes(
            _docx_with_unlinked_footer())
    return corpus


@pytest.fixture(scope="module")
def source_tree(tmp_path_factory):
    """체크아웃을 복사한 트리.

    휠 검증 작업은 체크아웃의 dochan 을 불러오면 설치된 휠로 돌려 놓는다. 체크아웃을 그대로 트리로
    넘기면 스크립트가 "다른 dochan 을 불러옴" 으로 멈추므로, 테스트는 복사본을 비교한다.
    """
    tree = tmp_path_factory.mktemp("tree")
    shutil.copytree(REPO / "dochan", tree / "dochan", ignore=shutil.ignore_patterns("__pycache__"))
    return tree


def _run(tmp_path, corpus, base, head, *extra):
    output = tmp_path / "result.json"
    code = tool.main([str(corpus), "--base", str(base), "--head", str(head), "--workers", "1",
                      "--output", str(output), *extra])
    return code, json.loads(output.read_text(encoding="utf-8"))


def _changed_tree(tmp_path, source_tree):
    tree = tmp_path / "changed"
    shutil.copytree(source_tree / "dochan", tree / "dochan")
    target = tree / "dochan" / "utils" / "zip_salvage.py"
    source = target.read_text(encoding="utf-8")
    assert source.count("개를 복구함'") == 2
    target.write_text(source.replace("개를 복구함'", "개를 되살림'"), encoding="utf-8")
    return tree


def test_inventory_classifies_documents_and_keeps_damaged_zips(tmp_path):
    corpus = _corpus(tmp_path)
    public = corpus / "poi-src" / "test-data" / "document"
    (public / "other.zip").write_bytes(_zip({"readme.txt": "not a document"}))
    damaged = _zip(_docx_parts())
    (public / "damaged.docx").write_bytes(damaged[:len(damaged) - 30])
    (public / "plain.txt").write_bytes(b"plain text")
    rows = tool.inventory(corpus, ("poi-src/test-data", "hwp-public/hwpx"))
    assert rows == [
        ["hwp-public/hwpx/sample.hwpx", "hwpx", False],
        ["poi-src/test-data/document/damaged.docx", None, True],
        ["poi-src/test-data/document/sample.docx", "docx", False],
    ]


def test_inventory_refuses_roots_outside_the_public_list(tmp_path):
    corpus = _corpus(tmp_path)
    (corpus / "local-samples").mkdir()
    with pytest.raises(ValueError):
        tool.inventory(corpus, ("local-samples",))


def test_tree_argument_accepts_a_source_directory(tmp_path):
    assert tool.resolve_tree(str(REPO), REPO, tmp_path, "base") == REPO


def test_tree_argument_extracts_a_git_revision(tmp_path):
    if shutil.which("git") is None or shutil.which("tar") is None:
        pytest.skip("git 과 tar 가 필요하다")
    repo = tmp_path / "repo"
    (repo / "dochan").mkdir(parents=True)
    (repo / "dochan" / "__init__.py").write_text("FIRST = 1\n", encoding="utf-8")
    (repo / "other.txt").write_text("not exported\n", encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("commit", "-q", "--no-verify", "-m", "first")
    (repo / "dochan" / "__init__.py").write_text("SECOND = 2\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    tree = tool.resolve_tree("HEAD", repo, work, "base")
    assert (tree / "dochan" / "__init__.py").read_text(encoding="utf-8") == "FIRST = 1\n"
    assert not (tree / "other.txt").exists()
    with pytest.raises(ValueError):
        tool.resolve_tree("no-such-revision", repo, work, "head")


def test_identical_trees_match_and_both_call_sites_are_reached(tmp_path, source_tree):
    code, report = _run(tmp_path, _corpus(tmp_path), source_tree, source_tree, "--chunk-size", "257")
    assert code == 0
    assert report["files"] == 2 and report["items"] == 12
    assert [run["chunk_size"] for run in report["runs"]] == [0, 0, 257]
    assert [run["tree"] for run in report["runs"]] == ["base", "head", "head"]
    assert [run["effective_chunk_size"] for run in report["runs"]] == [
        safe_xml.CHUNK_SIZE, safe_xml.CHUNK_SIZE, 257]
    for run in report["runs"]:
        assert run["hash_randomization"] == 0  # PYTHONHASHSEED=0 으로 띄운 자식만 0 이다
        assert Path(run["dochan"]) == (source_tree / "dochan").resolve()
        assert run["calls"]["_prove_hwpx"]["calls"] > 0
        assert run["calls"]["_prove_hwpx"]["events"] > 0
        assert run["calls"]["_has_relationship_refs"]["calls"] > 0
        assert run["status"]["recovered"] > 0 and run["status"]["rejected"] > 0
    assert report["comparisons"] == [
        {"against": "head", "chunk_size": 0, "differences": 0, "calls_equal": True},
        {"against": "head", "chunk_size": 257, "differences": 0, "calls_equal": True},
    ]
    assert report["problems"] == []


def test_a_changed_tree_is_reported_as_different(tmp_path, source_tree):
    code, report = _run(tmp_path, _corpus(tmp_path), source_tree, _changed_tree(tmp_path, source_tree))
    assert code == 1
    assert report["comparisons"][0]["differences"] > 0
    assert report["differences"][0]["base"] != report["differences"][0]["head"]
    assert any("차이" in problem for problem in report["problems"])


def test_an_unreached_call_site_fails_unless_allowed(tmp_path, source_tree):
    corpus = _corpus(tmp_path, hwpx=False)
    code, report = _run(tmp_path, corpus, source_tree, source_tree)
    assert code == 1
    assert any("_prove_hwpx" in problem for problem in report["problems"])
    code, report = _run(tmp_path, corpus, source_tree, source_tree, "--allow-unreached")
    assert code == 0 and report["problems"] == []


def test_exceptions_and_timeouts_are_problems_even_when_both_trees_agree():
    result = {"a.docx": {"length_30": ["EXC", "ValueError: x"], "length_60": ["TIMEOUT"]}}
    calls = {name: {"calls": 1, "events": 1} for name in tool.REQUIRED_CALLERS}
    runs = [{"tree": tree, "chunk_size": 0, "result": result, "calls": calls} for tree in ("base", "head")]
    report = tool.build_report(runs, allow_unreached=False)
    assert report["comparisons"][0]["differences"] == 0
    assert any("예외" in problem for problem in report["problems"])
    assert any("시간 초과" in problem for problem in report["problems"])
