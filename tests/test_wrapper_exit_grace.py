"""#683: once the model child has exited and its turn has finished, a leftover process that inherited
the wrapper's output pipe must not keep `agenttalk wrap` (plain or --loop) waiting for end of output.

Every test runs the wrapper in a thread with its own hard timeout, so a regression fails instead of
hanging, and ends every process it started by its exact process id.

Stated limit: a model that exits WITHOUT finishing its turn (no turn-end event) while a leftover process
holds the pipe still keeps the wrapper waiting, as before; the supervisor's stuck-turn recovery is its bound.
The grace cannot start at exit alone, because a launcher can hand off and exit early (see the hand-off test).
The end-of-run record must also arrive as a complete, newline-terminated line for the grace to start: a final
record without its line ending, while a leftover process holds the pipe, still waits, as on master."""

from __future__ import annotations

import contextlib
import errno
import gc
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path
from typing import NamedTuple

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import run, session
from agenttalk.wrapper.events import EventType
from agenttalk.wrapper.turn_watchdog import TurnWatchdogConfig

pytestmark = pytest.mark.subprocess

# getattr keeps these tests runnable against a wrapper without the grace, where they must fail.
GRACE = getattr(run, "OUTPUT_GRACE_AFTER_EXIT_SECONDS", 2.0)
HARD_TIMEOUT = GRACE + 10.0
SLOW = GRACE + 2.0  # longer than the grace, so a grace started too early ends the read too soon
# A stand-in model: it prints a `codex exec --json` turn, then does what its mode asks.
MODEL = textwrap.dedent(r"""
    import json, os, subprocess, sys, time

    mode, pidfile, slow = sys.argv[1], sys.argv[2], float(sys.argv[3])
    KEPT = []  # a started helper's stdin pipe closes when its Popen object is dropped, so keep them
    SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]
    # Logs a line every 0.3 s, like a dev server. Once nobody reads its output it ignores the failed
    # writes and keeps running, so a test can see that the wrapper did not stop it.
    WRITER = [sys.executable, "-c", "import time\nfor i in range(400):\n    try:\n"
              "        print('GET /', i, flush=True)\n    except OSError:\n        pass\n    time.sleep(0.3)"]
    NULL = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def say(obj):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

    def message(text):
        say({"type": "item.completed", "item": {"type": "agent_message", "text": text}})

    def turn():
        say({"type": "turn.started"})
        message("done")
        say({"type": "turn.completed"})

    def spawn(argv, **kwargs):
        child = subprocess.Popen(argv, **kwargs)
        KEPT.append(child)
        with open(pidfile, "a", encoding="utf-8") as handle:
            handle.write(f"{child.pid}\n")

    def again(next_mode):
        return [sys.executable, __file__, next_mode, pidfile, str(slow)]

    if mode.startswith("survivor-"):
        turn()
        spawn(SLEEPER, **{
            "survivor-nofds-null": dict(close_fds=False, **NULL),
            "survivor-nofds-inherit": dict(close_fds=False),
            "survivor-default-inherit": {},
            "survivor-default-null": NULL,
        }[mode])
    elif mode == "writing":  # a leftover that keeps writing after the turn's end
        turn()
        spawn(WRITER)
    elif mode == "burst-then-writing":  # many last lines just before the end event, then a writer
        say({"type": "turn.started"})
        for i in range(3000):
            message(f"line {i}")
        say({"type": "turn.completed"})
        spawn(WRITER)
    elif mode == "odd-codex":         # events whose type is a list or an object, then a valid turn
        say({"type": []})
        say({"type": {}})
        turn()
    elif mode == "odd-claude":
        say({"type": []})
        say({"type": {}})
        say({"type": "stream_event", "event": {"type": "message_start"}})
        say({"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}})
        say({"type": "stream_event", "event": {"type": "message_stop"}})
        say({"type": "result", "subtype": "success", "is_error": False, "result": "done"})
    elif mode == "claude-handoff":    # a Claude launcher that hands off; the turn calls a tool first
        spawn(again("claude-brain"))
    elif mode == "claude-brain":
        def stream(event):
            say({"type": "stream_event", "event": event})
        stream({"type": "message_start"})
        stream({"type": "content_block_start", "content_block": {"type": "tool_use", "name": "Bash"}})
        stream({"type": "message_stop"})  # the tool-use message ends; the invocation does not
        time.sleep(slow)                   # the tool runs for longer than the grace
        stream({"type": "message_start"})
        say({"type": "assistant", "message": {"content": [{"type": "text", "text": "final answer"}]}})
        stream({"type": "message_stop"})
        say({"type": "result", "subtype": "success", "is_error": False, "result": "final answer"})
    elif mode == "handoff":           # a launcher that hands the turn to a child and exits at once
        spawn(again("brain"))
    elif mode == "brain":
        say({"type": "turn.started"})
        time.sleep(slow)
        message("done")
        say({"type": "turn.completed"})
    elif mode == "late-tail":         # a helper still writing after the model has exited
        turn()
        # The helper reads our stdin, so it sees end of file exactly when this process has exited. It says
        # so once it is running: a slow start-up on a loaded machine must not make its output miss the grace.
        spawn(again("tail-after"), stdin=subprocess.PIPE)
        for _ in range(6000):         # at most 300 s
            if os.path.exists(pidfile + ".ready"):
                break
            time.sleep(0.05)
    elif mode == "tail-after":
        open(pidfile + ".ready", "w").close()
        sys.stdin.read()              # returns when the model has exited
        time.sleep(0.3)
        began = time.monotonic()
        try:
            message("late")
        finally:                      # when the write began and ended, on the clock the wrapper's grace also uses
            with open(pidfile + ".late.tmp", "w") as handle:
                handle.write(repr(began) + " " + repr(time.monotonic()))
            os.replace(pidfile + ".late.tmp", pidfile + ".late")
    elif mode == "quiet-then-tail":   # the model finishes its turn but keeps running, quietly
        turn()
        time.sleep(slow)
        message("tail")
    elif mode == "partial-survivor":  # a last line without a newline, then a survivor
        turn()
        sys.stdout.write("partial")
        sys.stdout.flush()
        spawn(SLEEPER)
    if mode not in ("handoff", "claude-handoff", "tail-after"):  # those hand the turn on; the rest end it here
        open(pidfile + ".finished", "w").close()  # the test judges how long the wrapper takes from this point
""")

SURVIVORS = [
    "survivor-nofds-null",  # close_fds=False, stdio on null: shares the pipe on Windows
    "survivor-nofds-inherit",  # close_fds=False, stdio inherited
    "survivor-default-inherit",  # default close_fds, stdio inherited: Windows, and stdout on POSIX
]
CONTROL = "survivor-default-null"  # stdio on null: never shares the pipe


class _OutputWaitBudget:
    """Record requested output waits, excluding startup and scheduler delays.

    The survivor budget starts at the wrapper's observation of exit AND completion,
    not the child's earlier turn marker. One 50 ms poll may straddle the deadline.
    The real-clock HARD_TIMEOUT still bounds a blocked or unscheduled attempt.
    """

    def __init__(self, monkeypatch):
        self.graces = []
        self.polls = []
        self.after_eof = []
        self.eof = False
        original_grace, original_read = run._ExitGrace, run._read_ready_pipe_chunk
        original_time, original_threading = run.time, run.threading
        record = self

        class Grace(original_grace):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                record.graces.append(self)

        def read(pipe):
            chunk = original_read(pipe)
            if chunk == b"":
                self.eof = True
            return chunk

        def sleep(seconds):
            self.record(seconds)
            original_time.sleep(seconds)

        class Condition:
            def __init__(self):
                self.inner = original_threading.Condition()

            def __enter__(self):
                self.inner.__enter__()
                return self

            def __exit__(self, *args):
                return self.inner.__exit__(*args)

            def wait(self, timeout=None):
                if timeout is not None:
                    record.record(timeout)
                return self.inner.wait(timeout)

            def notify_all(self):
                return self.inner.notify_all()

        # Keep other modules' clocks and threading primitives real. In particular,
        # the attempt deadline and process cleanup never use the recording proxies.
        monkeypatch.setattr(run, "_ExitGrace", Grace)
        monkeypatch.setattr(run, "_read_ready_pipe_chunk", read)
        monkeypatch.setattr(run, "time", types.SimpleNamespace(**{**vars(original_time), "sleep": sleep}))
        monkeypatch.setattr(
            run, "threading", types.SimpleNamespace(**{**vars(original_threading), "Condition": Condition})
        )

    def record(self, seconds):
        if self.eof:
            self.after_eof.append(seconds)
        elif any(grace._since is not None for grace in self.graces):
            self.polls.append(seconds)

    def assert_bounded(self, mode):
        requested = sum(self.polls) + sum(self.after_eof)
        if mode == CONTROL:
            assert requested < GRACE, f"CONTROL waited for the grace after a normal EOF: {requested:g} s requested"
        else:
            # Fixed allowance, independent of the production poll constant: a 5 s
            # poll must fail this check even when the hard timeout has not expired.
            assert requested <= GRACE + 0.05 + 1e-9, f"output wait exceeded grace plus one 50 ms poll: {requested:g} s"
            assert all(0 <= seconds <= 0.05 for seconds in self.polls), "output wait poll must be at most 50 ms"


@pytest.fixture
def output_waits(monkeypatch):
    return _OutputWaitBudget(monkeypatch)


@pytest.fixture
def model(tmp_path: Path) -> Path:
    path = tmp_path / "model.py"
    path.write_text(MODEL, encoding="utf-8")
    return path


def _argv(model: Path, mode: str, pidfile: Path) -> list[str]:
    return [sys.executable, str(model), mode, str(pidfile), str(SLOW)]


def _pids(pidfile: Path) -> list[int]:
    return [int(line) for line in pidfile.read_text(encoding="utf-8").split()] if pidfile.exists() else []


def _state(pid: int) -> str:
    """ "alive", "ended" or "unknown". A process counts as ended only on positive evidence; a probe that could not
    look (access denied, a failed query) says "unknown", and the clean-up never takes that for stopped."""
    if os.name == "nt":
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # ERROR_INVALID_PARAMETER (87) is Windows saying that no process has this id: it has ended (unless the id
            # was handed to a new process, which the handle-based check below then reports as alive).
            return "ended" if ctypes.get_last_error() == 87 else "unknown"
        try:
            code = ctypes.c_ulong()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return "unknown"
            return "alive" if code.value == 259 else "ended"  # 259 = STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return "ended"
    except PermissionError:  # the process exists; it is only not ours to signal
        return "alive"
    except OSError:
        return "unknown"
    try:  # a zombie has ended: a container's PID 1 may never reap the helpers it adopts
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as stat:
            return "ended" if stat.read().rsplit(")", 1)[1].split()[0] == "Z" else "alive"
    except (OSError, IndexError):
        return "alive"


def _alive(pid: int) -> bool:
    return _state(pid) == "alive"


def _listed_as_running(pid: int) -> bool | None:
    """Whether the platform's own process list has this id, asked without going through `_state`:
    True or False, or None when the list cannot be read."""
    if os.name == "nt":
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        ulong, ulong_p = ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)
        kernel.K32EnumProcesses.argtypes = [ulong_p, ulong, ulong_p]
        size = 4096
        while True:
            ids, returned = (ctypes.c_ulong * size)(), ctypes.c_ulong()
            if not kernel.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(returned)):
                return None
            count = returned.value // ctypes.sizeof(ctypes.c_ulong)
            if count < size:  # a full array may have been cut short: ask again with room to spare
                return pid in ids[:count]
            size *= 2
    return _listed_in_proc(pid) if os.path.isdir("/proc/self") else _listed_by_ps(pid)


def _proc_mount_hides_processes(mounts: str) -> bool:
    """True if the text of /proc/mounts shows /proc mounted with hidepid (other users' processes are then not
    listed at all, so an id that is missing from the list proves nothing). The last /proc mount is the one in force."""
    hidden = False
    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[1] == "/proc":
            hidden = any(o.startswith("hidepid=") and o[8:] not in ("0", "off") for o in fields[3].split(","))
    return hidden


def _listed_in_proc(pid: int, proc_root: str = "/proc") -> bool | None:
    """Linux: only a confirmed absence (FileNotFoundError) says unused. Any other error, a /proc mounted with hidepid
    or a mount table that cannot be read says None. A zombie is still listed: counted as in use, the safe way."""
    try:
        with open(os.path.join(proc_root, "mounts"), encoding="utf-8", errors="replace") as mounts:
            if _proc_mount_hides_processes(mounts.read()):
                return None
        os.stat(os.path.join(proc_root, str(pid)))
    except FileNotFoundError as exc:
        return False if exc.filename is not None and os.path.basename(str(exc.filename)) == str(pid) else None
    except OSError:
        return None
    return True


def _listed_by_ps(pid: int) -> bool | None:
    """No /proc (macOS, BSD): ps exits 1 with nothing at all printed when no process has the id. A listed id stays
    listed: exit 0 with the id on stdout is True, even if ps also printed a warning on stderr (True never makes the
    caller pick an id). A "not listed" answer needs a silent stderr: any error text on it, any other exit code or
    empty output with exit 0 means the query failed, and the answer is None."""
    try:
        ps = subprocess.run(["ps", "-p", str(pid), "-o", "pid="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if ps.returncode == 0 and ps.stdout.strip():
        return True
    return False if ps.returncode == 1 and not ps.stdout.strip() and not ps.stderr.strip() else None


def _proven_unused_pid(candidates=range(4_000_000, 4_000_040, 4)) -> int | None:
    """An id that the process list shows nothing is using, or None. Not a fixed number: on Linux pid_max can
    reach 4,194,304, so a busy machine can be using the id this test once took for granted. Known limit: another
    process can still take the id between this check and the `_state` call that follows it."""
    return next((pid for pid in candidates if _listed_as_running(pid) is False), None)


def _end_all(pidfile: Path) -> None:
    """Stop every process the stand-in started, by its exact id, and prove each one has ended."""
    for pid in _pids(pidfile):
        if _state(pid) != "ended":
            try:
                os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
            except ProcessLookupError:  # it ended between the check and the kill: nothing is left to stop
                pass
            except OSError as exc:
                # Windows says the same thing as WinError 87 (no such process id), or WinError 5 (access denied)
                # while a handle to the ended process is still open. Accept that only when the process is now
                # positively ended; anything else, or a process still running or not inspectable, fails.
                if getattr(exc, "winerror", None) not in (5, 87) or _state(pid) != "ended":
                    raise
        deadline = time.monotonic() + 10.0
        while _state(pid) != "ended" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _state(pid) == "ended", f"process {pid} started by the test is still running or cannot be inspected"


def _fast_clock(monkeypatch):
    """A clock that jumps, so the 10 second wait in _end_all does not take 10 seconds."""
    ticks = iter(range(1000))
    clock = types.SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda seconds: None)
    monkeypatch.setattr(sys.modules[__name__], "time", clock)


def _states(monkeypatch, first, then):
    """_state says `first` once (the check before the kill), then `then`, which may be a name or the real probe."""
    real, seen = _state, []

    def state(pid):
        seen.append(pid)
        return first if len(seen) == 1 else (real(pid) if then is None else then)

    monkeypatch.setattr(sys.modules[__name__], "_state", state)
    return seen


def _kill_raises(monkeypatch, error):
    def kill(pid, sig):
        raise error

    monkeypatch.setattr(os, "kill", kill)


@pytest.mark.parametrize("handle", ["open", "closed"])
def test_end_all_treats_a_process_that_ended_before_the_kill_as_stopped(tmp_path, monkeypatch, handle):
    # The race: the process is alive when checked and gone when killed. Windows reports that as access denied while a
    # handle to the ended process is still open, and as "parameter is incorrect" once none is; Linux as no such process.
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    pidfile = tmp_path / "pids"
    pidfile.write_text(str(child.pid), encoding="utf-8")
    if handle == "closed":
        del child
        gc.collect()
    seen = _states(monkeypatch, "alive", None)

    _end_all(pidfile)  # must not raise

    assert len(seen) >= 3  # the check said "alive" once, then the wait loop and the final check ran


def test_end_all_still_fails_for_a_process_that_is_really_still_running(tmp_path, monkeypatch):
    pidfile = tmp_path / "pids"
    pidfile.write_text("4242", encoding="utf-8")
    _states(monkeypatch, "alive", "alive")
    _kill_raises(monkeypatch, ProcessLookupError())  # the kill finds nothing, yet the process is reported alive
    _fast_clock(monkeypatch)

    with pytest.raises(AssertionError, match="still running"):
        _end_all(pidfile)


@pytest.mark.parametrize("kill", ["denied", "works"])
def test_end_all_never_takes_a_process_it_cannot_inspect_for_stopped(tmp_path, monkeypatch, kill):
    # The probe is denied after the first look (WinError 5 on Windows). Whether the kill is refused too or goes through,
    # "could not look" is not "gone": the clean-up must not return normally.
    pidfile = tmp_path / "pids"
    pidfile.write_text("4242", encoding="utf-8")
    _states(monkeypatch, "alive", "unknown")
    if kill == "denied":
        _kill_raises(monkeypatch, PermissionError(13, "Access is denied", None, 5))
    else:
        monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    _fast_clock(monkeypatch)

    with pytest.raises(PermissionError if kill == "denied" else AssertionError):
        _end_all(pidfile)


def test_end_all_lets_an_unlisted_error_escape_even_when_the_process_is_confirmed_gone(tmp_path, monkeypatch):
    pidfile = tmp_path / "pids"
    pidfile.write_text("4242", encoding="utf-8")
    _states(monkeypatch, "alive", "ended")
    _kill_raises(monkeypatch, OSError(errno.EIO, "Input/output error"))  # neither "no such process" nor a listed code

    with pytest.raises(OSError, match="Input/output error"):
        _end_all(pidfile)


@pytest.mark.skipif(os.name != "nt", reason="the access-denied and invalid-parameter codes are Windows errors")
def test_end_all_does_not_swallow_a_windows_error_while_the_process_is_still_alive(tmp_path, monkeypatch):
    pidfile = tmp_path / "pids"
    pidfile.write_text("4242", encoding="utf-8")
    _states(monkeypatch, "alive", "alive")
    _kill_raises(monkeypatch, PermissionError(13, "Access is denied", None, 5))

    with pytest.raises(PermissionError):
        _end_all(pidfile)


def test_the_probe_tells_running_and_ended_processes_apart():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert _state(child.pid) == "alive"
    finally:
        child.kill()
        child.wait()
    assert _state(child.pid) == "ended"
    del child
    gc.collect()


def test_the_probe_says_ended_for_an_id_that_the_process_list_shows_unused():
    unused = _proven_unused_pid()
    if unused is None:
        pytest.skip("no candidate id could be shown unused by the platform's process list")

    assert _state(unused) == "ended"  # no such process (WinError 87 / ProcessLookupError)


def test_an_id_that_is_in_use_is_never_taken_for_unused():
    listed = _listed_as_running(os.getpid())
    if listed is None:
        pytest.skip("the platform's process list cannot be read here")

    assert listed is True
    assert _proven_unused_pid([os.getpid()]) is None


@pytest.mark.parametrize(
    "answers,expected",
    [
        ([None, None, None], None),  # nothing could be read: no id is proven unused
        ([True, True, True], None),  # everything is in use
        ([True, None, True], None),  # in use or unknown, never absent
        ([None, False, True], 11),  # an earlier unknown is passed over, never taken
        ([True, None, False, False], 12),  # the first confirmed absence, not a later one
        ([False, None, None], 10),
        ([], None),
    ],
)
def test_the_selector_takes_only_a_confirmed_absence_never_an_unknown_answer(monkeypatch, answers, expected):
    ids = [10 + i for i in range(len(answers))]
    asked = []

    def listed(pid):
        asked.append(pid)
        return answers[ids.index(pid)]

    monkeypatch.setattr(sys.modules[__name__], "_listed_as_running", listed)

    assert _proven_unused_pid(ids) == expected
    if expected is not None:
        assert asked == ids[: ids.index(expected) + 1]  # it stops at the first confirmed absence


@pytest.mark.parametrize(
    "mounts,hidden",
    [
        ("proc /proc proc rw,nosuid,nodev,noexec,relatime 0 0\n", False),
        ("proc /proc proc rw,hidepid=2 0 0\n", True),
        ("proc /proc proc rw,hidepid=invisible,gid=100 0 0\n", True),
        ("proc /proc proc rw,hidepid=0 0 0\n", False),
        ("proc /proc proc rw,hidepid=off 0 0\n", False),
        ("proc /other proc rw,hidepid=2 0 0\nproc /proc proc rw,hidepid=1 0 0\nproc /proc proc rw 0 0\n", False),
        ("", False),
    ],
)
def test_a_proc_mounted_with_hidepid_is_recognised(mounts, hidden):
    assert _proc_mount_hides_processes(mounts) is hidden


def _fake_proc(tmp_path, mounts="proc /proc proc rw 0 0\n", live=()):
    (tmp_path / "mounts").write_text(mounts, encoding="utf-8")
    for pid in live:
        (tmp_path / str(pid)).mkdir()
    return str(tmp_path)


def test_proc_says_in_use_for_a_listed_id_and_unused_only_for_a_confirmed_absence(tmp_path):
    root = _fake_proc(tmp_path, live=[7])

    assert _listed_in_proc(7, root) is True
    assert _listed_in_proc(8, root) is False


def test_proc_says_nothing_when_an_entry_cannot_be_read(tmp_path, monkeypatch):
    root = _fake_proc(tmp_path, live=[7])
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if os.path.basename(str(path)) == "7":
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat)

    assert _listed_in_proc(7, root) is None


def test_proc_says_nothing_under_hidepid_or_without_a_mount_table(tmp_path):
    hidden = _fake_proc(tmp_path, mounts="proc /proc proc rw,hidepid=2 0 0\n")
    assert _listed_in_proc(8, hidden) is None  # absence proves nothing: other users' processes are not listed
    (tmp_path / "mounts").unlink()
    assert _listed_in_proc(8, hidden) is None


def _ps_answers(monkeypatch, returncode, stdout="", stderr=""):
    done = subprocess.CompletedProcess(["ps"], returncode, stdout, stderr)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: done)


@pytest.mark.parametrize(
    "returncode,stdout,stderr,expected",
    [
        (0, "  4000000\n", "", True),
        (0, "  4000000\n", "ps: warning: some entries were skipped\n", True),  # listed stays listed
        (1, "", "", False),  # the no-match answer
        (1, "", "ps: cannot read process table: Permission denied\n", None),  # a failed query, same exit code
        (0, "", "", None),
        (2, "", "", None),
    ],
)
def test_ps_tells_a_no_match_answer_from_a_failed_query(monkeypatch, returncode, stdout, stderr, expected):
    _ps_answers(monkeypatch, returncode, stdout, stderr)

    assert _listed_by_ps(4_000_000) is expected


def test_ps_that_cannot_run_says_nothing(monkeypatch):
    def run(*args, **kwargs):
        raise FileNotFoundError(errno.ENOENT, "ps")

    monkeypatch.setattr(subprocess, "run", run)

    assert _listed_by_ps(4_000_000) is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX: how os.kill(pid, 0) errors are read")
@pytest.mark.parametrize(
    "error,expected",
    [(PermissionError(errno.EPERM, "not permitted"), "alive"), (OSError(errno.EINVAL, "bad"), "unknown")],
)
def test_the_posix_probe_reads_a_permission_error_as_alive_and_any_other_error_as_unknown(monkeypatch, error, expected):
    _kill_raises(monkeypatch, error)

    assert _state(1) == expected


# --- #749: the clean-up asks the helpers to leave, waits, and reports; it never stops a process by its number ---------


@pytest.fixture
def no_stops(monkeypatch):
    """Every call that could stop a process is recorded instead of made, for the whole test. `os.kill` with signal 0
    only looks (the POSIX probe in `_state`) and goes through."""
    stops: list = []
    real_kill = os.kill

    def kill(pid, sig):
        if sig == 0:
            return real_kill(pid, sig)
        stops.append(("os.kill", pid, sig))

    monkeypatch.setattr(os, "kill", kill)
    if hasattr(os, "killpg"):
        monkeypatch.setattr(os, "killpg", lambda group, sig: stops.append(("os.killpg", group, sig)))
    if hasattr(signal, "pidfd_send_signal"):
        monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig, *rest: stops.append(("pidfd", fd, sig)))
    for name in ("terminate", "kill", "send_signal"):
        monkeypatch.setattr(subprocess.Popen, name, lambda self, *rest, _name=name: stops.append((_name, self.pid)))
    return stops


def _leave_file(pidfile: Path) -> Path:
    return pidfile.with_name(pidfile.name + ".leave")


def _states_by_pid(monkeypatch, states: dict) -> list:
    seen: list = []

    def state(pid):
        seen.append(pid)
        return states[pid]

    monkeypatch.setattr(sys.modules[__name__], "_state", state)
    return seen


def test_749_a_recorded_process_still_in_use_is_reported_and_never_stopped(tmp_path, monkeypatch, no_stops):
    # The number in the file may belong to an unrelated program by now: the clean-up asks and waits, and a number that
    # is still in use is reported, never stopped.
    pidfile = tmp_path / "pids"
    pidfile.write_text("4242\n", encoding="utf-8")
    _states_by_pid(monkeypatch, {4242: "alive"})
    _fast_clock(monkeypatch)

    with pytest.raises(AssertionError, match=r"4242 .*has not left.*it was not stopped"):
        _end_all(pidfile)

    assert no_stops == []
    assert _leave_file(pidfile).is_file()


def test_749_only_the_processes_that_have_not_left_are_reported(tmp_path, monkeypatch, no_stops):
    pidfile = tmp_path / "pids"
    pidfile.write_text("1111\n2222\n", encoding="utf-8")
    _states_by_pid(monkeypatch, {1111: "ended", 2222: "unknown"})  # "could not look" is never taken for ended
    _fast_clock(monkeypatch)

    with pytest.raises(AssertionError) as failed:
        _end_all(pidfile)

    assert "2222" in str(failed.value) and "1111" not in str(failed.value)
    assert no_stops == []


def test_749_a_leave_file_that_cannot_be_written_is_reported_after_the_wait(tmp_path, monkeypatch, no_stops):
    pidfile = tmp_path / "pids"
    pidfile.write_text("4242\n", encoding="utf-8")
    seen = _states_by_pid(monkeypatch, {4242: "ended"})
    real_write = Path.write_text

    def refused(self, *args, **kwargs):
        if self == _leave_file(pidfile):
            raise PermissionError(13, "injected: the leave file cannot be written")
        return real_write(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", refused)

    with pytest.raises(AssertionError, match="could not be written"):
        _end_all(pidfile)

    assert 4242 in seen and no_stops == []  # it still waited for the helper


def test_749_a_bad_row_in_the_number_file_is_reported_and_the_others_are_still_waited_for(
    tmp_path, monkeypatch, no_stops
):
    pidfile = tmp_path / "pids"
    pidfile.write_text("not-a-number\n4242\n", encoding="utf-8")
    seen = _states_by_pid(monkeypatch, {4242: "ended"})

    with pytest.raises(AssertionError, match="not-a-number"):
        _end_all(pidfile)

    assert 4242 in seen and no_stops == []


@pytest.mark.parametrize("mode", ["survivor-default-null", "writing"])
def test_749_a_real_helper_leaves_when_asked(model: Path, tmp_path: Path, no_stops, mode) -> None:
    # A real helper started by the stand-in, which has ended: only the leave file can end the helper early here.
    pidfile = tmp_path / "pids"
    subprocess.run(_argv(model, mode, pidfile), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    [pid] = _pids(pidfile)
    assert _state(pid) == "alive"

    _end_all(pidfile)

    assert _state(pid) == "ended" and no_stops == []


def _writer_argv(leave: Path) -> list[str]:
    """The stand-in's writer helper, taken from MODEL itself, with the leave file as its argument."""
    import ast

    tree = ast.parse(MODEL)
    values = {
        node.targets[0].id: node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
    }
    code = values["WRITER"].elts[2]
    if isinstance(code, ast.Name):  # the code is kept in a constant of its own
        code = values[code.id]
    return [sys.executable, "-c", ast.literal_eval(code), str(leave)]


def test_749_a_writer_stuck_on_a_full_pipe_still_leaves_when_asked(tmp_path: Path) -> None:
    # Condition 1 of the maintainers' read: a writer whose output pipe is full (the reading side is open, nobody reads)
    # is stuck in a write. It must still see the leave file and end within the clean-up's wait.
    leave = tmp_path / "leave"
    read_end, write_end = os.pipe()

    def fill() -> None:  # more than any pipe holds: this write blocks with the pipe full until the reader closes
        with contextlib.suppress(OSError):
            os.write(write_end, b"x" * (1 << 20))

    filler = threading.Thread(target=fill, daemon=True)
    filler.start()
    time.sleep(0.5)
    writer = subprocess.Popen(
        _writer_argv(leave), stdin=subprocess.DEVNULL, stdout=write_end, stderr=subprocess.DEVNULL
    )
    try:
        time.sleep(1.0)  # the writer has started and its first line is waiting behind the full pipe
        assert writer.poll() is None
        leave.write_text("leave\n", encoding="utf-8")
        deadline = time.monotonic() + 20.0

        def ended() -> bool:  # Windows: the look-only probe; POSIX: our own child is collected
            return _state(writer.pid) == "ended" if os.name == "nt" else writer.poll() is not None

        while not ended() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ended(), "the writer stuck on a full pipe did not leave when asked"
    finally:
        if writer.poll() is None:
            writer.kill()  # the test's own process object: allowed (#749's rule), and only after a failure
        writer.wait(timeout=30)
        os.close(read_end)
        os.close(write_end)
        filler.join(timeout=10)


class _Attempt(NamedTuple):
    """One bounded run of the wrapper. ``finished`` is taken right after the deadline, BEFORE any clean-up: a read
    that only a clean-up releases (it kills the survivor, which closes the pipe) is not finished. ``started`` and
    ``box["done_at"]`` are the monotonic times of the start and of the call's return, taken in the worker thread
    before any process is inspected or stopped."""

    worker: threading.Thread
    box: dict
    elapsed: float
    started: float
    finished: bool


LOADED_CEILING = 300.0  # a stand-in model that never reaches its end is still cut off, however slow the machine


def _ended_marker(pidfile: Path) -> Path:
    """The file the stand-in model writes when its own part of the turn is over (see MODEL)."""
    return pidfile.with_name(pidfile.name + ".finished")


def _attempt(call, ended: Path | None = None) -> _Attempt:
    """Run call in a thread; a wrapper still waiting is a failure, not a hang.

    With ``ended`` (the model's end marker) the HARD_TIMEOUT counts from the moment the model has ended, not from the
    start: starting the model and its helper processes can take longer than any fixed limit on a loaded machine, but
    once the model is done the wrapper has the full HARD_TIMEOUT to return, even if the marker came just before
    LOADED_CEILING. LOADED_CEILING applies only while the marker is absent: it cuts off a model that never gets there.
    Without a marker argument the limit counts from the start."""
    box: dict = {}

    def target() -> None:
        try:
            box["result"] = call()
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            box["error"] = exc
        finally:
            box["done_at"] = time.monotonic()

    worker = threading.Thread(target=target, daemon=True)
    started = time.monotonic()
    worker.start()
    limit, seen = started + (HARD_TIMEOUT if ended is None else LOADED_CEILING), False
    while worker.is_alive():
        now = time.monotonic()
        if ended is not None and not seen and ended.exists():
            seen, limit = True, now + HARD_TIMEOUT  # the full time after the end, however late it came
        if now >= limit:
            break
        worker.join(min(0.05, limit - now))
    finished = not worker.is_alive()
    return _Attempt(worker, box, time.monotonic() - started, started, finished)


def _bounded(call, ended: Path | None = None):
    attempt = _attempt(call, ended)
    return attempt.worker, attempt.box, attempt.elapsed


def _assert_completed_before_cleanup(attempt: _Attempt) -> None:
    """Cleanup must never turn a blocked read into a successful attempt."""
    assert attempt.finished, f"wrap was still reading {HARD_TIMEOUT:.0f} s after the model ended, taken before clean-up"
    assert "error" not in attempt.box, f"wrap raised: {attempt.box.get('error')!r}"


def test_completion_after_cleanup_cannot_manufacture_a_pass() -> None:
    attempt = _Attempt(threading.Thread(), {"result": 0, "done_at": 1.0}, 12.0, 0.0, False)
    with pytest.raises(AssertionError, match="taken before clean-up"):
        _assert_completed_before_cleanup(attempt)


def _run_plain(model: Path, mode: str, pidfile: Path, seen: list, cli: str = "codex") -> int:
    return run.run_wrapper(
        cli=cli,
        agent="worker",
        argv=_argv(model, mode, pidfile),
        render=False,
        min_interval=0.0,
        heartbeat_fn=lambda event, now: seen.append(event),
        restart_fn=lambda sig: None,
    )


def _finished_messages(seen: list) -> tuple[bool, list[str]]:
    texts = [((event.raw or {}).get("item") or {}).get("text") for event in seen]
    return any(event.type == EventType.TURN_FINISHED for event in seen), [t for t in texts if t]


@pytest.mark.parametrize("mode", [*SURVIVORS, CONTROL])
def test_plain_wrap_stops_waiting_after_the_grace_when_a_survivor_holds_the_pipe(
    model: Path, tmp_path: Path, mode: str, output_waits
) -> None:
    pidfile, seen = tmp_path / "pids.txt", []
    try:
        attempt = _attempt(lambda: _run_plain(model, mode, pidfile, seen), _ended_marker(pidfile))
        worker, box = attempt.worker, attempt.box
        survivors_alive = [pid for pid in _pids(pidfile) if _alive(pid)]
    finally:
        _end_all(pidfile)
        worker.join(10.0)
    _assert_completed_before_cleanup(attempt)
    output_waits.assert_bounded(mode)
    assert not worker.is_alive()
    assert box.get("result") == 0, box
    assert _finished_messages(seen) == (True, ["done"])
    assert len(survivors_alive) == 1, "the survivor is left running, not killed"


def _drive(store: Store, model: Path, mode: str, pidfile: Path, *, watchdog=None, cli: str = "codex"):
    def spawn(argv, stdin):  # the stand-in ignores the prompt, so none is written to it
        return run._ProcStream(
            _argv(model, mode, pidfile),
            None,
            watchdog=watchdog,
            watchdog_snapshot_fn=lambda: None,
            watchdog_kill_fn=lambda pids: [],
        )

    state = session.SessionState(cli=cli, claude_session_id="sid-1" if cli == "claude" else None)
    drive = run.make_drive(store, "beta", cli, state, [cli], spawn=spawn, clock=time.monotonic, render=False)
    return drive(
        {
            "id": "msg-1",
            "from": "alpha",
            "to": "beta",
            "kind": "question",
            "subject": "s",
            "body": "b",
            "correlation_id": "q-1",
            "request_id": "q-1",
            "broadcast_id": None,
            "meta": {"request_id": "q-1"},
        }
    )


@pytest.mark.parametrize("watchdog", [None, TurnWatchdogConfig(enabled=True)], ids=["plain-stream", "watchdog"])
@pytest.mark.parametrize("mode", [*SURVIVORS, CONTROL])
def test_loop_turn_stops_waiting_after_the_grace_when_a_survivor_holds_the_pipe(
    model: Path, tmp_path: Path, mode: str, watchdog, output_waits
) -> None:
    store = Store(tmp_path / "store")
    store.init(["alpha", "beta"])
    pidfile = tmp_path / "pids.txt"
    try:
        attempt = _attempt(lambda: _drive(store, model, mode, pidfile, watchdog=watchdog), _ended_marker(pidfile))
        worker, box = attempt.worker, attempt.box
        survivors_alive = [pid for pid in _pids(pidfile) if _alive(pid)]
    finally:
        _end_all(pidfile)
        worker.join(10.0)
    _assert_completed_before_cleanup(attempt)
    output_waits.assert_bounded(mode)
    assert not worker.is_alive()
    assert box.get("result") is not None and box["result"].ok is True, box
    assert len(survivors_alive) == 1, "the survivor is left running, not killed"


def test_plain_wrap_reads_a_handed_off_turn_to_its_end(model: Path, tmp_path: Path) -> None:
    """A launcher that hands the turn to a child and exits at once: its exit alone must not start the
    grace, or the turn would be cut off while the real model is still working."""
    pidfile, seen = tmp_path / "pids.txt", []
    try:
        worker, box, elapsed = _bounded(lambda: _run_plain(model, "handoff", pidfile, seen), _ended_marker(pidfile))
    finally:
        _end_all(pidfile)
        worker.join(10.0)
    assert not worker.is_alive(), "wrap was still waiting for end of output"
    assert box.get("result") == 0, box
    assert _finished_messages(seen) == (True, ["done"]), "the handed-off turn was cut short"
    assert elapsed >= SLOW


@pytest.mark.parametrize("how", ["plain", "loop"])
@pytest.mark.parametrize("cli", ["codex", "claude"])
def test_an_event_whose_type_is_a_list_or_an_object_is_ignored_as_on_master(
    model: Path, tmp_path: Path, cli: str, how: str
) -> None:
    """The end-of-run check reads a raw JSON value: a list or an object there must not raise."""
    pidfile, seen, mode = tmp_path / "pids.txt", [], f"odd-{cli}"
    if how == "plain":

        def call():
            return _run_plain(model, mode, pidfile, seen, cli=cli)
    else:
        store = Store(tmp_path / "store")
        store.init(["alpha", "beta"])

        def call():
            return _drive(store, model, mode, pidfile, cli=cli)

    try:
        worker, box, _elapsed = _bounded(call, _ended_marker(pidfile))
    finally:
        _end_all(pidfile)
        worker.join(10.0)
    assert "error" not in box, box
    assert box.get("result") == 0 if how == "plain" else box["result"].ok is True, box


@pytest.mark.parametrize("how", ["plain", "loop"])
def test_a_handed_off_claude_turn_is_read_past_its_tool_use_to_the_final_answer(
    model: Path, tmp_path: Path, how: str
) -> None:
    """Claude reports turn_finished for each assistant message, a tool-use one too. Only the final
    `result` ends the invocation, so a tool that runs longer than the grace must not end the read."""
    pidfile, seen = tmp_path / "pids.txt", []
    if how == "plain":

        def call():
            return _run_plain(model, "claude-handoff", pidfile, seen, cli="claude")
    else:
        store = Store(tmp_path / "store")
        store.init(["alpha", "beta"])

        def call():
            return _drive(store, model, "claude-handoff", pidfile, cli="claude")

    try:
        worker, box, elapsed = _bounded(call, _ended_marker(pidfile))
    finally:
        _end_all(pidfile)
        worker.join(10.0)
    assert not worker.is_alive(), "wrap was still waiting for end of output"
    assert elapsed >= SLOW, f"the read ended before the final answer ({elapsed:.2f} s)"
    if how == "plain":
        assert box.get("result") == 0, box
        assert any(event.text == "final answer" for event in seen), "the final answer was dropped"
    else:
        assert box["result"].ok is True, box


@pytest.mark.parametrize("how", ["plain", "loop", "loop-watchdog"])
def test_a_survivor_that_keeps_writing_does_not_keep_wrap_waiting(
    model: Path, tmp_path: Path, how: str, output_waits
) -> None:
    """The fixed grace ends the read even while the surviving helper keeps writing."""
    pidfile, seen = tmp_path / "pids.txt", []
    if how == "plain":

        def call():
            return _run_plain(model, "writing", pidfile, seen)
    else:
        store = Store(tmp_path / "store")
        store.init(["alpha", "beta"])
        watchdog = TurnWatchdogConfig(enabled=True) if how == "loop-watchdog" else None

        def call():
            return _drive(store, model, "writing", pidfile, watchdog=watchdog)

    try:
        attempt = _attempt(call, _ended_marker(pidfile))
        worker, box = attempt.worker, attempt.box
        survivors_alive = [pid for pid in _pids(pidfile) if _alive(pid)]
    finally:
        _end_all(pidfile)
        worker.join(10.0)
    _assert_completed_before_cleanup(attempt)
    output_waits.assert_bounded("writing")
    assert not worker.is_alive()
    assert box.get("result") == 0 if how == "plain" else box["result"].ok is True, box
    assert len(survivors_alive) == 1, "the writing survivor is left running, not stopped"


def test_the_last_lines_before_the_turn_end_are_kept(model: Path, tmp_path: Path, output_waits) -> None:
    pidfile, seen = tmp_path / "pids.txt", []
    try:
        attempt = _attempt(lambda: _run_plain(model, "burst-then-writing", pidfile, seen), _ended_marker(pidfile))
        worker, box = attempt.worker, attempt.box
    finally:
        _end_all(pidfile)
        worker.join(10.0)
    _assert_completed_before_cleanup(attempt)
    output_waits.assert_bounded("burst-then-writing")
    assert not worker.is_alive()
    assert box.get("result") == 0, box
    assert _finished_messages(seen) == (True, [f"line {i}" for i in range(3000)])


def _read_lines(model: Path, mode: str, pidfile: Path, settle: Path | None = None) -> tuple[bool, dict]:
    """Read the stand-in's output as the wrapper does, with the turn already finished.

    ``settle``: a file the stand-in writes last; it is waited for (at most LOADED_CEILING) before the stand-in is
    stopped and the pipe closed, so a helper that is still writing is not cut off by the test itself."""
    proc = subprocess.Popen(_argv(model, mode, pidfile), stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:

        def read_all():
            return list(run._iter_output_lines(proc, lambda: True))

        worker, box, _elapsed = _bounded(read_all, _ended_marker(pidfile))
        timed_out = worker.is_alive()
        limit = time.monotonic() + LOADED_CEILING
        while settle is not None and not settle.exists() and time.monotonic() < limit:
            time.sleep(0.05)
    finally:
        _end_all(pidfile)
        proc.wait(10.0)
        worker.join(10.0)  # never close a pipe under a reader that is still running
        proc.stdout.close()
    return timed_out, box


LATE_WINDOW = 1.0  # a line written this soon after the wrapper saw the exit must be kept (the grace is longer)
STALL = 0.5  # a separate process that went this long without ticking shows the machine was not scheduling it

# It writes the time every 50 ms, from a process of its own, so nothing the wrapper does in the test's process
# (a wait, a wait that holds the GIL) can stop it. Both sides read time.monotonic(), which is one system-wide clock.
#
# A test can stop it on purpose: while the file "<ticks file>.pause" exists, it does not tick. Plain file checks work
# the same on Windows, Linux and macOS; suspending a process needs a different call on each of them.
_TICKER = textwrap.dedent("""
    import os, sys, time
    pause = sys.argv[1] + ".pause"
    with open(sys.argv[1], "w") as out:
        while True:
            while os.path.exists(pause):
                time.sleep(0.01)
            out.write(repr(time.monotonic()) + chr(10))
            out.flush()
            time.sleep(0.05)
""")


def _longest_silence(times: list[float], start: float, end: float) -> float:
    """The longest time without a tick, counting only the part between start and end.

    A silence counts only once a tick has ended it: a silence that is still going on after the last tick is not
    counted (the ticker may be dead), so a caller that wants it counted waits for one more tick first."""
    pairs = zip(times, times[1:], strict=False)
    gaps = [min(later, end) - max(earlier, start) for earlier, later in pairs]
    return max([gap for gap in gaps if gap > 0], default=0.0)


class _Ticker:
    """A separate process that notes the time every 50 ms in a file.

    What it can show: if it stopped ticking while the wrapper's reader was going, the machine was not running
    processes (it is no wrapper code, so no pause in the wrapper can stop it). What it cannot show: that this
    test's own process was starved while the ticker was not. That case is not excused."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._proc: subprocess.Popen | None = None

    def __enter__(self) -> _Ticker:
        self._proc = subprocess.Popen(
            [sys.executable, "-c", _TICKER, str(self.path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return self

    def __exit__(self, *args) -> None:
        self._proc.kill()
        self._proc.wait(10.0)

    def pause(self) -> None:
        """Stop the ticks on purpose, until resume()."""
        Path(str(self.path) + ".pause").touch()

    def resume(self) -> None:
        Path(str(self.path) + ".pause").unlink(missing_ok=True)

    def times(self) -> list[float]:
        lines = self.path.read_text().split("\n")[:-1] if self.path.exists() else []  # the last line may be partial
        return [float(line) for line in lines]

    def require_baseline_tick(self, timeout: float = 30.0) -> None:
        """Wait for the ticker's first tick, so it is known to be running before the reader starts. Without it a stall
        from the start of the grace to a late first tick would not be seen (silence is measured between ticks). If
        no tick comes this FAILS, it does not skip: a skip could hide a broken ticker."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.times():
                return
            time.sleep(0.05)
        pytest.fail(
            f"the ticker process never ticked within {timeout:g} s: it is broken, or the machine is not running it"
        )

    def wait_for_tick_after(self, moment: float, timeout: float = 10.0) -> bool:
        """Wait until a tick at or after ``moment`` is on file. A ticker that was stalled over ``moment`` shows its
        silence only by ticking again, so stop it only after this. False: no such tick came in time."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ticks = self.times()
            if ticks and ticks[-1] >= moment:
                return True
            time.sleep(0.05)
        return False


def _read_late_record(path: Path) -> tuple[float, float]:
    """When the late helper began and finished writing its line (the stand-in's monotonic clock)."""
    began, finished = path.read_text().split()
    return float(began), float(finished)


def _skip_unless_the_grace_was_exercised(since: float | None, began_writing: float) -> None:
    """A kept line shows the grace works only if the helper began writing it after the wrapper saw the exit. A helper
    that was run before the OS reported the model's exit wrote while no grace was running, so even a grace of zero
    would have kept the line: that is no verdict, not a pass."""
    if since is None:
        pytest.skip("the wrapper never saw the exit: the grace was not exercised, no verdict")
    if began_writing < since:
        pytest.skip("the helper wrote before the wrapper saw the exit: the grace was not exercised, no verdict")


def test_output_still_arriving_after_the_model_exits_is_kept(model: Path, tmp_path: Path, output_waits) -> None:
    """Whether the helper really wrote within the grace is established, not assumed: the helper records when it
    wrote, on the same clock as the wrapper's grace. A missing line is no verdict on the wrapper in two cases only:
    the helper wrote it after LATE_WINDOW, or a separate ticker process, which nothing in the wrapper can stop, was
    silent for STALL while the reader was running (the machine was not running processes). A wrapper that pauses,
    even in a native call that holds the GIL, does not stop that process, so its dropped line fails the test."""
    pidfile = tmp_path / "pids.txt"
    wrote = Path(str(pidfile) + ".late")
    with _Ticker(tmp_path / "ticks.txt") as ticker:
        ticker.require_baseline_tick()  # the ticker runs before the reader does, so a stall at its start shows too
        timed_out, box = _read_lines(model, "late-tail", pidfile, settle=wrote)
        assert not timed_out
        if any('"late"' in line for line in box["result"]):
            (grace,) = output_waits.graces
            _skip_unless_the_grace_was_exercised(grace._since, _read_late_record(wrote)[0])
            return
        # A ticker stalled right up to the reader's end shows it only by ticking again: do not stop it before that.
        ticker.wait_for_tick_after(box["done_at"])
    assert wrote.exists(), "the helper never wrote its line"
    (grace,) = output_waits.graces
    assert grace._since is not None, "the grace never started"
    _judge_a_missing_line(grace._since, box["done_at"], _read_late_record(wrote)[1], ticker.times())


def _judge_a_missing_line(since: float, reader_ended: float, finished_writing: float, ticks: list[float]) -> None:
    """The verdict for a late line the reader did not return: a skip (no verdict on the wrapper) or a failure."""
    delay = finished_writing - since
    silent = _longest_silence(ticks, since, reader_ended)
    if delay > LATE_WINDOW:
        pytest.skip(f"the helper wrote {delay:.2f} s after the wrapper saw the exit: no verdict on the wrapper")
    if silent > STALL:
        pytest.skip(f"the machine did not run the ticker process for {silent:.2f} s: no verdict on the wrapper")
    pytest.fail(f"output written {delay:.2f} s after the exit was dropped; the ticker process ran throughout")


def test_the_grace_does_not_start_while_the_model_is_still_running(model: Path, tmp_path: Path) -> None:
    timed_out, box = _read_lines(model, "quiet-then-tail", tmp_path / "pids.txt")
    assert not timed_out
    assert any('"tail"' in line for line in box["result"]), "the read ended before the model exited"


def test_a_last_line_without_a_newline_is_kept_when_the_grace_ends(model: Path, tmp_path: Path) -> None:
    timed_out, box = _read_lines(model, "partial-survivor", tmp_path / "pids.txt")
    assert not timed_out, "the read was still waiting for end of output"
    assert box["result"][-1] == "partial"


FD_SETSIZE = 1024  # select.select refuses a descriptor at or above this


@pytest.mark.skipif(os.name == "nt", reason="POSIX descriptor numbers; Windows checks the pipe with PeekNamedPipe")
def test_plain_wrap_reads_a_turn_whose_pipe_descriptor_is_above_fd_setsize(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import resource

    need = FD_SETSIZE + 64
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    raise_soft = soft != resource.RLIM_INFINITY and soft < need
    if raise_soft and hard != resource.RLIM_INFINITY and hard < need:
        pytest.skip(f"RLIMIT_NOFILE allows only {hard} open descriptors; this test needs {need}")
    real_read, pipe_fds = run._read_ready_pipe_chunk, []

    def reading(pipe):
        pipe_fds.append(pipe.fileno())
        return real_read(pipe)

    monkeypatch.setattr(run, "_read_ready_pipe_chunk", reading)
    pidfile, seen, fillers, worker = tmp_path / "pids.txt", [], [], None
    if raise_soft:
        resource.setrlimit(resource.RLIMIT_NOFILE, (need, hard))
    try:
        while not fillers or fillers[-1] < FD_SETSIZE + 8:  # every lower number taken: the pipe gets a higher one
            fillers.append(os.open(os.devnull, os.O_RDONLY))
        worker, box, _elapsed = _bounded(lambda: _run_plain(model, CONTROL, pidfile, seen), _ended_marker(pidfile))
    finally:
        for fd in fillers:
            os.close(fd)
        _end_all(pidfile)
        if worker is not None:
            worker.join(10.0)
        if raise_soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert pipe_fds and min(pipe_fds) >= FD_SETSIZE, f"the pipe got descriptor(s) {set(pipe_fds)}: nothing proven"
    assert not worker.is_alive(), "wrap was still waiting for end of output"
    assert box.get("result") == 0, box
    assert _finished_messages(seen) == (True, ["done"])
