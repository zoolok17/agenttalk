"""#1350 / #1357: the maintainers' words for an answer that may not have gone out, and the wait rule for every turn."""

import pytest

from agenttalk.wrapper import prompt, run

WAIT = (
    "When you send an answer, wait until the command prints the number of the stored message. "
    "Do not end your turn before that."
)
NOTE = "Your answer may not have gone out. Check first whether it is stored, and send it again only if it is not."


@pytest.mark.parametrize(
    "rendered",
    [
        prompt.assemble_turn_prompt({"from": "alpha", "kind": "question", "body": "q", "request_id": "q1"}),
        prompt.assemble_cadence_prompt({"agent": "beta"}, [{"kind": "outbound_reminder"}]),
        prompt.assemble_turn_prompt({"from": "alpha", "kind": "question", "body": "q"}, rules="custom rules"),
        prompt.assemble_cadence_prompt({"agent": "beta"}, [], rules="custom rules"),
    ],
    ids=["message-turn", "cadence-turn", "message-turn-custom-rules", "cadence-turn-custom-rules"],
)
def test_every_turn_carries_the_wait_rule_and_the_note(rendered):
    assert WAIT in rendered and NOTE in rendered
    assert rendered.count(WAIT) == rendered.count(NOTE) == 1  # once, also after a caller's own rules


def test_an_unknown_failed_answer_is_described_with_the_note():
    bus = run.classify_bus_execution("agenttalk reply --from beta --to-request q1 -m hi", "boom", 1)
    assert bus["kind"] == run.BUS_KIND_UNKNOWN_FAILURE
    assert NOTE.lower().rstrip(".").replace(". ", "; ") in bus["summary"]
    assert "retry with a corrected durable write" not in bus["summary"]
