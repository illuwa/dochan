#!/usr/bin/env python3
"""릴리스 리허설용: PyPI 에 이미 게시된 dochan 파일을 받아 sha256 으로 대조한다.

`.github/workflows/release-rehearsal.yml` 이 새 휠을 빌드하지 않고 게시 작업의
산출물 왕복을 검증하는 데 쓴다. 아무것도 올리지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

_VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")
_FILE_HOST = "https://files.pythonhosted.org/"
_MAX_BYTES = 256 * 1024 * 1024


class RehearsalError(ValueError):
    """게시된 파일을 확정적으로 고르거나 대조할 수 없을 때 발생한다."""


def _read_url(url: str) -> bytes:
    if not url.startswith(("https://pypi.org/", _FILE_HOST)):
        raise RehearsalError(f"refusing to fetch {url}")
    with urllib.request.urlopen(url, timeout=120) as response:  # nosec B310  # nosemgrep
        data = response.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise RehearsalError(f"{url} is larger than {_MAX_BYTES} bytes")
    return data


def published_files(version: str) -> list[dict]:
    """PyPI JSON API 가 알려 주는 해당 버전의 파일 목록."""

    try:
        files = json.loads(_read_url(f"https://pypi.org/pypi/dochan/{version}/json"))["urls"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RehearsalError(f"cannot list dochan {version} on PyPI: {exc}") from exc
    if not files:
        raise RehearsalError(f"dochan {version} has no files on PyPI")
    return files


def select_file(files: list[dict], contains: str) -> dict:
    """파일 이름에 `contains` 가 든 항목이 정확히 하나일 때만 돌려준다."""

    matches = [entry for entry in files if contains in entry["filename"]]
    if len(matches) != 1:
        raise RehearsalError(
            f"expected exactly one file containing {contains!r}, got {[entry['filename'] for entry in matches]}"
        )
    if not matches[0]["url"].startswith(_FILE_HOST):
        raise RehearsalError(f"unexpected download host: {matches[0]['url']}")
    return matches[0]


def mismatched_files(files: list[dict], directory: Path) -> list[str]:
    """`directory` 가 게시된 파일 집합과 바이트 단위로 같지 않은 사유. 빈 목록이면 동일하다."""

    expected = {entry["filename"]: entry["digests"]["sha256"] for entry in files}
    actual = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in directory.iterdir()}
    problems = []
    for name in sorted(set(expected) | set(actual)):
        if name not in actual:
            problems.append(f"{name}: missing")
        elif name not in expected:
            problems.append(f"{name}: not published")
        elif actual[name] != expected[name]:
            problems.append(f"{name}: sha256 differs")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="published version, e.g. 1.24.0")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--contains", help="download the one published file whose name contains this text")
    action.add_argument("--verify-dir", type=Path, help="require this directory to equal the published file set")
    parser.add_argument("--dest", type=Path, help="download directory (with --contains)")
    args = parser.parse_args(argv)

    try:
        if _VERSION_PATTERN.match(args.version) is None:
            raise RehearsalError(f"version must look like X.Y.Z: {args.version!r}")
        files = published_files(args.version)
        if args.verify_dir is not None:
            problems = mismatched_files(files, args.verify_dir)
            if problems:
                raise RehearsalError("; ".join(problems))
            print(f"{len(files)} files byte-identical to PyPI {args.version}")
            return 0
        if args.dest is None:
            raise RehearsalError("--contains needs --dest")
        entry = select_file(files, args.contains)
        data = _read_url(entry["url"])
        if hashlib.sha256(data).hexdigest() != entry["digests"]["sha256"]:
            raise RehearsalError(f"{entry['filename']}: downloaded bytes do not match the PyPI sha256")
        args.dest.mkdir(parents=True, exist_ok=True)
        (args.dest / entry["filename"]).write_bytes(data)
        print(f"fetched {entry['filename']}")
        return 0
    except RehearsalError as exc:
        print(f"rehearsal fetch failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
