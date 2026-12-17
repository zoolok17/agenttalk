"""Questions that share a request id belong to their individual broadcasters."""

from dataclasses import replace
import json

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store
from agenttalk.wrapper.obligations import note_manual_close

RID = "q-1122"


def setup_bus(tmp_path):
    bus = Store(tmp_path)
    bus.init(["alice", "bob", "carol"])
    return bus


def run(bus, *args):
    return cli.main(["--root", str(bus.root), *args])


def broadcast(bus, sender):
    assert run(bus, "broadcast", "--from", sender, "--all", "--kind", "question",
               "--meta", f"request_id={RID}", "-m", "question", "--quiet") == 0


def cancel(bus):
    assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "-m", "cancel") == 0


def rows(bus, agent):
    return [t for t in threads.derive_threads(bus.valid_messages(), agent=agent, cursor="") if t.request_id == RID]


def answer(bus):
    assert run(bus, "reply", "--from", "carol", "--to-request", RID, "--kind", "message",
               "-m", "answer", "--quiet") == 0
    return bus.valid_messages()[-1]


def test_check_uses_latest_question_even_if_the_older_sender_cancelled(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    cancel(bus)
    assert run(bus, "check", "--for", "carol", "--to-request", RID) == 0
    assert next(t for t in rows(bus, "alice") if t.opener_sender == "alice").state == "closed-superseded"


def test_answer_only_updates_the_asked_sender_overview(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    cancel(bus)
    assert answer(bus).recipient == "bob"
    bob = next(t for t in rows(bus, "bob") if t.opener_sender == "bob")
    assert bob.state == "reply-waiting" and bob.responded == ["carol"]


def test_reply_by_request_id_selects_latest_broadcaster(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    assert answer(bus).recipient == "bob"
    assert next(t for t in rows(bus, "bob") if t.opener_sender == "bob").responded == ["carol"]
    assert next(t for t in rows(bus, "alice") if t.opener_sender == "alice").responded == []


def test_one_sender_broadcast_keeps_routing_and_cancellation(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert answer(bus).recipient == "alice"
    row = rows(bus, "alice")[0]
    assert row.audience == ["bob", "carol"] and row.responded == ["carol"] and row.state == "reply-waiting"
    cancel(bus)
    assert rows(bus, "alice")[0].state == "closed-superseded"


def test_other_senders_question_is_not_a_terminal_answer(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    bus.send(sender="carol", recipient="alice", kind="message", body="answer", meta={"request_id": RID})
    assert RID not in threads.terminal_responses(bus.valid_messages(), "alice")
    bus.send(sender="alice", recipient="bob", kind="message", body="answer", meta={"request_id": RID})
    bus.send(sender="carol", recipient="bob", kind="message", body="answer", meta={"request_id": RID})
    assert threads.terminal_responses(bus.valid_messages(), "bob")[RID][0].sender == "bob"


def test_explicit_reply_and_older_broadcast_copies_keep_their_meaning(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    copies = bus.valid_messages()
    target = next(m for m in copies if m.recipient == "carol")
    old = [replace(m, meta={"request_id": RID, "broadcast_id": RID}) for m in copies]
    row = threads.derive_threads(old, agent="alice", cursor="")[0]
    assert row.audience == ["bob", "carol"] and row.pending == ["bob", "carol"]
    broadcast(bus, "bob")
    assert run(bus, "reply", "--from", "carol", "--to-id", target.id, "-m", "answer", "--quiet") == 0
    assert bus.valid_messages()[-1].recipient == "alice"


@pytest.mark.parametrize("sender", ["alice", "bob"])
def test_ack_before_later_question_does_not_close_it(tmp_path, sender):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
    broadcast(bus, sender)
    assert run(bus, "wait", "--for", "carol", "--to-request", RID, "--timeout", "1", "--quiet") == 0
    closed = cli._closed_rids(bus, "carol")
    row = next(t for t in threads.derive_threads(bus.valid_messages(), agent="carol", cursor="", closed_rids=closed)
               if t.request_id == RID and t.opener_sender == sender)
    assert row.state == "owed-inbound"


def test_old_closed_record_still_closes_later_question(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    bus._write_threadstate("carol", {RID: {"closed": True, "seen_msg_id": bus.valid_messages()[-1].id}})
    broadcast(bus, "bob")
    closed = cli._closed_rids(bus, "carol")
    assert all(t.state == "closed" for t in threads.derive_threads(
        bus.valid_messages(), agent="carol", cursor="", closed_rids=closed) if t.request_id == RID)


def test_later_question_from_answered_sender_is_open(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    answer(bus)
    assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
    broadcast(bus, "alice")
    row = next(t for t in threads.derive_threads(bus.valid_messages(), agent="carol", cursor="",
                                                 closed_rids=cli._closed_rids(bus, "carol"))
               if t.request_id == RID and t.opener_sender == "alice")
    assert row.state == "owed-inbound"


def test_sender_can_close_own_unanswered_broadcast(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert run(bus, "ack", "--for", "alice", "--to-request", RID) == 0
    row = threads.derive_threads(bus.valid_messages(), agent="alice", cursor="",
                                 closed_rids=cli._closed_rids(bus, "alice"))[0]
    assert row.state == "closed"


def test_manual_close_hook_does_not_close_inbound_after_boundary(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
    boundary = bus.read_threadstate("carol")[RID]["closed_through"]
    broadcast(bus, "bob")
    later = next(m for m in bus.valid_messages() if m.sender == "bob" and m.recipient == "carol")
    note_manual_close(bus, "carol", RID, closed_through=boundary)
    ledger = json.loads((bus.state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8"))
    closed = [e["data"]["inbound_id"] for e in ledger["transitions"] if e["transition"] == "MANUAL_CLOSE"]
    assert closed and later.id not in closed
