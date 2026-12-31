"""#497. The only process playing a model in these tests is a small Python program."""

from datetime import datetime, timezone
import json
import re
import sys
import threading
import time
from unittest.mock import Mock

import pytest
import test_supervisor as supervisor
from test_attention import _disp

from _wrap_loop import run_wrapped_loop
from agenttalk import attention, cli, health, overview, supervisor as sup
from agenttalk.store import Store
from agenttalk.wrapper import run, session, turn_watchdog
from agenttalk.wrapper.health import WrapperHealthWriter
from agenttalk.wrapper.turn_watchdog import TurnWatchdogConfig

_MODEL = """
import os, pathlib, sys, time
folder, mode, draft = sys.argv[1:4]
folder = pathlib.Path(folder)
def wait(name):
    end = time.monotonic() + 45
    while not (folder / name).exists():
        if time.monotonic() > end:
            sys.exit(99)
        time.sleep(.02)

(folder / "alive").write_text(str(os.getpid()))
if mode == "early":
    print(" ", end="", flush=True)
if mode in ("blocked", "early"):
    wait("read")
sys.stdin.read()
(folder / "sent").touch()
pathlib.Path(draft).write_text("unfinished", encoding="utf-8")
if mode != "early":
    wait("answer")
    print(" ", end="", flush=True)
wait("finish")
print('{"type":"thread.started","thread_id":"t-1"}')
print('{"type":"turn.started"}')
pathlib.Path(draft).write_text("real answer", encoding="utf-8")
print('{"type":"item.completed","item":{"type":"agent_message","text":"done"}}')
print('{"type":"turn.completed"}')
"""


def until(predicate):
    end = time.monotonic() + 12
    while not predicate():
        assert time.monotonic() < end, "Timed out waiting for the stand-in or its health report"
        time.sleep(.03)


@pytest.mark.parametrize("mode", ["blocked", "silent", "early", "quick"])
def test_startup(tmp_path, monkeypatch, capsys, mode):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_role("alpha", "lead")
    store.send(sender="alpha", recipient="beta", kind="question", body="test?", meta={"request_id": "question"})
    startup_seconds = 1 if mode in ("blocked", "silent") else 4
    monkeypatch.setattr(run, "STARTUP_SECONDS", startup_seconds)
    monkeypatch.setattr(run, "STARTUP_REFRESH", .1)
    monkeypatch.setattr("agenttalk.wrapper_runtime.process_start_token", lambda pid: None)
    launches, reports, results = [], [], []
    write = store.write_health

    def record(agent, snapshot):
        write(agent, snapshot)
        if snapshot.get("reason_code") == "startup_unconfirmed":
            reports.append(snapshot)

    monkeypatch.setattr(store, "write_health", record)
    make_drive = run.make_drive  # the shared helper replaces this factory while the loop runs

    def drive(message):
        launches.append(message["id"])
        argv = [sys.executable, "-c", _MODEL, str(tmp_path), mode, message["reply_draft"]["path"]]
        model = make_drive(
            store, "beta", "codex", session.SessionState(cli="codex"), argv,
            render=False, rules="x" * 300_000, agenttalk_preflight=lambda: None,
            turn_watchdog=TurnWatchdogConfig(enabled=mode in ("silent", "quick")))
        return model(message)

    logs = []

    def main(*args):
        logs.append(capsys.readouterr().out)
        assert cli.main(["--root", str(tmp_path), *args]) == 0
        return capsys.readouterr().out

    def health():
        return store.read_health("beta")

    thread = threading.Thread(target=lambda: results.append(run_wrapped_loop(store, "beta", drive, max_polls=2)),
                              daemon=True)
    thread.start()
    try:
        until(lambda: (tmp_path / "alive").exists())
        if mode == "quick":
            time.sleep(.5)
            (tmp_path / "answer").touch()
        if mode in ("blocked", "silent"):
            until(lambda: len(reports) >= 6)
            assert health()["state"] == "stuck_suspected"
            assert health()["reason_detail"] == ("prompt_unread" if mode == "blocked" else "no_output")
            assert len({r["since"] for r in reports}) == 1
            assert not [m for m in store.valid_messages() if m.sender == "beta"]
            items = json.loads(main("attention", "--json"))["items"]
            assert sum(i["source"] == "startup_unconfirmed" for i in items) == 1
            data = overview.gather(store, label="test")
            cards = data["attention"]["items"]
            assert [c["source"] for c in cards if c.get("agent") == "beta"] == ["startup_unconfirmed"]
            for text in (main("status"), main("attention"), overview.render(data), json.dumps(cards)):
                assert "codex --version" in text and "left running" in text
                assert ("still sending" if mode == "blocked" else "finished sending") in text
            assert thread.is_alive() and len(launches) == 1
        else:
            time.sleep(startup_seconds + 2)
            assert not reports
        (tmp_path / "read").touch()
        (tmp_path / "answer").touch()
        until(lambda: (tmp_path / "sent").exists() and health().get("reason_code") != "startup_unconfirmed")
        time.sleep(.3)
        assert health().get("reason_code") != "startup_unconfirmed"
        assert not any(it["source"] == "startup_unconfirmed" for it in json.loads(main("attention", "--json"))["items"])
    finally:
        for name in ("read", "answer", "finish"):
            (tmp_path / name).touch()
        thread.join(15)
    assert results == [0] and len(launches) == 1
    assert [m.body for m in store.valid_messages() if m.sender == "beta"] == ["real answer"]
    assert not any(t.name == "startup-watch" for t in threading.enumerate())
    assert len(re.findall(r"\[startup\] codex first output after [0-9.]+s", "".join(logs))) == 1


def test_fast_turn_has_no_health_writes_or_process_scans(monkeypatch):
    assert run.STARTUP_SECONDS == 120 and run.STARTUP_REFRESH == 15
    calls = []
    monkeypatch.setattr(turn_watchdog, "snapshot_processes", lambda: calls.append("list"))
    monkeypatch.setattr(run, "_read_ready_pipe_chunk", lambda *a, **k: None)
    writer = WrapperHealthWriter(None, "beta", "claude", mode="wrapper-loop")
    monkeypatch.setattr(writer, "startup", calls.append)
    watch = run._StartupWatch(writer, None)
    watch.stop(output=True)
    assert not watch.thread.is_alive() and not calls


def test_stream_cleanup_when_reader_clears_the_startup_watch():
    watch = Mock()

    class Stream:
        _watchdog = Mock()
        _work_hb = _on_exit = _launcher_exit_observer = None
        _proc = Mock(stdout=None)
        _iter_until_watchdog_or_eof = Mock(return_value=())
        _cancel_watchdog_stream_after_consumer_exit = Mock(return_value=False)
        pending = watch

        @property
        def _startup(self):
            # The reader finishes just after cleanup sees the watch.
            value, self.pending = self.pending, None
            return value

    stream = Stream()
    list(run._ProcStream.__iter__(stream))
    watch.stop.assert_called_once_with()
    stream._proc.wait.assert_called_once()


def test_first_byte_waits_out_an_in_flight_report(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["beta"])
    writer = WrapperHealthWriter(store, "beta", "claude", mode="wrapper-loop")
    entered, release = threading.Event(), threading.Event()
    publish = writer.startup

    def delayed(detail):
        if detail:
            entered.set()
            assert release.wait(5)
        publish(detail)

    monkeypatch.setattr(writer, "startup", delayed)
    monkeypatch.setattr(run, "STARTUP_SECONDS", 0)
    monkeypatch.setattr(run, "_read_ready_pipe_chunk", lambda *a, **k: None)
    watch = run._StartupWatch(writer, None)
    assert entered.wait(5)
    reader = threading.Thread(target=watch.stop, kwargs={"output": True})
    reader.start()
    try:
        assert watch.done.wait(5)
        reader.join(.1)
        assert reader.is_alive()
    finally:
        release.set()
        reader.join(5)
    assert not reader.is_alive()
    assert store.read_health("beta")["state"] == "working_silent"


def test_refresh_survives_clock_jump_and_new_incident_undoes_defer(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_role("alpha", "lead")
    monkeypatch.setattr(cli, "_supervisor_running", lambda store: True)
    (store.dir / "supervisor.json").write_text('{"agents":{"beta":{"auto_restart":true}}}', encoding="utf-8")
    writer = WrapperHealthWriter(store, "beta", "claude", mode="wrapper-loop")
    monkeypatch.setattr(run, "STARTUP_SECONDS", 0)
    monkeypatch.setattr(run, "STARTUP_REFRESH", .1)
    monkeypatch.setattr(run, "_read_ready_pipe_chunk", lambda *a, **k: None)
    old = datetime.fromtimestamp(time.time() - 360, timezone.utc).isoformat()
    real_now = health.now_iso
    monkeypatch.setattr(health, "now_iso", lambda: old)
    watch = run._StartupWatch(writer, None)
    try:
        until(lambda: store.read_health("beta").get("last_known_state") == "stuck_suspected")
        first, = attention.startup_items(store, ["beta"])
        assert "Old report" in first["title"]
        assert "had not started to answer" in first["title"]
        assert "current state is unknown" in first["title"]
        assert "left running" not in first["title"]
        assert "is still sending" not in first["title"]
        assert "agenttalk request-restart --for beta --from alpha" in first["recommendation"]
        store.write_heartbeat("beta")
        monkeypatch.setattr(health, "now_iso", real_now)
        until(lambda: store.read_health("beta")["state"] == "stuck_suspected")
        assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
        rows = json.loads(capsys.readouterr().out)["agents"]
        assert next(row for row in rows if row["name"] == "beta")["health"]["state"] == "stuck_suspected"
        current, = attention.startup_items(store, ["beta"])
        assert "Old report" not in current["title"]
    finally:
        watch.stop()
    folded = attention.fold_dispositions([_disp(first["item_id"], first["source"], attention.ACTION_DEFER,
                                               first["source_hash"], until="2099-01-01T00:00:00Z")])
    assert attention.apply_disposition(current, folded, now_iso=real_now())["state"] == "deferred"
    writer.startup("prompt_unread")
    new, = attention.startup_items(store, ["beta"])
    assert attention.apply_disposition(new, folded, now_iso=real_now())["state"] == "active"


@pytest.mark.parametrize("stale", [False, True])
def test_warning_cannot_change_supervisor_action(stale):
    def plan(state):
        report = supervisor._report(heartbeat_stale=stale, health={"state": state, "stale": False})
        action = supervisor._plan_wrap(report, {"agents": {"worker": supervisor._wrap_ready()}},
                                       snapshot=supervisor._wrap_snap())
        availability = sup.project_coordination_availability("worker", report["agents"]["worker"], action, {})
        return action["action"], action["state"], availability

    before, after = plan("working_silent"), plan("stuck_suspected")
    assert before == after


def test_json_keys_and_restart_advice(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    monkeypatch.setattr(cli, "_supervisor_running", lambda store: False)
    writer = WrapperHealthWriter(store, "beta", "claude", mode="wrapper-loop")

    def read(command):
        assert cli.main(["--root", str(tmp_path), command, "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    writer.turn_start(None)
    status, queue = read("status"), read("attention")
    writer.startup("no_output")
    changed, warned = read("status"), read("attention")
    assert status.keys() == changed.keys() and queue.keys() == warned.keys()
    assert queue["summary"].keys() == warned["summary"].keys()
    for old, new in zip(status["agents"], changed["agents"], strict=True):
        assert new.keys() - old.keys() == ({"startup_notice"} if old["name"] == "beta" else set())
        assert old.keys() <= new.keys()
    item, = [i for i in warned["items"] if i["source"] == "startup_unconfirmed"]
    assert {"title", "item_id", "source_hash", "risk_if_ignored", "recommendation", "priority"} <= item.keys()
    assert "No supervisor is running" in item["recommendation"]
    assert "stop any running copy" in item["recommendation"]
    assert "request-restart --for" not in item["recommendation"]


def test_protected_restart_warns_the_heartbeat_can_stop(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_role("beta", "lead")
    store.set_operator_facing("alpha")
    monkeypatch.setattr(cli, "_supervisor_running", lambda store: True)
    (store.dir / "supervisor.json").write_text('{"agents":{"beta":{"auto_restart":true}}}', encoding="utf-8")
    WrapperHealthWriter(store, "beta", "claude", mode="wrapper-loop").startup("prompt_unread")
    item, = attention.startup_items(store, ["beta"])
    assert "can miss a heartbeat" in item["recommendation"]
    assert "may stop a copy that still runs" in item["recommendation"]


def test_damaged_health_makes_no_startup_notice(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    assert not attention.startup_items(store, ["alpha", "beta"])
    for agent in ("alpha", "beta"):
        store.health_path(agent).write_bytes(b"not json")
    assert not attention.startup_items(store, ["alpha", "beta"])
    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["agents"]
    assert all(row["health"]["state"] == "unknown" and "startup_notice" not in row for row in rows)
    assert cli.main(["--root", str(tmp_path), "attention", "--json"]) == 0
    assert "startup_unconfirmed" not in capsys.readouterr().out
