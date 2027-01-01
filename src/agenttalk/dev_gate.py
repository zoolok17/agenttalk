"""Strict, SHA-bound developer gate for the agenttalk repository.

Unlike :mod:`agenttalk.assurance`, this module is voting: a required omission,
tool failure, or incomplete evidence set is a BLOCK.  The pure manifest and
evidence helpers live here so the subprocess-heavy runner can be tested without
recursively launching the project's own pytest suite.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
# Subprocesses use explicit argv lists and never enable a shell.
import subprocess  # nosec B404
import sys
import tarfile
import tempfile
import time
import threading
import uuid
import zipfile
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from pathlib import PurePosixPath
from pathlib import PureWindowsPath
from typing import Any, BinaryIO, Callable, Sequence

from agenttalk import __version__
from agenttalk._atomic import write_text


SCHEMA_VERSION = 1
ARTIFACT_TYPE = "agenttalk-dev-gate-run"
AGGREGATE_ARTIFACT_TYPE = "agenttalk-dev-gate-aggregate"
PREFLIGHT_ARTIFACT_TYPE = "agenttalk-dev-gate-preflight-block"
DEFAULT_MANIFEST = "dev-gate.json"
DEFAULT_PROFILE = "release"

REQUIRED_CI_OSES = ("linux", "windows", "macos")
REQUIRED_CI_PYTHONS = ("3.10", "3.11", "3.12", "3.13", "3.14")
REQUIRED_LOCAL_PYTHONS = ("3.10", "3.14")
REQUIRED_MODES = ("source", "wheel")
# #1070: B is every test file not listed here, including new files.
WINDOWS_LISTED_GROUPS = {
    "A": [
        "tests/test_1122_question_senders.py",
        "tests/test_894_pending_gc.py",
        "tests/test_acceptance.py",
        "tests/test_attention_liaison_handover.py",
        "tests/test_cli.py",
        "tests/test_console2_browser.py",
        "tests/test_coordination.py",
        "tests/test_dev_gate_parts.py",
        "tests/test_ovh_gateway_service.py",
        "tests/test_owed_action_detection.py",
        "tests/test_project_setup_wizard.py",
        "tests/test_stop_retries_off_golden.py",
        "tests/test_work_board_facts.py",
        "tests/test_worktree_release.py",
        "tests/test_wrapper_lock_contention.py",
    ],
    "C": [
        "tests/test_1069_untagged_parity.py",
        "tests/test_1104_rescinded_resend.py",
        "tests/test_1260_provider_outage.py",
        "tests/test_1311_1312_moves.py",
        "tests/test_428_pending_janitor.py",
        "tests/test_790_by_hand_advice.py",
        "tests/test_acceptance_policy.py",
        "tests/test_acceptance_staging.py",
        "tests/test_close.py",
        "tests/test_comprehension_scan_pipeline.py",
        "tests/test_dead_letter.py",
        "tests/test_dev_gate.py",
        "tests/test_first_team_wizard.py",
        "tests/test_git_job_fault_runner.py",
        "tests/test_janitor.py",
        "tests/test_knowledge.py",
        "tests/test_ovh_gateway_binding.py",
    ],
    "D": [
        "tests/test_1258_held_file_table.py",
        "tests/test_1310_blocked_answer.py",
        "tests/test_console2_web.py",
        "tests/test_dev_gate_groups.py",
        "tests/test_experiment_record.py",
        "tests/test_gateway_port_guard.py",
        "tests/test_janitor_active_lanes.py",
        "tests/test_json_depth_seat_files.py",
        "tests/test_lane_checkout_paths.py",
        "tests/test_lane_record_identity.py",
        "tests/test_python_clock_independence.py",
        "tests/test_store_fence.py",
        "tests/test_supervisor.py",
        "tests/test_task_done_draft_1015.py",
        "tests/test_web.py",
    ],
    "E": [
        "tests/test_154_remainder.py",
        "tests/test_879_safety.py",
        "tests/test_cli_body.py",
        "tests/test_coverage_producer.py",
        "tests/test_dev_gate_experiment.py",
        "tests/test_git_job_scheduled_task_check.py",
        "tests/test_hidden_index_real.py",
        "tests/test_lane_cross_store_cleanup.py",
        "tests/test_lane_occupancy.py",
        "tests/test_lanes.py",
        "tests/test_ovh_gateway_front.py",
        "tests/test_ovh_gateway_report.py",
        "tests/test_project_setup_wizard_new.py",
        "tests/test_supervisor_spawn_seam.py",
        "tests/test_wrapper_loop.py",
    ],
}
WINDOWS_GROUPS = ("A", "B", "C", "D", "E")
WINDOWS_PARTS = [f"{mode}-{group.lower()}" for mode in REQUIRED_MODES for group in WINDOWS_GROUPS]
# #1064: each macOS CI leg runs as these two jobs, one package mode each (the whole suite, no groups), so a job
# stays well under its ceiling. The aggregate expects both parts of every macOS leg.
MACOS_PARTS = ["source", "wheel"]
LINUX_PARTS = ["source", "wheel"]
REQUIRED_CHECK_KINDS = {
    "pytest",
    "ruff",
    "bandit",
    "gitleaks",
    "pip-audit",
    "semgrep",
    "zizmor",
    "package-build",
    "wheel-install",
    "wheel-dependency-check",
    "wheel-contract",
    "git-binding",
    "final-binding",
}
REQUIRED_CONFIGURED_CHECKS = {
    "pytest": "pytest",
    "ruff": "ruff",
    "bandit": "bandit",
    "gitleaks": "gitleaks-git",
    "pip-audit": "pip-audit",
    "semgrep": "semgrep",
    "zizmor": "zizmor",
    "package-build": "python-build",
    "wheel-contract": "wheel-contract",
}
CHECK_STATUSES = {"pass", "fail", "error", "missing", "timeout", "blocked_dependency"}
TIMEOUT_CHECKS = set(REQUIRED_CONFIGURED_CHECKS)


_PYTEST_PROGRESS_CODE = '\n'.join([
    'class PytestProgress:',
    '    """Emit a marker the parent can forward once per test file."""',
    '',
    '    def __init__(self):',
    '        self.seen = set()',
    '',
    '    def pytest_runtest_logstart(self, nodeid, location):',
    '        del location',
    '        path = nodeid.split("::", 1)[0]',
    '        if path not in self.seen:',
    '            self.seen.add(path)',
    '            print(f"\\ndev-gate: {path}", flush=True)',
])


# Resolve a Python-backed gate tool while isolated from the candidate CWD and
# PYTHONPATH, then add the candidate import root only after the real tool's
# ``__main__`` module has been fixed.  This prevents a checked-in or ignored
# ``pytest.py``/``pip.py``/etc. from turning a voting check into a no-op.
_ISOLATED_TOOL_LAUNCHER = """
import importlib.util
import sys

module = sys.argv.pop(1)
candidate_import_root = sys.argv.pop(1)
_progress_code = __PROGRESS_CODE__
spec = importlib.util.find_spec(module + ".__main__")
if spec is None or spec.loader is None:
    raise SystemExit("required module has no executable __main__: " + module)
code = spec.loader.get_code(spec.name)
if code is None:
    raise SystemExit("required module has no executable code: " + module)
if candidate_import_root:
    sys.path.insert(0, candidate_import_root)
sys.argv[0] = spec.origin or module
namespace = {
    "__name__": "__main__",
    "__file__": spec.origin,
    "__cached__": spec.cached,
    "__loader__": spec.loader,
    "__package__": spec.parent,
    "__spec__": spec,
}
if module == "pytest" and "--basetemp" in sys.argv:
    import pytest
    exec(_progress_code, globals())
    raise SystemExit(pytest.main(sys.argv[1:], plugins=[PytestProgress()]))
exec(code, namespace, namespace)
""".replace("__PROGRESS_CODE__", repr(_PYTEST_PROGRESS_CODE)).strip()


# Resolve pytest before exposing candidate imports, as in the ordinary tool launcher.
# Record the actual selected IDs after collection hooks, including deselection.
_ISOLATED_PYTEST_GROUP_LAUNCHER = """
import importlib
import importlib.util
import json
import sys

module = sys.argv.pop(1)
candidate_import_root = sys.argv.pop(1)
selection_path = sys.argv.pop(1)
import time
pytest = importlib.import_module(module)
spec = importlib.util.find_spec(module + ".__main__")
sys.argv[0] = (spec.origin if spec else None) or module
if candidate_import_root:
    sys.path.insert(0, candidate_import_root)

class Selection:
    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_collection(self, session):
        started = time.perf_counter()
        yield
        elapsed = max(0, round((time.perf_counter() - started) * 1000))
        with open(selection_path, "x", encoding="utf-8") as stream:
            json.dump({"ids": sorted(item.nodeid for item in session.items),
                       "collection_duration_ms": elapsed}, stream)

exec(__PROGRESS_CODE__, globals())
raise SystemExit(pytest.main(sys.argv[1:], plugins=[Selection(), PytestProgress()]))
""".replace("__PROGRESS_CODE__", repr(_PYTEST_PROGRESS_CODE)).strip()


# Re-entry is different from a tool launch: the committed export is the only
# application package that may be resolved at all.  ``-I`` removes CWD,
# PYTHONPATH, user-site, and environment contamination before this fixed shim
# inserts that trusted external export.
_ISOLATED_SOURCE_LAUNCHER = """
import runpy
import sys

committed_src = sys.argv.pop(1)
sys.path.insert(0, committed_src)
runpy.run_module("agenttalk", run_name="__main__", alter_sys=True)
""".strip()


class GateBlock(RuntimeError):
    """Expected fail-closed gate outcome with a stable reason code."""

    def __init__(self, code: str, detail: str, *, check_id: str | None = None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.check_id = check_id


@dataclass(frozen=True)
class CandidateBinding:
    root: Path
    candidate_sha: str
    candidate_tree: str
    manifest_git_blob: str
    manifest_sha256: str
    manifest_bytes: bytes
    runner_git_blob: str
    runner_module_sha256: str
    clean: bool
    dirty_entries: tuple[str, ...]
    in_progress: tuple[str, ...]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GateBlock("manifest_schema_invalid", f"{label} must be an object")
    return value


def _require_list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise GateBlock("manifest_schema_invalid", f"{label} must be an array")
    if len(value) != len({json.dumps(item, sort_keys=True) for item in value}):
        raise GateBlock("manifest_schema_invalid", f"{label} contains duplicates")
    return value


def _reject_unknown(mapping: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise GateBlock("manifest_schema_invalid", f"{label} has unknown field(s): {', '.join(unknown)}")


def _validate_windows_pytest_limit(spec: dict[str, Any]) -> None:
    """An optional Windows-only pytest limit, declared together with its reason (#378):
    an integer no lower than the limit every other OS uses."""
    present = {"windows_timeout_seconds", "windows_timeout_reason"} & set(spec)
    if not present:
        return
    if len(present) != 2:
        raise GateBlock("manifest_schema_invalid",
                        "checks.pytest.windows_timeout_seconds and windows_timeout_reason go together")
    limit = spec["windows_timeout_seconds"]
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < spec["timeout_seconds"]:
        raise GateBlock("manifest_schema_invalid",
                        "checks.pytest.windows_timeout_seconds must be an integer no lower than timeout_seconds")
    reason = spec["windows_timeout_reason"]
    if not isinstance(reason, str) or not reason.strip():
        raise GateBlock("manifest_schema_invalid", "checks.pytest.windows_timeout_reason must say why")


def _pytest_timeout_seconds(spec: dict[str, Any]) -> int:
    """The pytest time limit for the OS this gate runs on. A CI leg only runs on its
    declared OS (ci_leg_platform_mismatch), so this is the leg's limit too."""
    if _platform_label() == "windows" and "windows_timeout_seconds" in spec:
        return int(spec["windows_timeout_seconds"])
    return int(spec["timeout_seconds"])


# Written to a pytest log after the timeout line: a run stopped by its limit never
# reaches pytest's durations section, so its per-test times are unknown, not zero.
PYTEST_DURATIONS_UNAVAILABLE = (
    "agenttalk dev-gate: per-test durations unavailable - pytest was stopped before it printed them"
)


def validate_manifest(data: Any) -> dict[str, Any]:
    """Validate and return the strict committed dev-gate manifest."""

    manifest = _require_object(data, "manifest")
    _reject_unknown(manifest, {"schema_version", "profiles", "checks", "ci_native_exceptions"}, "manifest")
    if (
        not isinstance(manifest.get("schema_version"), int)
        or isinstance(manifest.get("schema_version"), bool)
        or manifest["schema_version"] != SCHEMA_VERSION
    ):
        raise GateBlock("manifest_schema_invalid", "schema_version must be 1")

    profiles = _require_object(manifest.get("profiles"), "profiles")
    if set(profiles) != {DEFAULT_PROFILE}:
        raise GateBlock("manifest_schema_invalid", "profiles must contain only release")
    profile = _require_object(profiles[DEFAULT_PROFILE], "profiles.release")
    _reject_unknown(profile, {"test_modes", "local", "ci"}, "profiles.release")
    modes = _require_list(profile.get("test_modes"), "profiles.release.test_modes")
    if modes != list(REQUIRED_MODES):
        raise GateBlock("manifest_floor_weakened", "release test_modes must be source and wheel")

    local = _require_object(profile.get("local"), "profiles.release.local")
    _reject_unknown(local, {"python_minors", "required_checks"}, "profiles.release.local")
    local_pythons = _require_list(local.get("python_minors"), "profiles.release.local.python_minors")
    if local_pythons != list(REQUIRED_LOCAL_PYTHONS):
        raise GateBlock("manifest_floor_weakened", "local Python minors must be 3.10 and 3.14")
    local_checks = _require_list(local.get("required_checks"), "profiles.release.local.required_checks")
    required_local = {
        "git-binding",
        "pytest",
        "ruff",
        "bandit",
        "gitleaks",
        "pip-audit",
        "semgrep",
        "zizmor",
        "package-build",
        "wheel-install",
        "wheel-dependency-check",
        "wheel-contract",
        "final-binding",
    }
    if set(local_checks) != required_local:
        raise GateBlock("manifest_floor_weakened", "local required-check floor changed")

    ci = _require_object(profile.get("ci"), "profiles.release.ci")
    _reject_unknown(
        ci,
        {"oses", "python_minors", "pull_request_python_minors", "pull_request_suite", "canonical_static_leg",
         "per_leg_checks", "canonical_checks"},
        "profiles.release.ci",
    )
    oses = _require_list(ci.get("oses"), "profiles.release.ci.oses")
    pythons = _require_list(ci.get("python_minors"), "profiles.release.ci.python_minors")
    if oses != list(REQUIRED_CI_OSES) or pythons != list(REQUIRED_CI_PYTHONS):
        raise GateBlock("manifest_floor_weakened", "CI matrix must be 3 OS x Python 3.10-3.14")
    if ci.get("pull_request_python_minors") != ["3.14"]:
        raise GateBlock("manifest_floor_weakened", "PRs must test Python 3.14")
    if ci.get("pull_request_suite") != "source":
        raise GateBlock("manifest_floor_weakened", "PRs must run the source suite")
    canonical = ci.get("canonical_static_leg")
    expected_legs = [f"{os_name}/{python}" for os_name in oses for python in pythons]
    if canonical not in expected_legs:
        raise GateBlock("manifest_schema_invalid", "canonical_static_leg is outside the declared matrix")
    if canonical != "linux/3.14":
        raise GateBlock("manifest_floor_weakened", "canonical_static_leg must remain linux/3.14")
    per_leg = _require_list(ci.get("per_leg_checks"), "profiles.release.ci.per_leg_checks")
    canonical_checks = _require_list(ci.get("canonical_checks"), "profiles.release.ci.canonical_checks")
    required_per_leg = {
        "git-binding",
        "pytest",
        "package-build",
        "wheel-install",
        "wheel-dependency-check",
        "wheel-contract",
        "final-binding",
    }
    required_canonical = {"ruff", "bandit", "gitleaks", "pip-audit", "semgrep", "zizmor"}
    if set(per_leg) != required_per_leg or set(canonical_checks) != required_canonical:
        raise GateBlock("manifest_floor_weakened", "CI required-check floor changed")

    checks = _require_object(manifest.get("checks"), "checks")
    if set(checks) != set(REQUIRED_CONFIGURED_CHECKS):
        raise GateBlock("manifest_floor_weakened", "configured required-check set changed")
    allowed_check_fields = {
        "kind",
        "paths",
        "args",
        "posix_parallel_args",
        "exclude",
        "error",
        "config",
        "configs",
        "require_full_history",
        "strict",
        "rule_timeout_seconds",
        "timeout_seconds",
        "windows_timeout_seconds",
        "windows_timeout_reason",
        "sdist",
        "wheel",
        "required_sdist_paths",
        "required_wheel_resources",
        "dependency_index",
        "test_requirement",
        "xdist_requirement",
        "windows_groups",
        "windows_parts",
        "macos_parts",
        "linux_parts",
    }
    for check_id, expected_kind in REQUIRED_CONFIGURED_CHECKS.items():
        spec = _require_object(checks.get(check_id), f"checks.{check_id}")
        _reject_unknown(spec, allowed_check_fields, f"checks.{check_id}")
        if spec.get("kind") != expected_kind:
            raise GateBlock("manifest_floor_weakened", f"checks.{check_id}.kind changed")
        timeout = spec.get("timeout_seconds")
        if check_id in TIMEOUT_CHECKS and (
            not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0
        ):
            raise GateBlock("manifest_schema_invalid", f"checks.{check_id}.timeout_seconds must be positive")
        if check_id != "pytest" and {"windows_timeout_seconds", "windows_timeout_reason"} & set(spec):
            raise GateBlock("manifest_schema_invalid", f"checks.{check_id}: windows_timeout_* is only for pytest")
    _validate_windows_pytest_limit(checks["pytest"])
    pytest_spec = checks["pytest"]
    listed = _require_object(pytest_spec.get("windows_groups"), "checks.pytest.windows_groups")
    if "B" in listed:
        raise GateBlock("manifest_schema_invalid", "checks.pytest.windows_groups must not list B")
    files = []
    for name, entries in listed.items():
        if (
            not isinstance(name, str)
            or not isinstance(entries, list)
            or not entries
            or not all(isinstance(path, str) and path for path in entries)
        ):
            raise GateBlock("manifest_schema_invalid", "checks.pytest.windows_groups must contain nonempty file lists")
        files.extend(entries)
    if len(files) != len(set(files)):
        raise GateBlock("manifest_schema_invalid", "checks.pytest.windows_groups contains a duplicate file")
    if pytest_spec.get("windows_parts") != WINDOWS_PARTS:
        raise GateBlock("manifest_schema_invalid", "checks.pytest.windows_parts must contain each mode and group")

    required_contract = {
        "pytest": {
            "paths": ["tests"],
            "windows_groups": WINDOWS_LISTED_GROUPS,
            "windows_parts": WINDOWS_PARTS,
            "macos_parts": MACOS_PARTS,
            "linux_parts": LINUX_PARTS,
            # -rs: every skipped test and its reason in the log, so a test that
            # silently never runs on a leg is visible (#320). --durations: the
            # time of every setup, call and teardown, printed into this same
            # bound log before the summary lines (#378, #234's design: no new
            # file, write path or upload).
            # After 15 minutes in one test, log every thread's stack and let the test continue.
            "args": ["-q", "-rs", "--durations=0", "--durations-min=0", "-o", "faulthandler_timeout=900"],
            # --max-worker-restart=0 (#582): a test that crashes its worker ends
            # the run at once; without it xdist hands the same test to each
            # replacement worker (nine runs with two workers).
            "posix_parallel_args": [
                "-p",
                "xdist.plugin",
                "-n",
                "2",
                "--dist",
                "loadgroup",
                "--max-worker-restart=0",
            ],
            "test_requirement": "pytest>=8.0",
            # Below 3.9 until #1078: 3.9 no longer adds the xdist_group name to
            # test IDs, which the test recorder expects.
            "xdist_requirement": "pytest-xdist>=3.8.0,<3.9",
        },
        "ruff": {"paths": ["src", "tests"]},
        "bandit": {"paths": ["src"], "exclude": ["src/agenttalk/skills"]},
        "gitleaks": {"config": ".gitleaks.toml", "require_full_history": True},
        "pip-audit": {"strict": True},
        "semgrep": {
            "configs": ["p/python", "p/security-audit", ".semgrep/agenttalk.yml"],
            "error": True,
            "strict": False,
            "rule_timeout_seconds": 120,
        },
        "zizmor": {"paths": [".github/workflows"]},
        "package-build": {
            "sdist": True,
            "wheel": True,
            "required_sdist_paths": [
                "dev-gate.json",
                "dev-gate-requirements.txt",
                "docs/AGENTTALK-NEW-USER-MANUAL.md",
                "docs/OVERVIEW.md",
                "docs/ROLES-SKILLS-PROCEDURES.md",
                "src/agenttalk/web_static/console.js",
            ],
        },
        "wheel-contract": {
            "dependency_index": "https://pypi.org/simple",
            "timeout_seconds": 600,
            "required_wheel_resources": [
                "agenttalk/web_static/console.css",
                "agenttalk/web_static/console.js",
            ],
        },
    }
    for check_id, expected_fields in required_contract.items():
        spec = checks[check_id]
        for field, expected in expected_fields.items():
            if spec.get(field) != expected:
                raise GateBlock(
                    "manifest_floor_weakened",
                    f"checks.{check_id}.{field} must remain {expected!r}",
                )

    exceptions = _require_list(manifest.get("ci_native_exceptions"), "ci_native_exceptions")
    if len(exceptions) != 1:
        raise GateBlock("manifest_floor_weakened", "CodeQL must be the single CI-native exception")
    exception = _require_object(exceptions[0], "ci_native_exceptions[0]")
    _reject_unknown(
        exception,
        {"id", "workflow", "job", "required", "executed_by_gate", "reason"},
        "ci_native_exceptions[0]",
    )
    if (
        exception.get("id") != "codeql"
        or exception.get("workflow") != ".github/workflows/security.yml"
        or exception.get("job") != "codeql"
        or exception.get("required") is not True
        or exception.get("executed_by_gate") is not False
        or not isinstance(exception.get("reason"), str)
        or not exception["reason"].strip()
    ):
        raise GateBlock("manifest_floor_weakened", "CodeQL exception contract changed")
    return manifest


def expected_ci_legs(
    manifest: dict[str, Any], profile: str = DEFAULT_PROFILE, *, pr_only: bool = False
) -> list[str]:
    validated = validate_manifest(manifest)
    try:
        ci = validated["profiles"][profile]["ci"]
    except KeyError as exc:
        raise GateBlock("profile_unknown", f"unknown profile {profile!r}") from exc
    versions = ci["pull_request_python_minors" if pr_only else "python_minors"]
    return [f"{os_name}/{python}" for os_name in ci["oses"] for python in versions]


def parse_ci_leg(value: str, manifest: dict[str, Any], profile: str = DEFAULT_PROFILE) -> str:
    if not isinstance(value, str) or value.count("/") != 1:
        raise GateBlock("ci_leg_invalid", "CI leg must be <os>/<python>")
    os_name, python = value.split("/", 1)
    normalized = f"{os_name.lower()}/{python}"
    if normalized not in expected_ci_legs(manifest, profile):
        raise GateBlock("ci_leg_invalid", f"undeclared CI leg {value!r}")
    return normalized


def parse_ci_part(part: Any, manifest: dict[str, Any], leg: str | None) -> tuple[str, str | None]:
    """The package mode and test group of one declared part: a Windows "source-a" is ("source", "A"); a macOS
    "source" is ("source", None), the whole suite in one mode."""
    if part == "package" and leg in expected_ci_legs(manifest, pr_only=True):
        return "wheel", None
    if leg is not None and leg.split("/", 1)[0] in {"linux", "macos"}:
        os_name = leg.split("/", 1)[0]
        if part not in manifest["checks"]["pytest"][f"{os_name}_parts"]:
            label = "macOS" if os_name == "macos" else "Linux"
            raise GateBlock("ci_part_invalid", f"undeclared {label} CI part {part!r}")
        return part, None
    if leg is None or not leg.startswith("windows/"):
        raise GateBlock("ci_part_invalid", "only a declared CI leg runs in parts")
    if not isinstance(part, str) or part not in manifest["checks"]["pytest"]["windows_parts"]:
        raise GateBlock("ci_part_invalid", f"undeclared Windows CI part {part!r}")
    mode, group = part.split("-")
    return mode, group.upper()


def ci_input_label(leg: str, part: str | None) -> str:
    return leg if part is None else f"{leg}/{part}"


def expected_ci_inputs(
    manifest: dict[str, Any], profile: str = DEFAULT_PROFILE, *, pr_only: bool = False, suite_once: bool = False
) -> list[tuple[str, str | None]]:
    """Every evidence file the aggregate expects, in order: one per declared part of each leg."""
    validated = validate_manifest(manifest)
    spec = validated["checks"]["pytest"]
    parts = {name: spec[f"{name}_parts"] for name in ("linux", "windows", "macos")}
    if pr_only and suite_once:
        parts = {
            name: [part for part in declared if part.startswith("source")] + ["package"]
            for name, declared in parts.items()
        }
    return [
        (leg, part)
        for leg in expected_ci_legs(validated, profile, pr_only=pr_only)
        for part in parts.get(leg.split("/", 1)[0], [None])
    ]


def _normalized_logical_plan(manifest: dict[str, Any], profile: str) -> dict[str, Any]:
    validated = validate_manifest(manifest)
    if profile not in validated["profiles"]:
        raise GateBlock("profile_unknown", f"unknown profile {profile!r}")
    return {
        "schema_version": SCHEMA_VERSION,
        "profile": profile,
        "profile_config": validated["profiles"][profile],
        "checks": validated["checks"],
        "ci_native_exceptions": validated["ci_native_exceptions"],
        "mandatory_floor": sorted(REQUIRED_CHECK_KINDS),
    }


def logical_plan_digest(
    manifest: dict[str, Any],
    profile: str = DEFAULT_PROFILE,
    *,
    runtime: dict[str, Any] | None = None,
) -> str:
    """Digest the logical plan only; machine paths deliberately do not participate."""

    del runtime
    payload = json.dumps(_normalized_logical_plan(manifest, profile), sort_keys=True, separators=(",", ":"))
    return sha256_bytes(payload.encode("utf-8"))


def _python_suffix(version: str) -> str:
    return "py" + version.replace(".", "")


def required_check_ids(
    manifest: dict[str, Any],
    profile: str = DEFAULT_PROFILE,
    *,
    execution_scope: str,
    ci_leg: str | None = None,
    part: str | None = None,
) -> list[str]:
    """The checks a run must report. A Windows part runs its own mode's checks and both bindings; the parts of a
    leg together cover the whole leg."""
    validated = validate_manifest(manifest)
    profile_config = validated["profiles"][profile]
    part_mode = None
    if part is not None:
        if execution_scope != "ci-leg":
            raise GateBlock("ci_part_invalid", "a part belongs to a CI leg")
        part_mode, _group = parse_ci_part(part, validated, parse_ci_leg(ci_leg, validated, profile) if ci_leg else None)
    if execution_scope == "local":
        pythons = profile_config["local"]["python_minors"]
        base_checks = profile_config["local"]["required_checks"]
    elif execution_scope == "ci-leg":
        if ci_leg is None:
            raise GateBlock("ci_leg_invalid", "ci-leg scope requires a leg")
        normalized_leg = parse_ci_leg(ci_leg, validated, profile)
        python = normalized_leg.split("/", 1)[1]
        pythons = [python]
        ci = profile_config["ci"]
        base_checks = list(ci["per_leg_checks"])
        if normalized_leg == ci["canonical_static_leg"]:
            base_checks.extend(ci["canonical_checks"])
    else:
        raise GateBlock("execution_scope_invalid", f"unknown execution scope {execution_scope!r}")

    result: list[str] = []
    for check_id in base_checks:
        if check_id == "pytest":
            if part == "package":
                result.append(f"wheel-roundtrip-{_python_suffix(pythons[0])}")
                continue
            for python in pythons:
                for mode in profile_config["test_modes"]:
                    result.append(f"pytest-{mode}-{_python_suffix(python)}")
        elif check_id in {"wheel-install", "wheel-dependency-check", "wheel-contract"}:
            for python in pythons:
                result.append(f"{check_id}-{_python_suffix(python)}")
        else:
            result.append(check_id)
    if part_mode is not None:
        result = [
            check_id
            for check_id in result
            if check_id in {"git-binding", "final-binding"}
            or check_id.startswith("pytest-source-") == (part_mode == "source")
        ]
    return result


def _require_artifact_fields(mapping: dict[str, Any], required: set[str], label: str) -> None:
    missing = sorted(required - set(mapping))
    unknown = sorted(set(mapping) - required)
    if missing or unknown:
        parts = []
        if missing:
            parts.append("missing " + ", ".join(missing))
        if unknown:
            parts.append("unknown " + ", ".join(unknown))
        raise GateBlock("evidence_schema_invalid", f"{label}: {'; '.join(parts)}")


def _is_hash(value: Any, *lengths: int) -> bool:
    return (
        isinstance(value, str)
        and len(value) in lengths
        and bool(re.fullmatch(r"[0-9a-f]+", value))
    )


def _is_nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_absolute_path_text(value: Any) -> bool:
    if not _is_nonempty_string(value):
        return False
    return PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()


def _path_contains(parent: str, child: str) -> bool:
    if PureWindowsPath(parent).is_absolute() and PureWindowsPath(child).is_absolute():
        parent_path = PureWindowsPath(parent)
        child_path = PureWindowsPath(child)
    elif PurePosixPath(parent).is_absolute() and PurePosixPath(child).is_absolute():
        parent_path = PurePosixPath(parent)
        child_path = PurePosixPath(child)
    else:
        return False
    if ".." in parent_path.parts or ".." in child_path.parts:
        return False
    try:
        child_path.relative_to(parent_path)
    except ValueError:
        return False
    return True


def _valid_timestamp(value: Any) -> bool:
    if not _is_nonempty_string(value):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _check_semantics(check_id: str) -> tuple[str, str | None, str | None, bool]:
    pytest_match = re.fullmatch(r"pytest-(source|wheel)-py(\d)(\d+)", check_id)
    if pytest_match:
        return (
            "pytest",
            pytest_match.group(1),
            f"{pytest_match.group(2)}.{pytest_match.group(3)}",
            True,
        )
    wheel_match = re.fullmatch(
        r"(wheel-install|wheel-dependency-check|wheel-contract|wheel-roundtrip)-py(\d)(\d+)", check_id
    )
    if wheel_match:
        return (
            wheel_match.group(1),
            "wheel",
            f"{wheel_match.group(2)}.{wheel_match.group(3)}",
            wheel_match.group(1) == "wheel-contract",
        )
    kinds = {
        "git-binding": "git-binding",
        "package-build": "python-build",
        "ruff": "ruff",
        "bandit": "bandit",
        "gitleaks": "gitleaks",
        "pip-audit": "pip-audit",
        "semgrep": "semgrep",
        "zizmor": "zizmor",
        "final-binding": "final-binding",
    }
    try:
        return kinds[check_id], None, None, False
    except KeyError as exc:
        raise GateBlock("evidence_schema_invalid", f"unknown check ID {check_id!r}") from exc


def _path_basename(value: str) -> str:
    if PureWindowsPath(value).is_absolute():
        return PureWindowsPath(value).name.casefold()
    return PurePosixPath(value).name.casefold()


def _validate_check_command(
    *,
    check_id: str,
    item: dict[str, Any],
    manifest: dict[str, Any],
    interpreter_paths: dict[str, str],
    expected_minors: list[str],
    expected_os: str | None,
) -> None:
    """Require a passing check to prove the committed command shape."""

    argv = item["argv"]
    tool_path = item["tool"]["path"]
    if not argv or argv[0] != tool_path:
        raise GateBlock("evidence_command_mismatch", f"{check_id} tool and argv differ")

    def require_python(minor: str) -> str:
        path = interpreter_paths.get(minor)
        if path is None or tool_path != path:
            raise GateBlock(
                "evidence_command_mismatch",
                f"{check_id} did not use the declared CPython {minor}",
            )
        return path

    def require_runtime_python(minor: str, role: str) -> str:
        direct = interpreter_paths.get(minor)
        if direct is None:
            raise GateBlock("evidence_command_mismatch", f"{check_id} lacks creator CPython {minor}")
        runtime = _validate_runtime_environment(
            item["runtime_environment"],
            label=f"{check_id}.runtime_environment",
            direct_python=direct,
            expected_minor=minor,
            expected_role=role,
        )
        if tool_path != runtime["python_path"]:
            raise GateBlock("evidence_command_mismatch", f"{check_id} did not use its isolated venv")
        return runtime["python_path"]

    if check_id in {"git-binding", "final-binding"}:
        expected = [tool_path, "status", "--porcelain=v1", "--untracked-files=all"]
        valid = _path_basename(tool_path) in {"git", "git.exe"} and argv == expected
    elif check_id.startswith("pytest-"):
        _, mode, suffix = check_id.split("-")
        minor = f"{suffix[2]}.{suffix[3:]}"
        python = require_python(minor) if mode == "source" else require_runtime_python(minor, "test")
        spec = manifest["checks"]["pytest"]
        grouped = expected_os == "windows"
        launcher_code = _ISOLATED_PYTEST_GROUP_LAUNCHER if grouped else _ISOLATED_TOOL_LAUNCHER
        launcher = [python, "-I", "-c", launcher_code, "pytest"]
        if grouped:
            # The candidate import root is followed by the external collection report path.
            if len(argv) < 7 or not _is_absolute_path_text(argv[6]):
                raise GateBlock("evidence_command_mismatch", f"{check_id} lacks a group selection report")
            argv = [*argv[:6], *argv[7:]]
        suffix_args = [*spec["args"], "-p", "no:cacheprovider", "--basetemp"]
        prefix_len = len(launcher) + 1 + len(suffix_args) + 1
        prefix_ok = (
            item["mode"] == mode
            and len(argv) >= prefix_len
            and argv[: len(launcher)] == launcher
            and (
                _is_absolute_path_text(argv[len(launcher)])
                if mode == "source"
                else argv[len(launcher)] == ""
            )
            and argv[len(launcher) + 1 : len(launcher) + 1 + len(suffix_args)] == suffix_args
            and _is_absolute_path_text(argv[len(launcher) + 1 + len(suffix_args)])
        )
        tail = argv[prefix_len:]
        # #(ci-xdist-posix): the committed posix_parallel_args are REQUIRED
        # in a passing Linux/macOS leg's real argv (dropping them silently
        # is rejected, not just the manifest floor pin) - Windows/local
        # evidence must show NEITHER shape but the plain paths, keeping
        # "Windows stays exactly as today" an evidence-checked fact, not
        # just a manifest declaration.
        if expected_os in ("linux", "macos"):
            posix_args = spec.get("posix_parallel_args", [])
            valid = prefix_ok and bool(posix_args) and tail == [*posix_args, *spec["paths"]]
        elif grouped:
            valid = prefix_ok and tail == ["--collect-only", *spec["paths"]]
        else:
            valid = prefix_ok and tail == spec["paths"]
    elif check_id == "package-build":
        python = require_python(expected_minors[0])
        prefix = [
            python,
            "-I",
            "-c",
            _ISOLATED_TOOL_LAUNCHER,
            "build",
            "",
            "--no-isolation",
            "--sdist",
            "--wheel",
            "--outdir",
        ]
        valid = len(argv) == len(prefix) + 1 and argv[: len(prefix)] == prefix and _is_absolute_path_text(argv[-1])
    elif check_id.startswith("wheel-install-"):
        suffix = check_id.rsplit("-", 1)[1]
        minor = f"{suffix[2]}.{suffix[3:]}"
        python = require_runtime_python(minor, "runtime")
        prefix = [
            python,
            "-I",
            "-c",
            _ISOLATED_TOOL_LAUNCHER,
            "pip",
            "",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            "--index-url",
            manifest["checks"]["wheel-contract"]["dependency_index"],
        ]
        valid = (
            len(argv) == len(prefix) + 1
            and argv[: len(prefix)] == prefix
            and _is_absolute_path_text(argv[-1])
        )
    elif check_id.startswith("wheel-dependency-check-"):
        suffix = check_id.rsplit("-", 1)[1]
        minor = f"{suffix[2]}.{suffix[3:]}"
        python = require_runtime_python(minor, "runtime")
        valid = argv == isolated_tool_argv(python, "pip", "check")
    elif check_id.startswith("wheel-roundtrip-"):
        python = require_runtime_python(expected_minors[0], "runtime")
        valid = argv == [python, "-I", "-c", _WHEEL_ROUNDTRIP]
    elif check_id.startswith("wheel-contract-"):
        suffix = check_id.rsplit("-", 1)[1]
        minor = f"{suffix[2]}.{suffix[3:]}"
        python = require_runtime_python(minor, "runtime")
        valid = argv == isolated_tool_argv(python, "agenttalk", "--version")
    elif check_id == "ruff":
        python = require_python(expected_minors[-1])
        valid = argv == isolated_tool_argv(
            python,
            "ruff",
            "check",
            "--no-cache",
            *manifest["checks"]["ruff"]["paths"],
        )
    elif check_id == "bandit":
        python = require_python(expected_minors[-1])
        spec = manifest["checks"]["bandit"]
        valid = argv == isolated_tool_argv(
            python,
            "bandit",
            "-r",
            *spec["paths"],
            "-x",
            ",".join(spec["exclude"]),
        )
    elif check_id == "pip-audit":
        python = require_python(expected_minors[-1])
        prefix = isolated_tool_argv(
            python,
            "pip_audit",
            "--strict",
            "--no-deps",
            "--disable-pip",
            "--requirement",
        )
        valid = len(argv) == len(prefix) + 1 and argv[: len(prefix)] == prefix and _is_absolute_path_text(argv[-1])
    elif check_id == "semgrep":
        spec = manifest["checks"]["semgrep"]
        expected = [tool_path, "scan", *[f"--config={value}" for value in spec["configs"]]]
        expected.extend(["--error", "--timeout", str(spec["rule_timeout_seconds"])])
        valid = _path_basename(tool_path) in {"semgrep", "semgrep.exe"} and argv == expected
    elif check_id == "zizmor":
        expected = [tool_path, *manifest["checks"]["zizmor"]["paths"]]
        valid = _path_basename(tool_path) in {"zizmor", "zizmor.exe"} and argv == expected
    elif check_id == "gitleaks":
        spec = manifest["checks"]["gitleaks"]
        valid = (
            _path_basename(tool_path) in {"gitleaks", "gitleaks.exe"}
            and len(argv) == 9
            and argv[1:3] == ["git", "--config"]
            and _is_absolute_path_text(argv[3])
            and _path_basename(argv[3]) == _path_basename(spec["config"])
            and argv[4:8] == ["--log-opts=--all", "--redact", "--no-color", "--no-banner"]
            and _is_absolute_path_text(argv[8])
        )
    else:
        raise GateBlock("evidence_command_mismatch", f"no command contract for {check_id}")
    if not valid:
        raise GateBlock("evidence_command_mismatch", f"{check_id} argv does not match the committed plan")


def _validate_import_provenance(value: Any, *, label: str, expected_version: str) -> None:
    item = _require_object(value, label)
    _require_artifact_fields(item, {"expected_root", "observed_path", "version"}, label)
    if (
        not _is_absolute_path_text(item["expected_root"])
        or not _is_absolute_path_text(item["observed_path"])
        or not _path_contains(item["expected_root"], item["observed_path"])
        or item["version"] != expected_version
    ):
        raise GateBlock("evidence_schema_invalid", f"{label} is not a bound import proof")


def _validate_runtime_environment(
    value: Any,
    *,
    label: str,
    direct_python: str,
    expected_minor: str,
    expected_role: str,
) -> dict[str, Any]:
    item = _require_object(value, label)
    _require_artifact_fields(
        item,
        {
            "role",
            "requested",
            "creator_path",
            "python_path",
            "prefix",
            "base_prefix",
            "system_site_packages",
        },
        label,
    )
    if (
        item["role"] != expected_role
        or item["requested"] != expected_minor
        or item["creator_path"] != direct_python
        or not _is_absolute_path_text(item["python_path"])
        or not _is_absolute_path_text(item["prefix"])
        or not _is_absolute_path_text(item["base_prefix"])
        or not _path_contains(item["prefix"], item["python_path"])
        or item["prefix"] == item["base_prefix"]
        or item["system_site_packages"] is not False
    ):
        raise GateBlock("evidence_schema_invalid", f"{label} is not an isolated venv proof")
    return item


MAX_CHECK_LOG_BYTES = 16 * 1024 * 1024


def _listed_windows_groups(spec: dict[str, Any]) -> dict[str, list[str]]:
    return spec["windows_groups"]


def windows_group_of(spec: dict[str, Any], node: str) -> str:
    """The group a test ID belongs to: its file's listed group, or B for every other file."""
    path = node.split("::", 1)[0]
    return next((name for name, files in _listed_windows_groups(spec).items() if path in files), "B")


def pytest_group_selectors(spec: dict[str, Any], group: str) -> list[str]:
    """Keep new files in B without maintaining a list for B."""
    listed = _listed_windows_groups(spec)
    if group in listed:
        return list(listed[group])
    if group == "B":
        return [*spec["paths"], *[f"--ignore={path}" for files in listed.values() for path in files]]
    raise GateBlock("pytest_group_invalid", f"unknown pytest group {group!r}")


def _selection_ids(value: Any) -> set[str]:
    ids = _require_list(value, "pytest group selection")
    if not all(isinstance(node, str) and node.startswith("tests/") and "::" in node for node in ids):
        raise GateBlock("pytest_selection_invalid", "group selection contains malformed test IDs")
    return set(ids)


def _validate_collection_time(row: dict[str, Any]) -> None:
    value = row["collection_duration_ms"]
    if value is None and row["status"] != "pass":
        return
    if type(value) is not int or value < 0 or value > row["duration_ms"]:
        raise GateBlock("pytest_selection_invalid", "pytest collection time is invalid")


def _validate_pytest_groups(
    item: dict[str, Any],
    spec: dict[str, Any],
    bundle_root: Path | None,
    *,
    collecting_logs: bool = False,
    only_group: str | None = None,
) -> None:
    """Every group of a whole Windows mode, or the one group of a part (``only_group``), each exactly its share of
    the full collection."""
    full = _selection_ids(item["selection"])
    _validate_collection_time(item)
    groups = _require_list(item["group_runs"], "pytest group_runs")
    names = WINDOWS_GROUPS if only_group is None else (only_group,)
    if len(groups) != len(names):
        raise GateBlock(
            "pytest_selection_invalid",
            "every pytest group is required"
            if only_group is None
            else f"a part runs exactly its pytest group {only_group}",
        )
    selected = {}
    for index, group in enumerate(groups):
        row = _require_object(group, "pytest group run")
        _require_artifact_fields(
            row,
            {"group", "argv", "status", "exit_code", "duration_ms", "collection_duration_ms", "selection", "log"},
            "pytest group run",
        )
        name = names[index]
        if row["group"] != name:
            if only_group is None:
                raise GateBlock("pytest_selection_invalid", "pytest groups must be in declared order")
            raise GateBlock("pytest_selection_invalid", f"a part runs exactly its pytest group {name}")
        selected[name] = _selection_ids(row["selection"])
        if (
            not isinstance(row["duration_ms"], int)
            or isinstance(row["duration_ms"], bool)
            or row["duration_ms"] < 0
            or not isinstance(row["status"], str)
            or row["status"] not in CHECK_STATUSES
            or (row["exit_code"] is not None and type(row["exit_code"]) is not int)
        ):
            raise GateBlock("pytest_selection_invalid", "pytest group status or time is invalid")
        if item["status"] == "pass" and (row["status"] != "pass" or row["exit_code"] != 0):
            raise GateBlock("pytest_selection_invalid", "passing mode lacks a passing group run")
        if row["status"] == "pass" and row["exit_code"] != 0:
            raise GateBlock("pytest_selection_invalid", "passing group lacks a zero exit code")
        _validate_collection_time(row)
        argv = row["argv"]
        expected = [*item["argv"][: -len(spec["paths"]) - 1], *pytest_group_selectors(spec, name)]
        if not isinstance(argv, list) or len(argv) != len(expected) or not all(isinstance(v, str) for v in argv):
            raise GateBlock("evidence_command_mismatch", "pytest group command is invalid")
        if "--basetemp" not in expected or expected.index("--basetemp") + 1 >= len(expected):
            raise GateBlock("evidence_command_mismatch", "pytest group lacks its temporary directory")
        temp_index = expected.index("--basetemp") + 1
        for position in (6, temp_index):
            if not _is_absolute_path_text(argv[position]):
                raise GateBlock("evidence_command_mismatch", "pytest group report/temp path must be absolute")
            expected[position] = argv[position]
        if argv != expected:
            raise GateBlock("evidence_command_mismatch", "pytest group command differs from the committed selection")
        log = _require_object(row["log"], "pytest group log")
        fields = {"path", "sha256"}
        if "artifact_path" in log or (bundle_root is not None and not collecting_logs):
            fields.add("artifact_path")
        _require_artifact_fields(log, fields, "pytest group log")
        if not _is_absolute_path_text(log["path"]) or not _is_hash(log["sha256"], 64):
            raise GateBlock("evidence_log_invalid", "pytest group log is malformed")
        if "artifact_path" in log:
            relative = f"logs/{item['id']}-{name}.log"
            if log["artifact_path"] != relative or bundle_root is None:
                raise GateBlock("evidence_log_invalid", "pytest group log bundle reference is invalid")
            try:
                path = bundle_root / relative
                if (
                    not path.resolve().is_relative_to(bundle_root.resolve())
                    or sha256_bytes(_read_check_log(path)) != log["sha256"]
                ):
                    raise GateBlock("evidence_log_invalid", "pytest group log hash mismatch")
            except OSError as exc:
                raise GateBlock("evidence_log_invalid", f"cannot read pytest group log: {exc}") from exc
    if item["duration_ms"] < sum(row["duration_ms"] for row in groups):
        raise GateBlock("pytest_selection_invalid", "mode time is shorter than its group runs")
    if item["status"] != "pass":
        return
    if not full:
        raise GateBlock("pytest_selection_invalid", "full pytest collection is empty")
    listed = _listed_windows_groups(spec)

    def lists_its_files(name: str) -> bool:  # every file a listed group names must contribute test IDs
        return name not in listed or {node.split("::", 1)[0] for node in selected[name]} == set(listed[name])

    if only_group is not None:
        share = {node for node in full if windows_group_of(spec, node) == only_group}
        if selected[only_group] != share or not lists_its_files(only_group):
            raise GateBlock(
                "pytest_selection_invalid", f"pytest group {only_group} is not its share of the full collection"
            )
        return
    # The properties for all groups: no two groups overlap, and together they are the full collection; and
    # each test ID sits in the group its file belongs to.
    if any(selected[x] & selected[y] for i, x in enumerate(names) for y in names[i + 1:]):
        raise GateBlock("pytest_selection_invalid", "pytest groups overlap")
    for name in names:
        if any(windows_group_of(spec, node) != name for node in selected[name]):
            raise GateBlock("pytest_selection_invalid", f"group {name} contains a test from another group's file")
    if set().union(*selected.values()) != full or not all(lists_its_files(name) for name in names):
        raise GateBlock("pytest_selection_invalid", "pytest groups do not partition the full collection")


def _read_check_log(path: Path) -> bytes:
    with path.open("rb") as handle:
        content = handle.read(MAX_CHECK_LOG_BYTES + 1)
    if len(content) > MAX_CHECK_LOG_BYTES:
        raise GateBlock("check_log_size_exceeded", f"check log exceeds {MAX_CHECK_LOG_BYTES} bytes: {path}")
    return content


def validate_run_artifact(
    artifact: Any,
    manifest: dict[str, Any],
    *,
    bundle_root: Path | None = None,
    _collecting_logs: bool = False,
) -> dict[str, Any]:
    """Validate a run artifact and every proof required by its declared plan."""

    record = _require_object(artifact, "artifact")
    required_top = {
        "schema_version",
        "artifact_type",
        "run_id",
        "started_at",
        "finished_at",
        "profile",
        "verdict",
        "complete",
        "execution_scope",
        "ci_leg",
        "subject",
        "manifest",
        "authority",
        "runner",
        "isolation",
        "interpreters",
        "required_check_ids",
        "checks",
        "artifacts",
        "external_inputs",
        "blockers",
        "summary",
    }
    # "part" is checked below: only a Windows part has it (#378).
    _require_artifact_fields(record, required_top | ({"part"} & set(record)), "artifact")
    if (
        not isinstance(record["schema_version"], int)
        or isinstance(record["schema_version"], bool)
        or record["schema_version"] != SCHEMA_VERSION
        or record["artifact_type"] != ARTIFACT_TYPE
        or not _is_nonempty_string(record["run_id"])
        or not _valid_timestamp(record["started_at"])
        or not _valid_timestamp(record["finished_at"])
    ):
        raise GateBlock("evidence_schema_invalid", "unexpected artifact schema or type")
    if record["profile"] != DEFAULT_PROFILE:
        raise GateBlock("evidence_schema_invalid", "unexpected profile")
    if not isinstance(record["verdict"], str) or record["verdict"] not in {"pass", "block"}:
        raise GateBlock("evidence_schema_invalid", "verdict must be pass or block")
    scope = record["execution_scope"]
    # A Windows part names itself; evidence for a whole leg (a local run or the mode trial) has no "part" field.
    part = record.get("part")
    part_mode = part_group = None
    pr_leg = scope == "ci-pr-leg"
    if "part" in record and scope != "ci-leg" and not pr_leg:
        raise GateBlock("evidence_schema_invalid", "only CI leg evidence names a part")
    if scope == "ci-leg" or pr_leg:
        if record["complete"] is not False:
            raise GateBlock("evidence_schema_invalid", "CI leg evidence must be incomplete")
        leg = parse_ci_leg(record["ci_leg"], manifest, record["profile"])
        if (pr_leg and leg not in expected_ci_legs(manifest, pr_only=True)) or (part == "package" and not pr_leg):
            raise GateBlock("evidence_schema_invalid", "part or version does not match the CI scope")
        if "part" in record:
            part_mode, part_group = parse_ci_part(part, manifest, leg)
        expected_ids = required_check_ids(
            manifest, record["profile"], execution_scope="ci-leg", ci_leg=leg, part=part
        )
        expected_minors = [leg.split("/", 1)[1]]
        expected_os = leg.split("/", 1)[0]
    elif scope == "local":
        if record["complete"] is not True or record["ci_leg"] is not None:
            raise GateBlock("evidence_schema_invalid", "local evidence must be complete with no CI leg")
        expected_ids = required_check_ids(manifest, record["profile"], execution_scope="local")
        expected_minors = list(REQUIRED_LOCAL_PYTHONS)
        expected_os = None
    else:
        raise GateBlock("evidence_schema_invalid", "execution_scope must be local, ci-leg or ci-pr-leg")
    if not isinstance(record["required_check_ids"], list) or record["required_check_ids"] != expected_ids:
        raise GateBlock("evidence_cardinality_invalid", "required check IDs do not match the logical plan")

    subject = _require_object(record["subject"], "subject")
    _require_artifact_fields(
        subject,
        {"candidate_sha", "candidate_tree", "version", "clean_before", "clean_after", "head_stable"},
        "subject",
    )
    if (
        not _is_hash(subject["candidate_sha"], 40, 64)
        or not _is_hash(subject["candidate_tree"], 40, 64)
        or not _is_nonempty_string(subject["version"])
        or any(
            not isinstance(subject[field], bool)
            for field in ("clean_before", "clean_after", "head_stable")
        )
    ):
        raise GateBlock("evidence_schema_invalid", "candidate binding is malformed")

    manifest_record = _require_object(record["manifest"], "manifest")
    _require_artifact_fields(
        manifest_record,
        {"path", "schema_version", "git_blob_id", "sha256", "logical_plan_sha256"},
        "manifest",
    )
    if (
        manifest_record["path"] != DEFAULT_MANIFEST
        or not isinstance(manifest_record["schema_version"], int)
        or isinstance(manifest_record["schema_version"], bool)
        or manifest_record["schema_version"] != SCHEMA_VERSION
        or not _is_hash(manifest_record["git_blob_id"], 40, 64)
        or not _is_hash(manifest_record["sha256"], 64)
        or not _is_hash(manifest_record["logical_plan_sha256"], 64)
        or manifest_record["logical_plan_sha256"] != logical_plan_digest(manifest, record["profile"])
    ):
        raise GateBlock("evidence_binding_mismatch", "manifest binding does not match the logical plan")

    authority = _require_object(record["authority"], "authority")
    _require_artifact_fields(
        authority,
        {
            "declared_required_ci_matrix",
            "local_interpreters",
            "ci_aggregate_authoritative",
            "ci_native_exceptions",
        },
        "authority",
    )
    if (
        authority["declared_required_ci_matrix"] != expected_ci_legs(manifest, record["profile"], pr_only=pr_leg)
        or authority["local_interpreters"] != list(REQUIRED_LOCAL_PYTHONS)
        or authority["ci_aggregate_authoritative"] is not (scope != "ci-pr-leg")
        or authority["ci_native_exceptions"] != manifest["ci_native_exceptions"]
    ):
        raise GateBlock("evidence_binding_mismatch", "authority declaration does not match")

    runner = _require_object(record["runner"], "runner")
    _require_artifact_fields(
        runner,
        {
            "agenttalk_version",
            "module_path",
            "git_blob_id",
            "module_sha256",
            "os",
            "architecture",
        },
        "runner",
    )
    if (
        runner["agenttalk_version"] != subject["version"]
        or runner["module_path"] != "src/agenttalk/dev_gate.py"
        or not _is_hash(runner["git_blob_id"], 40, 64)
        or not _is_hash(runner["module_sha256"], 64)
        or not _is_nonempty_string(runner["os"])
        or not _is_nonempty_string(runner["architecture"])
        or (expected_os is not None and runner["os"] != expected_os)
    ):
        raise GateBlock("evidence_binding_mismatch", "runner identity does not match the declared leg")

    isolation = _require_object(record["isolation"], "isolation")
    _require_artifact_fields(
        isolation,
        {
            "temp_outside_candidate",
            "temp_outside_store",
            "pytest_cache_disabled",
            "bytecode_disabled",
            "phase_isolated_exports",
            "pip_configuration_disabled",
            "child_path_sanitized",
        },
        "isolation",
    )
    if any(value is not True for value in isolation.values()):
        raise GateBlock("evidence_schema_invalid", "all isolation guarantees must be true")

    interpreters = _require_list(record["interpreters"], "interpreters")
    if len(interpreters) != len(expected_minors):
        raise GateBlock("evidence_cardinality_invalid", "interpreter evidence is incomplete")
    observed_minors: list[str] = []
    for index, interpreter in enumerate(interpreters):
        item = _require_object(interpreter, f"interpreters[{index}]")
        _require_artifact_fields(
            item,
            {"requested", "path", "implementation", "version", "status"},
            f"interpreters[{index}]",
        )
        if (
            not isinstance(item["requested"], str)
            or item["requested"] not in expected_minors
            or not isinstance(item["status"], str)
            or item["status"] not in {"pass", "missing", "mismatch"}
        ):
            raise GateBlock("evidence_schema_invalid", f"interpreters[{index}] is invalid")
        observed_minors.append(item["requested"])
        if item["status"] == "pass" and (
            not _is_absolute_path_text(item["path"])
            or item["implementation"] != "CPython"
            or not _is_nonempty_string(item["version"])
            or not item["version"].startswith(item["requested"] + ".")
        ):
            raise GateBlock("evidence_schema_invalid", f"interpreters[{index}] lacks a direct CPython proof")
        if item["status"] != "pass" and not _is_nonempty_string(item["version"]):
            raise GateBlock("evidence_schema_invalid", f"interpreters[{index}] lacks a failure detail")
    if observed_minors != expected_minors or len(observed_minors) != len(set(observed_minors)):
        raise GateBlock("evidence_cardinality_invalid", "interpreter evidence does not match the plan")
    interpreter_paths = {
        row["requested"]: row["path"] for row in interpreters if row["status"] == "pass"
    }

    checks = record["checks"]
    if not isinstance(checks, list):
        raise GateBlock("evidence_schema_invalid", "checks must be an array")
    actual_ids = [check.get("id") if isinstance(check, dict) else None for check in checks]
    if (
        not all(isinstance(check_id, str) for check_id in actual_ids)
        or len(actual_ids) != len(set(actual_ids))
        or set(actual_ids) != set(expected_ids)
    ):
        missing = [name for name in expected_ids if name not in actual_ids]
        detail = "check result cardinality does not match required IDs"
        raise GateBlock("evidence_cardinality_invalid", detail + (f", missing {', '.join(missing)}" if missing else ""))
    check_fields = {
        "id",
        "kind",
        "mode",
        "python",
        "required",
        "status",
        "argv",
        "tool",
        "exit_code",
        "duration_ms",
        "reason_code",
        "diagnostic",
        "log",
        "import_provenance",
        "runtime_environment",
    }
    checks_by_id: dict[str, dict[str, Any]] = {}
    for index, check in enumerate(checks):
        item = _require_object(check, f"checks[{index}]")
        grouped = expected_os == "windows" and item.get("id", "").startswith("pytest-")
        fields = check_fields
        if grouped and (item.get("status") == "pass" or "group_runs" in item):
            fields = fields | {"selection", "group_runs", "collection_duration_ms"}
        _require_artifact_fields(item, fields, f"checks[{index}]")
        check_id = item["id"]
        expected_kind, expected_mode, expected_python, needs_provenance = _check_semantics(check_id)
        if not isinstance(item["status"], str) or item["status"] not in CHECK_STATUSES:
            raise GateBlock("evidence_status_invalid", f"unknown check status {item['status']!r}")
        if (
            item["required"] is not True
            or item["kind"] != expected_kind
            or item["mode"] != expected_mode
            or item["python"] != expected_python
            or not isinstance(item["duration_ms"], int)
            or isinstance(item["duration_ms"], bool)
            or item["duration_ms"] < 0
            or not isinstance(item["diagnostic"], str)
        ):
            raise GateBlock("evidence_schema_invalid", f"checks[{index}] semantics are invalid")
        if not isinstance(item["argv"], list) or not all(isinstance(arg, str) for arg in item["argv"]):
            raise GateBlock("evidence_schema_invalid", f"checks[{index}].argv must be an array of strings")
        tool = _require_object(item["tool"], f"checks[{index}].tool")
        _require_artifact_fields(tool, {"path", "version"}, f"checks[{index}].tool")
        log = _require_object(item["log"], f"checks[{index}].log")
        # Historical evidence remains readable; newly written bundles include the relative link.
        log_fields = {"path", "sha256"}
        if "artifact_path" in log:
            log_fields.add("artifact_path")
            if log["artifact_path"] != f"logs/{check_id}.log":
                raise GateBlock("evidence_schema_invalid", f"checks[{index}].log.artifact_path is malformed")
        _require_artifact_fields(log, log_fields, f"checks[{index}].log")
        if not _is_absolute_path_text(log["path"]) or not _is_hash(log["sha256"], 64):
            raise GateBlock("evidence_schema_invalid", f"checks[{index}].log is malformed")
        if "artifact_path" in log:
            if bundle_root is None:
                raise GateBlock("evidence_log_invalid", "bundle root required for collected logs")
            try:
                collected = bundle_root / log["artifact_path"]
                if not collected.resolve().is_relative_to(bundle_root.resolve()):
                    raise GateBlock("evidence_log_invalid", f"log escapes bundle: {check_id}")
                if sha256_bytes(_read_check_log(collected)) != log["sha256"]:
                    raise GateBlock("evidence_log_invalid", f"collected log hash mismatch: {check_id}")
            except OSError as exc:
                raise GateBlock("evidence_log_invalid", f"cannot read collected log {check_id}: {exc}") from exc
        if item["status"] == "pass":
            if (
                not isinstance(item["exit_code"], int)
                or isinstance(item["exit_code"], bool)
                or item["exit_code"] != 0
                or item["reason_code"] is not None
                or not item["argv"]
                or not _is_absolute_path_text(tool["path"])
                or not _is_nonempty_string(tool["version"])
            ):
                raise GateBlock("evidence_schema_invalid", f"checks[{index}] lacks passing execution evidence")
            _validate_check_command(
                check_id=check_id,
                item=item,
                manifest=manifest,
                interpreter_paths=interpreter_paths,
                expected_minors=expected_minors,
                expected_os=expected_os,
            )
        elif (
            (item["exit_code"] is not None and (
                not isinstance(item["exit_code"], int) or isinstance(item["exit_code"], bool)
            ))
            or not _is_nonempty_string(item["reason_code"])
        ):
            raise GateBlock("evidence_schema_invalid", f"checks[{index}] lacks blocking execution evidence")
        if grouped and "group_runs" in item:
            _validate_pytest_groups(
                item, manifest["checks"]["pytest"], bundle_root, collecting_logs=_collecting_logs, only_group=part_group
            )
        if needs_provenance and item["status"] == "pass":
            _validate_import_provenance(
                item["import_provenance"],
                label=f"checks[{index}].import_provenance",
                expected_version=subject["version"],
            )
        elif item["import_provenance"] is not None:
            _validate_import_provenance(
                item["import_provenance"],
                label=f"checks[{index}].import_provenance",
                expected_version=subject["version"],
            )
        is_wheel_runtime_check = (
            check_id.startswith("pytest-wheel-")
            or check_id.startswith("wheel-install-")
            or check_id.startswith("wheel-dependency-check-")
            or check_id.startswith("wheel-contract-")
            or check_id.startswith("wheel-roundtrip-")
        )
        if (
            is_wheel_runtime_check
            and item["status"] == "pass"
            and item["import_provenance"] is not None
            and item["import_provenance"]["expected_root"]
            != item["runtime_environment"]["prefix"]
        ):
            raise GateBlock(
                "evidence_binding_mismatch",
                f"checks[{index}] import proof is outside its isolated venv",
            )
        if not is_wheel_runtime_check and item["runtime_environment"] is not None:
            raise GateBlock(
                "evidence_schema_invalid",
                f"checks[{index}] unexpectedly claims a wheel runtime environment",
            )
        checks_by_id[check_id] = item

    for minor in expected_minors:
        suffix = _python_suffix(minor)
        runtime_ids = [
            f"wheel-install-{suffix}",
            f"wheel-dependency-check-{suffix}",
            f"wheel-contract-{suffix}",
            f"wheel-roundtrip-{suffix}",
        ]
        passing_runtime = [
            checks_by_id[check_id]
            for check_id in runtime_ids
            if check_id in checks_by_id and checks_by_id[check_id]["status"] == "pass"
        ]
        if passing_runtime:
            first = passing_runtime[0]["runtime_environment"]
            if any(check["runtime_environment"] != first for check in passing_runtime[1:]):
                raise GateBlock(
                    "evidence_binding_mismatch",
                    f"wheel runtime proofs differ for Python {minor}",
                )
        wheel_test = checks_by_id.get(f"pytest-wheel-{suffix}")
        if wheel_test is not None and wheel_test["status"] == "pass" and passing_runtime:
            test_environment = wheel_test["runtime_environment"]
            if test_environment["prefix"] == passing_runtime[0]["runtime_environment"]["prefix"]:
                raise GateBlock(
                    "evidence_schema_invalid",
                    f"wheel tests reused the runtime contract venv for Python {minor}",
                )

    artifacts = _require_object(record["artifacts"], "artifacts")
    # A source part builds no package, so it can carry no package evidence.
    allowed_artifacts = set() if part_mode == "source" else {"sdist", "wheel"}
    if "pip-audit" in expected_ids:
        allowed_artifacts.add("audit_requirements")
    if not set(artifacts).issubset(allowed_artifacts):
        raise GateBlock("evidence_schema_invalid", "artifact evidence contains an unknown entry")
    for artifact_id, artifact_record in artifacts.items():
        item = _require_object(artifact_record, f"artifacts.{artifact_id}")
        fields = {"path", "filename", "sha256", "size_bytes"}
        label = f"{_artifact_label(record) or 'local'} artifacts.{artifact_id}"
        if artifact_id == "wheel":
            fields.add("content_sha256")
        _require_artifact_fields(item, fields, label)
        if artifact_id == "wheel" and not _is_hash(item["content_sha256"], 64):
            raise GateBlock("evidence_schema_invalid", f"{label}.content_sha256 is malformed")
        possible_names = {PurePosixPath(str(item["path"])).name, PureWindowsPath(str(item["path"])).name}
        if (
            not _is_absolute_path_text(item["path"])
            or not _is_nonempty_string(item["filename"])
            or item["filename"] not in possible_names
            or not _is_hash(item["sha256"], 64)
            or not isinstance(item["size_bytes"], int)
            or isinstance(item["size_bytes"], bool)
            or item["size_bytes"] < 0
        ):
            raise GateBlock("evidence_schema_invalid", f"artifacts.{artifact_id} is malformed")
    if checks_by_id.get("package-build", {}).get("status") == "pass" and not {"sdist", "wheel"}.issubset(artifacts):
        raise GateBlock("evidence_cardinality_invalid", "passing package build lacks sdist or wheel evidence")
    if checks_by_id.get("pip-audit", {}).get("status") == "pass" and "audit_requirements" not in artifacts:
        raise GateBlock("evidence_cardinality_invalid", "passing pip-audit lacks requirements evidence")
    if "wheel" in artifacts:
        for check_id, check in checks_by_id.items():
            if (
                check_id.startswith("wheel-install-")
                and check["status"] == "pass"
                and check["argv"][-1] != artifacts["wheel"]["path"]
            ):
                raise GateBlock("evidence_binding_mismatch", "wheel install did not use the evidenced wheel")
    pip_audit = checks_by_id.get("pip-audit")
    if (
        pip_audit is not None
        and pip_audit["status"] == "pass"
        and pip_audit["argv"][-1] != artifacts["audit_requirements"]["path"]
    ):
        raise GateBlock("evidence_binding_mismatch", "pip-audit did not use the evidenced dependency snapshot")

    external_inputs = _require_list(record["external_inputs"], "external_inputs")
    observed_external: set[tuple[str, str, str, str]] = set()
    allowed_external: set[tuple[str, str, str, str]] = set()
    if "pip-audit" in expected_ids:
        allowed_external.add(
            ("pip-audit", "live-advisory-database", "PyPI advisory database", "live-service-unversioned")
        )
    if "semgrep" in expected_ids:
        allowed_external.update(
            ("semgrep", "live-rule-registry", locator, "live-registry-unversioned")
            for locator in ("p/python", "p/security-audit")
        )
    dependency_index = manifest["checks"]["wheel-contract"]["dependency_index"]
    allowed_external.update(
        (
            check_id,
            "live-package-index",
            dependency_index,
            "live-service-unversioned",
        )
        for check_id in expected_ids
        if check_id.startswith("wheel-install-") or check_id.startswith("pytest-wheel-")
    )
    for index, external_input in enumerate(external_inputs):
        item = _require_object(external_input, f"external_inputs[{index}]")
        _require_artifact_fields(
            item,
            {"check_id", "kind", "locator", "mutable", "identity", "observed_at"},
            f"external_inputs[{index}]",
        )
        if not all(
            isinstance(item[field], str)
            for field in ("check_id", "kind", "locator", "identity")
        ):
            raise GateBlock("evidence_schema_invalid", f"external_inputs[{index}] is malformed")
        key = (item["check_id"], item["kind"], item["locator"], item["identity"])
        if item["mutable"] is not True or not _valid_timestamp(item["observed_at"]) or key not in allowed_external:
            raise GateBlock("evidence_schema_invalid", f"external_inputs[{index}] is malformed")
        if key in observed_external:
            raise GateBlock("evidence_cardinality_invalid", "external input evidence contains duplicates")
        observed_external.add(key)
    required_external: set[tuple[str, str, str, str]] = set()
    if checks_by_id.get("pip-audit", {}).get("status") == "pass":
        required_external.update(key for key in allowed_external if key[0] == "pip-audit")
    if checks_by_id.get("semgrep", {}).get("status") == "pass":
        required_external.update(key for key in allowed_external if key[0] == "semgrep")
    required_external.update(
        key
        for key in allowed_external
        if checks_by_id.get(key[0], {}).get("status") == "pass"
        and key[1] == "live-package-index"
    )
    if not required_external.issubset(observed_external):
        raise GateBlock("evidence_cardinality_invalid", "passing live checks lack external input evidence")

    blockers = _require_list(record["blockers"], "blockers")
    blocker_ids: list[str] = []
    for index, blocker in enumerate(blockers):
        item = _require_object(blocker, f"blockers[{index}]")
        _require_artifact_fields(item, {"code", "check_id", "detail"}, f"blockers[{index}]")
        if not all(_is_nonempty_string(item[field]) for field in ("code", "check_id", "detail")):
            raise GateBlock("evidence_schema_invalid", f"blockers[{index}] is malformed")
        blocker_ids.append(item["check_id"])
    failed_ids = [check_id for check_id in expected_ids if checks_by_id[check_id]["status"] != "pass"]
    if blocker_ids != failed_ids:
        raise GateBlock("evidence_cardinality_invalid", "blockers do not match failed required checks")

    summary = _require_object(record["summary"], "summary")
    _require_artifact_fields(summary, {"required", "passed", "blocked"}, "summary")
    if not all(
        isinstance(summary[key], int) and not isinstance(summary[key], bool) and summary[key] >= 0
        for key in summary
    ):
        raise GateBlock("evidence_schema_invalid", "summary counts must be non-negative integers")
    observed_passed = sum(check["status"] == "pass" for check in checks)
    if (
        summary["required"] != len(checks)
        or summary["passed"] != observed_passed
        or summary["blocked"] != len(checks) - observed_passed
    ):
        raise GateBlock("evidence_binding_mismatch", "summary counts do not match check results")

    passed = not failed_ids
    stable = subject["clean_before"] is True and subject["clean_after"] is True and subject["head_stable"] is True
    expected_verdict = "pass" if passed and stable else "block"
    if record["verdict"] != expected_verdict:
        raise GateBlock("evidence_false_pass", "artifact verdict does not match its proofs")
    if record["verdict"] == "pass" and any(row["status"] != "pass" for row in interpreters):
        raise GateBlock("evidence_false_pass", "passing artifact lacks every required interpreter")
    return record


def write_run_evidence(path: Path, artifact: dict[str, Any], manifest: dict[str, Any]) -> str:
    """Collect complete check logs beside the normalized, roundtrip-validated JSON."""

    validate_run_artifact(artifact, manifest, bundle_root=path.parent, _collecting_logs=True)
    logs = [(check["id"], check["log"]) for check in artifact["checks"]]
    logs.extend(
        (f"{check['id']}-{group['group']}", group["log"])
        for check in artifact["checks"]
        for group in check.get("group_runs", [])
    )
    for check_id, log in logs:
        relative = f"logs/{check_id}.log"
        destination = path.parent / relative
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            source = Path(log["path"])
            content = _read_check_log(source)
            if source.resolve() != destination.resolve():
                destination.write_bytes(content)
            if _sha256_file(destination) != log["sha256"]:
                raise GateBlock("evidence_log_collection_failed", f"log hash changed for {check_id}")
        except OSError as exc:
            raise GateBlock("evidence_log_collection_failed", f"cannot collect log for {check_id}: {exc}") from exc
        log["artifact_path"] = relative
    payload = json.dumps(artifact, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    try:
        write_text(path, payload, encoding="utf-8", newline="\n")
        raw = path.read_bytes()
        loaded = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateBlock("evidence_write_failed", f"cannot write and read evidence {path}: {exc}") from exc
    if raw != payload.encode("utf-8"):
        raise GateBlock("evidence_roundtrip_mismatch", "evidence bytes changed during durable write")
    validate_run_artifact(loaded, manifest, bundle_root=path.parent)
    return sha256_bytes(raw)


def validate_preflight_artifact(artifact: Any) -> dict[str, Any]:
    """Validate the minimal evidence emitted when the full plan cannot start."""

    record = _require_object(artifact, "preflight")
    _require_artifact_fields(
        record,
        {
            "schema_version",
            "artifact_type",
            "run_id",
            "started_at",
            "finished_at",
            "verdict",
            "complete",
            "execution_scope",
            "request",
            "subject",
            "runner",
            "blocker",
        },
        "preflight",
    )
    if (
        not isinstance(record["schema_version"], int)
        or isinstance(record["schema_version"], bool)
        or record["schema_version"] != SCHEMA_VERSION
        or record["artifact_type"] != PREFLIGHT_ARTIFACT_TYPE
        or record["verdict"] != "block"
        or record["complete"] is not False
        or record["execution_scope"] != "preflight"
        or not _is_nonempty_string(record["run_id"])
        or not _valid_timestamp(record["started_at"])
        or not _valid_timestamp(record["finished_at"])
    ):
        raise GateBlock("evidence_schema_invalid", "preflight header is invalid")
    request = _require_object(record["request"], "preflight.request")
    _require_artifact_fields(
        request,
        {"profile", "ci_leg", "aggregate", "requested_evidence", "requested_temp_root"},
        "preflight.request",
    )
    if not _is_nonempty_string(request["profile"]) or any(
        value is not None and not isinstance(value, str)
        for key, value in request.items()
        if key != "profile"
    ):
        raise GateBlock("evidence_schema_invalid", "preflight request is invalid")
    subject = _require_object(record["subject"], "preflight.subject")
    _require_artifact_fields(
        subject,
        {"candidate_root", "candidate_sha", "candidate_tree", "clean"},
        "preflight.subject",
    )
    if not _is_absolute_path_text(subject["candidate_root"]):
        raise GateBlock("evidence_schema_invalid", "preflight candidate root is invalid")
    for field in ("candidate_sha", "candidate_tree"):
        if subject[field] is not None and not _is_hash(subject[field], 40, 64):
            raise GateBlock("evidence_schema_invalid", f"preflight {field} is invalid")
    if subject["clean"] is not None and not isinstance(subject["clean"], bool):
        raise GateBlock("evidence_schema_invalid", "preflight cleanliness is invalid")
    runner = _require_object(record["runner"], "preflight.runner")
    _require_artifact_fields(runner, {"agenttalk_version", "os", "architecture"}, "preflight.runner")
    if not all(_is_nonempty_string(runner[field]) for field in runner):
        raise GateBlock("evidence_schema_invalid", "preflight runner is invalid")
    blocker = _require_object(record["blocker"], "preflight.blocker")
    _require_artifact_fields(blocker, {"code", "detail", "check_id"}, "preflight.blocker")
    if (
        not _is_nonempty_string(blocker["code"])
        or not _is_nonempty_string(blocker["detail"])
        or (blocker["check_id"] is not None and not _is_nonempty_string(blocker["check_id"]))
    ):
        raise GateBlock("evidence_schema_invalid", "preflight blocker is invalid")
    return record


def write_preflight_block_evidence(
    *,
    root: Path,
    profile: str,
    ci_leg: str | None,
    aggregate: Path | None,
    evidence_path: Path | None,
    temp_base: Path | None,
    problem: GateBlock,
) -> tuple[Path, str, dict[str, Any]]:
    """Best-effort normalized BLOCK evidence for failures before a run artifact exists."""

    started_at = _utc_now()
    candidate_root = root.resolve()
    configured_store = os.environ.get("AGENTTALK_ROOT")
    store_root = Path(configured_store).resolve() if configured_store else None
    try:
        external_base = _ensure_external(
            (temp_base or _default_external_base(candidate_root, store_root)).resolve(),
            candidate_root,
            store_root,
            "preflight temp root",
        )
    except GateBlock:
        external_base = _default_external_base(candidate_root, store_root)
    external_base.mkdir(parents=True, exist_ok=True)
    requested_evidence = str(evidence_path.resolve()) if evidence_path is not None else None
    output_path = evidence_path or (
        external_base / f"agenttalk-dev-gate-preflight-{uuid.uuid4().hex}.json"
    )
    try:
        output_path = _external_location(
            output_path,
            candidate_root=candidate_root,
            store_root=store_root,
            label="preflight evidence path",
        )
    except GateBlock:
        output_path = external_base / f"agenttalk-dev-gate-preflight-{uuid.uuid4().hex}.json"
    try:
        binding = capture_candidate_binding(candidate_root)
    except GateBlock:
        binding = None
    artifact = {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": PREFLIGHT_ARTIFACT_TYPE,
        "run_id": uuid.uuid4().hex,
        "started_at": started_at,
        "finished_at": _utc_now(),
        "verdict": "block",
        "complete": False,
        "execution_scope": "preflight",
        "request": {
            "profile": profile,
            "ci_leg": ci_leg,
            "aggregate": str(aggregate.resolve()) if aggregate is not None else None,
            "requested_evidence": requested_evidence,
            "requested_temp_root": str(temp_base.resolve()) if temp_base is not None else None,
        },
        "subject": {
            "candidate_root": str(candidate_root),
            "candidate_sha": binding.candidate_sha if binding is not None else None,
            "candidate_tree": binding.candidate_tree if binding is not None else None,
            "clean": binding.clean if binding is not None else None,
        },
        "runner": {
            "agenttalk_version": __version__,
            "os": _platform_label(),
            "architecture": platform.machine() or "unknown",
        },
        "blocker": {
            "code": problem.code,
            "detail": problem.detail,
            "check_id": problem.check_id,
        },
    }
    validate_preflight_artifact(artifact)
    payload = json.dumps(artifact, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    try:
        write_text(output_path, payload, encoding="utf-8", newline="\n")
        raw = output_path.read_bytes()
        loaded = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateBlock("evidence_write_failed", f"cannot write preflight evidence: {exc}") from exc
    if raw != payload.encode("utf-8"):
        raise GateBlock("evidence_roundtrip_mismatch", "preflight evidence bytes changed during write")
    validate_preflight_artifact(loaded)
    return output_path, sha256_bytes(raw), artifact


def _artifact_label(artifact: Any) -> Any:
    if not isinstance(artifact, dict) or not isinstance(artifact.get("ci_leg"), str):
        return None
    part = artifact.get("part")
    return ci_input_label(artifact["ci_leg"], part if isinstance(part, str) else None)


def _aggregate_row(artifact: dict[str, Any], artifact_sha256: str) -> dict[str, Any]:
    """One aggregate row per evidence file: a leg, or one part of a Windows leg, with its group times."""
    return {
        "ci_leg": artifact["ci_leg"],
        "part": artifact.get("part"),
        "run_id": artifact["run_id"],
        "verdict": artifact["verdict"],
        "artifact_sha256": artifact_sha256,
        "pytest_group_times_ms": {
            check["id"]: {group["group"]: group["duration_ms"] for group in check["group_runs"]}
            for check in artifact["checks"]
            if "group_runs" in check
        },
        "pytest_collection_times_ms": {
            check["id"]: {
                "full": check["collection_duration_ms"],
                **{group["group"]: group["collection_duration_ms"] for group in check["group_runs"]},
            }
            for check in artifact["checks"]
            if "group_runs" in check
        },
    }


def _check_windows_parts(
    by_label: dict[str, dict[str, Any]], manifest: dict[str, Any], profile: str, *,
    pr_only: bool = False, suite_once: bool = False,
) -> None:
    """The parts of one Windows leg must add up to the whole leg: per mode, the groups do not overlap and together
    equal the one full collection every part made, and the wheel parts tested identical wheel contents."""
    parts = manifest["checks"]["pytest"]["windows_parts"]
    for leg in expected_ci_legs(manifest, profile, pr_only=pr_only):
        if not leg.startswith("windows/"):
            continue
        suffix = _python_suffix(leg.split("/", 1)[1])
        for mode in REQUIRED_MODES:
            if pr_only and suite_once and mode == "wheel":
                continue
            check_id = f"pytest-{mode}-{suffix}"
            runs = []
            mode_parts = [part for part in parts if parse_ci_part(part, manifest, leg)[0] == mode]
            for part in mode_parts:
                check = next(c for c in by_label[ci_input_label(leg, part)]["checks"] if c["id"] == check_id)
                if check["status"] == "pass":
                    runs.append((set(check["selection"]), set(check["group_runs"][0]["selection"])))
            if len(runs) < len(mode_parts):
                continue  # a failed part already blocks the leg
            groups = [group for _full, group in runs]
            if any(groups[i] & groups[j] for i in range(len(groups)) for j in range(i + 1, len(groups))):
                raise GateBlock("aggregate_part_mismatch", f"{leg} {mode} parts ran the same test twice")
            # Each part checked its own group against its own full collection; only here do the groups meet.
            union = set().union(*groups)
            if any(full != union for full, _group in runs):
                raise GateBlock("aggregate_part_mismatch", f"{leg} {mode} parts do not add up to the collected tests")
        if pr_only and suite_once:
            continue  # Only one package, so there are no other wheels to compare.
        wheels = {
            part: by_label[ci_input_label(leg, part)]["artifacts"]["wheel"]["content_sha256"]
            for part in parts
            if "wheel" in by_label[ci_input_label(leg, part)]["artifacts"]
        }
        if len(set(wheels.values())) > 1:
            details = ", ".join(f"{part}={digest}" for part, digest in wheels.items())
            raise GateBlock(
                "aggregate_part_mismatch",
                f"{leg} wheel parts tested different wheels. Entry names, order, modes or bytes differ. "
                f"content_sha256 by part: {details}",
            )


def aggregate_leg_artifacts(
    manifest: dict[str, Any],
    profile: str,
    artifacts: list[dict[str, Any]],
    current_binding: CandidateBinding,
    input_sha256_by_leg: dict[str, str] | None = None,
    bundle_roots: dict[str, Path] | None = None,
    *,
    pr_only: bool = False,
    suite_once: bool = False,
) -> dict[str, Any]:
    """Aggregate one evidence file per declared input (``expected_ci_inputs``). ``input_sha256_by_leg`` and
    ``bundle_roots`` are keyed by ``ci_input_label``: the leg, or the leg and part for a Windows part."""
    validated = validate_manifest(manifest)
    inputs = expected_ci_inputs(validated, profile, pr_only=pr_only, suite_once=suite_once)
    expected = [ci_input_label(leg, part) for leg, part in inputs]
    validated_artifacts = [
        validate_run_artifact(artifact, validated, bundle_root=(bundle_roots or {}).get(_artifact_label(artifact)))
        for artifact in artifacts
    ]
    legs = [_artifact_label(artifact) for artifact in validated_artifacts]
    duplicates = sorted({leg for leg in legs if leg is not None and legs.count(leg) > 1})
    if duplicates:
        raise GateBlock("aggregate_duplicate_leg", "duplicate CI leg(s): " + ", ".join(duplicates))
    missing = sorted(set(expected) - set(legs))
    unexpected = sorted(set(legs) - set(expected), key=str)
    if missing:
        raise GateBlock("aggregate_missing_leg", "missing CI leg(s): " + ", ".join(missing))
    if unexpected:
        raise GateBlock("aggregate_unexpected_leg", "unexpected CI leg(s): " + ", ".join(map(str, unexpected)))
    for artifact in validated_artifacts:
        if artifact["execution_scope"] != ("ci-pr-leg" if pr_only else "ci-leg"):
            raise GateBlock("aggregate_binding_mismatch", f"{_artifact_label(artifact)} has the wrong CI scope")

    binding_fields = (
        ("subject", "candidate_sha"),
        ("subject", "candidate_tree"),
        ("subject", "version"),
        ("manifest", "git_blob_id"),
        ("manifest", "sha256"),
        ("manifest", "logical_plan_sha256"),
        ("runner", "git_blob_id"),
        ("runner", "module_sha256"),
    )
    for group, field in binding_fields:
        values = {artifact[group][field] for artifact in validated_artifacts}
        if len(values) != 1:
            raise GateBlock("aggregate_binding_mismatch", f"leg {group}.{field} values differ")
    if not current_binding.clean:
        raise GateBlock("aggregate_checkout_dirty", "current checkout is not clean")
    current_values = {
        ("subject", "candidate_sha"): current_binding.candidate_sha,
        ("subject", "candidate_tree"): current_binding.candidate_tree,
        ("subject", "version"): _committed_version(current_binding.root),
        ("manifest", "git_blob_id"): current_binding.manifest_git_blob,
        ("manifest", "sha256"): current_binding.manifest_sha256,
        ("runner", "git_blob_id"): current_binding.runner_git_blob,
        ("runner", "module_sha256"): current_binding.runner_module_sha256,
    }
    for (group, field), expected_value in current_values.items():
        if validated_artifacts[0][group][field] != expected_value:
            raise GateBlock(
                "aggregate_binding_mismatch",
                f"leg {group}.{field} does not match the current checkout",
            )
    by_leg = {_artifact_label(artifact): artifact for artifact in validated_artifacts}
    matrix = expected_ci_legs(validated, profile, pr_only=pr_only)
    _check_windows_parts(by_leg, validated, profile, pr_only=pr_only, suite_once=suite_once)
    ordered = [by_leg[leg] for leg in expected]
    if input_sha256_by_leg is not None:
        if set(input_sha256_by_leg) != set(expected) or not all(
            _is_hash(value, 64) for value in input_sha256_by_leg.values()
        ):
            raise GateBlock("aggregate_input_digest_invalid", "input artifact digest map is incomplete")
    verdict = "pass" if all(artifact["verdict"] == "pass" for artifact in ordered) else "block"
    now = _utc_now()
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": AGGREGATE_ARTIFACT_TYPE,
        "run_id": uuid.uuid4().hex,
        "started_at": now,
        "finished_at": now,
        "profile": profile,
        "verdict": verdict,
        "complete": True,
        "execution_scope": "ci-pr-aggregate" if pr_only else "ci-aggregate",
        "subject": ordered[0]["subject"],
        "manifest": ordered[0]["manifest"],
        "authority": dict(ordered[0]["authority"], declared_required_ci_matrix=matrix,
                          ci_aggregate_authoritative=not pr_only),
        "legs": [
            _aggregate_row(
                artifact,
                input_sha256_by_leg[_artifact_label(artifact)]
                if input_sha256_by_leg is not None
                else sha256_bytes(json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode("utf-8")),
            )
            for artifact in ordered
        ],
        "blockers": [
            {"code": "ci_leg_blocked", "check_id": _artifact_label(artifact), "detail": "CI leg blocked"}
            for artifact in ordered
            if artifact["verdict"] != "pass"
        ],
    }


def _absolute_path_entries(
    path_value: str,
    *,
    forbidden_roots: Sequence[Path] = (),
) -> list[Path]:
    """Return existing absolute PATH directories outside candidate-controlled roots."""

    roots = [Path.cwd(), *forbidden_roots]
    raw_store = os.environ.get("AGENTTALK_ROOT")
    if raw_store:
        store_root = Path(raw_store)
        if store_root.is_absolute():
            roots.append(store_root)
    result: list[Path] = []
    observed: set[str] = set()
    for raw_directory in path_value.split(os.pathsep):
        cleaned = raw_directory.strip().strip('"')
        if not cleaned:
            continue
        directory = Path(cleaned)
        if not directory.is_absolute() or not directory.is_dir():
            continue
        resolved = directory.resolve()
        if any(_is_within(resolved, root) for root in roots):
            continue
        key = os.path.normcase(str(resolved))
        if key in observed:
            continue
        observed.add(key)
        result.append(resolved)
    return result


def _sanitized_path_value(
    path_value: str,
    *,
    forbidden_roots: Sequence[Path] = (),
) -> str:
    return os.pathsep.join(str(path) for path in _absolute_path_entries(path_value, forbidden_roots=forbidden_roots))


def _executable_on_absolute_path(
    name: str,
    *,
    forbidden_roots: Sequence[Path] = (),
) -> Path | None:
    """Resolve only from absolute PATH entries, never the candidate CWD."""

    path_value = os.environ.get("PATH", "")
    extensions = [""]
    if os.name == "nt" and not Path(name).suffix:
        extensions.extend(
            extension.lower()
            for extension in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep)
            if extension
        )
    for directory in _absolute_path_entries(path_value, forbidden_roots=forbidden_roots):
        for extension in extensions:
            candidate = directory / (name + extension)
            if not candidate.is_file():
                continue
            if os.name != "nt" and not os.access(candidate, os.X_OK):
                continue
            return candidate.resolve()
    return None


def _git_executable(root: Path | None = None) -> Path:
    executable = _executable_on_absolute_path(
        "git",
        forbidden_roots=(() if root is None else (root,)),
    )
    if executable is None:
        raise GateBlock("git_unavailable", "git executable is unavailable on absolute PATH entries")
    return executable


def _git_environment(root: Path | None = None) -> dict[str, str]:
    env = _base_env(
        Path(tempfile.gettempdir()),
        forbidden_roots=(() if root is None else (root,)),
    )
    for key in tuple(env):
        if key.startswith("GIT_"):
            env.pop(key, None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _gitleaks_environment(root: Path) -> dict[str, str]:
    """Give gitleaks exactly the attested Git directory for child lookup."""

    env = _git_environment(root)
    env["PATH"] = str(_git_executable(root).parent)
    return env


def _git(root: Path, args: list[str], *, binary: bool = False) -> str | bytes:
    executable = _git_executable(root)
    try:
        # Git is resolved to an absolute executable and receives a fixed argv list.
        completed = subprocess.run(  # nosec B603
            [str(executable), *args],
            cwd=root,
            env=_git_environment(root),
            capture_output=True,
            text=not binary,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateBlock("git_unavailable", f"git command failed: {exc}") from exc
    if completed.returncode != 0:
        stderr = completed.stderr if isinstance(completed.stderr, str) else completed.stderr.decode("utf-8", "replace")
        raise GateBlock("git_failed", (stderr or "git command failed").strip()[:500])
    return completed.stdout


def _git_hash_worktree_bytes(root: Path, path: str, data: bytes) -> str:
    """Hash checkout bytes through Git's clean filters for a platform-neutral blob ID."""

    executable = _git_executable(root)
    try:
        completed = subprocess.run(  # nosec B603
            [str(executable), "hash-object", f"--path={path}", "--stdin"],
            cwd=root,
            env=_git_environment(root),
            input=data,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateBlock("git_unavailable", f"git hash-object failed: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise GateBlock("git_failed", (detail or "git hash-object failed")[:500])
    return completed.stdout.decode("ascii", "strict").strip()


def capture_candidate_binding(root: Path, manifest_path: str = DEFAULT_MANIFEST) -> CandidateBinding:
    resolved = root.resolve()
    sha = str(_git(resolved, ["rev-parse", "HEAD"])).strip()
    tree = str(_git(resolved, ["rev-parse", "HEAD^{tree}"])).strip()
    manifest_blob = str(_git(resolved, ["rev-parse", f"HEAD:{manifest_path}"])).strip()
    manifest_bytes = _git(resolved, ["show", f"HEAD:{manifest_path}"], binary=True)
    if not isinstance(manifest_bytes, bytes):
        raise GateBlock("git_failed", "git show returned text instead of committed manifest bytes")
    runner_bytes = _git(resolved, ["show", "HEAD:src/agenttalk/dev_gate.py"], binary=True)
    if not isinstance(runner_bytes, bytes):
        raise GateBlock("git_failed", "git show returned text instead of committed runner bytes")
    runner_blob = str(_git(resolved, ["rev-parse", "HEAD:src/agenttalk/dev_gate.py"])).strip()
    status = str(_git(resolved, ["status", "--porcelain=v1", "--untracked-files=all"]))
    dirty_entries = tuple(line for line in status.splitlines() if line)
    git_dir_raw = str(_git(resolved, ["rev-parse", "--git-dir"])).strip()
    git_dir = Path(git_dir_raw)
    if not git_dir.is_absolute():
        git_dir = resolved / git_dir
    markers = {
        "MERGE_HEAD": git_dir / "MERGE_HEAD",
        "CHERRY_PICK_HEAD": git_dir / "CHERRY_PICK_HEAD",
        "REVERT_HEAD": git_dir / "REVERT_HEAD",
        "rebase-merge": git_dir / "rebase-merge",
        "rebase-apply": git_dir / "rebase-apply",
    }
    in_progress = tuple(name for name, path in markers.items() if path.exists())
    return CandidateBinding(
        root=resolved,
        candidate_sha=sha,
        candidate_tree=tree,
        manifest_git_blob=manifest_blob,
        manifest_sha256=sha256_bytes(manifest_bytes),
        manifest_bytes=manifest_bytes,
        runner_git_blob=runner_blob,
        runner_module_sha256=sha256_bytes(runner_bytes),
        clean=not dirty_entries and not in_progress,
        dirty_entries=dirty_entries,
        in_progress=in_progress,
    )


@dataclass(frozen=True)
class InterpreterInfo:
    requested: str
    path: Path
    implementation: str
    version: str


@dataclass(frozen=True)
class CommandOutcome:
    argv: tuple[str, ...]
    returncode: int | None
    duration_ms: int
    status: str
    reason_code: str | None
    diagnostic: str
    log_path: Path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _platform_label() -> str:
    name = platform.system().lower()
    return {"darwin": "macos", "windows": "windows", "linux": "linux"}.get(name, name)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _ensure_external(path: Path, candidate: Path, store_root: Path | None, label: str) -> Path:
    resolved = path.resolve()
    if _is_within(resolved, candidate):
        raise GateBlock("isolation_invalid", f"{label} must be outside the candidate worktree")
    if store_root is not None and _is_within(resolved, store_root):
        raise GateBlock("isolation_invalid", f"{label} must be outside AGENTTALK_ROOT")
    return resolved


def discover_repo_root(cwd: Path | None = None) -> Path:
    start = (cwd or Path.cwd()).resolve()
    output = str(_git(start, ["rev-parse", "--show-toplevel"])).strip()
    if not output:
        raise GateBlock("git_failed", "git did not return a repository root")
    return Path(output).resolve()


def _version_from_pyproject(text: str) -> str:
    project_match = re.search(r"(?ms)^\[project\]\s*(.*?)(?=^\[|\Z)", text)
    if project_match is None:
        raise GateBlock("version_unavailable", "pyproject.toml has no [project] table")
    versions = re.findall(r'(?m)^version\s*=\s*["\']([^"\']+)["\']\s*$', project_match.group(1))
    if len(versions) != 1:
        raise GateBlock("version_unavailable", "pyproject.toml must declare exactly one project version")
    return versions[0]


def _candidate_version(source_root: Path) -> str:
    pyproject = source_root / "pyproject.toml"
    try:
        text = pyproject.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise GateBlock("version_unavailable", f"cannot read pyproject.toml: {exc}") from exc
    return _version_from_pyproject(text)


def _committed_version(root: Path) -> str:
    raw = _git(root, ["show", "HEAD:pyproject.toml"], binary=True)
    if not isinstance(raw, bytes):
        raise GateBlock("git_failed", "git show returned text for pyproject.toml")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GateBlock("version_unavailable", "committed pyproject.toml is not UTF-8") from exc
    return _version_from_pyproject(text)


def load_bound_manifest(binding: CandidateBinding) -> dict[str, Any]:
    try:
        raw = json.loads(binding.manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateBlock("manifest_schema_invalid", f"committed manifest is invalid JSON: {exc}") from exc
    return validate_manifest(raw)


GATEWAY_PORT_TESTS_VAR = "AGENTTALK_TEST_GATEWAY_PORTS"
BUILD_TOOLS_TESTS_VAR = "AGENTTALK_TEST_BUILD_TOOLS"
REAL_BROWSER_TESTS_VAR = "AGENTTALK_TEST_REAL_BROWSER"
# Variables tests.yml sets for the tests themselves, not for the gate. The gate's run
# environment is an allowlist, so each one passes only as its one expected value, and
# tests/test_dev_gate_workflows.py fails when the workflow sets a variable for the
# tests that is not declared here (#320).
FORWARDED_TEST_VARIABLES = {
    # #318: the opt-in for the tests that touch the gateway's real ports
    GATEWAY_PORT_TESTS_VAR: "1",
    # #675: build and hatchling are installed here, so a source-mode test that needs them fails
    # instead of skipping when they are missing
    BUILD_TOOLS_TESTS_VAR: "1",
    # the one permission to start a real web browser in a test; tests.yml sets it on GitHub's hosted machines only
    REAL_BROWSER_TESTS_VAR: "1",
}


def _base_env(
    temp_root: Path,
    *,
    forbidden_roots: Sequence[Path] = (),
) -> dict[str, str]:
    allowed = {
        "APPDATA",
        "COMSPEC",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "LANG",
        "LC_ALL",
        "LOCALAPPDATA",
        "NO_PROXY",
        "PATH",
        "PATHEXT",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SYSTEMROOT",
        "USERPROFILE",
        "WINDIR",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env["PATH"] = _sanitized_path_value(
        env.get("PATH", ""),
        forbidden_roots=(temp_root, *forbidden_roots),
    )
    env.update(
        {
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_NO_CACHE_DIR": "1",
            "PIP_NO_INPUT": "1",
            "TMP": str(temp_root),
            "TEMP": str(temp_root),
            "TMPDIR": str(temp_root),
        }
    )
    for name, expected in FORWARDED_TEST_VARIABLES.items():
        if os.environ.get(name) == expected:
            env[name] = expected
    return env


def source_environment(base: dict[str, str], source_root: Path) -> dict[str, str]:
    env = dict(base)
    env["PYTHONPATH"] = str((source_root / "src").resolve())
    return env


def _log_tail(path: Path, limit: int = 2000) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - limit * 4))
            text = handle.read(limit * 4).decode("utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_command(
    *,
    check_id: str,
    argv: Sequence[str],
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    logs_dir: Path,
    timeout_note: str | None = None,
) -> CommandOutcome:
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / (re.sub(r"[^A-Za-z0-9_.-]+", "-", check_id) + ".log")
    started = time.monotonic()
    returncode: int | None = None
    status = "error"
    reason_code: str | None = "spawn_error"
    try:
        with log_path.open("w", encoding="utf-8", errors="replace", newline="\n") as log:
            # The caller supplies an explicit argv sequence; shell execution is disabled.
            stop = threading.Event()

            def forward_progress():
                with log_path.open("rb") as reader:
                    tail = b""
                    while True:
                        line = reader.readline()
                        if line:
                            tail += line
                            if tail.endswith(b"\n"):
                                if tail.startswith(b"dev-gate: "):
                                    print(tail.decode("utf-8", "replace").rstrip(), file=sys.stderr, flush=True)
                                tail = b""
                        elif stop.is_set():
                            if tail.startswith(b"dev-gate: "):
                                print(tail.decode("utf-8", "replace").rstrip(), file=sys.stderr, flush=True)
                            break
                        else:
                            stop.wait(0.2)

            monitor = threading.Thread(target=forward_progress, daemon=True) if check_id.startswith("pytest-") else None
            if monitor:
                monitor.start()
            try:
                completed = subprocess.run(  # nosec B603
                    [str(item) for item in argv],
                    cwd=cwd,
                    env=env,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
            finally:
                stop.set()
                if monitor:
                    monitor.join()
        returncode = completed.returncode
        if returncode == 0:
            status = "pass"
            reason_code = None
        else:
            status = "fail"
            reason_code = "check_failed"
    except subprocess.TimeoutExpired:
        status = "timeout"
        reason_code = "check_timeout"
        try:
            with log_path.open("a", encoding="utf-8", newline="\n") as log:
                log.write(f"\nagenttalk dev-gate: timed out after {timeout_seconds}s\n")
                if timeout_note:
                    log.write(timeout_note + "\n")
        except OSError:
            pass
    except OSError as exc:
        status = "missing" if isinstance(exc, FileNotFoundError) else "error"
        reason_code = "required_tool_missing" if isinstance(exc, FileNotFoundError) else "spawn_error"
        try:
            log_path.write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
        except OSError:
            pass
    if log_path.exists() and log_path.stat().st_size > MAX_CHECK_LOG_BYTES:
        status = "error"
        reason_code = "check_log_size_exceeded"
    return CommandOutcome(
        argv=tuple(str(item) for item in argv),
        returncode=returncode,
        duration_ms=max(0, int((time.monotonic() - started) * 1000)),
        status=status,
        reason_code=reason_code,
        diagnostic=_log_tail(log_path),
        log_path=log_path,
    )


def _record_from_outcome(
    check_id: str,
    kind: str,
    outcome: CommandOutcome,
    *,
    tool_path: str,
    tool_version: str | None,
    mode: str | None = None,
    python: str | None = None,
    import_provenance: dict[str, Any] | None = None,
    runtime_environment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    log_hash = _sha256_file(outcome.log_path) if outcome.log_path.exists() else ""
    return {
        "id": check_id,
        "kind": kind,
        "mode": mode,
        "python": python,
        "required": True,
        "status": outcome.status,
        "argv": list(outcome.argv),
        "tool": {"path": tool_path, "version": tool_version},
        "exit_code": outcome.returncode,
        "duration_ms": outcome.duration_ms,
        "reason_code": outcome.reason_code,
        "diagnostic": outcome.diagnostic,
        "log": {"path": str(outcome.log_path), "sha256": log_hash},
        "import_provenance": import_provenance,
        "runtime_environment": runtime_environment,
    }


def _blocked_record(check_id: str, detail: str, logs_dir: Path) -> dict[str, Any]:
    kind, mode, python, _ = _check_semantics(check_id)
    log_path = logs_dir / (re.sub(r"[^A-Za-z0-9_.-]+", "-", check_id) + ".log")
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path.write_text(detail + "\n", encoding="utf-8")
    return {
        "id": check_id,
        "kind": kind,
        "mode": mode,
        "python": python,
        "required": True,
        "status": "blocked_dependency",
        "argv": [],
        "tool": {"path": "", "version": None},
        "exit_code": None,
        "duration_ms": 0,
        "reason_code": "blocked_dependency",
        "diagnostic": detail,
        "log": {"path": str(log_path), "sha256": _sha256_file(log_path)},
        "import_provenance": None,
        "runtime_environment": None,
    }


def _python_from_check_id(check_id: str) -> str | None:
    match = re.search(r"-py(\d)(\d+)$", check_id)
    if match is None:
        return None
    return f"{match.group(1)}.{match.group(2)}"


def parse_python_overrides(values: Sequence[str]) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for value in values:
        if value.count("=") != 1:
            raise GateBlock("python_mapping_invalid", "--python must be <minor>=<absolute-executable>")
        minor, raw_path = value.split("=", 1)
        if minor not in set(REQUIRED_LOCAL_PYTHONS) | set(REQUIRED_CI_PYTHONS):
            raise GateBlock("python_mapping_invalid", f"unsupported Python minor {minor!r}")
        if minor in result:
            raise GateBlock("python_mapping_invalid", f"duplicate Python mapping for {minor}")
        path = Path(raw_path)
        if not path.is_absolute():
            raise GateBlock("python_mapping_invalid", f"Python mapping for {minor} must be absolute")
        result[minor] = path.resolve()
    return result


def _probe_interpreter(path: Path, requested: str, temp_root: Path, logs_dir: Path) -> InterpreterInfo:
    env = _base_env(temp_root)
    script = (
        "import json,platform,sys;"
        "print(json.dumps({'executable':sys.executable,'implementation':platform.python_implementation(),"
        "'version':platform.python_version(),'minor':f'{sys.version_info.major}.{sys.version_info.minor}'}))"
    )
    outcome = run_command(
        check_id=f"python-probe-{_python_suffix(requested)}",
        argv=[str(path), "-c", script],
        cwd=temp_root,
        env=env,
        timeout_seconds=30,
        logs_dir=logs_dir,
    )
    if outcome.status != "pass":
        raise GateBlock("python_unavailable", outcome.diagnostic or f"cannot execute Python {requested}")
    try:
        payload = json.loads(outcome.log_path.read_text(encoding="utf-8").splitlines()[-1])
    except (OSError, IndexError, json.JSONDecodeError, TypeError) as exc:
        raise GateBlock("python_probe_invalid", f"Python {requested} returned invalid probe output") from exc
    if payload.get("minor") != requested or payload.get("implementation") != "CPython":
        raise GateBlock(
            "python_version_mismatch",
            f"requested CPython {requested}, observed {payload.get('implementation')} {payload.get('version')}",
        )
    resolved = Path(str(payload.get("executable", "")))
    if not resolved.is_absolute():
        raise GateBlock("python_probe_invalid", f"Python {requested} did not report an absolute executable")
    return InterpreterInfo(
        requested=requested,
        path=resolved.resolve(),
        implementation=str(payload["implementation"]),
        version=str(payload["version"]),
    )


def _discover_python(minor: str, temp_root: Path, logs_dir: Path) -> InterpreterInfo:
    try:
        return _probe_interpreter(Path(sys.executable), minor, temp_root, logs_dir)
    except GateBlock as exc:
        if exc.code not in {"python_version_mismatch", "python_probe_invalid", "python_unavailable"}:
            raise
    if os.name == "nt":
        launcher_path = _executable_on_absolute_path("py")
        launcher = str(launcher_path) if launcher_path is not None else None
        if launcher is None:
            raise GateBlock("python_unavailable", f"no mapping or py launcher for Python {minor}")
        locator = run_command(
            check_id=f"python-locate-{_python_suffix(minor)}",
            argv=[launcher, f"-{minor}", "-c", "import sys;print(sys.executable)"],
            cwd=temp_root,
            env=_base_env(temp_root),
            timeout_seconds=30,
            logs_dir=logs_dir,
        )
        if locator.status != "pass":
            raise GateBlock("python_unavailable", locator.diagnostic or f"Python {minor} is unavailable")
        lines = [line.strip() for line in locator.log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines:
            raise GateBlock("python_probe_invalid", f"py -{minor} returned no executable")
        candidate = Path(lines[-1])
    else:
        executable_path = _executable_on_absolute_path(f"python{minor}")
        executable = str(executable_path) if executable_path is not None else None
        if executable is None:
            raise GateBlock("python_unavailable", f"python{minor} is unavailable")
        candidate = Path(executable)
    return _probe_interpreter(candidate, minor, temp_root, logs_dir)


def resolve_interpreters(
    minors: Sequence[str],
    overrides: dict[str, Path],
    temp_root: Path,
    logs_dir: Path,
) -> list[InterpreterInfo]:
    result: list[InterpreterInfo] = []
    for minor in minors:
        if minor in overrides:
            result.append(_probe_interpreter(overrides[minor], minor, temp_root, logs_dir))
        else:
            result.append(_discover_python(minor, temp_root, logs_dir))
    return result


def isolated_tool_argv(
    interpreter: str | Path,
    module: str,
    *args: str,
    candidate_import_root: Path | None = None,
) -> list[str]:
    """Return a CWD-shadow-safe argv for a Python-backed gate tool."""

    import_root = "" if candidate_import_root is None else str(candidate_import_root.resolve())
    return [
        str(interpreter),
        "-I",
        "-c",
        _ISOLATED_TOOL_LAUNCHER,
        module,
        import_root,
        *args,
    ]


def _create_isolated_venv(
    *,
    creator: InterpreterInfo,
    root: Path,
    role: str,
    logs_dir: Path,
) -> tuple[InterpreterInfo, dict[str, Any]]:
    """Create and prove a fresh no-system-site-packages venv."""

    if role not in {"runtime", "test"}:
        raise GateBlock("wheel_environment_invalid", f"unknown wheel environment role {role!r}")
    create = run_command(
        check_id=f"venv-create-{role}-{_python_suffix(creator.requested)}",
        argv=isolated_tool_argv(creator.path, "venv", "--clear", "--copies", str(root)),
        cwd=root.parent,
        env=_base_env(root.parent),
        timeout_seconds=300,
        logs_dir=logs_dir,
    )
    if create.status != "pass":
        raise GateBlock(
            "wheel_environment_create_failed",
            create.diagnostic or f"cannot create {role} venv for Python {creator.requested}",
        )
    python = root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    config = root / "pyvenv.cfg"
    try:
        config_text = config.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeDecodeError) as exc:
        raise GateBlock("wheel_environment_invalid", f"cannot read {config}: {exc}") from exc
    if not re.search(r"(?im)^include-system-site-packages\s*=\s*false\s*$", config_text):
        raise GateBlock("wheel_environment_invalid", f"{role} venv enables system site-packages")
    script = (
        "import json,platform,sys;"
        "print(json.dumps({'executable':sys.executable,'implementation':platform.python_implementation(),"
        "'version':platform.python_version(),'minor':f'{sys.version_info.major}.{sys.version_info.minor}',"
        "'prefix':sys.prefix,'base_prefix':sys.base_prefix}))"
    )
    probe = run_command(
        check_id=f"venv-probe-{role}-{_python_suffix(creator.requested)}",
        argv=[str(python), "-I", "-c", script],
        cwd=root.parent,
        env=_base_env(root.parent),
        timeout_seconds=30,
        logs_dir=logs_dir,
    )
    if probe.status != "pass":
        raise GateBlock("wheel_environment_invalid", probe.diagnostic or f"cannot probe {role} venv")
    try:
        payload = json.loads(probe.log_path.read_text(encoding="utf-8").splitlines()[-1])
    except (OSError, IndexError, json.JSONDecodeError, TypeError) as exc:
        raise GateBlock("wheel_environment_invalid", f"{role} venv returned invalid proof") from exc
    observed_python = Path(str(payload.get("executable", ""))).resolve()
    observed_prefix = Path(str(payload.get("prefix", ""))).resolve()
    observed_base = Path(str(payload.get("base_prefix", ""))).resolve()
    if (
        payload.get("minor") != creator.requested
        or payload.get("implementation") != "CPython"
        or observed_python != python.resolve()
        or observed_prefix != root.resolve()
        or observed_base == observed_prefix
    ):
        raise GateBlock("wheel_environment_invalid", f"{role} venv proof does not match its creator")
    info = InterpreterInfo(
        requested=creator.requested,
        path=observed_python,
        implementation="CPython",
        version=str(payload["version"]),
    )
    proof = {
        "role": role,
        "requested": creator.requested,
        "creator_path": str(creator.path),
        "python_path": str(observed_python),
        "prefix": str(observed_prefix),
        "base_prefix": str(observed_base),
        "system_site_packages": False,
    }
    return info, proof


def _probe_python_module(interpreter: InterpreterInfo, module: str, temp_root: Path, logs_dir: Path) -> str:
    outcome = run_command(
        check_id=f"tool-probe-{module.replace('_', '-')}",
        argv=isolated_tool_argv(interpreter.path, module, "--version"),
        cwd=temp_root,
        env=_base_env(temp_root),
        timeout_seconds=60,
        logs_dir=logs_dir,
    )
    if outcome.status != "pass":
        raise GateBlock("required_tool_missing", f"{module} is unavailable: {outcome.diagnostic}")
    lines = [line.strip() for line in outcome.log_path.read_text(encoding="utf-8", errors="replace").splitlines()]
    return next((line for line in lines if line), "unknown")[:200]


def _probe_executable(name: str, temp_root: Path, logs_dir: Path) -> tuple[Path, str]:
    executable = _executable_on_absolute_path(name)
    if executable is None:
        raise GateBlock(
            "required_tool_missing",
            f"{name} executable is unavailable on absolute PATH entries",
        )
    outcome = run_command(
        check_id=f"tool-probe-{name}",
        argv=[str(executable), "--version" if name != "gitleaks" else "version"],
        cwd=temp_root,
        env=_base_env(temp_root),
        timeout_seconds=60,
        logs_dir=logs_dir,
    )
    if outcome.status != "pass":
        raise GateBlock("required_tool_missing", f"cannot probe {name}: {outcome.diagnostic}")
    lines = [line.strip() for line in outcome.log_path.read_text(encoding="utf-8", errors="replace").splitlines()]
    return executable, next((line for line in lines if line), "unknown")[:200]


def _safe_extract_zip(archive: Path | BinaryIO, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        for info in bundle.infolist():
            member = PurePosixPath(info.filename)
            if (
                member.is_absolute()
                or ".." in member.parts
                or "\\" in info.filename
                or (member.parts and ":" in member.parts[0])
            ):
                raise GateBlock("candidate_export_invalid", f"unsafe archive member {info.filename!r}")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise GateBlock("candidate_export_invalid", f"symlink archive member is not supported: {info.filename}")
            target = destination.joinpath(*member.parts)
            if not _is_within(target, destination):
                raise GateBlock("candidate_export_invalid", f"unsafe archive member {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)


def export_candidate(binding: CandidateBinding, destination: Path) -> None:
    # Give Git the open file so neither program needs to reopen a temporary name on Windows.
    try:
        archive = tempfile.TemporaryFile(dir=destination.parent)
    except OSError as exc:
        raise GateBlock("candidate_export_failed", str(exc)) from exc
    with archive:
        _write_candidate_archive(binding, archive)
        archive.seek(0)
        _safe_extract_zip(archive, destination)


def _write_candidate_archive(binding: CandidateBinding, archive: BinaryIO) -> None:
    git = _git_executable(binding.root)
    try:
        # Git is resolved to an absolute executable and receives a fixed archive argv.
        completed = subprocess.run(  # nosec B603
            [str(git), "archive", "--format=zip", binding.candidate_sha],
            cwd=binding.root,
            env=_git_environment(binding.root),
            text=True,
            stdout=archive, stderr=subprocess.PIPE,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateBlock("candidate_export_failed", str(exc)) from exc
    if completed.returncode != 0:
        raise GateBlock("candidate_export_failed", (completed.stderr or "git archive failed")[:500])


def _parse_import_probe(path: Path) -> dict[str, Any]:
    try:
        lines = [line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        payload = json.loads(lines[-1])
    except (OSError, IndexError, json.JSONDecodeError, TypeError) as exc:
        raise GateBlock("import_probe_invalid", "import probe returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise GateBlock("import_probe_invalid", "import probe payload must be an object")
    return payload


def import_probe(
    *,
    interpreter: InterpreterInfo,
    expected_root: Path,
    cwd: Path,
    env: dict[str, str],
    temp_root: Path,
    logs_dir: Path,
    expected_version: str,
    label: str,
    candidate_import_root: Path | None,
) -> dict[str, Any]:
    del temp_root
    script = (
        "import json,pathlib,sys;"
        "candidate_import_root=sys.argv.pop(1);"
        "candidate_import_root and sys.path.insert(0,candidate_import_root);"
        "import agenttalk;"
        "print(json.dumps({'path':str(pathlib.Path(agenttalk.__file__).resolve()),"
        "'version':agenttalk.__version__}))"
    )
    outcome = run_command(
        check_id=f"import-probe-{label}",
        argv=[
            str(interpreter.path),
            "-I",
            "-c",
            script,
            "" if candidate_import_root is None else str(candidate_import_root.resolve()),
        ],
        cwd=cwd,
        env=env,
        timeout_seconds=60,
        logs_dir=logs_dir,
    )
    if outcome.status != "pass":
        raise GateBlock("import_probe_failed", outcome.diagnostic or f"{label} import probe failed")
    payload = _parse_import_probe(outcome.log_path)
    observed_path = Path(str(payload.get("path", "")))
    if not observed_path.is_absolute() or not _is_within(observed_path, expected_root):
        raise GateBlock(
            "import_provenance_mismatch",
            f"{label} imported {observed_path}, expected under {expected_root}",
        )
    if payload.get("version") != expected_version:
        raise GateBlock(
            "version_mismatch",
            f"{label} imported version {payload.get('version')!r}, expected {expected_version!r}",
        )
    return {
        "expected_root": str(expected_root.resolve()),
        "observed_path": str(observed_path.resolve()),
        "version": str(payload["version"]),
    }


SDIST_SENTINELS = (
    ".tmp/agenttalk-sdist-sentinel.txt",
    ".pytest-cache-local/agenttalk-sdist-sentinel.txt",
    "HANDOFF-agenttalk-sdist-sentinel.md",
    "agenttalk-local-sdist-sentinel.md",
    "dogfood-test-plan.html",
    "docs/local-feedback-sentinel.zip",
)


def _change_record_failure(record: dict[str, Any], code: str, detail: str) -> dict[str, Any]:
    changed = dict(record)
    changed["status"] = "fail"
    changed["reason_code"] = code
    changed["diagnostic"] = detail[-2000:]
    if changed.get("exit_code") == 0:
        changed["exit_code"] = 1
    return changed


def _write_packaging_sentinels(package_root: Path) -> None:
    for relative in SDIST_SENTINELS:
        path = package_root / Path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("must not ship\n", encoding="utf-8")


def _sdist_contract(sdist: Path, required_paths: Sequence[str]) -> list[str]:
    problems: list[str] = []
    try:
        with tarfile.open(sdist, "r:gz") as archive:
            names = [PurePosixPath(member.name).as_posix() for member in archive.getmembers()]
    except (OSError, tarfile.TarError) as exc:
        return [f"cannot inspect sdist: {exc}"]
    for sentinel in SDIST_SENTINELS:
        if any(name == sentinel or name.endswith("/" + sentinel) for name in names):
            problems.append(f"sdist contains forbidden sentinel {sentinel}")
    for required in required_paths:
        if not any(name == required or name.endswith("/" + required) for name in names):
            problems.append(f"sdist is missing {required}")
    return problems


def _wheel_archive_contract(wheel: Path, required_resources: Sequence[str]) -> tuple[list[str], str | None]:
    problems: list[str] = []
    digest = hashlib.sha256()
    names: set[str] = set()
    try:
        with zipfile.ZipFile(wheel) as archive:
            for entry in archive.infolist():
                if entry.filename in names:
                    problems.append(f"duplicate wheel entry: {entry.filename}")
                    continue
                names.add(entry.filename)
                # Frame each payload with its uncompressed length. The creator OS defines the mode bits.
                header = [entry.orig_filename, entry.create_system, entry.external_attr, entry.file_size]
                digest.update(json.dumps(header, separators=(",", ":")).encode("ascii"))
                with archive.open(entry) as member:
                    for chunk in iter(lambda: member.read(1024 * 1024), b""):
                        digest.update(chunk)
    except (OSError, EOFError, RuntimeError, zipfile.BadZipFile, zlib.error) as exc:
        return [f"cannot inspect wheel: {exc}"], None
    content_sha256 = None if problems else digest.hexdigest()
    for required in required_resources:
        package_relative = required.removeprefix("agenttalk/")
        archive_path = f"agenttalk/{package_relative}"
        if archive_path not in names:
            problems.append(f"wheel is missing {archive_path}")
    return problems, content_sha256


def run_package_build(
    *,
    interpreter: InterpreterInfo,
    package_root: Path,
    out_dir: Path,
    env: dict[str, str],
    manifest: dict[str, Any],
    logs_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any], Path | None]:
    check_id = "package-build"
    spec = manifest["checks"][check_id]
    _write_packaging_sentinels(package_root)
    try:
        tool_version = _probe_python_module(interpreter, "build", package_root, logs_dir)
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir), {}, None
    out_dir.mkdir(parents=True, exist_ok=True)
    argv = isolated_tool_argv(
        interpreter.path,
        "build",
        "--no-isolation",
        "--sdist",
        "--wheel",
        "--outdir",
        str(out_dir),
    )
    outcome = run_command(
        check_id=check_id,
        argv=argv,
        cwd=package_root,
        env=env,
        timeout_seconds=int(spec["timeout_seconds"]),
        logs_dir=logs_dir,
    )
    record = _record_from_outcome(
        check_id,
        "python-build",
        outcome,
        tool_path=str(interpreter.path),
        tool_version=tool_version,
    )
    if outcome.status != "pass":
        return record, {}, None
    wheels = sorted(out_dir.glob("*.whl"))
    sdists = sorted(out_dir.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        return (
            _change_record_failure(
                record,
                "package_artifact_cardinality",
                "build must produce one wheel and one sdist",
            ),
            {},
            None,
        )
    problems = _sdist_contract(sdists[0], spec.get("required_sdist_paths") or [])
    wheel_problems, content_sha256 = _wheel_archive_contract(
        wheels[0], manifest["checks"]["wheel-contract"]["required_wheel_resources"]
    )
    problems.extend(wheel_problems)
    if content_sha256 is None:
        return _change_record_failure(record, "package_contract_failed", "; ".join(problems)), {}, None
    artifacts = {
        "sdist": {
            "path": str(sdists[0]),
            "filename": sdists[0].name,
            "sha256": _sha256_file(sdists[0]),
            "size_bytes": sdists[0].stat().st_size,
        },
        "wheel": {
            "path": str(wheels[0]),
            "filename": wheels[0].name,
            "sha256": _sha256_file(wheels[0]),
            "content_sha256": content_sha256,
            "size_bytes": wheels[0].stat().st_size,
        },
    }
    if problems:
        record = _change_record_failure(record, "package_contract_failed", "; ".join(problems))
    return record, artifacts, wheels[0]


def _run_pytest_groups(
    *,
    mode: str,
    interpreter: InterpreterInfo,
    source_root: Path,
    import_root: Path,
    env: dict[str, str],
    manifest: dict[str, Any],
    basetemp: Path,
    logs_dir: Path,
    tool_version: str,
    provenance: dict[str, Any],
    runtime_environment: dict[str, Any] | None,
    only_group: str | None = None,
) -> dict[str, Any]:
    check_id = f"pytest-{mode}-{_python_suffix(interpreter.requested)}"
    spec = manifest["checks"]["pytest"]
    for name, files in _listed_windows_groups(spec).items():
        for filename in files:
            if not (source_root / filename).is_file():
                return _blocked_record(check_id, f"pytest group {name} file missing: {filename}", logs_dir)

    def collect_or_run(label: str, selectors: list[str], *, collect_only: bool = False):
        report = basetemp.parent / f"{check_id}-{label}-selection.json"
        temp = basetemp.with_name(f"{basetemp.name}-{label}")
        argv = [
            str(interpreter.path),
            "-I",
            "-c",
            _ISOLATED_PYTEST_GROUP_LAUNCHER,
            "pytest",
            str(import_root) if mode == "source" else "",
            str(report),
            *spec["args"],
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(temp),
            *(["--collect-only"] if collect_only else []),
            *selectors,
        ]
        outcome = run_command(
            check_id=check_id if collect_only else f"{check_id}-{label}",
            argv=argv,
            cwd=source_root,
            env=env,
            timeout_seconds=_pytest_timeout_seconds(spec),
            logs_dir=logs_dir,
            timeout_note=PYTEST_DURATIONS_UNAVAILABLE,
        )
        ids = []
        collection_ms = None
        try:
            proof = _require_object(json.loads(report.read_text(encoding="utf-8")), "collection report")
            _require_artifact_fields(proof, {"ids", "collection_duration_ms"}, "collection report")
            ids = proof["ids"]
            _selection_ids(ids)
            collection_ms = proof["collection_duration_ms"]
            _validate_collection_time(
                {"collection_duration_ms": collection_ms, "status": outcome.status, "duration_ms": outcome.duration_ms}
            )
        except (OSError, UnicodeError, json.JSONDecodeError, GateBlock) as exc:
            if outcome.status == "pass":
                raise GateBlock("pytest_selection_invalid", f"{label} collection report unavailable: {exc}") from exc
        return outcome, ids, collection_ms

    try:
        collection, full, collection_ms = collect_or_run("full", spec["paths"], collect_only=True)
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir)
    record = _record_from_outcome(
        check_id,
        "pytest",
        collection,
        tool_path=str(interpreter.path),
        tool_version=tool_version,
        mode=mode,
        python=interpreter.requested,
        import_provenance=provenance,
        runtime_environment=runtime_environment,
    )
    if collection.status != "pass":
        return record
    record["collection_duration_ms"] = collection_ms
    record["selection"] = full
    record["group_runs"] = []
    try:
        for group in WINDOWS_GROUPS if only_group is None else (only_group,):
            outcome, ids, collection_ms = collect_or_run(group, pytest_group_selectors(spec, group))
            record["group_runs"].append(
                {
                    "group": group,
                    "argv": list(outcome.argv),
                    "status": outcome.status,
                    "exit_code": outcome.returncode,
                    "duration_ms": outcome.duration_ms,
                    "collection_duration_ms": collection_ms,
                    "selection": ids,
                    "log": {"path": str(outcome.log_path), "sha256": _sha256_file(outcome.log_path)},
                }
            )
            record["duration_ms"] += outcome.duration_ms
            if outcome.status != "pass":
                record = _change_record_failure(record, "pytest_group_failed", f"group {group}: {outcome.diagnostic}")
        _validate_pytest_groups(record, spec, None, only_group=only_group)
    except GateBlock as exc:
        record = _change_record_failure(record, exc.code, exc.detail)
        try:
            # Keep complete run times and logs when well-formed selections fail the partition proof.
            _validate_pytest_groups(record, spec, None, only_group=only_group)
        except GateBlock:
            record.pop("collection_duration_ms", None)
            record.pop("selection", None)
            record.pop("group_runs", None)
    return record


def _run_pytest_mode(
    *,
    mode: str,
    interpreter: InterpreterInfo,
    source_root: Path,
    import_root: Path,
    env: dict[str, str],
    expected_version: str,
    manifest: dict[str, Any],
    basetemp: Path,
    logs_dir: Path,
    runtime_environment: dict[str, Any] | None = None,
    windows_groups: bool = False,
    only_group: str | None = None,
) -> dict[str, Any]:
    check_id = f"pytest-{mode}-{_python_suffix(interpreter.requested)}"
    spec = manifest["checks"]["pytest"]
    try:
        tool_version = _probe_python_module(interpreter, "pytest", source_root, logs_dir)
        provenance = import_probe(
            interpreter=interpreter,
            expected_root=import_root,
            cwd=source_root,
            env=env,
            temp_root=basetemp.parent,
            logs_dir=logs_dir,
            expected_version=expected_version,
            label=f"{mode}-{_python_suffix(interpreter.requested)}",
            candidate_import_root=import_root if mode == "source" else None,
        )
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir)
    if windows_groups:
        return _run_pytest_groups(
            mode=mode,
            interpreter=interpreter,
            source_root=source_root,
            import_root=import_root,
            env=env,
            manifest=manifest,
            basetemp=basetemp,
            logs_dir=logs_dir,
            tool_version=tool_version,
            provenance=provenance,
            runtime_environment=runtime_environment,
            only_group=only_group,
        )
    # #(ci-xdist-posix): two xdist workers on Linux/macOS only - see #232's
    # probe for why Windows stays serial (PowerShell-host startup capacity
    # and a fixed-port gateway test both contend under real parallel
    # workers in ways not yet fully run to ground). Scoped entirely by
    # tests.yml's matrix (AGENTTALK_DEV_GATE_POSIX_PARALLEL, set only for
    # the linux/macos legs), never by a platform check here; only the
    # committed posix_parallel_args list and whether the env var is set
    # differ. Full-run time limits are declared per OS in
    # dev-gate.json; Windows CI groups are handled above.
    posix_extra = (
        list(spec.get("posix_parallel_args", []))
        if os.environ.get("AGENTTALK_DEV_GATE_POSIX_PARALLEL")
        else []
    )
    argv = isolated_tool_argv(
        interpreter.path,
        "pytest",
        *spec.get("args", []),
        "-p",
        "no:cacheprovider",
        "--basetemp",
        str(basetemp),
        *posix_extra,
        *spec.get("paths", []),
        candidate_import_root=import_root if mode == "source" else None,
    )
    outcome = run_command(
        check_id=check_id,
        argv=argv,
        cwd=source_root,
        env=env,
        timeout_seconds=_pytest_timeout_seconds(spec),
        logs_dir=logs_dir,
        timeout_note=PYTEST_DURATIONS_UNAVAILABLE,
    )
    return _record_from_outcome(
        check_id,
        "pytest",
        outcome,
        tool_path=str(interpreter.path),
        tool_version=tool_version,
        mode=mode,
        python=interpreter.requested,
        import_provenance=provenance,
        runtime_environment=runtime_environment,
    )


def _install_wheel(
    *,
    interpreter: InterpreterInfo,
    runtime_environment: dict[str, Any],
    wheel: Path | None,
    source_root: Path,
    env: dict[str, str],
    manifest: dict[str, Any],
    logs_dir: Path,
) -> dict[str, Any]:
    check_id = f"wheel-install-{_python_suffix(interpreter.requested)}"
    if wheel is None:
        return _blocked_record(check_id, "package build did not produce a wheel", logs_dir)
    probe = run_command(
        check_id=f"tool-probe-pip-{_python_suffix(interpreter.requested)}",
        argv=isolated_tool_argv(interpreter.path, "pip", "--version"),
        cwd=source_root,
        env=env,
        timeout_seconds=60,
        logs_dir=logs_dir,
    )
    if probe.status != "pass":
        return _blocked_record(check_id, "pip is unavailable for wheel installation", logs_dir)
    tool_version = next(
        (line for line in probe.log_path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()),
        "unknown",
    )
    index = manifest["checks"]["wheel-contract"]["dependency_index"]
    outcome = run_command(
        check_id=check_id,
        argv=isolated_tool_argv(
            interpreter.path,
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            "--index-url",
            index,
            str(wheel),
        ),
        cwd=source_root,
        env=env,
        timeout_seconds=int(manifest["checks"]["wheel-contract"]["timeout_seconds"]),
        logs_dir=logs_dir,
    )
    return _record_from_outcome(
        check_id,
        "wheel-install",
        outcome,
        tool_path=str(interpreter.path),
        tool_version=tool_version[:200],
        mode="wheel",
        python=interpreter.requested,
        runtime_environment=runtime_environment,
    )


def _wheel_dependency_check(
    *,
    interpreter: InterpreterInfo,
    runtime_environment: dict[str, Any],
    source_root: Path,
    env: dict[str, str],
    install_record: dict[str, Any],
    timeout_seconds: int,
    logs_dir: Path,
) -> dict[str, Any]:
    check_id = f"wheel-dependency-check-{_python_suffix(interpreter.requested)}"
    if install_record["status"] != "pass":
        return _blocked_record(check_id, "wheel installation failed", logs_dir)
    outcome = run_command(
        check_id=check_id,
        argv=isolated_tool_argv(interpreter.path, "pip", "check"),
        cwd=source_root,
        env=env,
        timeout_seconds=timeout_seconds,
        logs_dir=logs_dir,
    )
    return _record_from_outcome(
        check_id,
        "wheel-dependency-check",
        outcome,
        tool_path=str(interpreter.path),
        tool_version=interpreter.version,
        mode="wheel",
        python=interpreter.requested,
        runtime_environment=runtime_environment,
    )


# hatch_build.py adds these pages from outside src/agenttalk and rewrites their links.
# Require their names here. test_lead_docs checks the rewritten bytes in both builds.
_WHEEL_PAGES = {
    "docs/LEAD-SETUP-BRIEF.md", "docs/PROJECT-SETUP-WIZARD.md", "docs/LEAD-GUIDE.md",
    "docs/playbook/index.md", "docs/playbook/build-and-test.md", "docs/playbook/challenges.md",
    "docs/playbook/dispatch.md", "docs/playbook/lead-conduct.md", "docs/playbook/learning.md",
    "docs/playbook/machine-safety.md", "docs/playbook/merge-gate.md", "docs/playbook/review.md",
    "docs/playbook/writing-for-people.md", "docs/supervisor-tutorial.md", "docs/supervisor-hosting.md",
    "docs/USER-MANUAL.md",
}


def _wheel_contract(
    *,
    binding: CandidateBinding,
    interpreter: InterpreterInfo,
    runtime_environment: dict[str, Any],
    source_root: Path,
    env: dict[str, str],
    expected_version: str,
    manifest: dict[str, Any],
    install_record: dict[str, Any],
    logs_dir: Path,
) -> dict[str, Any]:
    check_id = f"wheel-contract-{_python_suffix(interpreter.requested)}"
    if install_record["status"] != "pass":
        return _blocked_record(check_id, "wheel installation failed", logs_dir)
    try:
        provenance = import_probe(
            interpreter=interpreter,
            expected_root=Path(runtime_environment["prefix"]),
            cwd=source_root,
            env=env,
            temp_root=source_root.parent,
            logs_dir=logs_dir,
            expected_version=expected_version,
            label=f"wheel-contract-{_python_suffix(interpreter.requested)}",
            candidate_import_root=None,
        )
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir)
    problems: list[str] = []
    installed_package = Path(provenance["observed_path"]).parent
    tree = _git(binding.root, ["ls-tree", "-rz", "--name-only", f"{binding.candidate_sha}:src/agenttalk"], binary=True)
    if not isinstance(tree, bytes):
        raise GateBlock("git_failed", "expected binary Git file list")
    tracked = {os.fsdecode(name) for name in tree.split(b"\0") if name}
    files = {p.relative_to(installed_package) for p in installed_package.rglob("*") if p.is_file()}
    # Pip compiles installed Python modules. Allow only their own interpreter cache files.
    tag = "cpython-" + interpreter.requested.replace(".", "")
    caches = {p.parent / "__pycache__" / f"{p.stem}.{tag}.pyc" for p in files if p.suffix == ".py"}
    actual = {p.as_posix() for p in files - caches}
    expected = tracked | _WHEEL_PAGES
    for name in sorted(expected | actual):
        if name not in actual:
            problems.append(f"missing installed resource: {name}")
        elif name not in expected:
            problems.append(f"unexpected installed resource: {name}")
        elif name in tracked:
            source = source_root / "src" / "agenttalk" / name
            if not source.is_file() or source.read_bytes() != (installed_package / name).read_bytes():
                problems.append(f"installed resource differs from source: {name}")
        if problems:
            break
    outcome = run_command(
        check_id=check_id,
        argv=isolated_tool_argv(
            interpreter.path,
            "agenttalk",
            "--version",
        ),
        cwd=source_root,
        env=env,
        timeout_seconds=int(manifest["checks"]["wheel-contract"]["timeout_seconds"]),
        logs_dir=logs_dir,
    )
    record = _record_from_outcome(
        check_id,
        "wheel-contract",
        outcome,
        tool_path=str(interpreter.path),
        tool_version=interpreter.version,
        mode="wheel",
        python=interpreter.requested,
        import_provenance=provenance,
        runtime_environment=runtime_environment,
    )
    if problems:
        record = _change_record_failure(record, "wheel_resource_mismatch", "; ".join(problems))
    return record


# Exercise the installed CLI in a fresh directory. Init writes the bundled
# lessons to a new store. Search must read a real lesson back from that store.
_WHEEL_ROUNDTRIP = """
import contextlib, io, json
from agenttalk.cli import main

if main(["--root", ".", "init", "--agents", "reader"]):
    raise SystemExit("Could not initialize the test store")
output = io.StringIO()
with contextlib.redirect_stdout(output):
    if main(["--root", ".", "knowledge", "search", "--type", "lesson", "--json",
             "--limit", "1", "--", "pack.migration:"]):
        raise SystemExit("Could not search the test store")
rows = json.loads(output.getvalue())
if len(rows) != 1 or not rows[0]["key"].startswith("pack.migration:") or not rows[0]["body"].strip():
    raise SystemExit("No bundled migration lesson found in the test store")
print("Read back", rows[0]["key"])
"""


def _wheel_roundtrip(
    interpreter: InterpreterInfo, runtime: dict[str, Any], run_root: Path, env: dict[str, str], logs_dir: Path,
) -> dict[str, Any]:
    check_id = f"wheel-roundtrip-{_python_suffix(interpreter.requested)}"
    with tempfile.TemporaryDirectory(dir=run_root) as project:
        outcome = run_command(
            check_id=check_id, argv=[str(interpreter.path), "-I", "-c", _WHEEL_ROUNDTRIP],
            cwd=Path(project), env=env, timeout_seconds=60, logs_dir=logs_dir,
        )
    return _record_from_outcome(
        check_id, "wheel-roundtrip", outcome, tool_path=str(interpreter.path),
        tool_version=interpreter.version, mode="wheel", python=interpreter.requested,
        runtime_environment=runtime,
    )


def _prepare_wheel_test_environment(
    *,
    creator: InterpreterInfo,
    wheel: Path | None,
    root: Path,
    source_root: Path,
    env: dict[str, str],
    manifest: dict[str, Any],
    logs_dir: Path,
    install_evidence: dict[str, Any] | None = None,
) -> tuple[InterpreterInfo, dict[str, Any]]:
    if wheel is None:
        raise GateBlock("wheel_test_environment_failed", "package build did not produce a wheel")
    interpreter, proof = _create_isolated_venv(
        creator=creator,
        root=root,
        role="test",
        logs_dir=logs_dir,
    )
    index = manifest["checks"]["wheel-contract"]["dependency_index"]
    for label, requirement in (
        ("candidate", str(wheel)),
        ("pytest", manifest["checks"]["pytest"]["test_requirement"]),
        ("pytest-xdist", manifest["checks"]["pytest"]["xdist_requirement"]),
    ):
        outcome = run_command(
            check_id=f"wheel-test-install-{label}-{_python_suffix(creator.requested)}",
            argv=isolated_tool_argv(
                interpreter.path,
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "--no-cache-dir",
                "--index-url",
                index,
                requirement,
            ),
            cwd=source_root,
            env=env,
            timeout_seconds=int(manifest["checks"]["wheel-contract"]["timeout_seconds"]),
            logs_dir=logs_dir,
        )
        if outcome.status != "pass":
            raise GateBlock(
                "wheel_test_environment_failed",
                outcome.diagnostic or f"cannot install {label} into isolated wheel test environment",
            )
        if label == "candidate" and install_evidence is not None:
            install_evidence[creator.requested] = {
                "wheel_sha256": _sha256_file(wheel),
                "argv": list(outcome.argv),
                "exit_code": outcome.returncode,
                "python_path": str(interpreter.path),
                "log": {"path": str(outcome.log_path), "sha256": _sha256_file(outcome.log_path)},
            }
    consistency = run_command(
        check_id=f"wheel-test-pip-check-{_python_suffix(creator.requested)}",
        argv=isolated_tool_argv(interpreter.path, "pip", "check"),
        cwd=source_root,
        env=env,
        timeout_seconds=int(manifest["checks"]["wheel-contract"]["timeout_seconds"]),
        logs_dir=logs_dir,
    )
    if consistency.status != "pass":
        raise GateBlock(
            "wheel_test_environment_failed",
            consistency.diagnostic or "isolated wheel test environment has dependency conflicts",
        )
    return interpreter, proof


def _runtime_dependency_snapshot(
    *,
    interpreter: InterpreterInfo,
    source_root: Path,
    env: dict[str, str],
    output: Path,
    timeout_seconds: int,
    logs_dir: Path,
) -> Path:
    outcome = run_command(
        check_id=f"wheel-freeze-{_python_suffix(interpreter.requested)}",
        argv=isolated_tool_argv(interpreter.path, "pip", "freeze", "--exclude-editable"),
        cwd=source_root,
        env=env,
        timeout_seconds=timeout_seconds,
        logs_dir=logs_dir,
    )
    if outcome.status != "pass":
        raise GateBlock("wheel_dependency_snapshot_failed", outcome.diagnostic or "pip freeze failed")
    try:
        lines = outcome.log_path.read_text(encoding="utf-8", errors="strict").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise GateBlock("wheel_dependency_snapshot_failed", f"cannot read dependency snapshot: {exc}") from exc
    filtered = [
        line
        for line in lines
        if not re.match(r"(?i)^agenttalk(?:==|\s*@\s*)", line.strip())
    ]
    write_text(output, "\n".join(filtered) + ("\n" if filtered else ""), encoding="utf-8", newline="\n")
    return output


def _python_module_check(
    *,
    check_id: str,
    module: str,
    argv: Sequence[str],
    interpreter: InterpreterInfo,
    source_root: Path,
    env: dict[str, str],
    timeout_seconds: int,
    logs_dir: Path,
) -> dict[str, Any]:
    try:
        version = _probe_python_module(interpreter, module, source_root, logs_dir)
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir)
    outcome = run_command(
        check_id=check_id,
        argv=isolated_tool_argv(interpreter.path, module, *argv),
        cwd=source_root,
        env=env,
        timeout_seconds=timeout_seconds,
        logs_dir=logs_dir,
    )
    return _record_from_outcome(
        check_id,
        check_id,
        outcome,
        tool_path=str(interpreter.path),
        tool_version=version,
    )


def _executable_check(
    *,
    check_id: str,
    executable_name: str,
    argv: Sequence[str],
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
    logs_dir: Path,
) -> dict[str, Any]:
    try:
        executable, version = _probe_executable(executable_name, cwd, logs_dir)
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir)
    outcome = run_command(
        check_id=check_id,
        argv=[str(executable), *argv],
        cwd=cwd,
        env=env,
        timeout_seconds=timeout_seconds,
        logs_dir=logs_dir,
    )
    return _record_from_outcome(
        check_id,
        check_id,
        outcome,
        tool_path=str(executable),
        tool_version=version,
    )


def _pip_audit_check(
    *,
    interpreter: InterpreterInfo,
    source_root: Path,
    env: dict[str, str],
    manifest: dict[str, Any],
    requirements: Path | None,
    logs_dir: Path,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    check_id = "pip-audit"
    if requirements is None or not requirements.is_file():
        return _blocked_record(
            check_id,
            "resolved wheel dependency snapshot is unavailable",
            logs_dir,
        ), None
    try:
        version = _probe_python_module(interpreter, "pip_audit", source_root, logs_dir)
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir), None
    spec = manifest["checks"][check_id]
    outcome = run_command(
        check_id=check_id,
        argv=isolated_tool_argv(
            interpreter.path,
            "pip_audit",
            "--strict",
            "--no-deps",
            "--disable-pip",
            "--requirement",
            str(requirements),
        ),
        cwd=source_root,
        env=env,
        timeout_seconds=int(spec["timeout_seconds"]),
        logs_dir=logs_dir,
    )
    record = _record_from_outcome(
        check_id,
        check_id,
        outcome,
        tool_path=str(interpreter.path),
        tool_version=version,
    )
    artifact = {
        "path": str(requirements.resolve()),
        "filename": requirements.name,
        "sha256": _sha256_file(requirements),
        "size_bytes": requirements.stat().st_size,
    }
    return record, artifact


def run_static_checks(
    *,
    interpreter: InterpreterInfo,
    source_root: Path,
    candidate_root: Path,
    env: dict[str, str],
    manifest: dict[str, Any],
    required_ids: set[str],
    audit_requirements: Path | None,
    logs_dir: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    records: dict[str, dict[str, Any]] = {}
    artifacts: dict[str, dict[str, Any]] = {}
    external_inputs: list[dict[str, Any]] = []
    if "ruff" in required_ids:
        spec = manifest["checks"]["ruff"]
        records["ruff"] = _python_module_check(
            check_id="ruff",
            module="ruff",
            argv=["check", "--no-cache", *spec["paths"]],
            interpreter=interpreter,
            source_root=source_root,
            env=env,
            timeout_seconds=int(spec["timeout_seconds"]),
            logs_dir=logs_dir,
        )
    if "bandit" in required_ids:
        spec = manifest["checks"]["bandit"]
        records["bandit"] = _python_module_check(
            check_id="bandit",
            module="bandit",
            argv=["-r", *spec["paths"], "-x", ",".join(spec["exclude"])],
            interpreter=interpreter,
            source_root=source_root,
            env=env,
            timeout_seconds=int(spec["timeout_seconds"]),
            logs_dir=logs_dir,
        )
    if "gitleaks" in required_ids:
        spec = manifest["checks"]["gitleaks"]
        shallow = str(_git(candidate_root, ["rev-parse", "--is-shallow-repository"])).strip()
        if spec["require_full_history"] and shallow != "false":
            records["gitleaks"] = _blocked_record(
                "gitleaks", "full Git history is required for gitleaks", logs_dir
            )
        else:
            records["gitleaks"] = _executable_check(
                check_id="gitleaks",
                executable_name="gitleaks",
                argv=[
                    "git",
                    "--config",
                    str((source_root / spec["config"]).resolve()),
                    "--log-opts=--all",
                    "--redact",
                    "--no-color",
                    "--no-banner",
                    str(candidate_root.resolve()),
                ],
                cwd=candidate_root,
                env=_gitleaks_environment(candidate_root),
                timeout_seconds=int(spec["timeout_seconds"]),
                logs_dir=logs_dir,
            )
    if "pip-audit" in required_ids:
        record, artifact = _pip_audit_check(
            interpreter=interpreter,
            source_root=source_root,
            env=env,
            manifest=manifest,
            requirements=audit_requirements,
            logs_dir=logs_dir,
        )
        records["pip-audit"] = record
        if artifact is not None:
            artifacts["audit_requirements"] = artifact
        external_inputs.append(
            {
                "check_id": "pip-audit",
                "kind": "live-advisory-database",
                "locator": "PyPI advisory database",
                "mutable": True,
                "identity": "live-service-unversioned",
                "observed_at": _utc_now(),
            }
        )
    if "semgrep" in required_ids:
        spec = manifest["checks"]["semgrep"]
        argv = ["scan"]
        for config in spec["configs"]:
            argv.append(f"--config={config}")
            if config.startswith("p/"):
                external_inputs.append(
                    {
                        "check_id": "semgrep",
                        "kind": "live-rule-registry",
                        "locator": config,
                        "mutable": True,
                        "identity": "live-registry-unversioned",
                        "observed_at": _utc_now(),
                    }
                )
        argv.extend(["--error", "--timeout", str(spec["rule_timeout_seconds"])])
        records["semgrep"] = _executable_check(
            check_id="semgrep",
            executable_name="semgrep",
            argv=argv,
            cwd=source_root,
            env=env,
            timeout_seconds=int(spec["timeout_seconds"]),
            logs_dir=logs_dir,
        )
    if "zizmor" in required_ids:
        spec = manifest["checks"]["zizmor"]
        records["zizmor"] = _executable_check(
            check_id="zizmor",
            executable_name="zizmor",
            argv=spec["paths"],
            cwd=source_root,
            env=env,
            timeout_seconds=int(spec["timeout_seconds"]),
            logs_dir=logs_dir,
        )
    return records, artifacts, external_inputs


def _synthetic_record(
    *,
    check_id: str,
    status: str,
    reason_code: str | None,
    diagnostic: str,
    logs_dir: Path,
    argv: Sequence[str],
    tool_path: str,
    tool_version: str,
) -> dict[str, Any]:
    log_path = logs_dir / f"{check_id}.log"
    logs_dir.mkdir(parents=True, exist_ok=True)
    write_text(log_path, diagnostic + ("\n" if diagnostic else ""), encoding="utf-8", newline="\n")
    return {
        "id": check_id,
        "kind": check_id,
        "mode": None,
        "python": None,
        "required": True,
        "status": status,
        "argv": list(argv),
        "tool": {"path": tool_path, "version": tool_version},
        "exit_code": 0 if status == "pass" else 1,
        "duration_ms": 0,
        "reason_code": reason_code,
        "diagnostic": diagnostic,
        "log": {"path": str(log_path.resolve()), "sha256": _sha256_file(log_path)},
        "import_provenance": None,
        "runtime_environment": None,
    }


def _binding_record(
    check_id: str,
    binding: CandidateBinding,
    *,
    matches: bool,
    detail: str,
    logs_dir: Path,
) -> dict[str, Any]:
    try:
        git, version = _probe_executable("git", binding.root, logs_dir)
    except GateBlock as exc:
        return _blocked_record(check_id, exc.detail, logs_dir)
    status = "pass" if binding.clean and matches else "fail"
    diagnostic = detail
    if not binding.clean:
        dirty = list(binding.dirty_entries) + list(binding.in_progress)
        diagnostic = "candidate worktree is not clean: " + "; ".join(dirty[:20])
    return _synthetic_record(
        check_id=check_id,
        status=status,
        reason_code=None if status == "pass" else "candidate_binding_changed",
        diagnostic=diagnostic,
        logs_dir=logs_dir,
        argv=[str(git), "status", "--porcelain=v1", "--untracked-files=all"],
        tool_path=str(git),
        tool_version=version,
    )


def _same_binding(before: CandidateBinding, after: CandidateBinding) -> bool:
    return (
        before.candidate_sha == after.candidate_sha
        and before.candidate_tree == after.candidate_tree
        and before.manifest_git_blob == after.manifest_git_blob
        and before.manifest_sha256 == after.manifest_sha256
        and before.runner_git_blob == after.runner_git_blob
        and before.runner_module_sha256 == after.runner_module_sha256
    )


def _interpreter_row(
    requested: str, info: InterpreterInfo | None, problem: GateBlock | None = None
) -> dict[str, Any]:
    if info is None:
        return {
            "requested": requested,
            "path": "",
            "implementation": "",
            "version": problem.detail if problem is not None else "unavailable",
            "status": "missing",
        }
    return {
        "requested": requested,
        "path": str(info.path),
        "implementation": info.implementation,
        "version": info.version,
        "status": "pass",
    }


def _blockers_for_checks(checks: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "code": check["reason_code"] or check["status"],
            "check_id": check["id"],
            "detail": check["diagnostic"] or f"{check['id']} did not pass",
        }
        for check in checks
        if check["status"] != "pass"
    ]


@dataclass(frozen=True)
class GateRunResult:
    exit_code: int
    evidence_path: Path
    evidence_sha256: str
    artifact: dict[str, Any]
    run_root: Path | None = None


def _external_location(
    path: Path,
    *,
    candidate_root: Path,
    store_root: Path | None,
    label: str,
) -> Path:
    resolved = _ensure_external(path, candidate_root, store_root, label)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return resolved


def _default_external_base(candidate_root: Path, store_root: Path | None) -> Path:
    base = Path(tempfile.gettempdir()).resolve()
    return _ensure_external(base, candidate_root, store_root, "system temp directory")


def _pr_only() -> bool:
    return os.environ.get("GITHUB_EVENT_NAME") == "pull_request" and (
        os.environ.get("AGENTTALK_DEV_GATE_PR_ONLY") == "true"
    )


def _requested_minors(
    manifest: dict[str, Any], profile: str, ci_leg: str | None
) -> tuple[str, str | None, list[str]]:
    if ci_leg is None:
        return "local", None, list(manifest["profiles"][profile]["local"]["python_minors"])
    leg = parse_ci_leg(ci_leg, manifest, profile)
    return "ci-leg", leg, [leg.split("/", 1)[1]]


def _module_blob_sha256(binding: CandidateBinding) -> str:
    return binding.runner_module_sha256


def _export_phase(binding: CandidateBinding, run_root: Path, phase: str) -> Path:
    if phase not in {"source", "package", "wheel", "static"}:
        raise GateBlock("phase_invalid", f"unknown gate phase {phase!r}")
    destination = run_root / f"candidate-{phase}"
    export_candidate(binding, destination)
    return destination


def execute_gate(
    *,
    root: Path,
    profile: str = DEFAULT_PROFILE,
    ci_leg: str | None = None,
    evidence_path: Path | None = None,
    temp_base: Path | None = None,
    python_overrides: dict[str, Path] | None = None,
    trial_mode: str | None = None,
    trial_installs: dict[str, Any] | None = None,
    part: str | None = None,
    on_run_root: Callable[[Path], None] | None = None,
) -> GateRunResult:
    """Execute one local precheck, one explicitly named CI matrix leg, or one part of a Windows leg."""

    started_at = _utc_now()
    run_id = uuid.uuid4().hex
    candidate_root = root.resolve()
    binding = capture_candidate_binding(candidate_root)
    manifest = load_bound_manifest(binding)
    if profile not in manifest["profiles"]:
        raise GateBlock("profile_unknown", f"unknown profile {profile!r}")
    scope, normalized_leg, minors = _requested_minors(manifest, profile, ci_leg)
    if trial_mode is not None and (
        trial_mode not in REQUIRED_MODES or normalized_leg is None or not normalized_leg.startswith("windows/")
    ):
        raise GateBlock("trial_partition_invalid", "trial modes require a declared Windows CI leg")
    part_group = None
    run_mode = trial_mode
    if part is not None:
        if trial_mode is not None:
            raise GateBlock("ci_part_invalid", "a trial mode and a part cannot be combined")
        run_mode, part_group = parse_ci_part(part, manifest, normalized_leg)
    if normalized_leg is not None:
        expected_os = normalized_leg.split("/", 1)[0]
        observed_os = _platform_label()
        if expected_os != observed_os:
            raise GateBlock(
                "ci_leg_platform_mismatch",
                f"declared leg {normalized_leg} is running on {observed_os}",
            )

    configured_store = os.environ.get("AGENTTALK_ROOT")
    store_root = Path(configured_store).resolve() if configured_store else None
    external_base = _ensure_external(
        (temp_base or _default_external_base(candidate_root, store_root)).resolve(),
        candidate_root,
        store_root,
        "gate temp root",
    )
    external_base.mkdir(parents=True, exist_ok=True)
    run_root = Path(tempfile.mkdtemp(prefix="agenttalk-dev-gate-", dir=str(external_base))).resolve()
    if on_run_root is not None:
        on_run_root(run_root)
    _ensure_external(run_root, candidate_root, store_root, "gate run directory")
    logs_dir = run_root / "logs"
    dist_root = run_root / "dist"
    output_path = evidence_path
    if output_path is None:
        output_path = external_base / f"agenttalk-dev-gate-{binding.candidate_sha[:12]}-{run_id}.json"
    output_path = _external_location(
        output_path,
        candidate_root=candidate_root,
        store_root=store_root,
        label="evidence path",
    )

    version = _committed_version(candidate_root)
    required_ids = required_check_ids(
        manifest,
        profile,
        execution_scope=scope,
        ci_leg=normalized_leg,
        part=part,
    )
    required_set = set(required_ids)
    checks_by_id: dict[str, dict[str, Any]] = {}
    artifacts: dict[str, dict[str, Any]] = {}
    external_inputs: list[dict[str, Any]] = []
    checks_by_id["git-binding"] = _binding_record(
        "git-binding",
        binding,
        matches=True,
        detail="candidate SHA, tree, committed manifest/runner, and clean worktree captured",
        logs_dir=logs_dir,
    )

    interpreters: dict[str, InterpreterInfo] = {}
    interpreter_rows: list[dict[str, Any]] = []
    overrides = python_overrides or {}
    if binding.clean:
        for minor in minors:
            try:
                info = resolve_interpreters([minor], overrides, run_root, logs_dir)[0]
            except GateBlock as exc:
                interpreter_rows.append(_interpreter_row(minor, None, exc))
            else:
                interpreters[minor] = info
                interpreter_rows.append(_interpreter_row(minor, info))
    else:
        problem = GateBlock("candidate_dirty", "candidate worktree is not clean")
        interpreter_rows.extend(_interpreter_row(minor, None, problem) for minor in minors)

    base_env = _base_env(run_root)
    execution_problem: str | None = None
    if not binding.clean:
        execution_problem = "candidate worktree must be clean before any gate check runs"

    if execution_problem is None:
        try:
            source_root = _export_phase(binding, run_root, "source")
            source_env = source_environment(base_env, source_root)
            for minor in minors:
                if run_mode == "wheel":
                    continue
                interpreter = interpreters.get(minor)
                if interpreter is None:
                    continue
                check_id = f"pytest-source-{_python_suffix(minor)}"
                checks_by_id[check_id] = _run_pytest_mode(
                    mode="source",
                    interpreter=interpreter,
                    source_root=source_root,
                    import_root=source_root / "src",
                    env=source_env,
                    expected_version=version,
                    manifest=manifest,
                    basetemp=run_root / f"pt-s-{_python_suffix(minor)}",
                    logs_dir=logs_dir,
                    windows_groups=normalized_leg is not None and normalized_leg.startswith("windows/"),
                    only_group=part_group,
                )

            if run_mode != "source":
                build_interpreter = next((interpreters[minor] for minor in minors if minor in interpreters), None)
                wheel: Path | None = None
                package_root = _export_phase(binding, run_root, "package")
                package_env = dict(base_env)
                if build_interpreter is None:
                    checks_by_id["package-build"] = _blocked_record(
                        "package-build", "no required interpreter is available", logs_dir
                    )
                else:
                    build_record, package_artifacts, wheel = run_package_build(
                        interpreter=build_interpreter,
                        package_root=package_root,
                        out_dir=dist_root,
                        env=package_env,
                        manifest=manifest,
                        logs_dir=logs_dir,
                    )
                    checks_by_id["package-build"] = build_record
                    artifacts.update(package_artifacts)

                wheel_source_root = _export_phase(binding, run_root, "wheel")
                wheel_source_env = dict(base_env)
                dependency_snapshots: dict[str, Path] = {}
                for minor in minors:
                    creator = interpreters.get(minor)
                    if creator is None:
                        continue
                    wheel_test_id = f"pytest-wheel-{_python_suffix(minor)}"
                    install_id = f"wheel-install-{_python_suffix(minor)}"
                    dependency_id = f"wheel-dependency-check-{_python_suffix(minor)}"
                    contract_id = f"wheel-contract-{_python_suffix(minor)}"
                    try:
                        runtime_interpreter, runtime_proof = _create_isolated_venv(
                            creator=creator,
                            root=run_root / f"runtime-{_python_suffix(minor)}",
                            role="runtime",
                            logs_dir=logs_dir,
                        )
                    except GateBlock as exc:
                        checks_by_id[install_id] = _blocked_record(install_id, exc.detail, logs_dir)
                        checks_by_id[dependency_id] = _blocked_record(dependency_id, exc.detail, logs_dir)
                        checks_by_id[contract_id] = _blocked_record(contract_id, exc.detail, logs_dir)
                        checks_by_id[wheel_test_id] = _blocked_record(wheel_test_id, exc.detail, logs_dir)
                        continue
                    install = _install_wheel(
                        interpreter=runtime_interpreter,
                        runtime_environment=runtime_proof,
                        wheel=wheel,
                        source_root=wheel_source_root,
                        env=wheel_source_env,
                        manifest=manifest,
                        logs_dir=logs_dir,
                    )
                    checks_by_id[install_id] = install
                    if install["status"] == "pass":
                        external_inputs.append(
                            {
                                "check_id": install_id,
                                "kind": "live-package-index",
                                "locator": manifest["checks"]["wheel-contract"]["dependency_index"],
                                "mutable": True,
                                "identity": "live-service-unversioned",
                                "observed_at": _utc_now(),
                            }
                        )
                    dependency = _wheel_dependency_check(
                        interpreter=runtime_interpreter,
                        runtime_environment=runtime_proof,
                        source_root=wheel_source_root,
                        env=wheel_source_env,
                        install_record=install,
                        timeout_seconds=int(
                            manifest["checks"]["wheel-contract"]["timeout_seconds"]
                        ),
                        logs_dir=logs_dir,
                    )
                    checks_by_id[dependency_id] = dependency
                    contract = _wheel_contract(
                        binding=binding,
                        interpreter=runtime_interpreter,
                        runtime_environment=runtime_proof,
                        source_root=wheel_source_root,
                        env=wheel_source_env,
                        expected_version=version,
                        manifest=manifest,
                        install_record=install,
                        logs_dir=logs_dir,
                    )
                    checks_by_id[contract_id] = contract
                    if dependency["status"] == "pass":
                        try:
                            dependency_snapshots[minor] = _runtime_dependency_snapshot(
                                interpreter=runtime_interpreter,
                                source_root=wheel_source_root,
                                env=wheel_source_env,
                                output=run_root / f"audit-requirements-{_python_suffix(minor)}.txt",
                                timeout_seconds=int(
                                    manifest["checks"]["wheel-contract"]["timeout_seconds"]
                                ),
                                logs_dir=logs_dir,
                            )
                        except GateBlock as exc:
                            checks_by_id[dependency_id] = _change_record_failure(
                                dependency,
                                exc.code,
                                exc.detail,
                            )
                    if part == "package":
                        if install["status"] == "pass":
                            trip = _wheel_roundtrip(
                                runtime_interpreter, runtime_proof, run_root, wheel_source_env, logs_dir,
                            )
                            checks_by_id[trip["id"]] = trip
                        continue
                    try:
                        test_interpreter, test_proof = _prepare_wheel_test_environment(
                            creator=creator,
                            wheel=wheel,
                            root=run_root / f"test-{_python_suffix(minor)}",
                            source_root=wheel_source_root,
                            env=wheel_source_env,
                            manifest=manifest,
                            logs_dir=logs_dir,
                            **({"install_evidence": trial_installs} if trial_mode == "wheel" else {}),
                        )
                    except GateBlock as exc:
                        checks_by_id[wheel_test_id] = _blocked_record(wheel_test_id, exc.detail, logs_dir)
                    else:
                        checks_by_id[wheel_test_id] = _run_pytest_mode(
                            mode="wheel",
                            interpreter=test_interpreter,
                            source_root=wheel_source_root,
                            import_root=Path(test_proof["prefix"]),
                            env=wheel_source_env,
                            expected_version=version,
                            manifest=manifest,
                            basetemp=run_root / f"pt-w-{_python_suffix(minor)}",
                            logs_dir=logs_dir,
                            runtime_environment=test_proof,
                            windows_groups=normalized_leg is not None and normalized_leg.startswith("windows/"),
                            only_group=part_group,
                        )
                        if checks_by_id[wheel_test_id]["status"] == "pass":
                            external_inputs.append(
                                {
                                    "check_id": wheel_test_id,
                                    "kind": "live-package-index",
                                    "locator": manifest["checks"]["wheel-contract"]["dependency_index"],
                                    "mutable": True,
                                    "identity": "live-service-unversioned",
                                    "observed_at": _utc_now(),
                                }
                            )

            static_interpreter = next(
                (interpreters[minor] for minor in reversed(minors) if minor in interpreters),
                None,
            )
            static_ids = required_set & {"ruff", "bandit", "gitleaks", "pip-audit", "semgrep", "zizmor"}
            static_root = _export_phase(binding, run_root, "static")
            static_env = dict(base_env)
            if static_ids and static_interpreter is None:
                for check_id in static_ids:
                    checks_by_id[check_id] = _blocked_record(
                        check_id, "no interpreter is available for static checks", logs_dir
                    )
            elif static_ids and static_interpreter is not None:
                static_records, static_artifacts, observed_external = run_static_checks(
                    interpreter=static_interpreter,
                    source_root=static_root,
                    candidate_root=candidate_root,
                    env=static_env,
                    manifest=manifest,
                    required_ids=static_ids,
                    audit_requirements=dependency_snapshots.get(static_interpreter.requested),
                    logs_dir=logs_dir,
                )
                checks_by_id.update(static_records)
                artifacts.update(static_artifacts)
                external_inputs.extend(observed_external)
        except (GateBlock, OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
            execution_problem = f"gate execution aborted safely: {exc}"

    try:
        final_binding = capture_candidate_binding(candidate_root)
    except GateBlock as exc:
        final_binding = None
        checks_by_id["final-binding"] = _blocked_record("final-binding", exc.detail, logs_dir)
    else:
        checks_by_id["final-binding"] = _binding_record(
            "final-binding",
            final_binding,
            matches=_same_binding(binding, final_binding),
            detail="candidate SHA, tree, manifest, runner, and cleanliness remained stable",
            logs_dir=logs_dir,
        )

    for check_id in required_ids:
        if check_id not in checks_by_id:
            checks_by_id[check_id] = _blocked_record(
                check_id,
                execution_problem or "a required interpreter or predecessor is unavailable",
                logs_dir,
            )
    checks = [checks_by_id[check_id] for check_id in required_ids]
    blockers = _blockers_for_checks(checks)
    clean_after = final_binding.clean if final_binding is not None else False
    head_stable = final_binding is not None and _same_binding(binding, final_binding)
    verdict = "pass" if not blockers and binding.clean and clean_after and head_stable else "block"
    pr_leg = scope == "ci-leg" and (part == "package" or _pr_only())
    artifact = {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": ARTIFACT_TYPE,
        "run_id": run_id,
        "started_at": started_at,
        "finished_at": _utc_now(),
        "profile": profile,
        "verdict": verdict,
        "complete": scope == "local",
        "execution_scope": "ci-pr-leg" if pr_leg else scope,
        "ci_leg": normalized_leg,
        **({"part": part} if part is not None else {}),
        "subject": {
            "candidate_sha": binding.candidate_sha,
            "candidate_tree": binding.candidate_tree,
            "version": version,
            "clean_before": binding.clean,
            "clean_after": clean_after,
            "head_stable": head_stable,
        },
        "manifest": {
            "path": DEFAULT_MANIFEST,
            "schema_version": manifest["schema_version"],
            "git_blob_id": binding.manifest_git_blob,
            "sha256": binding.manifest_sha256,
            "logical_plan_sha256": logical_plan_digest(manifest, profile),
        },
        "authority": {
            "declared_required_ci_matrix": expected_ci_legs(manifest, profile, pr_only=pr_leg),
            "local_interpreters": list(manifest["profiles"][profile]["local"]["python_minors"]),
            "ci_aggregate_authoritative": not pr_leg,
            "ci_native_exceptions": manifest["ci_native_exceptions"],
        },
        "runner": {
            "agenttalk_version": __version__,
            "module_path": "src/agenttalk/dev_gate.py",
            "git_blob_id": binding.runner_git_blob,
            "module_sha256": _module_blob_sha256(binding),
            "os": _platform_label(),
            "architecture": platform.machine() or "unknown",
        },
        "isolation": {
            "temp_outside_candidate": not _is_within(run_root, candidate_root),
            "temp_outside_store": store_root is None or not _is_within(run_root, store_root),
            "pytest_cache_disabled": True,
            "bytecode_disabled": True,
            "phase_isolated_exports": True,
            "pip_configuration_disabled": True,
            "child_path_sanitized": True,
        },
        "interpreters": interpreter_rows,
        "required_check_ids": required_ids,
        "checks": checks,
        "artifacts": artifacts,
        "external_inputs": external_inputs,
        "blockers": blockers,
        "summary": {
            "required": len(checks),
            "passed": sum(check["status"] == "pass" for check in checks),
            "blocked": sum(check["status"] != "pass" for check in checks),
        },
    }
    digest = write_run_evidence(output_path, artifact, manifest)
    return GateRunResult(
        exit_code=0 if verdict == "pass" else 1,
        evidence_path=output_path,
        evidence_sha256=digest,
        artifact=artifact,
        run_root=run_root,
    )


def validate_aggregate_artifact(
    artifact: Any,
    manifest: dict[str, Any],
    *,
    current_binding: CandidateBinding | None = None,
    pr_only: bool = False,
    suite_once: bool = False,
) -> dict[str, Any]:
    record = _require_object(artifact, "aggregate")
    required = {
        "schema_version",
        "artifact_type",
        "run_id",
        "started_at",
        "finished_at",
        "profile",
        "verdict",
        "complete",
        "execution_scope",
        "subject",
        "manifest",
        "authority",
        "legs",
        "blockers",
    }
    _require_artifact_fields(record, required, "aggregate")
    if (
        not isinstance(record["schema_version"], int)
        or isinstance(record["schema_version"], bool)
        or record["schema_version"] != SCHEMA_VERSION
        or record["artifact_type"] != AGGREGATE_ARTIFACT_TYPE
        or record["execution_scope"] != ("ci-pr-aggregate" if pr_only else "ci-aggregate")
        or record["profile"] != DEFAULT_PROFILE
        or not isinstance(record["verdict"], str)
        or record["verdict"] not in {"pass", "block"}
        or not isinstance(record["complete"], bool)
        or not _is_nonempty_string(record["run_id"])
        or not _valid_timestamp(record["started_at"])
        or not _valid_timestamp(record["finished_at"])
    ):
        raise GateBlock("evidence_schema_invalid", "aggregate header is invalid")
    subject = _require_object(record["subject"], "aggregate.subject")
    _require_artifact_fields(
        subject,
        {"candidate_sha", "candidate_tree", "version", "clean_before", "clean_after", "head_stable"},
        "aggregate.subject",
    )
    if (
        not _is_hash(subject["candidate_sha"], 40, 64)
        or not _is_hash(subject["candidate_tree"], 40, 64)
        or not _is_nonempty_string(subject["version"])
        or any(
            not isinstance(subject[field], bool)
            for field in ("clean_before", "clean_after", "head_stable")
        )
    ):
        raise GateBlock("evidence_schema_invalid", "aggregate subject hashes are malformed")
    manifest_record = _require_object(record["manifest"], "aggregate.manifest")
    _require_artifact_fields(
        manifest_record,
        {"path", "schema_version", "git_blob_id", "sha256", "logical_plan_sha256"},
        "aggregate.manifest",
    )
    if (
        manifest_record["path"] != DEFAULT_MANIFEST
        or not isinstance(manifest_record["schema_version"], int)
        or isinstance(manifest_record["schema_version"], bool)
        or manifest_record["schema_version"] != SCHEMA_VERSION
        or not _is_hash(manifest_record["git_blob_id"], 40, 64)
        or not _is_hash(manifest_record["sha256"], 64)
        or not _is_hash(manifest_record["logical_plan_sha256"], 64)
        or manifest_record["logical_plan_sha256"] != logical_plan_digest(manifest, record["profile"])
    ):
        raise GateBlock("evidence_binding_mismatch", "aggregate manifest binding is invalid")
    authority = _require_object(record["authority"], "aggregate.authority")
    _require_artifact_fields(
        authority,
        {"declared_required_ci_matrix", "local_interpreters", "ci_aggregate_authoritative", "ci_native_exceptions"},
        "aggregate.authority",
    )
    expected = expected_ci_legs(manifest, record["profile"], pr_only=pr_only)
    authoritative = not pr_only
    if (
        authority["declared_required_ci_matrix"] != expected
        or authority["local_interpreters"] != list(REQUIRED_LOCAL_PYTHONS)
        or authority["ci_aggregate_authoritative"] is not authoritative
        or authority["ci_native_exceptions"] != manifest["ci_native_exceptions"]
    ):
        raise GateBlock("evidence_binding_mismatch", "aggregate authority declaration is invalid")
    # Keep unexpected versions visible in blocked reports.
    allowed = expected if record["complete"] else expected_ci_legs(manifest, record["profile"])
    legs = _require_list(record["legs"], "aggregate.legs")
    leg_ids: list[str] = []
    for index, leg in enumerate(legs):
        item = _require_object(leg, f"aggregate.legs[{index}]")
        _require_artifact_fields(
            item,
            {"ci_leg", "run_id", "verdict", "artifact_sha256", "pytest_group_times_ms", "pytest_collection_times_ms"}
            | ({"part"} & set(item)),
            f"aggregate.legs[{index}]",
        )
        if (
            not isinstance(item["ci_leg"], str)
            or item["ci_leg"] not in allowed
            or not _is_nonempty_string(item["run_id"])
            or not isinstance(item["verdict"], str)
            or item["verdict"] not in {"pass", "block"}
        ):
            raise GateBlock("evidence_schema_invalid", f"aggregate.legs[{index}] is invalid")
        if not _is_hash(item["artifact_sha256"], 64):
            raise GateBlock("evidence_schema_invalid", f"aggregate.legs[{index}] digest is malformed")
        # Rows written before #378's parts have no "part" field: they stand for a whole leg.
        part = item.get("part")
        windows = item["ci_leg"].startswith("windows/") and part != "package"
        if part is not None:
            try:
                part_mode, part_group = parse_ci_part(part, manifest, item["ci_leg"])
            except GateBlock as exc:
                raise GateBlock("evidence_schema_invalid", f"aggregate.legs[{index}]: {exc.detail}") from exc
        suffix = _python_suffix(item["ci_leg"].split("/")[1])
        expected_modes = (
            {f"pytest-{part_mode}-{suffix}"} if part is not None and windows
            else {f"pytest-{mode}-{suffix}" for mode in REQUIRED_MODES} if windows and part is None
            else set()
        )
        expected_groups = {part_group} if part is not None else set(WINDOWS_GROUPS)
        times = _require_object(item["pytest_group_times_ms"], "aggregate pytest group times")
        if not set(times).issubset(expected_modes) or (item["verdict"] == "pass" and set(times) != expected_modes):
            raise GateBlock("evidence_schema_invalid", "aggregate pytest group times are incomplete")
        for groups in times.values():
            row = _require_object(groups, "aggregate pytest group times")
            if set(row) != expected_groups or any(type(value) is not int or value < 0 for value in row.values()):
                raise GateBlock("evidence_schema_invalid", "aggregate pytest group times are malformed")
        collection_times = _require_object(item["pytest_collection_times_ms"], "aggregate collection times")
        if set(collection_times) != set(times):
            raise GateBlock("evidence_schema_invalid", "aggregate collection times are incomplete")
        for phases in collection_times.values():
            row = _require_object(phases, "aggregate collection times")
            if set(row) != {"full", *expected_groups} or any(
                not (value is None and item["verdict"] != "pass") and (type(value) is not int or value < 0)
                for value in row.values()
            ):
                raise GateBlock("evidence_schema_invalid", "aggregate collection times are malformed")
        leg_ids.append(ci_input_label(item["ci_leg"], part))
    if len(leg_ids) != len(set(leg_ids)):
        raise GateBlock("evidence_cardinality_invalid", "aggregate contains duplicate legs")
    blockers = _require_list(record["blockers"], "aggregate.blockers")
    for index, blocker in enumerate(blockers):
        item = _require_object(blocker, f"aggregate.blockers[{index}]")
        _require_artifact_fields(item, {"code", "check_id", "detail"}, f"aggregate.blockers[{index}]")
        if not all(_is_nonempty_string(item[field]) for field in ("code", "check_id", "detail")):
            raise GateBlock("evidence_schema_invalid", f"aggregate.blockers[{index}] is invalid")
    if record["complete"]:
        inputs = expected_ci_inputs(manifest, record["profile"], pr_only=pr_only, suite_once=suite_once)
        if leg_ids != [ci_input_label(leg, part) for leg, part in inputs]:
            raise GateBlock("evidence_cardinality_invalid", "complete aggregate lacks the exact ordered CI matrix")
        should_pass = all(leg["verdict"] == "pass" for leg in legs)
        if (record["verdict"] == "pass") != should_pass or (should_pass and blockers):
            raise GateBlock("evidence_false_pass", "aggregate verdict does not match its legs")
    elif record["verdict"] != "block" or not blockers:
        raise GateBlock("evidence_false_pass", "incomplete aggregate must block with a reason")
    if current_binding is not None:
        if record["complete"] and not current_binding.clean:
            raise GateBlock("aggregate_checkout_dirty", "current checkout is not clean")
        comparisons = {
            "candidate_sha": current_binding.candidate_sha,
            "candidate_tree": current_binding.candidate_tree,
            "version": _committed_version(current_binding.root),
        }
        if any(subject[field] != value for field, value in comparisons.items()):
            raise GateBlock("aggregate_binding_mismatch", "aggregate subject does not match current checkout")
        if (
            manifest_record["git_blob_id"] != current_binding.manifest_git_blob
            or manifest_record["sha256"] != current_binding.manifest_sha256
        ):
            raise GateBlock("aggregate_binding_mismatch", "aggregate manifest does not match current checkout")
    return record


def write_aggregate_evidence(
    path: Path,
    artifact: dict[str, Any],
    manifest: dict[str, Any],
    *,
    current_binding: CandidateBinding,
    pr_only: bool = False,
    suite_once: bool = False,
) -> str:
    validate_aggregate_artifact(artifact, manifest, current_binding=current_binding,
                                pr_only=pr_only, suite_once=suite_once)
    payload = json.dumps(artifact, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    try:
        write_text(path, payload, encoding="utf-8", newline="\n")
        raw = path.read_bytes()
        loaded = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateBlock("evidence_write_failed", f"cannot write aggregate evidence {path}: {exc}") from exc
    if raw != payload.encode("utf-8"):
        raise GateBlock("evidence_roundtrip_mismatch", "aggregate evidence bytes changed during write")
    validate_aggregate_artifact(loaded, manifest, current_binding=current_binding,
                                pr_only=pr_only, suite_once=suite_once)
    return sha256_bytes(raw)


def _aggregate_failure(
    *,
    manifest: dict[str, Any],
    profile: str,
    binding: CandidateBinding,
    version: str,
    started_at: str,
    problem: GateBlock,
    legs: list[dict[str, Any]],
    stable: bool,
    pr_only: bool,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "artifact_type": AGGREGATE_ARTIFACT_TYPE,
        "run_id": uuid.uuid4().hex,
        "started_at": started_at,
        "finished_at": _utc_now(),
        "profile": profile,
        "verdict": "block",
        "complete": False,
        "execution_scope": "ci-pr-aggregate" if pr_only else "ci-aggregate",
        "subject": {
            "candidate_sha": binding.candidate_sha,
            "candidate_tree": binding.candidate_tree,
            "version": version,
            "clean_before": binding.clean,
            "clean_after": stable,
            "head_stable": stable,
        },
        "manifest": {
            "path": DEFAULT_MANIFEST,
            "schema_version": manifest["schema_version"],
            "git_blob_id": binding.manifest_git_blob,
            "sha256": binding.manifest_sha256,
            "logical_plan_sha256": logical_plan_digest(manifest, profile),
        },
        "authority": {
            "declared_required_ci_matrix": expected_ci_legs(manifest, profile, pr_only=pr_only),
            "local_interpreters": list(manifest["profiles"][profile]["local"]["python_minors"]),
            "ci_aggregate_authoritative": not pr_only,
            "ci_native_exceptions": manifest["ci_native_exceptions"],
        },
        "legs": legs,
        "blockers": [{"code": problem.code, "check_id": "aggregate", "detail": problem.detail}],
    }


def execute_aggregate(
    *,
    root: Path,
    input_root: Path,
    profile: str = DEFAULT_PROFILE,
    evidence_path: Path | None = None,
    temp_base: Path | None = None,
) -> GateRunResult:
    """Aggregate the exact declared CI matrix and bind it to the current checkout."""

    started_at = _utc_now()
    candidate_root = root.resolve()
    binding = capture_candidate_binding(candidate_root)
    manifest = load_bound_manifest(binding)
    version = _committed_version(candidate_root)
    configured_store = os.environ.get("AGENTTALK_ROOT")
    store_root = Path(configured_store).resolve() if configured_store else None
    external_base = _ensure_external(
        (temp_base or _default_external_base(candidate_root, store_root)).resolve(),
        candidate_root,
        store_root,
        "gate temp root",
    )
    external_base.mkdir(parents=True, exist_ok=True)
    output_path = evidence_path or (
        external_base / f"agenttalk-dev-gate-aggregate-{binding.candidate_sha[:12]}-{uuid.uuid4().hex}.json"
    )
    output_path = _external_location(
        output_path,
        candidate_root=candidate_root,
        store_root=store_root,
        label="aggregate evidence path",
    )
    # Only a PR with a base declaration can use the smaller set. Releases always require every version.
    pr_only = _pr_only()
    suite_once = pr_only and os.environ.get("AGENTTALK_DEV_GATE_SUITE_ONCE") == "true"
    input_dir = input_root.resolve()
    files = sorted(path for path in input_dir.rglob("*.json") if path.resolve() != output_path)
    artifacts: list[dict[str, Any]] = []
    digests: dict[str, str] = {}
    bundle_roots: dict[str, Path] = {}
    observed_legs: list[dict[str, Any]] = []
    problem: GateBlock | None = None
    if not files:
        problem = GateBlock("aggregate_missing_evidence", f"no JSON evidence found under {input_dir}")
    for path in files:
        if problem is not None:
            break
        try:
            raw = path.read_bytes()
            artifact = json.loads(raw.decode("utf-8"))
            validated = validate_run_artifact(artifact, manifest, bundle_root=path.parent)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, GateBlock) as exc:
            detail = exc.detail if isinstance(exc, GateBlock) else str(exc)
            problem = GateBlock("aggregate_input_invalid", f"{path}: {detail}")
            break
        leg = _artifact_label(validated)
        if leg in digests:
            problem = GateBlock("aggregate_duplicate_leg", f"duplicate CI leg {leg}")
            break
        digest = sha256_bytes(raw)
        digests[leg] = digest
        bundle_roots[leg] = path.parent
        artifacts.append(validated)
        observed_legs.append(_aggregate_row(validated, digest))
    if problem is None:
        try:
            artifact = aggregate_leg_artifacts(
                manifest,
                profile,
                artifacts,
                binding,
                input_sha256_by_leg=digests,
                bundle_roots=bundle_roots,
                pr_only=pr_only,
                suite_once=suite_once,
            )
        except GateBlock as exc:
            problem = exc
    try:
        final_binding = capture_candidate_binding(candidate_root)
        stable = final_binding.clean and _same_binding(binding, final_binding)
    except GateBlock as exc:
        final_binding = binding
        stable = False
        if problem is None:
            problem = exc
    if problem is None and not stable:
        problem = GateBlock("aggregate_binding_changed", "checkout changed while aggregating evidence")
    if problem is not None:
        artifact = _aggregate_failure(
            manifest=manifest,
            profile=profile,
            binding=binding,
            version=version,
            started_at=started_at,
            problem=problem,
            legs=observed_legs,
            pr_only=pr_only,
            stable=stable,
        )
    else:
        artifact["started_at"] = started_at
        artifact["finished_at"] = _utc_now()
    digest = write_aggregate_evidence(
        output_path,
        artifact,
        manifest,
        current_binding=binding,
        pr_only=pr_only,
        suite_once=suite_once,
    )
    return GateRunResult(
        exit_code=0 if artifact["verdict"] == "pass" else 1,
        evidence_path=output_path,
        evidence_sha256=digest,
        artifact=artifact,
    )


def reenter_candidate_source(root: Path, argv: Sequence[str]) -> int | None:
    """Re-exec once from a committed export, never from mutable checkout bytes."""

    candidate_root = root.resolve()
    observed_module = Path(__file__).resolve()
    committed_src_text = os.environ.get("AGENTTALK_DEV_GATE_COMMITTED_SRC")
    if committed_src_text:
        committed_src = Path(committed_src_text).resolve()
        binding = capture_candidate_binding(candidate_root)
        if _is_within(committed_src, candidate_root) or not _is_within(observed_module, committed_src):
            raise GateBlock(
                "candidate_source_reentry_failed",
                f"re-entered process imported {observed_module}, expected under external {committed_src}",
            )
        try:
            observed_blob = _git_hash_worktree_bytes(
                candidate_root,
                "src/agenttalk/dev_gate.py",
                observed_module.read_bytes(),
            )
        except OSError as exc:
            raise GateBlock("candidate_source_reentry_failed", f"cannot hash executing runner: {exc}") from exc
        if observed_blob != binding.runner_git_blob:
            raise GateBlock(
                "candidate_source_reentry_failed",
                "executing runner does not clean-filter to the HEAD blob",
            )
        return None

    binding = capture_candidate_binding(candidate_root)
    configured_store = os.environ.get("AGENTTALK_ROOT")
    store_root = Path(configured_store).resolve() if configured_store else None
    external_base = _default_external_base(candidate_root, store_root)
    external_base.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    for key in ("PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "VIRTUAL_ENV", "CONDA_PREFIX"):
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        with tempfile.TemporaryDirectory(
            prefix="agenttalk-dev-gate-bootstrap-", dir=str(external_base)
        ) as bootstrap_text:
            bootstrap_root = Path(bootstrap_text).resolve()
            committed_root = bootstrap_root / "candidate"
            export_candidate(binding, committed_root)
            committed_src = (committed_root / "src").resolve()
            env["PYTHONPATH"] = str(committed_src)
            env["AGENTTALK_DEV_GATE_COMMITTED_SRC"] = str(committed_src)
            # Re-entry uses this interpreter with a fixed module argv; shell execution is disabled.
            # argv is the gate's own pinned/validated command line (-I isolated, no shell), not
            # tainted env input; suppress the semgrep tainted-env sink (anchored on the argv list)
            # to match the nosec on the call above.
            completed = subprocess.run(  # nosec B603
                [  # nosemgrep
                    sys.executable,
                    "-I",
                    "-c",
                    _ISOLATED_SOURCE_LAUNCHER,
                    str(committed_src),
                    "dev-gate",
                    *argv,
                ],
                cwd=candidate_root,
                env=env,
                check=False,
            )
    except OSError as exc:
        raise GateBlock("candidate_source_reentry_failed", str(exc)) from exc
    return completed.returncode
