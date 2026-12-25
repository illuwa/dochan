#!/usr/bin/env python3
"""CHANGELOG 의 한 버전 구역으로 GitHub Release 본문을 만든다."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_TAG_PATTERN = re.compile(r"v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)\Z")
_REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_HEADING_PATTERN = re.compile(r"^## \[(?P<version>[^\]\n]+)\](?: - (?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2}))?[ \t]*$", re.MULTILINE)
# 스킴·앵커·절대 경로가 아닌 링크 대상만 고친다.
_RELATIVE_LINK_PATTERN = re.compile(r"\]\((?![A-Za-z][A-Za-z0-9+.-]*:|#|/)([^)\s]+)\)")


class ReleaseNotesError(ValueError):
    """릴리스 본문을 확정적으로 만들 수 없을 때 발생한다."""


def extract_section(changelog: str, version: str) -> tuple[str, str]:
    """`## [version] - date` 구역의 날짜와 본문을 돌려준다."""

    headings = list(_HEADING_PATTERN.finditer(changelog))
    for index, heading in enumerate(headings):
        if heading.group("version") != version:
            continue
        if heading.group("date") is None:
            raise ReleaseNotesError(f"CHANGELOG section [{version}] has no release date")
        end = headings[index + 1].start() if index + 1 < len(headings) else len(changelog)
        body = changelog[heading.end():end].strip()
        if not body:
            raise ReleaseNotesError(f"CHANGELOG section [{version}] is empty")
        return heading.group("date"), body
    raise ReleaseNotesError(f"CHANGELOG has no section for [{version}]")


def absolutize_links(markdown: str, base_url: str) -> str:
    """저장소 상대 링크를 `base_url` 기준 절대 주소로 바꾼다."""

    return _RELATIVE_LINK_PATTERN.sub(lambda match: f"]({base_url}{match.group(1)})", markdown)


def build_release_notes(changelog: str, *, tag: str, repository: str) -> str:
    tag_match = _TAG_PATTERN.match(tag)
    if tag_match is None:
        raise ReleaseNotesError(f"release tag must look like vX.Y.Z: {tag!r}")
    if _REPOSITORY_PATTERN.match(repository) is None:
        raise ReleaseNotesError(f"repository must look like owner/name: {repository!r}")
    version = tag_match.group("version")
    date, body = extract_section(changelog, version)
    base_url = f"https://github.com/{repository}/blob/{tag}/"
    return "\n".join(
        [
            f"`dochan` **{version}** 릴리스입니다. PyPI 배포판(`{version}`, {date})과 같은 내용입니다.",
            "",
            "## 설치",
            "",
            "```bash",
            f"pip install dochan=={version}",
            "```",
            "",
            "Linux x86_64·aarch64, macOS arm64·x86_64 에는 cp39-abi3 가속 휠이 함께 배포됩니다. "
            "휠이 없는 환경은 순수 Python 으로 자동 폴백하며 출력은 같습니다.",
            "",
            f"## {version} 변경 내용",
            "",
            absolutize_links(body, base_url),
            "",
            f"전체 변경 기록은 [CHANGELOG.md]({base_url}CHANGELOG.md), 다른 변환 도구와의 속도 비교(PDF 가 PyMuPDF 보다 느린 점 포함)는 "
            f"[README 의 Performance]({base_url}README.md#performance), 실물 문서 검증 기록은 "
            f"[docs/benchmarks](https://github.com/{repository}/tree/{tag}/docs/benchmarks) 에 있습니다.",
            "",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="release tag, e.g. v1.24.0")
    parser.add_argument("--repository", required=True, help="GitHub owner/name")
    parser.add_argument("--changelog", type=Path, default=Path("CHANGELOG.md"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        try:
            changelog = args.changelog.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ReleaseNotesError(f"cannot read {args.changelog}: {exc}") from exc
        notes = build_release_notes(changelog, tag=args.tag, repository=args.repository)
    except ReleaseNotesError as exc:
        print(f"release notes failed: {exc}", file=sys.stderr)
        return 1
    args.output.write_text(notes, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
