from __future__ import annotations

import dataclasses
import functools
import hashlib
import io
import json
import os
import runpy
import socket
import subprocess
import sys
import threading
import time
import venv
from dataclasses import asdict
from pathlib import Path

import pytest

from agenttalk import ovh_gateway_service as service
from agenttalk.store import Store
from agenttalk.ovh_gateway import (
    GatewayConfigError,
    LedgerBlocked,
    MODEL_ALIAS,
    SpendLedger,
    child_cap_policy_hash,
    price_policy_hash,
)
from agenttalk.ovh_gateway_service import (
    MAX_TASK_RESTARTS,
    SystemdUserCommands,
    TaskCommands,
    _safe_gateway_environment,
    expected_task_identity,
    exclusive_bind_probe,
    gateway_status,
    initialize_install,
    install_task,
    kill_switch_path,
    litellm_config_path,
    project_task_name,
    registration_identity,
    render_systemd_unit,
    render_task_xml,
    run_service,
    runtime_marker_path,
    start_task,
    stop_task,
    systemd_unit_matches,
    task_identity_path,
    task_xml_matches,
)


class _DefaultEnvelopeLedger:
    """Stands in for a ledger initialised at the module-default envelope."""

    def policy_hashes(self) -> dict:
        return {
            "price_policy_hash": price_policy_hash(),
            "child_cap_policy_hash": child_cap_policy_hash(),
        }


_DEFAULT_LEDGER = _DefaultEnvelopeLedger()


@pytest.fixture(autouse=True)
def _never_reach_the_live_ledger(tmp_path_factory, monkeypatch) -> None:
    # A bare SpendLedger() resolves to the host's real ledger via LOCALAPPDATA.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path_factory.mktemp("no-live-appdata")))
    # #1077: with USERDOMAIN missing, made-up owners such as D\u have no account id and are refused. Tests that
    # are about a missing USERDOMAIN remove it themselves; the rest must not depend on the runner setting it.
    if os.name == "nt" and not os.environ.get("USERDOMAIN"):
        monkeypatch.setenv("USERDOMAIN", "TESTDOMAIN")


class FakeCommands(TaskCommands):
    def __init__(self) -> None:
        self.tasks: dict[str, str] = {}
        self.stopped: list[str] = []
        self.started: list[str] = []

    def query_xml(self, task_name: str) -> str | None:
        return self.tasks.get(task_name)

    def install(self, task_name: str, xml_path: Path) -> None:
        self.tasks[task_name] = xml_path.read_text(encoding="utf-16")

    def stop(self, task_name: str) -> None:
        self.stopped.append(task_name)

    def start(self, task_name: str) -> None:
        self.started.append(task_name)

    def run(self, argv):
        raise AssertionError(f"a test reached the real Task Scheduler: {argv}")


class RacingInstallCommands(FakeCommands):
    def __init__(self, identity) -> None:
        super().__init__()
        self.identity = identity

    def install(self, task_name: str, _xml_path: Path) -> None:
        self.tasks[task_name] = render_task_xml(self.identity)
        raise GatewayConfigError("concurrent installer won")


class FakeSystemdCommands(SystemdUserCommands):
    """Fakes ``systemctl --user`` exactly as FakeCommands fakes ``schtasks``."""

    def __init__(self) -> None:
        self.units: dict[str, str] = {}
        self.stopped: list[str] = []
        self.started: list[str] = []

    def query_unit(self, unit_name: str) -> str | None:
        return self.units.get(unit_name)

    def install(self, unit_name: str, unit_text: str) -> None:
        self.units[unit_name] = unit_text

    def stop(self, unit_name: str) -> None:
        self.stopped.append(unit_name)

    def start(self, unit_name: str) -> None:
        self.started.append(unit_name)


class RacingInstallSystemdCommands(FakeSystemdCommands):
    def __init__(self, identity) -> None:
        super().__init__()
        self.identity = identity

    def install(self, unit_name: str, _unit_text: str) -> None:
        self.units[unit_name] = render_systemd_unit(self.identity)
        raise GatewayConfigError("concurrent installer won")


class FakeRuntimeProbeCommands:
    def __init__(
        self,
        *,
        returncode: int = 0,
        error: Exception | None = None,
        stdout: bytes = b"\r\nLiteLLM: Current Version = 1.91.3\r\n\r\n",
        side_effect=None,
    ) -> None:
        self.returncode = returncode
        self.error = error
        self.stdout = stdout
        self.side_effect = side_effect
        self.calls: list[dict[str, object]] = []

    def run(self, argv, *, cwd, env):
        self.calls.append({"argv": list(argv), "cwd": cwd, "env": dict(env)})
        if self.error is not None:
            raise self.error
        if self.side_effect is not None:
            self.side_effect()
        return subprocess.CompletedProcess(argv, self.returncode, stdout=self.stdout)


def _write_windows_batch_forwarder(candidate: Path, implementation: Path) -> None:
    assert candidate.parent.resolve() == implementation.parent.resolve()
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text(
        f'@echo off\r\n"{sys.executable}" "%~dp0{implementation.name}" %*\r\n',
        encoding="utf-8",
    )


def _write_windows_litellm_identity_shim(
    directory: Path,
    *,
    suffix: str = ".cmd",
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    implementation = directory / "litellm_identity.py"
    implementation.write_text(
        """import sys

if sys.argv[1:] != [\"--version\"]:
    raise SystemExit(2)
print()
print(\"LiteLLM: Current Version = 1.91.3\")
print()
""",
        encoding="utf-8",
    )
    candidate = directory / f"litellm{suffix}"
    _write_windows_batch_forwarder(candidate, implementation)
    return candidate


def test_project_task_name_is_canonical_and_collision_resistant(tmp_path) -> None:
    first = project_task_name(tmp_path / "Project")
    same = project_task_name(tmp_path / "Project" / ".." / "Project")
    other = project_task_name(tmp_path / "Other")
    assert first == same
    assert first != other
    assert first.startswith("agenttalk-qwen-gateway-")


def test_task_xml_pins_one_least_privilege_action_and_bounded_restart(tmp_path) -> None:
    identity = expected_task_identity(
        tmp_path,
        execute=tmp_path / "python.exe",
        principal="DOMAIN\\operator",
        ledger=_DEFAULT_LEDGER,
    )
    xml = render_task_xml(identity)
    assert task_xml_matches(xml, identity)
    assert xml.count("<Exec>") == 1
    assert "<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>" in xml
    assert "<RunLevel>LeastPrivilege</RunLevel>" in xml
    assert f"<Count>{MAX_TASK_RESTARTS}</Count>" in xml
    assert "OVH_KEY" not in xml
    assert "api_key" not in xml


def test_task_xml_matches_sid_normalized_scheduler_fixture(tmp_path, monkeypatch) -> None:
    identity = expected_task_identity(
        tmp_path,
        execute=tmp_path / "python.exe",
        principal="DOMAIN\\operator",
        ledger=_DEFAULT_LEDGER,
    )
    sid = "S-1-5-21-111-222-333-1001"
    scheduler_xml = render_task_xml(identity).replace(
        "<UserId>DOMAIN\\operator</UserId>",
        f"<UserId>{sid}</UserId>",
    )
    monkeypatch.setattr(
        service,
        "_resolve_principal_sid",
        lambda principal: sid if principal in {identity.principal, sid} else None,
        raising=False,
    )

    assert task_xml_matches(scheduler_xml, identity)


@pytest.mark.skipif(os.name != "nt", reason="Windows account SID lookup")
def test_current_windows_principal_round_trips_as_scheduler_sid(tmp_path) -> None:
    principal = subprocess.run(["whoami.exe"], capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    assert principal
    identity = expected_task_identity(tmp_path, principal=principal, ledger=_DEFAULT_LEDGER)
    sid = service._resolve_principal_sid(identity.principal)
    assert sid is not None
    assert sid.startswith("S-1-")
    scheduler_xml = render_task_xml(identity).replace(
        f"<UserId>{identity.principal}</UserId>",
        f"<UserId>{sid}</UserId>",
    )

    assert task_xml_matches(scheduler_xml, identity)


@pytest.mark.skipif(os.name != "nt", reason="Windows account SID lookup")
def test_default_principal_matches_current_windows_account_sid(tmp_path, monkeypatch) -> None:
    current = subprocess.run(["whoami.exe"], capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    assert current
    domain, user = current.split("\\", 1)
    monkeypatch.setenv("USERDOMAIN", domain)
    monkeypatch.setenv("USERNAME", user)
    current_sid = service._resolve_principal_sid(current)
    assert current_sid is not None and current_sid.startswith("S-1-")
    identity = expected_task_identity(tmp_path, ledger=_DEFAULT_LEDGER)
    default_sid = service._resolve_principal_sid(identity.principal)
    assert default_sid is not None and default_sid.startswith("S-1-")
    matches_current_account = default_sid == current_sid
    assert matches_current_account


@pytest.mark.skipif(os.name != "nt", reason="Windows account identity")
@pytest.mark.parametrize("domain", [None, ""], ids=["missing", "empty"])
@pytest.mark.parametrize("sid", [None, "S-1-5-21-123-456-789-1001"], ids=["unresolved", "resolved"])
def test_default_bare_principal_requires_known_sid(tmp_path, monkeypatch, domain, sid):
    import ctypes

    if domain is None:
        monkeypatch.delenv("USERDOMAIN", raising=False)
    else:
        monkeypatch.setenv("USERDOMAIN", domain)
    monkeypatch.setenv("USERNAME", "operator")
    def unavailable(*args, **kwargs):
        raise OSError("account name lookup unavailable")

    monkeypatch.setattr(ctypes, "WinDLL", unavailable)
    monkeypatch.setattr(service, "_resolve_principal_sid", lambda principal: sid)
    identity = expected_task_identity(tmp_path, execute=tmp_path / "python.exe", ledger=_DEFAULT_LEDGER)
    assert identity.principal == "operator"
    assert task_xml_matches(render_task_xml(identity), identity) is (sid is not None)


@pytest.mark.skipif(os.name != "nt", reason="Windows account identity")
@pytest.mark.parametrize("case", ["same", "unknown", "other", "other-field", "domain-present"])
def test_status_compares_saved_owner_by_sid_with_other_fields_exact(tmp_path, monkeypatch, case):
    root, ledger = _initialized_project(tmp_path)
    python = _python_pair(tmp_path)
    commands = FakeCommands()
    monkeypatch.setenv("USERDOMAIN", "DOMAIN")
    monkeypatch.setenv("USERNAME", "operator")
    install_task(root, commands=commands, execute=python, ledger=ledger)
    saved_path = task_identity_path(root)
    if case in ("unknown", "other", "other-field", "domain-present"):
        saved = json.loads(saved_path.read_text(encoding="utf-8"))
        if case == "other-field":
            saved["working_directory"] = "different"
        elif case == "domain-present":
            saved["principal"] = "domain\\OPERATOR"
        else:
            saved["principal"] = "UNRELATED\\operator"
        saved_path.write_text(json.dumps(saved), encoding="utf-8")
    if case != "domain-present":
        monkeypatch.delenv("USERDOMAIN")
    monkeypatch.setattr(service, "_current_account", lambda user: "domain\\OPERATOR")
    monkeypatch.setattr(sys, "executable", str(python))
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda *_: None)
    monkeypatch.setattr(service, "_public_front_attested", lambda: False)

    def sid(principal):
        if case == "unknown" and principal == "UNRELATED\\operator":
            return None
        if case == "other" and principal == "UNRELATED\\operator":
            return "S-1-5-21-999"
        return "S-1-5-21-123"

    monkeypatch.setattr(service, "_resolve_principal_sid", sid)
    status = gateway_status(root, commands=commands, ledger=ledger)
    assert status["task_identity_ok"] is (case in ("same", "domain-present"))


def test_install_is_idempotent_and_refuses_foreign_task(tmp_path) -> None:
    commands = FakeCommands()
    execute = _python_pair(tmp_path)
    identity = expected_task_identity(tmp_path, execute=execute, principal="D\\u", ledger=_DEFAULT_LEDGER)

    result = install_task(
        tmp_path,
        commands=commands,
        execute=execute,
        principal="D\\u",
        ledger=_DEFAULT_LEDGER,
    )
    assert result["changed"] is True
    assert task_identity_path(tmp_path).is_file()
    result = install_task(
        tmp_path,
        commands=commands,
        execute=execute,
        principal="D\\u",
        ledger=_DEFAULT_LEDGER,
    )
    assert result["changed"] is False

    commands.tasks[identity.task_name] = render_task_xml(
        expected_task_identity(tmp_path, execute=tmp_path / "other.exe", principal="D\\u", ledger=_DEFAULT_LEDGER)
    )
    with pytest.raises(GatewayConfigError, match="foreign or mismatched"):
        install_task(
            tmp_path,
            commands=commands,
            execute=execute,
            principal="D\\u",
            ledger=_DEFAULT_LEDGER,
        )


def test_concurrent_exact_task_installer_converges_without_overwrite(tmp_path) -> None:
    execute = _python_pair(tmp_path)
    identity = _windows_identity(tmp_path, execute)
    commands = RacingInstallCommands(identity)

    result = install_task(
        tmp_path,
        commands=commands,
        execute=execute,
        principal="D\\u",
        ledger=_DEFAULT_LEDGER,
    )

    assert result["installed"] is True
    assert result["changed"] is False
    assert task_xml_matches(commands.tasks[identity.task_name], identity)


def _python_pair(folder: Path) -> Path:
    """A runtime folder holding python.exe and pythonw.exe; returns python.exe."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pythonw.exe").write_bytes(b"windowless")
    python = folder / "python.exe"
    python.write_bytes(b"console")
    return python


def _windows_identity(root: Path, python: Path):
    """The identity the Windows task-install registers when it runs from ``python``."""
    return service.windowless_task_identity(
        expected_task_identity(root, execute=python, principal="D\\u", ledger=_DEFAULT_LEDGER)
    )


def _console_task_xml(identity) -> str:
    """The task an install made before the windowless launch: python.exe, not pythonw.exe."""
    console = dataclasses.replace(
        identity, execute=str(Path(identity.execute).with_name("python.exe"))
    )
    return render_task_xml(console)


def _stop_switch(root: Path) -> None:
    """What gateway stop leaves behind: the switch every launch checks before it starts."""
    kill = kill_switch_path(root)
    kill.parent.mkdir(parents=True, exist_ok=True)
    kill.write_text("operator-stop\n", encoding="ascii")


def _launcher(tmp_path: Path, monkeypatch, name: str = "python3.exe") -> Path:
    """A console launcher with no pythonw.exe beside it, on a Windows host."""
    if os.name != "nt":
        monkeypatch.setattr(service, "_is_windows_host", lambda: True)
    launcher = tmp_path / "runtime" / name
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_bytes(b"console")
    return launcher


def _initialized_project(tmp_path: Path):
    root = tmp_path / "project"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=tmp_path / "secrets" / "front.txt",
        internal_token_path=tmp_path / "secrets" / "internal.txt",
    )
    return root, ledger


def _status_without_ports(tmp_path: Path, monkeypatch, commands) -> dict:
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(service, "_public_front_attested", lambda: False)
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    return gateway_status(tmp_path, commands=commands, ledger=ledger)


def test_task_runs_the_windowless_pythonw_beside_python(tmp_path) -> None:
    python = tmp_path / "runtime" / "python.exe"
    identity = _windows_identity(tmp_path, python)

    command = service._task_xml_action(render_task_xml(identity))[0]

    assert command == str((tmp_path / "runtime" / "pythonw.exe").resolve())
    assert identity.execute == command


def test_linux_unit_keeps_an_interpreter_that_is_named_python_exe(tmp_path) -> None:
    # Finding 5: the pythonw.exe swap is for the Windows task only.
    commands = FakeSystemdCommands()
    execute = tmp_path / "python.exe"
    execute.write_bytes(b"")

    install_task(tmp_path, commands=commands, execute=execute, ledger=_DEFAULT_LEDGER)

    unit = commands.units[project_task_name(tmp_path)]
    assert str(execute.resolve()) in unit
    assert "pythonw" not in unit


def test_linux_status_matches_a_unit_whose_interpreter_is_named_python_exe(tmp_path, monkeypatch) -> None:
    root, ledger = _initialized_project(tmp_path)
    commands = FakeSystemdCommands()
    execute = tmp_path / "python.exe"
    execute.write_bytes(b"")
    install_task(root, commands=commands, execute=execute, ledger=ledger)
    monkeypatch.setattr(sys, "executable", str(execute))
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(service, "_public_front_attested", lambda: False)

    status = gateway_status(root, commands=commands, ledger=ledger)

    assert status["task_identity_ok"] is True


def test_task_install_refuses_when_pythonw_is_missing(tmp_path) -> None:
    commands = FakeCommands()
    python = tmp_path / "runtime" / "python.exe"
    python.parent.mkdir()
    python.write_bytes(b"console")

    with pytest.raises(GatewayConfigError, match="pythonw.exe is missing"):
        install_task(
            tmp_path, commands=commands, execute=python, principal="D\\u", ledger=_DEFAULT_LEDGER
        )

    assert commands.tasks == {}
    assert not task_identity_path(tmp_path).exists()


def test_task_install_refuses_a_launcher_without_a_pythonw(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    launcher = _launcher(tmp_path, monkeypatch)

    with pytest.raises(GatewayConfigError, match="python3.exe opens a console window"):
        install_task(
            tmp_path, commands=commands, execute=launcher, principal="D\\u", ledger=_DEFAULT_LEDGER
        )

    assert commands.tasks == {}


def test_start_refuses_a_task_run_by_a_launcher_without_a_pythonw(tmp_path, monkeypatch) -> None:
    # Finding 4: start and status follow the same launcher rule as task-install.
    root, ledger = _initialized_project(tmp_path)
    launcher = _launcher(tmp_path, monkeypatch)
    monkeypatch.setattr(
        service, "expected_task_identity", functools.partial(expected_task_identity, execute=launcher)
    )
    identity = expected_task_identity(root, execute=launcher, ledger=ledger)
    commands = FakeCommands()
    commands.tasks[identity.task_name] = render_task_xml(identity)
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(
        service, "gateway_status", lambda *_args, **_kwargs: {"ready": False, "errors": []}
    )

    with pytest.raises(GatewayConfigError, match="python3.exe opens a console window"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert commands.started == []


def test_status_reports_a_launcher_without_a_pythonw_and_changes_nothing(tmp_path, monkeypatch) -> None:
    launcher = _launcher(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "executable", str(launcher))
    identity = registration_identity(tmp_path, execute=launcher)
    registered = render_task_xml(identity)
    commands = FakeCommands()
    commands.tasks[identity.task_name] = registered

    status = _status_without_ports(tmp_path, monkeypatch, commands)

    assert "task_launcher_unsupported" in status["errors"]
    assert status["task_identity_ok"] is False
    assert f"schtasks /Delete /TN {identity.task_name} /F" in status["task_update"]
    assert commands.tasks == {identity.task_name: registered}
    assert commands.started == [] and commands.stopped == []


def test_stop_still_stops_a_task_run_by_a_launcher_without_a_pythonw(tmp_path, monkeypatch) -> None:
    launcher = _launcher(tmp_path, monkeypatch)
    monkeypatch.setattr(
        service, "registration_identity", functools.partial(registration_identity, execute=launcher)
    )
    identity = registration_identity(tmp_path, execute=launcher)
    commands = FakeCommands()
    commands.tasks[identity.task_name] = render_task_xml(identity)
    absent = iter([False, True])
    monkeypatch.setattr(service, "_service_absent", lambda _root: next(absent))

    result = stop_task(tmp_path, commands=commands, timeout_seconds=5)

    assert result == {"stopped": True, "forced": False, "task_present": True}


def _install(tmp_path: Path, commands, python: Path):
    return install_task(tmp_path, commands=commands, execute=python, principal="D\\u", ledger=_DEFAULT_LEDGER)


def _console_task_registered(tmp_path: Path, monkeypatch, commands, identity_file: str, principal="D\\u"):
    """The old console task, stopped by gateway stop, with the identity file in ``identity_file``
    state: what the earlier install wrote, missing, or not JSON at all."""
    python = _python_pair(tmp_path / "runtime")
    identity = service.windowless_task_identity(
        expected_task_identity(tmp_path, execute=python, principal=principal, ledger=_DEFAULT_LEDGER)
    )
    console = dataclasses.replace(identity, execute=str(Path(identity.execute).with_name("python.exe")))
    commands.tasks[identity.task_name] = render_task_xml(console)
    if identity_file == "written":
        service._durable_write_json(task_identity_path(tmp_path), asdict(console))
    elif identity_file == "malformed":
        task_identity_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
        task_identity_path(tmp_path).write_text("{not json", encoding="utf-8")
    _stop_switch(tmp_path)
    monkeypatch.setattr(service, "_service_absent", lambda _root: True)
    return python, identity, render_task_xml(console)


def _update_steps(task_name: str) -> str:
    return (
        f"agenttalk gateway stop, then schtasks /End /TN {task_name}, then schtasks /Delete /TN "
        f"{task_name} /F, then agenttalk gateway task-install, then agenttalk gateway start"
    )


@pytest.mark.parametrize("identity_file", ["written", "missing", "malformed"])
def test_task_install_never_replaces_the_console_task(tmp_path, monkeypatch, identity_file) -> None:
    # Round 3: Task Scheduler cannot overwrite a task only while it is still the one agenttalk
    # checked, so task-install overwrites nothing; it names the steps, whatever the identity
    # file says, and ends no launch.
    commands = FakeCommands()
    python, identity, console_xml = _console_task_registered(tmp_path, monkeypatch, commands, identity_file)

    with pytest.raises(GatewayConfigError) as refused:
        _install(tmp_path, commands, python)

    assert _update_steps(identity.task_name) in str(refused.value)
    assert commands.tasks == {identity.task_name: console_xml}
    assert commands.stopped == [] and commands.started == []


@pytest.mark.parametrize("identity_file", ["written", "missing", "malformed"])
def test_start_refuses_the_console_task_whatever_the_identity_file_says(
    tmp_path, monkeypatch, identity_file
) -> None:
    root, ledger = _initialized_project(tmp_path)
    commands = FakeCommands()
    python, identity, _console_xml = _console_task_registered(
        root, monkeypatch, commands, identity_file, principal=None
    )
    monkeypatch.setattr(
        service, "expected_task_identity", functools.partial(expected_task_identity, execute=python)
    )
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(
        service, "gateway_status", lambda *_args, **_kwargs: {"ready": False, "errors": []}
    )

    with pytest.raises(GatewayConfigError) as refused:
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert _update_steps(identity.task_name) in str(refused.value)
    assert commands.started == []
    assert kill_switch_path(root).exists()


def test_after_the_manual_steps_task_install_registers_the_windowless_task(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    python, identity, _console_xml = _console_task_registered(tmp_path, monkeypatch, commands, "written")
    del commands.tasks[identity.task_name]        # schtasks /End, then schtasks /Delete, by hand

    result = _install(tmp_path, commands, python)

    assert result["changed"] is True
    assert service._task_xml_action(commands.tasks[identity.task_name])[0] == identity.execute
    assert json.loads(task_identity_path(tmp_path).read_text(encoding="utf-8")) == asdict(identity)


def test_task_install_never_forces_a_registration(tmp_path) -> None:
    class RecordingCommands(TaskCommands):
        def __init__(self) -> None:
            self.argv: list[list[str]] = []

        def run(self, argv):
            self.argv.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout="")

    commands = RecordingCommands()
    xml_path = tmp_path / "task.xml"
    commands.install("agenttalk-qwen-gateway-test", xml_path)

    assert commands.argv == [["schtasks.exe", "/Create", "/TN", "agenttalk-qwen-gateway-test", "/XML", str(xml_path)]]
    assert not hasattr(TaskCommands, "replace")


def test_task_install_still_refuses_a_foreign_task_beside_another_python(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    python = _python_pair(tmp_path / "runtime")
    foreign = _windows_identity(tmp_path, _python_pair(tmp_path / "other"))
    commands.tasks[foreign.task_name] = _console_task_xml(foreign)
    _stop_switch(tmp_path)
    monkeypatch.setattr(service, "_service_absent", lambda _root: True)

    with pytest.raises(GatewayConfigError, match="foreign or mismatched"):
        install_task(
            tmp_path, commands=commands, execute=python, principal="D\\u", ledger=_DEFAULT_LEDGER
        )



def test_status_reports_a_console_task_as_out_of_date_and_changes_nothing(
    tmp_path, monkeypatch
) -> None:
    commands = FakeCommands()
    python = _python_pair(tmp_path / "runtime")
    monkeypatch.setattr(sys, "executable", str(python))
    identity = registration_identity(tmp_path, execute=python)
    console_xml = _console_task_xml(identity)
    commands.tasks[identity.task_name] = console_xml
    state_before = sorted(path.name for path in service.gateway_state_dir(tmp_path).parent.rglob("*"))

    status = _status_without_ports(tmp_path, monkeypatch, commands)

    assert "task_console_launch" in status["errors"]
    assert status["task_update"] == _update_steps(identity.task_name)
    assert status["task_identity_ok"] is False
    assert commands.tasks == {identity.task_name: console_xml}
    assert commands.started == [] and commands.stopped == []
    assert sorted(path.name for path in service.gateway_state_dir(tmp_path).parent.rglob("*")) == state_before


def test_status_names_only_the_python_exe_beside_pythonw_as_the_console_launch(
    tmp_path, monkeypatch
) -> None:
    # A task for some other Python in the folder is not the old form of this one. Off a
    # Windows host such a launcher passes through unchanged, so only the name decides.
    monkeypatch.setattr(service, "_is_windows_host", lambda: False)
    runtime = tmp_path / "runtime"
    _python_pair(runtime)
    other = runtime / "agenttalk-python.exe"
    other.write_bytes(b"console")
    monkeypatch.setattr(sys, "executable", str(other))
    commands = FakeCommands()
    identity = registration_identity(tmp_path, execute=other)
    commands.tasks[identity.task_name] = render_task_xml(
        dataclasses.replace(identity, execute=str((runtime / "python.exe").resolve()))
    )

    status = _status_without_ports(tmp_path, monkeypatch, commands)

    assert "task_identity_invalid" in status["errors"]
    assert "task_console_launch" not in status["errors"]
    assert "task_update" not in status


def test_stop_still_accepts_a_task_on_the_console_launch(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    python = _python_pair(tmp_path / "runtime")
    monkeypatch.setattr(
        service, "registration_identity", functools.partial(registration_identity, execute=python)
    )
    identity = registration_identity(tmp_path, execute=python)
    commands.tasks[identity.task_name] = _console_task_xml(identity)
    absent = iter([False, True])
    monkeypatch.setattr(service, "_service_absent", lambda _root: next(absent))

    result = stop_task(tmp_path, commands=commands, timeout_seconds=5)

    assert result == {"stopped": True, "forced": False, "task_present": True}
    assert kill_switch_path(tmp_path).read_text(encoding="ascii") == "operator-stop\n"


def test_stop_from_pythonw_accepts_the_console_task(tmp_path, monkeypatch) -> None:
    # Round 2, finding 4: the old task's stop step works whichever of the two runs agenttalk.
    commands = FakeCommands()
    python = _python_pair(tmp_path / "runtime")
    pythonw = python.with_name("pythonw.exe")
    monkeypatch.setattr(
        service, "registration_identity", functools.partial(registration_identity, execute=pythonw)
    )
    commands.tasks[project_task_name(tmp_path)] = render_task_xml(registration_identity(tmp_path, execute=python))
    absent = iter([False, True])
    monkeypatch.setattr(service, "_service_absent", lambda _root: next(absent))

    result = stop_task(tmp_path, commands=commands, timeout_seconds=5)

    assert result == {"stopped": True, "forced": False, "task_present": True}


def test_stop_accepts_the_windowless_task(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    python = _python_pair(tmp_path / "runtime")
    monkeypatch.setattr(
        service, "registration_identity", functools.partial(registration_identity, execute=python)
    )
    commands.tasks[project_task_name(tmp_path)] = render_task_xml(
        service.windowless_task_identity(registration_identity(tmp_path, execute=python))
    )
    absent = iter([False, True])
    monkeypatch.setattr(service, "_service_absent", lambda _root: next(absent))

    result = stop_task(tmp_path, commands=commands, timeout_seconds=5)

    assert result == {"stopped": True, "forced": False, "task_present": True}


def test_start_refuses_a_console_task_and_names_the_update_steps(tmp_path, monkeypatch) -> None:
    root, ledger = _initialized_project(tmp_path)
    python = _python_pair(tmp_path / "runtime")
    monkeypatch.setattr(
        service, "expected_task_identity", functools.partial(expected_task_identity, execute=python)
    )
    identity = expected_task_identity(root, execute=python, ledger=ledger)
    commands = FakeCommands()
    commands.tasks[identity.task_name] = _console_task_xml(identity)
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(
        service, "gateway_status", lambda *_args, **_kwargs: {"ready": False, "errors": []}
    )

    with pytest.raises(GatewayConfigError, match="gateway stop.*gateway task-install.*gateway start"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert commands.started == []


def _gateway_log() -> Path:
    return service.default_secret_dir() / "gateway" / "gateway.log"


def _run_windowless_gateway(root: Path, monkeypatch) -> int:
    """``python -m agenttalk --root <root> gateway run`` in this process, as pythonw.exe
    starts it: with no stdout and no stderr. Returns its exit code."""
    monkeypatch.setattr(sys, "argv", ["agenttalk", "--root", str(root), "gateway", "run"])
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    try:
        with pytest.raises(SystemExit) as ended:
            runpy.run_module("agenttalk", run_name="__main__", alter_sys=True)
    finally:
        routed = sys.stderr
        if routed is not None:
            routed.close()
    return ended.value.code


def test_gateway_run_without_output_streams_logs_instead_of_crashing(tmp_path, monkeypatch) -> None:
    root = tmp_path / "project"
    Store(root).init(["lead"])
    _stop_switch(root)

    assert _run_windowless_gateway(root, monkeypatch) == 2
    assert "agenttalk gateway run: gateway.kill is present; actions are disabled" in (
        _gateway_log().read_text(encoding="utf-8")
    )


def test_a_gateway_that_cannot_load_is_logged_too(tmp_path, monkeypatch) -> None:
    # Finding 3: the log is set up before the gateway code loads, so a broken install is written down.
    import agenttalk

    root = tmp_path / "project"
    Store(root).init(["lead"])
    monkeypatch.delattr(agenttalk, "ovh_gateway")
    monkeypatch.setitem(sys.modules, "agenttalk.ovh_gateway", None)

    assert _run_windowless_gateway(root, monkeypatch) == 1
    logged = _gateway_log().read_text(encoding="utf-8")
    assert "Traceback" in logged and "import of agenttalk.ovh_gateway halted" in logged


def test_the_run_log_sits_next_to_the_litellm_log() -> None:
    from agenttalk import gateway_run_log

    assert gateway_run_log.default_gateway_log_path() == _gateway_log()
    assert _gateway_log().parent == service.default_litellm_log_path().parent


def test_routed_output_survives_a_log_that_cannot_be_opened(tmp_path, monkeypatch) -> None:
    from agenttalk import gateway_run_log

    blocker = tmp_path / "a file, not a folder"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    gateway_run_log.route_missing_output_to_log(blocker / "gateway.log")
    try:
        print("still serving")
        sys.stderr.write("still serving\n")
        sys.stderr.flush()
    finally:
        sys.stderr.close()

    assert blocker.read_text(encoding="utf-8") == "x"


def test_routed_output_survives_a_failing_log_write(tmp_path, monkeypatch) -> None:
    from agenttalk import gateway_run_log

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    gateway_run_log.route_missing_output_to_log(tmp_path / "gateway.log")

    def disk_full(*_args) -> bool:
        raise OSError("no space left on the disk")

    # The rotating handler asks this before every write, inside its own error handling.
    monkeypatch.setattr(gateway_run_log.RotatingFileHandler, "shouldRollover", disk_full)
    try:
        print("still serving")
    finally:
        sys.stderr.close()


def test_routed_output_keeps_a_last_line_and_redacts_tokens(tmp_path, monkeypatch) -> None:
    from agenttalk import gateway_run_log

    log = tmp_path / "gateway.log"
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    gateway_run_log.route_missing_output_to_log(log)
    try:
        sys.stderr.write("Authorization: Bearer atgw-not-for-the-log\n")
        sys.stderr.write("a last line with no newline")
        sys.stderr.flush()
    finally:
        sys.stderr.close()

    logged = log.read_text(encoding="utf-8")
    assert "atgw-not-for-the-log" not in logged
    assert "[REDACTED]" in logged
    assert "a last line with no newline" in logged


def test_systemd_unit_pins_expected_exec_start_and_restart_policy(tmp_path) -> None:
    identity = expected_task_identity(tmp_path, execute=tmp_path / "python3", ledger=_DEFAULT_LEDGER)
    unit = render_systemd_unit(identity)
    assert systemd_unit_matches(unit, identity)
    assert unit.count("ExecStart=") == 1
    assert unit.count("[Service]") == 1
    assert f"StartLimitBurst={MAX_TASK_RESTARTS}" in unit
    assert "Restart=on-failure" in unit
    assert "-m agenttalk --root" in unit
    assert "gateway run" in unit
    assert "OVH_KEY" not in unit
    assert "api_key" not in unit


def test_linux_install_is_idempotent_and_refuses_foreign_unit(tmp_path) -> None:
    commands = FakeSystemdCommands()
    execute = tmp_path / "python3"
    execute.write_bytes(b"")
    identity = expected_task_identity(tmp_path, execute=execute, ledger=_DEFAULT_LEDGER)

    result = install_task(tmp_path, commands=commands, execute=execute, ledger=_DEFAULT_LEDGER)
    assert result["changed"] is True
    assert task_identity_path(tmp_path).is_file()
    result = install_task(tmp_path, commands=commands, execute=execute, ledger=_DEFAULT_LEDGER)
    assert result["changed"] is False

    commands.units[identity.task_name] = render_systemd_unit(
        expected_task_identity(tmp_path, execute=tmp_path / "other-python3", ledger=_DEFAULT_LEDGER)
    )
    with pytest.raises(GatewayConfigError, match="foreign or mismatched"):
        install_task(tmp_path, commands=commands, execute=execute, ledger=_DEFAULT_LEDGER)


def test_linux_concurrent_exact_unit_installer_converges_without_overwrite(tmp_path) -> None:
    execute = tmp_path / "python3"
    execute.write_bytes(b"")
    identity = expected_task_identity(tmp_path, execute=execute, ledger=_DEFAULT_LEDGER)
    commands = RacingInstallSystemdCommands(identity)

    result = install_task(tmp_path, commands=commands, execute=execute, ledger=_DEFAULT_LEDGER)

    assert result["installed"] is True
    assert result["changed"] is False
    assert systemd_unit_matches(commands.units[identity.task_name], identity)


def test_exclusive_bind_probe_refuses_occupied_listener() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = int(listener.getsockname()[1])
    try:
        with pytest.raises(GatewayConfigError, match="occupied"):
            exclusive_bind_probe("127.0.0.1", port)
    finally:
        listener.close()
    exclusive_bind_probe("127.0.0.1", port)


def test_one_time_install_writes_nonsecret_config_and_tokens_outside_project(tmp_path) -> None:
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    front_token = tmp_path / "secrets" / "front.txt"
    internal_token = tmp_path / "secrets" / "internal.txt"
    result = initialize_install(
        tmp_path / "project",
        litellm_executable=executable,
        opening_micro_eur=580_000,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    assert result["price_policy_hash"] == price_policy_hash()
    assert result["opening_micro_eur"] == 580_000
    assert result["opening_observed_at"]
    config = litellm_config_path(tmp_path / "project").read_text(encoding="utf-8")
    assert "use_chat_completions_url_for_anthropic_messages: true" in config
    assert "store: false" in config
    assert "callback" not in config
    assert "atgw-" not in config
    assert front_token.read_text(encoding="utf-8").startswith("atgw-")
    assert internal_token.read_text(encoding="utf-8").startswith("atgw-")
    with pytest.raises(GatewayConfigError, match="replacement gateway initialization"):
        initialize_install(
            tmp_path / "project",
            litellm_executable=executable,
            opening_micro_eur=580_000,
            opening_evidence="test dashboard, observed 2026-07-16",
            ledger=ledger,
            front_token_path=front_token,
            internal_token_path=internal_token,
        )


def test_gateway_process_environment_is_allowlisted_and_secrets_are_env_only(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-pass")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "must-not-pass")
    monkeypatch.setenv("UNRELATED_SECRET", "must-not-pass")
    monkeypatch.setenv("PATH", "safe-path")
    env = _safe_gateway_environment("provider-key", "internal-token")
    assert env["PATH"] == "safe-path"
    assert env["OVH_KEY"] == "provider-key"
    assert env["LITELLM_MASTER_KEY"] == "internal-token"
    assert "ANTHROPIC_API_KEY" not in env
    assert "ANTHROPIC_AUTH_TOKEN" not in env
    assert "UNRELATED_SECRET" not in env


def test_runner_uses_env_only_secrets_and_can_start_under_manual_hold(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "project"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    key = tmp_path / "secrets" / "provider.txt"
    front_token = tmp_path / "secrets" / "front.txt"
    internal_token = tmp_path / "secrets" / "internal.txt"
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    ledger.place_hold(reason="restart gateway before enabling paid proof")
    key.write_text("provider-secret\n", encoding="utf-8")
    captured: dict[str, object] = {}

    class FakeProcess:
        pid = os.getpid()

        def __init__(self, output: str) -> None:
            self.stdout = io.StringIO(output)

        def poll(self):
            return None

        def terminate(self) -> None:
            return

        def kill(self) -> None:
            return

        def wait(self, timeout=None) -> int:
            return 0

    def fake_popen(argv, **kwargs):
        captured["argv"] = list(argv)
        captured["env"] = dict(kwargs["env"])
        captured["stdout"] = kwargs["stdout"]
        captured["stderr"] = kwargs["stderr"]
        captured["creationflags"] = kwargs.get("creationflags")
        output = (
            "oversized diagnostic " + "x" * 2_048 + "\n"
            + "bounded startup diagnostic\n" * 80
            + f"raw provider {kwargs['env']['OVH_KEY']}\n"
            f"Authorization: Bearer {kwargs['env']['LITELLM_MASTER_KEY']}\n"
        )
        return FakeProcess(output)

    class FakeServer:
        def serve_forever(self, **_kwargs) -> None:
            return

        def shutdown(self) -> None:
            return

        def server_close(self) -> None:
            return

    class FakeFront:
        def __init__(self, _config, _ledger) -> None:
            return

        def make_server(self):
            return FakeServer()

        def drain(self, _timeout) -> bool:
            return True

    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(service, "_wait_liveliness", lambda _front, _process: None)
    monkeypatch.setattr(service, "GatewayFront", FakeFront)
    monkeypatch.setattr(service, "LITELLM_LOG_MAX_BYTES", 256)
    monkeypatch.setattr(service, "LITELLM_LOG_BACKUP_COUNT", 2)
    child_log = tmp_path / "local" / "agenttalk-ovh" / "gateway" / "litellm.log"

    rc = run_service(
        root,
        ledger=ledger,
        key_path=key,
        front_token_path=front_token,
        internal_token_path=internal_token,
        child_log_path=child_log,
        popen=fake_popen,
    )

    assert rc == 0
    argv = captured["argv"]
    encoded_argv = " ".join(argv)
    assert "provider-secret" not in encoded_argv
    assert "atgw-" not in encoded_argv
    assert argv[-2:] == ["--num_workers", "1"]
    assert ["--host", "127.0.0.1", "--port", "4001"] == argv[3:7]
    env = captured["env"]
    assert env["OVH_KEY"] == "provider-secret"
    assert env["LITELLM_MASTER_KEY"].startswith("atgw-")
    assert captured["stdout"] is subprocess.PIPE
    assert captured["stderr"] is subprocess.STDOUT
    # Under pythonw.exe a console program would get a new console window of its own.
    assert captured["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    logs = sorted(child_log.parent.glob("litellm.log*"))
    assert child_log in logs
    assert child_log.with_suffix(".log.1") in logs
    assert len(logs) <= 3
    assert all(path.stat().st_size <= 256 for path in logs)
    logged = "".join(path.read_text(encoding="utf-8") for path in logs)
    held = ledger.status()
    assert held["service_hold"] == "manual: restart gateway before enabling paid proof"
    assert held["ready"] is False
    assert "provider-secret" not in logged
    assert env["LITELLM_MASTER_KEY"] not in logged
    assert "[REDACTED]" in logged
    assert not runtime_marker_path(root).exists()


def test_run_service_lock_refusal_preserves_an_existing_runtime_marker(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "project"
    marker = runtime_marker_path(root)
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"existing live-owner marker")
    holder = service.LifecycleLockContended({
        "pid": os.getpid(),
        "process_identity": {
            "scheme": "win32-filetime-v1",
            "value": "123",
        },
        "operation": "run-service-startup",
        "acquired_at": "2026-08-17T12:00:00.000000Z",
    })

    class RefusingLock:
        def __enter__(self):
            raise service.GatewayLifecycleContended(holder)

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(
        service,
        "_gateway_lifecycle_lock",
        lambda _root, _operation: RefusingLock(),
    )

    with pytest.raises(service.GatewayLifecycleContended):
        run_service(root)

    assert marker.read_bytes() == b"existing live-owner marker"


def test_run_service_startup_failure_finishes_cleanup_before_releasing_lock(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, front_token, internal_token = _install_for_runtime_rebind(
        tmp_path
    )
    provider_key = tmp_path / "secrets" / "provider.txt"
    provider_key.write_text("provider-secret\n", encoding="utf-8")
    cleanup_started = threading.Event()
    allow_cleanup = threading.Event()
    runner_error: list[BaseException] = []

    class FakeProcess:
        pid = os.getpid()

        def __init__(self) -> None:
            self.stdout = io.StringIO("")
            self.alive = True

        def poll(self):
            return None if self.alive else 0

        def terminate(self) -> None:
            cleanup_started.set()
            if not allow_cleanup.wait(timeout=10.0):
                raise AssertionError("test did not allow startup cleanup")
            self.alive = False

        def kill(self) -> None:
            self.alive = False

        def wait(self, timeout=None) -> int:
            self.alive = False
            return 0

    class FakeFront:
        def __init__(self, _config, _ledger) -> None:
            return

    def fail_startup(_front, _process) -> None:
        raise GatewayConfigError("injected startup failure")

    def run() -> None:
        try:
            run_service(
                root,
                ledger=ledger,
                key_path=provider_key,
                front_token_path=front_token,
                internal_token_path=internal_token,
                child_log_path=tmp_path / "litellm.log",
                popen=lambda *_args, **_kwargs: FakeProcess(),
            )
        except BaseException as exc:  # noqa: BLE001 - asserted across thread boundary
            runner_error.append(exc)

    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(service, "_wait_liveliness", fail_startup)
    monkeypatch.setattr(service, "GatewayFront", FakeFront)
    monkeypatch.setattr(service, "GATEWAY_LIFECYCLE_LOCK_TIMEOUT_SECONDS", 0.1)
    runner = threading.Thread(target=run, daemon=True)
    runner.start()
    assert cleanup_started.wait(timeout=10.0)

    with pytest.raises(service.GatewayLifecycleContended) as exc_info:
        with service._gateway_lifecycle_lock(root, "reconfigure"):
            raise AssertionError("cleanup released the lock too early")
    assert exc_info.value.holder_operation == "run-service-startup"

    allow_cleanup.set()
    runner.join(timeout=10.0)
    assert not runner.is_alive()
    assert len(runner_error) == 1
    assert isinstance(runner_error[0], GatewayConfigError)
    assert "injected startup failure" in str(runner_error[0])
    with service._gateway_lifecycle_lock(root, "reconfigure"):
        pass


def test_litellm_readiness_allows_cold_start_beyond_thirty_seconds(
    monkeypatch,
) -> None:
    now = [0.0]

    class Process:
        @staticmethod
        def poll():
            return None

    class Front:
        calls = 0

        def internal_liveliness(self) -> bool:
            self.calls += 1
            return self.calls == 3

    front = Front()
    monkeypatch.setattr(service.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(service.time, "sleep", lambda _seconds: now.__setitem__(0, now[0] + 31))

    service._wait_liveliness(front, Process())

    assert service.LITELLM_READINESS_TIMEOUT_SECONDS == 120.0
    assert front.calls == 3
    assert now[0] == 62.0


def test_litellm_readiness_fails_immediately_when_process_exits() -> None:
    class Process:
        @staticmethod
        def poll():
            return 1

    class Front:
        @staticmethod
        def internal_liveliness() -> bool:
            raise AssertionError("liveliness probe ran after process exit")

    with pytest.raises(GatewayConfigError, match="exited before readiness"):
        service._wait_liveliness(Front(), Process())


def test_operator_stop_uses_gateway_kill_switch_before_bounded_task_end(tmp_path) -> None:
    commands = FakeCommands()
    identity = registration_identity(tmp_path)
    commands.tasks[identity.task_name] = render_task_xml(identity)
    result = stop_task(tmp_path, commands=commands, timeout_seconds=0)
    assert result == {"stopped": True, "forced": True, "task_present": True}
    assert kill_switch_path(tmp_path).read_text(encoding="ascii") == "operator-stop\n"
    assert commands.stopped == [identity.task_name]


def test_linux_operator_stop_uses_gateway_kill_switch_before_bounded_unit_stop(tmp_path) -> None:
    commands = FakeSystemdCommands()
    identity = registration_identity(tmp_path)
    commands.units[identity.task_name] = render_systemd_unit(identity)
    result = stop_task(tmp_path, commands=commands, timeout_seconds=0)
    assert result == {"stopped": True, "forced": True, "task_present": True}
    assert kill_switch_path(tmp_path).read_text(encoding="ascii") == "operator-stop\n"
    assert commands.stopped == [identity.task_name]


def test_linux_status_reports_absent_unit_before_any_install(tmp_path) -> None:
    ledger = SpendLedger(
        tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json"
    )
    status = gateway_status(tmp_path, commands=FakeSystemdCommands(), ledger=ledger)
    assert status["task_identity_ok"] is False
    assert "task_identity_invalid" in status["errors"]
    assert status["ready"] is False


def test_task_action_and_status_artifacts_contain_no_secret_values(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("OVH_KEY", "provider-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    identity = registration_identity(tmp_path)
    text = render_task_xml(identity)
    assert "provider-key" not in text
    assert "anthropic-key" not in text
    assert os.environ["OVH_KEY"] not in identity.arguments


def test_public_front_attestation_uses_only_a_nonsecret_negative_auth_probe(
    monkeypatch,
) -> None:
    captured: dict = {}

    class Response:
        status = 401

        @staticmethod
        def read(limit: int) -> bytes:
            assert limit == 4097
            return b'{"type":"error","error":{"type":"ATGW_CONFIG_ERROR","message":"ATGW_CONFIG_ERROR"}}'

    class Connection:
        def request(self, method, path, *, body, headers) -> None:
            captured.update(method=method, path=path, body=body, headers=headers)

        @staticmethod
        def getresponse():
            return Response()

        @staticmethod
        def close() -> None:
            return

    monkeypatch.setattr(
        service.http.client,
        "HTTPConnection",
        lambda host, port, *, timeout: (
            captured.update(host=host, port=port, timeout=timeout) or Connection()
        ),
    )

    assert service._public_front_attested() is True
    assert captured["headers"]["Authorization"] == (
        "Bearer atgw-status-probe-not-a-secret"
    )
    assert "front" not in captured["headers"]["Authorization"]


def test_status_requires_attested_runtime_front_and_internal_liveliness(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("OVH_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    root = tmp_path / "project"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    front_token = tmp_path / "secrets" / "front.txt"
    internal_token = tmp_path / "secrets" / "internal.txt"
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=580_000,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    commands = FakeCommands()
    install_task(root, commands=commands, ledger=ledger)
    manifest = service.load_install_manifest(root, ledger=ledger)
    start = service._process_start_token(os.getpid())
    runtime = {
        "schema_version": service.RUNTIME_SCHEMA_VERSION,
        "runner_pid": os.getpid(),
        "runner_start": start,
        "litellm_pid": os.getpid(),
        "litellm_start": start,
        "task_name": project_task_name(root),
        "price_policy_hash": price_policy_hash(),
        "child_cap_policy_hash": child_cap_policy_hash(),
        "config_sha256": manifest["litellm_config_sha256"],
        "public_bind": "127.0.0.1:4000",
        "internal_bind": "127.0.0.1:4001",
        "front_token_sha256": hashlib.sha256(
            front_token.read_text(encoding="utf-8").strip().encode("utf-8")
        ).hexdigest(),
    }
    service._durable_write_json(runtime_marker_path(root), runtime)
    monkeypatch.setattr(
        service,
        "exclusive_bind_probe",
        lambda _host, _port: (_ for _ in ()).throw(GatewayConfigError("occupied")),
    )
    monkeypatch.setattr(service.GatewayFront, "internal_liveliness", lambda _self: True)
    monkeypatch.setattr(service, "_public_front_attested", lambda: True)

    status = gateway_status(
        root,
        commands=commands,
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )

    assert status["ready"] is True
    assert status["operational_ready"] is True
    assert status["worker_spend_ready"] is False
    assert status["worker_spend_errors"] == ["dashboard_canary_absent"]
    assert status["ledger"]["opening_micro_eur"] == 580_000
    assert status["ledger"]["current_committed_micro_eur"] == 580_000
    assert status["ledger"]["opening_evidence"] == (
        "test dashboard, observed 2026-07-16"
    )
    encoded = str(status)
    assert "atgw-" not in encoded
    assert "provider-key" not in encoded

    ledger.reserve("1" * 32)
    ledger.settle(
        "1" * 32,
        model=MODEL_ALIAS,
        input_tokens=1_000,
        output_tokens=100,
    )
    ledger.verify_dashboard_canary("1" * 32, observed_delta_micro_eur=670)
    accepted = gateway_status(
        root,
        commands=commands,
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    assert accepted["operational_ready"] is True
    assert accepted["worker_spend_ready"] is True
    assert accepted["worker_spend_errors"] == []

    replacement_token = service.generate_token()
    front_token.write_text(replacement_token + "\n", encoding="utf-8")
    replaced = gateway_status(
        root,
        commands=commands,
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    assert replaced["ready"] is False
    assert "child_cap_issuer_mismatch" in replaced["errors"]
    assert "runtime_marker_invalid" in replaced["errors"]

    runtime["front_token_sha256"] = hashlib.sha256(
        replacement_token.encode("utf-8")
    ).hexdigest()
    service._durable_write_json(runtime_marker_path(root), runtime)
    clean_restart = gateway_status(
        root,
        commands=commands,
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    assert clean_restart["runtime_marker_present"] is True
    assert clean_restart["ready"] is False
    assert clean_restart["worker_spend_ready"] is False
    assert "child_cap_issuer_mismatch" in clean_restart["errors"]
    assert "child_cap_issuer_mismatch" in clean_restart["worker_spend_errors"]


def test_runner_refuses_replaced_front_token_before_child_spawn(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "project"
    ledger = SpendLedger(
        tmp_path / "spend" / "ledger.sqlite3",
        tmp_path / "spend" / "install.json",
    )
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    key = tmp_path / "secrets" / "provider.txt"
    front_token = tmp_path / "secrets" / "front.txt"
    internal_token = tmp_path / "secrets" / "internal.txt"
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    key.write_text("provider-secret\n", encoding="utf-8")
    front_token.write_text(service.generate_token() + "\n", encoding="utf-8")
    spawned = False

    def fake_popen(*_args, **_kwargs):
        nonlocal spawned
        spawned = True
        raise AssertionError("provider child must not spawn")

    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)

    with pytest.raises(LedgerBlocked, match="front token"):
        run_service(
            root,
            ledger=ledger,
            key_path=key,
            front_token_path=front_token,
            internal_token_path=internal_token,
            popen=fake_popen,
        )

    assert spawned is False


def test_start_waits_for_attested_readiness(tmp_path, monkeypatch) -> None:
    root = tmp_path / "project"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=tmp_path / "secrets" / "front.txt",
        internal_token_path=tmp_path / "secrets" / "internal.txt",
    )
    ledger.place_hold(reason="start watched service before enabling paid proof")
    commands = FakeCommands()
    install_task(root, commands=commands, ledger=ledger)
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    statuses = iter([
        {"ready": False, "errors": ["runtime_marker_missing"]},
        {"ready": True, "errors": []},
    ])
    monkeypatch.setattr(service, "gateway_status", lambda *_args, **_kwargs: next(statuses))

    result = start_task(
        root,
        commands=commands,
        ledger=ledger,
        readiness_timeout_seconds=1,
    )

    assert result["ready"] is True
    assert commands.started == [project_task_name(root)]
    held = ledger.status()
    assert held["service_hold"] == "manual: start watched service before enabling paid proof"
    assert held["ready"] is False


def test_start_refuses_child_cap_issuer_mismatch_before_task_start(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "project"
    ledger = SpendLedger(
        tmp_path / "spend" / "ledger.sqlite3",
        tmp_path / "spend" / "install.json",
    )
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=tmp_path / "secrets" / "front.txt",
        internal_token_path=tmp_path / "secrets" / "internal.txt",
    )
    commands = FakeCommands()
    install_task(root, commands=commands, ledger=ledger)
    monkeypatch.setattr(
        service,
        "gateway_status",
        lambda *_args, **_kwargs: {
            "ready": False,
            "errors": ["child_cap_issuer_mismatch"],
        },
    )

    with pytest.raises(LedgerBlocked, match="front token"):
        start_task(root, commands=commands, ledger=ledger)

    assert commands.started == []


def test_start_is_idempotent_when_attested_service_is_already_ready(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "project"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=tmp_path / "secrets" / "front.txt",
        internal_token_path=tmp_path / "secrets" / "internal.txt",
    )
    commands = FakeCommands()
    install_task(root, commands=commands, ledger=ledger)
    monkeypatch.setattr(
        service,
        "gateway_status",
        lambda *_args, **_kwargs: {"ready": True, "errors": []},
    )

    result = start_task(root, commands=commands, ledger=ledger)

    assert result == {
        "started": False,
        "ready": True,
        "task_name": project_task_name(root),
    }
    assert commands.started == []


def test_linux_start_is_idempotent_when_attested_service_is_already_ready(
    tmp_path,
    monkeypatch,
) -> None:
    root = tmp_path / "project"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=tmp_path / "secrets" / "front.txt",
        internal_token_path=tmp_path / "secrets" / "internal.txt",
    )
    commands = FakeSystemdCommands()
    install_task(root, commands=commands, ledger=ledger)
    monkeypatch.setattr(
        service,
        "gateway_status",
        lambda *_args, **_kwargs: {"ready": True, "errors": []},
    )

    result = start_task(root, commands=commands, ledger=ledger)

    assert result == {
        "started": False,
        "ready": True,
        "task_name": project_task_name(root),
    }
    assert commands.started == []


def test_forced_stop_removes_only_stale_marker_after_both_sockets_are_free(tmp_path) -> None:
    commands = FakeCommands()
    identity = registration_identity(tmp_path)
    commands.tasks[identity.task_name] = render_task_xml(identity)
    runtime_marker_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    runtime_marker_path(tmp_path).write_text("stale", encoding="utf-8")

    result = stop_task(tmp_path, commands=commands, timeout_seconds=0)

    assert result["stopped"] is True
    assert result["forced"] is True
    assert not runtime_marker_path(tmp_path).exists()


def test_stop_refuses_unknown_listener_when_task_is_absent(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "_both_sockets_free", lambda: False)

    with pytest.raises(GatewayConfigError, match="task is absent"):
        stop_task(tmp_path, commands=FakeCommands(), timeout_seconds=0)


def _install_for_reconfigure(tmp_path, ledger):
    root = tmp_path / "project"
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    front_token = tmp_path / "secrets" / "front.txt"
    internal_token = tmp_path / "secrets" / "internal.txt"
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=580_000,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    return root, front_token, internal_token


def _file_snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _install_for_runtime_rebind(tmp_path):
    root = tmp_path / "project"
    old_runtime = tmp_path / "old-runtime" / "litellm.exe"
    old_runtime.parent.mkdir(parents=True)
    old_runtime.write_bytes(b"old runtime")
    install_json = tmp_path / "spend" / "install.json"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", install_json)
    front_token = tmp_path / "secrets" / "front.txt"
    internal_token = tmp_path / "secrets" / "internal.txt"
    initialize_install(
        root,
        litellm_executable=old_runtime,
        opening_micro_eur=580_000,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    return root, old_runtime, ledger, front_token, internal_token


def test_runtime_rebind_changes_only_manifest_executable_and_preserves_install_authorities(
    tmp_path,
    monkeypatch,
) -> None:
    root, old_runtime, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "unusual runtime" / "launcher.shim"
    candidate.parent.mkdir()
    candidate.write_bytes(b"capable shim")
    execute = _python_pair(tmp_path / "agenttalk runtime")
    commands = FakeCommands()
    install_task(root, commands=commands, execute=execute, principal="D\\u", ledger=ledger)
    identity = expected_task_identity(
        root, execute=execute, principal="D\\u", ledger=ledger
    )
    registered_before = commands.tasks[identity.task_name]
    before_files = _file_snapshot(tmp_path)
    manifest_path = service.install_manifest_path(root)
    manifest_before = json.loads(manifest_path.read_text(encoding="utf-8"))
    probe = FakeRuntimeProbeCommands()
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    result = service.rebind_runtime(
        root,
        litellm_executable=candidate,
        probe_commands=probe,
        ledger=ledger,
    )

    manifest_after = json.loads(manifest_path.read_text(encoding="utf-8"))
    changed_keys = {
        key
        for key in manifest_before.keys() | manifest_after.keys()
        if manifest_before.get(key) != manifest_after.get(key)
    }
    manifest_relative = manifest_path.relative_to(tmp_path).as_posix()
    after_files = _file_snapshot(tmp_path)
    assert changed_keys == {"litellm_executable"}
    assert {
        key: value for key, value in after_files.items() if key != manifest_relative
    } == {
        key: value for key, value in before_files.items() if key != manifest_relative
    }
    assert commands.tasks[identity.task_name] == registered_before
    assert manifest_after["litellm_executable"] == str(candidate.resolve())
    assert manifest_after["litellm_config_sha256"] == hashlib.sha256(
        litellm_config_path(root).read_bytes()
    ).hexdigest()
    assert manifest_after["price_policy_hash"] == price_policy_hash()
    assert service.load_install_manifest(root, ledger=ledger) == manifest_after
    assert result == {
        "runtime_rebound": True,
        "changed": True,
        "litellm_executable": str(candidate.resolve()),
        "previous_litellm_executable": str(old_runtime.resolve()),
        "config_sha256": manifest_after["litellm_config_sha256"],
        "price_policy_hash": manifest_after["price_policy_hash"],
    }
    assert probe.calls[0]["argv"] == [str(candidate.resolve()), "--version"]
    assert probe.calls[0]["cwd"] == str(root.resolve())
    probe_env = probe.calls[0]["env"]
    assert probe_env["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"
    assert "OVH_KEY" not in probe_env
    assert "LITELLM_MASTER_KEY" not in probe_env


def test_runtime_rebind_repairs_missing_outgoing_runtime_without_probing_it(
    tmp_path,
    monkeypatch,
) -> None:
    root, old_runtime, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    old_runtime.unlink()
    candidate = tmp_path / "new-runtime.exe"
    candidate.write_bytes(b"working")
    probe = FakeRuntimeProbeCommands()
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    result = service.rebind_runtime(
        root,
        litellm_executable=candidate,
        probe_commands=probe,
        ledger=ledger,
    )

    assert result["runtime_rebound"] is True
    assert probe.calls[0]["argv"] == [str(candidate.resolve()), "--version"]


def test_runtime_rebind_probes_only_candidate_not_unusable_outgoing_runtime(
    tmp_path,
    monkeypatch,
) -> None:
    root, old_runtime, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "working-runtime.exe"
    candidate.write_bytes(b"working")
    probe = FakeRuntimeProbeCommands()
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    service.rebind_runtime(
        root,
        litellm_executable=candidate,
        probe_commands=probe,
        ledger=ledger,
    )

    assert old_runtime.is_file()
    assert [call["argv"] for call in probe.calls] == [
        [str(candidate.resolve()), "--version"]
    ]


def test_runtime_rebind_refuses_running_gateway_before_candidate_probe(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "missing-runtime.exe"
    probe = FakeRuntimeProbeCommands(error=AssertionError("probe must not run"))
    monkeypatch.setattr(service, "_both_sockets_free", lambda: False)
    before = _file_snapshot(tmp_path)

    with pytest.raises(GatewayConfigError, match="while the gateway is running; stop it first"):
        service.rebind_runtime(
            root,
            litellm_executable=candidate,
            probe_commands=probe,
            ledger=ledger,
        )

    assert probe.calls == []
    assert _file_snapshot(tmp_path) == before


def test_runtime_rebind_requires_existing_install_before_candidate_probe(
    tmp_path,
) -> None:
    probe = FakeRuntimeProbeCommands(error=AssertionError("probe must not run"))

    with pytest.raises(GatewayConfigError, match="requires an existing install"):
        service.rebind_runtime(
            tmp_path / "project",
            litellm_executable=tmp_path / "runtime.exe",
            probe_commands=probe,
        )

    assert probe.calls == []


@pytest.mark.parametrize(
    ("case", "expected_reason"),
    [
        ("missing", "litellm_runtime_missing"),
        ("nonzero", "litellm_runtime_probe_failed"),
        ("oserror", "litellm_runtime_probe_failed"),
        ("timeout", "litellm_runtime_probe_unknown"),
    ],
)
def test_runtime_rebind_refuses_candidate_without_mutating_install(
    tmp_path,
    monkeypatch,
    case,
    expected_reason,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "candidate-runtime.exe"
    if case != "missing":
        candidate.write_bytes(b"candidate")
    error = None
    returncode = 0
    if case == "nonzero":
        returncode = 1
    elif case == "oserror":
        error = OSError("invalid executable")
    elif case == "timeout":
        error = subprocess.TimeoutExpired([str(candidate), "--version"], 30)
    probe = FakeRuntimeProbeCommands(returncode=returncode, error=error)
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    before = _file_snapshot(tmp_path)

    with pytest.raises(GatewayConfigError) as exc_info:
        service.rebind_runtime(
            root,
            litellm_executable=candidate,
            probe_commands=probe,
            ledger=ledger,
        )

    message = str(exc_info.value)
    outcome_reasons = {
        "litellm_runtime_missing",
        "litellm_runtime_probe_failed",
        "litellm_runtime_probe_unknown",
    }
    assert {reason for reason in outcome_reasons if reason in message} == {
        expected_reason
    }
    # a path is never a plain token (#727): the command keeps its shape with placeholders (the odd paths are not in it)
    assert "agenttalk --root <r> gateway runtime-rebind --litellm-executable <e>  (not a ready command" in message
    if case == "missing":
        assert probe.calls == []
    else:
        assert [call["argv"] for call in probe.calls] == [
            [str(candidate.resolve()), "--version"]
        ]
    if case == "timeout":
        assert "retry" in message
        assert "probe_failed" not in message
        assert type(exc_info.value) is not GatewayConfigError
        assert exc_info.value.retryable is True
        assert exc_info.value.reason_code == "litellm_runtime_probe_unknown"
    elif case in {"nonzero", "oserror"}:
        assert type(exc_info.value) is not GatewayConfigError
        assert exc_info.value.retryable is False
        assert exc_info.value.reason_code == "litellm_runtime_probe_failed"
    assert _file_snapshot(tmp_path) == before


@pytest.mark.parametrize("failure_at", ["construction", "start"])
def test_runtime_rebind_reader_thread_failure_is_retryable_unknown(
    tmp_path,
    monkeypatch,
    failure_at,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "candidate-runtime"
    candidate.write_bytes(b"candidate")
    candidate_started = tmp_path / "candidate.started"
    real_popen = subprocess.Popen
    spawned: list[subprocess.Popen] = []
    reader_calls: list[str] = []

    def capturing_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        spawned.append(process)
        return process

    class StartFailureThread:
        ident = None

        def start(self) -> None:
            reader_calls.append("start")
            raise RuntimeError("reader thread could not start")

        def join(self, timeout=None) -> None:
            _ = timeout
            reader_calls.append("join")
            raise AssertionError("a never-started reader must not be joined")

        def is_alive(self) -> bool:
            reader_calls.append("is_alive")
            raise AssertionError("a never-started reader has no liveness state")

    def failing_thread(*_args, **_kwargs):
        if failure_at == "construction":
            raise RuntimeError("reader thread could not be constructed")
        return StartFailureThread()

    monkeypatch.setattr(service.threading, "Thread", failing_thread)
    monkeypatch.setattr(service.subprocess, "Popen", capturing_popen)
    monkeypatch.setattr(
        service,
        "_RUNTIME_PROBE_BOOTSTRAP",
        (
            "import sys\n"
            "from pathlib import Path\n"
            "if sys.stdin.buffer.read(1) == b'1':\n"
            f"    Path({str(candidate_started)!r}).write_text('started', encoding='ascii')\n"
        ),
    )
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    before = _file_snapshot(tmp_path)

    with pytest.raises(service.LiteLLMRuntimeProbeUnknown) as exc_info:
        service.rebind_runtime(root, litellm_executable=candidate, ledger=ledger)

    assert exc_info.value.reason_code == "litellm_runtime_probe_unknown"
    assert exc_info.value.retryable is True
    expected_detail = (
        "reader thread could not be constructed"
        if failure_at == "construction"
        else "reader thread could not start"
    )
    assert expected_detail in str(exc_info.value.__cause__)
    assert "never-started reader" not in str(exc_info.value.__cause__)
    assert reader_calls == ([] if failure_at == "construction" else ["start"])
    assert len(spawned) == 1
    assert spawned[0].poll() is not None
    assert not candidate_started.exists()
    assert _file_snapshot(tmp_path) == before


@pytest.mark.parametrize("base", ["absent", "none", "missing", "directory"])
def test_runtime_probe_falls_back_when_base_interpreter_is_unavailable(tmp_path, monkeypatch, base):
    if base == "absent":
        monkeypatch.delattr(sys, "_base_executable", raising=False)
    else:
        value = {"none": None, "missing": str(tmp_path / "missing"), "directory": str(tmp_path)}[base]
        monkeypatch.setattr(sys, "_base_executable", value, raising=False)
    argv = [sys.executable, "-c", "print('candidate')"]
    result = service.RuntimeProbeCommands(timeout_seconds=10).run(argv, cwd=str(tmp_path), env=os.environ.copy())
    assert result.args == argv
    assert result.returncode == 0
    assert result.stdout.strip() == b"candidate"


@pytest.mark.skipif(os.name != "nt", reason="Windows job membership")
def test_runtime_probe_from_venv_contains_candidate_after_late_job_assignment(tmp_path):
    environment = tmp_path / "venv"
    venv.EnvBuilder(with_pip=False).create(environment)
    (environment / "Lib/site-packages/probe_only.py").write_text("VALUE = 'venv-only'\n")
    driver = r'''
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import threading
import time
from agenttalk import ovh_gateway_service as service

root = Path.cwd()
ready = root / "bootstrap-ready"
candidate_ready = root / "candidate-ready"
release = root / "release"
observed = {}
errors = []
observers = []
assert sys.prefix != sys.base_prefix
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel.OpenProcess.restype = wintypes.HANDLE
kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
kernel.CloseHandle.argtypes = [wintypes.HANDLE]
kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

def wait_for(path):
    deadline = time.monotonic() + 15
    while not path.exists():
        if time.monotonic() >= deadline:
            raise AssertionError("probe did not reach " + path.name)
        time.sleep(0.01)

def observe(job):
    handle = None
    try:
        wait_for(candidate_ready)
        pid = int(candidate_ready.read_text())
        handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED: look and wait only
        assert handle, ctypes.get_last_error()
        member = wintypes.BOOL()
        assert kernel.IsProcessInJob(handle, job, ctypes.byref(member)), ctypes.get_last_error()
        observed["member"] = bool(member.value)
    except BaseException as exc:
        errors.append(repr(exc))
    finally:
        release.touch()  # asks the candidate to leave
        if handle:
            # #859: the candidate is known by a number from a file, so it is waited for, never stopped. One that has
            # not left is reported; the probe's own kill-on-close job ends a real member when it is closed.
            if kernel.WaitForSingleObject(handle, 5000) != 0:
                errors.append(f"candidate {pid} has not left within 5 s of its release; it was not stopped")
            kernel.CloseHandle(handle)

attach = service._attach_kill_on_close_job
def late_attach(process):
    # The real interpreter is already running, including behind a venv launcher.
    wait_for(ready)
    assert not candidate_ready.exists(), "candidate started before the stdin gate"
    job, close = attach(process)
    observer = threading.Thread(target=observe, args=(job,))
    observers.append(observer)
    observer.start()
    return job, close

service._attach_kill_on_close_job = late_attach
service._RUNTIME_PROBE_BOOTSTRAP = (
    "from pathlib import Path\nPath('bootstrap-ready').touch()\n"
    + service._RUNTIME_PROBE_BOOTSTRAP
)
candidate = """
import json, os, sys, time
from pathlib import Path
import probe_only
Path('candidate-pid').write_text(str(os.getpid()))
Path('candidate-pid').replace('candidate-ready')
deadline = time.monotonic() + 20
while not Path('release').exists():
    if time.monotonic() >= deadline:
        raise SystemExit('candidate was not released')
    time.sleep(0.01)
print(json.dumps([probe_only.VALUE, sys.prefix, os.environ['PROBE_ENV'], str(Path.cwd())]))
"""
argv = [sys.executable, "-c", candidate]
try:
    result = service.RuntimeProbeCommands(timeout_seconds=25).run(
        argv, cwd=str(root), env={**os.environ, "PROBE_ENV": "kept"}
    )
finally:
    release.touch()
    for observer in observers:
        observer.join(20)
assert not any(observer.is_alive() for observer in observers)
assert not errors, errors
assert result.returncode == 0, result
assert result.args == argv
assert json.loads(result.stdout) == ["venv-only", sys.prefix, "kept", str(root)]
print(json.dumps(observed))
'''
    env = os.environ.copy()
    # The child must import this tree, even if the base has an older installed agenttalk.
    env["PYTHONPATH"] = str(Path(service.__file__).resolve().parents[1])
    result = subprocess.run(
        [str(environment / "Scripts/python.exe"), "-c", driver],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=75,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["member"], "candidate escaped the probe's own job"


@pytest.mark.parametrize("corruption", ["config_hash", "price_policy"])
def test_runtime_rebind_refuses_invalid_bound_manifest_before_probe(
    tmp_path,
    monkeypatch,
    corruption,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "candidate-runtime.exe"
    candidate.write_bytes(b"candidate")
    manifest_path = service.install_manifest_path(root)
    if corruption == "config_hash":
        litellm_config_path(root).write_bytes(b"changed outside the manifest")
        expected = "LiteLLM config hash mismatch"
    else:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["price_policy_hash"] = "stale"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        expected = "price policy mismatch"
    probe = FakeRuntimeProbeCommands(error=AssertionError("probe must not run"))
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    before = _file_snapshot(tmp_path)

    with pytest.raises(GatewayConfigError, match=expected):
        service.rebind_runtime(
            root,
            litellm_executable=candidate,
            probe_commands=probe,
            ledger=ledger,
        )

    assert probe.calls == []
    assert _file_snapshot(tmp_path) == before


def test_runtime_rebind_same_path_reprobes_and_is_byte_idempotent(
    tmp_path,
    monkeypatch,
) -> None:
    root, old_runtime, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    probe = FakeRuntimeProbeCommands()
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    before = _file_snapshot(tmp_path)

    result = service.rebind_runtime(
        root,
        litellm_executable=old_runtime,
        probe_commands=probe,
        ledger=ledger,
    )

    assert result["changed"] is False
    assert probe.calls[0]["argv"] == [str(old_runtime.resolve()), "--version"]
    assert _file_snapshot(tmp_path) == before


def test_runtime_rebind_accepts_valid_identity_without_path_shape_rules(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "odd path" / "launcher.with-unfamiliar-suffix"
    candidate.parent.mkdir()
    candidate.write_bytes(b"shim")
    probe = FakeRuntimeProbeCommands(returncode=0)
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    result = service.rebind_runtime(
        root,
        litellm_executable=candidate,
        probe_commands=probe,
        ledger=ledger,
    )

    assert result["litellm_executable"] == str(candidate.resolve())


def test_runtime_rebind_accepts_symlinked_launcher_when_host_supports_it(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    target = tmp_path / "runtime-target.exe"
    target.write_bytes(b"working")
    candidate = tmp_path / "runtime-link.exe"
    try:
        candidate.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"host cannot create a test symlink: {exc}")
    probe = FakeRuntimeProbeCommands()
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    result = service.rebind_runtime(
        root,
        litellm_executable=candidate,
        probe_commands=probe,
        ledger=ledger,
    )

    assert result["litellm_executable"] == str(target.resolve())
    assert probe.calls[0]["argv"] == [str(target.resolve()), "--version"]


def test_runtime_rebind_keeps_registered_task_bytes_but_run_uses_new_manifest_runtime(
    tmp_path,
    monkeypatch,
) -> None:
    root, old_runtime, ledger, front_token, internal_token = _install_for_runtime_rebind(
        tmp_path
    )
    candidate = tmp_path / "new-runtime.exe"
    candidate.write_bytes(b"working")
    execute = _python_pair(tmp_path / "agenttalk runtime")
    commands = FakeCommands()
    identity = expected_task_identity(
        root, execute=execute, principal="D\\u", ledger=ledger
    )
    install_task(root, commands=commands, execute=execute, principal="D\\u", ledger=ledger)
    registered_before = commands.tasks[identity.task_name]
    task_xml = service.gateway_state_dir(root) / "task.xml"
    task_xml_before = task_xml.read_bytes()
    task_identity_before = task_identity_path(root).read_bytes()
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    service.rebind_runtime(
        root,
        litellm_executable=candidate,
        probe_commands=FakeRuntimeProbeCommands(),
        ledger=ledger,
    )
    provider_key = tmp_path / "secrets" / "provider.txt"
    provider_key.write_text("provider-secret\n", encoding="utf-8")
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    captured: dict[str, object] = {}

    class SpawnObserved(Exception):
        pass

    def capture_spawn(argv, **_kwargs):
        captured["argv"] = list(argv)
        raise SpawnObserved

    with pytest.raises(SpawnObserved):
        run_service(
            root,
            ledger=ledger,
            key_path=provider_key,
            front_token_path=front_token,
            internal_token_path=internal_token,
            child_log_path=tmp_path / "litellm.log",
            popen=capture_spawn,
        )

    assert captured["argv"][0] == str(candidate.resolve())
    assert commands.tasks[identity.task_name] == registered_before
    assert task_xml.read_bytes() == task_xml_before
    assert task_identity_path(root).read_bytes() == task_identity_before
    assert "gateway run" in registered_before
    assert str(old_runtime.resolve()) not in registered_before
    assert str(candidate.resolve()) not in registered_before
    assert commands.started == []
    assert commands.stopped == []


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher identity boundary")
def test_runtime_rebind_real_probe_rejects_zero_exit_non_litellm_executable(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = Path(os.environ["COMSPEC"])
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    before = _file_snapshot(tmp_path)

    with pytest.raises(GatewayConfigError, match="litellm_runtime_probe_failed"):
        service.rebind_runtime(root, litellm_executable=candidate, ledger=ledger)

    assert _file_snapshot(tmp_path) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher identity boundary")
@pytest.mark.parametrize("suffix", [".cmd", ".bat"])
def test_runtime_rebind_real_probe_accepts_relative_forwarding_shim_with_odd_path(
    tmp_path,
    monkeypatch,
    suffix,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = _write_windows_litellm_identity_shim(
        tmp_path / "runtime path & Unicode Ω",
        suffix=suffix,
    )
    monkeypatch.chdir(tmp_path)
    relative_candidate = candidate.relative_to(tmp_path)
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    result = service.rebind_runtime(
        root,
        litellm_executable=relative_candidate,
        ledger=ledger,
    )

    assert result["litellm_executable"] == str(candidate.resolve())


@pytest.mark.skipif(os.name != "nt", reason="Windows process-tree boundary")
def test_runtime_rebind_real_probe_timeout_tears_down_candidate_descendants(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    runtime_dir = tmp_path / "timeout runtime"
    runtime_dir.mkdir()
    ready = runtime_dir / "child.ready"
    release = runtime_dir / "child.release"
    sentinel = runtime_dir / "child.survived"
    child = runtime_dir / "child.py"
    child.write_text(
        """import os
import sys
import time
from pathlib import Path

ready, release, sentinel = map(Path, sys.argv[1:])
ready.write_text(str(os.getpid()), encoding=\"ascii\")
while not release.exists():
    time.sleep(0.02)
sentinel.write_text(\"survived\", encoding=\"ascii\")
""",
        encoding="utf-8",
    )
    candidate = runtime_dir / "litellm.cmd"
    candidate.write_text(
        (
            "@echo off\r\n"
            ">nul ping -n 2 -w 1000 127.0.0.1\r\n"
            f'start "" /b "{sys.executable}" "{child}" "{ready}" "{release}" "{sentinel}"\r\n'
            ":wait_ready\r\n"
            f'if not exist "{ready}" (\r\n'
            "  >nul ping -n 2 -w 100 127.0.0.1\r\n"
            "  goto wait_ready\r\n"
            ")\r\n"
            ":hang\r\n"
            ">nul ping -n 2 -w 1000 127.0.0.1\r\n"
            "goto hang\r\n"
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(service, "LITELLM_RUNTIME_PROBE_TIMEOUT_SECONDS", 3.0)
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    manifest_before = service.install_manifest_path(root).read_bytes()

    with pytest.raises(GatewayConfigError, match="litellm_runtime_probe_unknown"):
        service.rebind_runtime(root, litellm_executable=candidate, ledger=ledger)

    assert ready.is_file(), "fixture never proved that the descendant started"
    release.write_text("release", encoding="ascii")
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not sentinel.exists():
        time.sleep(0.02)
    assert not sentinel.exists()
    assert service.install_manifest_path(root).read_bytes() == manifest_before


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher identity boundary")
def test_runtime_rebind_real_probe_rejects_oversized_untrusted_output(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    runtime_dir = tmp_path / "noisy runtime"
    runtime_dir.mkdir()
    implementation = runtime_dir / "noisy.py"
    implementation.write_text(
        "print('LiteLLM: Current Version = 1.91.3')\nprint('x' * 4096)\n",
        encoding="utf-8",
    )
    candidate = runtime_dir / "litellm.cmd"
    _write_windows_batch_forwarder(candidate, implementation)
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    with pytest.raises(GatewayConfigError, match="litellm_runtime_probe_failed"):
        service.rebind_runtime(root, litellm_executable=candidate, ledger=ledger)


def test_runtime_rebind_compare_and_swap_refuses_candidate_manifest_mutation(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = tmp_path / "candidate-runtime.exe"
    candidate.write_bytes(b"candidate")
    manifest_path = service.install_manifest_path(root)
    mutated: dict[str, bytes] = {}

    def mutate_manifest() -> None:
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
        value["candidate_touch"] = True
        manifest_path.write_text(json.dumps(value), encoding="utf-8")
        mutated["bytes"] = manifest_path.read_bytes()

    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)

    with pytest.raises(GatewayConfigError, match="gateway_runtime_manifest_changed"):
        service.rebind_runtime(
            root,
            litellm_executable=candidate,
            probe_commands=FakeRuntimeProbeCommands(side_effect=mutate_manifest),
            ledger=ledger,
        )

    assert manifest_path.read_bytes() == mutated["bytes"]


@pytest.mark.skipif(os.name != "nt", reason="Windows subprocess race boundary")
def test_runtime_rebind_serializes_supported_reconfigure_before_manifest_write(
    tmp_path,
    monkeypatch,
) -> None:
    root, _, ledger, _, _ = _install_for_runtime_rebind(tmp_path)
    candidate = _write_windows_litellm_identity_shim(tmp_path / "race runtime")
    manifest_path = service.install_manifest_path(root)
    before_candidate_write = threading.Event()
    release_candidate_write = threading.Event()
    reconfigure_done = threading.Event()
    errors: dict[str, BaseException] = {}
    real_write_json = service._durable_write_json

    def blocking_write(path, value) -> None:
        if (
            Path(path) == manifest_path
            and isinstance(value, dict)
            and value.get("litellm_executable") == str(candidate.resolve())
        ):
            before_candidate_write.set()
            if not release_candidate_write.wait(timeout=10.0):
                raise AssertionError("test did not release the rebind manifest write")
        real_write_json(path, value)

    def do_rebind() -> None:
        try:
            service.rebind_runtime(root, litellm_executable=candidate, ledger=ledger)
        except BaseException as exc:  # noqa: BLE001 - asserted across the thread boundary
            errors["rebind"] = exc

    def do_reconfigure() -> None:
        try:
            service.reconfigure_endpoint(root, ledger=ledger)
        except BaseException as exc:  # noqa: BLE001 - asserted across the thread boundary
            errors["reconfigure"] = exc
        finally:
            reconfigure_done.set()

    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    monkeypatch.setattr(service, "_durable_write_json", blocking_write)
    monkeypatch.setattr(service, "DEFAULT_API_BASE", "https://fresh.example/v1")
    rebind_thread = threading.Thread(target=do_rebind, daemon=True)
    rebind_thread.start()
    assert before_candidate_write.wait(timeout=10.0)
    reconfigure_thread = threading.Thread(target=do_reconfigure, daemon=True)
    reconfigure_thread.start()
    interleaved = reconfigure_done.wait(timeout=1.0)
    release_candidate_write.set()
    rebind_thread.join(timeout=10.0)
    reconfigure_thread.join(timeout=10.0)

    assert not rebind_thread.is_alive()
    assert not reconfigure_thread.is_alive()
    assert interleaved is False
    assert errors == {}
    manifest = service.load_install_manifest(root, ledger=ledger)
    assert manifest["litellm_executable"] == str(candidate.resolve())
    assert manifest["litellm_config_sha256"] == hashlib.sha256(
        litellm_config_path(root).read_bytes()
    ).hexdigest()


def test_runtime_rebind_waits_for_service_startup_then_refuses_owned_sockets(
    tmp_path,
    monkeypatch,
) -> None:
    root, old_runtime, ledger, front_token, internal_token = _install_for_runtime_rebind(
        tmp_path
    )
    candidate = tmp_path / "candidate-runtime.exe"
    candidate.write_bytes(b"candidate")
    provider_key = tmp_path / "secrets" / "provider.txt"
    provider_key.write_text("provider-secret\n", encoding="utf-8")
    startup_spawned = threading.Event()
    allow_bind = threading.Event()
    sockets_owned = threading.Event()
    serving = threading.Event()
    stop_serving = threading.Event()
    rebind_checked_sockets = threading.Event()
    results: dict[str, object] = {}
    errors: dict[str, BaseException] = {}

    class FakeProcess:
        pid = os.getpid()

        def __init__(self) -> None:
            self.stdout = io.StringIO("")
            self.alive = True

        def poll(self):
            return None if self.alive else 0

        def terminate(self) -> None:
            self.alive = False

        def kill(self) -> None:
            self.alive = False

        def wait(self, timeout=None):
            self.alive = False
            return 0

    class FakeServer:
        def serve_forever(self, poll_interval=None) -> None:
            serving.set()
            if not stop_serving.wait(timeout=10.0):
                raise AssertionError("test did not stop the fake server")

        def shutdown(self) -> None:
            stop_serving.set()

        def server_close(self) -> None:
            return None

    class FakeFront:
        def __init__(self, _config, _ledger) -> None:
            pass

        def make_server(self):
            sockets_owned.set()
            return FakeServer()

        def drain(self, _timeout) -> None:
            return None

    def fake_popen(_argv, **_kwargs):
        startup_spawned.set()
        return FakeProcess()

    def wait_until_allowed(_front, _process) -> None:
        if not allow_bind.wait(timeout=10.0):
            raise AssertionError("test did not allow the service to bind")

    def observed_sockets_free() -> bool:
        rebind_checked_sockets.set()
        return not sockets_owned.is_set()

    def do_run() -> None:
        try:
            results["run"] = run_service(
                root,
                ledger=ledger,
                key_path=provider_key,
                front_token_path=front_token,
                internal_token_path=internal_token,
                child_log_path=tmp_path / "litellm.log",
                popen=fake_popen,
            )
        except BaseException as exc:  # noqa: BLE001 - asserted across the thread boundary
            errors["run"] = exc

    def do_rebind() -> None:
        try:
            results["rebind"] = service.rebind_runtime(
                root,
                litellm_executable=candidate,
                probe_commands=FakeRuntimeProbeCommands(),
                ledger=ledger,
            )
        except BaseException as exc:  # noqa: BLE001 - asserted across the thread boundary
            errors["rebind"] = exc

    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    monkeypatch.setattr(service, "_wait_liveliness", wait_until_allowed)
    monkeypatch.setattr(service, "GatewayFront", FakeFront)
    monkeypatch.setattr(service, "_process_start_token", lambda _pid: "start")
    monkeypatch.setattr(service, "_both_sockets_free", observed_sockets_free)
    run_thread = threading.Thread(target=do_run, daemon=True)
    run_thread.start()
    assert startup_spawned.wait(timeout=10.0)
    rebind_thread = threading.Thread(target=do_rebind, daemon=True)
    rebind_thread.start()
    checked_before_bind = rebind_checked_sockets.wait(timeout=1.0)
    allow_bind.set()
    assert serving.wait(timeout=10.0)
    rebind_thread.join(timeout=10.0)
    stop_serving.set()
    run_thread.join(timeout=10.0)

    assert checked_before_bind is False
    assert not rebind_thread.is_alive()
    assert not run_thread.is_alive()
    assert results == {"run": 0}
    assert isinstance(errors.get("rebind"), GatewayConfigError)
    assert "while the gateway is running" in str(errors["rebind"])
    assert "run" not in errors
    assert service.load_install_manifest(root, ledger=ledger)["litellm_executable"] == str(
        old_runtime.resolve()
    )


def test_reconfigure_rebinds_config_and_manifest_and_preserves_ledger_and_tokens(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    install_json = tmp_path / "spend" / "install.json"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", install_json)
    root, front_token, internal_token = _install_for_reconfigure(tmp_path, ledger)

    # Simulate a pre-change install whose generated config points at a stale base.
    cfg = litellm_config_path(root)
    stale = service.render_litellm_config(api_base="https://stale.example/v1").encode("utf-8")
    cfg.write_bytes(stale)
    manifest_path = service.install_manifest_path(root)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["litellm_config_sha256"] = hashlib.sha256(stale).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    ledger_before = install_json.read_bytes()
    front_before = front_token.read_bytes()
    internal_before = internal_token.read_bytes()

    result = service.reconfigure_endpoint(root, ledger=ledger)

    assert result["reconfigured"] is True
    assert result["changed"] is True
    assert result["api_base"] == service.DEFAULT_API_BASE
    expected_cfg = service.render_litellm_config(
        api_base=service.DEFAULT_API_BASE
    ).encode("utf-8")
    assert cfg.read_bytes() == expected_cfg
    assert result["config_sha256"] == hashlib.sha256(expected_cfg).hexdigest()
    reloaded = service.load_install_manifest(root, ledger=ledger)
    assert reloaded["litellm_config_sha256"] == result["config_sha256"]
    # Ledger marker + both tokens are byte-for-byte untouched.
    assert install_json.read_bytes() == ledger_before
    assert front_token.read_bytes() == front_before
    assert internal_token.read_bytes() == internal_before


def test_reconfigure_refuses_while_gateway_running(tmp_path, monkeypatch) -> None:
    ledger = SpendLedger(
        tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json"
    )
    root, _, _ = _install_for_reconfigure(tmp_path, ledger)
    monkeypatch.setattr(service, "_both_sockets_free", lambda: False)
    with pytest.raises(GatewayConfigError, match="while the gateway is running"):
        service.reconfigure_endpoint(root, ledger=ledger)


def test_reconfigure_requires_existing_install(tmp_path) -> None:
    with pytest.raises(GatewayConfigError, match="requires an existing install"):
        service.reconfigure_endpoint(tmp_path / "project")


def test_reconfigure_is_idempotent_on_a_fresh_install(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    ledger = SpendLedger(
        tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json"
    )
    root, _, _ = _install_for_reconfigure(tmp_path, ledger)
    # A fresh install already renders the pinned base, so reconfigure is a no-op.
    first = service.reconfigure_endpoint(root, ledger=ledger)
    assert first["changed"] is False
    second = service.reconfigure_endpoint(root, ledger=ledger)
    assert second["changed"] is False
    assert second["config_sha256"] == first["config_sha256"]


NON_DEFAULT_ENVELOPE = {
    "trial_cutoff_micro_eur": 40_000_000,
    "soft_stop_micro_eur": 36_000_000,
    "external_ceiling_micro_eur": 60_000_000,
}


def _install_at_envelope(tmp_path, name, **envelope):
    base = tmp_path / name
    root = base / "project"
    ledger = SpendLedger(base / "spend" / "ledger.sqlite3", base / "spend" / "install.json")
    base.mkdir(parents=True)
    executable = base / "litellm.exe"
    executable.write_bytes(b"fake")
    front_token = base / "secrets" / "front.txt"
    internal_token = base / "secrets" / "internal.txt"
    result = initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=580_000,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
        **envelope,
    )
    return root, ledger, front_token, internal_token, result


def _capture_runtime_marker(monkeypatch, root, ledger, front_token, internal_token, key):
    captured: dict[str, dict] = {}

    class FakeProcess:
        pid = os.getpid()
        stdout = io.StringIO("")

        def poll(self):
            return None

        def terminate(self) -> None:
            return

        def kill(self) -> None:
            return

        def wait(self, timeout=None) -> int:
            return 0

    class FakeServer:
        def serve_forever(self, **_kwargs) -> None:
            captured["marker"] = json.loads(
                runtime_marker_path(root).read_text(encoding="utf-8")
            )

        def shutdown(self) -> None:
            return

        def server_close(self) -> None:
            return

    class FakeFront:
        def __init__(self, _config, _ledger) -> None:
            return

        def make_server(self):
            return FakeServer()

        def drain(self, _timeout) -> bool:
            return True

    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text("provider-secret\n", encoding="utf-8")
    with monkeypatch.context() as scoped:
        scoped.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
        scoped.setattr(service, "_wait_liveliness", lambda _front, _process: None)
        scoped.setattr(service, "GatewayFront", FakeFront)
        rc = run_service(
            root,
            ledger=ledger,
            key_path=key,
            front_token_path=front_token,
            internal_token_path=internal_token,
            child_log_path=key.parent / "litellm.log",
            popen=lambda *_args, **_kwargs: FakeProcess(),
        )
    assert rc == 0
    return captured["marker"]


def test_non_default_envelope_binds_the_ledger_hash_in_every_service_artifact(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("OVH_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    root, ledger, front_token, internal_token, result = _install_at_envelope(
        tmp_path, "custom", **NON_DEFAULT_ENVELOPE
    )
    ledger_hashes = ledger.policy_hashes()
    ledger_price_hash = ledger_hashes["price_policy_hash"]
    ledger_cap_hash = ledger_hashes["child_cap_policy_hash"]
    assert ledger_price_hash == result["price_policy_hash"]
    assert ledger_price_hash != price_policy_hash()
    assert ledger_cap_hash != child_cap_policy_hash()

    manifest = json.loads(service.install_manifest_path(root).read_text(encoding="utf-8"))
    assert manifest["price_policy_hash"] == ledger_price_hash
    assert service.load_install_manifest(root, ledger=ledger) == manifest

    commands = FakeCommands()
    installed = install_task(root, commands=commands, ledger=ledger)
    stored_identity = json.loads(task_identity_path(root).read_text(encoding="utf-8"))
    assert installed["price_policy_hash"] == ledger_price_hash
    assert stored_identity["price_policy_hash"] == ledger_price_hash
    assert expected_task_identity(root, ledger=ledger).price_policy_hash == ledger_price_hash

    marker = _capture_runtime_marker(
        monkeypatch,
        root,
        ledger,
        front_token,
        internal_token,
        tmp_path / "custom" / "k" / "key.txt",
    )
    assert marker["price_policy_hash"] == ledger_price_hash
    assert marker["child_cap_policy_hash"] == ledger_cap_hash

    service._durable_write_json(runtime_marker_path(root), marker)
    monkeypatch.setattr(
        service,
        "exclusive_bind_probe",
        lambda _host, _port: (_ for _ in ()).throw(GatewayConfigError("occupied")),
    )
    monkeypatch.setattr(service.GatewayFront, "internal_liveliness", lambda _self: True)
    monkeypatch.setattr(service, "_public_front_attested", lambda: True)
    status = gateway_status(
        root,
        commands=commands,
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    assert status["ready"] is True
    assert status["price_policy_hash"] == ledger_price_hash
    assert status["child_cap_policy_hash"] == ledger_cap_hash
    assert status["price_policy_hash"] == status["ledger"]["policy_hash"]
    assert status["runtime"]["price_policy_hash"] == ledger_price_hash
    assert status["runtime"]["child_cap_policy_hash"] == ledger_cap_hash

    stale_marker = dict(marker, price_policy_hash=price_policy_hash())
    service._durable_write_json(runtime_marker_path(root), stale_marker)
    stale = gateway_status(
        root,
        commands=commands,
        ledger=ledger,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    assert "runtime_marker_invalid" in stale["errors"]
    assert stale["ready"] is False


def test_default_envelope_install_is_byte_identical_to_the_module_defaults(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.delenv("OVH_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    root, ledger, front_token, internal_token, result = _install_at_envelope(
        tmp_path, "default"
    )
    assert result["price_policy_hash"] == price_policy_hash()
    assert ledger.policy_hashes() == {
        "price_policy_hash": price_policy_hash(),
        "child_cap_policy_hash": child_cap_policy_hash(),
    }
    manifest = json.loads(service.install_manifest_path(root).read_text(encoding="utf-8"))
    assert manifest["price_policy_hash"] == price_policy_hash()
    commands = FakeCommands()
    install_task(root, commands=commands, ledger=ledger)
    stored_identity = json.loads(task_identity_path(root).read_text(encoding="utf-8"))
    assert stored_identity == asdict(
        service._backend_identity(commands, expected_task_identity(root, ledger=_DEFAULT_LEDGER))
    )
    assert stored_identity["price_policy_hash"] == price_policy_hash()
    marker = _capture_runtime_marker(
        monkeypatch,
        root,
        ledger,
        front_token,
        internal_token,
        tmp_path / "default" / "k" / "key.txt",
    )
    assert marker["price_policy_hash"] == price_policy_hash()
    assert marker["child_cap_policy_hash"] == child_cap_policy_hash()


def test_manifest_and_task_written_under_one_envelope_fail_against_another_ledger(
    tmp_path, monkeypatch
) -> None:
    root, default_ledger, front_token, internal_token, _ = _install_at_envelope(
        tmp_path, "default"
    )
    commands = FakeCommands()
    install_task(root, commands=commands, ledger=default_ledger)
    other = SpendLedger(
        tmp_path / "other" / "ledger.sqlite3", tmp_path / "other" / "install.json"
    )
    other.initialize(
        opening_micro_eur=580_000,
        opening_evidence="test dashboard, observed 2026-07-16",
        child_cap_issuer_token=front_token.read_text(encoding="utf-8").strip(),
        **NON_DEFAULT_ENVELOPE,
    )
    assert other.policy_hashes()["price_policy_hash"] != price_policy_hash()

    with pytest.raises(GatewayConfigError, match="price policy mismatch"):
        service.load_install_manifest(root, ledger=other)
    before = _file_snapshot(root)
    with monkeypatch.context() as scoped:
        scoped.setattr(service, "_both_sockets_free", lambda: True)
        # A changed pinned endpoint would be rewritten if the refusal came too late.
        scoped.setattr(service, "DEFAULT_API_BASE", "https://fresh.example/v1")
        with pytest.raises(GatewayConfigError, match="price policy mismatch"):
            service.reconfigure_endpoint(root, ledger=other)
        assert _file_snapshot(root) == before
        with pytest.raises(GatewayConfigError, match="price policy mismatch"):
            service.rebind_runtime(
                root, litellm_executable=tmp_path / "default" / "litellm.exe", ledger=other
            )
        assert _file_snapshot(root) == before
    assert service.load_install_manifest(root, ledger=default_ledger)

    status = gateway_status(
        root,
        commands=commands,
        ledger=other,
        front_token_path=front_token,
        internal_token_path=internal_token,
    )
    assert "install_manifest_invalid" in status["errors"]
    assert "task_identity_invalid" in status["errors"]
    assert status["task_identity_ok"] is False
    assert status["price_policy_hash"] == other.policy_hashes()["price_policy_hash"]


def test_status_reports_no_policy_hash_when_the_ledger_is_unavailable(tmp_path) -> None:
    ledger = SpendLedger(
        tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json"
    )
    status = gateway_status(tmp_path, commands=FakeCommands(), ledger=ledger)
    assert status["price_policy_hash"] is None
    assert status["child_cap_policy_hash"] is None
    assert "ledger_blocked" in status["errors"]
    assert status["task_identity_ok"] is False


# ---------------------------------------------------- reasoning parameters


def test_init_with_reasoning_params_renders_them_and_records_them_in_the_manifest(
    tmp_path,
) -> None:
    root, ledger, _front, _internal, _result = _install_at_envelope(
        tmp_path, "rp", reasoning_params={"reasoning_effort": "low"}
    )
    config = litellm_config_path(root).read_text(encoding="utf-8")
    assert 'reasoning_effort: "low"' in config
    assert "merge_reasoning_content_in_choices" not in config
    manifest = json.loads(service.install_manifest_path(root).read_text(encoding="utf-8"))
    assert manifest["reasoning_params"] == {"reasoning_effort": "low"}
    status = gateway_status(root, commands=FakeCommands(), ledger=ledger)
    assert status["reasoning_params"] == {"reasoning_effort": "low"}


def test_default_install_has_no_reasoning_params_anywhere(tmp_path) -> None:
    root, ledger, _front, _internal, _result = _install_at_envelope(tmp_path, "rp0")
    config = litellm_config_path(root).read_text(encoding="utf-8")
    assert "reasoning" not in config
    manifest = json.loads(service.install_manifest_path(root).read_text(encoding="utf-8"))
    assert "reasoning_params" not in manifest
    assert gateway_status(root, commands=FakeCommands(), ledger=ledger)["reasoning_params"] == {}


def test_init_refuses_an_invalid_reasoning_param_before_creating_any_state(tmp_path) -> None:
    from agenttalk.ovh_gateway_reasoning import ReasoningParamError

    base = tmp_path / "bad"
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    ledger = SpendLedger(base / "spend" / "ledger.sqlite3", base / "spend" / "install.json")
    with pytest.raises(ReasoningParamError):
        initialize_install(
            base / "project",
            litellm_executable=executable,
            opening_micro_eur=580_000,
            opening_evidence="test dashboard, observed 2026-07-16",
            ledger=ledger,
            front_token_path=base / "secrets" / "front.txt",
            internal_token_path=base / "secrets" / "internal.txt",
            reasoning_params={"model": "other"},
        )
    assert not (base / "project").exists()
    assert ledger.installation_state() == "absent"


def _reconfigure_root(tmp_path, monkeypatch, **params):
    monkeypatch.setattr(service, "_both_sockets_free", lambda: True)
    root, ledger, _front, _internal, _result = _install_at_envelope(tmp_path, "rc", **params)
    return root, ledger


def test_reconfigure_keeps_the_stored_reasoning_params_when_none_are_given(
    tmp_path, monkeypatch
) -> None:
    root, ledger = _reconfigure_root(
        tmp_path, monkeypatch, reasoning_params={"reasoning_effort": "low"}
    )
    before = litellm_config_path(root).read_bytes()
    result = service.reconfigure_endpoint(root, ledger=ledger)
    assert result["changed"] is False
    assert result["reasoning_params"] == {"reasoning_effort": "low"}
    assert litellm_config_path(root).read_bytes() == before


def test_reconfigure_replaces_then_clears_reasoning_params_without_touching_the_ledger(
    tmp_path, monkeypatch
) -> None:
    root, ledger = _reconfigure_root(tmp_path, monkeypatch)
    marker_path = tmp_path / "rc" / "spend" / "install.json"
    marker_before = marker_path.read_bytes()
    default_config = litellm_config_path(root).read_bytes()

    changed = service.reconfigure_endpoint(
        root, ledger=ledger, reasoning_params={"chat_template_kwargs.enable_thinking": False}
    )
    assert changed["changed"] is True
    config = litellm_config_path(root).read_text(encoding="utf-8")
    assert "chat_template_kwargs:\n          enable_thinking: false\n" in config
    manifest = service.load_install_manifest(root, ledger=ledger)
    assert manifest["reasoning_params"] == {"chat_template_kwargs.enable_thinking": False}

    cleared = service.reconfigure_endpoint(root, ledger=ledger, clear_reasoning_params=True)
    assert cleared["changed"] is True and cleared["reasoning_params"] == {}
    assert litellm_config_path(root).read_bytes() == default_config
    assert "reasoning_params" not in service.load_install_manifest(root, ledger=ledger)
    assert marker_path.read_bytes() == marker_before  # no re-init, no new canary


def test_reconfigure_refuses_setting_and_clearing_reasoning_params_together(
    tmp_path, monkeypatch
) -> None:
    root, ledger = _reconfigure_root(tmp_path, monkeypatch)
    with pytest.raises(GatewayConfigError, match="mutually exclusive"):
        service.reconfigure_endpoint(
            root,
            ledger=ledger,
            reasoning_params={"reasoning_effort": "low"},
            clear_reasoning_params=True,
        )


def test_a_tampered_manifest_reasoning_param_fails_closed(tmp_path, monkeypatch) -> None:
    root, ledger = _reconfigure_root(
        tmp_path, monkeypatch, reasoning_params={"reasoning_effort": "low"}
    )
    manifest_path = service.install_manifest_path(root)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["reasoning_params"] = {"model": "other"}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(GatewayConfigError, match="reasoning parameters are invalid"):
        service.load_install_manifest(root, ledger=ledger)
    with pytest.raises(GatewayConfigError, match="reasoning parameters are invalid"):
        service.reconfigure_endpoint(root, ledger=ledger)
    status = gateway_status(root, commands=FakeCommands(), ledger=ledger)
    assert "install_manifest_invalid" in status["errors"]


def _installed_for_start(tmp_path, commands, monkeypatch):
    root = tmp_path / "project"
    ledger = SpendLedger(tmp_path / "spend" / "ledger.sqlite3", tmp_path / "spend" / "install.json")
    executable = tmp_path / "litellm.exe"
    executable.write_bytes(b"fake")
    initialize_install(
        root,
        litellm_executable=executable,
        opening_micro_eur=0,
        opening_evidence="test dashboard, observed 2026-07-16",
        ledger=ledger,
        front_token_path=tmp_path / "secrets" / "front.txt",
        internal_token_path=tmp_path / "secrets" / "internal.txt",
    )
    ledger.place_hold(reason="start watched service before enabling paid proof")
    install_task(root, commands=commands, ledger=ledger)
    # not ready yet, and no token errors: the state `gateway start` is meant to begin from
    monkeypatch.setattr(service, "gateway_status", lambda *_a, **_k: {"ready": False, "errors": []})
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)
    return root, ledger


class _RefusingStartCommands(FakeCommands):
    def start(self, task_name: str) -> None:
        raise service.GatewayConfigError("the task cannot be run (it is disabled)")


def _put_stop_file(root, text: str = "operator-stop\n") -> None:
    kill = service.kill_switch_path(root)
    kill.parent.mkdir(parents=True, exist_ok=True)
    kill.write_text(text, encoding="ascii")


def test_start_keeps_the_stop_file_when_a_port_is_busy(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root)

    def busy(_host, _port):
        raise service.GatewayConfigError("gateway port is already occupied")

    monkeypatch.setattr(service, "exclusive_bind_probe", busy)
    with pytest.raises(service.GatewayConfigError, match="occupied"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert service.kill_switch_path(root).read_text(encoding="ascii") == "operator-stop\n"
    assert commands.started == []


def test_start_restores_the_stop_file_when_the_task_cannot_be_run(tmp_path, monkeypatch) -> None:
    commands = _RefusingStartCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root, "stopped by the operator\n")
    monkeypatch.setattr(service, "exclusive_bind_probe", lambda _host, _port: None)

    with pytest.raises(service.GatewayConfigError, match="disabled"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert service.kill_switch_path(root).read_text(encoding="ascii") == "stopped by the operator\n"


def test_failed_start_does_not_create_a_stop_file_the_operator_never_had(tmp_path, monkeypatch) -> None:
    commands = _RefusingStartCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)

    with pytest.raises(service.GatewayConfigError, match="disabled"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert not service.kill_switch_path(root).exists()


def test_start_removes_the_stop_file_once_the_task_was_asked_to_run(tmp_path, monkeypatch) -> None:
    """Unchanged: after commands.start succeeded the stop file stays gone, even if readiness times out."""
    commands = FakeCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root)
    monkeypatch.setattr(service, "gateway_status", lambda *_a, **_k: {"ready": False, "errors": ["x"]})

    with pytest.raises(service.GatewayConfigError, match="did not become ready"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert commands.started == [project_task_name(root)]
    assert not service.kill_switch_path(root).exists()


def test_linux_start_restores_the_stop_file_when_the_unit_cannot_be_started(tmp_path, monkeypatch) -> None:
    class Refusing(FakeSystemdCommands):
        def start(self, unit_name: str) -> None:
            raise service.GatewayConfigError("unit refused to start")

    commands = Refusing()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root)

    with pytest.raises(service.GatewayConfigError, match="refused"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert service.kill_switch_path(root).exists()


def _stop_file_path_class(*, interrupt_after_unlink=False, refuse_write=False):
    """A path for gateway.kill that misbehaves at one chosen moment (the real file operations still happen)."""
    base = type(Path())

    class Flaky(base):
        def unlink(self, missing_ok=False):
            super().unlink(missing_ok=missing_ok)
            if interrupt_after_unlink:
                raise KeyboardInterrupt

        def write_bytes(self, data):
            if refuse_write:
                raise PermissionError("denied")
            return super().write_bytes(data)

    return Flaky


def test_an_interrupt_right_after_the_stop_file_is_removed_puts_it_back(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root, "operator-stop\n")
    flaky = _stop_file_path_class(interrupt_after_unlink=True)
    monkeypatch.setattr(service, "kill_switch_path", lambda r: flaky(service.gateway_state_dir(r) / "gateway.kill"))

    with pytest.raises(KeyboardInterrupt):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert (service.gateway_state_dir(root) / "gateway.kill").read_text(encoding="ascii") == "operator-stop\n"
    assert commands.started == []


def test_a_refused_start_and_a_failed_write_back_say_plainly_the_stop_file_is_missing(
        tmp_path, monkeypatch) -> None:
    commands = _RefusingStartCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root)
    flaky = _stop_file_path_class(refuse_write=True)
    monkeypatch.setattr(service, "kill_switch_path", lambda r: flaky(service.gateway_state_dir(r) / "gateway.kill"))

    with pytest.raises(service.GatewayConfigError) as caught:
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    text = str(caught.value)
    assert "NOT protected by a stop file" in text and "agenttalk gateway stop" in text
    assert "disabled" in text and "denied" in text                       # both errors are shown
    assert "disabled" in str(caught.value.__cause__)                     # and the start error is the cause


@pytest.mark.parametrize("start_fails", [True, False])
def test_no_service_can_start_while_the_stop_file_is_out(tmp_path, monkeypatch, start_fails) -> None:
    """A startup attempted by another trigger while `gateway start` holds the lock waits for it; after a failed start
    it then finds the stop file back and refuses, after a successful start it is free to go on."""
    monkeypatch.setattr(service, "GATEWAY_LIFECYCLE_LOCK_TIMEOUT_SECONDS", 0.0)
    monkeypatch.setattr(service, "GATEWAY_START_HOLD_ALLOWANCE_SECONDS", 0.0)
    attempts: list[str] = []

    class Racing(FakeCommands):
        def start(self, task_name: str) -> None:
            try:
                run_service(root)
            except service.GatewayLifecycleContended:
                attempts.append("waited for the lock")
            if start_fails:
                raise service.GatewayConfigError("the task cannot be run (it is disabled)")
            super().start(task_name)

    commands = Racing()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root)
    kill = service.kill_switch_path(root)

    if start_fails:
        with pytest.raises(service.GatewayConfigError, match="disabled"):
            start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)
        assert kill.exists()
        with pytest.raises(service.GatewayConfigError, match="gateway.kill is present"):
            run_service(root)                                            # the later startup refuses
    else:
        with pytest.raises(service.GatewayConfigError, match="did not become ready"):
            start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)
        assert not kill.exists()
        with service._gateway_lifecycle_lock(root, "probe"):             # the lock is free again afterwards
            pass
    assert attempts == ["waited for the lock"]


@pytest.mark.parametrize("backend", [FakeCommands, FakeSystemdCommands])
def test_a_slow_but_successful_start_does_not_make_the_service_give_up(tmp_path, monkeypatch, backend) -> None:
    """The scheduler call succeeds, but later than the plain lock wait. The service launched by it waits at its
    startup lock longer than the call can last, so it gets the lock once `gateway start` lets go."""
    monkeypatch.setattr(service, "GATEWAY_LIFECYCLE_LOCK_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(service, "GATEWAY_START_HOLD_ALLOWANCE_SECONDS", 5.0, raising=False)
    observed_timeouts = []
    real_lock = service.CrossProcessLifecycleLock

    def observe_lock(*args, **kwargs):
        observed_timeouts.append(kwargs["timeout_seconds"])
        return real_lock(*args, **kwargs)

    monkeypatch.setattr(service, "CrossProcessLifecycleLock", observe_lock)
    outcome: list[object] = []

    def service_startup() -> None:
        try:
            with service._gateway_lifecycle_lock(root, "run-service-startup"):
                outcome.append("got the lock")
        except BaseException as exc:  # noqa: BLE001 - reported to the test thread
            outcome.append(exc)

    class Slow(backend):
        def start(self, task_name: str) -> None:
            thread = threading.Thread(target=service_startup)
            thread.start()
            time.sleep(0.6)                      # longer than the plain 0.2 s wait
            super().start(task_name)
            self.thread = thread

    commands = Slow()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    with pytest.raises(service.GatewayConfigError, match="did not become ready"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)
    commands.thread.join(timeout=10)

    assert 5.2 in observed_timeouts
    assert outcome == ["got the lock"]
    assert commands.started


def test_other_lifecycle_operations_keep_the_plain_lock_wait(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(service, "GATEWAY_LIFECYCLE_LOCK_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(service, "GATEWAY_START_HOLD_ALLOWANCE_SECONDS", 60.0)
    started = time.monotonic()
    with service._gateway_lifecycle_lock(tmp_path, "start"):
        with pytest.raises(service.GatewayLifecycleContended):
            with service._gateway_lifecycle_lock(tmp_path, "reconfigure"):
                raise AssertionError("the lock was not held")
    assert time.monotonic() - started < 10


def _lock_that_fails_on_exit(monkeypatch, seen=None) -> None:
    import contextlib

    @contextlib.contextmanager
    def failing_exit(_root, _operation):
        try:
            yield
        finally:                      # the lock lets go, and then fails (also while another error passes through)
            if seen is not None:
                seen.append("released")
            raise OSError("could not release the lifecycle lock")  # noqa: B012

    monkeypatch.setattr(service, "_gateway_lifecycle_lock", failing_exit)


@pytest.mark.parametrize("backend", [FakeCommands, FakeSystemdCommands])
def test_a_lock_exit_error_after_a_successful_start_does_not_restore_after_the_release(
        tmp_path, monkeypatch, backend) -> None:
    """Once the start request succeeded the stop file stays removed: the service just launched may already hold the
    lock, so putting the file back after the release would come too late to protect anything and would lie."""
    commands = backend()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root, "stopped by the operator" + chr(10))
    seen: list[str] = []
    _lock_that_fails_on_exit(monkeypatch, seen)

    with pytest.raises(service.GatewayConfigError) as caught:
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    text = str(caught.value)
    assert "was requested and the gateway may be starting" in text
    assert "could not be released cleanly" in text and "could not release the lifecycle lock" in text
    assert "agenttalk gateway status" in text and "agenttalk gateway stop" in text
    assert seen == ["released"] and commands.started
    assert not service.kill_switch_path(root).exists()         # not written back after the release


def test_a_lock_exit_error_does_not_create_a_stop_file_the_operator_never_had(tmp_path, monkeypatch) -> None:
    commands = FakeCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _lock_that_fails_on_exit(monkeypatch)

    with pytest.raises(service.GatewayConfigError, match="may be starting"):
        start_task(root, commands=commands, ledger=ledger, readiness_timeout_seconds=0)

    assert not service.kill_switch_path(root).exists()


def test_a_refused_start_a_denied_write_back_and_a_lock_exit_error_keep_the_not_protected_warning(
        tmp_path, monkeypatch, capsys) -> None:
    from agenttalk import cli
    commands = _RefusingStartCommands()
    root, ledger = _installed_for_start(tmp_path, commands, monkeypatch)
    _put_stop_file(root)
    flaky = _stop_file_path_class(refuse_write=True)
    monkeypatch.setattr(service, "kill_switch_path", lambda r: flaky(service.gateway_state_dir(r) / "gateway.kill"))
    _lock_that_fails_on_exit(monkeypatch)
    real_start = service.start_task
    monkeypatch.setattr(service, "start_task", lambda r: real_start(
        r, commands=commands, ledger=ledger, readiness_timeout_seconds=0))
    from agenttalk.store import Store
    Store(root).init(["lead"])
    capsys.readouterr()

    assert cli.main(["--root", str(root), "gateway", "start"]) == 2
    text = capsys.readouterr().err                              # what the operator sees
    assert "NOT protected by a stop file" in text and "agenttalk gateway stop" in text
    assert "disabled" in text and "denied" in text             # the start error and the write error
    assert "could not be released cleanly" in text and "could not release the lifecycle lock" in text
