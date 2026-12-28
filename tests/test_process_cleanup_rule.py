"""#859: the process-stopping rule of #749, for every test file that cleans up processes it started.

A process the test started itself and still holds as a process object may be stopped through that object: the object
holds the process, so its number cannot be handed to another program meanwhile. A process known only by a number, from
a file or a log, is asked to leave and waited for; it is never stopped, because by then the number may belong to an
unrelated program.
"""

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
FILES = [
    "test_wrapper_exit_grace.py",
    "test_wrapper_startup_timeout.py",
    "test_gateway_port_guard.py",
    "test_supervisor.py",
    "test_supervisor_spawn_seam.py",
    "test_ovh_gateway_lifecycle_integration.py",
    "test_ovh_gateway_service.py",
    "process_test_helpers.py",  # the module every clean-up now goes through
    "test_process_test_helpers.py",
]
# Each way of stopping a process by its number. `os.kill(pid, 0)` only looks and is not one of them; a fake named
# `TerminateProcess` (a method definition) is not a call, and neither is a stand-in `function Stop-Process`.
STOP_BY_NUMBER = [
    ("os.kill with a real signal", re.compile(r"\bos\.kill\((?![^)]*,\s*0\s*\))")),
    ("os.killpg", re.compile(r"\bos\.killpg\(")),
    ("a pidfd signal", re.compile(r"\bpidfd_send_signal\(")),
    ("taskkill", re.compile(r"\btaskkill\b", re.IGNORECASE)),
    ("Stop-Process", re.compile(r"(?<!function )\bStop-Process\b", re.IGNORECASE)),
    ("TerminateProcess", re.compile(r"(?<!def )\bTerminateProcess\(")),
    ("psutil.Process", re.compile(r"\bpsutil\.Process\(")),
    ("GetProcessById", re.compile(r"\bGetProcessById\(", re.IGNORECASE)),
    ("a kill command", re.compile(r"""\[\s*["'](?:/bin/)?kill["']""")),
]


@pytest.mark.parametrize("name", FILES)
def test_no_test_stops_a_process_by_a_number(name):
    hits = [
        f"{name}:{number}: {what}: {line.strip()}"
        for number, line in enumerate((TESTS / name).read_text(encoding="utf-8").splitlines(), 1)
        if not line.lstrip().startswith("#")
        for what, pattern in STOP_BY_NUMBER
        if pattern.search(line)
    ]
    assert not hits, "a process known only by its number is stopped:\n" + "\n".join(hits)


@pytest.mark.parametrize(
    "line",
    [
        "os.kill(pid, signal.SIGTERM)",
        "os.killpg(group, 9)",
        "signal.pidfd_send_signal(fd, 15)",
        'subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"])',
        '"Stop-Process -Id $child.Id -Force"',
        '"Stop-Process 4242"',
        '"Stop-Process -InputObject (Get-Process -Id 4242)"',
        "kernel.TerminateProcess(handle, 1)",
        "psutil.Process(pid).kill()",
        '"[System.Diagnostics.Process]::GetProcessById(4242).Kill()"',
        'subprocess.run(["kill", "-9", str(pid)])',
    ],
)
def test_each_way_of_stopping_by_number_is_caught(line):
    assert any(pattern.search(line) for _what, pattern in STOP_BY_NUMBER), line


@pytest.mark.parametrize(
    "line",
    [
        "os.kill(pid, 0)",  # only looks
        "child.kill()",  # the test's own process object
        '"  if ($child -and -not $child.HasExited) { $child.Kill() }",',
        '"function Stop-Process { param($Id, $InputObject, [switch]$Force) }"',  # a stand-in in a test
        "    def TerminateProcess(self, handle, code):  # noqa: N802",  # a fake
        "kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]",
    ],
)
def test_a_held_object_a_look_and_a_stand_in_are_not_stops_by_number(line):
    assert not any(pattern.search(line) for _what, pattern in STOP_BY_NUMBER), line


@pytest.fixture
def stops_by_number(monkeypatch):
    """Every way of stopping a process by its number is recorded instead of made. `os.kill` with signal 0 only looks
    and goes through; so does every subprocess call that is not a taskkill or a Stop-Process."""
    stops: list = []
    real_kill, real_run = os.kill, subprocess.run

    def kill(pid, sig):
        if sig == 0:
            return real_kill(pid, sig)
        stops.append(("os.kill", pid, sig))

    def run(args, *rest, **kwargs):
        text = " ".join(map(str, args)) if isinstance(args, (list, tuple)) else str(args)
        if re.search(r"taskkill|Stop-Process", text, re.IGNORECASE):
            stops.append(("subprocess", text))
            return subprocess.CompletedProcess(args, 0, "", "")
        return real_run(args, *rest, **kwargs)

    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(subprocess, "run", run)
    if hasattr(os, "killpg"):
        monkeypatch.setattr(os, "killpg", lambda group, sig: stops.append(("os.killpg", group, sig)))
    if hasattr(signal, "pidfd_send_signal"):
        monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig, *more: stops.append(("pidfd", fd, sig)))
    return stops


# A helper that writes its number (with its line ending) and then looks ten times a second for the file that asks it
# to leave: the number file's name plus ".leave". It ends by itself after about 60 s at the latest.
HELPER = (
    "import os, sys, time\n"
    "open(sys.argv[1], 'w').write(str(os.getpid()) + '\\n')\n"
    "for _ in range(600):\n"
    "    if os.path.exists(sys.argv[1] + '.leave'):\n"
    "        break\n"
    "    time.sleep(0.1)\n"
)
# Started through a launcher that ends at once, so the helper is not this test's own child: like the helpers the real
# clean-ups wait for, the test knows it only by the number in its file.
LAUNCHER = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]])"


def _start_helper(tmp_path: Path) -> tuple[Path, int]:
    pid_file = tmp_path / "helper.pid"
    subprocess.run([sys.executable, "-c", LAUNCHER, HELPER, str(pid_file)], check=True, timeout=60)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        text = pid_file.read_text(encoding="utf-8") if pid_file.exists() else ""
        if text.endswith("\n"):
            return pid_file, int(text)
        time.sleep(0.05)
    raise AssertionError("the helper never wrote its number")


def _clean_up_with(clean_up, tmp_path, stops_by_number):
    pid_file, _pid = _start_helper(tmp_path)
    try:
        clean_up(pid_file)
        assert stops_by_number == []
    finally:
        pid_file.with_name(pid_file.name + ".leave").write_text("leave\n", encoding="utf-8")  # never by its number


def test_the_lingering_process_clean_up_asks_and_waits_and_never_stops(tmp_path, stops_by_number):
    import test_wrapper_startup_timeout as module

    _clean_up_with(module._stop_lingering, tmp_path, stops_by_number)


def test_the_leftover_listener_clean_up_asks_and_waits_and_never_stops(tmp_path, stops_by_number):
    import test_gateway_port_guard as module

    _clean_up_with(module._stop_listener, tmp_path, stops_by_number)
