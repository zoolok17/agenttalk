"""Looking at processes, and cleaning up after them, in tests (#749, #859).

The rule: a process the test started itself and still holds as a process object may be stopped through that object (the
object holds the process, so its number cannot be handed to another program meanwhile). A process known only by a
number, from a file or a log, is asked to leave and waited for; it is never stopped, because by then the number may
belong to an unrelated program. `state` only looks and says "ended" only on positive evidence, so a number handed on can
at worst cause a false report, never a wrong stop.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path

LEAVE_WAIT = 20.0  # one shared deadline for every process of a clean-up to show that it has ended
HELPER_LIFETIME = 120.0  # a helper that is asked to leave also ends by itself after at most this long
ENDS_BY_ITSELF = "it ends by itself within its fixed lifetime"


def wait_for_leave_lines(leave: str, *, lifetime: float = HELPER_LIFETIME, step: float = 0.02) -> list[str]:
    """Python lines for a test helper's main loop. `leave` is the name of a `Path` in the helper's own code: the loop
    looks for that file every `step` seconds and ends when it appears, or after `lifetime` seconds at the latest, so a
    helper that misses its signal still ends by itself (#749, #859)."""
    return [
        f"for _ in range({max(1, round(lifetime / step))}):",
        f"    if {leave}.exists():",
        "        break",
        f"    time.sleep({step})",
    ]


def state(pid: int) -> str:
    """ "alive", "ended" or "unknown". A process counts as ended only on positive evidence; a probe that could not
    look (access denied, a failed query) says "unknown", and a clean-up never takes that for ended."""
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
        os.kill(pid, 0)  # signal 0 sends nothing: it only asks whether the process exists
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


def read_pid_file(path: Path) -> int | None:
    """The number a helper wrote to `path` with its line ending, or None while it has not written one completely: a
    missing or empty file, or digits without their line ending (still being written), is "not started yet"."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    row = text.strip()
    return int(row) if text.endswith("\n") and row.isdigit() else None


def _ask(leave_file: Path | None, problems: list[str]) -> None:
    if leave_file is None:
        return
    try:
        Path(leave_file).write_text("leave\n", encoding="utf-8")
    except OSError as exc:
        problems.append(f"the 'please leave' file {leave_file} could not be written ({exc})")


def ask_wait_report(
    pids: Iterable[int],
    leave_file: Path | None,
    *,
    problems: Iterable[str] = (),
    wait: float = LEAVE_WAIT,
    look: Callable[[int], str] = state,
    clock=time,
    what: str = "started by the test",
    then: str = ENDS_BY_ITSELF,
) -> None:
    """Ask the processes to leave (by writing `leave_file`, which each of them looks for), wait until each one shows
    that it has ended, and fail the test for any that has not, with its number. Nothing is ever stopped: a process that
    has not left is reported, together with `then`, what becomes of it (by default it ends by itself within its fixed
    lifetime; a caller whose process has no such cap says what is true for it instead). `problems` found earlier (an
    unreadable row of a number file, for example) are reported with it."""
    found = list(problems)
    _ask(leave_file, found)
    waiting = set(pids)
    deadline = clock.monotonic() + wait
    while waiting:
        waiting = {pid for pid in waiting if look(pid) != "ended"}
        if not waiting or clock.monotonic() >= deadline:
            break
        clock.sleep(0.05)
    found += [
        f"process {pid} {what} has not left within {wait:.0f} s (it looks {look(pid)}); it was not stopped, and {then}"
        for pid in sorted(waiting)
    ]
    assert not found, "; ".join(found)


def ask_wait_report_for_pid_file(
    pid_file: Path,
    leave_file: Path,
    *,
    wait: float = LEAVE_WAIT,
    look: Callable[[int], str] = state,
    clock=time,
    what: str = "started by the test",
) -> None:
    """For a helper that writes its own number to `pid_file` once it runs. The leave file is written first, so a helper
    that starts late leaves at its first look. Then its number is waited for, read again while the file is empty or half
    written, and then the helper itself (see `ask_wait_report`). No file, or an empty one, by the end of the wait means
    the helper never started: nothing is left to wait for. A complete row that is not a number is reported, and so is a
    row still without its line ending: the helper may have started and stalled while writing it, so its exit is unknown.
    That report names the test, the file and the length of the row, and no number is taken from it."""
    problems: list[str] = []
    _ask(leave_file, problems)
    deadline = clock.monotonic() + wait
    pid = read_pid_file(pid_file)
    while pid is None and clock.monotonic() < deadline:
        clock.sleep(0.05)
        pid = read_pid_file(pid_file)
    if pid is None and Path(pid_file).exists():
        text = Path(pid_file).read_text(encoding="utf-8")
        if text.endswith("\n") and text.strip():
            problems.append(f"the process number file {pid_file} holds {text.strip()!r}, not a process number")
        elif text and not text.endswith("\n"):
            test = os.environ.get("PYTEST_CURRENT_TEST", "this test").split(" ")[0]
            problems.append(
                f"in {test}, the process number file {pid_file} still holds an incomplete row ({len(text)} characters "
                f"without a line ending) after {wait:.0f} s: its helper may have started, its exit is unknown, and no "
                "number was taken from it"
            )
    ask_wait_report([] if pid is None else [pid], None, problems=problems, wait=wait, look=look, clock=clock, what=what)
