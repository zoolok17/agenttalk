"""Compare replies under a shared number to the released receiver."""

import itertools
from types import SimpleNamespace

import pytest

from agenttalk import cli, intents, threads, web
from agenttalk.store import Message, Store

RID = "q-x"
WORK = ["question", "task", "review-request", "proposal"]
REPLY = ["question", "message", "final"]
STATE = ["open", "answered", "withdrawn", "closed"]
ORDER = ["alice-before", "alice-after"]
PATHS = ["command", "dashboard"]
FINALS = {
    "question": ("message", {}),
    "task": ("task-response", {"status": "done", "verdict": "done"}),
    "review-request": ("review-result", {"status": "rejected", "verdict": "FIX"}),
    "proposal": ("proposal-response", {"status": "accepted"}),
}


def history(work, reply, state, order):
    messages = []
    def send(sender, recipient, kind, meta=None):
        msg = Message(id=f"m{len(messages)+1:03}", ts="2026-01-01T00:00:00Z", sender=sender,
                      recipient=recipient, kind=kind, body="text", meta={"request_id": RID, **(meta or {})})
        messages.append(msg)
        return msg
    send("carol", "bob", work)
    if state == "answered":
        kind, meta = FINALS[work]
        send("bob", "carol", kind, meta)
    if order == "alice-before":
        send("alice", "carol", "question")
    kind, meta = FINALS[work] if reply == "final" else (reply, {})
    bob = send("bob", "carol", kind, meta)
    if state == "withdrawn":
        send("carol", "bob", "rescind")
    boundary = messages[-1].id if state == "closed" else None
    if order == "alice-after":
        send("alice", "carol", "question")
    return messages, bob, ({RID: boundary} if boundary else {})


class HistoryStore:
    def __init__(self, messages, closed):
        self.messages, self.closed = messages, closed
    def valid_messages(self):
        return self.messages
    def load_config(self):
        return {"agents": ["alice", "bob", "carol"], "roles": {}, "groups": {}}
    def read_threadstate(self, _agent):
        return {rid: {"closed": True, "closed_through": end} for rid, end in self.closed.items()}


def release_receiver(work, reply, state, order, path):
    """Run only against the separately supplied 0.108.0 source to record its actual resolver."""
    messages, _, closed = history(work, reply, state, order)
    store = HistoryStore(messages, closed)
    if path == "command":
        args = SimpleNamespace(to_id=None, to_request=RID, kind=None)
        anchor, _ = cli._resolve_reply_anchor([m for m in messages if m.recipient == "carol"], "carol", args, messages)
        return anchor.sender if anchor else None
    record = {"kind": "reply", "payload": {"to_request": RID, "body": "answer"}}
    try:
        return intents._resolve_plan_semantics(store, "carol", record)["recipients"][0]
    except intents.IntentDenied:
        return None


# Filled with measurements from release-0108, not with the new routing rule.
RELEASE_RECEIVERS = {"alice-before": "bob", "alice-after": "alice"}


@pytest.mark.parametrize("work,reply,state,order,path", tuple(itertools.product(WORK, REPLY, STATE, ORDER, PATHS)))
def test_shared_number_never_changes_the_released_receiver(work, reply, state, order, path):
    messages, bob, closed = history(work, reply, state, order)
    store = HistoryStore(messages, closed)
    expected = RELEASE_RECEIVERS[order]
    if path == "command":
        args = SimpleNamespace(to_id=None, to_request=RID, kind=None)
        anchor, error = cli._resolve_reply_anchor(
            [m for m in messages if m.recipient == "carol"], "carol", args, messages, closed)
        receiver = anchor.sender if anchor else None
        if receiver is None:
            assert error and "nothing was sent" in error
    else:
        record = {"kind": "reply", "payload": {"to_request": RID, "body": "answer"}}
        try:
            receiver = intents._resolve_plan_semantics(store, "carol", record)["recipients"][0]
        except intents.IntentDenied as exc:
            assert str(exc)
            receiver = None
    pair = [m for m in messages if {m.sender, m.recipient} == {"bob", "carol"}]
    rows = threads.derive_threads(pair, agent="carol", cursor="\uffff", closed_rids=closed)
    actual_state = [row.state for row in rows if row.request_id == RID]
    print("CELL", work, reply, state, order, path, "row", actual_state, "release", expected, "head", receiver)
    assert receiver is None or receiver == expected
    alice_pair = [m for m in messages if {m.sender, m.recipient} == {"alice", "carol"}]
    alice_waits = any(row.state == "owed-inbound" for row in threads.derive_threads(
        alice_pair, agent="carol", cursor="\uffff", closed_rids=closed))
    if alice_waits and state != "closed":
        assert receiver is None
        if path == "command":
            assert f"  from bob:\n  agenttalk reply --to-id {bob.id}" in error
            assert "  from alice:\n  agenttalk reply --to-id " in error


def test_real_reply_and_dashboard_row_refuse_the_wrong_receiver(tmp_path, capsys):
    for kind in ("question", "message"):
        for path in PATHS:
            store = Store(tmp_path / (kind + "-" + path))
            store.init(["alice", "bob", "carol"])
            store.set_role("carol", "lead")
            store.send(sender="carol", recipient="bob", kind="question", body="work", meta={"request_id": RID})
            store.send(sender="alice", recipient="carol", kind="question", body="ask", meta={"request_id": RID})
            args = ["--root", str(store.root), "reply", "--from", "bob", "--to-request", RID,
                    "--kind", kind, "-m", "reply", "--quiet"]
            assert cli.main(args) == 0
            bob_message = store.valid_messages()[-1]
            before = len(store.valid_messages())
            capsys.readouterr()
            if path == "command":
                code = cli.main(["--root", str(store.root), "reply", "--from", "carol", "--to-request", RID,
                                 "-m", "answer", "--quiet"])
                error = capsys.readouterr().err
                assert code == 2 and f"from bob:\n  agenttalk reply --to-id {bob_message.id}" in error
            else:
                rows = web._derive_root_thread_sets(store, store.valid_messages(), ["alice", "bob", "carol"], None)
                # the line between Bob and Carol, from either side: a question Bob sends back leaves his own (#1165)
                bob_rows = [row for row in [*rows.active, *rows.terminal] if row.get("request_id") == RID
                            and (row.get("peer"), row.get("next_owner")) in (("bob", "carol"), ("carol", "bob"))]
                assert bob_rows
                payload = {"to_request": RID, "body": "answer"}
                question_id = bob_rows[0].get("question_id")
                if question_id:
                    payload["to_id"] = question_id
                queued = store.write_intent("reply", payload)
                intents.drain_intents(store, pid=123, max_per_tick=1)
                record = store.read_intent(queued["intent_id"])
                delivered = [m.recipient for m in store.valid_messages()[before:]]
                assert (record["state"] == "denied" and record.get("error")) or delivered == ["bob"]
            assert all(m.recipient != "alice" for m in store.valid_messages()[before:])


def test_bad_manual_close_boundary_does_not_break_reply_resolution():
    messages, _, _ = history("question", "message", "open", "alice-after")
    assert threads.waiting_answers(messages, "carol", RID, {RID: 123}) == {}
