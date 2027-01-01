"""#255. The program the wrapper started can exit before its worker does."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from agenttalk import cli, doctor, web
from agenttalk import store as processes
from agenttalk import wrapper_runtime as wr
from agenttalk.wrapper import run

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
def test_turn(store, turn, monkeypatch, capsys, case, state, words):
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
    keys = {"state", "text"}
    if state == "running":
        keys.update(("started_at", "last_progress_at"))
    assert set(facts) == keys

    args = ["--root", str(store.root), "status"]
    assert cli.main([*args, "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert cli.main(args) == 0
    assert words in capsys.readouterr().out
    checks = doctor._check_heartbeats(store)
    heartbeat = next(check for check in checks if check.name == "heartbeat.alpha")
    assert heartbeat.data == {"turn_facts": facts}
    assert heartbeat.status == next(check.status for check in checks if check.name == "heartbeat.beta")
    report = doctor.Report("test", "test", str(store.root), checks=checks)
    cli._render_doctor_human(report)
    assert words in capsys.readouterr().out
    page = web.build_state([web.RootDescriptor(store, "test")])["roots"][0]
    for view in (status, page):
        agents = {a["name"]: a for a in view["agents"]}
        assert agents["alpha"]["turn_facts"] == facts
        assert "turn_facts" not in agents["beta"]
        assert agents["alpha"]["health"] | {"agent": "beta"} == agents["beta"]["health"] | {"agent": "beta"}
    assert writer.path.read_bytes() == before


def test_windows_exit_matches_the_saved_start_despite_rounding(store, turn):
    writer, tokens, live = turn
    created = 133801888840000009
    saved_start = "2025-01-01T07:08:04.000002Z"
    tokens[102] = saved_start
    writer.starting(message_id="first")
    writer.active(102)
    writer.launcher_exited(102, saved_start, str(created), str(created + 20000), turn_generation=1)
    live[102] = processes.PROC_DEAD
    tokens.pop(102)
    view, facts = wr.observe_turn(store.state_dir, "alpha")
    assert view["record"]["cli_launcher_lifetime"]["creation_filetime"] == str(created)
    assert facts == {"state": "ended", "text": ENDED}


def test_windows_exit_with_a_number_that_is_slightly_wrong_stays_unknown(store, turn):
    writer, tokens, live = turn
    number = str(CREATED + 20)  # two microseconds after the saved whole-second start, the size of the rounding slip
    writer.starting(message_id="first")
    writer.active(102)
    writer.launcher_exited(102, START, number, str(CREATED + 20000), turn_generation=1)
    live[102] = processes.PROC_DEAD
    tokens.pop(102)
    view, facts = wr.observe_turn(store.state_dir, "alpha")
    assert view["record"]["cli_launcher_lifetime"]["creation_filetime"] == number
    assert facts == {"state": "unknown", "text": UNKNOWN}


@pytest.mark.skipif(not shutil.which("node"), reason="node not available")
def test_both_console_renderers():
    script = Path(__file__).with_name("console_turn_facts.mjs")
    subprocess.run(["node", str(script)], input=json.dumps(CASES), check=True, text=True, timeout=20)


def test_overlapping_page_reads_share_only_the_current_project(store, tmp_path, monkeypatch):
    entered = threading.Event()
    joined = threading.Event()
    calls = []
    other = processes.Store(tmp_path / "other")

    def observe(path, name):
        calls.append((path, name))
        if path == store.state_dir and not joined.is_set():
            entered.set()
            assert joined.wait(10)
        return {}, {"text": str(path)}

    class JoiningFuture(web.Future):
        def result(self):
            if not self.done():
                joined.set()
            return super().result(timeout=10)

    monkeypatch.setattr(web, "Future", JoiningFuture)
    monkeypatch.setattr(wr, "observe_turn", observe)
    agents = [{"name": "alpha"}]
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(web._page_turns, store, agents)
        assert entered.wait(10)
        separate = pool.submit(web._page_turns, other, agents)
        assert separate.result(5)["alpha"]["text"] == str(other.state_dir)
        second = pool.submit(web._page_turns, processes.Store(store.root), agents)
        assert first.result(12) == second.result(12)
    assert calls == [(store.state_dir, "alpha"), (other.state_dir, "alpha")]
    web._page_turns(store, agents)
    assert calls.count((store.state_dir, "alpha")) == 2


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


@pytest.mark.parametrize("behind,at_start,at_end", [(0.0156, "running", "ended"), (0.05, "unknown", "unknown")])
def test_a_clock_one_step_behind_does_not_hide_the_program(store, turn, behind, at_start, at_end):
    _, tokens, live = turn
    now = [NOW - behind]
    writer = wr.WrapperRuntimeWriter(store.state_dir, "alpha", "stepped", wrapper_pid=101, clock=lambda: now[0])
    writer.starting(message_id="first")
    writer.active(102, START)
    assert wr.observe_turn(store.state_dir, "alpha")[1]["state"] == at_start
    now[0] += 0.002  # the program ends 2 ms after its start
    writer.launcher_exited(102, START, str(CREATED), str(CREATED + 20000), turn_generation=1)
    live[102] = processes.PROC_DEAD
    tokens.pop(102)
    assert wr.observe_turn(store.state_dir, "alpha")[1]["state"] == at_end


def test_worker_reports_after_parent_exits(store, tmp_path):
    writer = wr.WrapperRuntimeWriter(store.state_dir, "alpha", "live")
    if not writer.wrapper_start:
        pytest.skip("this system cannot identify a running process by its start")
    writer.starting(message_id="handover")
    flag = tmp_path / "continue"
    worker = ("import pathlib,sys,time\n"
              "for _ in range(500):\n"
              "    if pathlib.Path(sys.argv[1]).exists(): print('progress'); break\n"
              "    time.sleep(.02)")
    parent = ("import subprocess,sys; sys.stdin.readline(); "
              "subprocess.Popen([sys.executable, '-c', *sys.argv[1:]])")
    with subprocess.Popen([sys.executable, "-c", parent, worker, str(flag)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        active = writer.active(process.pid)
        observer = run._start_windows_launcher_exit_observer(
            process, active["cli_launcher_start"], turn_generation=1, publish=writer.launcher_exited)
        assert wr.observe_turn(store.state_dir, "alpha")[1]["state"] == "running"
        process.stdin.write("go\n")
        process.stdin.flush()
        assert process.wait(timeout=10) == 0
        if sys.platform == "win32":
            observer.join(timeout=10)
            assert wr.read_runtime(store.state_dir, "alpha")["record"]["cli_launcher_lifetime"]
        assert wr.observe_turn(store.state_dir, "alpha")[1]["text"] == ENDED
        flag.touch()
        assert process.communicate(timeout=15)[0].strip() == "progress"
    writer.progress()
    assert wr.observe_turn(store.state_dir, "alpha")[1]["text"] == ENDED
    writer.terminal("success")
    assert wr.observe_turn(store.state_dir, "alpha")[1]["text"] == "Finished"
