from __future__ import annotations

import copy
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import venv
from ctypes import wintypes
from pathlib import Path

import pytest

from agenttalk import powershell_host as psh


PWSH = (
    r"C:\Program Files\PowerShell\7\pwsh.exe"
    if sys.platform == "win32"
    else "/opt/microsoft/powershell/7/pwsh.exe"
)
IDENTITY_SCHEME = "win32-file-id-v1" if sys.platform == "win32" else "stat-v1"
WINDOWS_ONLY = pytest.mark.skipif(
    sys.platform != "win32",
    reason="PowerShell host is Windows-only",
)


def _identity(path: str = PWSH, *, file_id: str = "01"):
    return psh.NativeFileIdentity(
        scheme=IDENTITY_SCHEME,
        final_path=path,
        volume_serial="aabbccdd",
        file_id=file_id,
        size=123,
        last_write=456,
    )


def _result(
    version: psh.PowerShellVersion | None = None,
    *,
    path: str = PWSH,
    source: str = "program_files",
    edition: str = "Core",
    file_id: str = "01",
) -> psh.ProbeResult:
    version = version or psh.PowerShellVersion(7, 6, 3)
    return psh.ProbeResult(path, source, edition, version, _identity(path, file_id=file_id))


@pytest.mark.parametrize(
    ("edition", "version", "accepted", "warning"),
    [
        ("Core", psh.PowerShellVersion(7, 0, 0), True, "end-of-life"),
        ("Core", psh.PowerShellVersion(7, 3, 9), True, "end-of-life"),
        ("Core", psh.PowerShellVersion(7, 4, 0), True, None),
        ("Core", psh.PowerShellVersion(7, 3, 0, "rc.1"), True, "prerelease"),
        ("Core", psh.PowerShellVersion(7, 4, 0, "preview.1"), True, "prerelease"),
        ("Core", psh.PowerShellVersion(8, 0, 0, "rc.1"), True, "prerelease"),
        ("Core", psh.PowerShellVersion(8, 0, 0), True, None),
        ("Core", psh.PowerShellVersion(6, 2, 0), False, None),
        ("Desktop", psh.PowerShellVersion(5, 1, 0), False, None),
    ],
)
def test_policy_table(edition, version, accepted, warning) -> None:
    assert psh.hard_gate_accepts(edition, version) is accepted
    text = psh.host_warning(edition, version)
    assert (warning is None and text is None) or warning in text


def test_generated_guard_is_core_seven_with_param_left_to_renderer() -> None:
    assert psh.generated_preamble() == (
        "#requires -Version 7\n#requires -PSEdition Core\n"
    )
    guard = psh.generated_runtime_guard()
    assert "$PSEdition -ne 'Core'" in guard
    assert "$AgenttalkVersion.Major -lt 7" in guard
    assert "7.4+ stable is recommended" in guard


def test_probe_argv_is_profile_free_and_structured() -> None:
    argv = psh.probe_argv(r"C:\PowerShell\pwsh.exe")
    assert argv[:5] == [
        r"C:\PowerShell\pwsh.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command"
    ]
    assert "PreReleaseLabel" in argv[-1]
    assert "ConvertTo-Json -Compress" in argv[-1]
    assert psh.PROBE_SENTINEL in argv[-1]


def test_probe_parses_only_one_sentinel_and_checks_identity() -> None:
    ident = _identity()
    calls = []

    def identity_reader(path):
        calls.append(str(path))
        return ident

    payload = {
        "sentinel": "agenttalk-pwsh-probe-v1",
        "edition": "Core",
        "major": 7,
        "minor": 10,
        "patch": 2,
        "pre_release": "rc.1",
    }

    def runner(path, *, timeout):
        assert path == ident.final_path
        assert timeout == psh.PROBE_TIMEOUT_SECONDS
        return subprocess.CompletedProcess(
            [], 0, "profile noise\n" + psh.PROBE_SENTINEL + json.dumps(payload) + "\n", ""
        )

    result = psh.probe_candidate(
        ident.final_path, source="explicit", runner=runner, identity_reader=identity_reader
    )
    assert result.version == psh.PowerShellVersion(7, 10, 2, "rc.1")
    assert calls == [ident.final_path, ident.final_path]


@pytest.mark.parametrize(
    "stdout",
    [
        "garbage",
        psh.PROBE_SENTINEL + "{}",
        psh.PROBE_SENTINEL + "{}\n" + psh.PROBE_SENTINEL + "{}",
    ],
)
def test_probe_rejects_missing_wrong_or_duplicate_sentinel(stdout: str) -> None:
    def runner(path, *, timeout):
        return subprocess.CompletedProcess([], 0, stdout, "")

    with pytest.raises(psh.PowerShellHostError):
        psh.probe_candidate(
            _identity().final_path,
            source="explicit",
            runner=runner,
            identity_reader=lambda path: _identity(),
        )


def test_explicit_candidate_failure_is_terminal_even_with_program_files() -> None:
    calls: list[tuple[str, str]] = []

    def probe(path, *, source):
        calls.append((path, source))
        raise psh.PowerShellHostError("wrong edition")

    resolved = psh.resolve_candidate(
        explicit_path=r"D:\portable\pwsh.exe",
        program_files_roots=(r"C:\Program Files",),
        probe=probe,
    )
    assert resolved.result is None
    assert calls == [(r"D:\portable\pwsh.exe", "explicit")]


def test_current_candidate_failure_is_terminal_even_with_program_files() -> None:
    calls: list[tuple[str, str]] = []

    def probe(path, *, source):
        calls.append((path, source))
        raise psh.PowerShellHostError("identity race")

    resolved = psh.resolve_candidate(
        current_path=r"D:\current\pwsh.exe",
        program_files_roots=(r"C:\Program Files",),
        probe=probe,
    )
    assert resolved.result is None
    assert calls == [(r"D:\current\pwsh.exe", "current_host")]


@WINDOWS_ONLY
def test_automatic_candidates_continue_in_native_order() -> None:
    calls = []

    def probe(path, *, source):
        calls.append(path)
        if len(calls) == 1:
            raise psh.PowerShellHostError("missing")
        return _result(path=path, source=source)

    resolved = psh.resolve_candidate(
        program_files_roots=(r"C:\Native", r"D:\Arm", r"D:\Arm", r"C:\x86"),
        probe=probe,
    )
    assert resolved.result is not None
    assert calls == [
        r"C:\Native\PowerShell\7\pwsh.exe",
        r"D:\Arm\PowerShell\7\pwsh.exe",
    ]


@WINDOWS_ONLY
def test_automatic_candidate_cannot_redirect_outside_program_files() -> None:
    calls: list[str] = []

    def probe(path, *, source):
        calls.append(path)
        if len(calls) == 1:
            return _result(path=r"D:\Portable\pwsh.exe", source=source)
        return _result(path=path, source=source)

    resolved = psh.resolve_candidate(
        program_files_roots=(r"C:\Native", r"D:\Program Files"),
        probe=probe,
    )
    assert resolved.result is not None
    assert resolved.result.path == r"D:\Program Files\PowerShell\7\pwsh.exe"
    assert resolved.attempts[0].accepted is False
    assert "outside" in resolved.attempts[0].reason


def test_automatic_discovery_never_trusts_environment_program_files_root(
    tmp_path: Path,
) -> None:
    injected_root = tmp_path / "OwnedRoot"
    calls: list[str] = []

    def probe(path, *, source):
        calls.append(path)
        raise psh.PowerShellHostError("missing")

    psh.resolve_candidate(
        environ={"ProgramW6432": str(injected_root)},
        program_files_roots=(),
        probe=probe,
    )

    injected_key = psh.normalized_path_key(injected_root)
    assert all(not psh.normalized_path_key(path).startswith(injected_key) for path in calls)
    assert calls == []


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("pwsh.exe", "absolute"),
        (r".\pwsh.exe", "absolute"),
    ],
)
def test_candidate_path_rejects_relative_shapes_before_identity(
    path: str,
    reason: str,
) -> None:
    with pytest.raises(psh.PowerShellHostError, match=reason):
        psh.validate_candidate_path(path)


@WINDOWS_ONLY
@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (r"\\server\share\pwsh.exe", "UNC"),
        (r"C:\Tools\pwsh.cmd", ".exe"),
        (r"C:\Users\me\AppData\Local\Microsoft\WindowsApps\pwsh.exe", "WindowsApps"),
    ],
)
def test_candidate_path_rejects_windows_shapes_before_identity(
    path: str,
    reason: str,
) -> None:
    with pytest.raises(psh.PowerShellHostError, match=reason):
        psh.validate_candidate_path(path)


@WINDOWS_ONLY
def test_candidate_path_rejects_mapped_drive_before_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(psh, "_windows_drive_type", lambda path: 4)  # DRIVE_REMOTE
    with pytest.raises(psh.PowerShellHostError, match="fixed local drive"):
        psh.validate_candidate_path(r"Z:\PowerShell\pwsh.exe")


def test_selection_fingerprint_revision_and_a_to_b_to_a() -> None:
    a1 = psh.make_selection_record(_result(), project_id="project", now=1000.0)
    a_refresh = psh.make_selection_record(
        _result(), project_id="project", previous=a1, now=2000.0
    )
    b = psh.make_selection_record(
        _result(path=r"D:\PowerShell\pwsh.exe", source="explicit", file_id="02"),
        project_id="project",
        previous=a_refresh,
        now=3000.0,
    )
    a2 = psh.make_selection_record(
        _result(), project_id="project", previous=b, now=4000.0
    )
    assert a1["selection_revision"] == a_refresh["selection_revision"] == 1
    assert b["selection_revision"] == 2
    assert a2["selection_revision"] == 3
    assert a1["selection_fingerprint"] == a_refresh["selection_fingerprint"]
    assert a1["selection_fingerprint"] == a2["selection_fingerprint"]
    assert a1["probed_at"] != a_refresh["probed_at"]


def test_selection_validation_rejects_fingerprint_tamper_future_and_expiry() -> None:
    record = psh.make_selection_record(_result(), project_id="project", now=1000.0)
    valid = psh.validate_selection_record(record, project_id="project", now=1001.0)
    assert valid["_expired"] is False

    tampered = copy.deepcopy(record)
    tampered["version"]["minor"] = 5
    with pytest.raises(psh.PowerShellHostError, match="fingerprint"):
        psh.validate_selection_record(tampered, project_id="project", now=1001.0)

    with pytest.raises(psh.PowerShellHostError, match="future"):
        psh.validate_selection_record(record, project_id="project", now=0.0)

    expired = psh.validate_selection_record(
        record, project_id="project", now=1000.0 + psh.SELECTION_TTL_SECONDS + 1
    )
    assert expired["_expired"] is True
    with pytest.raises(psh.PowerShellHostError, match="expired"):
        psh.validate_selection_record(
            record,
            project_id="project",
            now=1000.0 + psh.SELECTION_TTL_SECONDS + 1,
            require_fresh=True,
        )


def test_selection_validation_rejects_wrong_project_and_schema() -> None:
    record = psh.make_selection_record(_result(), project_id="project-a", now=1000.0)
    with pytest.raises(psh.PowerShellHostError, match="different schema or project"):
        psh.validate_selection_record(record, project_id="project-b", now=1001.0)

    record["schema"] = "agenttalk.powershell-host.v999"
    record["selection_fingerprint"] = psh.compute_selection_fingerprint(record)
    with pytest.raises(psh.PowerShellHostError, match="different schema or project"):
        psh.validate_selection_record(record, project_id="project-a", now=1001.0)


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (r"\\server\share\pwsh.exe", "UNC"),
        (r"C:\Tools\pwsh.cmd", ".exe"),
        (r"C:\Users\me\AppData\Local\Microsoft\WindowsApps\pwsh.exe", "WindowsApps"),
    ],
)
@WINDOWS_ONLY
def test_selection_validation_rejects_ineligible_serialized_paths(
    path: str,
    reason: str,
) -> None:
    record = psh.make_selection_record(
        _result(path=path, source="explicit"),
        project_id="project",
        now=1000.0,
    )
    with pytest.raises(psh.PowerShellHostError, match=reason):
        psh.validate_selection_record(record, project_id="project", now=1001.0)


@pytest.mark.parametrize("task_name", ["", "   ", 123, "x" * 257])
def test_selection_validation_rejects_invalid_task_name(task_name: object) -> None:
    record = psh.make_selection_record(_result(), project_id="project", now=1000.0)
    record["task_name"] = task_name
    record["selection_fingerprint"] = psh.compute_selection_fingerprint(record)
    with pytest.raises(psh.PowerShellHostError, match="task_name"):
        psh.validate_selection_record(record, project_id="project", now=1001.0)


def test_selection_fingerprint_excludes_probe_time_and_includes_task_name() -> None:
    record = psh.make_selection_record(_result(), project_id="project", now=1000.0)
    changed_time = copy.deepcopy(record)
    changed_time["probed_at"] = "2030-01-01T00:00:00.000000Z"
    changed_task = copy.deepcopy(record)
    changed_task["task_name"] = "custom-task"
    assert psh.compute_selection_fingerprint(record) == psh.compute_selection_fingerprint(
        changed_time
    )
    assert psh.compute_selection_fingerprint(record) != psh.compute_selection_fingerprint(
        changed_task
    )

    rebound = psh.make_selection_record(
        _result(),
        project_id="project",
        previous=record,
        task_name="custom-task",
        now=2000.0,
    )
    assert rebound["selection_revision"] == record["selection_revision"] + 1


def test_path_diagnostics_are_data_only(tmp_path: Path) -> None:
    candidate = tmp_path / "pwsh.exe"
    candidate.write_bytes(b"")
    commands = psh.path_candidate_remediations({"PATH": str(tmp_path)})
    assert len(commands) == 1 and commands[0].startswith(
        "agenttalk supervise --select-pwsh --pwsh <p>  (not a ready command: <p> is "
    )


def test_path_candidates_are_the_paths_themselves_and_the_commands_are_built_from_them(tmp_path: Path) -> None:
    candidate = tmp_path / "pwsh.exe"
    candidate.write_bytes(b"")
    environ = {"PATH": str(tmp_path)}
    assert psh.path_candidates(environ) == (str(candidate),)
    command, note = psh.select_pwsh_commands(str(candidate))
    assert command == "agenttalk supervise --select-pwsh --pwsh <p>" and note.startswith("not a ready command: <p> is ")
    assert psh.path_candidate_remediations(environ) == (f"{command}  ({note})",)
    # a plain token is the one ready command
    assert psh.select_pwsh_commands("pwsh.exe") == ("agenttalk supervise --select-pwsh --pwsh pwsh.exe", None)


def test_environment_program_files_root_is_diagnostic_only(tmp_path: Path) -> None:
    candidate = tmp_path / "PowerShell" / "7" / "pwsh.exe"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"")

    commands = psh.path_candidate_remediations({"ProgramW6432": str(tmp_path)})

    assert len(commands) == 1 and commands[0].startswith(
        "agenttalk supervise --select-pwsh --pwsh <p>  (not a ready command: <p> is "
    )


@pytest.mark.parametrize(
    ("padding", "accepted"),
    [
        ("{}", True),
        ('"{}"', True),
        (' "{}" ', True),
        ("\t{}\t", True),
        # whitespace to Python's str.strip() but not to the lookups doctor prints (PowerShell's Trim of an explicit
        # set): the search must not take them either, or the two would disagree about the same value
        ("\x1c{}\x1c", False),
        ("\x1f{}\x1f", False),
        ("\u0085{}\u0085", False),
        (" {} ", False),
    ],
)
def test_the_search_trims_only_space_and_tab_around_a_path_entry_and_a_program_files_root(
    tmp_path: Path, padding: str, accepted: bool
) -> None:
    on_path = tmp_path / "on-path"
    on_path.mkdir()
    (on_path / "pwsh.exe").write_bytes(b"")
    root = tmp_path / "root"
    under_root = root / "PowerShell" / "7" / "pwsh.exe"
    under_root.parent.mkdir(parents=True)
    under_root.write_bytes(b"")

    from_path = psh.path_candidate_sources({"PATH": padding.format(on_path)})
    from_root = psh.path_candidate_sources({"ProgramFiles": padding.format(root)})

    assert from_path == (((str(on_path / "pwsh.exe"), "PATH"),) if accepted else ())
    assert from_root == (((str(under_root), "ProgramFiles"),) if accepted else ())


@pytest.mark.parametrize("last_character", [" ", ""])
def test_the_search_keeps_a_real_folder_name_that_ends_in_a_character_it_does_not_trim(
    tmp_path: Path, last_character: str
) -> None:
    # Only space and tab are trimmed, so a folder whose real name ends in another blank-looking character is found
    # as it is. (str.strip() used to cut that character off and look in a folder that does not exist.)
    folder = tmp_path / ("tools" + last_character)
    try:
        folder.mkdir()
    except OSError:
        pytest.skip("this file system refuses that character at the end of a folder name")
    (folder / "pwsh.exe").write_bytes(b"")
    root = tmp_path / ("root" + last_character)
    (root / "PowerShell" / "7").mkdir(parents=True)
    (root / "PowerShell" / "7" / "pwsh.exe").write_bytes(b"")

    assert psh.path_candidate_sources({"PATH": str(folder)}) == ((str(folder / "pwsh.exe"), "PATH"),)
    assert psh.path_candidate_sources({"ProgramFiles": str(root)}) == (
        (str(root / "PowerShell" / "7" / "pwsh.exe"), "ProgramFiles"),
    )


def test_path_diagnostics_do_not_recommend_windowsapps_alias(tmp_path: Path) -> None:
    windowsapps = tmp_path / "Microsoft" / "WindowsApps"
    windowsapps.mkdir(parents=True)
    (windowsapps / "pwsh.exe").write_bytes(b"")
    assert psh.path_candidate_remediations({"PATH": str(windowsapps)}) == ()


def test_run_probe_kills_and_reaps_child_on_base_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # _run_probe already kills+reaps on an OSError from job-attach and on a
    # communicate() timeout. A termination signal (or any other
    # BaseException, e.g. SystemExit/KeyboardInterrupt) arriving while
    # communicate() is blocked skipped both of those paths entirely and left
    # the probe child running, unreaped.
    class _FakeProc:
        def __init__(self) -> None:
            self.killed = False
            self.communicate_calls = 0
            self._returncode: int | None = None
            self.args = ["pwsh"]

        def poll(self):
            return self._returncode

        def kill(self):
            self.killed = True
            self._returncode = -9

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            if self.communicate_calls == 1:
                raise SystemExit(143)
            return "", ""

    created: list[_FakeProc] = []

    def _fake_popen(*args, **kwargs):
        proc = _FakeProc()
        created.append(proc)
        return proc

    monkeypatch.setattr(psh.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(psh, "_attach_kill_on_close_job", lambda proc: (None, lambda: None))

    with pytest.raises(SystemExit):
        psh._run_probe("pwsh", timeout=5.0)

    proc = created[0]
    assert proc.killed is True
    assert proc.communicate_calls == 2


def test_run_probe_closes_containment_job_before_retrying_on_base_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 10 connector finding: closing the containment job is what
    actually frees a descendant holding the probe's stdout/stderr pipe
    handles open (on Windows, via KILL_ON_JOB_CLOSE). The old code called
    close_job() only in the outer finally, after the post-kill retry had
    already been attempted - so the retry ran while the descendant was
    still alive and holding the pipes. This fake models that dependency
    directly: the retry can only drain once the job has been closed."""
    job_state = {"closed": False}

    class _FakeProc:
        def __init__(self) -> None:
            self.killed = False
            self.communicate_calls = 0
            self.retry_saw_job_closed: bool | None = None
            self._returncode: int | None = None
            self.args = ["pwsh"]

        def poll(self):
            return self._returncode

        def kill(self):
            self.killed = True
            self._returncode = -9

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            if self.communicate_calls == 1:
                raise SystemExit(143)
            self.retry_saw_job_closed = job_state["closed"]
            if not job_state["closed"]:
                raise subprocess.TimeoutExpired(cmd=self.args, timeout=timeout or 0)
            return "", ""

    created: list[_FakeProc] = []

    def _fake_popen(*args, **kwargs):
        proc = _FakeProc()
        created.append(proc)
        return proc

    def _close() -> None:
        job_state["closed"] = True

    monkeypatch.setattr(psh.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(psh, "_attach_kill_on_close_job", lambda proc: (object(), _close))
    monkeypatch.setattr(psh, "_open_probe_gate", lambda proc, job: None)

    with pytest.raises(SystemExit):
        psh._run_probe("pwsh", timeout=5.0)

    proc = created[0]
    assert proc.killed is True
    assert proc.communicate_calls == 2
    assert proc.retry_saw_job_closed is True


def test_run_probe_falls_back_to_wait_when_retry_times_out_again_on_base_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 10 connector finding, sibling of _git_write's own
    reap-after-stuck-retry: if the post-kill retry itself times out again
    (e.g. on POSIX, where close_job is a no-op and a descendant can survive
    regardless), the old code silently swallowed the second
    TimeoutExpired without ever confirming the process was reaped."""
    class _FakeProc:
        def __init__(self) -> None:
            self.killed = False
            self.communicate_calls = 0
            self.wait_calls = 0
            self._returncode: int | None = None
            self.args = ["pwsh"]

        def poll(self):
            return self._returncode

        def kill(self):
            self.killed = True

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            if self.communicate_calls == 1:
                raise SystemExit(143)
            raise subprocess.TimeoutExpired(cmd=self.args, timeout=timeout or 0)

        def wait(self, timeout=None):
            self.wait_calls += 1
            self._returncode = -9
            return self._returncode

    created: list[_FakeProc] = []

    def _fake_popen(*args, **kwargs):
        proc = _FakeProc()
        created.append(proc)
        return proc

    monkeypatch.setattr(psh.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(psh, "_attach_kill_on_close_job", lambda proc: (None, lambda: None))

    with pytest.raises(SystemExit):
        psh._run_probe("pwsh", timeout=5.0)

    proc = created[0]
    assert proc.killed is True
    assert proc.communicate_calls == 2
    assert proc.wait_calls == 1


def test_run_probe_bounds_the_routine_double_timeout_retry_and_reaps_via_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sibling of the same gap, found while surveying this fix's blast
    radius: the routine double-timeout branch (both the requested timeout
    and the 2s post-kill retry expire) fell back to an UNBOUNDED
    communicate() - if a descendant retained the pipe handles, this could
    block _run_probe forever even though the top-level probe was already
    killed. Bound it and reap via wait(), same pattern as the
    BaseException branch above."""
    class _FakeProc:
        def __init__(self) -> None:
            self.kill_calls = 0
            self.communicate_calls = 0
            self.wait_calls = 0
            self._returncode: int | None = None
            self.args = ["pwsh"]

        def poll(self):
            return self._returncode

        def kill(self):
            self.kill_calls += 1

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            raise subprocess.TimeoutExpired(cmd=self.args, timeout=timeout or 0)

        def wait(self, timeout=None):
            self.wait_calls += 1
            self._returncode = -9
            return self._returncode

    created: list[_FakeProc] = []

    def _fake_popen(*args, **kwargs):
        proc = _FakeProc()
        created.append(proc)
        return proc

    monkeypatch.setattr(psh.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(psh, "_attach_kill_on_close_job", lambda proc: (None, lambda: None))

    with pytest.raises(psh.PowerShellHostError, match="probe timed out"):
        psh._run_probe("pwsh", timeout=5.0)

    proc = created[0]
    assert proc.communicate_calls == 3
    assert proc.wait_calls == 1


def test_run_probe_kill_raising_does_not_replace_the_owner_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 11 connector finding, sibling of the same pattern reported for
    wrapper/run.py: kill() can itself raise (PermissionError on Windows,
    ProcessLookupError if the child already exited). Unguarded, that
    secondary error would replace the SystemExit/KeyboardInterrupt being
    cleaned up after and skip the reap fallback entirely."""
    class _FakeProc:
        def __init__(self) -> None:
            self.kill_called = False
            self.communicate_calls = 0
            self._returncode: int | None = None
            self.args = ["pwsh"]

        def poll(self):
            return self._returncode

        def kill(self):
            self.kill_called = True
            raise PermissionError("simulated: process handle already closing")

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            if self.communicate_calls == 1:
                raise SystemExit(143)
            return "", ""

    created: list[_FakeProc] = []

    def _fake_popen(*args, **kwargs):
        proc = _FakeProc()
        created.append(proc)
        return proc

    monkeypatch.setattr(psh.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(psh, "_attach_kill_on_close_job", lambda proc: (None, lambda: None))

    with pytest.raises(SystemExit):
        psh._run_probe("pwsh", timeout=5.0)

    proc = created[0]
    assert proc.kill_called is True


def test_run_probe_job_attach_failure_cleanup_is_bounded_when_kill_also_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 12 connector finding: suppressing kill()'s own OSError is not
    itself free. If kill() fails, proc is still running, and the unbounded
    communicate() that used to follow would then wait forever on a live
    process - strictly worse than the crash it replaced. Bound the cleanup
    and fall back to wait(), while still raising the original containment
    OSError as the cause."""
    class _FakeProc:
        def __init__(self) -> None:
            self.kill_called = False
            self.communicate_calls = 0
            self.wait_calls = 0
            self._returncode: int | None = None
            self.args = ["pwsh"]

        def poll(self):
            return self._returncode

        def kill(self):
            self.kill_called = True
            raise PermissionError("simulated: kill also failed")

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            raise subprocess.TimeoutExpired(cmd=self.args, timeout=timeout or 0)

        def wait(self, timeout=None):
            self.wait_calls += 1
            self._returncode = -9
            return self._returncode

    created: list[_FakeProc] = []

    def _fake_popen(*args, **kwargs):
        proc = _FakeProc()
        created.append(proc)
        return proc

    def _raise_containment(proc):
        raise OSError("simulated: job attach failed")

    monkeypatch.setattr(psh.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(psh, "_attach_kill_on_close_job", _raise_containment)

    with pytest.raises(psh.PowerShellHostError, match="probe process containment failed"):
        psh._run_probe("pwsh", timeout=5.0)

    proc = created[0]
    assert proc.kill_called is True
    assert proc.wait_calls == 1


# ------------------------------------------------- #652: the probe joins its job before it can run
_HOLD_SECONDS = 2.0


def _base_python() -> str:
    return getattr(sys, "_base_executable", None) or sys.executable


def _short_child(monkeypatch: pytest.MonkeyPatch, marker: Path) -> None:
    """A probe that finishes at once and marks that it ran."""
    python = _base_python()  # read now: a test may change the base interpreter afterwards
    code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')"
    monkeypatch.setattr(psh, "probe_argv", lambda _path: [python, "-c", code])


def _hold_before_attach(monkeypatch, marker: Path, seen: dict, refuse: OSError | None = None) -> None:
    """Hold the parent between the start and the assignment, long enough for a running short probe to finish."""
    real_attach = psh._attach_kill_on_close_job

    def held(proc):
        seen["proc"] = proc
        try:
            proc.wait(timeout=_HOLD_SECONDS)
            seen["exited_first"] = True
        except subprocess.TimeoutExpired:
            seen["exited_first"] = False
        seen["ran_first"] = marker.exists()
        if refuse is not None:
            raise refuse
        return real_attach(proc)

    monkeypatch.setattr(psh, "_attach_kill_on_close_job", held)


@WINDOWS_ONLY
def test_652_a_short_probe_cannot_finish_before_it_is_assigned(tmp_path, monkeypatch) -> None:
    marker, seen = tmp_path / "ran.txt", {}
    _short_child(monkeypatch, marker)
    _hold_before_attach(monkeypatch, marker, seen)

    completed = psh._run_probe("unused", timeout=10.0)

    assert (seen["exited_first"], seen["ran_first"]) == (False, False)
    assert completed.returncode == 0 and marker.read_text() == "ran"


@WINDOWS_ONLY
def test_652_a_refused_assignment_ends_a_probe_that_never_ran(tmp_path, monkeypatch) -> None:
    marker, seen = tmp_path / "ran.txt", {}
    _short_child(monkeypatch, marker)
    refusal = OSError(5, "AssignProcessToJobObject failed")
    _hold_before_attach(monkeypatch, marker, seen, refuse=refusal)

    with pytest.raises(psh.PowerShellHostError, match="probe process containment failed") as caught:
        psh._run_probe("unused", timeout=10.0)

    assert caught.value.__cause__ is refusal
    assert seen["proc"].poll() is not None and not marker.exists()


@WINDOWS_ONLY
def test_652_a_refusal_with_a_failed_kill_still_ends_the_waiting_bootstrap(tmp_path, monkeypatch) -> None:
    marker, seen = tmp_path / "ran.txt", {}
    _short_child(monkeypatch, marker)
    refusal = OSError(5, "AssignProcessToJobObject failed")

    def refused(proc):
        def no_kill():
            raise PermissionError("kill failed")

        proc.kill = no_kill
        seen["proc"] = proc
        raise refusal

    monkeypatch.setattr(psh, "_attach_kill_on_close_job", refused)
    started = time.monotonic()

    with pytest.raises(psh.PowerShellHostError, match="probe process containment failed"):
        psh._run_probe("unused", timeout=10.0)

    assert time.monotonic() - started < 5.0  # the closed gate ended it; the 25 s fallback was not needed
    assert seen["proc"].poll() is not None and not marker.exists()


@WINDOWS_ONLY
def test_652_a_failed_gate_ends_the_probe_and_closes_the_job(tmp_path, monkeypatch) -> None:
    marker, seen = tmp_path / "ran.txt", {}
    _short_child(monkeypatch, marker)
    _hold_before_attach(monkeypatch, marker, seen)
    failure = OSError("the gate could not be opened")

    def no_gate(_proc, _job):
        raise failure

    monkeypatch.setattr(psh, "_open_probe_gate", no_gate)

    with pytest.raises(psh.PowerShellHostError, match="gate could not be opened") as caught:
        psh._run_probe("unused", timeout=10.0)

    assert caught.value.__cause__ is failure
    assert seen["proc"].poll() is not None and not marker.exists()


@WINDOWS_ONLY
@pytest.mark.parametrize("when", ["before_assignment", "after_assignment"])
def test_652_a_dead_parent_leaves_no_probe_behind(tmp_path, when) -> None:
    marker, pid_file, go = tmp_path / "ran.txt", tmp_path / "pid.txt", tmp_path / "go.txt"
    script = f"""
import os, pathlib, sys, time
from agenttalk import powershell_host as psh

marker, pid_file, go = (pathlib.Path(p) for p in ({str(marker)!r}, {str(pid_file)!r}, {str(go)!r}))
code = f"import pathlib; pathlib.Path({{str(marker)!r}}).write_text('ran')"
psh.probe_argv = lambda _p: [{_base_python()!r}, "-c", code]
real, kept = psh._attach_kill_on_close_job, []

def die_here(proc):
    if {when == "after_assignment"}:
        kept.append(real(proc))
    pid_file.write_text(str(proc.pid))
    while not go.exists():
        time.sleep(0.01)
    os._exit(73)

psh._attach_kill_on_close_job = die_here
psh._run_probe("unused", timeout=30.0)
"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    parent = subprocess.Popen([sys.executable, "-c", script])
    try:
        for _ in range(1500):
            if pid_file.exists() and pid_file.read_text():
                break
            time.sleep(0.01)
        rescue = kernel.OpenProcess(0x00100000 | 0x0001, False, int(pid_file.read_text()))  # independent of the parent
        assert rescue
        try:
            go.write_text("x")
            assert parent.wait(timeout=15) == 73
            assert kernel.WaitForSingleObject(rescue, 10_000) == 0  # a native wait: it really ended
        finally:
            kernel.TerminateProcess(rescue, 1)
            kernel.CloseHandle(rescue)
        assert not marker.exists()
    finally:
        go.write_text("x")
        parent.kill()
        parent.wait(timeout=15)


@WINDOWS_ONLY
def test_652_the_candidate_runs_inside_the_job(tmp_path, monkeypatch) -> None:
    pid_file, go, seen = tmp_path / "pid.txt", tmp_path / "go.txt", {}
    code = (
        "import os, pathlib, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "for _ in range(600):\n"
        f"    if pathlib.Path({str(go)!r}).exists(): break\n"
        "    time.sleep(0.01)\n"
    )
    monkeypatch.setattr(psh, "probe_argv", lambda _path: [_base_python(), "-c", code])
    real_attach = psh._attach_kill_on_close_job

    def ask_the_job(job):
        """Asks this job's own handle: the harness may already hold pytest in another job."""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.IsProcessInJob.argtypes = (wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        try:
            for _ in range(800):
                if pid_file.exists() and pid_file.read_text():
                    break
                time.sleep(0.01)
            handle = kernel.OpenProcess(0x1000, False, int(pid_file.read_text()))
            inside = wintypes.BOOL()
            seen["asked"] = bool(kernel.IsProcessInJob(handle, job, ctypes.byref(inside)))
            seen["inside"] = bool(inside.value)
            kernel.CloseHandle(handle)
        finally:
            go.write_text("x")

    def attach(proc):
        time.sleep(0.5)  # long enough for a launcher to have started its real interpreter
        job, close = real_attach(proc)
        threading.Thread(target=ask_the_job, args=(job,), daemon=True).start()
        return job, close

    monkeypatch.setattr(psh, "_attach_kill_on_close_job", attach)

    completed = psh._run_probe("unused", timeout=20.0)

    assert completed.returncode == 0
    assert seen == {"asked": True, "inside": True}


def test_652_the_job_comes_first_then_the_gate(monkeypatch) -> None:
    order, launched = [], {}

    class _Proc:
        args, returncode = ["bootstrap"], 0

        def communicate(self, timeout=None):
            return "", ""

        def poll(self):
            return 0

    def popen(argv, **kw):
        launched.update(kw, argv=argv)
        return _Proc()

    def attached(_p):
        order.append("attach")
        return object(), lambda: order.append("close")

    monkeypatch.setattr(psh.subprocess, "Popen", popen)
    monkeypatch.setattr(psh, "_attach_kill_on_close_job", attached)
    monkeypatch.setattr(psh, "_open_probe_gate", lambda _p, _j: order.append("gate"))

    completed = psh._run_probe("pwsh", timeout=5.0)

    assert order == ["attach", "gate", "close"] and completed.args == psh.probe_argv("pwsh")
    if sys.platform == "win32":
        assert launched["argv"] == psh._bootstrap_argv(psh.probe_argv("pwsh")) and launched["stdin"] == subprocess.PIPE
    else:
        assert launched["argv"] == psh.probe_argv("pwsh") and launched["stdin"] is None


def _through_the_bootstrap(argv: list[str], gate: bytes | None = None, **kw) -> subprocess.CompletedProcess[bytes]:
    """Run it as ``_run_probe`` would; by default the gate carries the process's own number."""
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    proc = subprocess.Popen(psh._bootstrap_argv(argv), **pipes, **kw)
    out, err = proc.communicate(f"{proc.pid}\n".encode() if gate is None else gate, timeout=30)
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


@pytest.mark.parametrize(("gate", "code"), [(b"", 125), (b"0\n", 126), (b"1", 126)])
def test_652_the_bootstrap_runs_nothing_unless_the_gate_names_it(tmp_path, gate, code) -> None:
    marker = tmp_path / "ran.txt"

    done = _through_the_bootstrap([_base_python(), "-c", f"open({str(marker)!r}, 'w').close()"], gate)

    assert done.returncode == code and not marker.exists()


def test_652_the_bootstrap_passes_on_the_exit_code_and_arguments() -> None:
    text = 'a "quoted" word\\'

    done = _through_the_bootstrap([_base_python(), "-c", "import sys; print(sys.argv[1]); sys.exit(3)", text])

    assert done.returncode == 3 and done.stdout.decode().strip() == text


def test_652_the_bootstrap_reports_a_candidate_that_cannot_start(tmp_path) -> None:
    done = _through_the_bootstrap([str(tmp_path / "absent.exe")])

    assert done.returncode == 127 and b"could not start" in done.stderr


def test_652_the_bootstrap_ignores_the_folder_and_path_it_is_given(tmp_path) -> None:
    marker = tmp_path / "hijacked.txt"
    (tmp_path / "subprocess.py").write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")

    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    done = _through_the_bootstrap([_base_python(), "-c", "pass"], cwd=tmp_path, env=env)

    assert done.returncode == 0 and not marker.exists()


@WINDOWS_ONLY
@pytest.mark.parametrize("hold", [0.0, 0.75])
def test_652_a_launcher_is_refused_and_nothing_starts(tmp_path, monkeypatch, hold) -> None:
    """A virtual environment's python.exe starts the real interpreter as a child, which the job may never hold."""
    venv.EnvBuilder(with_pip=False).create(tmp_path / "env")
    launcher = tmp_path / "env" / "Scripts" / "python.exe"
    marker, seen = tmp_path / "ran.txt", {}
    _short_child(monkeypatch, marker)
    monkeypatch.setattr(sys, "_base_executable", str(launcher))
    real_attach = psh._attach_kill_on_close_job

    def late(proc):
        seen["proc"] = proc
        time.sleep(hold)  # with 0.75 s the launcher has already started the real interpreter, outside the job
        return real_attach(proc)

    monkeypatch.setattr(psh, "_attach_kill_on_close_job", late)

    completed = psh._run_probe("unused", timeout=20.0)

    assert completed.returncode == 126 and "not the process placed in the job" in completed.stderr
    assert seen["proc"].poll() is not None and not marker.exists()


@WINDOWS_ONLY
def test_652_a_base_interpreter_that_cannot_start_is_a_plain_start_failure(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sys, "_base_executable", str(tmp_path / "absent" / "python.exe"))

    with pytest.raises(OSError):
        psh._run_probe("unused", timeout=5.0)


class _JobKernel:
    """``IsProcessInJob``, recording which job it was asked about."""

    def __init__(self, answered=1, inside=1):
        self.answered, self.inside, self.asked = answered, inside, []

    def IsProcessInJob(self, handle, job, ref):
        self.asked.append((handle.value, job))
        ref._obj.value = self.inside
        return self.answered


class _GateProc:
    _handle, pid = 77, 1234

    def __init__(self):
        self.written, self.closed = [], False
        self.stdin = self

    def write(self, text):
        self.written.append(text)

    def close(self):
        self.closed = True


@WINDOWS_ONLY
@pytest.mark.parametrize(
    ("double", "words"),
    [({"answered": 0}, "IsProcessInJob failed"), ({"inside": 0}, "is not in its job")],
)
def test_652_the_gate_stays_shut_unless_this_job_holds_the_process(double, words) -> None:
    proc = _GateProc()

    with pytest.raises(OSError, match=words):
        psh._open_probe_gate(proc, 55, _JobKernel(**double))

    assert proc.written == [] and proc.closed is False


@WINDOWS_ONLY
def test_652_the_gate_asks_this_job_and_names_the_process() -> None:
    proc, kernel = _GateProc(), _JobKernel()

    psh._open_probe_gate(proc, 55, kernel)

    assert kernel.asked == [(77, 55)]  # this job's own handle, never "any job"
    assert proc.written == ["1234\n"] and proc.closed is True
