"""#1329: a failure that concerns every question is waited for, and a question left stuck is freed.

A sign-in the provider refuses, and a rate-limit message before the model program starts, ended a checked agent's
program. They now take the wait #1258 has, so no question is used up. A question an older version left blocked is
given its turn at a start, unless a turn may have saved something or the question already has an answer.
"""

from __future__ import annotations

import errno
import json
from copy import deepcopy
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, session
from agenttalk.wrapper import run as wrap_run
from agenttalk.wrapper.obligations import DispatchRefused
from test_1257_refused_send_checked_seat import _gate, _question, _store
from test_owed_action_detection import _gate as _checked_gate
from test_owed_action_detection import _record_delivery_exhaustion
from test_owed_action_detection import _store as _checked_store
from test_usage_park_loop import T0, Clock, Spawner


def _start(store, drive, gate, *, park: bool = True, generation: str | None = None, clock: Clock | None = None,
           **kwargs) -> None:
    clock = clock or Clock(T0)
    loop.run_loop(store, "beta", drive, commit_gate=gate, clock=clock.now, sleep=clock.sleep, now_iso=clock.iso,
                  max_polls=8, usage_limit_park=park, wrapper_generation=generation, **kwargs)


def _answer(root: Path, action: dict) -> loop.DriveOutcome:
    """The model saves its draft and runs the reply command it was given."""
    Path(action["draft_path"]).write_text("Proceed", encoding="utf-8")
    assert cli.main(["--root", str(root), *action["argv"][3:], "--quiet"]) == 0
    return loop.DriveOutcome(ok=True, bus_action_attempted=True)


def _answers(store, question) -> list[str]:
    return [m.body for m in store.valid_messages()
            if m.sender == "beta" and (m.meta or {}).get("request_id") == question.meta["request_id"]]


SIGN_IN = [{"type": "result", "subtype": "authentication_error", "is_error": True, "api_error_status": 401}]
# Made up, no real sample exists: the shape of the real usage-limit refusals on record, with the number 401.
BARE_401 = [{"type": "result", "subtype": "success", "is_error": True, "api_error_status": 401,
             "result": "made-up refusal text"}]
RATE = ["Error: 429 too many requests, rate limit reached"]
REFUSALS = {"claude sign-in": ("claude", SIGN_IN), "claude bare 401": ("claude", BARE_401),
            "claude early limit": ("claude", RATE), "codex early limit": ("codex", RATE)}


class _Failing(Spawner):
    """The model program prints its lines and ends with an error."""

    def __call__(self, argv, stdin):
        step = self.steps[0]
        if isinstance(step[0], str):
            self.calls += 1
            return step
        return super().__call__(argv, stdin)


def _real_drive(store, kind: str, lines: list, *, park: bool = True):
    provider = _Failing(lines)
    state = session.SessionState(cli=kind, **({"claude_session_id": "s"} if kind == "claude" else {}))
    drive = wrap_run.make_drive(store, "beta", kind, state, [kind], spawn=provider, clock=lambda: 0.0, render=False,
                                heartbeat=lambda: None, usage_limit_park=park, agenttalk_preflight=lambda: None)
    return drive, provider


@pytest.mark.parametrize("refusal", REFUSALS)
def test_a_refusal_about_every_question_is_waited_for_and_then_answered_once(tmp_path, capsys, refusal):
    store = _store(tmp_path)
    store.set_operator_facing("lead")
    question = _question(store)
    gate = _gate(store)
    failing, provider = _real_drive(store, *REFUSALS[refusal])
    working = False
    clock = Clock(T0)
    notifier = cli._dead_letter_notifier(store, "beta")

    def drive(record):
        action = record.get("owed_action")
        if action is None:
            return loop.DriveOutcome(ok=True)
        return _answer(tmp_path, action) if working else failing(record)

    def start():
        _start(store, drive, gate, clock=clock,
               on_escalate=lambda info: notifier(info, disposed=False))

    start()
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "attention"]) == 0
    card = capsys.readouterr().out
    told = [m.body for m in store.valid_messages() if m.sender == "beta" and m.recipient == "lead"]

    assert provider.calls == 1 and gate.delivery_status("q-1", "alpha") is None
    assert len(told) == 1 and told[0].startswith("[provider-wait-parked]")
    signed_out = refusal in ("claude sign-in", "claude bare 401")
    assert ("sign in again" in told[0]) is ("sign in again" in card) is signed_out

    working = True
    clock.sleep(4000)
    start()

    assert _answers(store, question) == ["Proceed"]


@pytest.mark.parametrize("refusal", REFUSALS)
def test_with_waiting_off_the_program_ends_and_the_question_stays(tmp_path, refusal):
    store = _store(tmp_path)
    _question(store)
    gate = _gate(store)
    drive, _ = _real_drive(store, *REFUSALS[refusal], park=False)

    with pytest.raises(DispatchRefused):
        _start(store, drive, gate, park=False)

    assert gate.delivery_status("q-1", "alpha") is None


def _refused_status(subtype: str, status: int) -> dict:
    return {"structured_errors": [{"kind": "result", "subtype": subtype, "api_error_status": status}],
            "started": True}


@pytest.mark.parametrize("sig", [
    _refused_status("permission_error", 403),
    _refused_status("success", 403),
    {"started": True, "terminal": True, "terminal_text": "429 too many requests"},
    {"started": False, "discarded_output_tail": {"lines": [{"text": "getaddrinfo ENOTFOUND"}]}},
    {**_refused_status("authentication_error", 401), "watchdog": {"summary": "killed"}},
    {"started": True, "discarded_output_tail": {"lines": [{"text": "Error: 429 too many requests"}]}},
], ids=["no permission", "a 403 that does not say why", "words of an answer", "offline", "a local cause",
        "a limit message after the start"])
def test_nothing_else_is_taken_for_a_refusal(sig):
    assert wrap_run._stopping_fact(sig, loop.CLASS_INFRA) is None


def test_an_unchecked_message_is_handled_as_before(tmp_path):
    store = _store(tmp_path)
    drive, _ = _real_drive(store, "claude", SIGN_IN)

    assert drive(_question(store).to_dict()).limit_fact is None


def _stopped_during_a_failed_turn(tmp_path: Path):
    """Beta is stopped (three turns without the owed answer) while the turn on alpha's question fails."""
    store = _checked_store(tmp_path)
    store.set_operator_facing("beta")
    gate = _checked_gate(store)
    for index in range(3):
        _record_delivery_exhaustion(store, gate, request_id=f"q-trip-{index}", compliance_dominant=True)
    stop = deepcopy(gate._load()["breakers"]["beta"])
    _checked_gate(store).reset_compliance_breaker(actor="beta", reason="test setup")
    question = store.send(sender="alpha", recipient="beta", kind="question", body="Choose",
                          meta={"request_id": "q-1"})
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
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA)
        return _answer(tmp_path, action)

    def start(generation: str):
        live = _checked_gate(store, fence=generation, producer_alive=lambda *_: False)
        _start(store, drive, live, generation=generation)
        return live

    return start, turns, lambda: _answers(store, question)


@pytest.mark.parametrize("case", ["nothing saved", "started while stopped", "something may be saved",
                                  "blocked for another reason", "answered by hand"])
def test_a_question_left_blocked_is_freed_only_if_it_cannot_be_answered_twice(tmp_path, monkeypatch, case):
    start, turns, answers = _stopped_during_a_failed_turn(tmp_path)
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
    elif case == "answered by hand":
        gate.store.send(sender="beta", recipient="alpha", kind="message", body="by hand", meta={"request_id": "q-1"})

    start("gen-2")

    expected = {"nothing saved": (["initial", "recovery"], ["Proceed"]),
                "started while stopped": (["initial", "recovery"], ["Proceed"]),
                "answered by hand": (["initial"], ["by hand"])}.get(case, (["initial"], []))
    assert (turns, answers()) == expected


def _left_blocked_and_held(tmp_path: Path, monkeypatch, *, owner: bool):
    """Both faults on one agent: the question an older wrapper left blocked, and #1327's hold for a read position that
    could not be saved, as this version writes it (it names beta) or as 0.108.0 did (it names nobody)."""
    start, turns, answers = _stopped_during_a_failed_turn(tmp_path)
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
