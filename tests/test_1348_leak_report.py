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
            f"import sys\nsys.stdout.write({stdout!r}); sys.stderr.write({stderr!r}); sys.stdout.flush()\n"
            + (f"sys.exit({code})\n" if code is not None else "import time; time.sleep(30)\n"), encoding="utf-8")
        config[name] = {"command": [sys.executable, str(script)], "timeout_seconds": 5 if code is None else 60}
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps({"schema_version": 1, "tools": config}), encoding="utf-8")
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
