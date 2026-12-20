"""Questions that share a request id belong to their individual broadcasters."""

from dataclasses import replace
from datetime import datetime, timezone
import json
import shlex
import time

import pytest

from agenttalk import checkpoint, cli, coordination_stall, deadman, doctor, lead_loop_cadence, threads, web
from agenttalk.store import Store
from agenttalk.wrapper.obligations import note_manual_close
from agenttalk.wrapper import recv_api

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


def test_issue_reproduction_direct_question_while_broadcast_is_open(tmp_path):
    bus = setup_bus(tmp_path)
    rid = "q-1"
    for sender, subject, body in [("alice", "from alice", "A?"), ("bob", "from bob", "B?")]:
        assert run(bus, "broadcast", "--from", sender, "--all", "--kind", "question", "--subject", subject,
                   "--meta", f"request_id={rid}", "-m", body) == 0
    assert run(bus, "rescind", "--from", "alice", "--to-request", rid, "-m", "no longer needed") == 0
    assert run(bus, "check", "--for", "carol", "--to-request", rid) == 0
    assert run(bus, "send", "--from", "bob", "--to", "carol", "--kind", "question",
               "--subject", "bob asks again", "--meta", f"request_id={rid}", "-m", "B again?") == 0
    assert run(bus, "check", "--for", "carol", "--to-request", rid) == 0
    assert run(bus, "reply", "--from", "carol", "--to-request", rid, "--kind", "message", "-m", "answer") == 0
    assert bus.valid_messages()[-1].recipient == "bob"
    bob = next(t for t in threads.derive_threads(bus.valid_messages(), agent="bob", cursor="")
               if t.request_id == rid and t.opener_sender == "bob")
    assert bob.state == "reply-waiting" and bob.responded == ["carol"]
    assert not bob.rescinded_by


def test_dashboard_keeps_question_broadcast_senders_separate(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")

    def visible():
        return [r for r in web._derive_root_thread_sets(
            bus, bus.valid_messages(), ["alice", "bob", "carol"], None).active if r["request_id"] == RID]

    assert {r["opener"] for r in visible()} == {"alice", "bob"}
    cancel(bus)
    assert [r["opener"] for r in visible()] == ["bob"]
    assert answer(bus).recipient == "bob"
    assert [r["opener"] for r in visible()] == ["bob"]


@pytest.mark.parametrize("reader", ["checkpoint", "coordination", "deadman", "doctor_lead", "doctor_tasks",
                                  "cadence", "web", "recv", "cli"])
def test_readers_keep_later_broadcast_open(tmp_path, monkeypatch, reader):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
    broadcast(bus, "bob")
    seen = []
    derive = threads.derive_threads

    def observe(*args, **kwargs):
        result = derive(*args, **kwargs)
        if kwargs.get("agent") == "carol":
            seen.extend(t for t in result if t.request_id == RID and t.opener_sender == "bob")
        return result

    monkeypatch.setattr(threads, "derive_threads", observe)
    monkeypatch.setattr(web, "derive_threads", observe)
    monkeypatch.setattr(bus, "operator_facing", lambda: "carol")
    monkeypatch.setattr(bus, "agent_active", lambda *args, **kwargs: False)
    now = datetime(2100, 1, 1, tzinfo=timezone.utc)
    actions = {
        "checkpoint": lambda: checkpoint._collect_bus_state(bus, "carol", deadline=time.monotonic() + 60),
        "coordination": lambda: coordination_stall._thread_rows(bus, bus.valid_messages(), "carol", now),
        "deadman": lambda: deadman.check(bus, threshold_seconds=1, now=now),
        "doctor_lead": lambda: doctor._check_lead_unarmed(bus),
        "doctor_tasks": lambda: doctor._check_declined_lead_tasks(bus),
        "cadence": lambda: lead_loop_cadence.build_cadence_snapshot(bus, "carol", now_epoch=now.timestamp()),
        "web": lambda: web._derive_root_thread_sets(bus, bus.valid_messages(), ["carol"], None),
        "recv": lambda: recv_api._terminal_state(bus, "carol", RID),
        "cli": lambda: threads.derive_threads(bus.valid_messages(), agent="carol", cursor="",
                                              closed_rids=cli._closed_rids(bus, "carol")),
    }
    actions[reader]()
    assert seen and all(row.state == "owed-inbound" for row in seen)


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


def owed_hints(bus, capsys):
    """The reply hint of each question that Carol still owes, by asker, the same in both outputs of ``sync``."""
    capsys.readouterr()
    assert run(bus, "sync", "--for", "carol", "--json") == 0
    found = json.loads(capsys.readouterr().out)["threads"]
    hints = {t["peer"]: t["hint"] for t in found if t["state"] == "owed-inbound"}
    assert run(bus, "sync", "--for", "carol") == 0
    shown = capsys.readouterr().out
    assert all(f"-> {hint}\n" in shown for hint in hints.values())
    return hints


def follow(bus, hint):
    """Run the printed command as Carol, and return who got the answer."""
    program, *command = shlex.split(hint, comments=True)
    assert program == "agenttalk" and run(bus, *command, "-m", "answer", "--quiet") == 0
    return bus.valid_messages()[-1].recipient


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")])
def test_each_owed_row_has_a_hint_that_answers_its_own_sender(tmp_path, capsys, monkeypatch, order):
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    hints = owed_hints(bus, capsys)
    assert set(hints) == {"alice", "bob"}
    assert [follow(bus, hints[sender]) for sender in order] == list(order)
    assert owed_hints(bus, capsys) == {}


def test_the_hint_still_names_the_sender_when_the_later_question_is_answered(tmp_path, capsys, monkeypatch):
    """``reply --to-request`` goes to the latest asker, also when only the older question is still open."""
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    assert answer(bus).recipient == "bob"
    hints = owed_hints(bus, capsys)
    assert list(hints) == ["alice"] and follow(bus, hints["alice"]) == "alice"
    assert owed_hints(bus, capsys) == {}


def test_the_hint_for_one_sender_is_unchanged(tmp_path, capsys):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "alice")  # asked twice, still one sender and one row
    assert owed_hints(bus, capsys) == {"alice": f"agenttalk reply --to-request {RID}   # you owe a response"}
