"""Regression checks for the installed and explicit source runtime forms."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

import pytest

import agenttalk
from agenttalk import cli, doctor, skill_currency, supervisor
from agenttalk.wrapper import prompt, run
from agenttalk.store import Store


def _source_files(store):
    package = store.root / "src" / "agenttalk"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").touch()
    (package / "__main__.py").touch()


@pytest.mark.skipif(os.name != "nt", reason="the generated command shim runs on Windows")
@pytest.mark.parametrize("installed", [True, False], ids=["installed-nonzero", "missing"])
def test_installed_shim_only_suggests_install_for_missing_package(tmp_path, installed):
    runtime = tmp_path / "runtime"
    venv.EnvBuilder(with_pip=False).create(runtime)
    python = runtime / "Scripts" / "python.exe"
    if installed:
        package = runtime / "Lib" / "site-packages" / "agenttalk"
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "__main__.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    shim = tmp_path / "agenttalk.cmd"
    shim.write_bytes(supervisor.agenttalk_shim(str(python)).encode("utf-8"))
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP") if k in os.environ}
    env["ERRORLEVEL"] = "0"
    env["ATK_FAKE_SECRET"] = "made-up-test-secret"
    result = subprocess.run(
        [str(Path(env["SystemRoot"]) / "System32" / "cmd.exe"), "/d", "/c", str(shim), "check"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == (3 if installed else 1)
    assert ("pip --user" in result.stderr) is (not installed)


@pytest.mark.parametrize("source", [False, True], ids=["installed", "source"])
def test_generated_module_flags_splat_as_whole_arguments(store, source):
    shell = shutil.which("pwsh")
    if shell is None:
        pytest.skip("PowerShell is unavailable")
    if source:
        _source_files(store)
    supervisor.init(store, python_exe=sys.executable, source_checkout=source)
    script = (store.dir / "supervisor.ps1").read_text(encoding="utf-8-sig")
    lines = []
    for name in ("$SrcOnPyPath = ", "$AgenttalkModuleFlags = "):
        matches = [line for line in script.splitlines() if line.startswith(name)]
        assert len(matches) == 1
        lines.append(matches[0])
    python = "'" + sys.executable.replace("'", "''") + "'"
    command = "\n".join(
        [
            *lines,
            f"& {python} -c 'import sys, json; print(json.dumps(sys.argv[1:]))' @AgenttalkModuleFlags -m x",
        ]
    )
    keep = ("SystemRoot", "WINDIR", "TEMP", "TMP", "PATHEXT", "ComSpec")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env["ATK_FAKE_SECRET"] = "made-up-test-secret"
    result = subprocess.run(
        [shell, "-NoProfile", "-Command", command], env=env, input="", capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ([] if source else ["-I"]) + ["-m", "x"]


@pytest.mark.parametrize("source", [False, True])
def test_init_and_validation_use_same_recorded_mode(store, source):
    args = ["--root", str(store.root), "supervise", "--init"]
    if source:
        _source_files(store)
        args.append("--source-checkout")
    assert cli.main(args) == 0
    assert supervisor.recorded_source_mode(store) is source
    assert supervisor.validate_artifact_bundle(store)["ok"]


@pytest.mark.parametrize("source", [False, True])
def test_init_validates_in_selected_runtime_process(store, tmp_path, source):
    runtime = tmp_path / "runtime"
    venv.EnvBuilder(with_pip=False).create(runtime)
    python = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (
        runtime / "Lib/site-packages"
        if os.name == "nt"
        else runtime / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    )
    package_root = store.root / "src" if source else site
    package_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(Path(agenttalk.__file__).parent, package_root / "agenttalk")
    supervisor.init(store, python_exe=str(python), source_checkout=source)
    env = {
        key: os.environ[key]
        for key in ("SystemRoot", "WINDIR", "USERPROFILE", "LOCALAPPDATA", "TEMP", "TMP")
        if key in os.environ
    }
    env["ATK_FAKE_SECRET"] = "made-up-test-secret"
    if source:
        env["PYTHONPATH"] = str(package_root)
    command = [
        str(python),
        *([] if source else ["-I"]),
        "-c",
        "import agenttalk; from agenttalk.store import Store; "
        "from agenttalk.supervisor import validate_artifact_bundle; "
        "import sys; validate_artifact_bundle(Store(sys.argv[1])); print(agenttalk.__file__)",
        str(store.root),
    ]
    result = subprocess.run(command, cwd=store.root, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).is_relative_to(package_root)


@pytest.mark.parametrize("source", [False, True])
def test_doctor_reports_runtime_mode_for_claude_only_supervisor(store, source):
    if source:
        _source_files(store)
    supervisor.init(store, source_checkout=source)
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": {"cli": "claude"}}}))
    report = doctor.run(store.root)
    mode = "source" if source else "installed"
    assert any(f"supervisor runtime mode: {mode} (recorded in supervisor.ps1)" in c.details for c in report.checks)


def test_source_checkout_does_not_silently_skip_existing_scripts(store, capsys):
    supervisor.init(store)
    assert cli.main(["--root", str(store.root), "supervise", "--init", "--source-checkout"]) != 0
    assert "--force" in capsys.readouterr().err
    assert not supervisor.recorded_source_mode(store)


def test_source_checkout_requires_init(store, capsys):
    assert cli.main(["--root", str(store.root), "supervise", "--refresh-scripts", "--source-checkout"]) != 0
    assert "--init" in capsys.readouterr().err


@pytest.mark.parametrize("result,reason", [((1, "access denied"), "access denied"), ((0, "not json"), "not json")])
def test_runtime_probe_reports_actual_failure(tmp_path, result, reason):
    message = run.preflight_agenttalk_runtime(workspace_root=tmp_path, runner=lambda *args: result)
    assert "runtime check could not run" in message
    assert reason in message
    assert "install agenttalk" not in message


def test_strict_installed_rule_uses_isolation(tmp_path):
    python = tmp_path / "python.exe"
    python.touch()
    result = prompt.strict_reply_invocation("claude", ["claude", "--permission-mode", "dontAsk"], str(python))
    assert result.endswith('" -I -m agenttalk')


def test_skill_rule_accepts_isolated_invocation():
    text = 'When AGENTTALK_PY is set, use `"$AGENTTALK_PY" -I -m agenttalk`; otherwise use the project form.'
    assert skill_currency._RULE_RE.search(text)


def test_skill_rule_does_not_treat_interactive_flag_as_isolation():
    text = 'When AGENTTALK_PY is set, use `"$AGENTTALK_PY" -i -m agenttalk`; otherwise use the project form.'
    assert not skill_currency._RULE_RE.search(text)


def test_checkout_layout_does_not_select_source_mode(store):
    package = store.root / "src" / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    bundle = supervisor._marker_placeholder_bundle(store)
    assert b"$SrcOnPyPath = $false" in bundle["supervisor.ps1"]


def test_source_mode_is_explicitly_recorded(store):
    bundle = supervisor._marker_placeholder_bundle(store, source_checkout=True)
    assert b"$SrcOnPyPath = $true" in bundle["supervisor.ps1"]


def test_init_notices_checkout_and_keeps_installed_mode(store, capsys):
    package = store.root / "src" / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    assert cli.main(["--root", str(store.root), "supervise", "--init"]) == 0
    assert "installed mode selected; use --source-checkout for source mode" in capsys.readouterr().out
    assert not supervisor.recorded_source_mode(store)


def test_source_supervisor_records_and_uses_source(store):
    _source_files(store)
    supervisor.init(store, source_checkout=True)
    assert supervisor.recorded_source_mode(store)
    shim = (store.dir / "bin" / "agenttalk.cmd").read_text()
    assert "PYTHONPATH=" in shim and '"%AGENTTALK_PYTHON%" -m agenttalk' in shim
    inspection = supervisor.inspect_artifact_bundle(store)
    assert inspection["ok"], inspection["errors"]
    assert len({entry["generator_generation"] for entry in inspection["markers"].values()}) == 1
    assert {"supervisor.ps1", "deadman.ps1", "bin/agenttalk.cmd"} <= inspection["markers"].keys()


def test_runtime_identity_requires_deliberate_source(tmp_path, monkeypatch):
    package = tmp_path / "checkout" / "src" / "agenttalk"
    package.mkdir(parents=True)
    bound = package / "__init__.py"
    bound.touch()
    (package.parent.parent / "pyproject.toml").touch()
    other = tmp_path / "installed.py"
    other.touch()
    monkeypatch.setattr(agenttalk, "__file__", str(bound))
    monkeypatch.setattr(run, "_run_startup_check", lambda *a: (0, json.dumps({"file": str(other)})))
    with pytest.raises(ValueError):
        run.select_runtime_mode(sys.executable, tmp_path, {})
    assert run.select_runtime_mode(sys.executable, tmp_path, {"PYTHONPATH": str(package.parent)}) == "source"
    monkeypatch.setattr(run, "_run_startup_check", lambda *a: (0, json.dumps({"file": str(bound)})))
    assert run.select_runtime_mode(sys.executable, tmp_path, {"PYTHONPATH": str(package.parent)}) == "installed"


def test_source_runtime_does_not_hide_probe_denial(tmp_path, monkeypatch):
    package = tmp_path / "checkout" / "src" / "agenttalk"
    package.mkdir(parents=True)
    bound = package / "__init__.py"
    bound.touch()
    (package.parent.parent / "pyproject.toml").touch()
    monkeypatch.setattr(agenttalk, "__file__", str(bound))

    def denied(*args):
        raise PermissionError("denied")

    monkeypatch.setattr(run, "_run_startup_check", denied)
    with pytest.raises(ValueError):
        run.select_runtime_mode(sys.executable, tmp_path, {"PYTHONPATH": str(package.parent)})


def test_source_runtime_allows_a_missing_isolated_install(tmp_path, monkeypatch):
    package = tmp_path / "checkout" / "src" / "agenttalk"
    package.mkdir(parents=True)
    bound = package / "__init__.py"
    bound.touch()
    (package.parent.parent / "pyproject.toml").touch()
    monkeypatch.setattr(agenttalk, "__file__", str(bound))
    monkeypatch.setattr(
        run, "_run_startup_check", lambda *args: (1, "ModuleNotFoundError: No module named 'agenttalk'")
    )
    assert run.select_runtime_mode(sys.executable, tmp_path, {"PYTHONPATH": str(package.parent)}) == "source"


def test_other_installation_is_not_a_source_checkout(tmp_path, monkeypatch):
    package = tmp_path / "site-packages" / "agenttalk"
    package.mkdir(parents=True)
    bound = package / "__init__.py"
    bound.touch()
    other = tmp_path / "other.py"
    other.touch()
    monkeypatch.setattr(agenttalk, "__file__", str(bound))
    monkeypatch.setattr(run, "_run_startup_check", lambda *a: (0, json.dumps({"file": str(other)})))
    with pytest.raises(ValueError):
        run.select_runtime_mode(sys.executable, tmp_path, {"PYTHONPATH": str(package.parent)})


def test_editable_install_matching_bound_file_is_installed(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    package = checkout / "src" / "agenttalk"
    package.mkdir(parents=True)
    bound = package / "__init__.py"
    bound.touch()
    (checkout / "pyproject.toml").touch()
    venv_root = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(venv_root)
    python = venv_root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (
        venv_root / "Lib/site-packages"
        if os.name == "nt"
        else venv_root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    )
    site.mkdir(parents=True, exist_ok=True)
    (site / "editable.pth").write_text(str(package.parent) + "\n")
    monkeypatch.setattr(agenttalk, "__file__", str(bound))
    env = {"PYTHONPATH": str(package.parent)}
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    assert run.select_runtime_mode(str(python), tmp_path, env) == "installed"


@pytest.mark.parametrize("source", [False, True])
def test_supervisor_admits_the_effective_runtime_command(tmp_path, source):
    row = {
        "cli": "codex",
        "wrapped": True,
        "launch": {
            "windows_file": "python.exe",
            "windows_args": [
                "-m",
                "agenttalk",
                "wrap",
                "--for",
                "alpha",
                "--cli",
                "codex",
                "--loop",
                "--",
                "codex.exe",
            ],
        },
    }
    candidate, error = supervisor._effective_launch_candidate(
        row,
        population="regular",
        agent="alpha",
        root=tmp_path,
        source_checkout=source,
    )
    assert error is None
    assert candidate.argv[0] == ("-m" if source else "-I")


def test_supervisor_recognizes_its_added_isolation_flag():
    command = "python -I -m agenttalk wrap --for alice --cli codex --loop -- codex"
    assert supervisor._agenttalk_argv(command) == ["wrap", "--for", "alice", "--cli", "codex", "--loop", "--", "codex"]


@pytest.mark.parametrize("source", [False, True])
def test_doctor_uses_recorded_source_mode(store, monkeypatch, source):
    package = store.root / "src" / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (store.dir / "supervisor.ps1").write_text(f"$SrcOnPyPath = ${str(source).lower()}\n")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    env, _ = doctor._probe_env(store, {"agenttalk_py": sys.executable}, {})
    assert (str(store.root / "src") in env.get("PYTHONPATH", "")) is source


@pytest.mark.parametrize("source", [False, True])
def test_doctor_runtime_check_uses_recorded_mode(store, monkeypatch, source):
    (store.dir / "supervisor.ps1").write_text(f"$SrcOnPyPath = ${str(source).lower()}\n")
    seen = {}
    monkeypatch.setattr(run, "preflight_agenttalk_runtime", lambda **kwargs: seen.update(kwargs))
    doctor._check_agenttalk_runtime(store.root)
    assert seen["source"] is source


def test_doctor_reports_invalid_recorded_mode(store):
    (store.dir / "supervisor.ps1").write_text("$SrcOnPyPath = $maybe\n")
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alpha": {"cli": "codex"}}}))
    check = doctor._check_supervised_codex(store)
    assert check.status == "error"
    assert "source mode" in check.details


def test_manual_source_preflight_keeps_selected_pythonpath(tmp_path, monkeypatch):
    selected = str(tmp_path / "selected" / "src")
    seen = {}
    monkeypatch.setattr(run, "_child_env", lambda *args: {"AGENTTALK_PY": sys.executable, "PYTHONPATH": selected})

    def runner(argv, cwd, env, timeout):
        seen.update(env)
        return 0, json.dumps({"file": str(tmp_path / "agenttalk" / "__init__.py")})

    run.preflight_agenttalk_runtime(workspace_root=tmp_path, source=True, runner=runner)
    assert seen["PYTHONPATH"] == selected


def test_runtime_preflight_rejects_missing_probe_identity(tmp_path):
    result = run.preflight_agenttalk_runtime(workspace_root=tmp_path, runner=lambda *args: (0, "not json"))
    assert result is not None


def test_runtime_preflight_rejects_unrecognized_probe_failure(tmp_path):
    result = run.preflight_agenttalk_runtime(workspace_root=tmp_path, runner=lambda *args: (1, "probe failed"))
    assert result is not None


@pytest.mark.parametrize("source", [False, True])
def test_doctor_probe_loads_recorded_runtime(store, tmp_path, source):
    venv_root = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(venv_root)
    python = venv_root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (
        venv_root / "Lib/site-packages"
        if os.name == "nt"
        else venv_root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    )
    for root, label in [(site, "installed"), (store.root / "src", "source")]:
        package = root / "agenttalk"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "__main__.py").write_text(f"print({label!r})\n")
    codex = tmp_path / "codex.exe"
    codex.touch()
    (store.dir / "supervisor.ps1").write_text(f"$SrcOnPyPath = ${str(source).lower()}\n")
    (store.dir / "supervisor.json").write_text(
        json.dumps({"agents": {"alpha": {"cli": "codex", "launch": {"windows_file": str(codex)}}}})
    )
    shim = store.dir / "bin" / "agenttalk.cmd"
    shim.parent.mkdir(exist_ok=True)
    shim.write_text(f'if not defined AGENTTALK_PYTHON set "AGENTTALK_PYTHON={python}"\n')

    def runner(exe, args, timeout, cwd, env):
        if args == ["--version"]:
            return 0, "codex"
        result = subprocess.run([exe, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        return result.returncode, result.stdout + result.stderr

    check = doctor._check_supervised_codex(store, runner=runner)
    assert check.data["codex"][0]["agenttalk_version"] == ("source" if source else "installed")


@pytest.mark.parametrize("kind", ["file", "package"])
def test_isolated_invocation_keeps_working_folder_and_store(tmp_path, kind):
    # A harmless stand-in marks any accidental import from the working folder.
    marker = tmp_path / "collision-ran"
    if kind == "file":
        module = tmp_path / "agenttalk.py"
    else:
        package = tmp_path / "agenttalk"
        package.mkdir()
        module = package / "__init__.py"
    module.write_text(f"open({str(marker)!r}, 'w').write('local')\n")
    venv_root = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(venv_root)
    python = venv_root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (
        venv_root / "Lib/site-packages"
        if os.name == "nt"
        else venv_root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    )
    installed = site / "agenttalk"
    installed.mkdir(parents=True)
    (installed / "__init__.py").touch()
    (installed / "__main__.py").write_text(
        "import json, os, sys; print(json.dumps([os.getcwd(), os.environ['AGENTTALK_ROOT'], sys.path]))"
    )
    root = tmp_path / "store"
    env = {"AGENTTALK_ROOT": str(root)}
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    result = subprocess.run(
        [str(python), *run.runtime_module_args(source=False)],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    cwd, recorded_root, paths = json.loads(result.stdout)
    assert Path(cwd) == tmp_path and recorded_root == str(root)
    assert str(tmp_path) not in paths and "" not in paths
    assert not marker.exists()


@pytest.mark.parametrize("kind", ["file", "package"])
def test_installed_agenttalk_wins_and_respects_store_selection(tmp_path, kind):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    implicit = tmp_path / "implicit"
    explicit = tmp_path / "explicit"
    Store(implicit).init(["implicit-agent"])
    Store(explicit).init(["explicit-agent"])
    marker = workspace / "local-ran"
    if kind == "file":
        local = workspace / "agenttalk.py"
    else:
        (workspace / "agenttalk").mkdir()
        local = workspace / "agenttalk" / "__init__.py"
    local.write_text(f"open({str(marker)!r}, 'w').write('local')\n")
    venv_root = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(venv_root)
    python = venv_root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (
        venv_root / "Lib/site-packages"
        if os.name == "nt"
        else venv_root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    )
    shutil.copytree(Path(agenttalk.__file__).parent, site / "agenttalk", ignore=shutil.ignore_patterns("__pycache__"))
    env = {
        "AGENTTALK_ROOT": str(implicit),
        "USERPROFILE": str(tmp_path),
        "LOCALAPPDATA": str(tmp_path),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "ATK_FAKE_SECRET": "made-up-test-secret",
    }
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    command = [str(python), *run.runtime_module_args(source=False)]
    implicit_result = subprocess.run([*command, "status"], cwd=workspace, env=env, capture_output=True, text=True)
    explicit_result = subprocess.run(
        [*command, "--root", str(explicit), "status"], cwd=workspace, env=env, capture_output=True, text=True
    )
    assert implicit_result.returncode == 0 and "implicit-agent" in implicit_result.stdout
    assert explicit_result.returncode == 0 and "explicit-agent" in explicit_result.stdout
    assert not marker.exists()


@pytest.mark.parametrize("incomplete", [False, True], ids=["missing", "namespace-only"])
def test_source_init_refuses_when_selected_runtime_cannot_resolve_checkout(store, capsys, incomplete):
    supervisor.init(store, python_exe=sys.executable)
    before = {name: (store.dir / name).read_bytes() for name in supervisor.ARTIFACT_RELATIVE_PATHS}
    if incomplete:
        package = store.root / "src" / "agenttalk"
        package.mkdir(parents=True)
        (package / "__main__.py").write_text("", encoding="utf-8")
    result = cli.main(["--root", str(store.root), "supervise", "--init", "--force", "--source-checkout"])
    captured = capsys.readouterr()
    assert result != 0
    assert len(captured.err.strip().splitlines()) == 1
    assert "src/agenttalk" in captured.err and "--source-checkout" in captured.err
    assert {name: (store.dir / name).read_bytes() for name in supervisor.ARTIFACT_RELATIVE_PATHS} == before
    assert not supervisor.recorded_source_mode(store)
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": {"cli": "claude"}}}))
    report = doctor.run(store.root)
    assert not any("supervisor runtime mode: source" in check.details for check in report.checks)
    (store.dir / "supervisor.json").write_text(
        json.dumps({"agents": {"alice": {"cli": "codex", "launch": {"windows_file": sys.executable}}}})
    )
    check = doctor._check_supervised_codex(store, runner=lambda *args: (0, "installed"))
    assert check.data["codex"][0]["runtime_mode"] == "installed"


def test_source_init_refuses_unusable_selected_python(store, tmp_path):
    package = store.root / "src" / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "__main__.py").touch()
    python = str(tmp_path / "missing-python.exe")
    with pytest.raises(supervisor.ArtifactValidationError) as error:
        supervisor.init(store, python_exe=python, source_checkout=True)
    assert python in str(error.value)
    assert "python -m agenttalk supervise --init --force --source-checkout" in str(error.value)
    assert "--python" not in str(error.value)
    assert "omit --source-checkout" not in str(error.value)
    assert not (store.dir / "supervisor.ps1").exists()


def test_source_init_rejects_runtime_shadowed_by_startup_hook(store):
    _source_files(store)
    installed = store.root / "installed"
    package = installed / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (store.root / "src" / "sitecustomize.py").write_text(
        "import sys\nsys.path.insert(0, " + repr(str(installed)) + ")\n", encoding="utf-8"
    )
    with pytest.raises(supervisor.ArtifactValidationError, match="source-checkout"):
        supervisor.init(store, python_exe=sys.executable, source_checkout=True)
    assert not (store.dir / "supervisor.ps1").exists()


def test_doctor_does_not_claim_source_for_old_bad_source_marker(store):
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    (store.dir / "supervisor.json").write_text(
        json.dumps({"agents": {"alice": {"cli": "codex", "launch": {"windows_file": sys.executable}}}})
    )
    check = doctor._check_supervised_codex(store, runner=lambda *args: (0, "installed"))
    assert not check.data or all(entry["runtime_mode"] != "source" for entry in check.data.get("codex", []))


def test_doctor_reports_missing_pinned_python_in_source_mode(store, tmp_path, monkeypatch):
    _source_files(store)
    python = str(tmp_path / "missing-python.exe")
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    monkeypatch.setattr(doctor, "_read_supervisor_ps1_pin", lambda store: python)
    report = doctor.run(store.root)
    mode = next(item for item in report.checks if item.name == "supervisor_runtime_mode")
    assert mode.status == "error"
    assert "Source mode is recorded, but cannot run Python" in mode.details
    assert python in mode.details
    assert "python -m agenttalk supervise --init --force --source-checkout" in mode.details
    assert "--python" not in mode.details
    assert "omit --source-checkout" not in mode.details
    assert mode.fix


def test_doctor_refuses_old_source_marker_when_startup_hook_selects_other_package(store):
    _source_files(store)
    installed = store.root / "installed"
    package = installed / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (store.root / "src" / "sitecustomize.py").write_text(
        "import sys\nsys.path.insert(0, " + repr(str(installed)) + ")\n", encoding="utf-8"
    )
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    (store.dir / "supervisor.json").write_text(
        json.dumps({"agents": {"alice": {"cli": "codex", "launch": {"windows_file": sys.executable}}}})
    )
    check = doctor._check_supervised_codex(store, runner=lambda *args: (0, "installed"))
    assert check.status == "error"
    assert "Python" in check.fix and "source checkout" in check.fix
    assert not check.data or all(entry["runtime_mode"] != "source" for entry in check.data.get("codex", []))
    report = doctor.run(store.root)
    mode = next(item for item in report.checks if item.name == "supervisor_runtime_mode")
    assert mode.status == "error"
    assert "source mode is recorded, but" in mode.details.lower()
    assert "Cannot read the supervisor runtime mode" not in mode.details


@pytest.mark.parametrize("prefix,shadow,expected", [
    ([], False, "ok"),
    (["-I"], False, "error"),
    (["-S"], True, "ok"),
])
def test_doctor_source_probe_matches_wrapped_interpreter_prefix(store, tmp_path, prefix, shadow, expected):
    _source_files(store)
    venv_root = tmp_path / "python-env"
    venv.EnvBuilder(with_pip=False).create(venv_root)
    python = venv_root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (venv_root / "Lib/site-packages" if os.name == "nt" else
            venv_root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")
    installed = site / "agenttalk"
    installed.mkdir(parents=True)
    (installed / "__init__.py").touch()
    if shadow:
        (store.root / "src" / "sitecustomize.py").write_text(
            "import sys\nsys.path.insert(0, " + repr(str(site)) + ")\n", encoding="utf-8"
        )
    supervisor.refresh_artifacts(store, python_exe=str(python), source_checkout=True)
    args = [*prefix, "-m", "agenttalk", "wrap", "--for", "alice", "--cli", "codex", "--loop", "--", "codex.exe"]
    profile = {"cli": "codex", "wrapped": True, "launch": {
        "windows_file": str(python), "windows_args": args, "module_args_from": len(prefix)}}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}))
    check = doctor._check_supervised_codex(store, runner=lambda *args: (0, "version"),
                                            runtime_checker=lambda *args: None)
    assert ("error" if check.status == "error" else "ok") == expected


@pytest.mark.parametrize("kind", ["env", "pin"])
@pytest.mark.parametrize("json_output", [False, True])
def test_doctor_reports_invalid_source_probe_inputs(store, capsys, kind, json_output):
    _source_files(store)
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    profile = {"cli": "codex", "launch": {"windows_file": sys.executable}}
    if kind == "env":
        profile["env"] = {"BAD=NAME": "do-not-print-this-value"}
    else:
        script = store.dir / "supervisor.ps1"
        script.write_text(script.read_text(encoding="utf-8").replace(
            "$AgenttalkPython = '" + sys.executable.replace("'", "''") + "'",
            "$AgenttalkPython = 'broken\x00pin'"), encoding="utf-8")
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}))
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    captured = capsys.readouterr()
    output = captured.out
    assert output, captured.err
    assert "invalid" in output.lower()
    assert "do-not-print-this-value" not in output and "broken\\u0000pin" not in output


@pytest.mark.parametrize("prefix", [[], ["-I"], ["-E"]], ids=["normal", "isolated", "ignore-env"])
@pytest.mark.parametrize("json_output", [False, True])
def test_984_doctor_checks_wrapped_claude_source(store, tmp_path, capsys, prefix, json_output):
    _source_files(store)
    venv_root = tmp_path / "runtime"
    venv.EnvBuilder(with_pip=False).create(venv_root)
    python = venv_root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (venv_root / "Lib/site-packages" if os.name == "nt" else
            venv_root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")
    package = site / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    args = [*prefix, "-m", "agenttalk", "wrap", "--for", "alice", "--cli", "claude", "--loop", "--", "claude.exe"]
    profile = {"cli": "claude", "wrapped": True, "launch": {
        "windows_file": str(python), "windows_args": args, "module_args_from": len(prefix)}}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    output = capsys.readouterr().out
    assert output
    if json_output:
        json.loads(output)
    assert ("needs a runnable agenttalk source tree" in output) is bool(prefix)


@pytest.mark.parametrize("failure", ["missing", "inaccessible"])
@pytest.mark.parametrize("json_output", [False, True])
def test_984_doctor_reports_bad_profile_cwd(store, tmp_path, capsys, monkeypatch, failure, json_output):
    _source_files(store)
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    cwd = tmp_path / "launch-folder"
    if failure == "inaccessible":
        cwd.mkdir()
        def inaccessible(path):
            raise PermissionError("made-up-secret-folder-details")

        monkeypatch.setattr(supervisor, "_check_launch_cwd", inaccessible)
    profile = {"cli": "codex", "cwd": str(cwd), "launch": {"windows_file": sys.executable}}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    output = capsys.readouterr().out
    assert output
    if json_output:
        json.loads(output)
    assert "cwd" in output.lower() and "folder" in output.lower()
    assert "cannot run Python" not in output
    assert "made-up-secret-folder-details" not in output


@pytest.mark.parametrize("json_output", [False, True])
def test_991_omitted_cli_checks_claude_source(store, tmp_path, capsys, json_output):
    _source_files(store)
    runtime = tmp_path / "runtime"
    venv.EnvBuilder(with_pip=False).create(runtime)
    python = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (runtime / "Lib/site-packages" if os.name == "nt" else
            runtime / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")
    package = site / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    args = ["-I", "-m", "agenttalk", "wrap", "--for", "alice", "--cli", "claude", "--loop", "--", "claude.exe"]
    profile = {"wrapped": True, "launch": {"windows_file": str(python), "windows_args": args, "module_args_from": 1}}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    output = capsys.readouterr().out
    if json_output:
        json.loads(output)
    assert "needs a runnable agenttalk source tree" in output


@pytest.mark.parametrize("prefix", [[], ["-I"]], ids=["source", "installed"])
@pytest.mark.parametrize("json_output", [False, True])
def test_991_wrapped_claude_session_args_are_probed(store, tmp_path, capsys, prefix, json_output):
    _source_files(store)
    runtime = tmp_path / "runtime-session"
    venv.EnvBuilder(with_pip=False).create(runtime)
    python = runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    site = (runtime / "Lib/site-packages" if os.name == "nt" else
            runtime / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")
    package = site / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    args = [*prefix, "-m", "agenttalk", "wrap", "--for", "alice", "--cli", "claude", "--loop",
            "--", "claude.exe", "{SESSION_ARGS}"]
    profile = {"cli": "claude", "wrapped": True, "launch": {
        "windows_file": str(python), "windows_args": args, "module_args_from": len(prefix)}}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    output = capsys.readouterr().out
    if json_output:
        json.loads(output)
    assert "session arguments are unavailable" not in output
    assert ("needs a runnable agenttalk source tree" in output) is bool(prefix)


@pytest.mark.parametrize("json_output", [False, True])
def test_991_console_launcher_reports_probe_limit(store, capsys, json_output):
    _source_files(store)
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    args = ["wrap", "--for", "alice", "--cli", "claude", "--loop", "--", "claude.exe"]
    profile = {"cli": "claude", "wrapped": True, "launch": {"windows_file": "agenttalk.cmd", "windows_args": args}}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    output = capsys.readouterr().out
    if json_output:
        json.loads(output)
    assert "console launcher" in output.lower() and "not checked" in output.lower()
    assert "cannot run python" not in output.lower()


@pytest.mark.parametrize("json_output", [False, True])
def test_991_invalid_cwd_reports_setting_without_value(store, capsys, json_output):
    _source_files(store)
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    profile = {"cli": "codex", "cwd": "private-nul-\x00-value", "launch": {"windows_file": sys.executable}}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    captured = capsys.readouterr()
    if json_output:
        json.loads(captured.out)
    assert "cwd" in captured.out.lower() and "invalid" in captured.out.lower()
    assert "private-nul" not in captured.out + captured.err
    assert "traceback" not in (captured.out + captured.err).lower()


@pytest.mark.parametrize("cli_name,wrapped", [("claude", True), ("codex", True), ("codex", False)])
@pytest.mark.parametrize("style,override", [("hidden", None), ("normal", None), ("hidden", "0"), ("default", None)])
def test_984_doctor_matches_hidden_claude_launch_environment(
    store, tmp_path, capsys, monkeypatch, cli_name, wrapped, style, override,
):
    _source_files(store)
    shadow = tmp_path / "installed"
    package = shadow / "agenttalk"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (store.root / "src" / "sitecustomize.py").write_text(
        "import os, sys\nif os.environ.get('AGENTTALK_NO_CHILD_WINDOW') == '1':\n"
        "    sys.path.insert(0, " + repr(str(shadow)) + ")\n", encoding="utf-8"
    )
    monkeypatch.delenv("AGENTTALK_NO_CHILD_WINDOW", raising=False)
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    args = ["-m", "agenttalk", "wrap", "--for", "alice", "--cli", cli_name, "--loop", "--", "child.exe"]
    profile = {"cli": cli_name, "wrapped": wrapped, "launch": {"windows_file": sys.executable}}
    if wrapped:
        profile["launch"]["windows_args"] = args
    if style != "default":
        profile["window_style"] = style
    if override is not None:
        profile["env"] = {"AGENTTALK_NO_CHILD_WINDOW": override}
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(store.root / "src")
    if style in ("hidden", "default"):
        env["AGENTTALK_NO_CHILD_WINDOW"] = "1"
    if override is not None:
        env["AGENTTALK_NO_CHILD_WINDOW"] = override
    actual = subprocess.run(
        [sys.executable, "-c", "import agenttalk; print(agenttalk.__file__)"],
        cwd=store.root, env=env, capture_output=True, text=True, check=True,
    )
    expected = package if style in ("hidden", "default") and override is None else store.root / "src" / "agenttalk"
    assert Path(actual.stdout.strip()).samefile(expected / "__init__.py")
    cli.main(["--root", str(store.root), "doctor"])
    output = capsys.readouterr().out
    assert ("needs a runnable agenttalk source tree" in output) is (style in ("hidden", "default") and override is None)


def _issue_995_profile(store, cli_name="claude", cwd=None, *, wrapped=True):
    """A supervisor profile for alice. Wrapped, its Python comes from the launch line; unwrapped (a Codex profile run
    directly), doctor takes agenttalk's Python from the pin in bin/agenttalk.cmd, so a damaged script is read."""
    _source_files(store)
    supervisor.refresh_artifacts(store, python_exe=sys.executable, source_checkout=True)
    args = ["-m", "agenttalk", "wrap", "--for", "alice", "--cli", cli_name, "--loop", "--", "child.exe"]
    profile = {"cli": cli_name, "wrapped": True, "launch": {
        "windows_file": sys.executable, "windows_args": args}}
    if not wrapped:
        profile = {"cli": cli_name, "launch": {"windows_file": sys.executable}}
    if cwd is not None:
        profile["cwd"] = str(cwd)
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": {"alice": profile}}), encoding="utf-8")


@pytest.mark.parametrize("damage", ["utf16", "stray"])
@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize(
    "cli_name,wrapped",
    [("claude", True), ("codex", True), ("codex", False)],
    ids=["claude", "codex", "codex-unwrapped"],
)
@pytest.mark.parametrize("both,reverse", [(False, False), (True, False), (True, True)])
def test_995_damaged_scripts_reported(store, capsys, damage, json_output, cli_name, wrapped, both, reverse):
    _issue_995_profile(store, cli_name, wrapped=wrapped)
    script = store.dir / "bin" / "agenttalk.cmd"
    original = script.read_text(encoding="utf-8")
    if both and reverse:
        (store.dir / "supervisor.ps1").write_bytes(b"\xffsecret-marker-995")
    script.write_bytes(
        original.encode("utf-16") if damage == "utf16" else b"\xffsecret-marker-995\n" + original.encode()
    )
    if both and not reverse:
        (store.dir / "supervisor.ps1").write_bytes(b"\xffsecret-marker-995")
    cli.main(["--root", str(store.root), "doctor", *(["--json"] if json_output else [])])
    captured = capsys.readouterr()
    output = captured.out + captured.err
    if json_output:
        report = json.loads(captured.out)
        artifact = next(check for check in report["checks"] if check["name"] == "powershell_artifacts")
        assert artifact["status"] == "error"
        details = artifact["details"]
        assert "--refresh-scripts" in artifact["fix"]
    else:
        details = next(line for line in captured.out.splitlines() if "powershell_artifacts" in line)
        assert "[FAIL]" in details
        assert "--refresh-scripts" in captured.out
    if both:
        assert "bin/agenttalk.cmd" in details or "supervisor.ps1" in details
    else:
        assert "bin/agenttalk.cmd" in details
    assert "secret-marker-995" not in output
    assert "traceback" not in output.lower()
    if not both:
        assert "codec can't decode" not in output.lower()


@pytest.mark.skipif(os.name == "nt", reason="Windows bypasses traverse checks; POSIX modes do not apply")
@pytest.mark.parametrize("mode", [0o111, 0o444])
def test_995_posix_cwd_permissions(store, tmp_path, capsys, mode):
    folder = tmp_path / "launch-folder"
    folder.mkdir()
    _issue_995_profile(store, "codex", folder)
    try:
        folder.chmod(mode)
        try:
            if mode == 0o111:
                with os.scandir(folder):
                    pass
            else:
                os.stat(os.path.join(folder, os.curdir))
        except PermissionError:
            pass
        else:
            pytest.skip("current user bypasses the permissions being tested")
        cli.main(["--root", str(store.root), "doctor"])
        output = capsys.readouterr().out
        assert ("the configured cwd folder cannot be opened" in output) is (mode == 0o444)
        assert "cannot run Python" not in output
    finally:
        folder.chmod(0o700)


@pytest.mark.skipif(os.name != "nt", reason="Windows access rules only")
def test_995_windows_denied_listing_allows_cwd(store, tmp_path, capsys):
    folder = tmp_path / "launch-folder"
    folder.mkdir()
    _issue_995_profile(store, "codex", folder)
    icacls = str(Path(os.environ["SystemRoot"]) / "System32" / "icacls.exe")
    try:
        result = subprocess.run([icacls, str(folder), "/deny", "*S-1-1-0:(RD)"], capture_output=True, text=True)
        if result.returncode:
            pytest.skip("could not apply deny-list access rule: " + result.stderr.strip())
        try:
            with os.scandir(folder):
                pass
        except PermissionError:
            pass
        else:
            pytest.skip("access rule did not deny folder listing")
        cli.main(["--root", str(store.root), "doctor"])
        output = capsys.readouterr().out
        assert "the configured cwd folder cannot be opened" not in output
        assert "cannot run Python" not in output
    finally:
        result = subprocess.run([icacls, str(folder), "/remove:d", "*S-1-1-0"], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_995_both_damaged_pin_fallback(store):
    _issue_995_profile(store, "codex")
    for path in (store.dir / "bin" / "agenttalk.cmd", store.dir / "supervisor.ps1"):
        path.write_bytes(b"\xffsecret-marker-995")
    result = doctor.resolve_supervised_codex_launch("alice", {"cli": "codex"}, store)
    assert result["agenttalk_py"] == sys.executable
