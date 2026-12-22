"""A provider resume or launch re-probe still observes the breaker."""

from copy import deepcopy

import pytest

from agenttalk import cli
from agenttalk.wrapper import loop, usage_park
from test_prc1_breaker_meetings import _trip
from test_owed_action_detection import _store


@pytest.mark.parametrize("park", ["usage_resume", "config_reprobe"])
def test_parked_operator_question_waits_for_breaker(tmp_path, park):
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
        meta={"request_id": "esc-parked", "needs_operator": "true"},
    )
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
                    "esc-parked",
                    "-m",
                    "Proceed",
                    "--quiet",
                ]
            )
            == 0
        )
        return loop.DriveOutcome(ok=True)

    def run(generation, polls):
        return loop.run_loop(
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
        assert run("gen-1", 1) == 0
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
    with store._exclusive_lock(gate.path.with_suffix(".lock"), timeout=10):
        ledger = gate._load()
        ledger["breakers"]["beta"] = tripped_breaker
        gate._write(ledger)
    assert run("gen-2", 5) == 0
    before = [question.id] if park == "usage_resume" else []
    assert calls == before and store.cursor("beta") != question.id
    gate.reset_compliance_breaker(actor="beta", reason="repaired")
    should_answer = True
    assert run("gen-2", 5) == 1
    assert calls == before + [question.id]
