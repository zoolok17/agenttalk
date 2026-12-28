from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agenttalk import cli, lifecycle_lock, supervisor, wrapper_runtime
from agenttalk.store import Store
from process_test_helpers import ask_wait_report


STUB_CLI = Path(__file__).parent / "support" / "stub_cli.py"
WINDOWS_FILETIME_IDENTITY_ONLY = pytest.mark.skipif(
    sys.platform != "win32",
    reason="win32-filetime-v1 exact process identity is Windows-only",
)


def _powershell_hosts() -> tuple[str | None, ...]:
    candidates = [
        shutil.which("pwsh"),
        shutil.which("powershell"),
        str(
            Path(os.environ.get("SystemRoot", r"C:\Windows"))
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        ),
    ]
    hosts: list[str] = []
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and candidate.casefold() not in {
            host.casefold() for host in hosts
        }:
            hosts.append(candidate)
    return tuple(hosts) or (None,)


def _direct_python_executable() -> str:
    # A copied Windows venv may expose a redirector whose CreateProcess PID is
    # not the interpreter PID. The seam's identity contract needs the owner.
    return getattr(sys, "_base_executable", None) or sys.executable


def _ps_literal(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _region(text: str, name: str) -> str:
    start_marker = f"# region {name}"
    end_marker = f"# endregion {name}"
    start = text.index(start_marker)
    end = text.index(end_marker, start) + len(end_marker)
    return text[start:end]


def _generated_executor(tmp_path: Path) -> tuple[Store, str]:
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_operator_facing("lead")
    assert cli.main(["--root", str(tmp_path), "supervise", "--init"]) == 0
    return store, (store.dir / "supervisor.ps1").read_text(encoding="utf-8-sig")


def _runtime_env() -> dict[str, str]:
    env = os.environ.copy()
    source = str(Path(__file__).resolve().parents[1] / "src")
    inherited = env.get("PYTHONPATH")
    env["PYTHONPATH"] = source if not inherited else source + os.pathsep + inherited
    env["AGENTTALK_PYTHON"] = _direct_python_executable()
    return env


def _wait_until(predicate, *, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except (OSError, json.JSONDecodeError):
            pass
        time.sleep(0.05)
    pytest.fail("timed out waiting for subprocess evidence")


def _wrapper_exit_message(
    pid: int, stdout_path: Path, stderr_path: Path, *, reason: str = "exited before becoming ready"
) -> str:
    parts = [f"wrapper {pid} {reason}"]
    for label, path in (("stderr", stderr_path), ("stdout", stdout_path)):
        try:
            output = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            output = f"<could not read {path}: {exc}>"
        parts.append(f"{label} ({path}):\n{output}")
    return "\n".join(parts)


def _wrapper_ready(
    store: Store,
    target_pid: int,
    target_identity: lifecycle_lock.ProcessIdentity,
    stdout_path: Path,
    stderr_path: Path,
) -> bool:
    status, identity = lifecycle_lock.process_observation(target_pid)
    if status == "dead" or (status == "alive" and identity != target_identity):
        pytest.fail(_wrapper_exit_message(target_pid, stdout_path, stderr_path))
    waiting = store.read_waiting("worker")
    runtime = wrapper_runtime.read_runtime(store.state_dir, "worker")
    return bool(
        waiting
        and waiting.get("pid") == target_pid
        and store.read_heartbeat("worker") is not None
        and runtime.get("status") == wrapper_runtime.STATUS_VALID
        and runtime["record"].get("phase") == wrapper_runtime.PHASE_IDLE
        and runtime["record"].get("wrapper_pid") == target_pid
    )


@pytest.mark.parametrize(
    "status,observed_value,gone",
    [("dead", None, True), ("alive", "original", False), ("alive", "replacement", True), ("unknown", None, False)],
    ids=["dead", "alive-same", "alive-other", "unknown"],
)
def test_wrapper_readiness_observation(tmp_path, monkeypatch, status, observed_value, gone):
    pid = 123
    expected = lifecycle_lock.ProcessIdentity("test", "original")
    observed = lifecycle_lock.ProcessIdentity("test", observed_value) if observed_value else None

    def observation(target):
        assert target == pid
        return status, observed

    monkeypatch.setattr(lifecycle_lock, "process_observation", observation)
    store = Store(tmp_path)
    monkeypatch.setattr(store, "read_waiting", lambda _: {"pid": pid})
    monkeypatch.setattr(store, "read_heartbeat", lambda _: {})
    monkeypatch.setattr(
        wrapper_runtime,
        "read_runtime",
        lambda *_: {
            "status": wrapper_runtime.STATUS_VALID,
            "record": {"phase": wrapper_runtime.PHASE_IDLE, "wrapper_pid": pid},
        },
    )
    stdout, stderr = tmp_path / "stdout.log", tmp_path / "stderr.log"
    stdout.write_text("wrapper startup output", encoding="utf-8")
    stderr.write_text("wrapper startup error", encoding="utf-8")

    if gone:
        with pytest.raises(pytest.fail.Exception, match="exited before becoming ready") as failure:
            _wrapper_ready(store, pid, expected, stdout, stderr)
        assert "wrapper startup error" in str(failure.value)
        assert "wrapper startup output" in str(failure.value)
    else:
        assert _wrapper_ready(store, pid, expected, stdout, stderr) is True


def _wait_identity_gone(pid: int, *, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if lifecycle_lock.process_identity(pid) is None:
            return True
        time.sleep(0.05)
    return lifecycle_lock.process_identity(pid) is None


def _wrapper_state(pid: int, identity: lifecycle_lock.ProcessIdentity) -> str:
    """ "ended" only on positive evidence: the number is confirmed dead, or a live process with a positively observed
    different identity now holds it. The same identity is "alive"; a process that could not be inspected is "unknown",
    which keeps it in the wait and is reported, never taken for gone (`process_identity` would say None for both)."""
    status, seen = lifecycle_lock.process_observation(pid)
    if status == "dead":
        return "ended"
    if status == "alive" and seen is not None:
        return "alive" if seen == identity else "ended"
    return "unknown"


def _wait_for_wrapper_to_leave(
    pid: int | None,
    identity: lifecycle_lock.ProcessIdentity | None,
    problems: list[str] | None = None,
) -> None:
    """The wrapper is known to the test only by its number and identity, so it is never stopped (#859): it is asked to
    leave with the release message, and this waits until no process with that number and that identity is left, and
    reports one that has not left. A number now held by another process (another identity) is not the wrapper. The
    wrapper has no lifetime cap of its own (it is the real product), so the report says what is true for it."""
    if not pid or identity is None:
        assert not problems, "; ".join(problems or [])
        return
    ask_wait_report(
        [pid],
        None,
        problems=problems or (),
        look=lambda number: _wrapper_state(number, identity),
        what="(the wrapper the test launched)",
        then="it stays until it handles its release message",
    )


_RECORDED = lifecycle_lock.ProcessIdentity("test-scheme", "the-recorded-wrapper")


@pytest.mark.parametrize(
    ("observed", "gone"),
    [
        (("dead", None), True),  # confirmed dead
        (("alive", lifecycle_lock.ProcessIdentity("test-scheme", "another-process")), True),  # the number is reused
        (("alive", _RECORDED), False),  # still the wrapper
        (("unknown", None), False),  # could not be inspected: never taken for gone
    ],
    ids=["dead", "different", "same", "unknown"],
)
def test_the_wrapper_counts_as_gone_only_on_positive_evidence(monkeypatch, observed, gone) -> None:
    # The maintainers' reader: process_identity says None both for a dead process and for one it could not inspect,
    # so an uninspectable live wrapper was taken for gone. Only "dead" or a positively observed different identity is.
    import types

    import process_test_helpers as helpers

    ticks = iter(range(100_000))
    fast = types.SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda seconds: None)

    def fast_wait(*args, **kwargs):
        return helpers.ask_wait_report(*args, clock=fast, **kwargs)

    monkeypatch.setattr(sys.modules[__name__], "ask_wait_report", fast_wait)
    monkeypatch.setattr(lifecycle_lock, "process_observation", lambda pid: observed)
    if gone:
        _wait_for_wrapper_to_leave(4242, _RECORDED)
    else:
        with pytest.raises(AssertionError, match="4242.*has not left.*it stays until it handles its release message"):
            _wait_for_wrapper_to_leave(4242, _RECORDED)


def _release_worker(store: Store) -> None:
    store.send(
        sender="lead",
        recipient="worker",
        kind="release",
        body="increment-1 spawn-seam test complete",
        meta={
            "release_authority": "human",
            "operator_decision": "true",
            "authority_reason": "targeted spawn-seam cleanup",
        },
    )


def _assert_spawn_door_regression_tripwire(text: str) -> None:
    """Catch common direct spawn-door regressions; this is not a sound sandbox.

    The lexical tripwire catches Start-WrapperProcess calls with any argument
    spelling outside the seam, plus direct Start-Process or .NET Process.Start
    spellings outside the approved launcher. It does not catch the PowerShell
    call operator, Invoke-Expression, aliases, or string-obscured invocations.
    Task #199 owns the sound PowerShell AST guard.
    """
    launcher = _region(text, "wrapper-process-launcher")
    seam = _region(text, "supervisor-spawn-step")
    outside = text.replace(launcher, "", 1).replace(seam, "", 1)
    regular = text[
        text.index("function Launch($name") : text.index("function Launch-Spec")
    ]
    ephemeral = text[
        text.index("function Launch-Spec") : text.index("# Console action log")
    ]

    def direct_calls(source: str, command: str) -> list[str]:
        return re.findall(
            rf"(?im)^\s*(?:\$[\w:]+\s*=\s*)?{re.escape(command)}\b",
            source,
        )

    assert len(re.findall(r"(?im)^\s*function\s+Start-WrapperProcess\b", launcher)) == 1
    assert len(direct_calls(seam, "Start-WrapperProcess")) == 1
    assert not direct_calls(outside, "Start-WrapperProcess")
    assert len(re.findall(r"(?im)^\s*function\s+Invoke-SupervisorSpawnStep\b", seam)) == 1
    assert len(direct_calls(text, "Invoke-SupervisorSpawnStep")) == 2
    assert len(direct_calls(regular, "Invoke-SupervisorSpawnStep")) == 1
    assert len(direct_calls(ephemeral, "Invoke-SupervisorSpawnStep")) == 1

    outside_launcher = text.replace(launcher, "", 1)
    assert not direct_calls(outside_launcher, "Start-Process")
    assert not re.search(
        r"(?im)^\s*(?:\$[\w:]+\s*=\s*)?"
        r"\[(?:System\.)?Diagnostics\.Process\]\s*::\s*Start\s*\(",
        outside_launcher,
    )


def test_generated_supervisor_spawn_door_regression_tripwire_is_clear() -> None:
    _assert_spawn_door_regression_tripwire(supervisor.PS_TEMPLATE)


@pytest.mark.parametrize(
    "escaped_spawn",
    [
        "Start-WrapperProcess -startArgs $startArgs",
        "Start-Process @startArgs",
        "[System.Diagnostics.Process]::Start('candidate.exe')",
    ],
    ids=[
        "named-launcher-call",
        "direct-start-process",
        "dotnet-process-start",
    ],
)
def test_spawn_door_tripwire_rejects_common_direct_escape(
    escaped_spawn: str,
) -> None:
    anchor = '$launch = Invoke-SupervisorSpawnStep $startArgs ("regular:{0}" -f $name)'
    mutated = supervisor.PS_TEMPLATE.replace(
        anchor,
        f"{escaped_spawn}\n    {anchor}",
        1,
    )

    with pytest.raises(AssertionError):
        _assert_spawn_door_regression_tripwire(mutated)


def test_spawn_door_tripwire_allows_unrelated_start_method() -> None:
    anchor = '$launch = Invoke-SupervisorSpawnStep $startArgs ("regular:{0}" -f $name)'
    mutated = supervisor.PS_TEMPLATE.replace(
        anchor,
        f"$timer.Start()\n    {anchor}",
        1,
    )

    _assert_spawn_door_regression_tripwire(mutated)


@pytest.mark.xfail(
    strict=True,
    reason="task #199: lexical tripwire cannot soundly parse PowerShell invocation",
)
@pytest.mark.parametrize(
    "known_gap",
    [
        "& $startArgs.FilePath",
        "$m='#'; Start-Process @startArgs",
    ],
    ids=["call-operator", "quoted-hash"],
)
def test_spawn_door_tripwire_known_unsound_invocations(
    known_gap: str,
) -> None:
    anchor = '$launch = Invoke-SupervisorSpawnStep $startArgs ("regular:{0}" -f $name)'
    mutated = supervisor.PS_TEMPLATE.replace(
        anchor,
        f"{known_gap}\n    {anchor}",
        1,
    )

    with pytest.raises(AssertionError):
        _assert_spawn_door_regression_tripwire(mutated)


def test_exact_launcher_samples_filetime_from_original_handle_before_close() -> None:
    text = supervisor.PS_TEMPLATE
    launcher = _region(text, "wrapper-log-helpers")
    created = launcher.index("processCreated = true;")
    observed = launcher.index("GetProcessTimes(processInfo.hProcess", created)
    resumed = launcher.index("ResumeThread(processInfo.hThread)", observed)
    closed = launcher.index("CloseHandle(processInfo.hProcess)", resumed)

    assert created < observed < resumed < closed
    assert "CreationFiletime" in launcher
    assert 'scheme = "win32-filetime-v1"' not in launcher


@pytest.mark.parametrize(
    "shell",
    _powershell_hosts(),
    ids=lambda value: Path(value).stem if value else "unavailable",
)
def test_spawn_seam_refuses_invalid_precreate_input_with_closed_result(
    tmp_path: Path,
    shell: str | None,
) -> None:
    if shell is None:
        pytest.skip("Windows PowerShell hosts are unavailable")
    _, text = _generated_executor(tmp_path)
    output = tmp_path / "spawn-refused.json"
    harness = tmp_path / "spawn-refused.ps1"
    harness.write_text(
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                "$WrapperLogEnvKeys = @()",
                _region(text, "exec-helpers"),
                _region(text, "wrapper-log-helpers"),
                _region(text, "supervisor-spawn-step"),
                "$result = Invoke-SupervisorSpawnStep @{} 'test-invalid'",
                "$result | Select-Object schema,schema_version,outcome,"
                "reason_code,remedy,cleanup_status,pid,process_identity,"
                "redirected | ConvertTo-Json -Depth 5 | "
                f"Set-Content {_ps_literal(output)} -Encoding utf8",
            ]
        ),
        encoding="utf-8-sig",
    )

    result = subprocess.run(
        [shell, "-NoProfile", "-File", str(harness)],
        capture_output=True,
        text=True,
        timeout=120,
        env=_runtime_env(),
    )

    assert result.returncode == 0, f"{result.stdout}{result.stderr}"
    payload = json.loads(output.read_text(encoding="utf-8-sig"))
    assert payload == {
        "schema": "agenttalk-supervisor-spawn-step",
        "schema_version": 1,
        "outcome": "refused",
        "reason_code": "spawn_args_invalid",
        "remedy": "regenerate the supervisor script and retry the launch",
        "cleanup_status": "not_started",
        "pid": None,
        "process_identity": None,
        "redirected": False,
    }


@pytest.mark.parametrize(
    "shell",
    _powershell_hosts(),
    ids=lambda value: Path(value).stem if value else "unavailable",
)
@pytest.mark.parametrize(
    ("failure_mode", "reason_code", "compatibility_disposition"),
    [
        ("no-pid", "spawn_pid_unavailable", "no_pid"),
        ("exception", "spawn_step_exception", "rethrow"),
    ],
)
def test_spawn_seam_reports_unknown_without_a_null_result(
    tmp_path: Path,
    shell: str | None,
    failure_mode: str,
    reason_code: str,
    compatibility_disposition: str,
) -> None:
    if shell is None:
        pytest.skip("Windows PowerShell hosts are unavailable")
    output = tmp_path / f"spawn-unknown-{failure_mode}.json"
    harness = tmp_path / f"spawn-unknown-{failure_mode}.ps1"
    fake = (
        "function Start-WrapperProcess([hashtable]$startArgs) { "
        "throw 'injected launch-boundary failure' }"
        if failure_mode == "exception"
        else "function Start-WrapperProcess([hashtable]$startArgs) { "
        "return [pscustomobject]@{ Process = $null; "
        "CreationFiletime = $null; Redirected = $false } }"
    )
    harness.write_text(
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                fake,
                _region(supervisor.PS_TEMPLATE, "supervisor-spawn-step"),
                "$result = Invoke-SupervisorSpawnStep "
                "@{ FilePath = 'candidate.exe' } 'test-unknown'",
                "$result | Select-Object schema,schema_version,outcome,"
                "reason_code,remedy,cleanup_status,pid,process_identity,"
                "redirected,_compatibility_disposition | ConvertTo-Json "
                f"-Depth 5 | Set-Content {_ps_literal(output)} -Encoding utf8",
            ]
        ),
        encoding="utf-8-sig",
    )

    result = subprocess.run(
        [shell, "-NoProfile", "-File", str(harness)],
        capture_output=True,
        text=True,
        timeout=120,
        env=_runtime_env(),
    )

    assert result.returncode == 0, f"{result.stdout}{result.stderr}"
    payload = json.loads(output.read_text(encoding="utf-8-sig"))
    assert payload["schema"] == "agenttalk-supervisor-spawn-step"
    assert payload["schema_version"] == 1
    assert payload["outcome"] == "unknown"
    assert payload["reason_code"] == reason_code
    assert payload["remedy"]
    assert payload["cleanup_status"] == "unknown"
    assert payload["pid"] is None
    assert payload["process_identity"] is None
    assert payload["_compatibility_disposition"] == compatibility_disposition


@pytest.mark.subprocess
@WINDOWS_FILETIME_IDENTITY_ONLY
@pytest.mark.parametrize(
    "shell",
    _powershell_hosts(),
    ids=lambda value: Path(value).stem if value else "unavailable",
)
def test_spawn_seam_start_process_path_records_exact_identity(
    tmp_path: Path,
    shell: str | None,
) -> None:
    if shell is None:
        pytest.fail(
            "a Windows PowerShell host is required for the "
            "win32-filetime-v1 exact-identity test"
        )
    _, text = _generated_executor(tmp_path)
    direct_python = _direct_python_executable()
    child_record = tmp_path / "start-process-child.json"
    result_path = tmp_path / "start-process-result.json"
    child = tmp_path / "start-process-child.py"
    child.write_text(
        "\n".join(
            [
                "import json, os, sys, time",
                "from pathlib import Path",
                "from agenttalk import lifecycle_lock",
                "identity = lifecycle_lock.process_identity(os.getpid())",
                "assert identity is not None",
                "Path(sys.argv[1]).write_text(json.dumps({",
                "    'pid': os.getpid(),",
                "    'process_identity': {",
                "        'scheme': identity.scheme, 'value': identity.value},",
                "}), encoding='utf-8')",
                "time.sleep(0.5)",
                "",
            ]
        ),
        encoding="utf-8",
    )
    argument_line = subprocess.list2cmdline(
        ["-X", "utf8", str(child), str(child_record)]
    )
    harness = tmp_path / "start-process-identity.ps1"
    harness.write_text(
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                "$WrapperLogEnvKeys = @()",
                _region(text, "exec-helpers"),
                _region(text, "wrapper-log-helpers"),
                _region(text, "supervisor-spawn-step"),
                "$startArgs = @{",
                f"  FilePath = {_ps_literal(direct_python)}",
                f"  ArgumentList = {_ps_literal(argument_line)}",
                f"  WorkingDirectory = {_ps_literal(tmp_path)}",
                "  WindowStyle = 'Hidden'",
                "  PassThru = $true",
                "}",
                "$result = Invoke-SupervisorSpawnStep "
                "$startArgs 'test-start-process'",
                "$result | Select-Object schema,schema_version,outcome,"
                "reason_code,remedy,cleanup_status,pid,process_identity,"
                "redirected | ConvertTo-Json -Depth 5 | "
                f"Set-Content {_ps_literal(result_path)} -Encoding utf8",
            ]
        ),
        encoding="utf-8-sig",
    )

    result = subprocess.run(
        [shell, "-NoProfile", "-File", str(harness)],
        capture_output=True,
        text=True,
        timeout=120,
        env=_runtime_env(),
        cwd=str(tmp_path),
    )

    assert result.returncode == 0, f"{result.stdout}{result.stderr}"
    _wait_until(child_record.exists, timeout=120)
    child_payload = json.loads(child_record.read_text(encoding="utf-8"))
    payload = json.loads(result_path.read_text(encoding="utf-8-sig"))
    assert payload["outcome"] == "spawned", payload
    assert payload["pid"] == child_payload["pid"]
    assert payload["process_identity"] == child_payload["process_identity"]
    assert payload["redirected"] is False
    assert _wait_identity_gone(int(payload["pid"]), timeout=120)


@pytest.mark.subprocess
@WINDOWS_FILETIME_IDENTITY_ONLY
@pytest.mark.parametrize(
    "shell",
    _powershell_hosts(),
    ids=lambda value: Path(value).stem if value else "unavailable",
)
def test_spawn_seam_real_wrapper_reaches_readiness_with_one_exact_identity(
    tmp_path: Path,
    shell: str | None,
) -> None:
    if shell is None:
        pytest.fail(
            "a Windows PowerShell host is required for the "
            "win32-filetime-v1 exact-identity test"
        )
    store, text = _generated_executor(tmp_path)
    direct_python = _direct_python_executable()
    journal = tmp_path / "spawn-journal.txt"
    result_path = tmp_path / "spawn-result.json"
    bootstrap = tmp_path / "wrapper-bootstrap.py"
    bootstrap.write_text(
        "\n".join(
            [
                "import os",
                "from pathlib import Path",
                "from agenttalk.cli import console_main",
                "with Path(os.environ['AGENTTALK_TEST_SPAWN_JOURNAL']).open('a', encoding='utf-8') as stream:",
                "    stream.write(f'{os.getpid()}\\n')",
                "raise SystemExit(console_main())",
                "",
            ]
        ),
        encoding="utf-8",
    )
    wrapper_argv = [
        "-X",
        "utf8",
        str(bootstrap),
        "--root",
        str(tmp_path),
        "wrap",
        "--for",
        "worker",
        "--cli",
        "claude",
        "--loop",
        "--",
        direct_python,
        str(STUB_CLI),
    ]
    stdout_path = tmp_path / "wrapper-stdout.log"
    stderr_path = tmp_path / "wrapper-stderr.log"
    harness = tmp_path / "spawn-real-wrapper.ps1"
    harness.write_text(
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                "$WrapperLogEnvKeys = @(",
                "  'AGENTTALK_WRAPPER_STDOUT_LOG',",
                "  'AGENTTALK_WRAPPER_STDERR_LOG',",
                "  'AGENTTALK_WRAPPER_LOG_MAX_BYTES',",
                "  'AGENTTALK_WRAPPER_LOG_SEGMENTS',",
                "  'AGENTTALK_WRAPPER_LOG_NONCE')",
                _region(text, "exec-helpers"),
                _region(text, "wrapper-log-helpers"),
                _region(text, "supervisor-spawn-step"),
                "$startArgs = @{",
                f"  FilePath = {_ps_literal(direct_python)}",
                f"  ArgumentList = {_ps_literal(subprocess.list2cmdline(wrapper_argv))}",
                f"  WorkingDirectory = {_ps_literal(tmp_path)}",
                "  WindowStyle = 'Hidden'",
                "  PassThru = $true",
                f"  RedirectStandardOutput = {_ps_literal(stdout_path)}",
                f"  RedirectStandardError = {_ps_literal(stderr_path)}",
                "}",
                "$result = Invoke-SupervisorSpawnStep $startArgs 'test-real-wrapper'",
                "$result | Select-Object schema,schema_version,outcome,"
                "reason_code,remedy,cleanup_status,pid,process_identity,"
                "redirected | ConvertTo-Json -Depth 5 | "
                f"Set-Content {_ps_literal(result_path)} -Encoding utf8",
            ]
        ),
        encoding="utf-8-sig",
    )

    guard_release = tmp_path / "guard.release"
    guard_ready = tmp_path / "guard.ready"
    guard_code = (
        "import os,time; from pathlib import Path; "
        f"Path({str(guard_ready)!r}).write_text(str(os.getpid()), encoding='utf-8'); "
        f"release=Path({str(guard_release)!r}); "
        "\nwhile not release.exists(): time.sleep(0.02)"
    )
    env = _runtime_env()
    env["AGENTTALK_TEST_SPAWN_JOURNAL"] = str(journal)
    guard = subprocess.Popen(
        [direct_python, "-X", "utf8", "-c", guard_code],
        env=env,
        cwd=str(tmp_path),
    )
    target_pid: int | None = None
    target_identity: lifecycle_lock.ProcessIdentity | None = None
    guard_identity: lifecycle_lock.ProcessIdentity | None = None
    released = False
    try:
        _wait_until(guard_ready.exists)
        guard_identity = lifecycle_lock.process_identity(guard.pid)
        assert guard_identity is not None

        launched = subprocess.run(
            [shell, "-NoProfile", "-File", str(harness)],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            cwd=str(tmp_path),
        )
        assert launched.returncode == 0, f"{launched.stdout}{launched.stderr}"
        payload = json.loads(result_path.read_text(encoding="utf-8-sig"))
        assert payload["outcome"] == "spawned", payload
        assert payload["reason_code"] is None
        assert payload["remedy"] is None
        assert payload["cleanup_status"] == "not_needed"
        target_pid = int(payload["pid"])
        target_identity = lifecycle_lock.process_identity(target_pid)
        assert target_identity is not None, _wrapper_exit_message(
            target_pid, stdout_path, stderr_path, reason="identity could not be observed before readiness"
        )
        assert payload["process_identity"] == {
            "scheme": target_identity.scheme,
            "value": target_identity.value,
        }

        def _ready() -> bool:
            return _wrapper_ready(store, target_pid, target_identity, stdout_path, stderr_path)

        _wait_until(_ready, timeout=120)
        rows = [line for line in journal.read_text(encoding="utf-8").splitlines() if line]
        assert rows == [str(target_pid)]
        assert lifecycle_lock.process_identity(guard.pid) == guard_identity

        _release_worker(store)
        released = True
        assert _wait_identity_gone(target_pid, timeout=120)
        assert lifecycle_lock.process_identity(guard.pid) == guard_identity
    finally:
        problems: list[str] = []
        if target_pid and target_identity is not None and not released:
            try:  # ask the wrapper to leave, as the test does once its checks are done
                _release_worker(store)
            except Exception as exc:  # noqa: BLE001 - recorded, so the rest of the clean-up still runs
                problems.append(f"the release message could not be sent ({exc!r})")
        try:
            _wait_for_wrapper_to_leave(target_pid, target_identity, problems)
        finally:
            guard_release.write_text("release", encoding="utf-8")
            try:
                guard.wait(timeout=10)
            except subprocess.TimeoutExpired:
                if lifecycle_lock.process_identity(guard.pid) == guard_identity:
                    guard.terminate()  # the test's own process object
                guard.wait(timeout=10)
