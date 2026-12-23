"""#1194: an operator question skips admission, but a stopped agent still does not get it (as before #1194)."""

import pytest

from agenttalk import cli
from agenttalk.wrapper import loop
from test_owed_action_detection import _gate, _record_delivery_exhaustion, _store


def _trip(store):
    """Trip beta's compliance breaker with three compliance-dominant delivery exhaustions."""
    gate = _gate(store)
    for index in range(3):
        _record_delivery_exhaustion(store, gate, request_id=f"q-trip-{index}", compliance_dominant=True)
    return gate


@pytest.mark.parametrize("tripped", [False, True])
def test_operator_question_waits_for_breaker_then_is_answered(tmp_path, tripped):
    store = _store(tmp_path)
    store.set_operator_facing("beta")
    gate = _trip(store) if tripped else _gate(store)
    question = store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Choose",
        meta={"request_id": "esc-breaker", "needs_operator": "true"},
    )
    cursor_before = store.cursor("beta")
    calls = []

    def answer(record):
        calls.append(record["id"])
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
                    "esc-breaker",
                    "-m",
                    "Proceed",
                    "--quiet",
                ]
            )
            == 0
        )
        return loop.DriveOutcome(ok=True)

    def run():
        return loop.run_loop(
            store, "beta", answer, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_turns=1, max_polls=5
        )

    if tripped:
        assert run() == 0
        assert calls == [] and store.cursor("beta") == cursor_before
        gate.reset_compliance_breaker(actor="beta", reason="repaired")
    assert run() == 1
    assert calls == [question.id]
    answers = [m for m in store.messages_for("alpha") if (m.meta or {}).get("operator_answer") == "true"]
    assert len(answers) == 1 and answers[0].body == "Proceed"


def test_a_stopped_agent_still_gets_an_ordinary_message_as_before(tmp_path):
    """Control: only operator questions wait; holding other messages for a stopped agent is #1204's change."""
    store = _store(tmp_path)
    gate = _trip(store)
    note = store.send(sender="alpha", recipient="beta", kind="message", body="work", meta={})
    calls = []

    def drive(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    loop.run_loop(store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_polls=1)
    assert calls == [note.id]
