import json
from pathlib import Path

from agenttalk.cli import build_parser


def _dev_gate_parser():
    parser = build_parser()
    subparsers = next(action for action in parser._actions if action.dest == "cmd")
    return subparsers.choices["dev-gate"]


def test_dev_gate_reference_tracks_the_public_command_surface() -> None:
    reference = Path("docs/DEV-GATE.md").read_text(encoding="utf-8")
    parser = _dev_gate_parser()
    documented = {
        "--profile",
        "--ci-leg",
        "--part",
        "--aggregate",
        "--evidence",
        "--temp-root",
        "--python",
    }
    exposed = {
        option
        for action in parser._actions
        for option in action.option_strings
        if option not in {"-h", "--help"}
    }

    assert exposed == documented
    assert all(option in reference for option in documented)
    assert "--skip" not in reference


def test_dev_gate_reference_tracks_the_committed_authority_split() -> None:
    manifest = json.loads(Path("dev-gate.json").read_text(encoding="utf-8"))
    profile = manifest["profiles"]["release"]
    reference = Path("docs/DEV-GATE.md").read_text(encoding="utf-8")

    assert profile["local"]["python_minors"] == ["3.10", "3.14"]
    assert profile["ci"]["python_minors"] == ["3.10", "3.11", "3.12", "3.13", "3.14"]
    assert profile["ci"]["pull_request_python_minors"] == ["3.14"]
    assert profile["ci"]["oses"] == ["linux", "windows", "macos"]
    assert profile["ci"]["canonical_static_leg"] == "linux/3.14"
    assert "Python 3.10 and 3.14" in reference
    assert "Python 3.10 through 3.14" in reference
    flat = " ".join(reference.split())
    assert profile["ci"]["pull_request_suite"] == "source"
    assert "10 results on a PR and 70 on master" in flat
    assert "both suites in 14 jobs" in flat
    assert "`linux/3.14`" in reference


def test_dev_gate_reference_and_manifest_are_shipped_in_the_sdist() -> None:
    pyproject = Path("pyproject.toml").read_text(encoding="utf-8")

    assert '"/docs/DEV-GATE.md"' in pyproject
    assert '"/dev-gate.json"' in pyproject
    assert '"/dev-gate-requirements.txt"' in pyproject
    assert Path("dev-gate.json").is_file()
    assert Path("dev-gate-requirements.txt").is_file()
    assert Path("docs/DEV-GATE.md").is_file()


def test_378_reference_describes_groups_selection_proof_times_and_retained_limits():
    reference = Path("docs/DEV-GATE.md").read_text(encoding="utf-8")
    spec = json.loads(Path("dev-gate.json").read_text())["checks"]["pytest"]
    assert all(f"`{path}`" in reference for files in spec["windows_groups"].values() for path in files)
    for phrase in (
        "`source-a`, `source-b`, `source-c`, `source-d`, `source-e`",
        "`wheel-a`, `wheel-b`, `wheel-c`, `wheel-d` and `wheel-e`",
        "`checks.pytest.windows_parts`",
        "`checks.pytest.macos_parts`",
        "Each Linux part: 90 minutes",
        "Each macOS part: 150 minutes",
        "`checks.pytest.windows_groups`",
        "a missing part never passes",
        "the same SHA-256",
        "New test files land",
        "with no overlap",
        "group_runs",
        "pytest_group_times_ms",
        "9,000 seconds per group",
        "Each Windows part: 165 minutes",
        "330-minute ceiling with no failing test",
        "two hosted runs",
        "collection_duration_ms",
        "pytest_collection_times_ms",
        "Trial timings are not directly comparable",
        "experiment's limit remains per whole-suite run",
    ):
        assert phrase in reference


def test_pb_reference_explains_conservative_startup_and_target_trust():
    reference = Path("docs/DEV-GATE.md").read_text(encoding="utf-8")
    for phrase in (
        "ASCII-only",
        "conflicting declarations",
        "unrelated true",
        "gate process inventories",
        "launcher that reports different facts",
        "refused_pth_files",
        "host, runtime and wheel-test",
        "order-independent",
    ):
        assert phrase in reference


def test_pc_reference_explains_local_role_wheels_and_retained_record_limit():
    reference = Path("docs/DEV-GATE.md").read_text(encoding="utf-8")
    for phrase in (
        "--no-index --find-links <wheel-folder>",
        "no index fallback",
        "pip-generated files",
        "RECORD trust limit below remains",
    ):
        assert phrase in reference
