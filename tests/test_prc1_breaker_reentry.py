"""A tripped breaker holds paid retries and leaves operator questions pending."""

from copy import deepcopy
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.wrapper import loop, obligations
from test_prc1_breaker_meetings import _trip
from test_owed_action_detection import _gate, _store
from agenttalk.wrapper import recv_api


@pytest.mark.parametrize("path", ["retry", "restart", "scoped_resume", "interrupted_resume"])
def test_operator_retry_waits_for_breaker_and_answers_after_reset(tmp_path, monkeypatch, path):
    store = _store(tmp_path)
    store.set_operator_facing("beta")
    gate = _trip(store)
    tripped_breaker = deepcopy(gate._load()["breakers"]["beta"])
    gate.reset_compliance_breaker(actor="beta", reason="test setup")

    def trip_again():
        with store._exclusive_lock(gate.path.with_suffix(".lock"), timeout=10):
            ledger = gate._load()
            ledger["breakers"]["beta"] = deepcopy(tripped_breaker)
            gate._write(ledger)

    question = store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Choose",
        meta={"request_id": "esc-reentry", "needs_operator": "true"},
    )
    calls = []
    should_answer = False

    def drive(record):
        calls.append(record["id"])
        if should_answer:
            assert (
                cli.main(
                    [
                        "--root",
                        str(tmp_path),
                        "relay",
                        "operator-answer",
                        "--from",
                        "beta",
                        "--to-request",
                        "esc-reentry",
                        "-m",
                        "Proceed",
                        "--quiet",
                    ]
                )
                == 0
            )
            return loop.DriveOutcome(ok=True)
        if path == "retry":
            trip_again()
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            interrupted=path == "interrupted_resume",
            interruption_kind="turn_watchdog" if path == "interrupted_resume" else None,
        )

    def run(polls, scoped=False):
        return loop.run_loop(
            store,
            "beta",
            drive,
            commit_gate=gate,
            clock=lambda: 0.0,
            sleep=lambda _: None,
            max_turns=1,
            max_polls=polls,
            only_request_id="esc-reentry" if scoped else None,
            manage_waiting=False,
        )

    if path == "retry":
        assert run(5) == 0
    else:
        scoped = path == "scoped_resume"
        assert run(1, scoped) == 0
        trip_again()
        if path == "restart":
            monkeypatch.setattr(obligations, "_process_liveness", lambda _: obligations.PROC_DEAD)
            gate = _gate(store, fence="wrapper-restarted", producer_alive=lambda *_: False)
        assert run(5, scoped) == 0
    assert calls == [question.id]
    assert store.cursor("beta") != question.id
    gate.reset_compliance_breaker(actor="beta", reason="repaired")
    should_answer = True
    assert run(5, path == "scoped_resume") == 1
    assert calls == [question.id, question.id]
    answers = [m for m in store.messages_for("alpha") if (m.meta or {}).get("operator_answer") == "true"]
    assert len(answers) == 1 and answers[0].body == "Proceed"


@pytest.mark.parametrize("scoped", [False, True])
def test_previously_admitted_operator_question_waits_at_dispatch(tmp_path, monkeypatch, scoped):
    store = _store(tmp_path)
    store.set_operator_facing("beta")
    gate = _trip(store)
    tripped_breaker = deepcopy(gate._load()["breakers"]["beta"])
    gate.reset_compliance_breaker(actor="beta", reason="test setup")
    question = store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Choose",
        meta={"request_id": "esc-old", "needs_operator": "true"},
    )
    record = recv_api.next_record(store, "beta")
    eligibility = gate._eligibility
    with monkeypatch.context() as prior:
        prior.setattr(
            gate,
            "_eligibility",
            lambda rec, **kwargs: eligibility({**rec, "meta": {**rec["meta"], "needs_operator": "false"}}, **kwargs),
        )
        assert gate.admit_or_finalize(record).key is not None
    with store._exclusive_lock(gate.path.with_suffix(".lock"), timeout=10):
        ledger = gate._load()
        ledger["breakers"]["beta"] = tripped_breaker
        gate._write(ledger)
    calls = []

    def answer(dispatched):
        calls.append(dispatched["id"])
        action = dispatched["owed_action"]
        Path(action["draft_path"]).write_text("Proceed", encoding="utf-8")
        assert cli.main(["--root", str(tmp_path), *action["argv"][3:], "--quiet"]) == 0
        return loop.DriveOutcome(ok=True)

    def run():
        return loop.run_loop(
            store,
            "beta",
            answer,
            commit_gate=gate,
            clock=lambda: 0.0,
            sleep=lambda _: None,
            max_turns=1,
            max_polls=5,
            manage_waiting=False,
            only_request_id="esc-old" if scoped else None,
        )

    assert run() == 0
    assert calls == [] and store.cursor("beta") != question.id
    gate.reset_compliance_breaker(actor="beta", reason="repaired")
    assert run() == 1
    assert calls == [question.id]
