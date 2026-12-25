#!/usr/bin/env python3
"""pip-audit JSON 보고서를 기한이 있는 예외 목록과 대조한다.

수정판이 아직 없는 취약점만 예외로 둘 수 있다. 수정판이 나오거나 보고서에서
사라진 예외는 실패로 처리해, 예외가 조용히 남아 있지 못하게 한다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


class AuditCheckError(ValueError):
    """보고서나 예외 목록을 확정적으로 해석할 수 없을 때 발생한다."""


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def load_exceptions(path: Path) -> list[dict[str, str]]:
    """예외 목록을 읽는다. 항목마다 id·package·reason 이 있어야 한다."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise AuditCheckError(f"cannot read exceptions {path}: {exc}") from exc
    entries = data.get("exceptions") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise AuditCheckError(f"{path}: 'exceptions' must be a list")
    for entry in entries:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(field), str) and entry[field].strip() for field in ("id", "package", "reason")
        ):
            raise AuditCheckError(f"{path}: every exception needs non-empty id, package and reason")
    return entries


def evaluate_report(report: object, exceptions: list[dict[str, str]]) -> list[str]:
    """배포를 막아야 하는 사유를 돌려준다. 빈 목록이면 통과다."""

    dependencies = report.get("dependencies") if isinstance(report, dict) else None
    if not isinstance(dependencies, list):
        raise AuditCheckError("report has no 'dependencies' list")

    allowed = {(_normalize(entry["package"]), entry["id"]): False for entry in exceptions}
    problems: list[str] = []
    for dependency in dependencies:
        name = dependency.get("name") if isinstance(dependency, dict) else None
        if not isinstance(name, str) or not name:
            raise AuditCheckError("report dependency has no name")
        if "skip_reason" in dependency:
            problems.append(f"{name}: not audited ({dependency['skip_reason']})")
            continue
        vulns = dependency.get("vulns")
        if not isinstance(vulns, list):
            raise AuditCheckError(f"report dependency {name} has no 'vulns' list")
        for vuln in vulns:
            if not isinstance(vuln, dict) or not isinstance(vuln.get("id"), str):
                raise AuditCheckError(f"report dependency {name} has a malformed vulnerability")
            identifiers = [vuln["id"], *(vuln.get("aliases") or [])]
            fix_versions = vuln.get("fix_versions") or []
            label = f"{name} {dependency.get('version', '?')}: {vuln['id']}"
            keys = [(_normalize(name), identifier) for identifier in identifiers]
            matched = [key for key in keys if key in allowed]
            if not matched:
                problems.append(f"{label} is not in the exception list")
                continue
            for key in matched:
                allowed[key] = True
            if fix_versions:
                problems.append(
                    f"{label} now has a fixed release ({', '.join(map(str, fix_versions))}): "
                    "upgrade the dependency and remove the exception"
                )
    for (package, identifier), used in allowed.items():
        if not used:
            problems.append(f"exception {identifier} for {package} is no longer reported: remove it")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True, help="pip-audit --format json output")
    parser.add_argument("--exceptions", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        exceptions = load_exceptions(args.exceptions)
        try:
            report = json.loads(args.report.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise AuditCheckError(f"cannot read report {args.report}: {exc}") from exc
        problems = evaluate_report(report, exceptions)
    except AuditCheckError as exc:
        print(f"dependency audit check failed: {exc}", file=sys.stderr)
        return 1

    for entry in exceptions:
        print(f"tolerated while no fixed release exists: {entry['package']} {entry['id']} ({entry['reason']})")
    if problems:
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    print("dependency audit passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
