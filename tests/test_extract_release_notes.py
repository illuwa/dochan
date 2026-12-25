import pytest

from scripts.extract_release_notes import (
    ReleaseNotesError,
    absolutize_links,
    build_release_notes,
    extract_section,
    main,
)

_CHANGELOG = """# Changelog

## [Unreleased]

## [1.2.3] - 2026-01-02

### 변환

- 첫 항목. [기록](docs/benchmarks/a.md)
- 둘째 항목은 [외부](https://example.com/x) 와 [앵커](#top) 를 그대로 둔다.

## [1.2.2] - 2026-01-01

- 이전 항목.

## [1.2.1] - 2025-12-31
"""


def test_extract_section_returns_date_and_body_of_one_version():
    date, body = extract_section(_CHANGELOG, "1.2.3")

    assert date == "2026-01-02"
    assert body.startswith("### 변환")
    assert "둘째 항목" in body
    assert "이전 항목" not in body
    assert body == body.strip()


def test_extract_section_does_not_match_a_version_prefix():
    with pytest.raises(ReleaseNotesError):
        extract_section(_CHANGELOG, "1.2")


def test_missing_or_empty_section_is_an_error():
    with pytest.raises(ReleaseNotesError):
        extract_section(_CHANGELOG, "9.9.9")
    with pytest.raises(ReleaseNotesError):
        extract_section(_CHANGELOG, "1.2.1")


def test_relative_links_are_pinned_to_the_tag():
    base = "https://github.com/o/r/blob/v1.2.3/"
    text = "[a](docs/a.md) [b](https://example.com/x) [c](#top) [d](mailto:x@example.com)"

    assert absolutize_links(text, base) == (
        "[a](https://github.com/o/r/blob/v1.2.3/docs/a.md) [b](https://example.com/x) [c](#top) "
        "[d](mailto:x@example.com)"
    )


def test_release_notes_carry_install_line_changes_and_references():
    notes = build_release_notes(_CHANGELOG, tag="v1.2.3", repository="o/r")

    assert "**1.2.3**" in notes and "2026-01-02" in notes
    assert "pip install dochan==1.2.3" in notes
    assert "## 1.2.3 변경 내용" in notes
    assert "(https://github.com/o/r/blob/v1.2.3/docs/benchmarks/a.md)" in notes
    assert "https://github.com/o/r/blob/v1.2.3/CHANGELOG.md" in notes
    assert "https://github.com/o/r/blob/v1.2.3/README.md#performance" in notes
    assert "이전 항목" not in notes


@pytest.mark.parametrize("tag", ["1.2.3", "v1.2", "v1.2.3; rm", "vx.y.z"])
def test_invalid_tag_is_rejected(tag):
    with pytest.raises(ReleaseNotesError):
        build_release_notes(_CHANGELOG, tag=tag, repository="o/r")


@pytest.mark.parametrize("repository", ["o", "o/r/x", "o/r)", ""])
def test_invalid_repository_is_rejected(repository):
    with pytest.raises(ReleaseNotesError):
        build_release_notes(_CHANGELOG, tag="v1.2.3", repository=repository)


def test_main_writes_the_notes_file(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(_CHANGELOG, encoding="utf-8")
    output = tmp_path / "notes.md"

    assert main(["--tag", "v1.2.3", "--repository", "o/r", "--changelog", str(changelog), "--output", str(output)]) == 0
    assert "## 1.2.3 변경 내용" in output.read_text(encoding="utf-8")
    assert main(["--tag", "v9.9.9", "--repository", "o/r", "--changelog", str(changelog), "--output", str(output)]) == 1
