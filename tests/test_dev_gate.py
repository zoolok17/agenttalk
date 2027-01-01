from __future__ import annotations

import copy
import json
import os
import platform
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import dev_gate
from agenttalk.cli import build_parser, cmd_dev_gate


def _manifest() -> dict:
    return json.loads(Path("dev-gate.json").read_text(encoding="utf-8"))


def _check(check_id: str, manifest: dict, minor: str, *, status: str = "pass", os_id: str | None = None) -> dict:
    kind = check_id.split("-", 1)[0]
    mode = None
    python = None
    provenance = None
    if check_id.startswith("pytest-"):
        _, mode, suffix = check_id.split("-")
        python = f"{suffix[2]}.{suffix[3:]}"
        kind = "pytest"
        provenance = {
            "expected_root": str((Path.cwd() / "src").resolve()),
            "observed_path": str((Path.cwd() / "src" / "agenttalk" / "__init__.py").resolve()),
            "version": "0.78.1",
        }
    elif check_id.startswith(("wheel-install-", "wheel-dependency-check-", "wheel-contract-", "wheel-roundtrip-")):
        prefix, suffix = check_id.rsplit("-", 1)
        python = f"{suffix[2]}.{suffix[3:]}"
        kind = prefix
        mode = "wheel"
        if prefix == "wheel-contract":
            provenance = {
                "expected_root": str((Path.cwd() / "wheel").resolve()),
                "observed_path": str((Path.cwd() / "wheel" / "agenttalk" / "__init__.py").resolve()),
                "version": "0.78.1",
            }
    elif check_id == "package-build":
        kind = "python-build"
    elif check_id in {"git-binding", "final-binding", "pip-audit"}:
        kind = check_id
    python_path = str((Path.cwd() / "python").resolve())
    tool_path = python_path
    runtime_environment = None
    if python is not None and mode == "wheel":
        role = "test" if check_id.startswith("pytest-wheel-") else "runtime"
        prefix_path = (Path.cwd() / f"{role}-venv-{python.replace('.', '')}").resolve()
        runtime_python = prefix_path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        runtime_environment = {
            "role": role,
            "requested": python,
            "creator_path": python_path,
            "python_path": str(runtime_python),
            "prefix": str(prefix_path),
            "base_prefix": str((Path.cwd() / f"base-{python.replace('.', '')}").resolve()),
            "system_site_packages": False,
        }
        tool_path = str(runtime_python)
        if provenance is not None:
            provenance = {
                "expected_root": str(prefix_path),
                "observed_path": str(prefix_path / "site-packages" / "agenttalk" / "__init__.py"),
                "version": "0.78.1",
            }
    if check_id in {"git-binding", "final-binding"}:
        tool_path = str((Path.cwd() / ("git.exe" if os.name == "nt" else "git")).resolve())
        argv = [tool_path, "status", "--porcelain=v1", "--untracked-files=all"]
    elif check_id.startswith("pytest-"):
        spec = manifest["checks"]["pytest"]
        posix_args = spec.get("posix_parallel_args", []) if os_id in ("linux", "macos") else []
        argv = dev_gate.isolated_tool_argv(
            tool_path,
            "pytest",
            *spec["args"],
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str((Path.cwd() / "pytest-temp").resolve()),
            *posix_args,
            *spec["paths"],
            candidate_import_root=(Path.cwd() / "src").resolve() if mode == "source" else None,
        )
    elif check_id == "package-build":
        argv = dev_gate.isolated_tool_argv(
            python_path,
            "build",
            "--no-isolation",
            "--sdist",
            "--wheel",
            "--outdir",
            str((Path.cwd() / "dist").resolve()),
        )
    elif check_id.startswith("wheel-install-"):
        argv = dev_gate.isolated_tool_argv(
            tool_path,
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            "--index-url",
            manifest["checks"]["wheel-contract"]["dependency_index"],
            str((Path.cwd() / "dist" / "agenttalk.whl").resolve()),
        )
    elif check_id.startswith("wheel-dependency-check-"):
        argv = dev_gate.isolated_tool_argv(tool_path, "pip", "check")
    elif check_id.startswith("wheel-roundtrip-"):
        argv = [tool_path, "-I", "-c", dev_gate._WHEEL_ROUNDTRIP]
    elif check_id.startswith("wheel-contract-"):
        argv = dev_gate.isolated_tool_argv(
            tool_path,
            "agenttalk",
            "--version",
        )
    elif check_id == "ruff":
        argv = dev_gate.isolated_tool_argv(
            python_path,
            "ruff",
            "check",
            "--no-cache",
            *manifest["checks"]["ruff"]["paths"],
        )
    elif check_id == "bandit":
        spec = manifest["checks"]["bandit"]
        argv = dev_gate.isolated_tool_argv(
            python_path,
            "bandit",
            "-r",
            *spec["paths"],
            "-x",
            ",".join(spec["exclude"]),
        )
    elif check_id == "pip-audit":
        argv = dev_gate.isolated_tool_argv(
            python_path,
            "pip_audit",
            "--strict",
            "--no-deps",
            "--disable-pip",
            "--requirement",
            str((Path.cwd() / "audit-requirements.txt").resolve()),
        )
    elif check_id == "semgrep":
        tool_path = str((Path.cwd() / ("semgrep.exe" if os.name == "nt" else "semgrep")).resolve())
        spec = manifest["checks"]["semgrep"]
        argv = [tool_path, "scan", *[f"--config={value}" for value in spec["configs"]]]
        argv.extend(["--error", "--timeout", str(spec["rule_timeout_seconds"])])
    elif check_id == "zizmor":
        tool_path = str((Path.cwd() / ("zizmor.exe" if os.name == "nt" else "zizmor")).resolve())
        argv = [tool_path, *manifest["checks"]["zizmor"]["paths"]]
    elif check_id == "gitleaks":
        tool_path = str((Path.cwd() / ("gitleaks.exe" if os.name == "nt" else "gitleaks")).resolve())
        argv = [
            tool_path,
            "git",
            "--config",
            str((Path.cwd() / "candidate-static" / manifest["checks"]["gitleaks"]["config"]).resolve()),
            "--log-opts=--all",
            "--redact",
            "--no-color",
            "--no-banner",
            str(Path.cwd().resolve()),
        ]
    else:
        raise AssertionError(f"unsupported check fixture {check_id}")
    record = {
        "id": check_id,
        "kind": kind,
        "mode": mode,
        "python": python,
        "required": True,
        "status": status,
        "argv": argv,
        "tool": {"path": tool_path, "version": "1"},
        "exit_code": 0 if status == "pass" else 1,
        "duration_ms": 1,
        "reason_code": None if status == "pass" else "check_failed",
        "diagnostic": "",
        "log": {"path": str(Path("log.txt").resolve()), "sha256": "a" * 64},
        "import_provenance": provenance,
        "runtime_environment": runtime_environment,
    }

    if os_id == "windows" and check_id.startswith("pytest-"):
        return group_proof(record, manifest)
    return record


def group_proof(check, manifest):
    """Turn a synthetic full-run check into a grouped mode, without calling the validator."""
    spec = manifest["checks"]["pytest"]
    full = [f"{path}::test_one" for files in spec["windows_groups"].values() for path in files]
    full.append("tests/test_new.py::test_new")
    original = check["argv"]
    launcher = original.index("pytest")
    argv = original[:]
    argv[launcher - 1] = dev_gate._ISOLATED_PYTEST_GROUP_LAUNCHER
    argv.insert(launcher + 2, str(Path("selection.json").resolve()))
    prefix = argv[: -len(spec["paths"])]
    check["argv"] = [*prefix, "--collect-only", *spec["paths"]]
    check["selection"] = full
    check["duration_ms"] = 45
    check["collection_duration_ms"] = 5
    check["group_runs"] = [
        {
            "group": group,
            "argv": [*prefix, *selectors],
            "status": "pass",
            "exit_code": 0,
            "duration_ms": duration,
            "collection_duration_ms": {"A": 3, "B": 4, "C": 2, "D": 1, "E": 1}[group],
            "selection": [node for node in full if dev_gate.windows_group_of(spec, node) == group],
            "log": {"path": str(Path(f"{check['id']}-{group}.log").resolve()), "sha256": "a" * 64},
        }
        for group, duration in [("A", 10), ("B", 15), ("C", 12), ("D", 3), ("E", 3)]
        for selectors in [dev_gate.pytest_group_selectors(spec, group)]
    ]
    return check


def _ci_inputs(manifest: dict, *, status: str = "pass") -> list[dict]:
    """One passing artifact per declared aggregate input: each leg, and each part of a Windows leg (#378)."""
    return [
        _leg_artifact(manifest, leg, status=status, part=part)
        for leg, part in dev_gate.expected_ci_inputs(manifest, "release")
    ]


def _leg_artifact(manifest: dict, leg: str, *, status: str = "pass", part: str | None = None) -> dict:
    artifact = _whole_leg_artifact(manifest, leg, status=status)
    return artifact if part is None else _as_part(artifact, manifest, part)


def _as_part(artifact: dict, manifest: dict, part: str) -> dict:
    """Keep only the checks one Windows part runs, and only that part's test group."""
    mode, group = dev_gate.parse_ci_part(part, manifest, artifact["ci_leg"])
    required = dev_gate.required_check_ids(
        manifest, "release", execution_scope="ci-leg", ci_leg=artifact["ci_leg"], part=part
    )
    checks = [check for check in artifact["checks"] if check["id"] in required]
    if part == "package":
        checks.append(_check("wheel-roundtrip-py314", manifest, "3.14"))
    for check in checks:
        if "group_runs" in check:
            check["group_runs"] = [run for run in check["group_runs"] if run["group"] == group]
    failed = [check["id"] for check in checks if check["status"] != "pass"]
    artifact.update(
        part=part,
        run_id=f"{artifact['run_id']}-{part}",
        required_check_ids=required,
        checks=checks,
        artifacts={} if mode == "source" else artifact["artifacts"],
        external_inputs=[item for item in artifact["external_inputs"] if item["check_id"] in required],
        blockers=[{"code": "check_failed", "check_id": check_id, "detail": "x"} for check_id in failed],
        summary={"required": len(checks), "passed": len(checks) - len(failed), "blocked": len(failed)},
        verdict="block" if failed else "pass",
    )
    return artifact


def _whole_leg_artifact(manifest: dict, leg: str, *, status: str = "pass") -> dict:
    profile = manifest["profiles"]["release"]
    common_digest = dev_gate.logical_plan_digest(manifest, "release")
    required = dev_gate.required_check_ids(manifest, "release", execution_scope="ci-leg", ci_leg=leg)
    return {
        "schema_version": 1,
        "artifact_type": "agenttalk-dev-gate-run",
        "run_id": f"run-{leg.replace('/', '-')}",
        "started_at": "2026-07-20T00:00:00Z",
        "finished_at": "2026-07-20T00:00:01Z",
        "profile": "release",
        "verdict": "pass" if status == "pass" else "block",
        "complete": False,
        "execution_scope": "ci-leg",
        "ci_leg": leg,
        "subject": {
            "candidate_sha": "1" * 40,
            "candidate_tree": "2" * 40,
            "version": "0.78.1",
            "clean_before": True,
            "clean_after": True,
            "head_stable": True,
        },
        "manifest": {
            "path": "dev-gate.json",
            "schema_version": 1,
            "git_blob_id": "3" * 40,
            "sha256": dev_gate.sha256_bytes(
                json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ),
            "logical_plan_sha256": common_digest,
        },
        "authority": {
            "declared_required_ci_matrix": dev_gate.expected_ci_legs(manifest, "release"),
            "local_interpreters": profile["local"]["python_minors"],
            "ci_aggregate_authoritative": True,
            "ci_native_exceptions": manifest["ci_native_exceptions"],
        },
        "runner": {
            "agenttalk_version": "0.78.1",
            "module_path": "src/agenttalk/dev_gate.py",
            "git_blob_id": "4" * 40,
            "module_sha256": "5" * 64,
            "os": leg.split("/", 1)[0],
            "architecture": "x86_64",
        },
        "isolation": {
            "temp_outside_candidate": True,
            "temp_outside_store": True,
            "pytest_cache_disabled": True,
            "bytecode_disabled": True,
            "phase_isolated_exports": True,
            "pip_configuration_disabled": True,
            "child_path_sanitized": True,
        },
        "interpreters": [
            {
                "requested": leg.split("/", 1)[1],
                "path": str((Path.cwd() / "python").resolve()),
                "implementation": "CPython",
                "version": leg.split("/", 1)[1] + ".0",
                "status": "pass",
            }
        ],
        "required_check_ids": required,
        "checks": [
            _check(
                check_id,
                manifest,
                leg.split("/", 1)[1],
                status=status if index == 0 else "pass",
                os_id=leg.split("/", 1)[0],
            )
            for index, check_id in enumerate(required)
        ],
        "artifacts": {
            "sdist": {
                "path": str((Path.cwd() / "dist" / "agenttalk.tar.gz").resolve()),
                "filename": "agenttalk.tar.gz",
                "sha256": "6" * 64,
                "size_bytes": 1,
            },
            "wheel": {
                "path": str((Path.cwd() / "dist" / "agenttalk.whl").resolve()),
                "filename": "agenttalk.whl",
                "sha256": "7" * 64,
                "content_sha256": "a" * 64,
                "size_bytes": 1,
            },
            **(
                {
                    "audit_requirements": {
                        "path": str((Path.cwd() / "audit-requirements.txt").resolve()),
                        "filename": "audit-requirements.txt",
                        "sha256": "8" * 64,
                        "size_bytes": 1,
                    }
                }
                if leg == profile["ci"]["canonical_static_leg"]
                else {}
            ),
        },
        "external_inputs": [
            *[
                {
                    "check_id": check_id,
                    "kind": "live-package-index",
                    "locator": manifest["checks"]["wheel-contract"]["dependency_index"],
                    "mutable": True,
                    "identity": "live-service-unversioned",
                    "observed_at": "2026-07-20T00:00:00Z",
                }
                for check_id in required
                if check_id.startswith("wheel-install-") or check_id.startswith("pytest-wheel-")
            ],
            *(
                [
                {
                    "check_id": "pip-audit",
                    "kind": "live-advisory-database",
                    "locator": "PyPI advisory database",
                    "mutable": True,
                    "identity": "live-service-unversioned",
                    "observed_at": "2026-07-20T00:00:00Z",
                },
                *[
                    {
                        "check_id": "semgrep",
                        "kind": "live-rule-registry",
                        "locator": locator,
                        "mutable": True,
                        "identity": "live-registry-unversioned",
                        "observed_at": "2026-07-20T00:00:00Z",
                    }
                    for locator in ("p/python", "p/security-audit")
                ],
                ]
                if leg == profile["ci"]["canonical_static_leg"]
                else []
            ),
        ],
        "blockers": [] if status == "pass" else [{"code": "check_failed", "check_id": required[0], "detail": "x"}],
        "summary": {
            "required": len(required),
            "passed": len(required) if status == "pass" else len(required) - 1,
            "blocked": 0 if status == "pass" else 1,
        },
    }


def _binding(manifest: dict, *, root: Path | None = None) -> dev_gate.CandidateBinding:
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return dev_gate.CandidateBinding(
        root=root or Path.cwd(),
        candidate_sha="1" * 40,
        candidate_tree="2" * 40,
        manifest_git_blob="3" * 40,
        manifest_sha256=dev_gate.sha256_bytes(raw),
        manifest_bytes=raw,
        runner_git_blob="4" * 40,
        runner_module_sha256="5" * 64,
        clean=True,
        dirty_entries=(),
        in_progress=(),
    )


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def _gate_repo(tmp_path: Path) -> Path:
    root = tmp_path / "gate-repo"
    runner = root / "src" / "agenttalk" / "dev_gate.py"
    runner.parent.mkdir(parents=True)
    (root / "dev-gate.json").write_text(
        json.dumps(_manifest(), sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "0.78.1"\n',
        encoding="utf-8",
    )
    runner.write_text("# fixture runner\n", encoding="utf-8")
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    _git(root, "add", "dev-gate.json", "pyproject.toml", "src/agenttalk/dev_gate.py")
    _git(root, "commit", "-m", "base")
    return root


def _synthetic_wheel(
    path: Path,
    *,
    package_code: str,
    requirements: tuple[str, ...] = (),
) -> Path:
    metadata = [
        "Metadata-Version: 2.1",
        "Name: agenttalk",
        "Version: 0.78.1",
        *[f"Requires-Dist: {requirement}" for requirement in requirements],
        "",
    ]
    files = {
        "agenttalk/__init__.py": package_code,
        "agenttalk-0.78.1.dist-info/METADATA": "\n".join(metadata),
        "agenttalk-0.78.1.dist-info/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: agenttalk-test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
    }
    record_name = "agenttalk-0.78.1.dist-info/RECORD"
    files[record_name] = "".join(f"{name},,\n" for name in [*files, record_name])
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def test_manifest_declares_real_ci_matrix_separately_from_local_interpreters() -> None:
    manifest = dev_gate.validate_manifest(_manifest())

    assert manifest["profiles"]["release"]["local"]["python_minors"] == ["3.10", "3.14"]
    assert dev_gate.expected_ci_legs(manifest, "release") == [
        f"{os_name}/{python}"
        for os_name in ("linux", "windows", "macos")
        for python in ("3.10", "3.11", "3.12", "3.13", "3.14")
    ]
    assert manifest["profiles"]["release"]["ci"]["canonical_static_leg"] == "linux/3.14"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.update({"unknown": True}),
        lambda data: data["profiles"]["release"]["ci"].update({"python_minors": ["3.10"]}),
        lambda data: data["profiles"]["release"]["ci"].update({"canonical_static_leg": "linux/3.12"}),
        lambda data: data["profiles"]["release"]["ci"].update({"pull_request_python_minors": ["3.12"]}),
        lambda data: data["profiles"]["release"]["ci"].update({"pull_request_suite": "wheel"}),
        lambda data: data["checks"].pop("semgrep"),
        lambda data: data.update({"ci_native_exceptions": []}),
        lambda data: data["checks"]["pytest"].update({"paths": ["tests/test_dev_gate.py"]}),
        lambda data: data["checks"]["pytest"].pop("posix_parallel_args"),
        lambda data: data["checks"]["pytest"].update({"posix_parallel_args": ["-q"]}),
        lambda data: data["checks"]["pytest"].pop("xdist_requirement"),
        lambda data: data["checks"]["pytest"].update({"xdist_requirement": "pytest-xdist"}),
        lambda data: data["checks"]["ruff"].update({"paths": []}),
        lambda data: data["checks"]["bandit"].update({"exclude": ["src"]}),
        lambda data: data["checks"]["gitleaks"].update({"require_full_history": False}),
        lambda data: data["checks"]["pip-audit"].update({"strict": False}),
        lambda data: data["checks"]["semgrep"].update({"configs": []}),
        lambda data: data["checks"]["semgrep"].update({"error": False}),
        lambda data: data["checks"]["package-build"].update({"sdist": False}),
        lambda data: data["checks"]["package-build"].update({"required_sdist_paths": []}),
        lambda data: data["checks"]["wheel-contract"].update({"required_wheel_resources": []}),
    ],
)
def test_manifest_cannot_weaken_required_floor(mutate) -> None:
    manifest = _manifest()
    mutate(manifest)

    with pytest.raises(dev_gate.GateBlock):
        dev_gate.validate_manifest(manifest)


@pytest.mark.parametrize("check_id", sorted(dev_gate.TIMEOUT_CHECKS))
def test_manifest_requires_every_subprocess_timeout(check_id: str) -> None:
    manifest = _manifest()
    manifest["checks"][check_id].pop("timeout_seconds")

    with pytest.raises(dev_gate.GateBlock, match="timeout_seconds"):
        dev_gate.validate_manifest(manifest)


def test_committed_pytest_timeout_has_wheel_leg_headroom() -> None:
    # Regression guard (#54): the single `pytest` timeout is shared by both the
    # fast source legs (~9min) and the slow wheel legs (isolated venv + install +
    # full suite, ~30min on loaded Windows runners). At 1800s the wheel leg hit the
    # cap at ~92-99% and forced multi-cycle CI rerun loops. Keep generous headroom
    # so it cannot silently regress; the CI job allows 90 minutes on Linux and 150 on macOS.
    manifest = _manifest()
    assert manifest["checks"]["pytest"]["timeout_seconds"] >= 2400


def test_committed_pytest_timeout_matches_the_windows_capacity_stopgap() -> None:
    """Pin the full-run cap Linux and macOS use (raised 5400 ->
    7200, following the #197 precedent 87c529a) so a silent drift is a test failure, not
    a rediscovery under load - PR #230's dev-gate windows/3.11 run had its source
    pytest killed at the old 5400s cap at 93% complete. Windows has its own, higher
    windows_timeout_seconds since #378 (see test_committed_pytest_time_limits_are_pinned_per_os)."""
    manifest = _manifest()
    assert manifest["checks"]["pytest"]["timeout_seconds"] == 7200


@pytest.mark.parametrize("leg", ["linux/3.10", "macos/3.10"])
def test_posix_leg_pytest_evidence_requires_the_parallel_args(leg: str) -> None:
    """ci-xdist-posix: a passing pytest check's argv on a Linux/macOS leg
    must genuinely carry the committed posix_parallel_args - dropping them
    (as if the leg silently regressed to serial) must be rejected, not
    silently accepted."""
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, leg)
    spec = manifest["checks"]["pytest"]
    posix_args = spec["posix_parallel_args"]
    # Strip EVERY pytest check's posix_parallel_args block (both source and
    # wheel modes are required per leg) by POSITION - it sits directly
    # before the trailing `paths`, and `list.remove()` by value is unsafe
    # here since "-p" also appears earlier for "no:cacheprovider". Touching
    # only one of the two would leave the other still correctly carrying
    # the flags, which is not what this test is isolating.
    for pytest_check in (c for c in artifact["checks"] if c["id"].startswith("pytest-")):
        paths_start = len(pytest_check["argv"]) - len(spec["paths"])
        posix_start = paths_start - len(posix_args)
        assert pytest_check["argv"][posix_start:paths_start] == posix_args
        del pytest_check["argv"][posix_start:paths_start]

    with pytest.raises(dev_gate.GateBlock, match="command"):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_windows_leg_pytest_evidence_rejects_the_posix_parallel_args() -> None:
    """The converse: Windows stays exactly serial as an evidence-checked
    fact, not just a manifest declaration - a Windows check record that
    somehow carries the posix xdist flags must be rejected too."""
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "windows/3.10")
    pytest_check = next(c for c in artifact["checks"] if c["id"].startswith("pytest-"))
    spec = manifest["checks"]["pytest"]
    paths_start = len(pytest_check["argv"]) - len(spec["paths"])
    pytest_check["argv"][paths_start:paths_start] = spec["posix_parallel_args"]

    with pytest.raises(dev_gate.GateBlock, match="command"):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_posix_parallel_args_end_the_run_after_one_worker_crash() -> None:
    """#582: with `--dist loadgroup` and no restart limit, xdist replaces a
    crashed worker and hands it the same test again (up to eight
    replacements with two workers, so a crashing test ran nine times).
    `--max-worker-restart=0` ends the run after the first crash. `loadgroup`
    stays: the named groups need it. The floor in validate_manifest must hold
    the same list, so a manifest that drops the flag is refused."""
    manifest = _manifest()
    args = manifest["checks"]["pytest"]["posix_parallel_args"]
    assert args == ["-p", "xdist.plugin", "-n", "2", "--dist", "loadgroup", "--max-worker-restart=0"]
    manifest["checks"]["pytest"]["posix_parallel_args"] = args[:-1]
    with pytest.raises(dev_gate.GateBlock):
        dev_gate.validate_manifest(manifest)


def test_run_pytest_mode_adds_posix_parallel_args_only_when_the_env_var_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ci-xdist-posix: --n/--dist are added to the real argv only when
    AGENTTALK_DEV_GATE_POSIX_PARALLEL is set (as tests.yml does for
    Linux/macOS legs only) - and are entirely absent, with no env var read
    at all producing a flag, when unset (every Windows leg, every local
    run)."""
    interpreter = dev_gate.InterpreterInfo(
        requested=f"{sys.version_info.major}.{sys.version_info.minor}",
        path=Path(sys.executable).resolve(),
        implementation="CPython",
        version=platform.python_version(),
    )
    monkeypatch.setattr(dev_gate, "_probe_python_module", lambda *_a, **_k: "pytest 8.0.0")
    monkeypatch.setattr(dev_gate, "import_probe", lambda *_a, **_k: None)
    calls: list[list[str]] = []

    def run(**kwargs):
        calls.append(list(kwargs["argv"]))
        log_path = kwargs["logs_dir"] / f"{kwargs['check_id']}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("collected\n", encoding="utf-8")
        return dev_gate.CommandOutcome(
            argv=tuple(kwargs["argv"]), returncode=0, duration_ms=1, status="pass",
            reason_code=None, diagnostic="", log_path=log_path,
        )

    monkeypatch.setattr(dev_gate, "run_command", run)
    manifest = _manifest()

    monkeypatch.delenv("AGENTTALK_DEV_GATE_POSIX_PARALLEL", raising=False)
    dev_gate._run_pytest_mode(
        mode="source", interpreter=interpreter, source_root=tmp_path,
        import_root=tmp_path / "src", env=dev_gate._base_env(tmp_path),
        expected_version="0.78.1", manifest=manifest,
        basetemp=tmp_path / "pytest-temp", logs_dir=tmp_path / "logs-unset",
    )
    assert "-n" not in calls[-1]
    assert "--dist" not in calls[-1]
    assert "--max-worker-restart=0" not in calls[-1]

    monkeypatch.setenv("AGENTTALK_DEV_GATE_POSIX_PARALLEL", "1")
    dev_gate._run_pytest_mode(
        mode="source", interpreter=interpreter, source_root=tmp_path,
        import_root=tmp_path / "src", env=dev_gate._base_env(tmp_path),
        expected_version="0.78.1", manifest=manifest,
        basetemp=tmp_path / "pytest-temp", logs_dir=tmp_path / "logs-set",
    )
    argv = calls[-1]
    assert argv.count("-p") == 2  # "no:cacheprovider" plus "xdist.plugin"
    assert "xdist.plugin" in argv
    assert argv[argv.index("-n") + 1] == "2"
    assert argv[argv.index("--dist") + 1] == "loadgroup"
    assert "--max-worker-restart=0" in argv


@pytest.mark.parametrize("node_ids", [
    (
        "tests/test_dev_gate.py::test_manifest_declares_real_ci_matrix_separately_from_local_interpreters",
        "tests/test_dev_gate.py::test_committed_pytest_timeout_has_wheel_leg_headroom",
    ),
    (
        "tests/test_acceptance_policy.py::test_staged_identity_checks_each_observation[opened-st_dev]",
        "tests/test_acceptance_policy.py::test_staged_identity_checks_each_observation[opened-st_ino]",
    ),
], ids=["plain", "parametrized"])
def test_xdist_grouping_is_active_under_the_gates_real_pytest_invocation(
    tmp_path: Path, node_ids: tuple[str, ...],
) -> None:
    """#250 fix round 1 (codex cold read dev-5, reproduced directly): the
    dev gate disables plugin autoload and loads xdist explicitly via
    `-p xdist.plugin` - that registers under the name "xdist.plugin", not
    the autoload entry-point name "xdist" that tests/conftest.py's old
    `config.pluginmanager.hasplugin("xdist")` check alone caught. Under the
    gate's real invocation shape, registration was {xdist: False,
    xdist.plugin: True} - no xdist_group markers were ever added, so both
    the shared-resource groups and the per-file default grouping were
    INACTIVE (the same class of silent inertness the #232 probe's round 6
    found for the marker/nodeid hook-ordering bug).

    This runs a REAL pytest subprocess with the gate's actual invocation
    shape (PYTEST_DISABLE_PLUGIN_AUTOLOAD=1, an explicit
    `-p xdist.plugin -n 2 --dist loadgroup`) against two tests from the
    SAME file and confirms grouping is genuinely active: both must land on
    the SAME worker, with the per-file group suffix visible in their
    reported node ids. Must fail on 7a9b1bc (pre-fix): registration under
    that exact shape never matched "xdist", so this file's tests would
    schedule individually, with no @-suffix, and were free to land on
    either worker."""
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONPATH": str(Path.cwd() / "src")}
    completed = subprocess.run(
        [
            sys.executable, "-m", "pytest",
            "-p", "xdist.plugin", "-n", "2", "--dist", "loadgroup", "-v",
            "--basetemp", str(tmp_path / "inner"),     # inside this run's store fence, as a nested run must be
            *node_ids,
        ],
        cwd=Path.cwd(),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr

    report_lines = [
        line for line in completed.stdout.splitlines()
        if line.startswith("[gw") and any(node_id.rsplit("::", 1)[1] in line for node_id in node_ids)
    ]
    assert len(report_lines) == len(node_ids), completed.stdout

    workers = set()
    for line in report_lines:
        worker = line.split("]", 1)[0].removeprefix("[")
        workers.add(worker)
        assert f"@{node_ids[0].split('::', 1)[0]}" in line.replace("\\", "/"), (
            f"missing the per-file xdist_group suffix in the reported test id: {line!r}"
        )
    assert len(workers) == 1, f"the two tests landed on DIFFERENT workers: {report_lines}"


def test_logical_plan_digest_is_runtime_path_independent_and_semantic() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    original = dev_gate.logical_plan_digest(manifest, "release")

    runtime_a = {"python": r"C:\venvs\py310\python.exe", "temp": r"D:\tmp\a"}
    runtime_b = {"python": "/opt/python3.10/bin/python", "temp": "/opt/agenttalk/runtime-b"}
    assert dev_gate.logical_plan_digest(manifest, "release", runtime=runtime_a) == original
    assert dev_gate.logical_plan_digest(manifest, "release", runtime=runtime_b) == original

    changed = copy.deepcopy(manifest)
    changed["checks"]["pytest"]["timeout_seconds"] += 1
    assert dev_gate.logical_plan_digest(changed, "release") != original


def test_required_check_ids_expand_source_and_wheel_and_static_only_on_canonical_leg() -> None:
    manifest = dev_gate.validate_manifest(_manifest())

    canonical = dev_gate.required_check_ids(
        manifest, "release", execution_scope="ci-leg", ci_leg="linux/3.14"
    )
    ordinary = dev_gate.required_check_ids(
        manifest, "release", execution_scope="ci-leg", ci_leg="windows/3.10"
    )

    assert "pytest-source-py314" in canonical
    assert "pytest-wheel-py314" in canonical
    assert "semgrep" in canonical and "zizmor" in canonical and "pip-audit" in canonical
    assert "semgrep" not in ordinary and "zizmor" not in ordinary and "pip-audit" not in ordinary


def test_artifact_validator_rejects_missing_duplicate_or_unknown_required_result() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "windows/3.10")
    dev_gate.validate_run_artifact(artifact, manifest)

    missing = copy.deepcopy(artifact)
    missing["checks"].pop()
    with pytest.raises(dev_gate.GateBlock, match="cardinality"):
        dev_gate.validate_run_artifact(missing, manifest)

    duplicate = copy.deepcopy(artifact)
    duplicate["checks"].append(copy.deepcopy(duplicate["checks"][0]))
    with pytest.raises(dev_gate.GateBlock, match="cardinality"):
        dev_gate.validate_run_artifact(duplicate, manifest)

    unknown = copy.deepcopy(artifact)
    unknown["checks"][0]["status"] = "skipped"
    with pytest.raises(dev_gate.GateBlock, match="status"):
        dev_gate.validate_run_artifact(unknown, manifest)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda artifact: artifact["artifacts"].pop("wheel"),
        lambda artifact: artifact["interpreters"].clear(),
        lambda artifact: artifact["runner"].update({"os": "linux"}),
        lambda artifact: artifact["checks"][0].update({"exit_code": 99}),
        lambda artifact: next(
            check for check in artifact["checks"] if check["id"].startswith("pytest-")
        ).update({"import_provenance": None}),
    ],
)
def test_passing_leg_requires_every_supporting_proof(mutate) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "windows/3.10")
    mutate(artifact)

    with pytest.raises(dev_gate.GateBlock):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_canonical_leg_requires_live_security_input_evidence() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "linux/3.14")
    artifact["external_inputs"] = []

    with pytest.raises(dev_gate.GateBlock, match="external"):
        dev_gate.validate_run_artifact(artifact, manifest)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda artifact: artifact["subject"].update({"candidate_sha": 7}),
        lambda artifact: artifact["subject"].update({"clean_before": 1}),
        lambda artifact: artifact["manifest"].update({"sha256": 7}),
        lambda artifact: artifact["checks"][0].update({"id": 7}),
        lambda artifact: artifact.update({"verdict": []}),
        lambda artifact: artifact.update({"schema_version": True}),
        lambda artifact: artifact["manifest"].update({"schema_version": True}),
        lambda artifact: artifact["interpreters"][0].update({"status": []}),
        lambda artifact: artifact["checks"][0].update({"status": []}),
        lambda artifact: artifact["checks"][0].update({"exit_code": False}),
    ],
)
def test_malformed_evidence_types_fail_with_gate_block(mutate) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "windows/3.10")
    mutate(artifact)

    with pytest.raises(dev_gate.GateBlock):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_passing_check_command_must_match_committed_plan() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "windows/3.10")
    command = str((Path.cwd() / ("cmd.exe" if os.name == "nt" else "true")).resolve())
    artifact["checks"][0]["argv"] = [command]
    artifact["checks"][0]["tool"]["path"] = command

    with pytest.raises(dev_gate.GateBlock, match="command"):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_import_provenance_rejects_parent_traversal() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "windows/3.10")
    pytest_record = next(check for check in artifact["checks"] if check["id"].startswith("pytest-"))
    pytest_record["import_provenance"] = {
        "expected_root": "/trusted/export",
        "observed_path": "/trusted/export/../../stale-editable/agenttalk/__init__.py",
        "version": artifact["subject"]["version"],
    }

    with pytest.raises(dev_gate.GateBlock, match="provenance"):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_canonical_external_input_types_cannot_crash_validation() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "linux/3.14")
    artifact["external_inputs"][0]["check_id"] = []

    with pytest.raises(dev_gate.GateBlock):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_aggregate_requires_exact_unique_matrix_and_common_binding(tmp_path: Path) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    binding = _binding(manifest, root=_gate_repo(tmp_path))

    aggregate = dev_gate.aggregate_leg_artifacts(manifest, "release", artifacts, binding)
    assert aggregate["complete"] is True
    assert aggregate["verdict"] == "pass"
    assert len(aggregate["legs"]) == 70  # 2 Linux, 10 Windows and 2 macOS parts per Python version

    with pytest.raises(dev_gate.GateBlock, match="missing"):
        dev_gate.aggregate_leg_artifacts(manifest, "release", artifacts[:-1], binding)

    with pytest.raises(dev_gate.GateBlock, match="duplicate"):
        dev_gate.aggregate_leg_artifacts(
            manifest, "release", [*artifacts, artifacts[0]], binding
        )

    mismatched = copy.deepcopy(artifacts)
    mismatched[-1]["subject"]["candidate_sha"] = "9" * 40
    with pytest.raises(dev_gate.GateBlock, match="candidate_sha"):
        dev_gate.aggregate_leg_artifacts(manifest, "release", mismatched, binding)


def test_aggregate_is_complete_but_blocked_when_one_leg_failed(tmp_path: Path) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    artifacts[0] = _leg_artifact(manifest, artifacts[0]["ci_leg"], status="fail", part=artifacts[0]["part"])

    aggregate = dev_gate.aggregate_leg_artifacts(
        manifest,
        "release",
        artifacts,
        _binding(manifest, root=_gate_repo(tmp_path)),
    )

    assert aggregate["complete"] is True
    assert aggregate["verdict"] == "block"


def test_malformed_aggregate_header_blocks_without_type_error(tmp_path: Path) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    aggregate = dev_gate.aggregate_leg_artifacts(
        manifest,
        "release",
        artifacts,
        _binding(manifest, root=_gate_repo(tmp_path)),
    )
    aggregate["verdict"] = []

    with pytest.raises(dev_gate.GateBlock):
        dev_gate.validate_aggregate_artifact(aggregate, manifest)


def test_aggregate_rejects_leg_set_not_bound_to_current_checkout(tmp_path: Path) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifacts = _ci_inputs(manifest)
    root = _gate_repo(tmp_path)
    current = _binding(manifest, root=root)
    current = dev_gate.CandidateBinding(
        **{**current.__dict__, "candidate_sha": "9" * 40}
    )

    with pytest.raises(dev_gate.GateBlock, match="current checkout"):
        dev_gate.aggregate_leg_artifacts(manifest, "release", artifacts, current)

    current = _binding(manifest, root=root)
    current = dev_gate.CandidateBinding(
        **{**current.__dict__, "runner_module_sha256": "9" * 64}
    )
    with pytest.raises(dev_gate.GateBlock, match="current checkout"):
        dev_gate.aggregate_leg_artifacts(manifest, "release", artifacts, current)


def test_committed_manifest_binding_ignores_checkout_newline_conversion_and_rejects_dirt(tmp_path: Path) -> None:
    (tmp_path / "dev-gate.json").write_text('{"schema_version": 1}\n', encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "0.78.1"\n', encoding="utf-8"
    )
    runner = tmp_path / "src" / "agenttalk" / "dev_gate.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("# fixture runner\n", encoding="utf-8")
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "add", "dev-gate.json", "pyproject.toml", "src/agenttalk/dev_gate.py")
    _git(tmp_path, "commit", "-m", "base")

    binding = dev_gate.capture_candidate_binding(tmp_path)
    committed = subprocess.run(
        ["git", "show", "HEAD:dev-gate.json"], cwd=tmp_path, capture_output=True, check=True
    ).stdout
    assert binding.manifest_sha256 == dev_gate.sha256_bytes(committed)
    committed_runner = subprocess.run(
        ["git", "show", "HEAD:src/agenttalk/dev_gate.py"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    ).stdout
    assert binding.runner_module_sha256 == dev_gate.sha256_bytes(committed_runner)
    assert binding.runner_git_blob == _git(tmp_path, "rev-parse", "HEAD:src/agenttalk/dev_gate.py")
    assert binding.clean is True

    (tmp_path / "untracked.txt").write_text("dirty", encoding="utf-8")
    dirty = dev_gate.capture_candidate_binding(tmp_path)
    assert dirty.clean is False


def test_parse_cli_leg_rejects_unknown_os_or_unpinned_python() -> None:
    manifest = dev_gate.validate_manifest(_manifest())

    assert dev_gate.parse_ci_leg("Windows/3.10", manifest, "release") == "windows/3.10"
    with pytest.raises(dev_gate.GateBlock):
        dev_gate.parse_ci_leg("freebsd/3.10", manifest, "release")
    with pytest.raises(dev_gate.GateBlock):
        dev_gate.parse_ci_leg("linux/3.15", manifest, "release")


def test_base_environment_scrubs_import_and_environment_contamination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", "stale-editable")
    monkeypatch.setenv("PYTHONHOME", "stale-home")
    monkeypatch.setenv("VIRTUAL_ENV", "stale-venv")
    monkeypatch.setenv("PIP_CONFIG_FILE", "attacker-pip.ini")
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://attacker.invalid/simple")

    env = dev_gate._base_env(tmp_path)

    assert "PYTHONPATH" not in env
    assert "PYTHONHOME" not in env
    assert "VIRTUAL_ENV" not in env
    assert env["PYTHONNOUSERSITE"] == "1"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"
    assert env["PIP_CONFIG_FILE"] == os.devnull
    assert env["PIP_NO_CACHE_DIR"] == "1"
    assert "PIP_EXTRA_INDEX_URL" not in env
    assert {env[name] for name in ("TMP", "TEMP", "TMPDIR")} == {str(tmp_path)}


@pytest.mark.parametrize(
    "poison",
    ["PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONOPTIMIZE", "GIT_DIR", "GIT_WORK_TREE"],
)
def test_base_environment_drops_gate_control_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, poison: str
) -> None:
    monkeypatch.setenv(poison, "attacker-controlled")

    assert poison not in dev_gate._base_env(tmp_path)


@pytest.mark.parametrize("name", sorted(dev_gate.FORWARDED_TEST_VARIABLES))
@pytest.mark.parametrize("offset", ["expected", "other", "absent"])
def test_base_environment_forwards_each_declared_test_variable_only_as_its_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, offset: str
) -> None:
    """#320: each variable tests.yml sets for the tests reaches the gate's pytest runs
    with exactly its expected value, and never with any other value."""
    expected = dev_gate.FORWARDED_TEST_VARIABLES[name]
    if offset == "absent":
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, expected if offset == "expected" else expected + "x")

    env = dev_gate._base_env(tmp_path)

    assert env.get(name) == (expected if offset == "expected" else None)


@pytest.mark.parametrize("value, forwarded", [
    ("1", True), ("true", False), ("0", False), ("", False), (None, False),
])
def test_base_environment_passes_the_gateway_port_opt_in_only_as_exactly_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None, forwarded: bool
) -> None:
    """#318: CI's opt-in for the gateway-port tests reaches the gate's pytest runs,
    which otherwise see only the allowlisted environment."""
    if value is None:
        monkeypatch.delenv(dev_gate.GATEWAY_PORT_TESTS_VAR, raising=False)
    else:
        monkeypatch.setenv(dev_gate.GATEWAY_PORT_TESTS_VAR, value)

    env = dev_gate._base_env(tmp_path)

    assert (dev_gate.GATEWAY_PORT_TESTS_VAR in env) is forwarded
    if forwarded:
        assert env[dev_gate.GATEWAY_PORT_TESTS_VAR] == "1"


def test_isolated_tool_launcher_cannot_be_shadowed_by_candidate_module(tmp_path: Path) -> None:
    sentinel = tmp_path / "shadow-ran.txt"
    (tmp_path / "pytest.py").write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('shadow')\n",
        encoding="utf-8",
    )

    completed = subprocess.run(
        dev_gate.isolated_tool_argv(
            sys.executable,
            "pytest",
            "--version",
            candidate_import_root=tmp_path,
        ),
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert not sentinel.exists()


def test_isolated_source_launcher_prefers_committed_export_over_candidate_cwd(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    committed_src = tmp_path / "committed" / "src"
    package = committed_src / "agenttalk"
    candidate.mkdir()
    package.mkdir(parents=True)
    committed_sentinel = tmp_path / "committed-ran.txt"
    shadow_sentinel = tmp_path / "shadow-ran.txt"
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "__main__.py").write_text(
        f"from pathlib import Path\nPath({str(committed_sentinel)!r}).write_text('committed')\n",
        encoding="utf-8",
    )
    (candidate / "agenttalk.py").write_text(
        f"from pathlib import Path\nPath({str(shadow_sentinel)!r}).write_text('shadow')\n",
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            dev_gate._ISOLATED_SOURCE_LAUNCHER,
            str(committed_src),
        ],
        cwd=candidate,
        env={**os.environ, "PYTHONPATH": str(candidate)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert committed_sentinel.read_text(encoding="utf-8") == "committed"
    assert not shadow_sentinel.exists()


def test_wheel_install_resolves_declared_dependencies_in_isolated_venv(tmp_path: Path) -> None:
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    creator = dev_gate.InterpreterInfo(
        requested=minor,
        path=Path(sys.executable).resolve(),
        implementation="CPython",
        version=platform.python_version(),
    )
    interpreter, proof = dev_gate._create_isolated_venv(
        creator=creator,
        root=tmp_path / "runtime",
        role="runtime",
        logs_dir=tmp_path / "logs",
    )
    wheel = _synthetic_wheel(
        tmp_path / "agenttalk-0.78.1-py3-none-any.whl",
        package_code="__version__ = '0.78.1'\n",
        requirements=("definitely-missing-agenttalk-dependency==999999",),
    )
    manifest = _manifest()
    empty_index = tmp_path / "empty-index"
    empty_index.mkdir()
    manifest["checks"]["wheel-contract"]["dependency_index"] = empty_index.as_uri()

    record = dev_gate._install_wheel(
        interpreter=interpreter,
        runtime_environment=proof,
        wheel=wheel,
        source_root=tmp_path,
        env=dev_gate._base_env(tmp_path),
        manifest=manifest,
        logs_dir=tmp_path / "logs",
    )

    assert record["status"] == "fail"
    assert "--no-deps" not in record["argv"]
    assert record["runtime_environment"]["system_site_packages"] is False
    assert record["runtime_environment"]["creator_path"] == str(Path(sys.executable).resolve())
    assert dev_gate._is_within(interpreter.path, Path(proof["prefix"]))


def test_wheel_venv_forces_copied_launcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    creator = dev_gate.InterpreterInfo(
        requested=minor,
        path=Path(sys.executable).resolve(),
        implementation="CPython",
        version=platform.python_version(),
    )
    observed: list[str] = []

    def fail_create(**kwargs):
        observed.extend(kwargs["argv"])
        return dev_gate.CommandOutcome(
            argv=tuple(kwargs["argv"]),
            returncode=1,
            duration_ms=1,
            status="fail",
            reason_code="nonzero_exit",
            diagnostic="fixture stop",
            log_path=tmp_path / "venv-create.log",
        )

    monkeypatch.setattr(dev_gate, "run_command", fail_create)

    with pytest.raises(dev_gate.GateBlock, match="wheel_environment_create_failed"):
        dev_gate._create_isolated_venv(
            creator=creator,
            root=tmp_path / "runtime",
            role="runtime",
            logs_dir=tmp_path / "logs",
        )

    assert "--copies" in observed


def test_wheel_import_cannot_see_bootstrap_site_packages(tmp_path: Path) -> None:
    pytest.importorskip("pytest")
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    creator = dev_gate.InterpreterInfo(
        requested=minor,
        path=Path(sys.executable).resolve(),
        implementation="CPython",
        version=platform.python_version(),
    )
    interpreter, proof = dev_gate._create_isolated_venv(
        creator=creator,
        root=tmp_path / "runtime",
        role="runtime",
        logs_dir=tmp_path / "logs",
    )
    wheel = _synthetic_wheel(
        tmp_path / "agenttalk-0.78.1-py3-none-any.whl",
        package_code="import pytest\n__version__ = '0.78.1'\n",
    )
    manifest = _manifest()
    empty_index = tmp_path / "empty-index"
    empty_index.mkdir()
    manifest["checks"]["wheel-contract"]["dependency_index"] = empty_index.as_uri()
    install = dev_gate._install_wheel(
        interpreter=interpreter,
        runtime_environment=proof,
        wheel=wheel,
        source_root=tmp_path,
        env=dev_gate._base_env(tmp_path),
        manifest=manifest,
        logs_dir=tmp_path / "logs",
    )
    assert install["status"] == "pass"

    with pytest.raises(dev_gate.GateBlock, match="import_probe_failed"):
        dev_gate.import_probe(
            interpreter=interpreter,
            expected_root=Path(proof["prefix"]),
            cwd=tmp_path,
            env=dev_gate._base_env(tmp_path),
            temp_root=tmp_path,
            logs_dir=tmp_path / "logs",
            expected_version="0.78.1",
            label="isolated-runtime",
            candidate_import_root=None,
        )


def test_pip_audit_consumes_resolved_wheel_snapshot_without_bootstrap_freeze(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requirements = tmp_path / "resolved.txt"
    requirements.write_text("example-dependency==1.2.3\n", encoding="utf-8")
    interpreter = dev_gate.InterpreterInfo(
        requested=f"{sys.version_info.major}.{sys.version_info.minor}",
        path=Path(sys.executable).resolve(),
        implementation="CPython",
        version=platform.python_version(),
    )
    calls: list[list[str]] = []
    monkeypatch.setattr(dev_gate, "_probe_python_module", lambda *_args, **_kwargs: "pip-audit 2")

    def run(**kwargs):
        calls.append(list(kwargs["argv"]))
        log_path = kwargs["logs_dir"] / f"{kwargs['check_id']}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("No known vulnerabilities found\n", encoding="utf-8")
        return dev_gate.CommandOutcome(
            argv=tuple(kwargs["argv"]),
            returncode=0,
            duration_ms=1,
            status="pass",
            reason_code=None,
            diagnostic="",
            log_path=log_path,
        )

    monkeypatch.setattr(dev_gate, "run_command", run)
    record, artifact = dev_gate._pip_audit_check(
        interpreter=interpreter,
        source_root=tmp_path,
        env=dev_gate._base_env(tmp_path),
        manifest=_manifest(),
        requirements=requirements,
        logs_dir=tmp_path / "logs",
    )

    assert record["status"] == "pass"
    assert artifact is not None and artifact["sha256"] == dev_gate._sha256_file(requirements)
    assert len(calls) == 1
    assert "freeze" not in calls[0]
    assert "--no-deps" in calls[0]
    assert "--disable-pip" in calls[0]
    assert calls[0][-2:] == ["--requirement", str(requirements)]


def test_runtime_dependency_snapshot_excludes_candidate_but_keeps_resolved_dependencies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    interpreter = dev_gate.InterpreterInfo(
        requested=f"{sys.version_info.major}.{sys.version_info.minor}",
        path=Path(sys.executable).resolve(),
        implementation="CPython",
        version=platform.python_version(),
    )

    def run(**kwargs):
        log_path = kwargs["logs_dir"] / "freeze.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "agenttalk @ file:///candidate/agenttalk.whl\nresolved-dependency==4.5.6\n",
            encoding="utf-8",
        )
        return dev_gate.CommandOutcome(
            argv=tuple(kwargs["argv"]),
            returncode=0,
            duration_ms=1,
            status="pass",
            reason_code=None,
            diagnostic="",
            log_path=log_path,
        )

    monkeypatch.setattr(dev_gate, "run_command", run)
    output = dev_gate._runtime_dependency_snapshot(
        interpreter=interpreter,
        source_root=tmp_path,
        env=dev_gate._base_env(tmp_path),
        output=tmp_path / "audit-requirements.txt",
        timeout_seconds=300,
        logs_dir=tmp_path / "logs",
    )

    assert output.read_text(encoding="utf-8") == "resolved-dependency==4.5.6\n"


def test_safe_candidate_export_rejects_path_traversal(tmp_path: Path) -> None:
    archive = tmp_path / "candidate.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("../escape.txt", "no")

    with pytest.raises(dev_gate.GateBlock, match="unsafe archive member"):
        dev_gate._safe_extract_zip(archive, tmp_path / "out")

    assert not (tmp_path / "escape.txt").exists()


@pytest.mark.parametrize("member", [r"..\escape.txt", "C:/escape.txt"])
def test_safe_candidate_export_rejects_windows_escape_forms(tmp_path: Path, member: str) -> None:
    archive = tmp_path / "candidate.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(member, "no")

    with pytest.raises(dev_gate.GateBlock, match="unsafe archive member"):
        dev_gate._safe_extract_zip(archive, tmp_path / "out")


def test_each_gate_phase_leaves_only_its_distinct_committed_export(tmp_path, monkeypatch):
    repo = _gate_repo(tmp_path)
    binding = dev_gate.capture_candidate_binding(repo)
    runner = Path("src/agenttalk/dev_gate.py")
    selected = (repo / runner).read_text(encoding="utf-8")
    (repo / runner).write_text("# newer runner\n", encoding="utf-8")
    _git(repo, "commit", "-am", "Change the runner after selecting the commit")
    (repo / "dev-gate.json").write_bytes(b"uncommitted")
    destinations = []
    export = dev_gate.export_candidate

    def record_export(binding, destination):
        destinations.append(destination)
        export(binding, destination)

    monkeypatch.setattr(dev_gate, "export_candidate", record_export)
    run = tmp_path / "run"
    run.mkdir()
    roots = []
    for phase in ("source", "package", "wheel", "static"):
        root = dev_gate._export_phase(binding, run, phase)
        roots.append(root)
        assert (root / runner).read_text(encoding="utf-8") == selected
        # A later phase must start clean even if this phase changed its copy.
        (root / runner).write_text("# changed during the check\n", encoding="utf-8")

    assert destinations == roots
    assert len(set(roots)) == 4
    assert set(run.iterdir()) == set(roots)
    for root in roots:
        assert json.loads((root / "dev-gate.json").read_bytes()) == json.loads(binding.manifest_bytes)


@pytest.mark.parametrize("failure", [KeyboardInterrupt(), OSError("disk full"), zipfile.BadZipFile("damaged")])
def test_unpack_failure_preserves_the_error_and_leaves_no_archive(tmp_path, monkeypatch, failure):
    binding = dev_gate.capture_candidate_binding(_gate_repo(tmp_path))
    run = tmp_path / "run"
    run.mkdir()

    def stop(archive, destination):
        raise failure

    monkeypatch.setattr(dev_gate, "_safe_extract_zip", stop)
    with pytest.raises(type(failure)) as raised:
        dev_gate._export_phase(binding, run, "source")
    assert raised.value is failure
    assert not list(run.iterdir())


@pytest.mark.parametrize("failure", ["disk-full", "missing-commit"])
def test_archive_failure_blocks_export_without_leaving_files(tmp_path, monkeypatch, failure):
    binding = _binding(_manifest(), root=_gate_repo(tmp_path))
    run = tmp_path / "run"
    run.mkdir()

    def full_disk(**kwargs):
        raise OSError("disk full")

    if failure == "disk-full":
        monkeypatch.setattr(dev_gate.tempfile, "TemporaryFile", full_disk)
    with pytest.raises(dev_gate.GateBlock) as raised:
        dev_gate._export_phase(binding, run, "source")
    assert raised.value.code == "candidate_export_failed"
    if failure == "disk-full":
        assert "disk full" in raised.value.detail
    assert not list(run.iterdir())


def test_export_does_not_overwrite_or_remove_another_file(tmp_path):
    binding = dev_gate.capture_candidate_binding(_gate_repo(tmp_path))
    other = tmp_path / "candidate-source.zip"
    other.write_bytes(b"keep me")
    with other.open("rb") as held:
        dev_gate._export_phase(binding, tmp_path, "source")
        assert held.read() == b"keep me"
    assert other.read_bytes() == b"keep me"


def test_evidence_validator_rejects_missing_nested_fields() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "linux/3.10")

    del artifact["runner"]["module_sha256"]

    with pytest.raises(dev_gate.GateBlock, match="runner"):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_evidence_validator_rejects_wheel_check_without_isolated_runtime() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "linux/3.10")
    install = next(check for check in artifact["checks"] if check["id"] == "wheel-install-py310")
    install["runtime_environment"] = None

    with pytest.raises(dev_gate.GateBlock, match="runtime_environment"):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_evidence_validator_rejects_reused_runtime_venv_for_wheel_tests() -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "linux/3.10")
    runtime = next(
        check["runtime_environment"]
        for check in artifact["checks"]
        if check["id"] == "wheel-install-py310"
    )
    wheel_test = next(check for check in artifact["checks"] if check["id"] == "pytest-wheel-py310")
    wheel_test["runtime_environment"] = {**runtime, "role": "test"}
    wheel_test["tool"]["path"] = runtime["python_path"]
    wheel_test["argv"][0] = runtime["python_path"]
    wheel_test["import_provenance"] = {
        **wheel_test["import_provenance"],
        "expected_root": runtime["prefix"],
        "observed_path": str(Path(runtime["prefix"]) / "site-packages" / "agenttalk" / "__init__.py"),
    }

    with pytest.raises(dev_gate.GateBlock, match="reused the runtime contract venv"):
        dev_gate.validate_run_artifact(artifact, manifest)


def test_write_run_evidence_is_normalized_and_roundtrip_validated(tmp_path: Path) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    artifact = _leg_artifact(manifest, "macos/3.13")
    evidence = tmp_path / "evidence.json"
    _write_check_logs(artifact, tmp_path / "runner")

    digest = dev_gate.write_run_evidence(evidence, artifact, manifest)

    raw = evidence.read_bytes()
    assert raw.endswith(b"\n")
    assert digest == dev_gate.sha256_bytes(raw)
    assert json.loads(raw) == artifact
    assert os.path.isabs(artifact["checks"][0]["log"]["path"])
    for check in artifact["checks"]:
        log = check["log"]
        assert log["artifact_path"] == f"logs/{check['id']}.log"
        collected = evidence.parent / log["artifact_path"]
        assert collected.read_bytes() == Path(log["path"]).read_bytes()
        assert dev_gate.sha256_bytes(collected.read_bytes()) == log["sha256"]


def _write_check_logs(artifact: dict, directory: Path) -> None:
    directory.mkdir()
    for check in artifact["checks"]:
        path = directory / f"{check['id']}.log"
        path.write_text(f"Output for {check['id']}\n", encoding="utf-8")
        check["log"] = {"path": str(path.resolve()), "sha256": dev_gate.sha256_bytes(path.read_bytes())}
        for group in check.get("group_runs", []):
            group_path = directory / f"{check['id']}-{group['group']}.log"
            group_path.write_text("Group output\n", encoding="utf-8")
            group["log"] = {"path": str(group_path.resolve()), "sha256": dev_gate.sha256_bytes(group_path.read_bytes())}


def test_historical_evidence_without_artifact_path_still_validates() -> None:
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "linux/3.10")
    assert all(set(check["log"]) == {"path", "sha256"} for check in artifact["checks"])
    assert dev_gate.validate_run_artifact(artifact, manifest) == artifact


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_aggregate_reverifies_collected_logs(tmp_path: Path, damage: str) -> None:
    manifest = _manifest()
    binding = _binding(manifest, root=_gate_repo(tmp_path))
    artifacts = []
    roots = {}
    for index, (leg, part) in enumerate(dev_gate.expected_ci_inputs(manifest)):
        artifact = _leg_artifact(manifest, leg, part=part)
        _write_check_logs(artifact, tmp_path / f"runner-{index}")
        evidence = tmp_path / f"leg-{index}" / "evidence.json"
        dev_gate.write_run_evidence(evidence, artifact, manifest)
        artifacts.append(json.loads(evidence.read_text(encoding="utf-8")))
        roots[dev_gate.ci_input_label(leg, part)] = evidence.parent
    dev_gate.aggregate_leg_artifacts(manifest, "release", artifacts, binding, bundle_roots=roots)
    with pytest.raises(dev_gate.GateBlock, match="bundle root required"):
        dev_gate.aggregate_leg_artifacts(manifest, "release", artifacts, binding)
    last = artifacts[-1]
    log = roots[dev_gate.ci_input_label(last["ci_leg"], last.get("part"))] / last["checks"][-1]["log"]["artifact_path"]
    if damage == "missing":
        log.unlink()
    else:
        log.write_text("post-upload corruption", encoding="utf-8")
    with pytest.raises(dev_gate.GateBlock, match="evidence_log_invalid"):
        dev_gate.aggregate_leg_artifacts(manifest, "release", artifacts, binding, bundle_roots=roots)


def test_collection_rejects_oversize_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "linux/3.10")
    _write_check_logs(artifact, tmp_path / "runner")
    monkeypatch.setattr(dev_gate, "MAX_CHECK_LOG_BYTES", 64)
    log = artifact["checks"][0]["log"]
    Path(log["path"]).write_bytes(b"x" * 65)
    log["sha256"] = dev_gate.sha256_bytes(b"x" * 65)
    evidence = tmp_path / "bundle" / "evidence.json"
    with pytest.raises(dev_gate.GateBlock, match="check_log_size_exceeded"):
        dev_gate.write_run_evidence(evidence, artifact, manifest)
    assert not evidence.exists()
    assert not (evidence.parent / "logs" / f"{artifact['checks'][0]['id']}.log").exists()


def test_oversize_process_output_blocks_even_when_process_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dev_gate, "MAX_CHECK_LOG_BYTES", 64)
    outcome = dev_gate.run_command(
        check_id="oversize", argv=[sys.executable, "-c", "print('x' * 65)"],
        cwd=tmp_path, env=dict(os.environ), timeout_seconds=30, logs_dir=tmp_path / "logs",
    )
    assert outcome.returncode == 0
    assert outcome.status == "error"
    assert outcome.reason_code == "check_log_size_exceeded"


@pytest.mark.parametrize("relative", ["../outside.log", "/absolute.log", "logs/wrong-check.log"])
def test_evidence_rejects_invalid_artifact_log_reference(relative: str) -> None:
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "linux/3.10")
    artifact["checks"][0]["log"]["artifact_path"] = relative

    with pytest.raises(dev_gate.GateBlock, match="artifact_path is malformed"):
        dev_gate.validate_run_artifact(artifact, manifest)


@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_evidence_collection_rejects_unavailable_or_changed_log(tmp_path: Path, damage: str) -> None:
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "linux/3.10")
    _write_check_logs(artifact, tmp_path / "runner")
    path = Path(artifact["checks"][-1]["log"]["path"])
    if damage == "missing":
        path.unlink()
    else:
        path.write_text("changed since recording", encoding="utf-8")
    evidence = tmp_path / "bundle" / "dev-gate-evidence.json"

    with pytest.raises(dev_gate.GateBlock, match="evidence_log_collection_failed"):
        dev_gate.write_run_evidence(evidence, artifact, manifest)
    assert not evidence.exists()


@pytest.mark.parametrize("timed_out", [False, True], ids=["multiple-failures", "timeout"])
def test_collected_pytest_log_preserves_full_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, timed_out: bool,
) -> None:
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "linux/3.10")
    _write_check_logs(artifact, tmp_path / "runner")
    test_file = tmp_path / "test_product.py"
    test_file.write_text(
        "import sys\n"
        "def test_first():\n"
        "    print('product stdout first')\n"
        "    raise AssertionError('first assertion sentinel')\n"
        "def test_second():\n"
        "    print('product stdout second ' + 'x' * 6000)\n"
        "    print('product stderr second', file=sys.stderr)\n"
        "    raise AssertionError('second assertion sentinel')\n",
        encoding="utf-8",
    )
    if timed_out:
        # Deterministic timeout at the process boundary, with output already on disk.
        def timeout(argv, **kwargs):
            kwargs["stdout"].write("product stdout before timeout\nproduct stderr before timeout\n")
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        monkeypatch.setattr(dev_gate.subprocess, "run", timeout)
    outcome = dev_gate.run_command(
        check_id="pytest-source-py310",
        argv=[sys.executable, "-m", "pytest", "-q", "-rN", "-p", "no:cacheprovider", str(test_file)],
        cwd=tmp_path, env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        timeout_seconds=30, logs_dir=tmp_path / "runner",
    )
    assert outcome.status == ("timeout" if timed_out else "fail")
    check = next(c for c in artifact["checks"] if c["id"] == "pytest-source-py310")
    check.update(status=outcome.status, exit_code=outcome.returncode, reason_code=outcome.reason_code,
                 diagnostic=outcome.diagnostic, argv=list(outcome.argv))
    check["log"] = {"path": str(outcome.log_path), "sha256": dev_gate.sha256_bytes(outcome.log_path.read_bytes())}
    artifact.update(verdict="block", blockers=dev_gate._blockers_for_checks(artifact["checks"]))
    artifact["summary"].update(passed=len(artifact["checks"]) - 1, blocked=1)
    evidence = tmp_path / "bundle" / "dev-gate-evidence.json"

    dev_gate.write_run_evidence(evidence, artifact, manifest)

    uploaded = json.loads(evidence.read_text(encoding="utf-8"))
    for record in uploaded["checks"]:
        assert (evidence.parent / record["log"]["artifact_path"]).is_file()
    content = (evidence.parent / check["log"]["artifact_path"]).read_text(encoding="utf-8")
    if timed_out:
        assert "product stdout before timeout" in content
        assert "product stderr before timeout" in content
        assert "timed out after 30s" in content
    else:
        for marker in ("first assertion sentinel", "second assertion sentinel",
                       "product stdout first", "product stdout second", "product stderr second"):
            assert marker in content
        assert "first assertion sentinel" not in check["diagnostic"]
        assert len(check["diagnostic"]) <= 2000


def test_aggregate_evidence_roundtrips_with_exact_leg_input_digests(tmp_path: Path) -> None:
    manifest = dev_gate.validate_manifest(_manifest())
    binding = _binding(manifest, root=_gate_repo(tmp_path))
    artifacts = _ci_inputs(manifest)
    input_digests = {
        dev_gate.ci_input_label(artifact["ci_leg"], artifact.get("part")): format(index % 15 + 1, "x") * 64
        for index, artifact in enumerate(artifacts)
    }
    aggregate = dev_gate.aggregate_leg_artifacts(
        manifest,
        "release",
        artifacts,
        binding,
        input_sha256_by_leg=input_digests,
    )
    evidence = tmp_path / "aggregate.json"

    digest = dev_gate.write_aggregate_evidence(
        evidence,
        aggregate,
        manifest,
        current_binding=binding,
    )

    assert digest == dev_gate.sha256_bytes(evidence.read_bytes())
    assert [leg["artifact_sha256"] for leg in aggregate["legs"]] == list(input_digests.values())


def test_cli_exposes_no_skip_dev_gate_surface() -> None:
    parser = build_parser()

    local = parser.parse_args(
        [
            "dev-gate",
            "--profile",
            "release",
            "--python",
            "3.10=/opt/cpython310/python",
            "--evidence",
            "/opt/evidence.json",
        ]
    )
    assert local.cmd == "dev-gate"
    assert local.ci_leg is None and local.aggregate is None

    ci = parser.parse_args(["dev-gate", "--ci-leg", "linux/3.12"])
    assert ci.ci_leg == "linux/3.12"

    with pytest.raises(SystemExit):
        parser.parse_args(
            ["dev-gate", "--ci-leg", "linux/3.12", "--aggregate", "/opt/legs"]
        )


@pytest.mark.parametrize("outcome", ["pass", "block", "error", "disk-full", "interrupt"])
def test_cli_reports_the_run_folder_even_if_the_gate_stops(tmp_path, monkeypatch, capsys, outcome):
    repo = _gate_repo(tmp_path)
    temp = tmp_path / "external"
    args = build_parser().parse_args(["dev-gate", "--temp-root", str(temp)])
    monkeypatch.setattr(dev_gate, "discover_repo_root", lambda: repo)
    monkeypatch.setattr(dev_gate, "reenter_candidate_source", lambda *_: None)

    def checks(*args, **kwargs):
        if outcome in {"error", "disk-full"}:
            raise OSError("disk full")
        if outcome == "interrupt":
            raise KeyboardInterrupt
        return ["git-binding", "final-binding"]

    monkeypatch.setattr(dev_gate, "required_check_ids", checks)
    monkeypatch.setattr(dev_gate, "_requested_minors", lambda *_: ("local", None, []))
    monkeypatch.setattr(dev_gate, "write_run_evidence", lambda *_: "synthetic")
    if outcome == "disk-full":
        monkeypatch.setattr(dev_gate, "write_preflight_block_evidence", checks)
    if outcome == "block":
        (repo / "untracked").touch()
    if outcome == "interrupt":
        with pytest.raises(KeyboardInterrupt):
            cmd_dev_gate(args)
    else:
        assert cmd_dev_gate(args) == {"pass": 0, "block": 1, "error": 2, "disk-full": 2}[outcome]
    folder, = (p for p in temp.glob("agenttalk-dev-gate-*") if p.is_dir())
    output = capsys.readouterr()
    if outcome in {"interrupt", "disk-full"}:
        assert str(folder) in output.err
    else:
        assert json.loads(output.out)["run_root"] == str(folder)


def test_cli_early_block_emits_normalized_machine_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    evidence = tmp_path / "preflight.json"
    args = build_parser().parse_args(
        ["dev-gate", "--ci-leg", "linux/3.10", "--evidence", str(evidence)]
    )

    repo = _gate_repo(tmp_path)
    monkeypatch.setattr(dev_gate, "discover_repo_root", lambda: repo)
    monkeypatch.setattr(dev_gate, "reenter_candidate_source", lambda _root, _argv: None)

    def block(**_kwargs):
        raise dev_gate.GateBlock("ci_leg_platform_mismatch", "expected Linux")

    monkeypatch.setattr(dev_gate, "execute_gate", block)

    assert cmd_dev_gate(args) == 2
    emitted = json.loads(evidence.read_text(encoding="utf-8"))
    dev_gate.validate_preflight_artifact(emitted)
    assert emitted["verdict"] == "block"
    assert emitted["complete"] is False
    assert emitted["blocker"]["code"] == "ci_leg_platform_mismatch"
    summary = json.loads(capsys.readouterr().out)
    assert summary["evidence"] == str(evidence.resolve())
    assert summary["candidate_sha"] == emitted["subject"]["candidate_sha"]


def test_cli_unexpected_io_failure_emits_normalized_machine_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence = tmp_path / "preflight-io.json"
    args = build_parser().parse_args(["dev-gate", "--evidence", str(evidence)])
    repo = _gate_repo(tmp_path)
    monkeypatch.setattr(dev_gate, "discover_repo_root", lambda: repo)
    monkeypatch.setattr(dev_gate, "reenter_candidate_source", lambda _root, _argv: None)

    def fail(**_kwargs):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(dev_gate, "execute_gate", fail)

    assert cmd_dev_gate(args) == 2
    emitted = json.loads(evidence.read_text(encoding="utf-8"))
    dev_gate.validate_preflight_artifact(emitted)
    assert emitted["blocker"]["code"] == "gate_internal_error"


def test_reentry_executes_committed_export_despite_hidden_worktree_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    runner = repo / "src" / "agenttalk" / "dev_gate.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("COMMITTED = True\n", encoding="utf-8")
    (repo / "dev-gate.json").write_text('{"schema_version": 1}\n', encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "update-index", "--assume-unchanged", "src/agenttalk/dev_gate.py")
    runner.write_text("MUTATED = True\n", encoding="utf-8")
    assert _git(repo, "status", "--porcelain=v1") == ""
    external = tmp_path / "external"
    external.mkdir()
    monkeypatch.setattr(dev_gate, "_default_external_base", lambda _root, _store: external)
    real_run = subprocess.run
    observed: dict[str, str] = {}

    def run(argv, **kwargs):
        if argv[0] == sys.executable:
            committed_runner = Path(kwargs["env"]["PYTHONPATH"]) / "agenttalk" / "dev_gate.py"
            observed["runner"] = committed_runner.read_text(encoding="utf-8")
            candidate = committed_runner.parents[2]
            bootstrap = candidate.parent
            assert list(bootstrap.iterdir()) == [candidate]
            assert argv[1:4] == ["-I", "-c", dev_gate._ISOLATED_SOURCE_LAUNCHER]
            assert Path(argv[4]) == committed_runner.parent.parent
            return SimpleNamespace(returncode=7)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(dev_gate.subprocess, "run", run)

    assert dev_gate.reenter_candidate_source(repo, ["--profile", "release"]) == 7
    assert observed["runner"] == "COMMITTED = True\n"


def test_git_binding_ignores_environment_redirection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "dev-gate.json").write_text("{}\n", encoding="utf-8")
    runner = tmp_path / "src" / "agenttalk" / "dev_gate.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("# fixture runner\n", encoding="utf-8")
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.invalid")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "add", "dev-gate.json", "src/agenttalk/dev_gate.py")
    _git(tmp_path, "commit", "-m", "base")
    expected_sha = _git(tmp_path, "rev-parse", "HEAD")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "attacker-controlled-git-dir"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path.parent))

    binding = dev_gate.capture_candidate_binding(tmp_path)

    assert binding.clean is True
    assert binding.candidate_sha == expected_sha


def test_executable_resolution_ignores_candidate_relative_path_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_git = dev_gate._git_executable()
    fake_name = "git.exe" if os.name == "nt" else "git"
    fake = tmp_path / fake_name
    fake.write_text("not the real git\n", encoding="utf-8")
    if os.name != "nt":
        fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", "." + os.pathsep + str(real_git.parent))

    assert dev_gate._git_executable() == real_git


def test_git_and_gitleaks_child_path_exclude_candidate_absolute_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_git = dev_gate._git_executable()
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    fake_name = "git.exe" if os.name == "nt" else "git"
    fake = candidate / fake_name
    fake.write_text("not the real git\n", encoding="utf-8")
    if os.name != "nt":
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(candidate) + os.pathsep + str(real_git.parent))

    assert dev_gate._git_executable(candidate) == real_git
    child_env = dev_gate._gitleaks_environment(candidate)
    assert child_env["PATH"] == str(real_git.parent)
    assert str(candidate) not in child_env["PATH"]


def test_external_gate_paths_cannot_enter_candidate_or_store(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    store = tmp_path / "store"
    candidate.mkdir()
    store.mkdir()

    with pytest.raises(dev_gate.GateBlock, match="outside the candidate"):
        dev_gate._ensure_external(candidate / "evidence.json", candidate, store, "evidence")
    with pytest.raises(dev_gate.GateBlock, match="outside AGENTTALK_ROOT"):
        dev_gate._ensure_external(store / "temp", candidate, store, "temp")


# ---------------------------------------------- #378: per-test durations + Windows margin


_DURATIONS_ARGS = ["-q", "-rs", "--durations=0", "--durations-min=0"]
_TRACE_ARGS = ["-o", "faulthandler_timeout=900"]
_GATE_PYTEST_ARGS = _DURATIONS_ARGS + _TRACE_ARGS


def test_committed_pytest_args_add_per_test_durations_and_keep_skip_reasons() -> None:
    """#378 / #234: every pytest run prints every test's setup, call and teardown time into
    the existing, already-bound log; -q and -rs stay as they were."""
    manifest = dev_gate.validate_manifest(_manifest())
    assert manifest["checks"]["pytest"]["args"] == _GATE_PYTEST_ARGS


@pytest.mark.parametrize("args", [
    ["-q", "-rs", *_TRACE_ARGS], ["-q", "-rs", "--durations=0", *_TRACE_ARGS],
    ["-q", "--durations=0", "--durations-min=0", *_TRACE_ARGS],
    _DURATIONS_ARGS,
])
def test_manifest_rejects_pytest_args_missing_required_diagnostics(args: list[str]) -> None:
    manifest = _manifest()
    manifest["checks"]["pytest"]["args"] = args
    with pytest.raises(dev_gate.GateBlock, match="manifest_floor_weakened"):
        dev_gate.validate_manifest(manifest)


def test_committed_pytest_time_limits_are_pinned_per_os() -> None:
    """#378: retain 9,000 s per Windows group and 7,200 s per full POSIX run
    after two hosted runs showed the remaining room and runner variation; the
    Windows job ceiling went from 330 to 360 minutes on 2026-11-18 (ceiling stops)."""
    spec = dev_gate.validate_manifest(_manifest())["checks"]["pytest"]
    assert spec["timeout_seconds"] == 7200
    assert spec["windows_timeout_seconds"] == 9000
    assert "#378" in spec["windows_timeout_reason"]
    reason = spec["windows_timeout_reason"]
    for observed in ("3962 s (44%)", "4 h 18 min (78%)", "72 minutes", "A and B balanced on every leg",
                     "234", "240", "five recent ungrouped runs", "41-65 s", "42306971465", "42419154846",
                     "+17.5%", "retain 9000 seconds", "330-minute", "360 minutes", "44264760386",
                     "no failing test", "four jobs", "165-minute", "37 master runs", "sample maximum", "6449 s",
                     "4566 s", "1.95 times", "214 minutes", "44956093100", "116.4 minutes", "119.75 minutes",
                     "six jobs", "8636 s", "46253439182", "5219 s", "1.92 times", "8625 s"):
        assert observed in reason, observed


@pytest.mark.parametrize("change", [
    {"windows_timeout_seconds": 0},
    {"windows_timeout_seconds": -1},
    {"windows_timeout_seconds": "9000"},
    {"windows_timeout_seconds": True},
    {"windows_timeout_seconds": 7199},
    {"windows_timeout_reason": ""},
    {"windows_timeout_reason": 378},
])
def test_manifest_validates_the_windows_pytest_limit(change: dict) -> None:
    manifest = _manifest()
    manifest["checks"]["pytest"].update(change)
    with pytest.raises(dev_gate.GateBlock, match="windows_timeout"):
        dev_gate.validate_manifest(manifest)


@pytest.mark.parametrize("missing", ["windows_timeout_seconds", "windows_timeout_reason"])
def test_manifest_requires_the_windows_limit_and_its_reason_together(missing: str) -> None:
    manifest = _manifest()
    manifest["checks"]["pytest"].pop(missing)
    with pytest.raises(dev_gate.GateBlock, match="windows_timeout"):
        dev_gate.validate_manifest(manifest)


def test_windows_pytest_limit_is_only_for_the_pytest_check() -> None:
    manifest = _manifest()
    manifest["checks"]["ruff"]["windows_timeout_seconds"] = 900
    with pytest.raises(dev_gate.GateBlock):
        dev_gate.validate_manifest(manifest)


@pytest.mark.parametrize("platform_label, expected", [("windows", 9000), ("linux", 7200), ("macos", 7200)])
def test_run_pytest_mode_uses_the_windows_limit_only_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform_label: str, expected: int,
) -> None:
    """The per-OS limit reaches the real pytest run, and every pytest run carries the
    durations-unavailable note for a timeout. A CI leg is already refused unless it runs
    on its declared OS (ci_leg_platform_mismatch), so the platform IS the leg's OS."""
    interpreter = dev_gate.InterpreterInfo(
        requested=f"{sys.version_info.major}.{sys.version_info.minor}",
        path=Path(sys.executable).resolve(),
        implementation="CPython",
        version=platform.python_version(),
    )
    monkeypatch.setattr(dev_gate, "_probe_python_module", lambda *_a, **_k: "pytest 8.0.0")
    monkeypatch.setattr(dev_gate, "import_probe", lambda *_a, **_k: None)
    monkeypatch.setattr(dev_gate, "_platform_label", lambda: platform_label)
    calls: list[dict] = []

    def run(**kwargs):
        calls.append(kwargs)
        log_path = kwargs["logs_dir"] / f"{kwargs['check_id']}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("collected\n", encoding="utf-8")
        return dev_gate.CommandOutcome(
            argv=tuple(kwargs["argv"]), returncode=0, duration_ms=1, status="pass",
            reason_code=None, diagnostic="", log_path=log_path,
        )

    monkeypatch.setattr(dev_gate, "run_command", run)
    dev_gate._run_pytest_mode(
        mode="source", interpreter=interpreter, source_root=tmp_path,
        import_root=tmp_path / "src", env=dev_gate._base_env(tmp_path),
        expected_version="0.78.1", manifest=_manifest(),
        basetemp=tmp_path / "pytest-temp", logs_dir=tmp_path / "logs",
    )
    assert calls[-1]["timeout_seconds"] == expected
    assert calls[-1]["timeout_note"] == dev_gate.PYTEST_DURATIONS_UNAVAILABLE
    argv = list(calls[-1]["argv"])
    start = argv.index("-q")
    assert argv[start:start + len(_GATE_PYTEST_ARGS)] == _GATE_PYTEST_ARGS


def _many_tests_file(tmp_path: Path, count: int) -> Path:
    test_file = tmp_path / "test_many.py"
    test_file.write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('case', "
        f"[f'long-parametrized-identifier-{{i:04d}}-' + 'x' * 60 for i in range({count})])\n"
        "def test_case(case):\n"
        "    assert case\n"
        "@pytest.mark.skip(reason='skip reason stays visible')\n"
        "def test_skipped():\n"
        "    pass\n",
        encoding="utf-8",
    )
    return test_file


def test_real_pytest_durations_keep_the_final_result_line_in_the_diagnostic_tail(tmp_path: Path) -> None:
    """With the committed arguments, a real pytest run prints a durations line for every
    phase of every test BEFORE the short summary and the final result line, so the gate's
    2,000-character diagnostic tail still ends with the final result line."""
    count = 150
    test_file = _many_tests_file(tmp_path, count)
    outcome = dev_gate.run_command(
        check_id="pytest-source-py310",
        argv=[sys.executable, "-m", "pytest", *_manifest()["checks"]["pytest"]["args"],
              "-p", "no:cacheprovider", str(test_file)],
        cwd=tmp_path, env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        timeout_seconds=120, logs_dir=tmp_path / "logs",
    )
    assert outcome.status == "pass", outcome.diagnostic
    log = outcome.log_path.read_text(encoding="utf-8")
    assert "slowest durations" in log
    phases = [line for line in log.splitlines() if re.match(r"^\d+\.\d\ds (setup|call|teardown) ", line)]
    assert len(phases) >= 3 * count  # every phase of every test, zero-length ones included
    assert len(log) > 2000 and len(outcome.diagnostic) <= 2000
    last = outcome.diagnostic.rstrip("\n").splitlines()[-1]
    assert re.search(rf"\b{count} passed, 1 skipped in ", last), last
    assert log.index("slowest durations") < log.index("SKIPPED [1]") < log.rindex(last)


def _short_trace_args() -> list[str]:
    args = _manifest()["checks"]["pytest"]["args"]
    return [arg.replace("faulthandler_timeout=900", "faulthandler_timeout=0.5") for arg in args]


def _bundled_pytest_log(tmp_path: Path, outcome: dev_gate.CommandOutcome, *, grouped: bool) -> str:
    """Put the real log in a sample run and read the copy saved with the evidence."""
    manifest = _manifest()
    artifact = _leg_artifact(manifest, "windows/3.10" if grouped else "linux/3.10")
    _write_check_logs(artifact, tmp_path / "other-logs")
    check = next(c for c in artifact["checks"] if c["id"] == "pytest-source-py310")
    record = check["group_runs"][0] if grouped else check
    record["log"] = {"path": str(outcome.log_path), "sha256": dev_gate.sha256_bytes(outcome.log_path.read_bytes())}
    if outcome.status == "timeout":
        record.update(status="timeout", exit_code=None)
        check.update(dev_gate._change_record_failure(check, "pytest_group_failed", outcome.diagnostic))
        artifact.update(verdict="block", blockers=dev_gate._blockers_for_checks(artifact["checks"]))
        artifact["summary"].update(passed=len(artifact["checks"]) - 1, blocked=1)
    evidence = tmp_path / "bundle" / "dev-gate-evidence.json"
    dev_gate.write_run_evidence(evidence, artifact, manifest)
    return (evidence.parent / record["log"]["artifact_path"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("parallel", [False, True], ids=["group", "xdist"])
@pytest.mark.parametrize("trace", [False, True], ids=["below-limit", "over-limit"])
def test_gate_log_keeps_thread_locations_and_test_results(tmp_path: Path, parallel: bool, trace: bool) -> None:
    """A long test reports where both threads are waiting, then finishes normally."""
    (tmp_path / "test_pause.py").write_text(
        "import threading, time\n"
        "def helper():\n"
        "    time.sleep(1.5)\n"
        "def test_pause():\n"
        "    thread = threading.Thread(target=helper)\n"
        "    thread.start()\n"
        "    time.sleep(1.5)\n"
        "    thread.join()\n",
        encoding="utf-8",
    )
    spec = _manifest()["checks"]["pytest"]
    args = _short_trace_args() if trace else spec["args"]
    args.extend(["-p", "no:cacheprovider", "--basetemp", str(tmp_path / "temp")])
    if parallel:
        argv = dev_gate.isolated_tool_argv(
            sys.executable, "pytest", *args, *spec["posix_parallel_args"], "test_pause.py",
        )
    else:
        argv = [sys.executable, "-I", "-c", dev_gate._ISOLATED_PYTEST_GROUP_LAUNCHER, "pytest", "",
                str(tmp_path / "selection.json"), *args, "test_pause.py"]
    outcome = dev_gate.run_command(
        check_id="pytest-source-py310", argv=argv, cwd=tmp_path, env=dev_gate._base_env(tmp_path),
        timeout_seconds=60, logs_dir=tmp_path / "logs",
    )
    assert outcome.status == "pass", outcome.diagnostic
    log = _bundled_pytest_log(tmp_path, outcome, grouped=not parallel)
    if trace:
        assert "Timeout (" in log
        assert 'test_pause.py", line 7 in test_pause' in log
        assert 'test_pause.py", line 3 in helper' in log
    else:
        assert "Timeout (" not in log and "most recent call first" not in log
    phases = re.findall(r"^(\d+\.\d+)s (\w+) +test_pause\.py::test_pause$", log, re.M)
    assert sorted(phase for _, phase in phases) == ["call", "setup", "teardown"]
    assert next(float(seconds) for seconds, phase in phases if phase == "call") >= 1.5
    assert re.search(r"1 passed in ", outcome.diagnostic.splitlines()[-1])


def test_timed_out_pytest_run_states_its_durations_are_unavailable(tmp_path: Path) -> None:
    """A pytest run killed by its time limit never prints durations; the log and the
    diagnostic say they are unavailable, so nothing can read the run as zero seconds."""
    test_file = tmp_path / "test_slow.py"
    test_file.write_text("import time\ndef test_sleeps():\n    time.sleep(60)\n", encoding="utf-8")
    outcome = dev_gate.run_command(
        check_id="pytest-source-py310",
        argv=[sys.executable, "-m", "pytest", *_short_trace_args(),
              "-p", "no:cacheprovider", str(test_file)],
        cwd=tmp_path, env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        timeout_seconds=5, logs_dir=tmp_path / "logs",
        timeout_note=dev_gate.PYTEST_DURATIONS_UNAVAILABLE,
    )
    assert outcome.status == "timeout"
    log = _bundled_pytest_log(tmp_path, outcome, grouped=True)
    assert 'test_slow.py", line 3 in test_sleeps' in log
    assert "slowest durations" not in log
    assert log.rstrip("\n").endswith(dev_gate.PYTEST_DURATIONS_UNAVAILABLE)
    assert "timed out after 5s" in log
    assert dev_gate.PYTEST_DURATIONS_UNAVAILABLE in outcome.diagnostic
    assert "unavailable" in dev_gate.PYTEST_DURATIONS_UNAVAILABLE


def test_run_command_without_a_note_adds_nothing_after_the_timeout_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(dev_gate.subprocess, "run", timeout)
    outcome = dev_gate.run_command(
        check_id="ruff", argv=[sys.executable, "-c", "pass"], cwd=tmp_path,
        env=dict(os.environ), timeout_seconds=7, logs_dir=tmp_path / "logs",
    )
    assert outcome.log_path.read_text(encoding="utf-8").strip() == "agenttalk dev-gate: timed out after 7s"
