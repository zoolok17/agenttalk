"""#255. The program the wrapper started can exit before its worker does."""
from __future__ import annotations

import subprocess
import sys

import pytest

from agenttalk import store as processes
from agenttalk import wrapper_runtime as wr

WRAPPER = "2025-01-01T07:08:00.000000Z"
START = "2025-01-01T07:08:04.000000Z"
NOW = 1735715284
CREATED = (NOW + 11644473600) * 10_000_000
UNKNOWN = "Cannot tell whether the AI program is running"
ENDED = ("The program agenttalk started has ended. "
         "Cannot tell whether another one goes on with the work.")
RUNNING = "AI program running since 07:08:04 UTC, "
CASES = [
    ("quiet", "running", RUNNING + "no progress reported yet"),
    ("progress", "running", RUNNING + "last progress 07:08:06 UTC"),
    ("ticks", "running", "AI program running, start time unknown, last progress 07:08:06 UTC"),
    ("dead", "ended", ENDED),
    ("zombie", "ended", ENDED),
    ("handover", "ended", ENDED),
    ("starting", "starting", "Starting, no progress reported yet"),
    ("idle", "waiting", "Waiting"),
    ("success", "finished", "Finished"),
    ("after", "waiting", "Waiting, last turn finished"),
    *((case, "unknown", UNKNOWN) for case in (
        "mac", "missing", "reused", "old-wrapper", "dead-wrapper", "uncertain",
        "conflict", "wrong-exit", "failure", "broken", "failed-turn",
    )),
]


@pytest.fixture
def turn(store, monkeypatch):
    tokens = {101: WRAPPER, 102: START}
    live = {101: processes.PROC_ALIVE, 102: processes.PROC_ALIVE}
    monkeypatch.setattr(processes, "_process_start_token", tokens.get)
    monkeypatch.setattr(processes, "_process_liveness", lambda pid: live.get(pid, processes.PROC_UNKNOWN))
    monkeypatch.setattr(wr, "_linux_exited", lambda pid: False)
    writer = wr.WrapperRuntimeWriter(store.state_dir, "alpha", "wrapper-1", wrapper_pid=101,
                                     clock=lambda: NOW + 2)
    return writer, tokens, live


@pytest.mark.parametrize("case,state,words", CASES)
def test_turn(store, turn, monkeypatch, case, state, words):
    writer, tokens, live = turn
    writer.idle()
    if case != "idle":
        writer.starting(message_id="first")
        if case in ("ticks", "zombie"):
            monkeypatch.setattr(wr, "_linux_exited", lambda pid: case == "zombie" and pid == 102)
            tokens[101], tokens[102] = ("linux:" + "a" * 32 + ":" + tick for tick in ("111", "222"))
            writer = wr.WrapperRuntimeWriter(store.state_dir, "alpha", "linux", wrapper_pid=101,
                                             clock=lambda: NOW + 2)
            writer.starting(message_id="linux")
        if case != "starting":
            writer.active(102, None if case == "missing" else tokens[102])
    if case in ("progress", "ticks"):
        writer.progress()
    if case in ("handover", "conflict", "wrong-exit", "success", "after"):
        writer.launcher_exited(102, START, str(CREATED + (10000 if case == "wrong-exit" else 0)),
                               str(CREATED + 20000), turn_generation=1)
    if case in ("dead", "handover", "wrong-exit", "success", "after"):
        live[102] = processes.PROC_DEAD
        tokens.pop(102)
    if case == "handover":
        writer.progress()
    if case in ("success", "after"):
        writer.terminal("success")
        if case == "after":
            writer.idle()
    if case == "failed-turn":
        writer.terminal("failed")
    if case == "mac":
        monkeypatch.setattr(processes, "_process_start_token", lambda pid: None)
    if case == "reused":
        tokens[102] = START.replace(".000000", ".000500")
    if case == "old-wrapper":
        tokens[101] = WRAPPER.replace(".000000", ".000001")
    if case == "dead-wrapper":
        live[101] = processes.PROC_DEAD
    if case == "uncertain":
        live[102] = processes.PROC_UNKNOWN
    if case == "broken":
        writer.path.write_bytes(b"{")
    if case == "failure":
        def fail(pid):
            raise OSError("probe failed")
        monkeypatch.setattr(processes, "_process_start_token", fail)
    before = writer.path.read_bytes()
    _, facts = wr.observe_turn(store.state_dir, "alpha")
    assert facts["state"] == state
    assert facts["text"] == words
    assert writer.path.read_bytes() == before


def test_zombie_even_with_parentheses_in_name(monkeypatch):
    monkeypatch.setattr(wr.Path, "read_bytes", lambda self: b"102 (some ) name) Z 101 ...")
    assert wr._linux_exited(102)


def test_same_second_restart_during_probe(store, turn, monkeypatch):
    writer, tokens, _ = turn
    writer.starting(message_id="first")
    writer.active(102)
    writer.progress()

    def restart(pid):
        if pid == 102:
            writer.starting(message_id="retry")
        return tokens[pid]

    monkeypatch.setattr(processes, "_process_start_token", restart)
    assert wr.observe_turn(store.state_dir, "alpha")[1]["text"] == UNKNOWN
    assert wr.observe_turn(store.state_dir, "alpha")[1]["state"] == "starting"
    tokens[102] = START.replace(".000000", ".018287")
    monkeypatch.setattr(processes, "_process_start_token", tokens.get)
    writer.active(102)
    assert writer.launcher_exited(102, START, str(CREATED), str(CREATED + 100), turn_generation=1) is None
    facts = wr.observe_turn(store.state_dir, "alpha")[1]
    assert facts["started_at"] == tokens[102]
    assert facts["last_progress_at"] is None


def test_worker_reports_after_parent_exits(store, turn, tmp_path):
    writer, tokens, live = turn
    writer.starting(message_id="handover")
    flag = tmp_path / "continue"
    worker = ("import pathlib,sys,time\n"
              "for _ in range(500):\n"
              "    if pathlib.Path(sys.argv[1]).exists(): print('progress'); break\n"
              "    time.sleep(.02)")
    parent = "import subprocess,sys; subprocess.Popen([sys.executable, '-c', *sys.argv[1:]])"
    with subprocess.Popen([sys.executable, "-c", parent, worker, str(flag)],
                          stdout=subprocess.PIPE, text=True) as process:
        pid = process.pid
        writer.active(pid, START)
        assert process.wait(timeout=10) == 0
        live[pid] = processes.PROC_DEAD
        tokens.pop(pid, None)
        writer.launcher_exited(pid, START, str(CREATED), str(CREATED + 100), turn_generation=1)
        assert wr.observe_turn(store.state_dir, "alpha")[1]["text"] == ENDED
        flag.touch()
        assert process.communicate(timeout=15)[0].strip() == "progress"
    writer.progress()
    assert wr.observe_turn(store.state_dir, "alpha")[1]["text"] == ENDED
    writer.terminal("success")
    assert wr.observe_turn(store.state_dir, "alpha")[1]["text"] == "Finished"
