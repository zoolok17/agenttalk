"""#1165: a question stays open until the asked member answers it. A proposal, a question or other new work sent back
under the same request id is not an answer; a message, a note or a typed response is."""

import pytest

from agenttalk import lead_relay, threads
from agenttalk.store import Store

RID = "q-1165"
SENT_BACK = ["question", "proposal", "review-request", "task"]
ANSWERS = [
    ("message", None),
    ("note", None),
    ("review-result", "approved"),
    ("proposal-response", "accepted"),
    ("task-response", "done"),
]


def setup_bus(tmp_path):
    bus = Store(tmp_path)
    bus.init(["alice", "bob", "carol", "dave"])
    return bus


def send(bus, sender, recipient, kind, **meta):
    return bus.send(sender=sender, recipient=recipient, kind=kind, body="x", meta={"request_id": RID, **meta})


def ask(bus, sender, how):
    """One question to carol, or one to carol and dave as a group."""
    group = {"broadcast_id": RID} if how == "group" else {}
    for recipient in ["carol", "dave"] if group else ["carol"]:
        send(bus, sender, recipient, "question", **group)


def states(bus, asker):
    """How carol and the asker see the asker's question, when everything that was sent has been read."""
    messages = bus.valid_messages()
    return [
        row.state
        for seat in ("carol", asker)
        for row in threads.derive_threads(messages, agent=seat, cursor=messages[-1].id)
        if row.request_id == RID and row.opener_sender == asker
    ]


@pytest.fixture(params=["one-asker", "asked-first", "asked-second"])
def asked(request, tmp_path):
    """``ask(how)`` puts alice's question on the bus, alone or beside one of bob."""
    bus = setup_bus(tmp_path)

    def put(how):
        for sender in {"one-asker": ["alice"], "asked-first": ["alice", "bob"]}.get(request.param, ["bob", "alice"]):
            ask(bus, sender, how)
        return bus, request.param != "one-asker"

    return put


@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind", SENT_BACK)
def test_what_is_sent_back_does_not_close_the_question(asked, kind, how):
    bus, two = asked(how)
    send(bus, "carol", "alice", kind)
    assert states(bus, "alice") == ["owed-inbound", "open-outbound"]
    assert threads.terminal_responses(bus.valid_messages(), "alice") == {}
    send(bus, "alice", "carol", "message")  # what alice says to it changes nothing either
    assert states(bus, "alice") == ["owed-inbound", "open-outbound"]
    answer = send(bus, "carol", "alice", "message")
    if how == "group":
        assert states(bus, "alice") == ["closed", "open-outbound"]  # dave has not answered yet
        answer = send(bus, "dave", "alice", "message")
    assert states(bus, "alice") == ["closed", "closed"]
    assert threads.terminal_responses(bus.valid_messages(), "alice")[RID][1].id == answer.id
    if two:
        assert states(bus, "bob") == ["owed-inbound", "open-outbound"]


@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind, status", ANSWERS)
def test_every_answering_kind_still_closes_the_question(asked, kind, status, how):
    bus, _two = asked(how)
    send(bus, "carol", "alice", kind, **({"status": status} if status else {}))
    if how == "group":
        send(bus, "dave", "alice", "message")
    assert states(bus, "alice") == ["closed", "closed"]


@pytest.mark.parametrize("kind", SENT_BACK)
def test_a_new_question_after_the_answer_does_not_open_it_again(tmp_path, kind):
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "direct")
    answer = send(bus, "carol", "alice", "message")
    send(bus, "carol", "alice", kind)
    assert states(bus, "alice") == ["closed", "closed"]
    assert threads.terminal_responses(bus.valid_messages(), "alice")[RID][1].id == answer.id


@pytest.mark.parametrize("kind", ["question", "proposal"])
def test_the_lead_owes_no_result_until_the_question_is_answered(tmp_path, kind):
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "direct")
    bus.send(sender="dave", recipient="alice", body="waiting", meta={"waiting_on": RID})
    send(bus, "carol", "alice", kind)
    assert lead_relay.derive(bus.valid_messages(), "alice") == []
    answer = send(bus, "carol", "alice", "message")
    [owed] = lead_relay.derive(bus.valid_messages(), "alice")
    assert (owed.state, owed.result_id, owed.seat) == (lead_relay.OWED, answer.id, "dave")


@pytest.mark.parametrize("kind", ["question", "proposal"])
def test_an_operator_question_stays_pending_when_the_liaison_asks_back(tmp_path, kind):
    bus = setup_bus(tmp_path)
    send(bus, "alice", "carol", "question", needs_operator="true")
    send(bus, "carol", "alice", kind)
    assert [row.operator_state for row in threads.pending_operator_questions(bus, bus.valid_messages())] == ["pending"]
    send(bus, "carol", "alice", "message")
    assert threads.pending_operator_questions(bus, bus.valid_messages()) == []
