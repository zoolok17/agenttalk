"""#1285: a failed send with nothing saved must not leave an agent whose answers are checked stuck.

The loop took "publish the saved operation again" for every infrastructure failure, also when nothing had been saved.
That step then refused, the loop raised, and after a restart the question never got another turn. With proof that
nothing was saved (no captured operation and no operation marker) the turn is an ordinary failed turn: a second turn,
then set aside openly. A marker that is there, damaged or not, is no such proof and keeps the old handling.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations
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

BUSY = "message publication lock busy"
OUTAGE = loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, summary="API Error: 529 overloaded")


def _failed_send(root: Path, kind: str, draft: Path, owed: dict) -> loop.DriveOutcome:
    """One turn whose send fails for a reason that is not one of #1257's known mistakes."""
    reply = ["reply", "--from", "beta", "--to-request", "q-1", "--file", str(draft)]
    if kind == "outage":  # the model provider failed; the agent sent nothing
        return OUTAGE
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


KINDS = ["busy", "no_to", "bad_kind", "missing_file", "bad_status", "refused_then_busy", "outage", "relay"]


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
