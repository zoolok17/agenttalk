from __future__ import annotations

import contextlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli
from agenttalk import doctor
from agenttalk import powershell_host as psh
from agenttalk import supervisor as sup
from agenttalk import supervisor_lifecycle as lifecycle
from agenttalk.store import LockContention, Store


PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    return store


def _record(store: Store, *, task_name: str | None = "custom-task") -> dict:
    identity = psh.NativeFileIdentity(
        "win32-file-id-v1", PWSH, "aabbccdd", "01", 123, 456,
    )
    version = psh.PowerShellVersion(7, 6, 3)
    return {
        "schema": psh.SELECTION_SCHEMA,
        "project_id": store.project_id(),
        "path": PWSH,
        "source": "program_files",
        "version": version.to_dict(),
        "edition": "Core",
        "probed_at": "2026-07-15T12:00:00.000000Z",
        "identity": identity.to_dict(),
        "task_name": task_name,
        "selection_revision": 1,
        "selection_fingerprint": "a" * 64,
        "_version": version,
        "_identity": identity,
        "_warning": None,
        "_age_seconds": 1.0,
    }


def _query_output(tasks: list[dict]) -> str:
    payload = {"sentinel": "agenttalk-task-query-v1", "tasks": tasks}
    return doctor._TASK_QUERY_SENTINEL + json.dumps(payload) + "\n"


def _task(store: Store, *, name: str = "custom-task", execute: str = PWSH) -> dict:
    expected = sup.expected_task_action(store)
    return {
        "name": name,
        "path": "\\",
        "state": "Ready",
        "actions": [{
            "execute": execute,
            "arguments": expected["arguments"],
            "working_directory": expected["working_directory"],
        }],
    }


def test_doctor_queries_task_only_through_selected_host_and_treats_action_as_data(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = _store(tmp_path)
    record = _record(store)
    evil = r"C:\Users\operator\evil.exe"
    calls = []

    @contextlib.contextmanager
    def selected(_store):
        yield record

    monkeypatch.setattr(lifecycle, "selected_host_for_spawn", selected)

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, _query_output([_task(store, execute=evil)]), "")

    result = doctor._inspect_selected_task(store, record, runner=runner)
    assert result["status"] == "mismatch"
    assert "Execute" in result["detail"]
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[0] == PWSH
    assert evil not in argv
    assert kwargs["check"] is False
    assert "shell" not in kwargs


def test_doctor_reports_orphan_task_targeting_checkout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = _store(tmp_path)
    record = _record(store, task_name="new-task")

    @contextlib.contextmanager
    def selected(_store):
        yield record

    monkeypatch.setattr(lifecycle, "selected_host_for_spawn", selected)

    def runner(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv,
            0,
            _query_output([_task(store, name="old-task")]),
            "",
        )

    result = doctor._inspect_selected_task(store, record, runner=runner)
    assert result["status"] == "orphan"
    assert "old-task" in result["detail"]


def test_doctor_task_status_ok_missing_ambiguous_and_garbage(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = _store(tmp_path)
    record = _record(store)

    @contextlib.contextmanager
    def selected(_store):
        yield record

    monkeypatch.setattr(lifecycle, "selected_host_for_spawn", selected)

    def result(stdout: str, returncode: int = 0):
        return lambda argv, **kwargs: subprocess.CompletedProcess(argv, returncode, stdout, "")

    assert doctor._inspect_selected_task(
        store, record, runner=result(_query_output([_task(store)])),
    )["status"] == "ok"
    assert doctor._inspect_selected_task(
        store, record, runner=result(_query_output([])),
    )["status"] == "missing"
    assert doctor._inspect_selected_task(
        store, record, runner=result(_query_output([_task(store), _task(store)])),
    )["status"] == "ambiguous"
    assert doctor._inspect_selected_task(
        store, record, runner=result("garbage"),
    )["status"] == "unknown"
    assert doctor._inspect_selected_task(
        store, record, runner=result("", returncode=3),
    )["status"] == "unknown"


def test_doctor_host_warning_and_task_mismatch_are_durable_in_data(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = _store(tmp_path)
    record = _record(store)
    record["_version"] = psh.PowerShellVersion(7, 3, 0)
    record["version"] = record["_version"].to_dict()
    record["_warning"] = psh.host_warning("Core", record["_version"])
    (store.dir / psh.SELECTION_FILENAME).write_text("{}", encoding="utf-8")  # a selection is on file
    monkeypatch.setattr(lifecycle, "read_selected_host_locked", lambda store: record)
    monkeypatch.setattr(
        doctor,
        "_inspect_selected_task",
        lambda store, record: {"status": "mismatch", "detail": "Execute differs"},
    )
    monkeypatch.setattr(doctor.sys, "platform", "win32")

    check = doctor._check_powershell_host(store)
    assert check.status == "error"
    assert check.data["warning"] and "end-of-life" in check.data["warning"]
    assert check.data["task_status"] == "mismatch"
    assert "hangs" not in check.details
    assert "-Action stop" in check.fix
    assert "--refresh-scripts" in check.fix


def test_doctor_without_selection_reports_task_unknown(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store = _store(tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "win32")
    (store.dir / "supervisor.json").write_text("{}", encoding="utf-8")  # a supervisor was set up: the error stands
    monkeypatch.setattr(
        lifecycle,
        "read_selected_host_locked",
        lambda store: (_ for _ in ()).throw(lifecycle.SupervisorLifecycleError("absent")),
    )
    check = doctor._check_powershell_host(store)
    assert check.status == "error"
    assert check.data["task_status"] == "unknown"
    assert "select-pwsh" in check.fix


@pytest.mark.parametrize("command", ["doctor", "status", "status --json"])
@pytest.mark.parametrize("problem", ["missing", "config only", "loop only", "damaged", "invalid source", "busy"])
def test_powershell_hang_advice_requires_a_bad_choice(tmp_path, monkeypatch, capsys, command, problem):
    store = _store(tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "win32")
    monkeypatch.setattr(cli, "os", SimpleNamespace(**{**vars(cli.os), "name": "nt"}))
    monkeypatch.setattr(doctor, "_found_pwsh_fix", lambda: "")
    path = store.dir / psh.SELECTION_FILENAME
    if problem in ("loop only", "busy"):
        store.health_path("worker").write_text('{"cli":"codex","mode":"wrapper-loop"}', encoding="utf-8")
    elif problem == "config only":
        (store.dir / "supervisor.json").write_text("{}", encoding="utf-8")
    elif problem == "missing":
        (store.dir / "supervisor.ps1").touch()
    elif problem == "invalid source":
        record = {k: v for k, v in _record(store).items() if not k.startswith("_")}
        record["source"] = []
        path.write_text(json.dumps(record), encoding="utf-8")
    else:
        path.write_text("{", encoding="utf-8")
    if problem == "busy":

        def busy(self, *, timeout=10.0):
            assert timeout == (10.0 if command == "doctor" else 1.0)
            raise LockContention("busy")

        monkeypatch.setattr(Store, "_powershell_selection_lock", busy)

    if command == "doctor":
        check = doctor._check_powershell_host(store)
        text = f"{check.details} {check.fix}"
    else:
        assert cli.cmd_status(SimpleNamespace(root=tmp_path, json=command == "status --json")) == 0
        text = capsys.readouterr().out
        if command == "status --json":
            text = json.loads(text)["powershell_host"]["warning"]
    if problem == "busy":
        assert "busy" in text and "hangs" not in text and "--select-pwsh" not in text
        if command != "doctor":
            assert "The PowerShell selection lock was busy. Run agenttalk status again." in text
    else:
        assert "A Codex agent that hangs is not stopped automatically because " in text
        if problem in ("missing", "loop only", "config only"):
            assert "because no PowerShell host is selected" in text
        assert "agenttalk supervise --select-pwsh" in text
