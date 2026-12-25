"""#1329: a failed turn that saved nothing is an ordinary failed turn, whatever made it fail.

For a provider-side failure the loop does not wait for, it took "publish the saved answer again" although nothing was
saved: the program ended, or, when the agent had been stopped during the turn, the question stayed blocked for good.
A turn that may have saved something keeps the old handling, and a failure #1260 recognises still waits.
"""

from __future__ import annotations

import errno
import json
from copy import deepcopy
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, session, usage_park
from agenttalk.wrapper import run as wrap_run
from agenttalk.wrapper.obligations import DispatchRefused
from test_1257_refused_send_checked_seat import _gate, _question, _store
from test_owed_action_detection import _gate as _checked_gate
from test_owed_action_detection import _record_delivery_exhaustion
from test_owed_action_detection import _store as _checked_store
from test_usage_park_loop import T0, Clock, Spawner


def _infra(*, send_failed: bool = False) -> loop.DriveOutcome:
    return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, bus_action_attempted=send_failed,
                             bus_action_infra=send_failed)


def _start(store, drive, gate, *, park: bool = True, generation: str | None = None) -> None:
    clock = Clock(T0)
    loop.run_loop(store, "beta", drive, commit_gate=gate, clock=clock.now, sleep=clock.sleep, now_iso=clock.iso,
                  max_polls=8, usage_limit_park=park, wrapper_generation=generation)


def _asked(tmp_path: Path):
    store = _store(tmp_path)
    question = _question(store)
    later = store.send(sender="lead", recipient="beta", kind="message", body="a later message")
    return store, question, later


REAL = {
    "a Claude login error": [{"type": "result", "subtype": "authentication_error", "is_error": True,
                              "api_error_status": 401}],
    "a limit message before the program starts": ["Error: 429 too many requests, rate limit reached"],
}


class _Failing(Spawner):
    """The model program prints its lines and ends with an error."""

    def __call__(self, argv, stdin):
        step = self.steps[0]
        if isinstance(step[0], str):
            self.calls += 1
            return step
        return super().__call__(argv, stdin)


@pytest.mark.parametrize("failure", REAL)
def test_a_real_provider_failure_is_tried_twice_and_the_program_goes_on(tmp_path, failure):
    store, _, later = _asked(tmp_path)
    gate = _gate(store)
    provider = _Failing(REAL[failure])
    drive = wrap_run.make_drive(store, "beta", "claude", session.SessionState(cli="claude", claude_session_id="s"),
                                ["claude"], spawn=provider, clock=lambda: 0.0, render=False,
                                heartbeat=lambda: None, usage_limit_park=True)

    _start(store, lambda record: drive(record) if record.get("owed_action") else loop.DriveOutcome(ok=True), gate)

    assert provider.calls == 2
    assert gate.delivery_status("q-1", "alpha")["state"] == "delivery_failed"
    assert store.cursor("beta") >= later.id


@pytest.mark.parametrize("park", [True, False], ids=["waiting on", "waiting off"])
@pytest.mark.parametrize("fact", [None, usage_park.FACT_USAGE_LIMIT], ids=["no limit", "a limit"])
def test_only_a_recognised_limit_waits(tmp_path, park, fact):
    store, _, _ = _asked(tmp_path)
    gate = _gate(store)
    turns = []

    def drive(record):
        if record.get("owed_action") is None:
            return loop.DriveOutcome(ok=True)
        turns.append(record["id"])
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, limit_fact=fact,
                                 limit_window="five_hour" if fact else None,
                                 limit_provider="claude" if fact else None)

    _start(store, drive, gate, park=park)

    status = gate.delivery_status("q-1", "alpha")
    if park and fact:
        assert len(turns) == 1 and status is None
    else:
        assert len(turns) == 2 and status["state"] == "delivery_failed"


def test_a_failed_turn_that_may_have_saved_something_is_handled_as_before(tmp_path):
    store, _, later = _asked(tmp_path)

    def drive(record):
        nonce = Path(record["owed_action"]["draft_path"]).stem.split(".")[-1]
        marker = store._operation_intent_path("beta", nonce)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("{damaged", encoding="utf-8")
        return _infra()

    with pytest.raises(DispatchRefused):
        _start(store, drive, _gate(store))

    assert store.cursor("beta") < later.id


def _stopped_during_a_failed_turn(tmp_path: Path, *, send_failed: bool, operator_question: bool):
    """Beta is stopped (three turns without the owed answer) while the turn on alpha's question fails."""
    store = _checked_store(tmp_path)
    store.set_operator_facing("beta")
    gate = _checked_gate(store)
    for index in range(3):
        _record_delivery_exhaustion(store, gate, request_id=f"q-trip-{index}", compliance_dominant=True)
    stop = deepcopy(gate._load()["breakers"]["beta"])
    _checked_gate(store).reset_compliance_breaker(actor="beta", reason="test setup")
    question = store.send(sender="alpha", recipient="beta", kind="question", body="Choose",
                          meta={"request_id": "q-1", **({"needs_operator": "true"} if operator_question else {})})
    turns = []

    def drive(record):
        action = record.get("owed_action")
        if action is None:
            return loop.DriveOutcome(ok=True)
        turns.append(action["purpose"])
        if len(turns) == 1:
            running = _checked_gate(store, fence="gen-1")
            with store._exclusive_lock(running.path.with_suffix(".lock"), timeout=10):
                ledger = running._load()
                ledger["breakers"]["beta"] = stop
                running._write(ledger)
            return _infra(send_failed=send_failed)
        Path(action["draft_path"]).write_text("Proceed", encoding="utf-8")
        assert cli.main(["--root", str(tmp_path), *action["argv"][3:], "--quiet"]) == 0
        return loop.DriveOutcome(ok=True, bus_action_attempted=True)

    def start(generation: str):
        live = _checked_gate(store, fence=generation, producer_alive=lambda *_: False)
        _start(store, drive, live, generation=generation)
        return live

    def answers() -> list[str]:
        return [m.body for m in store.valid_messages()
                if m.sender == "beta" and (m.meta or {}).get("in_reply_to") == question.id]

    return start, turns, answers


@pytest.mark.parametrize("operator_question", [False, True], ids=["question", "operator question"])
@pytest.mark.parametrize("send_failed", [False, True], ids=["turn failed", "send failed too"])
def test_a_question_gets_its_turn_after_the_stop_is_reset(tmp_path, monkeypatch, send_failed, operator_question):
    start, turns, answers = _stopped_during_a_failed_turn(
        tmp_path, send_failed=send_failed, operator_question=operator_question)
    gate = start("gen-1")
    assert turns == ["initial"]

    gate.reset_compliance_breaker(actor="beta", reason="repaired")
    monkeypatch.setattr(obligations, "_process_liveness", lambda _: obligations.PROC_DEAD)
    start("gen-2")

    assert turns == ["initial", "recovery"] and answers() == ["Proceed"]


@pytest.mark.parametrize("case", ["nothing saved", "started while stopped", "something may be saved",
                                  "blocked for another reason"])
def test_a_question_an_older_wrapper_left_blocked_is_freed_only_if_nothing_was_saved(tmp_path, monkeypatch, case):
    start, turns, answers = _stopped_during_a_failed_turn(tmp_path, send_failed=False, operator_question=False)
    with monkeypatch.context() as older:  # it asked to publish again whatever the proof said
        older.setattr(obligations.DetectionCommitGate, "nothing_saved", lambda self, permit: False)
        gate = start("gen-1")
    monkeypatch.setattr(obligations, "_process_liveness", lambda _: obligations.PROC_DEAD)
    if case == "started while stopped":
        start("gen-1b")
        assert turns == ["initial"]
    gate.reset_compliance_breaker(actor="beta", reason="repaired")
    if case == "something may be saved":
        monkeypatch.setattr(obligations.DetectionCommitGate, "_nothing_saved_under", lambda self, nonce: False)
    elif case == "blocked for another reason":
        with gate.store._exclusive_lock(gate.path.with_suffix(".lock"), timeout=10):
            ledger = gate._load()
            for admission in ledger["obligations"].values():
                if admission.get("state") == "blocked":
                    admission["blocked_reason"] = "failed-delivery disposition unavailable: OSError"
            gate._write(ledger)

    start("gen-2")

    freed = case in ("nothing saved", "started while stopped")
    assert (turns, answers()) == ((["initial", "recovery"], ["Proceed"]) if freed else (["initial"], []))


def _left_blocked_and_held(tmp_path: Path, monkeypatch, *, owner: bool):
    """Both faults on one agent: the question an older wrapper left blocked, and #1327's hold for a read position that
    could not be saved, as this version writes it (it names beta) or as 0.108.0 did (it names nobody)."""
    start, turns, answers = _stopped_during_a_failed_turn(tmp_path, send_failed=False, operator_question=False)
    with monkeypatch.context() as older:
        older.setattr(obligations.DetectionCommitGate, "nothing_saved", lambda self, permit: False)
        gate = start("gen-1")
    gate.reset_compliance_breaker(actor="beta", reason="repaired")
    monkeypatch.setattr(obligations, "_process_liveness", lambda _: obligations.PROC_DEAD)
    gate._record_disposition_block(reason=obligations.CURSOR_ACCOUNTING_UNAVAILABLE)
    if not owner:
        health = json.loads(gate.proof_health_path.read_text(encoding="utf-8"))
        del health["agent"]
        gate.proof_health_path.write_text(json.dumps(health), encoding="utf-8")
    return start, turns, answers, gate.proof_health_path


OWNERS = pytest.mark.parametrize("owner", [True, False], ids=["hold names the agent", "hold from 0.108.0"])


@OWNERS
def test_one_start_ends_the_hold_and_then_gives_the_stuck_question_its_turn(tmp_path, monkeypatch, owner):
    start, turns, answers, hold = _left_blocked_and_held(tmp_path, monkeypatch, owner=owner)

    start("gen-2")

    assert not hold.exists() and turns == ["initial", "recovery"] and answers() == ["Proceed"]


@OWNERS
def test_while_the_hold_stays_the_stuck_question_stays_shown(tmp_path, monkeypatch, capsys, owner):
    start, turns, answers, hold = _left_blocked_and_held(tmp_path, monkeypatch, owner=owner)

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as disk:
        disk.setattr(Store, "set_cursor", full)
        disk.setattr(obligations.DetectionCommitGate, "_write", full)    # nor can any note of it be written
        start("gen-2")
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "attention"]) == 0

    assert hold.exists() and turns == ["initial"] and "stuck_question" in capsys.readouterr().out
    start("gen-3")
    assert not hold.exists() and answers() == ["Proceed"]
