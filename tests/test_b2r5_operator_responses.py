"""Marked requests keep their cards until the right kind of answer arrives."""

import pytest

from agenttalk import threads, web
from agenttalk.store import Store


KINDS = {
    "question": ("message", {}),
    "task": ("task-response", {"status": "done"}),
    "proposal": ("proposal-response", {"status": "accepted"}),
    "review-request": ("review-result", {"status": "approved"}),
}


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["worker", "liaison"])
    store.set_role("liaison", "lead")
    return store


def send(bus, kind, *, reply_to=None, status=None):
    meta = {"request_id": "b2r5"}
    if reply_to is None:
        meta["needs_operator"] = "true"
        return bus.send(sender="worker", recipient="liaison", kind=kind, body="Please decide", meta=meta)
    meta.update(status or {})
    meta["in_reply_to"] = reply_to.id
    return bus.send(sender="liaison", recipient="worker", kind=kind, body="still working", meta=meta)


def state_and_cards(bus):
    [thread] = threads.derive_threads(bus.valid_messages(), agent="liaison", cursor="", closed_rids=set())
    return thread.operator_state, [row["question_id"] for row in web._web_needs_operator(bus, "liaison")]


@pytest.mark.parametrize("opener_kind", KINDS)
@pytest.mark.parametrize("chatter_kind", ["message", "note"])
def test_chatter_only_answers_marked_questions(bus, opener_kind, chatter_kind):
    opener = send(bus, opener_kind)
    assert state_and_cards(bus) == ("pending", [opener.id])

    send(bus, chatter_kind, reply_to=opener)
    if opener_kind == "question":
        assert state_and_cards(bus) == ("answered", [])
    else:
        assert state_and_cards(bus) == ("pending", [opener.id])
        kind, status = KINDS[opener_kind]
        send(bus, kind, reply_to=opener, status=status)
        assert state_and_cards(bus) == ("answered", [])


@pytest.mark.parametrize("opener_kind", KINDS)
def test_each_marked_opener_accepts_its_own_answer(bus, opener_kind):
    opener = send(bus, opener_kind)
    kind, status = KINDS[opener_kind]
    send(bus, kind, reply_to=opener, status=status)
    assert state_and_cards(bus) == ("answered", [])


@pytest.mark.parametrize(
    "opener_kind,wrong_kind",
    [(a, b) for a in KINDS if a != "question" for b in KINDS if b != "question" and b != a],
)
def test_other_typed_answers_leave_the_card_waiting(bus, opener_kind, wrong_kind):
    opener = send(bus, opener_kind)
    kind, status = KINDS[wrong_kind]
    send(bus, kind, reply_to=opener, status=status)
    assert state_and_cards(bus) == ("pending", [opener.id])
