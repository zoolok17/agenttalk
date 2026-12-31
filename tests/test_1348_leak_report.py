"""#1348: the scan says that a password was found, and never writes the password down.

The scanners here are stand-ins that print what gitleaks and bandit print. Every "password" is invented.
"""

import json
import sys

import pytest

from agenttalk import assurance

SECRET = "invented-password-for-test-1348"
GITLEAKS = [{"RuleID": "generic-api-key", "Description": "Generic API Key", "StartLine": 3, "File": "app.py",
             "Secret": SECRET, "Match": f'password = "{SECRET}"'}]
BANDIT = {"errors": [], "results": [{"test_id": "B105", "filename": "./app.py", "line_number": line,
                                     "issue_severity": "LOW", "code": f'3 password = "{SECRET}"',
                                     "issue_text": f"Possible hardcoded password: '{SECRET}'"} for line in (3, 9)]}


@pytest.fixture
def no_scanners(monkeypatch):
    """No scanner of this machine is found: only the stand-ins run."""
    monkeypatch.setattr(assurance.shutil, "which", lambda _name: None)


def scan(tmp_path, capsys, **tools):
    """Run the scan with the named stand-ins; return what a person can read: screen, summary, artifact, every file."""
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_text("greeting = 1\n", encoding="utf-8")
    config = {}
    for name, (stdout, stderr, code) in tools.items():
        script = tmp_path / f"stand_in_{name}.py"
        script.write_text(
            f"import sys\nsys.stdout.write({stdout!r}); sys.stderr.write({stderr!r})\n"
            "sys.stdout.flush(); sys.stderr.flush()\n"
            + (f"sys.exit({code})\n" if code is not None else "import time; time.sleep(30)\n"), encoding="utf-8")
        config[name] = {"command": [sys.executable, str(script)], "timeout_seconds": 5 if code is None else 60}
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"schema_version": 1, "tools": config, "profiles": {"change": {"network_allowed": {
        "osv-scanner": True, "pip-audit": True}}}}), encoding="utf-8")
    assert assurance.main(["--root", str(root), "--manifest", str(manifest), "--out", "runs"]) == 0
    screen = capsys.readouterr()
    run = next((root / "runs").iterdir())
    files = "".join(path.read_text(encoding="utf-8") for path in run.rglob("*") if path.is_file())
    artifact = json.loads((run / "artifact.json").read_text(encoding="utf-8"))
    assert SECRET not in files
    assert SECRET not in screen.out + screen.err
    return screen.out, (run / "summary.md").read_text(encoding="utf-8"), artifact


def found(artifact, tool):
    return [(f["path"], f["line"], f["blocking"]) for f in artifact["findings"] if f["tool_id"] == tool]


def status(artifact, tool):
    return [run["status"] for run in artifact["tools"]["run"] if run["tool_id"] == tool]


def test_a_password_that_gitleaks_finds_blocks_and_is_not_written_down(tmp_path, capsys, no_scanners):
    screen, summary, artifact = scan(tmp_path, capsys, gitleaks=(json.dumps(GITLEAKS), "leaks found: 1\n", 1))
    assert found(artifact, "gitleaks") == [("app.py", 3, True)]
    for text in (screen, summary):
        assert "Passwords or keys found: app.py line 3" in text
        assert "No passwords or keys found" not in text


def test_a_password_that_bandit_finds_blocks_and_is_not_written_down(tmp_path, capsys, no_scanners):
    screen, summary, artifact = scan(tmp_path, capsys, gitleaks=("[]", "", 0), bandit=(json.dumps(BANDIT), "", 1))
    assert found(artifact, "bandit") == [("./app.py", 3, True), ("./app.py", 9, True)]
    assert len({f["fingerprint"] for f in artifact["findings"] if f["tool_id"] == "bandit"}) == 2
    for text in (screen, summary):
        assert "Passwords or keys found: app.py line 3, app.py line 9\n" in text


def test_only_a_clean_run_says_that_nothing_was_found(tmp_path, capsys, no_scanners):
    screen, summary, _ = scan(tmp_path, capsys, gitleaks=("[]", "no leaks found\n", 0))
    for text in (screen, summary):
        assert "No passwords or keys found by gitleaks." in text
        assert "bandit is not installed" in text  # and what else was not checked


@pytest.mark.parametrize("gitleaks, reason", [
    (("", "Failed to load config: {bad}\n", 1), "gitleaks ended with an error"),
    (("", '{"findings": [{"id": "not-a-finding"}]}\n', 1), "gitleaks ended with an error"),
    ((SECRET, "", 2), "gitleaks ended with an error"),
    ((json.dumps(GITLEAKS), "", None), "gitleaks did not finish in time"),
    (None, "gitleaks is not installed"),
])
def test_a_scanner_that_failed_is_named_and_is_no_finding(tmp_path, capsys, no_scanners, gitleaks, reason):
    screen, summary, artifact = scan(tmp_path, capsys, **({"gitleaks": gitleaks} if gitleaks else {}))
    assert found(artifact, "gitleaks") == []
    assert not status(artifact, "gitleaks") or status(artifact, "gitleaks")[0].startswith(("error-", "timeout-"))
    for text in (screen, summary):
        assert "Passwords and keys were NOT checked by gitleaks." in text
        assert reason in text
        assert "No passwords or keys found" not in text


def test_the_scanners_are_asked_for_a_report_that_can_be_read(tmp_path):
    manifest = assurance.load_manifest(tmp_path)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    plan = assurance.build_plan(tmp_path, "change", manifest, assurance.detect_project(tmp_path, manifest),
                                assurance.load_baseline(tmp_path), {})
    args = {spec["tool_id"]: spec.get("args", []) for spec in plan.tools}
    assert args["gitleaks"][-4:] == ["--report-path", "-", "--redact", "--no-banner"]
    assert args["bandit"] == ["-q", "-r", ".", "-f", "json"]


@pytest.mark.parametrize("name", ["./app.py", ".\\app.py"])
def test_a_password_that_both_scanners_find_is_named_once(tmp_path, capsys, no_scanners, name):
    report = {"errors": [], "results": [dict(BANDIT["results"][0], filename=name)]}
    leaks, hits = (json.dumps(GITLEAKS), "", 1), (json.dumps(report), "", 1)
    screen, summary, _ = scan(tmp_path, capsys, gitleaks=leaks, bandit=hits)
    for text in (screen, summary):
        assert "Passwords or keys found: app.py line 3\n" in text


SEMGREP = {"errors": [], "results": [{
    "check_id": "rules.password", "path": "app.py", "start": {"line": 7}, "message": f"found {SECRET}",
    "extra": {"message": f"found {SECRET}", "lines": f'p = "{SECRET}"', "severity": "ERROR"}}]}
REPORTS = {
    "gitleaks": GITLEAKS,
    "bandit": BANDIT,
    "semgrep": SEMGREP,
    "osv-scanner": {"results": [{"packages": [{"package": {"name": "libx", "ecosystem": "PyPI"}, "version": "1.0",
                    "vulnerabilities": [{"id": "OSV-1", "summary": f"leaks {SECRET}"}]}]}]},
    "pip-audit": {"dependencies": [{"name": "libx", "version": "1", "vulns": [
        {"id": "PY-1", "description": f"leaks {SECRET}"}]}], "fixes": []},
}
NOISE = f'error near password = "{SECRET}"\nsecond line\n'


def test_a_skipped_package_names_the_package_without_saving_its_reason(tmp_path, capsys, no_scanners):
    report = {"dependencies": [{"name": "skipped-package", "skip_reason": SECRET}], "fixes": []}
    screen, summary, artifact = scan(tmp_path, capsys, **{"pip-audit": (json.dumps(report), "", 0)})
    assert status(artifact, "pip-audit")[0].startswith("error-")
    assert "skipped 1 package(s): skipped-package" in screen and "skipped-package" in summary


@pytest.mark.parametrize("report", [
    # The earlier input form (#1356): no longer a report that can be read in full.
    {"vulnerabilities": [{"id": "PY-1", "description": f"leaks {SECRET}"}]},
    {"dependencies": [{"name": "libx", "version": "1", "vulns": [{"id": "PY-1", "description": f"leaks {SECRET}"}]},
                      {"name": "skipped-package", "skip_reason": SECRET}], "fixes": []},
], ids=["earlier-form", "package-skipped"])
def test_a_pip_audit_finding_blocks_even_when_its_report_is_incomplete(tmp_path, capsys, no_scanners, report):
    _, _, artifact = scan(tmp_path, capsys, **{"pip-audit": (json.dumps(report), "", 1)})
    assert [f["blocking"] for f in artifact["findings"] if f["tool_id"] == "pip-audit"] == [True]
    assert status(artifact, "pip-audit") == ["error-optional-tool"]
    assert "SECURE: blocking finding present" in artifact["attestation"]["reasons"]


@pytest.mark.parametrize("tool", sorted(assurance.SECURITY_TOOLS))
@pytest.mark.parametrize("ending", ["found", "failed", "timed out"])
def test_nothing_a_security_scanner_prints_is_saved_or_shown(tmp_path, capsys, no_scanners, tool, ending):
    stand_in = {"found": (json.dumps(REPORTS[tool]), NOISE, 1), "failed": (NOISE, NOISE, 2),
                "timed out": (json.dumps(REPORTS[tool]), NOISE, None)}[ending]
    screen, summary, artifact = scan(tmp_path, capsys, **{tool: stand_in})     # scan() searches every file
    raw = (next((tmp_path / "project" / "runs").iterdir()) / "raw" / f"{tool}.txt").read_text(encoding="utf-8")
    if ending == "found":
        assert found(artifact, tool)
        assert status(artifact, tool) == ["fail-blocking"]
        assert "error output" not in raw
    else:
        how = "ended with exit code 2" if ending == "failed" else "did not finish in time"
        assert not found(artifact, tool) and status(artifact, tool)[0].startswith(("error-", "timeout-"))
        assert f"{tool} {how}; 2 line(s) of error output, not saved. To see them, run by hand: " in raw
        assert f"stand_in_{tool}.py" in raw


def test_a_semgrep_find_keeps_rule_file_and_line_and_its_earlier_identity(tmp_path, capsys, no_scanners):
    _, _, artifact = scan(tmp_path, capsys, semgrep=(json.dumps(SEMGREP), "", 1))
    [finding] = [f for f in artifact["findings"] if f["tool_id"] == "semgrep"]
    assert (finding["rule_id"], finding["path"], finding["line"]) == ("rules.password", "app.py", 7)
    assert finding["message"] == "semgrep rule rules.password matched (the scanner's own text is not saved)"
    # an entry accepted before this change keeps matching
    assert finding["fingerprint"] == assurance.finding_fingerprint("semgrep", "rules.password", "app.py",
                                                                  "rules.password")


def test_accepting_one_password_does_not_accept_another_in_the_same_file(tmp_path, capsys, no_scanners):
    two = [dict(GITLEAKS[0]), dict(GITLEAKS[0], StartLine=9)]
    _, _, artifact = scan(tmp_path, capsys, gitleaks=(json.dumps(two), "", 1))
    assert len({f["fingerprint"] for f in artifact["findings"] if f["tool_id"] == "gitleaks"}) == 2


@pytest.mark.parametrize("tool, output", [
    ("gitleaks", ""), ("gitleaks", "not a report [] at all"), ("gitleaks", "{}"), ("gitleaks", "[1]"),
    ("gitleaks", '{"results": []}'), ("bandit", "[]"), ("bandit", "text"), ("semgrep", "{}"),
])
def test_a_report_that_cannot_be_read_is_not_a_clean_scan(tmp_path, capsys, no_scanners, tool, output):
    screen, summary, artifact = scan(tmp_path, capsys, **{tool: (output, "", 0)})
    assert status(artifact, tool)[0].startswith("error-")
    for text in (screen, summary):
        assert f"{tool} ended with an error" in text
        assert "No passwords or keys found" not in text


@pytest.mark.parametrize("tool, output", [("gitleaks", "[]\n"), ("bandit", '{"results": []}'),
                                          ("semgrep", '{"results": [], "errors": []}')])
def test_a_report_with_nothing_in_it_is_a_clean_scan(tmp_path, capsys, no_scanners, tool, output):
    _, _, artifact = scan(tmp_path, capsys, **{tool: (output, NOISE, 0)})
    assert status(artifact, tool) == ["pass"]
