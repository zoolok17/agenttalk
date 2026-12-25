"""#1194, option C: what master does with an operator question for a stopped agent and for a handed-over question.

Option C exempts nothing when a question is taken in, so master's own stop check and hand-over checks apply. These
tests pin that down. They come from the old draft pull request #1251 (the ``_trip`` helper of ede9d80d, the tests of
48eed3d7, e22d063b and b9b5bbc2), adapted to master: the old exemption is gone, so nothing here imitates it, and the
answer goes out with the command the turn was given. Of the retry, restart and park cases of 48eed3d7, the two park
cases are here, each wrapper start with its own fence; the retry, restart and interrupted cases are left out, because
after them the question is not answered without help, also for an ordinary question (reported in #1194).
"""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, usage_park
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot
from test_owed_action_detection import _gate, _policy, _record, _record_delivery_exhaustion, _store


def _trip(store):
    """Stop beta: trip its compliance breaker with three compliance-dominant delivery exhaustions."""
    gate = _gate(store)
    for index in range(3):
        _record_delivery_exhaustion(store, gate, request_id=f"q-trip-{index}", compliance_dominant=True)
    return gate


def _ledger(gate):
    return json.loads(gate.path.read_text(encoding="utf-8"))


def _answer(tmp_path, record):
    """Beta passes the operator's answer on with the command its turn was given. Option C takes an operator question
    in like any other, so the turn owes that reply (a relay command sent on its own inside the turn is not counted:
    the #1193 case that stays open)."""
    action = record["owed_action"]
    Path(action["draft_path"]).write_text("Proceed", encoding="utf-8")
    assert cli.main(["--root", str(tmp_path), *action["argv"][3:], "--quiet"]) == 0


def _answered(store, question):
    """The operator's answer reached alpha, linked to the question, and no decision is left waiting."""
    messages = store.valid_messages()
    answers = [m.body for m in messages if m.sender == "beta" and (m.meta or {}).get("in_reply_to") == question.id]
    group = [m for m in messages if (m.meta or {}).get("request_id") == question.meta["request_id"]]
    return (
        answers,
        threads.operator_question_status(group, "beta", question.id),
        threads.pending_operator_questions(store, messages),
    )


def _operator_question(store, rid):
    return store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Choose",
        meta={"request_id": rid, "needs_operator": "true"},
    )


# --- an operator question to an agent that is already stopped ----------------------------------------------------


@pytest.mark.parametrize("stopped", [False, True], ids=["running", "stopped"])
def test_an_operator_question_to_a_stopped_agent_waits_until_the_stop_clears(tmp_path, stopped):
    store = _store(tmp_path)
    store.set_operator_facing("beta")
    gate = _trip(store) if stopped else _gate(store)
    question = _operator_question(store, "esc-breaker")
    cursor_before = store.cursor("beta")
    calls = []

    def answer(record):
        calls.append(record["id"])
        _answer(tmp_path, record)
        return loop.DriveOutcome(ok=True)

    def run():
        return loop.run_loop(
            store, "beta", answer, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_turns=1, max_polls=5
        )

    if stopped:
        assert run() == 0
        assert calls == [] and store.cursor("beta") == cursor_before
        gate.reset_compliance_breaker(actor="beta", reason="repaired")
    assert run() == 1
    assert calls == [question.id]
    assert _answered(store, question) == (["Proceed"], "answered", [])


@pytest.mark.parametrize("park", ["usage_resume", "config_reprobe"])
def test_a_parked_operator_question_waits_for_the_stop_and_is_answered_after(tmp_path, monkeypatch, park):
    """The question is parked (a usage limit, or a launch that never started), the agent is stopped, and the wrapper
    is started again with the earlier wrapper's process gone, so the new start lifts the park and only the stop can
    hold the question: no turn while stopped; after the stop clears, the next start (a usage park) or the same wrapper
    (a launch to probe again) gives the turn, and the operator's answer goes out."""
    store = _store(tmp_path)
    store.set_operator_facing("beta")
    tripped = deepcopy(_trip(store)._load()["breakers"]["beta"])
    _gate(store).reset_compliance_breaker(actor="beta", reason="test setup")
    question = _operator_question(store, "esc-parked")
    calls = []
    should_answer = False

    def drive(record):
        calls.append(record["id"])
        if not should_answer:
            return loop.DriveOutcome(
                ok=False,
                failure_class=loop.CLASS_INFRA,
                limit_fact=usage_park.FACT_USAGE_LIMIT,
                limit_window="five_hour",
                limit_provider="claude",
            )
        _answer(tmp_path, record)
        return loop.DriveOutcome(ok=True)

    def run(generation, polls, **gate_kw):
        """One wrapper start: its gate's fence is its generation, as in a real start."""
        gate = _gate(store, fence=generation, **gate_kw)
        return gate, loop.run_loop(
            store,
            "beta",
            drive,
            commit_gate=gate,
            clock=lambda: 0.0,
            sleep=lambda _: None,
            max_turns=1,
            max_polls=polls,
            wrapper_generation=generation,
            usage_limit_park=True,
        )

    if park == "usage_resume":
        assert run("gen-1", 1)[1] == 0
        assert store.attempt_record("beta", question.id)["park_state"] == "parked"
    else:
        at = "2026-08-25T00:00:00Z"
        store.record_attempt_start("beta", {"id": question.id}, attempt_id="a0a0a0a0a0a0", at=at)
        store.record_attempt_result(
            "beta",
            question.id,
            failure_class=loop.CLASS_CONFIG_BLOCKED,
            summary=loop.NEVER_STARTED_REMEDY,
            at=at,
            never_started_first_at=at,
            never_started_consecutive=2,
            promoted_by_generation="gen-1",
        )
    # every later start is a real restart: the earlier wrapper's process is gone, so a new start lifts the park and
    # only the stop can hold the question
    monkeypatch.setattr(obligations, "_process_liveness", lambda _: obligations.PROC_DEAD)
    gone = {"producer_alive": lambda *_: False}
    gate = _gate(store, fence="gen-2", **gone)
    with store._exclusive_lock(gate.path.with_suffix(".lock"), timeout=10):
        ledger = gate._load()
        ledger["breakers"]["beta"] = tripped
        gate._write(ledger)
    assert run("gen-2", 5, **gone)[1] == 0
    before = [question.id] if park == "usage_resume" else []
    assert calls == before and store.cursor("beta") != question.id
    gate.reset_compliance_breaker(actor="beta", reason="repaired")
    should_answer = True
    assert run("gen-3" if park == "usage_resume" else "gen-2", 5, **gone)[1] == 1
    assert calls == before + [question.id]
    assert _answered(store, question) == (["Proceed"], "answered", [])


# --- an operator question handed over to another agent -------------------------------------------------------------


def _handed_over(tmp_path):
    """Beta took in an operator question, and the copy for gamma is published; the hand-over itself is not finished
    yet: the state that a crash between the two steps leaves behind."""
    store = _store(tmp_path)
    _operator_question(store, "esc-transfer")
    source = _gate(store, policy_agents=("beta", "gamma"))
    source_record = _record(store)
    admitted = source.admit_or_finalize(source_record)  # option C: taken in like any other question
    assert admitted.key is not None
    policy = _policy("gamma", "beta")
    target = store.send(
        sender=admitted.key.requester,
        recipient="gamma",
        kind="question",
        body="handed-over question",
        meta={
            "request_id": admitted.key.correlation_id,
            "needs_operator": "true",
            "transfer_from_key_digest": admitted.key.digest,
            "transfer_policy_generation": policy.generation,
        },
    )
    destination = _gate(store, agent="gamma", fence="wrapper-gamma", policy_agents=("gamma", "beta"))
    return store, source, source_record, admitted, target, destination, policy


def _gamma_turns(store, destination):
    calls = []

    def drive(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    loop.run_loop(store, "gamma", drive, commit_gate=destination, clock=lambda: 0.0, sleep=lambda _: None, max_polls=1)
    return calls


def test_an_unfinished_hand_over_is_cancelled_without_work_and_the_original_stays_open(tmp_path):
    store, source, _, admitted, target, destination, _ = _handed_over(tmp_path)
    assert _gamma_turns(store, destination) == []
    transitions = _ledger(destination)["transitions"]
    assert any(t["transition"] == "TRANSFER_TARGET_ABORTED" and t["source_id"] == target.id for t in transitions)
    assert _ledger(source)["obligations"][admitted.key.digest]["state"] == "open"
    assert store.cursor("gamma") == target.id


def test_a_finished_hand_over_makes_the_new_agent_owe_the_question(tmp_path):
    store, source, source_record, admitted, target, destination, policy = _handed_over(tmp_path)
    current = source.resolve(source_record)
    roster = source.roster_snapshot()
    source.transfer(
        source_record,
        admitted.key,
        destination="gamma",
        new_inbound_id=target.id,
        destination_policy=policy,
        actor="lead",
        expected_roster_revision=roster["revision"],
        expected_revision=current.scoped_revision,
    )
    assert _gamma_turns(store, destination) == [target.id]
    assert target.id in _ledger(destination)["inbound_index"]


@pytest.mark.parametrize(
    "mark",
    [
        {"transfer_from_key_digest": "not-a-digest", "transfer_policy_generation": "0" * 64},
        {"transfer_from_key_digest": "a" * 64},
        {"transfer_policy_generation": "b" * 64},
    ],
    ids=["digest-not-hex", "digest-only", "generation-only"],
)
def test_an_operator_question_with_a_damaged_hand_over_mark_is_recorded_as_unknown(tmp_path, mark):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_operator_facing("beta")
    store.write_waiting(
        "beta", {"mode": "wrapper-loop", "wrapper_generation": "test", "wait_token": "test", "pid": os.getpid()}
    )
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {"beta": {"grade": DETECTION_GRADE}}}, "beta")
    gate = DetectionCommitGate(store, "beta", policy, fence="test")
    inbound = store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Choose",
        meta={"request_id": "esc-bad-mark", "needs_operator": "true", **mark},
    )
    calls = []

    def drive(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    loop.run_loop(
        store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_turns=1, max_polls=20
    )
    steps = [t["transition"] for t in _ledger(gate)["transitions"] if t["source_id"] == inbound.id]
    assert "CLASSIFICATION_UNKNOWN" in steps and "SEMANTICALLY_NOT_OWED" not in steps
    # unknown falls back to the old commit: one ordinary turn, then the cursor moves on
    assert calls == [inbound.id] and store.cursor("beta") == inbound.id
