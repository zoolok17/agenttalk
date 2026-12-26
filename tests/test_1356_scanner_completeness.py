"""Scanner stand-ins: pip-audit 2.0.0, 2.7.3 and main; osv-scanner v2 output docs."""
import json
import subprocess
import sys

import pytest

from agenttalk import assurance as a


SECRET = "invented-password-for-test-1356"
CASES = {
    "gitleaks": ([], [{"RuleID": "leak", "File": "app.py", "StartLine": 1, "Secret": SECRET}]),
    "bandit": ({"results": [], "errors": []}, {"results": [{"test_id": "B105", "filename": "app.py",
                  "line_number": 1, "issue_text": SECRET}], "errors": []}),
    "semgrep": ({"results": [], "errors": []}, {"results": [{"check_id": "rule", "path": "app.py",
                   "start": {"line": 1}, "message": SECRET}], "errors": []}),
    "osv-scanner": ({"results": []}, {"results": [{"packages": [{"package": {"name": "lib"},
                     "vulnerabilities": [{"id": "OSV-1"}]}]}]}),
    "pip-audit": ({"dependencies": [], "fixes": []}, {"dependencies": [{"name": "lib", "version": "1",
                    "vulns": [{"id": "PY-1"}]}]}),
}


def run(monkeypatch, tmp_path, tool, report, code):
    stdout = report if isinstance(report, str) else json.dumps(report)
    monkeypatch.setattr(a.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(
        args[0], code, stdout=stdout, stderr=SECRET))
    spec = {"tool_id": tool, "dimension": "security", "required": False}
    result = a._run_external(tmp_path, spec, [tool])
    if tool in a.SECURITY_TOOLS:
        assert SECRET not in json.dumps([result[0], result[1], result[2]])
    return result


@pytest.mark.parametrize("tool", CASES)
def test_empty_cut_and_unknown_exit_never_pass(monkeypatch, tmp_path, tool):
    clean, found = CASES[tool]
    for output, code in (("", 0), (json.dumps(clean)[:-1], 0), (found, 97)):
        record, _, _, _ = run(monkeypatch, tmp_path, tool, output, code)
        assert record["status"].startswith("error-")


@pytest.mark.parametrize("tool", CASES)
def test_clean_and_finding_reports(monkeypatch, tmp_path, tool):
    clean, found = CASES[tool]
    clean_run, _, _, _ = run(monkeypatch, tmp_path, tool, clean, 0)
    assert clean_run["status"] == "pass"
    record, findings, _, _ = run(monkeypatch, tmp_path, tool, found, 1)
    assert findings and record["status"] != "pass"


@pytest.mark.parametrize("tool", ["bandit", "semgrep"])
def test_finding_with_report_errors_is_incomplete(monkeypatch, tmp_path, tool):
    found = dict(CASES[tool][1], errors=[{"message": SECRET}])
    record, findings, _, _ = run(monkeypatch, tmp_path, tool, found, 1)
    assert findings and record["status"].startswith("error-")


@pytest.mark.parametrize("tool", CASES)
def test_report_with_errors_never_passes(monkeypatch, tmp_path, tool):
    clean, _ = CASES[tool]
    report = ({"errors": [{"message": SECRET}]} if tool in {"gitleaks", "osv-scanner", "pip-audit"}
              else dict(clean, errors=[{"message": SECRET}]))
    record, findings, raw, _ = run(monkeypatch, tmp_path, tool, report, 0)
    assert record["status"].startswith("error-")
    notes = " ".join(a._scan_notes({"findings": findings, "tools": {"run": [record], "skipped": []}}))
    reason = "reported errors; scan incomplete" if tool in {"bandit", "semgrep"} else "could not be read"
    assert tool in notes and reason in notes and SECRET not in notes + raw


def test_pip_audit_skipped_packages_are_named_without_the_reason(monkeypatch, tmp_path):
    report = {"dependencies": [{"name": "skip-one", "skip_reason": SECRET},
                               {"name": "skip-two", "skip_reason": SECRET},
                               {"name": "good", "version": "1", "vulns": [{"id": "PY-1"}]}], "fixes": []}
    record, findings, raw, _ = run(monkeypatch, tmp_path, "pip-audit", report, 0)
    notes = " ".join(a._scan_notes({"findings": findings, "tools": {"run": [record], "skipped": []}}))
    assert record["status"].startswith("error-") and findings
    assert "2" in notes and "skip-one" in notes and "skip-two" in notes and SECRET not in notes + raw


@pytest.mark.parametrize("results", [None, []])
def test_osv_clean_null_or_empty_results(monkeypatch, tmp_path, results):
    record, findings, _, _ = run(monkeypatch, tmp_path, "osv-scanner", {"results": results}, 0)
    assert record["status"] == "pass" and not findings


def test_osv_128_means_nothing_to_check(monkeypatch, tmp_path):
    record, _, _, _ = run(monkeypatch, tmp_path, "osv-scanner", {"results": []}, 128)
    notes = " ".join(a._scan_notes({"findings": [], "tools": {"run": [record], "skipped": []}}))
    assert record["status"].startswith("error-") and "nothing to check" in notes


@pytest.mark.parametrize("report", [[], [{"name": "lib", "version": "1", "vulns": []}]])
def test_pip_audit_bare_list_is_not_a_report(monkeypatch, tmp_path, report):
    record, findings, _, _ = run(monkeypatch, tmp_path, "pip-audit", report, 0)
    assert record["status"].startswith("error-") and not findings


@pytest.mark.parametrize("tool", ["ruff", "mypy", "pyright"])
def test_unread_tool_problems_are_explained(monkeypatch, tmp_path, tool):
    clean, _, _, _ = run(monkeypatch, tmp_path, tool, "", 0)
    bad, _, _, _ = run(monkeypatch, tmp_path, tool, "problem", 1)
    assert clean["status"] == "pass" and bad["status"].startswith("error-")
    notes = " ".join(a._scan_notes({"findings": [], "tools": {"run": [bad], "skipped": []}}))
    assert tool in notes and "does not read" in notes and "run" in notes.lower()


def test_non_python_project_plans_security_tools(tmp_path):
    (tmp_path / "main.js").write_text("let x = 1;", encoding="utf-8")
    manifest = a.load_manifest(tmp_path)
    plan = a.build_plan(
        tmp_path, "change", manifest, a.detect_project(tmp_path, manifest), a.load_baseline(tmp_path), {}
    )
    assert {"gitleaks", "semgrep", "osv-scanner"} <= {spec["tool_id"] for spec in plan.tools}


def test_non_python_project_surfaces_a_secret_and_names_unrun_scanners(tmp_path, monkeypatch):
    (tmp_path / "main.js").write_text("let x = 1;", encoding="utf-8")
    script = tmp_path / "fake.py.txt"
    script.write_text(
        "import json, sys; print(json.dumps([{'RuleID':'key','File':'main.js',"
        "'StartLine':1,'Severity':'high'}])); sys.exit(1)", encoding="utf-8"
    )
    manifest = a.load_manifest(tmp_path)
    manifest["tools"]["gitleaks"] = {"command": [sys.executable, str(script)]}
    monkeypatch.setattr(a.shutil, "which", lambda _: None)
    plan = a.build_plan(
        tmp_path, "change", manifest, a.detect_project(tmp_path, manifest), a.load_baseline(tmp_path), {}
    )
    result = a.apply_baseline(a.run_plan(plan), plan.baseline, manifest, [])
    assert any(f["tool_id"] == "gitleaks" and f["blocking"] for f in result.findings)
    notes = " ".join(a._scan_notes(a._artifact_from_result(result, [])))
    assert "semgrep is not configured" in notes and "osv-scanner" in notes and "network disabled" in notes


def test_disabled_security_tools_are_named_in_summary(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("x = 1", encoding="utf-8")
    manifest = a.load_manifest(tmp_path)
    manifest["tools"].update({tool: {"enabled": False} for tool in a.SECURITY_TOOLS})
    monkeypatch.setattr(a.shutil, "which", lambda _: None)
    plan = a.build_plan(
        tmp_path, "change", manifest, a.detect_project(tmp_path, manifest), a.load_baseline(tmp_path), {}
    )
    result = a.run_plan(plan)
    notes = " ".join(a._scan_notes(a._artifact_from_result(result, [])))
    assert all(f"{tool} is disabled" in notes for tool in a.SECURITY_TOOLS)
