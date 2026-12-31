import ast
import difflib
import json
import itertools
import os
import re
import runpy
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from agenttalk import dev_gate


@pytest.mark.parametrize(
    "state", ["complete", "missing", "no-field", "one-mode", "seven-values", "null", "string", "boolean", "part"]
)
def test_681_group_report_handles_missing_evidence_and_reports_collection_total(tmp_path, state):
    workflow = Path(".github/workflows/tests.yml").read_text()
    step = workflow.split("      - name: Report Windows group times", 1)[1].split("  windows-mode-trial:", 1)[0]
    source = textwrap.dedent(step.split("python -I - <<'PY'\n", 1)[1].split("          PY", 1)[0])
    evidence = tmp_path / "aggregate.json"
    if state != "missing":
        evidence.write_text(
            json.dumps(
                {
                    "legs": [
                        {
                            "ci_leg": "windows/3.10",
                            "pytest_group_times_ms": {},
                            "pytest_collection_times_ms": {
                                "pytest-source-py310": {"full": 100, "A": 20, "B": 30, "C": 10, "D": 5, "E": 5},
                                "pytest-wheel-py310": {"full": 200, "A": 40, "B": 50, "C": 20, "D": 5, "E": 5},
                            },
                        }
                    ]
                }
            )
        )
    if state == "part":
        # #378: a Windows part's row has one mode, with its full collection and its own group.
        evidence.write_text(json.dumps({"legs": [{
            "ci_leg": "windows/3.10", "part": "source-b",
            "pytest_group_times_ms": {"pytest-source-py310": {"B": 4000}},
            "pytest_collection_times_ms": {"pytest-source-py310": {"full": 100, "B": 30}},
        }]}))
    if state not in {"complete", "missing", "part"}:
        artifact = json.loads(evidence.read_text())
        leg = artifact["legs"][0]
        phases = leg["pytest_collection_times_ms"]
        if state == "no-field":
            leg.pop("pytest_collection_times_ms")
        elif state == "one-mode":
            phases.pop("pytest-wheel-py310")
        elif state == "seven-values":
            phases["pytest-source-py310"].pop("A")
        else:
            phases["pytest-source-py310"]["A"] = {"null": None, "string": "20", "boolean": True}[state]
        evidence.write_text(json.dumps(artifact))
    summary = tmp_path / "summary.md"
    result = subprocess.run(
        [sys.executable, "-I", "-c", source],
        capture_output=True,
        text=True,
        env={**os.environ, "EVIDENCE_PATH": str(evidence), "GITHUB_STEP_SUMMARY": str(summary)},
    )
    assert result.returncode == 0, result.stderr
    report = summary.read_text()
    if state == "missing":
        assert "aggregate evidence file is missing" in report
    elif state == "part":
        assert "| windows/3.10/source-b | pytest-source-py310 | B | 4.000 |" in report
        assert "| windows/3.10/source-b | 0.130 |" in report
    elif state != "complete":
        assert "| windows/3.10 | unavailable |" in report
    else:
        assert "| windows/3.10 | 0.490 |" in report


def test_ci_voting_jobs_invoke_only_the_committed_gate_plan() -> None:
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert "suite_once: ${{ steps.plan.outputs.suite_once }}" in workflow.split("  docs-checks:")[0]
    workflow = workflow.split("  windows-mode-trial:")[0]  # the existing voting jobs, not the extra experiment
    workflow = workflow.split("  dev-gate-leg:", 1)[1]  # full gate, not the docs-only checks

    assert "matrix: ${{ fromJSON(needs.scope.outputs.matrix) }}" in workflow
    assert "if: matrix.os.id == 'linux' && matrix.python-version == '3.14'" in workflow
    for job in workflow.split("  dev-gate-aggregate:"):
        assert "AGENTTALK_DEV_GATE_PR_ONLY: ${{ needs.scope.outputs.pr_only }}" in job
    assert "fetch-depth: 0" in workflow
    assert "AGENTTALK_DEV_GATE_SUITE_ONCE: ${{ needs.scope.outputs.suite_once }}" in workflow
    assert workflow.count("python -I -m agenttalk dev-gate") == 3
    assert "python -m agenttalk dev-gate" not in workflow
    assert workflow.count("python -I -m pip install -r dev-gate-requirements.txt") == 2
    assert workflow.count("python -I -m pip install --no-deps --no-build-isolation .") == 2
    assert "pip install -e" not in workflow
    for escaped_tool_argv in (
        "python -m pytest",
        "ruff check",
        "bandit -r",
        "pip-audit --strict",
        "semgrep scan",
        "zizmor .github",
        "gitleaks git",
        "python -m build",
    ):
        assert escaped_tool_argv not in workflow


def test_ci_evidence_actions_and_gitleaks_archive_are_immutable() -> None:
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")

    assert "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9" in workflow
    assert "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333" in workflow
    assert "gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz" in workflow
    assert "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb" in workflow
    assert "if-no-files-found: error" in workflow
    assert "if: always()" in workflow


def test_leg_upload_includes_the_json_and_its_sibling_logs() -> None:
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    leg = workflow.split("  dev-gate-aggregate:")[0]
    assert '--evidence "${{ runner.temp }}/dev-gate-evidence/dev-gate-evidence.json"' in leg
    assert "path: ${{ runner.temp }}/dev-gate-evidence/\n" in leg


@pytest.mark.parametrize("event,base", [("pull_request", "current"), ("pull_request", "before-1103"),
                                        ("pull_request", "before-suite-once"), ("push", "current"),
                                        ("schedule", "current"), ("workflow_dispatch", "current")])
def test_ci_matrix_uses_base_declaration_and_preserves_every_part_and_timeout(tmp_path, event, base):
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Declare the test matrix")[1].split("      - name: Classify")[0]
    script = textwrap.dedent(step.split("        run: |\n")[1])
    manifest = json.loads(Path("dev-gate.json").read_text(encoding="utf-8"))
    ci = manifest["profiles"]["release"]["ci"]
    if base != "current":
        ci.pop("pull_request_suite")
    if base == "before-1103":
        ci.pop("pull_request_python_minors")
        ci["python_minors"].remove("3.14")
    path = tmp_path / "dev-gate.json"
    path.write_text(json.dumps(manifest))
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                                 "commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, timeout=30)
    if event == "pull_request":
        # Commit the opposite rule, so reading HEAD instead of the base also fails this test.
        ci["pull_request_suite"] = "source" if base != "current" else "both"
        path.write_text(json.dumps(manifest))
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qam", "candidate"], cwd=tmp_path, check=True, timeout=30)
    output = tmp_path / "output"
    env = {**os.environ, "GITHUB_EVENT_NAME": event, "BASE_SHA": "HEAD^", "RUNNER_TEMP": tmp_path.as_posix(),
           "GITHUB_OUTPUT": output.as_posix()}
    subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-c", script],
                   cwd=tmp_path, env=env, check=True, timeout=30)
    values = dict(line.split("=", 1) for line in output.read_text().splitlines())
    pr = event == "pull_request" and base != "before-1103"
    once = pr and base == "current"
    assert values["pr_only"] == str(pr).lower()
    assert values["suite_once"] == str(once).lower()
    matrix = json.loads(values["matrix"])
    assert matrix["python-version"] == (["3.14"] if pr else ["3.10", "3.11", "3.12", "3.13", "3.14"])
    expected = [
        {"id": system, "runner": runner + "-latest", "part": part, "timeout_minutes": minutes}
        for system, runner, minutes in (("linux", "ubuntu", 90), ("windows", "windows", 165), ("macos", "macos", 150))
        for part in manifest["checks"]["pytest"][system + "_parts"]
        if not once or part.startswith("source")
    ]
    if once:
        for index, minutes in ((0, 180), (1, 195), (6, 180)):
            expected[index].update(package=True, timeout_minutes=minutes)
    assert matrix["os"] == expected
    assert len(matrix["os"]) * len(matrix["python-version"]) == (7 if once else 14 if pr else 70)
    assert "each macOS leg runs as two jobs, source and" in workflow
    windows_pytest_minutes = manifest["checks"]["pytest"]["windows_timeout_seconds"] / 60
    assert windows_pytest_minutes == 150 == 165 - 15
    assert "a part's 165-minute ceiling is that limit" in workflow
    assert manifest["checks"]["pytest"]["timeout_seconds"] / 60 == 120 == 150 - 30  # a macOS part: suite + 30 minutes
    assert "name: Report Windows group times" in workflow
    assert 'leg.get("pytest_group_times_ms", {})' in workflow


@pytest.mark.parametrize("source,package,expected", [
    ("success", "success", "success"), ("failure", "success", "failure"),
    ("success", "failure", "failure"), ("failure", "failure", "failure"),
])
def test_package_runs_after_either_source_result_and_both_count(source, package, expected):
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    step = workflow.split("        id: package\n")[1].split("      #")[0]
    condition = step.split("if: ${{ ")[1].split(" }}")[0]
    assert "!cancelled()" in condition
    values = {"matrix.os.package": True, "steps.gate.outcome": source, "steps.package.outcome": package}
    active = condition.replace("cancelled()", "cancelled")
    assert _gh_eval(active, values)
    assert not _gh_eval(active, {**values, "matrix.os.package": False})
    assert not _gh_eval(active, {**values, "cancelled": True})
    assert '--ci-leg "$CI_LEG"' in step and 'CI_LEG: ${{ matrix.os.id }}/${{ matrix.python-version }}' in step
    report = workflow.split("          GATE: ${{ ")[1].split(" }}")[0]
    assert _gh_eval(report, values) == expected
    assert _gh_eval(report, {**values, "matrix.os.package": False}) == source


def test_gate_step_passes_matrix_values_as_quoted_arguments():
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Run the committed gate\n", 1)[1].split("      #", 1)[0]
    settings, command = step.split("        run: >\n", 1)
    assert "shell: bash" in settings
    assert "CI_LEG: ${{ matrix.os.id }}/${{ matrix.python-version }}" in settings
    assert "CI_PART: ${{ matrix.os.part }}" in settings
    assert "matrix." not in command
    # Fold the YAML command and record the arguments without launching the gate.
    command = " ".join(line.strip() for line in command.splitlines()).replace("${{ runner.temp }}", "temp")
    script = 'python() { printf "%s\\n" "$@"; }\n' + command
    env = {**os.environ, "CI_LEG": "test system/3.14", "CI_PART": "two words"}
    result = subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-c", script], env=env,
                            text=True, capture_output=True, check=True, timeout=120)
    assert result.stdout.splitlines()[-6:] == [
        "--ci-leg", env["CI_LEG"], "--part", env["CI_PART"],
        "--evidence", "temp/dev-gate-evidence/dev-gate-evidence.json",
    ]


def test_xdist_parallel_is_scoped_to_posix_legs_by_the_matrix_not_dev_gate_py() -> None:
    """ci-xdist-posix: the OS-scoped decision (two xdist workers on
    Linux/macOS, Windows stays serial) must live in the workflow matrix
    expression, never as a runtime platform check inside dev_gate.py (which
    runs identically on every leg) - the two pytest-mode checks read only
    an opaque env var, the same shape as the existing
    AGENTTALK_AUTHORIZE_SYMLINK_DEVMODE/AGENTTALK_DEV_GATE_COMMITTED_SRC
    precedents."""
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert (
        "AGENTTALK_DEV_GATE_POSIX_PARALLEL: ${{ matrix.os.id != 'windows' && '1' || '' }}"
        in workflow
    )
    dev_gate_source = Path("src/agenttalk/dev_gate.py").read_text(encoding="utf-8")
    assert 'os.environ.get("AGENTTALK_DEV_GATE_POSIX_PARALLEL")' in dev_gate_source
    assert "sys.platform" not in dev_gate_source


# Every variable the dev-gate leg job sets, and who it is for. The gate runs pytest with
# an allowlisted environment, so a variable meant for the tests is lost unless the gate
# forwards it; a new variable must be given a role here (#320).
_LEG_ENV_ROLES = {
    # for the gate itself
    "PYTHONPATH": "gate",  # the gate sets its own per test mode
    "PYTHONDONTWRITEBYTECODE": "gate",  # the gate always sets it
    "AGENTTALK_DEV_GATE_POSIX_PARALLEL": "gate",  # read by dev_gate.py
    "AGENTTALK_DEV_GATE_PR_ONLY": "gate",  # marks each PR result so it cannot count toward a release
    # for the tests, forwarded: dev_gate.FORWARDED_TEST_VARIABLES
    "AGENTTALK_TEST_GATEWAY_PORTS": "forwarded",
    "AGENTTALK_TEST_BUILD_TOOLS": "forwarded",
    "AGENTTALK_TEST_REAL_BROWSER": "forwarded",  # the one permission to start a real web browser in a test
    # For the tests but deliberately not forwarded: it authorises tests/conftest.py to
    # switch on Windows developer mode, and with it CI and GITHUB_ACTIONS would have to
    # pass too. GitHub's hosted Windows runners are elevated and create symlinks
    # without developer mode; #320 showed no symlink test skips on a Windows leg.
    "AGENTTALK_AUTHORIZE_SYMLINK_DEVMODE": "not forwarded",
}


def _leg_env() -> dict[str, str]:
    """The env block of the dev-gate leg job, as name: raw value text."""
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    leg_job = workflow[workflow.index("  dev-gate-leg:\n"):workflow.index("  dev-gate-aggregate:\n")]
    leg_env = leg_job[leg_job.index("    env:\n") + len("    env:\n"):leg_job.index("    timeout-minutes:")]
    variables = {}
    for line in leg_env.splitlines():
        if line.startswith("      ") and not line.lstrip().startswith("#") and ":" in line:
            name, value = line.strip().split(":", 1)
            variables[name] = value.strip()
    return variables


def test_every_variable_the_dev_gate_leg_sets_has_a_declared_role() -> None:
    """A variable added to the leg job without a role here fails, so one meant for the
    tests cannot be dropped silently by the gate's allowlisted environment."""
    assert set(_leg_env()) == set(_LEG_ENV_ROLES)


def test_every_variable_meant_for_the_tests_is_forwarded_with_the_workflows_value() -> None:
    forwarded = {name for name, role in _LEG_ENV_ROLES.items() if role == "forwarded"}
    assert forwarded == set(dev_gate.FORWARDED_TEST_VARIABLES)
    leg_env = _leg_env()
    for name in forwarded:
        assert f"'{dev_gate.FORWARDED_TEST_VARIABLES[name]}'" in leg_env[name]


def test_every_dev_gate_leg_opts_in_to_the_gateway_port_tests() -> None:
    """#318: the gateway-port tests are skipped unless AGENTTALK_TEST_GATEWAY_PORTS=1;
    the dev-gate leg job (every matrix member) sets it, so CI coverage is unchanged."""
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    leg_job = workflow[workflow.index("  dev-gate-leg:\n"):workflow.index("  dev-gate-aggregate:\n")]
    leg_env = leg_job[leg_job.index("    env:\n"):leg_job.index("    timeout-minutes:")]
    assert "      AGENTTALK_TEST_GATEWAY_PORTS: '1'\n" in leg_env


def test_the_real_browser_permission_is_set_only_on_github_hosted_machines() -> None:
    """A test browser could sign in to the account of whoever uses the computer, so AGENTTALK_TEST_REAL_BROWSER=1 is
    set in the workflow only in jobs that run on GitHub's own machines: a runner label that is not "self-hosted", and
    for the matrix job a label made only of the hosted names. The value is always the string 1."""
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "self-hosted" not in workflow
    assert 'runners = {"linux": "ubuntu-latest", "windows": "windows-latest", "macos": "macos-latest"}' in workflow
    jobs = re.split(r"\n  (?=[a-z][a-z0-9-]*:\n)", workflow.split("\njobs:\n", 1)[1])
    setting = "      AGENTTALK_TEST_REAL_BROWSER: '1'\n"
    setters = [job for job in jobs if setting in job + "\n"]
    assert len(setters) == 2 and workflow.count("AGENTTALK_TEST_REAL_BROWSER:") == 2
    for job in setters:
        runs_on = re.search(r"\n    runs-on: (.+)\n", job).group(1)
        assert runs_on in ("${{ matrix.os.runner }}", "windows-latest"), runs_on


# The client-reference job is pinned too: only its two corrected advice sentences may change.
_EXPECTED_CLIENT_JOB = (
    '  client-reference-tripwire:\n' '    name: client-reference-tripwire\n' '    runs-on: ubuntu-latest\n'
    '    # Only a push or PR event has a meaningful base..head pair to diff; a\n'
    '    # scheduled/manual run has neither, so it is N/A rather than a false\n'
    '    # "checked, found nothing" pass - never claim a run that did not happen.\n'
    "    if: github.event_name == 'push' || github.event_name == 'pull_request'\n" '    permissions:\n'
    '      contents: read\n' '    steps:\n'
    '      - uses: actions/checkout@<pin>\n' '        with:\n'
    '          fetch-depth: 0\n' '          persist-credentials: false\n'
    '      - uses: actions/setup-python@<pin>\n' '        with:\n'
    "          python-version: '3.12'\n" '      - name: Check added lines for denylisted client references\n'
    '        env:\n' '          AGENTTALK_TRIPWIRE_SALT: ${{ secrets.AGENTTALK_TRIPWIRE_SALT }}\n'
    "          BASE_SHA: ${{ github.event_name == 'pull_request' && github.event.pull_request.base.s"
    'ha || github.event.before }}\n'
    "          HEAD_SHA: ${{ github.event_name == 'pull_request' && github.event.pull_request.head.s"
    'ha || github.sha }}\n'
    "          IS_FORK_PR: ${{ github.event_name == 'pull_request' && github.event.pull_request.head"
    '.repo.fork == true }}\n' '        run: |\n' '          set +e\n'
    '          python scripts/client_reference_tripwire.py check-diff "$BASE_SHA" "$HEAD_SHA" --repo' ' .\n'
    '          status=$?\n' '          set -e\n' '          case "$status" in\n' '            0)\n'
    '              echo "client-reference-tripwire: clean."\n' '              ;;\n' '            1)\n'
    '              echo "::error::client-reference-tripwire: denylisted content detected in added li'
    'nes - see the step output above for file/line; this blocks the merge."\n' '              exit 1\n'
    '              ;;\n' '            2)\n' '              if [ "$IS_FORK_PR" = "true" ]; then\n'
    '                echo "::error::client-reference-tripwire: HOLD - the salt secret is not exposed'
    " to fork-PR runs (GitHub's own security model). This check did NOT run and cannot be treated as"
    ' a pass. Before merging, a maintainer with repo secret access must push this exact commit to a '
    'branch in this repository and open a pull request from that branch into master; that pull-reque'
    'st run is the one that runs this job (a manual workflow_dispatch run or a push to a branch othe'
    'r than master skips it)."\n' '              else\n'
    '                echo "::error::client-reference-tripwire: HOLD - the salt secret is unavailable'
    ' in this run (AGENTTALK_TRIPWIRE_SALT is unset). This check did NOT run and cannot be treated a'
    's a pass. Provision the repo secret before merging."\n' '              fi\n' '              exit 1\n'
    '              ;;\n' '            *)\n'
    '              echo "::error::client-reference-tripwire: unexpected exit status $status - treati'
    'ng as a HOLD, not a pass."\n' '              exit 1\n' '              ;;\n' '          esac\n'
    '      - name: Check the full tracked tree for denylisted client references\n' '        env:\n'
    '          AGENTTALK_TRIPWIRE_SALT: ${{ secrets.AGENTTALK_TRIPWIRE_SALT }}\n'
    "          IS_FORK_PR: ${{ github.event_name == 'pull_request' && github.event.pull_request.head"
    '.repo.fork == true }}\n' '        run: |\n' '          set +e\n'
    '          python scripts/client_reference_tripwire.py check-tree --repo .\n' '          status=$?\n'
    '          set -e\n' '          case "$status" in\n' '            0)\n'
    '              echo "client-reference-tripwire (full tree): clean."\n' '              ;;\n' '            1)\n'
    '              echo "::error::client-reference-tripwire (full tree): denylisted content detected'
    ' in tracked files - see the step output above for file/line; this blocks the merge."\n' '              exit 1\n'
    '              ;;\n' '            2)\n' '              if [ "$IS_FORK_PR" = "true" ]; then\n'
    '                echo "::error::client-reference-tripwire (full tree): HOLD - the salt secret is'
    " not exposed to fork-PR runs (GitHub's own security model). This check did NOT run and cannot b"
    'e treated as a pass. Before merging, a maintainer with repo secret access must push this exact '
    'commit to a branch in this repository and open a pull request from that branch into master; tha'
    't pull-request run is the one that runs this job (a manual workflow_dispatch run or a push to a'
    ' branch other than master skips it)."\n' '              else\n'
    '                echo "::error::client-reference-tripwire (full tree): HOLD - the salt secret is'
    ' unavailable in this run (AGENTTALK_TRIPWIRE_SALT is unset). This check did NOT run and cannot '
    'be treated as a pass. Provision the repo secret before merging."\n' '              fi\n' '              exit 1\n'
    '              ;;\n' '            *)\n'
    '              echo "::error::client-reference-tripwire (full tree): unexpected exit status $sta'
    'tus - treating as a HOLD, not a pass."\n' '              exit 1\n' '              ;;\n' '          esac\n'
)
_EXPECTED_CODEQL_JOB = (
    '  codeql:\n' '    name: codeql (security-extended)\n' '    runs-on: ubuntu-latest\n' '    permissions:\n'
    '      security-events: write\n' '      actions: read\n' '      contents: read\n' '    steps:\n'
    '      - uses: actions/checkout@<pin>\n' '        with:\n'
    '          persist-credentials: false\n' '      - uses: github/codeql-action/init@<pin>  # <version>\n'
    '        with:\n' '          languages: python\n' '          queries: security-extended\n'
    '      - uses: github/codeql-action/analyze@<pin>  # <version>\n' '\n'
)
_OLD_TRIPWIRE_ADVICE = (
    'A maintainer with repo secret access must re-run this job (workflow_dispatch, or by pulling the'
    ' branch into a same-repo branch) before merging.'
)
_CODEQL_USE = re.compile(
    r"(?m)^(      - uses: github/codeql-action/(init|analyze))@([0-9a-f]{40})  # v(\d+)\.(\d+)\.(\d+)$"
)
_COMMON_ACTION_USE = re.compile(
    r"(?m)^(      - uses: actions/(?:checkout|setup-python))@[0-9a-f]{40}(?:[ \t]+#[^\r\n]*)?$"
)
_EXPECTED_CODEQL_HEADER = (
    "name: security\n\n"
    "on:\n  push:\n    branches: [master]\n  pull_request:\n    branches: [master]\n"
    "  schedule:\n    - cron: '17 9 * * 1'\n  workflow_dispatch:\n\n"
    "concurrency:\n  group: ${{ github.workflow }}-${{ github.ref }}\n"
    "  cancel-in-progress: ${{ github.ref != 'refs/heads/master' }}\n\n"
    "permissions:\n  contents: read\n\n"
)


def _header_differences(header: list[tuple[int, str]]) -> list[str]:
    """One line per difference, naming the file's line number (#1244)."""
    expected, found = _EXPECTED_CODEQL_HEADER.splitlines(), [line for _, line in header]
    differences = []
    for op, e1, e2, f1, f2 in difflib.SequenceMatcher(None, expected, found, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        pairs = min(e2 - e1, f2 - f1)
        for e, f in zip(range(e1, e1 + pairs), range(f1, f1 + pairs), strict=True):
            differences.append(f"line {header[f][0]} changed: expected {expected[e]!r}, found {found[f]!r}")
        for f in range(f1 + pairs, f2):
            differences.append(f"line {header[f][0]} is extra: {found[f]!r}")
        before = f"line {header[f2][0]}" if f2 < len(header) else "the jobs: line"
        for e in range(e1 + pairs, e2):
            differences.append(f"missing line {expected[e]!r} (expected before {before})")
    return differences


def _codeql_problems(workflow: str) -> list[str]:
    text = workflow.replace("\r\n", "\n")
    problems = []
    top = re.findall(r"(?m)^([a-zA-Z][\w-]*):", text)
    if top != ["name", "on", "concurrency", "permissions", "jobs"]:
        problems.append("top-level keys")
    prefix, sep, jobs = text.partition("\njobs:\n")
    if not sep:
        return problems + ["missing jobs"]
    header = [(n, line) for n, line in enumerate(prefix.splitlines(), 1) if not line.lstrip().startswith("#")]
    if [line for _, line in header] != _EXPECTED_CODEQL_HEADER.splitlines():
        problems.append("workflow header differs from the expected text (only whole comment lines are skipped;"
                        " blank lines and comments at the end of a setting line count):\n"
                        + "\n".join(_header_differences(header)))
    # Workflow shell bodies can contain '*' case arms; check only YAML outside those pinned bodies.
    yaml_lines = "\n".join(line.split("#", 1)[0] for line in prefix.splitlines())
    if re.search(r"(?m)^---\s*$|<<\s*:|(?:^|[\s\[,{])(?:&|\*)[\w-]+", yaml_lines):
        problems.append("YAML anchors, aliases, merges or documents")
    blocks = list(re.finditer(r"(?ms)^  ([\w-]+):\n.*?(?=^  [\w-]+:\n|\Z)", jobs))
    if [m.group(1) for m in blocks] != ["codeql", "client-reference-tripwire"]:
        return problems + ["jobs"]
    codeql = blocks[0].group()
    uses = list(_CODEQL_USE.finditer(codeql))
    if ([m.group(2) for m in uses] != ["init", "analyze"] or
            any(int(m.group(4)) < 4 for m in uses) or
            len({m.group(3, 4, 5, 6) for m in uses}) != 1):
        problems.append("CodeQL pins")
    normalized = _COMMON_ACTION_USE.sub(r"\1@<pin>", _CODEQL_USE.sub(r"\1@<pin>  # <version>", codeql))
    if normalized != _EXPECTED_CODEQL_JOB:
        problems.append("CodeQL structure")
    if _COMMON_ACTION_USE.sub(r"\1@<pin>", blocks[1].group()) != _EXPECTED_CLIENT_JOB:
        problems.append("client-reference structure or advice")
    return problems


def test_security_workflow_contains_only_declared_codeql_exception() -> None:
    workflow = Path(".github/workflows/security.yml").read_text(encoding="utf-8")
    problems = _codeql_problems(workflow)
    assert not problems, "\n".join(problems)
    assert workflow.count("a manual workflow_dispatch run or a push to a branch other than master skips it") == 2
    assert workflow.count("open a pull request from that branch into master") == 2


@pytest.mark.parametrize("kind", ["changed", "extra", "missing"])
def test_security_workflow_header_message_names_the_line(kind: str) -> None:
    # Each kind of edit is planted in a copy of the text; the real workflow file is only read.
    text = Path(".github/workflows/security.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    lines = text.splitlines()
    setting, read = "  workflow_dispatch:", "  contents: read"
    old, new, message = {
        "changed": (f"\n{read}\n", f"\n{read}  # read only\n",
                    f"line {lines.index(read) + 1} changed: expected {read!r}, found {read + '  # read only'!r}"),
        "extra": ("\npermissions:\n", "\npermissions:\n\n", f"line {lines.index(read) + 1} is extra: ''"),
        "missing": (f"\n{setting}\n", "\n",
                    f"missing line {setting!r} (expected before line {lines.index(setting) + 1})"),
    }[kind]
    problems = _codeql_problems(text.replace(old, new, 1))
    assert len(problems) == 1 and problems[0].startswith("workflow header"), problems
    assert message in problems[0].splitlines()[1:], problems[0]
    assert "blank lines and comments at the end of a setting line count" in problems[0]


@pytest.mark.parametrize("section", ['"env"', "'defaults'", "env "])
def test_security_workflow_rejects_quoted_or_spaced_top_level_section(section: str) -> None:
    workflow = Path(".github/workflows/security.yml").read_text(encoding="utf-8")
    modified = workflow.replace("\npermissions:\n", f"\n{section}: {{evil: true}}\npermissions:\n", 1)
    assert modified != workflow
    assert _codeql_problems(modified)


def test_security_workflow_rejects_changed_cancellation_rule() -> None:
    workflow = Path(".github/workflows/security.yml").read_text(encoding="utf-8")
    original = "cancel-in-progress: ${{ github.ref != 'refs/heads/master' }}"
    modified = workflow.replace(original, "cancel-in-progress: true", 1)
    assert modified != workflow
    assert _codeql_problems(modified)


@pytest.mark.parametrize("action", ["checkout", "setup-python"])
@pytest.mark.parametrize("pin", ["a" * 40 + "  # v99.0.0", "b" * 40])
def test_security_workflow_accepts_updated_action_commit(action: str, pin: str) -> None:
    workflow = Path(".github/workflows/security.yml").read_text(encoding="utf-8")
    updated, count = re.subn(
        rf"(uses: actions/{action}@)[0-9a-f]{{40}}  # v\d+\.\d+\.\d+",
        lambda match: match.group(1) + pin,
        workflow,
    )
    assert count == (2 if action == "checkout" else 1)
    assert not _codeql_problems(updated)


_HARMFUL_EDITS = [
    "init-if", "analyze-if", "job-if", "continue", "skip", "upload-never", "upload-false", "category",
    "config", "tools", "env", "permissions", "trigger", "different-pin", "tag", "short-version", "anchor",
    "language", "old-advice", "recommend-dispatch", "extra-job", "extra-document", "workflow-permissions",
    "extra-top-key", "old-major", "different-version", "alias", "merge", "ignored-path",
    "checkout-tag", "setup-python-removed", "checkout-uppercase", "setup-python-uppercase",
]


@pytest.mark.parametrize("damage", _HARMFUL_EDITS)
def test_security_workflow_rejects_harmful_edits(damage: str) -> None:
    text = Path(".github/workflows/security.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    codeql = next(_CODEQL_USE.finditer(text))
    major, minor, patch = codeql.group(4, 5, 6)
    version = f"  # v{major}.{minor}.{patch}"
    replacements = {
        "job-if": ("  codeql:\n", "  codeql:\n    if: false\n"),
        "continue": ("    runs-on: ubuntu-latest\n", "    continue-on-error: true\n    runs-on: ubuntu-latest\n"),
        "skip": ("          queries: security-extended\n", "          queries: security-extended\n"
                 "          skip-queries: true\n"),
        "config": ("          languages: python\n", "          config-file: bad.yml\n          languages: python\n"),
        "tools": ("          languages: python\n", "          tools: latest\n          languages: python\n"),
        "env": ("  codeql:\n", "  codeql:\n    env: {CODEQL_SKIP: true}\n"),
        "permissions": ("      security-events: write", "      security-events: read"),
        "workflow-permissions": ("permissions:\n  contents: read", "permissions:\n  contents: write"),
        "extra-top-key": ("jobs:\n", "unexpected: true\njobs:\n"),
        "trigger": ("  pull_request:\n    branches: [master]\n", ""),
        "short-version": (version, f"  # v{major}"),
        "different-version": (version, f"  # v{major}.{minor}.{int(patch) + 1}"),
        "anchor": ("concurrency:\n", "concurrency: &settings\n"),
        "alias": ("concurrency:\n", "concurrency: *settings\n"),
        "merge": ("concurrency:\n", "concurrency:\n  <<: *settings\n"),
        "ignored-path": ("    branches: [master]\n", "    branches: [master]\n    paths-ignore: ['src/**']\n"),
        "language": ("          languages: python", "          languages: javascript"),
        "extra-document": ("name: security\n", "---\nname: security\n"),
        "recommend-dispatch": ("a manual workflow_dispatch run or a push to a branch other than master skips it",
                               "run workflow_dispatch to run this job"),
    }
    if damage == "checkout-tag":
        changed = re.sub(r"(uses: actions/checkout@)[0-9a-f]{40}", r"\1v7", text, count=1)
    elif damage in {"checkout-uppercase", "setup-python-uppercase"}:
        action = damage.removesuffix("-uppercase")
        changed = re.sub(rf"(uses: actions/{action}@)[0-9a-f]{{40}}", lambda m: m.group(1) + "A" * 40, text, count=1)
    elif damage == "setup-python-removed":
        changed = re.sub(
            r"(?m)^      - uses: actions/setup-python@[^\n]*\n        with:\n          python-version: '[^']+'\n",
            "", text, count=1,
        )
    elif damage in {"init-if", "analyze-if", "upload-never", "upload-false", "category"}:
        action = "init" if damage == "init-if" else "analyze"
        added = {"init-if": "if: false", "analyze-if": "if: false",
                 "upload-never": "with:\n          upload: never", "upload-false": "with:\n          upload: false",
                 "category": "with:\n          category: altered"}[damage]
        changed = _CODEQL_USE.sub(
            lambda m: m.group() + "\n        " + added if m.group(2) == action else m.group(), text
        )
    elif damage in {"different-pin", "tag"}:
        pin = ("0" if codeql.group(3) != "0" * 40 else "1") * 40 if damage == "different-pin" else "v4"
        changed = _CODEQL_USE.sub(
            lambda m: m.group().replace(m.group(3), pin) if m.group(2) == "init" else m.group(), text
        )
    elif damage == "extra-job":
        changed = text + "  unwanted:\n    if: false\n"
    elif damage == "old-major":
        changed = text.replace(version, f"  # v3.{minor}.{patch}")
    elif damage == "old-advice":
        corrected = "Before merging, a maintainer with repo secret access must push this exact commit"
        line = next(line for line in text.splitlines() if corrected in line)
        changed = text.replace(line, line[:line.index(corrected)] + _OLD_TRIPWIRE_ADVICE + '"', 1)
    else:
        before, after = replacements[damage]
        changed = text.replace(before, after, 1)
    assert changed != text
    assert _codeql_problems(changed), damage


def test_codeql_update_preserves_all_harmful_edit_checks(monkeypatch) -> None:
    path = Path(".github/workflows/security.yml")
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    matches = list(_CODEQL_USE.finditer(text))
    assert len(matches) == 2
    first = matches[0]
    pin = "0" * 40 if first.group(3) != "0" * 40 else "1" * 40
    version = f"{first.group(4)}.{first.group(5)}.{int(first.group(6)) + 1}"
    updated = _CODEQL_USE.sub(lambda m: f"{m.group(1)}@{pin}  # v{version}", text)
    assert updated != text
    assert not _codeql_problems(updated)
    original_read_text = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *args, **kwargs: (
        updated if self == path else original_read_text(self, *args, **kwargs)
    ))
    for damage in _HARMFUL_EDITS:
        test_security_workflow_rejects_harmful_edits(damage)



def _scope():
    return runpy.run_path("scripts/ci_scope.py")


def _bash():
    bash = shutil.which("bash")
    if sys.platform == "win32":
        # PATH's bash may be the WSL launcher, even when Git for Windows is installed.
        git = shutil.which("git")
        parents = Path(git).resolve().parents if git else ()
        bash = next((str(parent / folder / "bash.exe") for parent in parents
                     for folder in ("bin", "usr/bin") if (parent / folder / "bash.exe").is_file()), None)
    assert bash and Path(bash).is_file(), "Git Bash (Windows) or bash is needed for the CI shell contract"
    return bash


@pytest.mark.parametrize("git_folder", ["cmd", "mingw64/bin", "usr/bin"])
@pytest.mark.parametrize("bash_folder", ["bin", "usr/bin"])
def test_windows_bash_searches_git_parents_not_the_wsl_stub(tmp_path, monkeypatch, git_folder, bash_folder):
    git = tmp_path / "Git" / git_folder / "git.exe"
    bash = tmp_path / "Git" / bash_folder / "bash.exe"
    stub = tmp_path / "Windows/System32/bash.exe"
    for path in (git, bash, stub):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(shutil, "which", lambda name: str(git if name == "git" else stub))
    assert Path(_bash()) == bash


def test_windows_bash_refuses_the_wsl_stub_when_git_is_absent(tmp_path, monkeypatch):
    stub = tmp_path / "Windows/System32/bash.exe"
    stub.parent.mkdir(parents=True)
    stub.touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "git" else str(stub))
    with pytest.raises(AssertionError, match="Git Bash"):
        _bash()


@pytest.mark.parametrize("source", ["# comment-only.md\n", 'DOC = f"{folder}/formatted-only.md"\n'])
def test_mentions_without_a_complete_string_literal_require_full_checks(tmp_path, source):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_reference.py").write_text(source, encoding="utf-8")
    name = "comment-only.md" if source.startswith("#") else "formatted-only.md"
    assert not _scope()["docs_only"]([f"docs/{name}"], tmp_path)


def test_document_reference_in_nested_test_folder_requires_full_checks(tmp_path):
    nested = tmp_path / "tests/support"
    nested.mkdir(parents=True)
    (nested / "reader.py").write_text('DOC = "nested-only.md"\n', encoding="utf-8")
    assert not _scope()["docs_only"](["docs/nested-only.md"], tmp_path)


@pytest.mark.parametrize("paths, expected", [
    (["README.md"], True), (["CHANGELOG.md"], True), (["SECURITY.md"], True),
    (["docs/guide.md", "docs/design/a plan.md", "README.md"], True),
    ([], False), (["docs/example.py"], False), (["design/prototype.html"], False),
    (["src/agenttalk/README.md"], False), (["src/agenttalk/skills/foo/SKILL.md"], False),
    (["skills/foo/SKILL.md"], False), (["tests/README.md"], False),
    ([".github/README.md"], False), ([".github/workflows/tests.yml"], False),
    (["pyproject.toml"], False), (["CHANGELOG.md", "src/agenttalk/cli.py"], False),
    (["docs/../src/a.md"], False), (["docs/SKILL.md"], False),
    (["docs/skills/a.md"], False), (["docs/a.md\nsource.py"], False),
    (["changelog.d/285-x.fixed.md"], True), (["changelog.d/285-x.fixed.md", "src/agenttalk/cli.py"], False),
    (["changelog.d/285-x.fixed.py"], False),
])
def test_docs_only_is_a_narrow_all_files_rule(paths, expected, tmp_path):
    (tmp_path / "tests").mkdir()
    assert _scope()["docs_only"](paths, tmp_path) is expected


def test_an_entry_file_a_test_names_is_not_on_the_lighter_path(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_reader.py").write_text('read("285-x.fixed.md")\n', encoding="utf-8")
    assert not _scope()["docs_only"](["changelog.d/285-x.fixed.md"], tmp_path)


def test_documents_used_by_tests_are_never_skippable():
    classify = _scope()["docs_only"]
    for path in ("docs/supervisor-hosting.md", "docs/ISSUES.md",
                 "docs/examples/write-for-humans-samples.md", "README.md", "CHANGELOG.md"):
        assert not classify([path], Path.cwd()), path


@pytest.mark.parametrize("name", ["new-contract.md", "new contract.md", "quoted'contract.md"])
def test_new_document_reference_automatically_requires_full_checks(tmp_path, name):
    tests = tmp_path / "tests"
    tests.mkdir()
    path = f"docs/{name}"
    classify = _scope()["docs_only"]
    assert classify([path], tmp_path)
    (tests / "test_new.py").write_text(
        f'from pathlib import Path\ndef test_doc():\n    Path({path!r}).read_text()\n',
        encoding="utf-8",
    )
    assert not classify([path], tmp_path)


def test_computed_document_read_cannot_silently_escape_the_scope_scan(tmp_path):
    from doc_read_guard import DocReadGuard

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ci_scope.py").write_text(Path("scripts/ci_scope.py").read_text(encoding="utf-8"),
                                                 encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "docs").mkdir()
    document = tmp_path / "docs" / ("-".join(["computed", "name"]) + ".md")
    document.write_text("test input", encoding="utf-8")
    guard = DocReadGuard(tmp_path)
    with pytest.raises(AssertionError, match="Tests opened documents that CI would skip"):
        with guard.check():
            document.read_text(encoding="utf-8")
    # Once declared in a test, the same read needs the full gate and is allowed.
    (tmp_path / "tests/test_reader.py").write_text(f'DOC = {document.name!r}\n', encoding="utf-8")
    guard = DocReadGuard(tmp_path)
    with guard.check():
        document.read_text(encoding="utf-8")


def _guard_probe(tmp_path, *, phase, workers=0, classifier=True):
    (tmp_path / "tests").mkdir()
    (tmp_path / "docs").mkdir()
    document = tmp_path / "docs" / ("-".join(["Unlisted", "Guide"]) + ".md")
    document.write_text("test input", encoding="utf-8")
    if classifier:
        (tmp_path / "scripts").mkdir()
        shutil.copyfile("scripts/ci_scope.py", tmp_path / "scripts/ci_scope.py")
    # Copy the actual guard hooks, without unrelated gateway or process fixtures.
    source = Path("tests/conftest.py").read_text(encoding="utf-8")
    names = {"pytest_sessionstart", "pytest_sessionfinish", "pytest_make_collect_report",
             "pytest_runtest_makereport", "_check_document_reads"}
    hooks = ["\n".join(source.splitlines()[min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1:
                                           node.end_lineno])
             for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name in names]
    (tmp_path / "tests/conftest.py").write_text(
        "import pytest\nimport warnings\nfrom pathlib import Path\nfrom doc_read_guard import DocReadGuard\n"
        + "\n".join(hooks),
        encoding="utf-8",
    )
    read = '(Path("docs") / ("-".join(["Unlisted", "Guide"]) + ".md")).read_text()'
    body = {
        "collection": read + '\ndef test_ok():\n    pass\n',
        "test": 'def test_ok():\n    ' + read + '\n',
        "session-teardown": '@pytest.fixture(scope="session", autouse=True)\ndef late_read():\n'
                            '    yield\n    ' + read + '\ndef test_ok():\n    pass\n',
    }[phase]
    (tmp_path / "tests/test_reader.py").write_text('import pytest\nfrom pathlib import Path\n' + body,
                                                 encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(Path("tests").resolve()), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    env.pop("AGENTTALK_ROOT", None)
    args = ["-p", "xdist.plugin", "-n", str(workers)] if workers else []
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *args],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=300)


@pytest.mark.parametrize("workers", [0, 2])
@pytest.mark.parametrize("phase", ["collection", "test", "session-teardown"])
def test_guard_reports_computed_reads_as_failures_in_serial_and_xdist(tmp_path, phase, workers):
    result = _guard_probe(tmp_path, phase=phase, workers=workers)
    output = result.stdout + result.stderr
    assert result.returncode in (1, 2), output
    assert "Tests opened documents that CI would skip: docs/Unlisted-Guide.md" in output
    assert "INTERNALERROR" not in output


def test_guard_missing_classifier_warns_without_breaking_sdist_tests(tmp_path):
    result = _guard_probe(tmp_path, phase="test", classifier=False)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "Document read guard disabled: scripts/ci_scope.py is missing" in output


def test_pr_scope_reads_the_whole_diff_and_both_sides_of_renames(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], timeout=30).decode().strip()

    git("init", "-q")
    git("config", "user.name", "Synthetic Author")
    git("config", "user.email", "synthetic@example.invalid")
    git("config", "gc.auto", "0")
    git("config", "maintenance.auto", "false")
    (tmp_path / "tests").mkdir()
    (tmp_path / "code.py").write_text("content\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    assert not _scope()["pr_is_docs_only"](
        {"pull_request": {"base": {"sha": base}, "head": {"sha": base}}}, tmp_path)
    (tmp_path / "docs").mkdir()
    for n in range(301):
        (tmp_path / "docs" / f"page{n}.md").write_text("documentation\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "docs")
    event = {"pull_request": {"base": {"sha": base}, "head": {"sha": git("rev-parse", "HEAD")}}}
    classify = _scope()["pr_is_docs_only"]
    assert classify(event, tmp_path)
    # Master changes code after the branch fork: a two-dot diff wrongly treats
    # that base-only change as part of the documentation PR.
    git("checkout", "-qb", "advanced-base", base)
    (tmp_path / "code.py").write_text("new master code\n", encoding="utf-8")
    git("commit", "-qam", "advance base")
    event["pull_request"]["base"]["sha"] = git("rev-parse", "HEAD")
    assert classify(event, tmp_path)
    git("checkout", "--detach", event["pull_request"]["head"]["sha"])
    git("mv", "code.py", "docs/code.md")
    git("commit", "-qm", "rename code into docs")
    event["pull_request"]["head"]["sha"] = git("rev-parse", "HEAD")
    assert not classify(event, tmp_path)
    event["pull_request"]["head"]["sha"] = "-invalid"
    with pytest.raises(ValueError):
        classify(event, tmp_path)
    event["pull_request"]["head"]["sha"] = "f" * 40
    with pytest.raises(subprocess.CalledProcessError):
        classify(event, tmp_path)


@pytest.mark.parametrize("event_name", ["push", "schedule", "workflow_dispatch"])
def test_only_prs_can_take_the_lighter_path(event_name, tmp_path):
    env = {**os.environ, "GITHUB_EVENT_NAME": event_name, "GITHUB_EVENT_PATH": str(tmp_path / "absent")}
    result = subprocess.run([sys.executable, "scripts/ci_scope.py"], env=env,
                            capture_output=True, text=True, timeout=30, check=True)
    assert result.stdout == "docs_only=false\n"


def test_bad_pr_event_fails_without_a_success_output(tmp_path):
    event = tmp_path / "event.json"
    event.write_text("{}", encoding="utf-8")
    env = {**os.environ, "GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event)}
    result = subprocess.run([sys.executable, "scripts/ci_scope.py"], env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert result.stdout == ""


def test_workflow_scope_preserves_full_events_and_reports_docs_result():
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    triggers = workflow.split("jobs:")[0]
    assert "  pull_request:\n    branches: [master]" in triggers
    assert "  push:\n    branches: [master]" in triggers
    assert "paths:" not in triggers and "paths-ignore:" not in triggers
    jobs = workflow.split("  dev-gate-leg:")
    assert 'git show "$BASE_SHA:scripts/ci_scope.py"' in jobs[0]
    assert 'python "$RUNNER_TEMP/ci_scope.py"' in jobs[0]
    assert 'echo "docs_only=false"' in jobs[0]  # first rollout: no classifier on base
    assert "needs: scope" in jobs[1].split("  dev-gate-aggregate:")[0]
    assert "if: needs.scope.outputs.docs_only == 'false'" in jobs[1]
    assert "needs: [scope, docs-checks, dev-gate-leg]" in workflow
    assert "SCOPE_RESULT: ${{ needs.scope.result }}" in workflow
    assert "DOCS_RESULT: ${{ needs.docs-checks.result }}" in workflow
    assert "LEG_RESULT: ${{ needs.dev-gate-leg.result }}" in workflow
    docs = workflow.split("  docs-checks:")[1].split("  dev-gate-leg:")[0]
    assert "if: needs.scope.outputs.docs_only == 'true'" in docs
    for check in ("test_docs_plain_voice.py", "test_dev_gate_docs.py", "gitleaks git", "zizmor"):
        assert check in docs
    aggregate = workflow.split("  dev-gate-aggregate:")[1].split("  windows-mode-trial:")[0]
    assert "    if: always()\n" in aggregate
    assert aggregate.count("if: always() && needs.scope.outputs.docs_only == 'false'") == 7
    assert "Documentation checks passed; full release gate not run." in aggregate


DAILY_CRON = "23 2 * * *"
TRIAL_CONDITION = (
    "github.ref == 'refs/heads/master' && github.event_name == 'workflow_dispatch' && inputs.windows_mode_trial"
)


def test_windows_trial_is_off_unless_a_person_ticks_it():
    """The 8-leg Windows trial held 8 of the 20 runners for hours. It no longer runs by itself: only a manual
    run on master with the windows_mode_trial box ticked starts it. A manual run is also used as a release
    test, so the box is off by default."""
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    triggers = workflow.split("jobs:")[0]
    assert "    - cron: '17 9 * * 1'\n" in triggers  # the weekly checks stay
    assert f"    - cron: '{DAILY_CRON}'\n" in triggers  # so does the daily run of the dev-gate legs
    option = triggers.split("  workflow_dispatch:\n    inputs:\n      windows_mode_trial:\n")[1].split("\n\n")[0]
    assert "        type: boolean\n" in option and "        default: false" in option
    for job, prefix in (("windows-mode-trial", ""), ("windows-trial-aggregate", "always() && ")):
        body = workflow.split(f"  {job}:")[1].split("    steps:")[0]
        assert f"    if: {prefix}{TRIAL_CONDITION}\n" in body
    aggregate = workflow.split("  windows-trial-aggregate:")[1].split("    steps:")[0]
    assert "needs: [windows-mode-trial, dev-gate-leg]" in aggregate
    legs = workflow.split("  dev-gate-leg:")[1].split("    runs-on:")[0]
    assert "if: needs.scope.outputs.docs_only == 'false'" in legs


def _gh_eval(expression, github):
    """Evaluate a GitHub Actions expression made of string literals, github.* names, ==, !=, !, &&, ||,
    parentheses and always(), with GitHub's rules (&& and || return an operand, '' is false)."""
    tokens = re.findall(r"'[^']*'|always\(\)|[A-Za-z_][A-Za-z0-9_.]*|==|!=|&&|\|\||!|\(|\)", expression)
    leftover = re.sub(r"'[^']*'|always\(\)|[A-Za-z_][A-Za-z0-9_.]*|==|!=|&&|\|\||!|\(|\)", "", expression)
    assert not leftover.strip(), expression
    position = [0]

    def peek():
        return tokens[position[0]] if position[0] < len(tokens) else None

    def take():
        position[0] += 1
        return tokens[position[0] - 1]

    def truthy(value):
        return value not in ("", False, None)

    def atom():
        token = take()
        if token == "(":
            value = either()
            assert take() == ")"
            return value
        if token == "!":
            return not truthy(atom())
        if token == "always()":
            return True
        if token.startswith("'"):
            return token[1:-1]
        return github.get(token, "")

    def equal():
        value = atom()
        while peek() in ("==", "!="):
            operator = take()
            other = atom()
            same = str(value).casefold() == str(other).casefold()
            value = same if operator == "==" else not same
        return value

    def both():
        value = equal()
        while peek() == "&&":
            take()
            other = equal()
            value = other if truthy(value) else value
        return value

    def either():
        value = both()
        while peek() == "||":
            take()
            other = both()
            value = value if truthy(value) else other
        return value

    result = either()
    assert position[0] == len(tokens), expression
    return result


def _gh_template(template, github):
    """A value such as 'a-${{ x }}-${{ y }}': the literal text with each expression replaced by its value."""
    def fill(match):
        value = _gh_eval(match.group(1), github)
        return {True: "true", False: "false"}.get(value, str(value))
    return re.sub(r"\$\{\{(.*?)\}\}", fill, template)


def _run(event_name, ref="refs/heads/master", schedule=""):
    return {"github.workflow": "tests", "github.ref": ref, "github.event_name": event_name,
            "github.event.schedule": schedule}


def test_the_daily_and_manual_runs_cannot_be_replaced_by_an_ordinary_push():
    """Reader P2 on #590: a run that waits behind a running master run is replaced by the next run in the
    same concurrency group. With push A running, the daily run waiting and push B arriving, push B replaced the
    daily run. The daily and manual master runs have a group of their own, and a master run that is already
    running is never cancelled."""
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    block = workflow.split("\nconcurrency:\n")[1].split("\n\npermissions:")[0]
    group = block.split("  group: ", 1)[1].split("\n", 1)[0]
    cancel = block.split("  cancel-in-progress: ", 1)[1].split("\n", 1)[0]
    push_a, push_b = _run("push"), _run("push")
    daily = _run("schedule", schedule=DAILY_CRON)
    weekly = _run("schedule", schedule="17 9 * * 1")
    manual = _run("workflow_dispatch")
    # the sequence: push A running, the daily run waiting, push B arriving
    group_a, group_b, group_daily = (_gh_template(group, run) for run in (push_a, push_b, daily))
    assert group_a == group_b, "pushes still replace each other, as before"
    assert group_daily != group_b, "push B must not replace the waiting daily run"
    assert _gh_template(group, manual) == group_daily, "a manual master run is kept the same way"
    assert _gh_template(group, weekly) == group_a, "the weekly run keeps the push group"
    # a master run that is already running is not cancelled by a later run, whatever starts it
    for run in (push_a, daily, weekly, manual):
        assert _gh_template(cancel, run) == "false"
    # everything else keeps its old behaviour: a group per branch, a newer run cancels an older one
    branch = "refs/heads/topic"
    for name in ("push", "pull_request", "workflow_dispatch"):
        run = _run(name, ref=branch)
        assert _gh_template(group, run) == f"tests-{branch}"
        assert _gh_template(cancel, run) == "true"
    # no branch name can produce the trial group's name: every other group is "tests-" plus a ref, and a ref
    # always starts with "refs/", while the trial group's name starts "tests-trial-refs/"
    for lookalike in ("master-trial", "trial-refs/heads/master", "trial", "tests-trial-refs/heads/master"):
        for name in ("push", "workflow_dispatch"):
            run = _run(name, ref=f"refs/heads/{lookalike}")
            assert _gh_template(group, run) != group_daily, (name, lookalike)
            assert _gh_template(group, run).startswith("tests-refs/"), (name, lookalike)
            assert _gh_template(cancel, run) == "true", (name, lookalike)
    assert group_daily.startswith("tests-trial-refs/")


@pytest.mark.parametrize("event,ref,schedule,ticked,trial_runs,legs", [
    pytest.param("push", "refs/heads/master", "", None, False, 70, id="push"),
    pytest.param("pull_request", "refs/pull/1/merge", "", None, False, 7, id="pull-request"),
    pytest.param("schedule", "refs/heads/master", DAILY_CRON, None, False, 70, id="daily"),
    pytest.param("schedule", "refs/heads/master", "17 9 * * 1", None, False, 70, id="weekly"),
    pytest.param("workflow_dispatch", "refs/heads/master", "", False, False, 70, id="by-hand"),
    pytest.param("workflow_dispatch", "refs/heads/master", "", True, True, 70, id="by-hand-ticked"),
    pytest.param("workflow_dispatch", "refs/heads/topic", "", True, False, 70, id="by-hand-other-branch"),
])
def test_what_each_kind_of_start_runs(tmp_path, event, ref, schedule, ticked, trial_runs, legs):
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    github = _run(event, ref=ref, schedule=schedule)
    if ticked is not None:
        github["inputs.windows_mode_trial"] = ticked  # GitHub has no inputs outside a manual run
    for job in ("windows-mode-trial", "windows-trial-aggregate"):
        body = workflow.split(f"  {job}:")[1].split("    steps:")[0]
        condition = [line for line in body.splitlines() if line.startswith("    if: ")][0].removeprefix("    if: ")
        assert bool(_gh_eval(condition, github)) is trial_runs, job
    # The dev-gate legs: the job's own condition, then as many jobs as the workflow's plan step declares.
    leg_job = workflow.split("  dev-gate-leg:")[1].split("    runs-on:")[0]
    assert "    if: needs.scope.outputs.docs_only == 'false'\n" in leg_job
    step = workflow.split("      - name: Declare the test matrix")[1].split("      - name: Classify")[0]
    (tmp_path / "dev-gate.json").write_bytes(Path("dev-gate.json").read_bytes())
    for args in (["init", "-q"], ["add", "."], ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                                 "commit", "-qm", "base"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, timeout=30)
    env = {**os.environ, "GITHUB_EVENT_NAME": event, "BASE_SHA": "HEAD", "RUNNER_TEMP": tmp_path.as_posix(),
           "GITHUB_OUTPUT": (tmp_path / "output").as_posix()}
    subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-c", textwrap.dedent(step.split("        run: |\n")[1])],
                   cwd=tmp_path, env=env, check=True, timeout=30)
    values = dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
    matrix = json.loads(values["matrix"])
    assert len(matrix["os"]) * len(matrix["python-version"]) == legs


def test_aggregate_executes_all_192_outcome_combinations(tmp_path):
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Require the selected checks to succeed")[1].split("      - uses:")[0]
    script = textwrap.dedent(step.split("        run: |\n")[1])
    outcomes = ("success", "failure", "cancelled", "skipped")
    for scope, docs_only, docs, legs in itertools.product(outcomes, ("true", "false", ""), outcomes, outcomes):
        expected = scope == "success" and ((docs_only == "true" and docs == "success")
                                          or (docs_only == "false" and legs == "success"))
        env = {**os.environ, "SCOPE_RESULT": scope, "DOCS_ONLY": docs_only,
               "DOCS_RESULT": docs, "LEG_RESULT": legs, "GITHUB_STEP_SUMMARY": (tmp_path / "summary").as_posix()}
        result = subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-c", script],
                                env=env, capture_output=True, timeout=120)
        assert (result.returncode == 0) == expected, (scope, docs_only, docs, legs, result.stderr)


@pytest.mark.parametrize("base_has_classifier", [False, True])
def test_scope_shell_uses_the_base_copy_or_runs_full_checks(tmp_path, base_has_classifier):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], timeout=30).decode().strip()

    git("init", "-q")
    git("config", "user.name", "Synthetic Author")
    git("config", "user.email", "synthetic@example.invalid")
    git("config", "gc.auto", "0")
    git("config", "maintenance.auto", "false")
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "code.py").write_text("base\n", encoding="utf-8")
    classifier = tmp_path / "scripts/ci_scope.py"
    if base_has_classifier:
        classifier.write_text(Path("scripts/ci_scope.py").read_text(encoding="utf-8"), encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/note.md").write_text("prose\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "docs")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"base": {"sha": base},
                                                  "head": {"sha": git("rev-parse", "HEAD")}}}), encoding="utf-8")
    runner = tmp_path / "runner"
    runner.mkdir()
    env = {**os.environ, "GITHUB_EVENT_NAME": "pull_request", "BASE_SHA": base,
           "GITHUB_EVENT_PATH": str(event), "RUNNER_TEMP": runner.as_posix(),
           "GITHUB_OUTPUT": (runner / "output").as_posix()}
    workflow = Path(".github/workflows/tests.yml").read_text(encoding="utf-8")
    step = workflow.split("      - name: Classify all changed paths")[1].split("  docs-checks:")[0]
    script = textwrap.dedent(step.split("        run: |\n")[1])
    # Poison just the checkout: even an honest docs PR must use the base bytes.
    classifier.write_text('raise RuntimeError("PR classifier ran")\n', encoding="utf-8")
    subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-c", script],
                   cwd=tmp_path, env=env, capture_output=True, timeout=30, check=True)
    assert (runner / "output").read_text().strip() == f"docs_only={str(base_has_classifier).lower()}"


@pytest.mark.parametrize(("change", "label", "passes"), [
    ("entry", False, True), ("nothing", False, False), ("nothing", True, True),
    ("own script that always passes", False, False), ("entry, opened before the script", False, True),
    ("entry, merged while the run waits", False, True),
])
def test_changelog_entry_shell_judges_with_the_target_branchs_script(tmp_path, change, label, passes):
    def git(*args, repo):
        identity = ("-c", "user.name=Synthetic Author", "-c", "user.email=synthetic@example.invalid", "-c", "gc.auto=0")
        return subprocess.check_output(["git", "-C", str(repo), *identity, *args], timeout=30).decode().strip()

    def save(name, text, repo):
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8", newline="\n")
        git("add", ".", repo=repo)
        git("commit", "-qm", name, repo=repo)

    origin, work = tmp_path / "origin", tmp_path / "work"
    origin.mkdir()
    git("init", "-q", "-b", "master", repo=origin)
    git("config", "uploadpack.allowAnySHA1InWant", "true", repo=origin)  # GitHub serves a pull request's commit by ID
    log = "# Changelog\n\n## [Unreleased]\n\n## [1.0.0] - 2026-01-01\n\n### Fixed\n\n- **Shipped.** text\n"
    save("CHANGELOG.md", log, origin)
    before = git("rev-parse", "HEAD", repo=origin)
    save("scripts/changelog_tool.py", Path("scripts/changelog_tool.py").read_text(encoding="utf-8"), origin)
    git("checkout", "-q", "--detach", before if "before" in change else "master", repo=origin)
    base = git("rev-parse", "HEAD", repo=origin)
    save("code.py", "change\n", origin)
    if change.startswith("entry"):
        save("changelog.d/1-x.fixed.md", "- **New.** text\n", origin)
    if change.startswith("own script"):
        save("scripts/changelog_tool.py", "", origin)
    head = git("rev-parse", "HEAD", repo=origin)
    git("checkout", "-q", "master", repo=origin)
    if "merged" in change:
        git("merge", "-q", "--ff-only", head, repo=origin)
    git("clone", "-q", str(origin), str(work), repo=tmp_path)

    workflow = Path(".github/workflows/changelog-entry.yml").read_text(encoding="utf-8")
    script = textwrap.dedent(workflow.split("        run: |\n")[1])
    env = {**os.environ, "BASE_SHA": base, "HEAD_SHA": head, "NO_ENTRY": str(label).lower()}
    result = subprocess.run([_bash(), "--noprofile", "--norc", "-e", "-c", script],
                            cwd=work, env=env, capture_output=True, timeout=60)
    assert result.returncode == (0 if passes else 1), result.stderr
    assert b"changelog check: " + (b"ok" if passes else b"failed") in result.stdout


def test_changelog_entry_workflow_hears_every_change_and_runs_nothing_from_the_pull_request():
    workflow = Path(".github/workflows/changelog-entry.yml").read_text(encoding="utf-8")
    assert "types: [opened, synchronize, reopened, edited, labeled, unlabeled]" in workflow
    event = "${{ github.event.pull_request."
    assert workflow.split("        env:\n")[1].split("        run: |\n")[0].splitlines() == [
        f"          BASE_SHA: {event}base.sha }}}}", f"          HEAD_SHA: {event}head.sha }}}}",
        "          NO_ENTRY: ${{ contains(github.event.pull_request.labels.*.name, 'no changelog') }}"]
    assert "pull_request_target" not in workflow and "secrets." not in workflow
    assert "ref: ${{ github.event.pull_request.base.ref }}" in workflow
    assert "permissions:\n  contents: read\n" in workflow and "persist-credentials: false" in workflow
    assert "${{" not in workflow.split("        run: |\n")[1]
