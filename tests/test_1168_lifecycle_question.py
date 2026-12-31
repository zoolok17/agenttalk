"""Lifecycle signals do not answer direct or group questions."""

import pytest

from agenttalk import threads
from agenttalk.store import Store


@pytest.mark.parametrize("kind", ["wake", "release", "end"])
@pytest.mark.parametrize("group", [False, True], ids=["direct", "group"])
def test_signal_leaves_question_owed_until_actual_answer(tmp_path, kind, group):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    rid = "q-1168"
    meta = {"request_id": rid}
    for recipient in ["bob", "carol"] if group else ["bob"]:
        store.send(
            sender="alice",
            recipient=recipient,
            kind="question",
            body="question",
            meta={**meta, **({"broadcast_id": rid} if group else {})},
        )
    if group:
        store.send(sender="carol", recipient="alice", kind="message", body="answer", meta=meta)
    store.send(sender="bob", recipient="alice", kind=kind, body="signal", meta=meta)

    def rows(agent):
        messages = store.valid_messages()
        return [
            row
            for row in threads.derive_threads(messages, agent=agent, cursor=messages[-1].id)
            if row.request_id == rid and row.opener_sender == "alice"
        ]

    [asker] = rows("alice")
    [member] = rows("bob")
    assert (asker.state, member.state) == ("open-outbound", "owed-inbound")
    if group:
        assert (asker.responded, asker.pending) == (["carol"], ["bob"])
    assert threads.terminal_responses(store.valid_messages(), "alice") == {}

    answer = store.send(sender="bob", recipient="alice", kind="message", body="answer", meta=meta)
    assert (rows("alice")[0].state, rows("bob")[0].state) == ("closed", "closed")
    assert threads.terminal_responses(store.valid_messages(), "alice")[rid][1].id == answer.id
