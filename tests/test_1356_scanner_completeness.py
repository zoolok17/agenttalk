"""Scanner stand-ins: pip-audit 2.0.0, 2.7.3 and main; osv-scanner v2 output docs."""
import json
import subprocess
import sys

import pytest

from agenttalk import assurance as a


SECRET = "invented-password-for-test-1356"


@pytest.mark.parametrize(
    ("status", "expected"),
    [("pass", "good"), ("fail-advisory", "good"), ("fail-blocking", "unknown"),
     ("error-optional-tool", "unknown"), ("error-required-tool", "unknown"),
     ("timeout-optional", "unknown"), ("timeout-required", "unknown")],
)
def test_secure_requires_each_started_security_tool_to_finish(tmp_path, status, expected):
    runs = [{"tool_id": tool, "dimension": dim, "status": "pass", "required": False}
            for tool, dim in [("bandit", "security"), ("gitleaks", "secrets"), ("osv-scanner", "deps")]]
    runs.append({"tool_id": "pip-audit", "dimension": "deps", "status": status,
                 "required": status in {"error-required-tool", "timeout-required"}})
    findings = ([{"tool_id": "pip-audit", "dimension": "deps", "blocking": True}]
                if status == "fail-blocking" else [])
    result = a.ScanResult(root=tmp_path, profile="quick", manifest={}, baseline={}, detection={}, provenance={},
                          tools_considered=[], tools_run=runs, tools_skipped=[], required_missing=[],
                          findings=findings, residual_risk=[], runner_errors=[], run_id="test")
    attestation = a._derive_attestation(result)
    assert attestation["SECURE"] == expected
    if status.startswith(("error-", "timeout-")):
        assert any("SECURE: pip-audit did not check everything" in r for r in attestation["reasons"])
    if findings:
        assert "SECURE: blocking finding present" in attestation["reasons"]


def test_secure_keeps_both_blocking_and_incomplete_reasons(tmp_path):
    result = a.ScanResult(root=tmp_path, profile="quick", manifest={}, baseline={}, detection={}, provenance={},
                          tools_considered=[], tools_run=[{"tool_id": "pip-audit", "dimension": "deps",
                          "status": "error-optional-tool", "required": False}], tools_skipped=[],
                          required_missing=[], findings=[{"tool_id": "pip-audit", "dimension": "deps",
                          "blocking": True}], residual_risk=[], runner_errors=[], run_id="test")
    attestation = a._derive_attestation(result)
    assert attestation["SECURE"] == "unknown"
    assert "SECURE: blocking finding present" in attestation["reasons"]
    assert "SECURE: pip-audit did not check everything" in attestation["reasons"]


def test_javascript_placeholder_is_not_reported_as_error():
    artifact = {"findings": [], "tools": {"run": [{"tool_id": "js_ts-basic", "status": "skipped-not-applicable"}],
                                          "skipped": []}}
    notes = " ".join(a._scan_notes(artifact))
    assert "agenttalk has no JavaScript or TypeScript check of its own yet" in notes
    assert "js_ts-basic ended with an error" not in notes


def test_missing_tool_and_javascript_placeholder_do_not_make_secure_unknown(tmp_path):
    runs = [{"tool_id": tool, "dimension": dim, "status": "pass", "required": False}
            for tool, dim in [("bandit", "security"), ("gitleaks", "secrets"), ("osv-scanner", "deps")]]
    runs.append({"tool_id": "js_ts-basic", "dimension": "quality", "status": "skipped-not-applicable"})
    result = a.ScanResult(root=tmp_path, profile="quick", manifest={}, baseline={}, detection={}, provenance={},
                          tools_considered=[], tools_run=runs, tools_skipped=[{"tool_id": "pip-audit",
                          "status": "skipped-not-installed", "required": False}], required_missing=[],
                          findings=[], residual_risk=[], runner_errors=[], run_id="test")
    assert a._derive_attestation(result)["SECURE"] == "good"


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


def test_incomplete_report_keeps_finding_and_incomplete_reason_after_baseline(monkeypatch, tmp_path):
    report = dict(CASES["semgrep"][1], errors=[{"message": SECRET}])
    record, findings, _, _ = run(monkeypatch, tmp_path, "semgrep", report, 1)
    result = a.ScanResult(root=tmp_path, profile="change", manifest=a._default_manifest(),
                          baseline=a._default_baseline(), detection={}, provenance={}, tools_considered=[],
                          tools_run=[record], tools_skipped=[], required_missing=[], findings=findings,
                          residual_risk=[], runner_errors=[], run_id="test")
    a.apply_baseline(result, result.baseline, result.manifest)
    assert any(finding["blocking"] for finding in result.findings)
    attestation = a._derive_attestation(result)
    assert attestation["SECURE"] == "unknown"
    assert "SECURE: blocking finding present" in attestation["reasons"]
    assert "SECURE: semgrep did not check everything" in attestation["reasons"]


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


def test_pip_audit_older_list_finding_remains_visible(monkeypatch, tmp_path):
    report = [{"name": "lib", "version": "1", "vulns": [{"id": "PY-1"}]}]
    record, findings, _, _ = run(monkeypatch, tmp_path, "pip-audit", report, 1)
    assert record["status"] == "fail-blocking" and [f["rule_id"] for f in findings] == ["PY-1"]


@pytest.mark.parametrize("vulns", [None, 7])
def test_pip_audit_invalid_vulns_are_unreadable_without_crashing(monkeypatch, tmp_path, vulns):
    report = {"dependencies": [{"name": "lib", "vulns": vulns},
                               {"name": "good", "vulns": [{"id": "PY-1"}]}]}
    record, findings, _, _ = run(monkeypatch, tmp_path, "pip-audit", report, 0)
    assert record["status"].startswith("error-") and "could not be read" in record["report_reason"]
    assert [f["rule_id"] for f in findings] == ["PY-1"]


def test_pip_audit_old_list_names_skipped_packages(monkeypatch, tmp_path):
    record, _, raw, _ = run(monkeypatch, tmp_path, "pip-audit", [{"name": "lib", "skip_reason": SECRET}], 0)
    assert record["status"].startswith("error-") and "lib" in record["report_reason"] and SECRET not in raw


@pytest.mark.parametrize(("pip_report", "status"), [
    ({"dependencies": [{"name": "lib", "vulns": None}]}, "error-"),
    ({"dependencies": [{"name": "lib", "vulns": [{"id": "PY-1"}]}], "vulnerabilities": None}, "fail-blocking"),
])
def test_bad_pip_audit_does_not_hide_later_tool_findings(monkeypatch, tmp_path, pip_report, status):
    manifest = a.load_manifest(tmp_path)
    plan = a.build_plan(tmp_path, "change", manifest, a.detect_project(tmp_path, manifest),
                        a.load_baseline(tmp_path), {})
    plan.tools = [{"tool_id": "pip-audit", "dimension": "deps", "command": ["pip-audit"]},
                  {"tool_id": "gitleaks", "dimension": "secrets", "command": ["gitleaks"]}]
    reports = {"pip-audit": pip_report,
               "gitleaks": [{"RuleID": "leak", "File": "app.py", "StartLine": 1}]}
    monkeypatch.setattr(a.subprocess, "run", lambda command, **kwargs: subprocess.CompletedProcess(
        command, 1, stdout=json.dumps(reports[command[0]]), stderr=""))
    result = a.run_plan(plan)
    assert any(run["tool_id"] == "pip-audit" and run["status"].startswith(status) for run in result.tools_run)
    assert any(finding["tool_id"] == "gitleaks" for finding in result.findings)


@pytest.mark.parametrize("tool", ["ruff", "mypy", "pyright"])
@pytest.mark.parametrize("report", [[{"rule_id": "X1", "severity": "high"}],
                                   {"findings": [{"rule_id": "X1", "severity": "high"}]}])
def test_custom_checker_json_finding_blocks(monkeypatch, tmp_path, tool, report):
    record, findings, _, _ = run(monkeypatch, tmp_path, tool, report, 0)
    assert record["status"] == "fail-blocking" and [f["rule_id"] for f in findings] == ["X1"]


@pytest.mark.parametrize("tool", ["ruff", "mypy", "pyright"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_configured_checker_json_finding_blocks_scan(tmp_path, monkeypatch, tool, wrapped):
    (tmp_path / "app.py").write_text("x = 1", encoding="utf-8")
    report = [{"rule_id": "X1", "severity": "high"}]
    if wrapped:
        report = {"findings": report}
    script = tmp_path / "report.py.txt"
    script.write_text("print(" + repr(json.dumps(report)) + ")", encoding="utf-8")
    config = tmp_path / ".agenttalk" / "assurance.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"schema_version": 1, "tools": {tool: {"command": [sys.executable, str(script)]}}}),
                      encoding="utf-8")
    manifest = a.load_manifest(tmp_path)
    monkeypatch.setattr(a.shutil, "which", lambda _: None)
    plan = a.build_plan(tmp_path, "change", manifest, a.detect_project(tmp_path, manifest),
                        a.load_baseline(tmp_path), {})
    result = a.apply_baseline(a.run_plan(plan), plan.baseline, manifest, [])
    assert any(f["tool_id"] == tool and f["blocking"] for f in result.findings)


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
