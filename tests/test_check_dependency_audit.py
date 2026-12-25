import json

import pytest

from scripts.check_dependency_audit import AuditCheckError, evaluate_report, load_exceptions, main


def _report(*dependencies):
    return {"dependencies": list(dependencies), "fixes": []}


def _pillow(fix_versions=(), vuln_id="CVE-2026-137940", aliases=("GHSA-rr9w-vmjp-9cg9",)):
    return {
        "name": "pillow",
        "version": "13.0.0",
        "vulns": [
            {"id": vuln_id, "fix_versions": list(fix_versions), "aliases": list(aliases), "description": "x"}
        ],
    }


_EXCEPTION = {"id": "CVE-2026-137940", "package": "Pillow", "reason": "no fixed release yet"}


def test_clean_report_passes_without_exceptions():
    assert evaluate_report(_report({"name": "packaging", "version": "26.3", "vulns": []}), []) == []


def test_unlisted_vulnerability_fails():
    problems = evaluate_report(_report(_pillow()), [])

    assert len(problems) == 1
    assert "pillow" in problems[0] and "CVE-2026-137940" in problems[0]


def test_listed_vulnerability_without_fix_is_tolerated():
    assert evaluate_report(_report(_pillow()), [_EXCEPTION]) == []


def test_exception_matches_through_an_alias():
    report = _report(_pillow(vuln_id="GHSA-rr9w-vmjp-9cg9", aliases=("CVE-2026-137940",)))

    assert evaluate_report(report, [_EXCEPTION]) == []


def test_exception_expires_once_a_fixed_version_exists():
    problems = evaluate_report(_report(_pillow(fix_versions=["13.0.1"])), [_EXCEPTION])

    assert len(problems) == 1
    assert "13.0.1" in problems[0]


def test_exception_for_another_package_does_not_apply():
    other = dict(_EXCEPTION, package="pytesseract")

    problems = evaluate_report(_report(_pillow()), [other])

    assert any("pillow" in problem for problem in problems)


def test_stale_exception_fails():
    problems = evaluate_report(_report({"name": "pillow", "version": "13.0.1", "vulns": []}), [_EXCEPTION])

    assert len(problems) == 1
    assert "CVE-2026-137940" in problems[0]


def test_skipped_dependency_fails():
    problems = evaluate_report(_report({"name": "pillow", "skip_reason": "not on PyPI"}), [])

    assert len(problems) == 1
    assert "pillow" in problems[0]


@pytest.mark.parametrize(
    "report",
    [{}, {"dependencies": "x"}, {"dependencies": [{"version": "1"}]}, {"dependencies": [{"name": "a", "version": "1"}]}],
)
def test_malformed_report_is_rejected(report):
    with pytest.raises(AuditCheckError):
        evaluate_report(report, [])


def test_load_exceptions_requires_id_package_and_reason(tmp_path):
    path = tmp_path / "exceptions.json"
    path.write_text(json.dumps({"exceptions": [{"id": "CVE-1", "package": "pillow"}]}), encoding="utf-8")

    with pytest.raises(AuditCheckError):
        load_exceptions(path)


def test_main_exit_codes(tmp_path, capsys):
    exceptions = tmp_path / "exceptions.json"
    exceptions.write_text(json.dumps({"exceptions": [_EXCEPTION]}), encoding="utf-8")
    report = tmp_path / "report.json"
    report.write_text(json.dumps(_report(_pillow())), encoding="utf-8")

    assert main(["--report", str(report), "--exceptions", str(exceptions)]) == 0
    assert "CVE-2026-137940" in capsys.readouterr().out

    report.write_text(json.dumps(_report(_pillow(fix_versions=["13.0.1"]))), encoding="utf-8")
    assert main(["--report", str(report), "--exceptions", str(exceptions)]) == 1

    assert main(["--report", str(tmp_path / "missing.json"), "--exceptions", str(exceptions)]) == 1
