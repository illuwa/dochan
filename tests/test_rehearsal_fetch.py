import hashlib

import pytest

from scripts import rehearsal_fetch
from scripts.rehearsal_fetch import RehearsalError, main, mismatched_files, select_file


def _entry(filename, data=b"payload"):
    return {
        "filename": filename,
        "url": f"https://files.pythonhosted.org/packages/aa/{filename}",
        "digests": {"sha256": hashlib.sha256(data).hexdigest()},
    }


_FILES = [
    _entry("dochan-1.2.3.tar.gz", b"sdist"),
    _entry("dochan-1.2.3-py3-none-any.whl", b"pure"),
    _entry("dochan-1.2.3-cp39-abi3-macosx_11_0_arm64.whl", b"arm"),
]


def test_select_file_needs_exactly_one_match():
    assert select_file(_FILES, "py3-none-any")["filename"] == "dochan-1.2.3-py3-none-any.whl"
    with pytest.raises(RehearsalError):
        select_file(_FILES, ".whl")
    with pytest.raises(RehearsalError):
        select_file(_FILES, "manylinux")


def test_select_file_rejects_urls_outside_the_pypi_file_host():
    foreign = [dict(_entry("dochan-1.2.3.tar.gz"), url="https://example.com/dochan-1.2.3.tar.gz")]

    with pytest.raises(RehearsalError):
        select_file(foreign, ".tar.gz")


def test_mismatched_files_reports_missing_extra_and_changed(tmp_path):
    (tmp_path / "dochan-1.2.3.tar.gz").write_bytes(b"sdist")
    (tmp_path / "dochan-1.2.3-py3-none-any.whl").write_bytes(b"tampered")
    (tmp_path / "stray.txt").write_bytes(b"x")

    assert mismatched_files(_FILES, tmp_path) == [
        "dochan-1.2.3-cp39-abi3-macosx_11_0_arm64.whl: missing",
        "dochan-1.2.3-py3-none-any.whl: sha256 differs",
        "stray.txt: not published",
    ]


def test_mismatched_files_is_empty_for_an_exact_copy(tmp_path):
    for name, data in (("dochan-1.2.3.tar.gz", b"sdist"), ("dochan-1.2.3-py3-none-any.whl", b"pure"),
                       ("dochan-1.2.3-cp39-abi3-macosx_11_0_arm64.whl", b"arm")):
        (tmp_path / name).write_bytes(data)

    assert mismatched_files(_FILES, tmp_path) == []


@pytest.mark.parametrize("version", ["1.2", "v1.2.3", "1.2.3/../x", "", "1.2.3rc1"])
def test_version_must_be_a_plain_release_number(version, tmp_path):
    assert main(["--version", version, "--verify-dir", str(tmp_path)]) == 1


def test_main_fetches_checks_the_digest_and_verifies(tmp_path, monkeypatch):
    payloads = {entry["url"]: data for entry, data in zip(_FILES, (b"sdist", b"pure", b"arm"))}
    monkeypatch.setattr(rehearsal_fetch, "published_files", lambda version: _FILES)
    monkeypatch.setattr(rehearsal_fetch, "_read_url", lambda url: payloads[url])
    dest = tmp_path / "dist"

    for marker in (".tar.gz", "py3-none-any", "macosx_11_0_arm64"):
        assert main(["--version", "1.2.3", "--contains", marker, "--dest", str(dest)]) == 0
    assert main(["--version", "1.2.3", "--verify-dir", str(dest)]) == 0

    monkeypatch.setattr(rehearsal_fetch, "_read_url", lambda url: b"corrupted")
    assert main(["--version", "1.2.3", "--contains", ".tar.gz", "--dest", str(tmp_path / "bad")]) == 1
    assert not (tmp_path / "bad" / "dochan-1.2.3.tar.gz").exists()
