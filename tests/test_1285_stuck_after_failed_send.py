"""#1285: a failed send with nothing saved must not leave an agent whose answers are checked stuck.

The loop took "publish the saved operation again" for every infrastructure failure, also when nothing had been saved.
That step then refused and the loop raised. After a restart the question got its second turn, and when that failed too
it took a second restart to set it aside. When the agent tried to send, the send failed and nothing was saved (no
captured operation and no operation marker), the turn is now an ordinary failed turn: a second turn, then set aside
openly. A marker that is there, damaged or not, is no such proof and keeps the old handling. So does a provider failure
with no failed send, and a turn in which a send failed or was refused AND the provider broke off: a reply may still be
on its way, and a short outage would use up every waiting question. That holds for a new and a resumed Codex session; a
Claude turn reports no sends yet.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, session
from agenttalk.wrapper import run as wrap_run
from agenttalk.wrapper.obligations import DispatchRefused
from test_1257_refused_send_checked_seat import (
    ANSWER,
    MODES,
    _cli,
    _gate,
    _outcome,
    _question,
    _replies,
    _run,
    _store,
)
from golden_stop_retries_scenarios import MADE_UP_OVERLOAD_529
from test_usage_park_loop import Spawner, infra_turn

BUSY = "message publication lock busy"


def _failed_send(root: Path, kind: str, draft: Path, owed: dict) -> loop.DriveOutcome:
    """One turn whose send fails for a reason that is not one of #1257's known mistakes."""
    reply = ["reply", "--from", "beta", "--to-request", "q-1", "--file", str(draft)]
    if kind == "busy":
        return _outcome(["send", "--from", "beta", "--to", "lead", "-m", "x"], 1, BUSY)
    if kind == "relay":  # the owed escalation itself, pointed at a file that is not there
        args = [*owed["argv"][3:-1], str(root / "no-such-file.txt")]
    else:
        args = {
            "no_to": ["send", "--from", "beta", "-m", "x"],
            "bad_kind": ["send", "--from", "beta", "--to", "lead", "--kind", "bogus", "-m", "x"],
            "missing_file": ["send", "--from", "beta", "--to", "lead", "--file", str(root / "no-such-file.txt")],
            "bad_status": [*reply, "--kind", "task-response", "--meta", "status=finished"],
            "refused_then_busy": ["send", "--from", "beta", "--to", "nobody", "-m", "x"],
        }[kind]
    code, text = _cli(root, args)
    assert code != 0, text
    if kind == "refused_then_busy":  # the refusal is not what ended the turn, so it is not passed on
        return _outcome(["send", "--from", "beta", "--to", "lead", "-m", "x"], 1, BUSY)
    return _outcome(args, code, text)


def _agent(root: Path, kind: str, *, correct_on: int | None, draft_written: bool = False):
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        owed = record.get("owed_action")
        if owed is None:  # the message behind the question
            return loop.DriveOutcome(ok=True)
        seen.append(record)
        draft = Path(owed["draft_path"])
        if len(seen) == correct_on:
            draft.write_text(ANSWER, encoding="utf-8")
            code, text = _cli(root, list(owed["argv"][3:]))
            assert code == 0, text
            return loop.DriveOutcome(ok=True, bus_action_attempted=True)
        if draft_written:
            draft.write_text(ANSWER, encoding="utf-8")
        return _failed_send(root, kind, draft, owed)

    return drive, seen


def _asked(tmp_path: Path, kind: str):
    store = _store(tmp_path)
    if kind == "relay":
        store.set_operator_facing("lead")
        inbound = store.send(sender="alpha", recipient="beta", kind="question", body="Ask the operator.",
                             meta={"request_id": "q-1", "escalation_required": "true"})
    else:
        inbound = _question(store)
    later = store.send(sender="lead", recipient="beta", kind="message", body="a later message")
    return store, inbound, later


def _answers(store, inbound, kind: str) -> list:
    if kind == "relay":
        return [m for m in store.valid_messages() if m.sender == "beta" and m.meta.get("origin_request_id") == "q-1"]
    return _replies(store, inbound.id)


KINDS = ["busy", "no_to", "bad_kind", "missing_file", "bad_status", "refused_then_busy", "relay"]


@pytest.mark.parametrize("draft_written", [False, True], ids=["no-draft", "draft"])
@pytest.mark.parametrize("one_shot", MODES)
@pytest.mark.parametrize("kind", KINDS)
def test_a_second_turn_follows_and_its_answer_is_delivered_once(tmp_path, kind, one_shot, draft_written):
    store, inbound, later = _asked(tmp_path, kind)
    gate = _gate(store)
    drive, seen = _agent(tmp_path, kind, correct_on=2, draft_written=draft_written)

    _run(store, drive, gate, one_shot=one_shot, max_polls=12)

    assert len(seen) == 2 and seen[1]["owed_action"]["purpose"] == "recovery"
    assert len(_answers(store, inbound, kind)) == 1
    if not one_shot:  # a run for one request does not move on to the next message
        assert store.cursor("beta") >= later.id


@pytest.mark.parametrize("one_shot", MODES)
@pytest.mark.parametrize("kind", KINDS)
def test_two_failures_set_the_question_aside_openly(tmp_path, kind, one_shot):
    store, inbound, later = _asked(tmp_path, kind)
    gate = _gate(store)
    drive, seen = _agent(tmp_path, kind, correct_on=None)

    _run(store, drive, gate, one_shot=one_shot, max_polls=12)

    assert len(seen) == 2 and _answers(store, inbound, kind) == []
    assert gate.delivery_status("q-1", "alpha")["state"] == "delivery_failed"
    if not one_shot:
        assert store.cursor("beta") >= later.id


def test_an_agent_that_is_already_stuck_comes_free_after_a_restart(tmp_path, monkeypatch):
    store, inbound, later = _asked(tmp_path, "busy")
    drive, seen = _agent(tmp_path, "busy", correct_on=2)
    with monkeypatch.context() as before_the_repair:  # the state the old loop left behind
        before_the_repair.setattr(obligations.DetectionCommitGate, "nothing_saved", lambda self, permit: False)
        with pytest.raises(DispatchRefused):
            _run(store, drive, _gate(store, "wrapper-1"), one_shot=False, max_polls=12)
    assert len(seen) == 1

    monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)  # as after a real restart
    _run(store, drive, _gate(store, "wrapper-2"), one_shot=False, max_polls=12)

    assert len(seen) == 2 and len(_replies(store, inbound.id)) == 1
    assert store.cursor("beta") >= later.id


@pytest.mark.parametrize("marker", ["damaged", "unreadable"])
def test_a_marker_that_proves_nothing_keeps_the_old_handling(tmp_path, marker):
    store, inbound, _ = _asked(tmp_path, "busy")
    gate = _gate(store)
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        path = store._operation_intent_path("beta", record["owed_action"]["dispatch_nonce"])
        path.parent.mkdir(parents=True, exist_ok=True)
        if marker == "damaged":
            path.write_text("{broken", encoding="utf-8")
        else:
            path.mkdir()
        return _outcome(["send", "--from", "beta", "--to", "lead", "-m", "x"], 1, BUSY)

    with pytest.raises(DispatchRefused):
        _run(store, drive, gate, one_shot=False, max_polls=12)

    assert len(seen) == 1 and _replies(store, inbound.id) == []


@pytest.mark.parametrize("one_shot", MODES)
def test_a_saved_operation_is_published_again_once_without_another_turn(tmp_path, monkeypatch, one_shot):
    store, inbound, later = _asked(tmp_path, "busy")
    gate = _gate(store)
    seen: list[dict] = []
    record_intent = Store._record_operation_intent_locked

    def save_then_fail(*args, **kwargs):
        record_intent(*args, **kwargs)
        raise OSError(BUSY)

    def drive(record: dict) -> loop.DriveOutcome:
        owed = record.get("owed_action")
        if owed is None:
            return loop.DriveOutcome(ok=True)
        seen.append(record)
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        with monkeypatch.context() as patched:
            patched.setattr(Store, "_record_operation_intent_locked", save_then_fail)
            code, text = _cli(tmp_path, list(owed["argv"][3:]))
        assert code != 0 and _replies(store, inbound.id) == []
        return _outcome(list(owed["argv"][3:]), code, text)

    _run(store, drive, gate, one_shot=one_shot, max_polls=12)

    assert len(seen) == 1 and len(_replies(store, inbound.id)) == 1
    if not one_shot:
        assert store.cursor("beta") >= later.id


@pytest.mark.parametrize("failure", [infra_turn(), MADE_UP_OVERLOAD_529], ids=["500", "529"])
def test_a_provider_outage_uses_up_no_question(tmp_path, monkeypatch, failure):
    store = _store(tmp_path)
    questions = [store.send(sender="alpha", recipient="beta", kind="question", body="?", meta={"request_id": f"q-{i}"})
                 for i in range(1, 5)]
    provider = Spawner(failure)
    drive = wrap_run.make_drive(store, "beta", "claude", session.SessionState(cli="claude", claude_session_id="s"),
                                ["claude"], spawn=provider, clock=lambda: 0.0, render=False, heartbeat=lambda: None,
                                usage_limit_park=True)
    gate = _gate(store, "wrapper-1")

    with pytest.raises(DispatchRefused):  # as before #1285: the program ends, the questions wait (until #1260)
        _run(store, drive, gate, one_shot=False, max_polls=40)

    assert provider.calls == 1 and store.cursor("beta") < questions[0].id
    assert all(gate.delivery_status(f"q-{i}", "alpha") is None for i in range(1, 5))

    def answering(record: dict) -> loop.DriveOutcome:  # the outage is over and the program was started again
        owed = record["owed_action"]
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        assert _cli(tmp_path, list(owed["argv"][3:]))[0] == 0
        return loop.DriveOutcome(ok=True, bus_action_attempted=True)

    monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    _run(store, answering, _gate(store, "wrapper-2"), one_shot=False, max_polls=40)

    assert [len(_replies(store, q.id)) for q in questions] == [1, 1, 1, 1]


def _codex_turns(store, root: Path, gate, *, breaks: bool, send: list[str] | None = None, resumed: bool = False,
                 error: str = "connection reset by peer"):
    """Wrap's real Codex drive, on a new session or a resumed one. The first turn's send fails
    (``send``, or on a missing file); with
    ``breaks`` the provider then drops while the fixed reply is still being written. Later turns send the fixed reply.
    Returns (drive, records seen)."""
    seen: list[dict] = []

    def spawn(argv, stdin):
        owed = seen[-1]["owed_action"]
        draft = Path(owed["draft_path"])
        events = [] if resumed else [{"type": "thread.started", "thread_id": "t"}]
        events.append({"type": "turn.started"})
        if len(seen) == 1:
            draft.write_text("first answer", encoding="utf-8")
            args = send or ["send", "--from", "beta", "--to", "lead", "--file", str(root / "no-such-file.txt")]
        else:
            draft.write_text(ANSWER, encoding="utf-8")
            args = list(owed["argv"][3:])
        code, text = _cli(root, args)
        events.append({"type": "item.completed", "item": {
            "type": "command_execution", "command": "agenttalk " + " ".join(args), "exit_code": code,
            "status": "failed" if code else "completed", "aggregated_output": text}})
        broke = breaks and len(seen) == 1
        events.append({"type": "turn.failed", "error": {"message": error}} if broke
                      else {"type": "turn.completed"})
        return [json.dumps(event) for event in events]

    state = session.SessionState(cli="codex", codex_thread_id="t" if resumed else None)
    real = wrap_run.make_drive(store, "beta", "codex", state, ["codex"], spawn=spawn, clock=lambda: 0.0, render=False,
                               heartbeat=lambda: None)

    def drive(record: dict):
        if record.get("owed_action") is None:
            return loop.DriveOutcome(ok=True)
        seen.append(record)
        return real(record)

    return drive, seen


@pytest.mark.parametrize("error", ["connection reset by peer", "stream disconnected"])
@pytest.mark.parametrize("resumed", [False, True], ids=["new", "continued"])
def test_a_refused_reply_in_a_turn_that_also_broke_waits(tmp_path, resumed, error):
    """No second turn at once, whether or not the break reads as an infrastructure error: the first answer may
    still be on its way."""
    store, inbound, _ = _asked(tmp_path, "missing_file")
    gate = _gate(store)
    refused = ["reply", "--from", "beta", "--no-such-option"]  # refused as written, not an infrastructure failure
    drive, seen = _codex_turns(store, tmp_path, gate, breaks=True, send=refused, resumed=resumed, error=error)

    with contextlib.suppress(DispatchRefused):
        _run(store, drive, gate, one_shot=False, max_polls=12)

    assert len(seen) == 1 and _replies(store, inbound.id) == []


@pytest.mark.parametrize("one_shot", MODES)
def test_an_ordinary_failed_send_in_a_real_turn_gets_its_second_turn(tmp_path, one_shot):
    store, inbound, _ = _asked(tmp_path, "missing_file")
    gate = _gate(store)
    drive, seen = _codex_turns(store, tmp_path, gate, breaks=False)

    _run(store, drive, gate, one_shot=one_shot, max_polls=12)

    assert len(seen) == 2 and [m.body for m in _replies(store, inbound.id)] == [ANSWER]


SESSIONS = pytest.mark.parametrize("resumed", [False, True], ids=["fresh", "resumed"])
REFUSED = ["reply", "--from", "beta", "--to-request", "no-such-request", "-m", "x"]


@SESSIONS
@pytest.mark.parametrize("send", [None, REFUSED], ids=["failed", "refused"])
@pytest.mark.parametrize("late_reply", ["before-restart", "after-restart"])
def test_a_failed_send_with_a_provider_break_starts_no_second_turn(tmp_path, monkeypatch, late_reply, send, resumed):
    store, inbound, _ = _asked(tmp_path, "missing_file")
    gate = _gate(store, "wrapper-1")
    drive, seen = _codex_turns(store, tmp_path, gate, breaks=True, send=send, resumed=resumed)

    with pytest.raises(DispatchRefused):
        _run(store, drive, gate, one_shot=False, max_polls=12)
    assert len(seen) == 1 and _replies(store, inbound.id) == []
    late = list(seen[0]["owed_action"]["argv"][3:])  # the reply that was still being written when the turn broke

    if late_reply == "before-restart":
        assert _cli(tmp_path, late)[0] == 0
    monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    _run(store, drive, _gate(store, "wrapper-2"), one_shot=False, max_polls=12)

    bodies = [m.body for m in _replies(store, inbound.id)]
    if late_reply == "before-restart":
        assert bodies == ["first answer"] and len(seen) == 1
    else:  # as before #1285, and not repaired here: the restart answers, and the late reply is a second answer
        assert _cli(tmp_path, late)[0] == 0
        assert [m.body for m in _replies(store, inbound.id)] == [ANSWER, "first answer"]


@pytest.mark.xfail(strict=True, reason="#1285: a Claude turn reports no send facts at all, so nothing holds it")
def test_a_resumed_claude_turn_with_a_failed_send_and_a_break_starts_no_second_turn(tmp_path):
    store, inbound, _ = _asked(tmp_path, "missing_file")
    seen: list[dict] = []
    start = {"type": "stream_event", "event": {"type": "message_start"}}
    stop = {"type": "stream_event", "event": {"type": "message_stop"}}

    def spawn(argv, stdin):
        owed = seen[-1]["owed_action"]
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        broke = len(seen) == 1
        args = (["send", "--from", "beta", "--to", "lead", "--file", str(tmp_path / "no-such-file.txt")] if broke
                else list(owed["argv"][3:]))
        code, text = _cli(tmp_path, args)
        use = {"type": "tool_use", "id": "u", "name": "Bash", "input": {"command": "agenttalk " + " ".join(args)}}
        result = {"type": "tool_result", "tool_use_id": "u", "is_error": bool(code), "content": text}
        events = [start, {"type": "assistant", "message": {"content": [use]}}, stop,
                  {"type": "user", "message": {"content": [result]}}, start]
        events += ([{"type": "result", "subtype": "error_during_execution", "is_error": True,
                     "result": "connection reset by peer"}] if broke
                   else [stop, {"type": "result", "subtype": "success", "is_error": False, "result": "done"}])
        return [json.dumps(event) for event in events]

    state = session.SessionState(cli="claude", claude_session_id="s", turns=1)
    real = wrap_run.make_drive(store, "beta", "claude", state, ["claude"], spawn=spawn, clock=lambda: 0.0,
                               render=False, heartbeat=lambda: None)

    def drive(record: dict):
        if record.get("owed_action") is None:
            return loop.DriveOutcome(ok=True)
        seen.append(record)
        return real(record)

    with pytest.raises(DispatchRefused):
        _run(store, drive, _gate(store), one_shot=False, max_polls=12)
    assert len(seen) == 1
