"""Questions that share a request id belong to their individual broadcasters."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import linecache
import os
from pathlib import Path
import shlex
import shutil
import sys
import time

import pytest

from agenttalk import checkpoint, cli, coordination_stall, deadman, doctor, drift, intents, lead_loop_cadence, threads
from agenttalk import web, work_board
from agenttalk.store import Message, Store
from agenttalk.wrapper.obligations import note_manual_close
from agenttalk.wrapper import recv_api, run as wrapper_run, session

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
    # the safety check stops for the whole id after one cancel (the maintainers' ruling); answering Bob still works
    assert run(bus, "check", "--for", "carol", "--to-request", rid) == 3
    assert run(bus, "send", "--from", "bob", "--to", "carol", "--kind", "question",
               "--subject", "bob asks again", "--meta", f"request_id={rid}", "-m", "B again?") == 0
    assert run(bus, "check", "--for", "carol", "--to-request", rid) == 3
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


def test_check_stops_even_if_only_the_older_sender_cancelled(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    cancel(bus)
    assert run(bus, "check", "--for", "carol", "--to-request", RID) == 3
    assert next(t for t in rows(bus, "alice") if t.opener_sender == "alice").state == "closed-superseded"


def test_answer_only_updates_the_asked_sender_overview(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    cancel(bus)
    assert answer(bus).recipient == "bob"
    bob = next(t for t in rows(bus, "bob") if t.opener_sender == "bob")
    assert bob.state == "reply-waiting" and bob.responded == ["carol"]


def test_reply_by_request_id_is_refused_while_two_broadcasters_wait(tmp_path):
    """Rule 3 (#1145): it went to the latest broadcaster; both wait, so the number alone is refused."""
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    before = len(bus.valid_messages())
    assert run(bus, "reply", "--from", "carol", "--to-request", RID, "-m", "answer", "--quiet") == 2
    assert len(bus.valid_messages()) == before
    to_carol = next(m for m in bus.valid_messages() if m.sender == "bob" and m.recipient == "carol")
    assert run(bus, "reply", "--from", "carol", "--to-id", to_carol.id, "-m", "a", "--quiet") == 0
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


def owed(asker, message):
    """The hint Carol gets for one question, by asker."""
    return {asker: f"agenttalk reply --to-id {message.id} --from carol --file <answer-file>   # you owe a response"}


def follow(bus, hint):
    """Run the printed command as Carol, and return who got the answer."""
    program, *command = shlex.split(hint, comments=True)
    if "--file" in command:
        answer_file = bus.root / "answer.txt"
        answer_file.write_text("answer", encoding="utf-8")
        command[command.index("--file") + 1] = str(answer_file)
    else:
        command += ["-m", "answer"]
    assert program == "agenttalk" and run(bus, *command, "--quiet") == 0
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
    """Bob, who asked later, is answered first: the hint for Alice's older question still names Alice."""
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "bob")
    to_carol = next(m for m in bus.valid_messages() if m.sender == "bob" and m.recipient == "carol")
    assert run(bus, "reply", "--from", "carol", "--to-id", to_carol.id, "-m", "a", "--quiet") == 0
    hints = owed_hints(bus, capsys)
    assert list(hints) == ["alice"] and follow(bus, hints["alice"]) == "alice"
    assert owed_hints(bus, capsys) == {}


def test_a_group_question_that_arrives_after_the_hint_is_shown_does_not_get_the_answer(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "alice")  # asked twice, still one sender and one row
    latest = [m.id for m in bus.valid_messages() if m.recipient == "carol"][-1]
    hints = owed_hints(bus, capsys)
    broadcast(bus, "bob")
    assert follow(bus, hints["alice"]) == "alice"
    assert bus.valid_messages()[-1].meta["in_reply_to"] == latest
    assert list(owed_hints(bus, capsys)) == ["bob"]


def test_the_hint_for_a_direct_question_names_the_question(tmp_path, capsys):
    bus = setup_bus(tmp_path)
    question = bus.send(sender="alice", recipient="carol", kind="question", body="question", meta={"request_id": RID})
    assert owed_hints(bus, capsys) == owed("alice", question)

def test_sync_works_for_a_requester_who_owes_the_next_move(tmp_path, capsys):
    """A needs-info review gives the move back to the seat that asked: it has no row as somebody who was asked."""
    bus = setup_bus(tmp_path)
    bus.send(sender="carol", recipient="bob", kind="review-request", body="review", meta={"request_id": "r-1"})
    result = bus.send(sender="bob", recipient="carol", kind="review-result", body="which one?",
                      meta={"request_id": "r-1", "status": "needs-info"})
    assert run(bus, "ack", "--for", "carol") == 0
    assert owed_hints(bus, capsys) == owed("bob", result)


@pytest.mark.parametrize("bob_last", [True, False], ids=["bob answers last", "alice asks last"])
def test_the_details_for_a_review_go_to_its_reviewer_when_another_seat_carol_asked_answers(
    tmp_path, capsys, monkeypatch, bob_last
):
    """Carol asks Alice for a review and Bob a question under one id; Alice asks for details and Bob answers. The row
    that Carol owes is Alice's, and so is the message its command names, whoever wrote last (#1145, bot 5026771822)."""
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    review = bus.send(sender="carol", recipient="alice", kind="review-request", body="review", meta={"request_id": RID})
    question = bus.send(sender="carol", recipient="bob", kind="question", body="question?", meta={"request_id": RID})
    needs_info = ["--from", "alice", "--to-id", review.id, "--kind", "review-result", "--meta", "status=needs-info",
                  "--meta", "verdict=HOLD", "-m", "which one?", "--quiet"]
    bob = ["--from", "bob", "--to-id", question.id, "-m", "bob's answer", "--quiet"]
    for reply in [needs_info, bob] if bob_last else [bob, needs_info]:
        assert run(bus, "reply", *reply) == 0
    details = next(m for m in bus.valid_messages() if m.kind == "review-result")
    assert run(bus, "ack", "--for", "carol") == 0
    hints = owed_hints(bus, capsys)  # the JSON and the text output of sync
    assert hints == owed("alice", details)
    assert follow(bus, hints["alice"]) == "alice"
    assert bus.valid_messages()[-1].meta["in_reply_to"] == details.id


def turn_prompt(bus, sender, during=lambda: None):
    """The prompt of a real wrapped turn of Carol, for the first question of ``sender``. ``during`` runs when the
    prompt is written and the turn is at work."""
    prompts = []

    def spawn(_argv, stdin):
        prompts.append(stdin)
        during()
        return [json.dumps({"type": "thread.started", "thread_id": "t-1"}), json.dumps({"type": "turn.completed"})]

    drive = wrapper_run.make_drive(bus, "carol", "codex", session.SessionState(cli="codex"), ["codex"], spawn=spawn,
                                   render=False, reply_shell="bash", reply_invocation="agenttalk")
    drive(next(r for r in recv_api.records(bus, "carol") if r["from"] == sender))
    return prompts[0]


def turn_commands(bus, sender, during=lambda: None):
    """The reply commands in that prompt."""
    return [line.strip() for line in turn_prompt(bus, sender, during).splitlines()
            if line.startswith("  agenttalk reply ")]


@pytest.mark.parametrize("asked", [("alice", "bob"), ("alice", "bob", "alice")], ids=["once", "alice-asks-again"])
@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")], ids=["alice-first", "bob-first"])
def test_the_command_in_a_wrapped_turn_answers_the_sender_of_that_turn(tmp_path, capsys, asked, order):
    bus = setup_bus(tmp_path)
    for sender in asked:
        broadcast(bus, sender)
    for sender in order:
        question = next(m.id for m in bus.valid_messages() if (m.sender, m.recipient) == (sender, "carol"))
        short, from_file = turn_commands(bus, sender)
        assert follow(bus, short.replace(" -m 'your answer here'", "")) == sender
        assert bus.valid_messages()[-1].meta["in_reply_to"] == question
        assert from_file == short.replace("-m 'your answer here'", "--file <path-you-just-wrote>")
    assert owed_hints(bus, capsys) == {}


def test_a_group_question_that_arrives_during_the_turn_does_not_get_the_answer(tmp_path, capsys):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    short, _ = turn_commands(bus, "alice", during=lambda: broadcast(bus, "bob"))
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    assert list(owed_hints(bus, capsys)) == ["bob"]


@pytest.mark.parametrize("bob_asks", ["before the turn", "during the turn"])
def test_a_follow_up_message_is_answered_to_its_own_sender(tmp_path, capsys, bob_asks):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    if bob_asks == "before the turn":
        broadcast(bus, "bob")
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    bus.send(sender="alice", recipient="carol", kind="message", body="one more detail", meta={"request_id": RID})
    short, _ = turn_commands(bus, "alice", during=lambda: bob_asks == "during the turn" and broadcast(bus, "bob"))
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    assert list(owed_hints(bus, capsys)) == ["bob"]

def test_the_command_in_a_wrapped_turn_for_a_direct_question_names_the_question(tmp_path):
    bus = setup_bus(tmp_path)
    question = bus.send(sender="alice", recipient="carol", kind="question", body="question", meta={"request_id": RID})
    assert turn_commands(bus, "alice") == [
        f"agenttalk reply --from carol --to-id {question.id} -m 'your answer here'",
        f"agenttalk reply --from carol --to-id {question.id} --file <path-you-just-wrote>"]


@pytest.mark.parametrize("history, retired, newest_round", [
    ("?bob ?carol !bob !carol | ?bob ?carol", (), 5),
    ("?bob ?carol !bob !carol | ?bob ?carol !bob", (), 5),
    ("?bob ?carol !bob !carol | ?bob", (), 5),
    ("?bob ?carol !bob !carol | ?bob !carol", (), 5),
    ("?bob ?carol !bob | ?bob", ("carol",), 4),
    ("?bob ?carol | !bob", (), 1),
], ids=["all-asked-again", "one-answered-again", "only-bob-asked-again", "carol-adds-something-later",
        "carol-retired-without-an-answer", "asked-once"])  # fmt: skip
def test_a_question_asked_again_has_its_own_age_and_reminder(history, retired, newest_round):
    """Alice asks (?) and gets answers (!), a day passes (|). The row is as old as the round that still waits, and one
    round has one reminder, also while its answers come in."""
    days = [datetime(2025, 1, 1, tzinfo=timezone.utc), datetime(2025, 1, 2, tzinfo=timezone.utc)]
    messages = []
    for day, events in zip(days, history.split("|"), strict=False):
        for event in events.split():
            ends = ("alice", event[1:]) if event[0] == "?" else (event[1:], "alice")
            meta = {"request_id": RID, **({"broadcast_id": RID} if event[0] == "?" else {})}
            kind = "question" if event[0] == "?" else "message"
            messages.append(Message(f"{len(messages) + 1:03}", day.isoformat(), *ends, kind, meta=meta))
    first = messages[newest_round - 1]
    now = days[1] + timedelta(hours=1)
    row, = threads.derive_threads(messages, agent="alice", cursor="999", now=now, retired=set(retired))
    assert (row.state, row.last_msg_id) == ("open-outbound", first.id)
    assert row.age_seconds == (now - datetime.fromisoformat(first.ts)).total_seconds()

    def reminded(already, after=60):
        return [item["last_msg_id"] for item in lead_loop_cadence.cadence_actionable(
            {"threads": [row.to_dict()]}, {"last_reminded": {RID: already}}, now_epoch=0, reminder_after_seconds=after)]

    assert reminded(first.id) == []
    assert newest_round == 1 or reminded("001") == [first.id] and reminded("001", after=7200) == []


def test_the_dashboard_work_grows_with_the_messages_and_not_with_their_square(tmp_path):
    """Counted in reads of a message's sender, not in seconds: twice as many questions may cost twice as much."""
    class Counted(Message):
        reads = 0

        def __getattribute__(self, name):
            Counted.reads += name == "sender"
            return super().__getattribute__(name)

    bus = setup_bus(tmp_path)

    def reads(count):
        messages = [Counted(f"{n:06}", "2025-01-01T00:00:00Z", "alice", "bob", "question",
                            meta={"request_id": f"q-{n}", "broadcast_id": f"q-{n}"}) for n in range(count)]
        Counted.reads = 0
        assert len(web._derive_root_thread_sets(bus, messages, ["alice", "bob"], None).active) == count
        return Counted.reads

    small = reads(300)
    assert small > 300 and reads(600) < 2.5 * small


def archive_pages(bus, limit, cursor=None):
    """Every archive page, as the dashboard reads them, until no next cursor is offered."""
    pages = []
    while True:
        page = web.build_threads_index(web.RootDescriptor(bus, "root"), limit=limit, cursor=cursor)
        assert "error" not in page
        pages.append([(r["opener"], r["last_msg_id"]) for r in page["items"]])
        cursor = page["next_cursor"]
        if cursor is None:
            return pages


def test_archive_pages_keep_two_senders_with_the_same_last_message(tmp_path):
    """Alice's last answer to Bob is the newest message of both rows, so the rows share their last message (#1146)."""
    bus = Store(tmp_path)
    bus.init(["alice", "bob", "carol"])
    for sender in ("alice", "bob"):
        for to in {"alice", "bob", "carol"} - {sender}:
            meta = {"request_id": RID, "broadcast_id": RID}
            bus.send(sender=sender, recipient=to, kind="question", body="q", meta=meta)
    for sender, to in [("bob", "alice"), ("carol", "alice"), ("carol", "bob"), ("alice", "bob")]:
        bus.send(sender=sender, recipient=to, kind="message", body="answer", meta={"request_id": RID})
    last = bus.valid_messages()[-1].id
    for seat in ("alice", "bob", "carol"):
        bus.advance_cursor(seat, last)
    assert archive_pages(bus, 1) == [[("alice", last), ("bob", last)]]


@pytest.mark.parametrize("ids, limit, pages", [
    ("9 8 8 8 7", 1, ["9", "8 8 8", "7"]),
    ("9 8 8 7 6", 2, ["9 8 8", "7 6"]),
    ("9 8 7 6 5", 2, ["9 8", "7 6", "5"]),
    ("9 9", 1, ["9 9"]),
], ids=["three-way-tie", "tie-across-a-larger-page-edge", "no-tie", "only-a-tie"])  # fmt: skip
def test_archive_pages_hold_every_row_once_and_in_order(tmp_path, monkeypatch, ids, limit, pages):
    rows = [{"opener": f"s{n}", "last_msg_id": f"20990101-000000-00000{i}-AAAA"}
            for n, i in enumerate(ids.split())]
    monkeypatch.setattr(web, "_derive_root_thread_sets", lambda *_: web._RootThreadRows([], [], rows))
    found = archive_pages(setup_bus(tmp_path), limit)
    assert [" ".join(i[-6] for _, i in page) for page in found] == pages
    assert [row for page in found for row in page] == [(r["opener"], r["last_msg_id"]) for r in rows]
    # A cursor handed out inside a tie before #1146 is still accepted: it goes on below that message.
    old = rows[1]["last_msg_id"]
    after = [row for page in archive_pages(setup_bus(tmp_path), limit, cursor=old) for row in page]
    assert after == [(r["opener"], r["last_msg_id"]) for r in rows if r["last_msg_id"] < old]


ORDERS = {
    "bob-direct-then-alice-direct": [("bob", "direct"), ("alice", "direct")],
    "alice-direct-then-bob-direct": [("alice", "direct"), ("bob", "direct")],
    "bob-direct-then-alice-group": [("bob", "direct"), ("alice", "group")],
    "alice-group-then-bob-direct": [("alice", "group"), ("bob", "direct")],
    "bob-group-then-alice-group": [("bob", "group"), ("alice", "group")],
}


def ask(bus, sender, how):
    if how == "group":
        broadcast(bus, sender)
    else:
        assert run(bus, "send", "--from", sender, "--to", "carol", "--kind", "question",
                   "--meta", f"request_id={RID}", "-m", "question", "--quiet") == 0


def seen_by(bus, capsys, seat, role="responder"):
    """The rows of ``threads --for <seat> --json`` under RID where the seat asked (opener) or was asked (responder):
    the other side, and the row's state."""
    capsys.readouterr()
    assert run(bus, "threads", "--for", seat, "--json", "--all") == 0
    found = json.loads(capsys.readouterr().out)
    return sorted((t["peer"], t["state"]) for t in found["threads"] if t["request_id"] == RID and t["role"] == role)


@pytest.mark.parametrize("order", list(ORDERS.values()), ids=list(ORDERS))
def test_every_sender_has_a_row_whether_the_question_was_direct_or_to_the_group(tmp_path, capsys, monkeypatch, order):
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    for sender, how in order:
        ask(bus, sender, how)
    assert seen_by(bus, capsys, "carol") == [("alice", "owed-inbound"), ("bob", "owed-inbound")]
    for sender in ("alice", "bob"):
        assert [state for _, state in seen_by(bus, capsys, sender, "opener")] == ["open-outbound"]
    rows = web._derive_root_thread_sets(bus, bus.valid_messages(), ["alice", "bob", "carol"], None).active
    assert sorted(r["opener"] for r in rows if r["request_id"] == RID) == ["alice", "bob"]
    hints = owed_hints(bus, capsys)
    assert [follow(bus, hints[sender]) for sender in ("alice", "bob")] == ["alice", "bob"]
    assert owed_hints(bus, capsys) == {}
    for sender in ("alice", "bob"):
        assert [state for _, state in seen_by(bus, capsys, sender, "opener")] == ["reply-waiting"]


@pytest.mark.parametrize("order", list(ORDERS.values()), ids=list(ORDERS))
def test_following_the_hint_beside_one_row_answers_it_once(tmp_path, capsys, monkeypatch, order):
    """Bob's direct question, then Alice's group question: following Alice's hint used to send Bob every answer."""
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    for sender, how in order:
        ask(bus, sender, how)
    answered = []
    for _ in range(4):
        hints = owed_hints(bus, capsys)
        if "alice" not in hints:
            break
        answered.append(follow(bus, hints["alice"]))
    assert answered == ["alice"] and list(owed_hints(bus, capsys)) == ["bob"]


@pytest.mark.parametrize("how", ["direct", "group"])
def test_a_wrapped_turn_answers_each_direct_asker(tmp_path, capsys, how):
    bus = setup_bus(tmp_path)
    ask(bus, "bob", "direct")
    ask(bus, "alice", how)
    for sender in ("alice", "bob"):
        short, _ = turn_commands(bus, sender)
        assert follow(bus, short.replace(" -m 'your answer here'", "")) == sender
    assert owed_hints(bus, capsys) == {}


def test_a_question_asked_back_is_not_another_asker(tmp_path, capsys):
    bus = setup_bus(tmp_path)
    ask(bus, "bob", "direct")
    assert run(bus, "send", "--from", "carol", "--to", "bob", "--kind", "question",
               "--meta", f"request_id={RID}", "-m", "which one?", "--quiet") == 0
    ask(bus, "alice", "direct")
    assert [sender for sender, _ in seen_by(bus, capsys, "carol")] == ["alice", "bob"]
    assert [peer for peer, _ in seen_by(bus, capsys, "bob", "opener")] == ["carol"]
    assert seen_by(bus, capsys, "bob") == []


def test_a_lead_is_reminded_of_its_group_question_once_when_another_asker_also_asks_directly(tmp_path):
    """Alice and Carol ask the group, then Carol asks Bob directly: Alice's question was in Carol's part too, so Alice
    had two waiting rows for one request id and the reminder loop raised them again on every round."""
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    broadcast(bus, "carol")
    assert run(bus, "send", "--from", "carol", "--to", "bob", "--kind", "question",
               "--meta", f"request_id={RID}", "-m", "and you?", "--quiet") == 0
    assert sorted((t.opener_sender, t.state) for t in rows(bus, "alice")) == [
        ("alice", "open-outbound"), ("carol", "owed-inbound")]
    cstate, reminders = {}, []
    start = datetime(2100, 1, 1, tzinfo=timezone.utc).timestamp()
    for now in range(int(start), int(start) + 6 * 600, 600):
        snapshot = lead_loop_cadence.build_cadence_snapshot(bus, "alice", now_epoch=now)
        items = lead_loop_cadence.cadence_actionable(snapshot, cstate, now_epoch=now, reminder_after_seconds=60)
        reminders.append(len(items))
        cstate = lead_loop_cadence.apply_tick_success(
            cstate, now_epoch=now, escalation_keys=[],
            reminded_keys=[(it["request_id"], it["last_msg_id"]) for it in items])
    assert reminders == [1, 0, 0, 0, 0, 0]


def is_the_history_read(frame):
    """Whether the frame is the wrapper's read of the history for the question's sender."""
    line = linecache.getline(frame.f_code.co_filename, frame.f_lineno)
    return Path(frame.f_code.co_filename).name == "run.py" and "store.valid_messages()" in line


def fail_the_history_read(monkeypatch, times=1):
    """Make the wrapper's read of the history for the question's sender fail ``times`` times, as a busy disk can; the
    list of the failed reads is returned."""
    read, failed = Store.valid_messages, []

    def valid_messages(self):
        caller = sys._getframe(1)
        if len(failed) < times and is_the_history_read(caller):
            failed.append(caller.f_lineno)
            raise OSError("the history could not be read just now")
        return read(self)

    monkeypatch.setattr(Store, "valid_messages", valid_messages)
    return failed


def fail_the_question_file_in_a_turn(monkeypatch, bus, question, times=1):
    """Make only the file of ``question`` unreadable, ``times`` times, in that same read: the store then skips the file
    and returns the rest of the history without an error. The list of the failed reads is returned."""
    path, read, failed = bus.messages_dir / f"{question.id}.json", Path.read_text, []

    def read_text(self, *args, **kwargs):
        caller = sys._getframe(1)
        while caller and not is_the_history_read(caller):
            caller = caller.f_back
        if caller and self == path and len(failed) < times:
            failed.append(caller.f_lineno)
            raise PermissionError(13, "the file is in use just now")
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return failed


HISTORY = ["readable", "fails once", "fails twice", "misses the question once", "misses the question twice"]


def disturb(monkeypatch, bus, history, question):
    """Returns a check that the failures really happened."""
    times = {"once": 1, "twice": 2}.get(history.split()[-1], 0)
    failed = (fail_the_question_file_in_a_turn(monkeypatch, bus, question, times) if history.startswith("misses")
              else fail_the_history_read(monkeypatch, times))
    return lambda: len(failed) == times


@pytest.mark.parametrize("history", HISTORY)
def test_a_follow_up_is_answered_to_its_sender_also_when_the_history_cannot_be_read(tmp_path, capsys, monkeypatch,
                                                                                    history):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    question = next(m for m in bus.valid_messages() if m.recipient == "carol")
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    follow_up = bus.send(sender="alice", recipient="carol", kind="message", body="one more detail",
                         meta={"request_id": RID})
    happened = disturb(monkeypatch, bus, history, question)
    short, _ = turn_commands(bus, "alice", during=lambda: broadcast(bus, "bob"))
    monkeypatch.undo()
    assert happened()
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    assert list(owed_hints(bus, capsys)) == ["bob"]
    anchor = follow_up.id if history.endswith("twice") else question.id
    assert short == f"agenttalk reply --from carol --to-id {anchor} -m 'your answer here'"


@pytest.mark.parametrize("history", HISTORY)
def test_a_direct_follow_up_names_the_question_or_without_the_history_its_own_message(tmp_path, capsys, monkeypatch,
                                                                                       history):
    bus = setup_bus(tmp_path)
    question = bus.send(sender="alice", recipient="carol", kind="question", body="question", meta={"request_id": RID})
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    follow_up = bus.send(sender="alice", recipient="carol", kind="message", body="one more detail",
                         meta={"request_id": RID})
    happened = disturb(monkeypatch, bus, history, question)
    short, _ = turn_commands(bus, "alice")
    monkeypatch.undo()
    assert happened()
    anchor = f"--to-id {follow_up.id if history.endswith('twice') else question.id}"
    assert short == f"agenttalk reply --from carol {anchor} -m 'your answer here'"
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    assert owed_hints(bus, capsys) == {}


def setup_four(tmp_path):
    bus = Store(tmp_path)
    bus.init(["alice", "bob", "carol", "dave"])
    return bus


def asked_by(bus, sender):
    """The state of each seat's row for the question of ``sender``."""
    messages = bus.valid_messages()
    return {seat: [t.state for t in threads.derive_threads(messages, agent=seat, cursor="")
                   if t.request_id == RID and t.opener_sender == sender] for seat in ["alice", "bob", "carol", "dave"]}


def first_question(bus, sender):
    return next(m for m in bus.valid_messages() if m.kind == "question" and m.sender == sender)


ALICE_GOES_ON = {
    # a stored rescind from Alice to a seat she did not ask (the rescind command itself always reaches her own)
    "cancelled-to-another-seat": lambda bus: bus.send(sender="alice", recipient="dave", kind="rescind", body="",
                                                      meta={"request_id": RID}),
    "cancelled-by-command": lambda bus: run(bus, "rescind", "--from", "alice", "--to-request", RID,
                                            "-m", "", "--quiet"),
    "answered": lambda bus: run(bus, "reply", "--from", "carol", "--to-id", first_question(bus, "alice").id,
                                "-m", "answer", "--quiet"),
    "asked-back-and-answered": lambda bus: (
        run(bus, "send", "--from", "carol", "--to", "alice", "--kind", "question", "--meta", f"request_id={RID}",
            "-m", "which one?", "--quiet"),
        run(bus, "reply", "--from", "alice", "--to-id", bus.valid_messages()[-1].id, "-m", "this one", "--quiet")),
}


@pytest.mark.parametrize("bob_asks", ["carol", "dave"])
@pytest.mark.parametrize("alice_goes_on", list(ALICE_GOES_ON))
def test_each_askers_row_is_the_row_it_would_have_alone(tmp_path, alice_goes_on, bob_asks):
    both, alice, bob = (setup_four(tmp_path / name) for name in ("both", "alice", "bob"))
    for bus in (both, alice):
        assert run(bus, "send", "--from", "alice", "--to", "carol", "--kind", "question",
                   "--meta", f"request_id={RID}", "-m", "question", "--quiet") == 0
    for bus in (both, bob):
        assert run(bus, "send", "--from", "bob", "--to", bob_asks, "--kind", "question",
                   "--meta", f"request_id={RID}", "-m", "question", "--quiet") == 0
    for bus in (both, alice):
        ALICE_GOES_ON[alice_goes_on](bus)
    assert asked_by(both, "alice") == asked_by(alice, "alice")
    assert asked_by(both, "bob") == asked_by(bob, "bob")
    if alice_goes_on.startswith("cancelled"):
        assert asked_by(both, "alice")["carol"] == ["closed-superseded"]
        assert asked_by(both, "bob")[bob_asks] == ["owed-inbound"]


def ask_the_operator(bus, sender, recipient):
    assert run(bus, "send", "--from", sender, "--to", recipient, "--kind", "question", "--subject", f"{sender} asks",
               "--meta", f"request_id={RID}", "--meta", "needs_operator=true", "-m", "question", "--quiet") == 0


def operator_views(bus, capsys, seat):
    """Who asked the pending operator questions for ``seat``: in ``attention --json`` and on the dashboard."""
    capsys.readouterr()
    assert run(bus, "attention", "--for", seat, "--json", "--source", "needs_operator") == 0
    items = json.loads(capsys.readouterr().out)["items"]
    return (sorted((i["requester"], i["title"]) for i in items),
            sorted((e["sender"], e["subject"]) for e in web._web_needs_operator(bus, seat)))


def test_an_operator_question_after_another_askers_question_is_shown(tmp_path, capsys):
    bus = setup_four(tmp_path)
    ask(bus, "alice", "direct")
    ask_the_operator(bus, "bob", "carol")
    pending = threads.pending_operator_questions(bus, bus.valid_messages())
    assert [(t.opener_sender, t.opener_recipient) for t in pending] == [("bob", "carol")]
    assert operator_views(bus, capsys, "carol") == ([("bob", "(originally to carol) bob asks")], [("bob", "bob asks")])


def test_two_operator_questions_to_different_seats_are_both_shown(tmp_path, capsys):
    bus = setup_four(tmp_path)
    ask_the_operator(bus, "alice", "carol")
    ask_the_operator(bus, "bob", "dave")
    pending = threads.pending_operator_questions(bus, bus.valid_messages())
    assert sorted((t.opener_sender, t.opener_recipient) for t in pending) == [("alice", "carol"), ("bob", "dave")]
    assert operator_views(bus, capsys, "carol") == ([("alice", "(originally to carol) alice asks")],
                                                    [("alice", "alice asks")])
    assert operator_views(bus, capsys, "dave") == ([("bob", "(originally to dave) bob asks")], [("bob", "bob asks")])


def test_a_direct_question_that_arrives_after_the_hint_is_shown_does_not_get_the_answer(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "direct")
    question = bus.valid_messages()[-1]
    hints = owed_hints(bus, capsys)
    ask(bus, "bob", "direct")
    assert follow(bus, hints["alice"]) == "alice"
    assert bus.valid_messages()[-1].meta["in_reply_to"] == question.id
    assert list(owed_hints(bus, capsys)) == ["bob"]
    assert hints == owed("alice", question)


@pytest.mark.parametrize("bob_asks", ["direct", "group"])
def test_a_question_that_arrives_during_the_turn_for_a_direct_question_does_not_get_the_answer(tmp_path, capsys,
                                                                                              bob_asks):
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "direct")
    question = bus.valid_messages()[-1]
    short, _ = turn_commands(bus, "alice", during=lambda: ask(bus, "bob", bob_asks))
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    assert list(owed_hints(bus, capsys)) == ["bob"]
    assert short == f"agenttalk reply --from carol --to-id {question.id} -m 'your answer here'"


def test_the_operator_line_for_a_direct_question_names_the_question(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_bus(tmp_path)
    assert run(bus, "send", "--from", "alice", "--to", "carol", "--kind", "question", "--meta", f"request_id={RID}",
               "--meta", "needs_operator=true", "-m", "question", "--quiet") == 0
    question = bus.valid_messages()[-1]
    hints = owed_hints(bus, capsys)
    ask(bus, "bob", "direct")
    assert follow(bus, hints["alice"]) == "alice"
    assert list(owed_hints(bus, capsys)) == ["bob"]
    assert hints == {"alice": (
        f"agenttalk --root {shlex.quote(str(bus.root.resolve()))} relay operator-answer --to-request {RID}"
        f" --to-id {question.id} --from carol --file <answer-file>"
        "   # OPERATOR INPUT NEEDED — ask your human, then replace <answer-file> with the answer file path"
    )}


def test_a_message_without_a_question_is_answered_to_its_sender(tmp_path, capsys):
    """Alice asked nothing under the request id, and Bob asks under it during the turn."""
    bus = setup_bus(tmp_path)
    note = bus.send(sender="alice", recipient="carol", kind="message", body="please answer", meta={"request_id": RID})
    short, _ = turn_commands(bus, "alice", during=lambda: ask(bus, "bob", "direct"))
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    assert list(owed_hints(bus, capsys)) == ["bob"]
    assert short == f"agenttalk reply --from carol --to-id {note.id} -m 'your answer here'"


WORK = {  # the work's stage tag and the answer's typed fields
    "task": ("build", "--kind task-response --meta status=done --meta verdict=done"),
    "review-request": ("read", "--kind review-result --meta status=rejected --meta verdict=FIX"),
    "proposal": ("design", "--kind proposal-response --meta status=accepted"),
}


def send_work(bus, kind, *, tagged=True):
    tags = {"work_item": "issue-1", "stage": WORK[kind][0], "work_cycle": "2", "work_round": "3", "work_head": "a" * 40}
    return bus.send(sender="alice", recipient="carol", kind=kind, body="work",
                    meta={"request_id": RID, **(tags if tagged else {})})


def send_detail(bus):
    return bus.send(sender="alice", recipient="carol", kind="message", body="detail", meta={"request_id": RID})


def answer_work(bus, kind, anchor):
    command = f"reply --from carol {anchor} {WORK[kind][1]} -m answer --quiet"
    assert run(bus, *shlex.split(command)) == 0


def answer_anchor(prompt, kind):
    """What the prompt tells a seat to name in a typed answer of this kind."""
    printed = next(line for line in prompt.splitlines() if line.startswith("  agenttalk reply ")).split()
    instead = [line.split("use ")[1].split() for line in prompt.splitlines() if line.startswith("A review result ")]
    return " ".join(instead[0][:2] if instead and kind == "review-request" else printed[4:6])


def work_history(bus, kind, history):
    if history.startswith("after a question"):
        ask(bus, "alice", "direct")
    send_work(bus, kind, tagged=history != "sent twice")  # tagged work cannot be sent twice under one request id
    if history == "sent twice":
        send_work(bus, kind, tagged=False)
    if history == "follow-up after the answer":
        answer_work(bus, kind, f"--to-request {RID}")
    if history == "follow-up after a question and a request for details":
        ask(bus, "alice", "direct")
    if history.endswith("a request for details"):
        assert run(bus, "reply", "--from", "carol", "--to-request", RID, "--kind", "review-result", "--meta",
                   "status=needs-info", "--meta", "verdict=HOLD", "-m", "which one?", "--quiet") == 0
        if history.startswith(("second", "opener")) or "question" in history:
            assert run(bus, "reply", "--from", "alice", "--to-request", RID, "-m", "this one", "--quiet") == 0
    if "follow-up" in history:
        send_detail(bus)


def outcome(bus, capsys):
    """The stored reply without ``in_reply_to``, and what the work board, the gate check, the drift report and the rows
    show after it."""
    messages = bus.valid_messages()
    reply = messages[-1]
    checks = []
    for seat in ["alice", "carol"]:
        capsys.readouterr()
        code = run(bus, "check", "--for", seat, "--to-request", RID, "--gates", "--json")
        checks.append((code, capsys.readouterr().out))
    board = json.dumps(work_board.reduce(messages, lead="alice"), sort_keys=True).replace(reply.id, "the reply")
    states = [[(t.opener_kind, t.state) for t in threads.derive_threads(messages, agent=seat, cursor="")]
              for seat in ["alice", "carol"]]
    drifted = drift.report(messages, now=datetime(2100, 1, 1, tzinfo=timezone.utc))
    for item in drifted["work_items"]:
        item["hours"] = round(item["hours"], 1)  # the two copies are answered at slightly different times
    meta = {key: value for key, value in reply.meta.items() if key != "in_reply_to"}
    return (reply.sender, reply.recipient, reply.kind, meta), board, checks, drifted, states


def both_outcomes(tmp_path, capsys, kind, history, anchor_of):
    """The outcome after the answer that ``anchor_of(bus)`` names, and after master's answer to the work, in two
    copies of one store."""
    (tmp_path / "printed").mkdir()
    bus = setup_bus(tmp_path / "printed")
    bus.set_role("alice", "lead")
    work_history(bus, kind, history)
    twin = shutil.copytree(bus.root, tmp_path / "to-request")
    if not history.startswith("opener"):
        bus.advance_cursor("carol", bus.valid_messages()[-2].id)
    anchor = anchor_of(bus)
    answer_work(bus, kind, anchor)
    answer_work(Store(twin), kind, f"--to-request {RID}")
    return anchor, outcome(bus, capsys), outcome(Store(twin), capsys)


@pytest.mark.parametrize("kind, history", [
    *[(kind, history) for kind in WORK for history in [
        "opener", "follow-up", "sent twice", "follow-up after the answer", "after a question",
        "after a question, follow-up"]],
    ("review-request", "opener after a request for details"),  # the turn of the review request runs again
    ("review-request", "follow-up after a request for details"),
    ("review-request", "second follow-up after a request for details"),
    ("review-request", "follow-up after a question and a request for details"),
])
def test_the_printed_anchor_for_a_typed_answer_leaves_the_work_as_an_answer_to_the_request(tmp_path, capsys, kind,
                                                                                            history):
    """The maintainers' condition (#1122): same reply meta except in_reply_to, work board, gates and drift report."""
    anchor, printed, to_request = both_outcomes(
        tmp_path, capsys, kind, history, lambda bus: answer_anchor(turn_prompt(bus, "alice"), kind))
    assert printed == to_request
    (_, recipient, _, meta), *_ = printed
    assert recipient == "alice" and meta["request_id"] == RID
    assert f"status={meta['status']}" in WORK[kind][1].split()
    if kind != "proposal":
        assert f"verdict={meta['verdict']}" in WORK[kind][1].split()
        if history != "sent twice":
            assert [meta[tag] for tag in ["work_item", "stage", "work_cycle", "work_round", "work_head"]] == [
                "issue-1", WORK[kind][0], "2", "3", "a" * 40]
    assert anchor.startswith("--to-id ")


def test_a_review_result_that_names_a_follow_up_can_change_the_work_board(tmp_path, capsys):
    """Why a review result does not name the follow-up: the board orders it after a request for details by its reply
    links, and a second follow-up need not have one."""
    _, named, to_request = both_outcomes(
        tmp_path, capsys, "review-request", "second follow-up after a request for details",
        lambda bus: f"--to-id {bus.valid_messages()[-1].id}")
    assert "ambiguous response order" in named[1] and "ambiguous response order" not in to_request[1]
    assert named[0] == to_request[0]


@pytest.mark.parametrize("asks_again", [False, True])
def test_a_follow_up_belongs_to_what_its_sender_opened_last(tmp_path, asks_again):
    """Alice asked a question, then sent a task and a detail under the same id: the detail is not about the question,
    unless she asked again after the task."""
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "direct")
    send_work(bus, "task")
    if asks_again:
        ask(bus, "alice", "direct")
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    question = bus.valid_messages()[-1]
    follow_up = send_detail(bus)
    anchor = f"--to-id {question.id if asks_again else follow_up.id}"
    assert turn_commands(bus, "alice")[0] == f"agenttalk reply --from carol {anchor} -m 'your answer here'"


def test_a_message_from_another_seat_in_a_task_is_answered_to_that_seat(tmp_path):
    """Rule 1 (#1145): the turn for Bob's message names Bob's message; the request id alone answered Alice's task."""
    bus = setup_bus(tmp_path)
    send_work(bus, "task")
    hint = bus.send(sender="bob", recipient="carol", kind="message", body="a hint", meta={"request_id": RID})
    assert turn_commands(bus, "bob")[0] == f"agenttalk reply --from carol --to-id {hint.id} -m 'your answer here'"


def test_the_command_for_the_answer_to_carols_own_work_names_that_answer(tmp_path):
    """Rule 1 (#1145): the message that the request id led to before, so the stored reply is the same."""
    bus = setup_bus(tmp_path)
    bus.send(sender="carol", recipient="alice", kind="task", body="work", meta={"request_id": RID})
    assert run(bus, "reply", "--from", "alice", "--to-request", RID, "--kind", "task-response", "--meta", "status=done",
               "-m", "done", "--quiet") == 0
    done = bus.valid_messages()[-1]
    assert turn_commands(bus, "alice")[0] == f"agenttalk reply --from carol --to-id {done.id} -m 'your answer here'"


@pytest.mark.parametrize("kind", WORK)
def test_the_command_for_work_does_not_depend_on_reading_the_history(tmp_path, monkeypatch, kind):
    bus = setup_bus(tmp_path)
    work = send_work(bus, kind)
    failed = fail_the_history_read(monkeypatch, times=2)
    prompt = turn_prompt(bus, "alice")
    assert f"agenttalk reply --from carol --to-id {work.id} " in prompt and "--to-request q-" not in prompt
    assert "A review result " not in prompt
    assert len(failed) == (2 if kind == "review-request" else 0)  # only a review result can name another message


@pytest.mark.parametrize("alice_asks_first", [False, True])
@pytest.mark.parametrize("typed, own_work", [(False, False), (True, False), (True, True)],
                         ids=["plain", "typed", "typed, bob sends work too"])
@pytest.mark.parametrize("kind", WORK)
def test_the_answer_to_work_goes_to_its_sender_whoever_asks_during_its_turn(tmp_path, kind, typed, own_work,
                                                                              alice_asks_first):
    bus = setup_bus(tmp_path)
    if alice_asks_first:
        ask(bus, "alice", "direct")
        bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    work = send_work(bus, kind, tagged=False)
    prompt = turn_prompt(bus, "alice", during=lambda: [
        bus.send(sender="bob", recipient="carol", kind=sent, body="mine", meta={"request_id": RID})
        for sent in ["question", *([kind] if own_work else [])]])
    if typed:
        answer_work(bus, kind, answer_anchor(prompt, kind))
    else:
        assert run(bus, *shlex.split(f"reply --from carol {answer_anchor(prompt, 'plain')} -m answer --quiet")) == 0
    reply = bus.valid_messages()[-1]
    assert (reply.sender, reply.recipient, reply.meta["in_reply_to"]) == ("carol", "alice", work.id)


def review_board(bus):
    """The receiver of the last review result, its verdict on the work board, and the board's column and reason."""
    messages = bus.valid_messages()
    [item] = work_board.reduce(messages, lead="alice")["items"]
    verdicts = [v["verdict"] for v in item["verdicts"]["a" * 40] if v["reply"] == messages[-1].id]
    return messages[-1].recipient, verdicts, item["column"], item["reason"]


def ask_for_details(bus):
    assert run(bus, "reply", "--from", "carol", "--to-request", RID, "--kind", "review-result", "--meta",
               "status=needs-info", "--meta", "verdict=HOLD", "-m", "which one?", "--quiet") == 0


def give_details(bus):
    assert run(bus, "reply", "--from", "alice", "--to-request", RID, "-m", "this one", "--quiet") == 0


@pytest.mark.parametrize("before, during", [
    ([], [ask_for_details, give_details]),
    ([], [ask_for_details, give_details, send_detail]),
    ([ask_for_details], [give_details]),
], ids=["asked and answered in the turn", "and one more detail", "asked before, answered in the turn"])
def test_details_that_arrive_in_the_turn_of_a_review_request_leave_the_board_unknown(tmp_path, before, during):
    """Known and accepted by the maintainers (#1122): the message to answer is chosen when the turn starts, so the
    board cannot order the result. It says so; the receiver and the verdict are right."""
    bus = setup_bus(tmp_path)
    bus.set_role("alice", "lead")
    send_work(bus, "review-request")
    for step in before:
        step(bus)
    prompt = turn_prompt(bus, "alice", during=lambda: [step(bus) for step in during])
    twin = Store(shutil.copytree(bus.root, tmp_path / "to-request"))
    answer_work(bus, "review-request", answer_anchor(prompt, "review-request"))
    assert review_board(bus) == ("alice", ["FIX"], "unknown", "ambiguous response order")
    answer_work(twin, "review-request", f"--to-request {RID}")
    assert review_board(twin) == ("alice", ["FIX"], "fix_round", "unresolved FIX without replacement review")


def test_a_review_result_without_a_readable_history_can_leave_the_board_unknown(tmp_path, monkeypatch):
    """Known and accepted by the maintainers (#1122): after a request for details and two follow-ups the result names
    the last one, because the history that says which one the board needs could not be read. The board says that it
    cannot order the result; the receiver and the verdict are right."""
    bus = setup_bus(tmp_path)
    bus.set_role("alice", "lead")
    work_history(bus, "review-request", "second follow-up after a request for details")
    twin = Store(shutil.copytree(bus.root, tmp_path / "to-request"))
    follow_up = bus.valid_messages()[-1]
    bus.advance_cursor("carol", bus.valid_messages()[-2].id)
    failed = fail_the_history_read(monkeypatch, times=2)
    anchor = answer_anchor(turn_prompt(bus, "alice"), "review-request")
    monkeypatch.undo()
    assert len(failed) == 2 and anchor == f"--to-id {follow_up.id}"
    answer_work(bus, "review-request", anchor)
    assert review_board(bus) == ("alice", ["FIX"], "unknown", "ambiguous response order")
    answer_work(twin, "review-request", f"--to-request {RID}")
    assert review_board(twin) == ("alice", ["FIX"], "fix_round", "unresolved FIX without replacement review")


@pytest.mark.parametrize("fails", [0, 1, 2])
@pytest.mark.parametrize("kind", WORK)
def test_a_follow_up_to_work_names_itself_also_when_the_history_cannot_be_read(tmp_path, monkeypatch, kind, fails):
    """Only the history says that the message is about a review, whose typed result names the review request."""
    bus = setup_bus(tmp_path)
    work = send_work(bus, kind)
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    follow_up = send_detail(bus)
    failed = fail_the_history_read(monkeypatch, times=fails)
    prompt = turn_prompt(bus, "alice")
    monkeypatch.undo()
    assert len(failed) == fails
    named = f"agenttalk reply --from carol --to-id {follow_up.id}"
    assert f"  {named} -m 'your answer here'\n" in prompt
    review = kind == "review-request" and fails < 2
    assert answer_anchor(prompt, kind) == f"--to-id {work.id if review else follow_up.id}"
    assert ("A review result " in prompt) == review
    assert follow(bus, named) == "alice"


@pytest.mark.parametrize("history", HISTORY)
@pytest.mark.parametrize("kind", WORK)
def test_a_follow_up_to_a_question_is_not_taken_for_work_when_its_file_cannot_be_read(tmp_path, monkeypatch, kind,
                                                                                      history):
    """Bob's older work is still in the history that was read; the request id would send Alice's answer to Bob."""
    bus = setup_bus(tmp_path)
    bus.send(sender="bob", recipient="carol", kind=kind, body="older work", meta={"request_id": RID})
    ask(bus, "alice", "direct")
    question = first_question(bus, "alice")
    bus.advance_cursor("carol", question.id)
    follow_up = send_detail(bus)
    ask(bus, "bob", "direct")
    happened = disturb(monkeypatch, bus, history, question)
    short, _ = turn_commands(bus, "alice")
    monkeypatch.undo()
    assert happened()
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    anchor = follow_up.id if history.endswith("twice") else question.id
    assert short == f"agenttalk reply --from carol --to-id {anchor} -m 'your answer here'"


@pytest.mark.parametrize("bob_asks", ["before the turn", "during the turn"])
@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("later", [*WORK, "question"])
def test_a_follow_up_belongs_to_what_was_open_when_it_was_sent(tmp_path, capsys, later, how, bob_asks):
    """Alice asks, sends a detail, and opens something else under the same id before Carol's turn for the detail."""
    bus = setup_bus(tmp_path)
    ask(bus, "alice", how)
    question = newest_question(bus, "alice")
    bus.advance_cursor("carol", question)
    send_detail(bus)
    if later == "question":
        ask(bus, "alice", how)
    else:
        send_work(bus, later)
    if bob_asks == "before the turn":
        ask(bus, "bob", "direct")
    short, _ = turn_commands(bus, "alice", during=lambda: bob_asks == "during the turn" and ask(bus, "bob", "direct"))
    assert short == f"agenttalk reply --from carol --to-id {question} -m 'your answer here'"
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    assert "bob" in owed_hints(bus, capsys)


@pytest.mark.parametrize("when", ["before the turn", "during the turn"])
@pytest.mark.parametrize("asks", [["bob", "dave"], ["alice", "bob"], ["bob", "alice"], ["bob"], []], ids="-then-".join)
@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind", WORK)
def test_the_answer_to_a_follow_up_to_work_goes_to_its_sender_whoever_else_asks(tmp_path, kind, how, asks, when):
    """The printed command always names the follow-up: another seat can still ask after it is printed."""
    bus = setup_four(tmp_path)
    send_work(bus, kind)
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    follow_up = send_detail(bus)
    others = [lambda sender=sender: ask(bus, sender, how) for sender in asks]
    if when == "before the turn":
        while others:
            others.pop(0)()
    prompt = turn_prompt(bus, "alice", during=lambda: [other() for other in others])
    named = f"agenttalk reply --from carol --to-id {follow_up.id}"
    assert f"  {named} -m 'your answer here'\n" in prompt
    assert follow(bus, named) == "alice"
    answer_work(bus, kind, answer_anchor(prompt, kind))
    assert bus.valid_messages()[-1].recipient == "alice"


@pytest.mark.parametrize("kind", WORK)
def test_a_question_during_the_turn_does_not_get_the_answer_to_work_whose_sender_had_asked_too(tmp_path, capsys, kind):
    """Alice asks, then sends work and a detail; Bob asks after the command for the detail is printed."""
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "direct")
    send_work(bus, kind)
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    send_detail(bus)
    prompt = turn_prompt(bus, "alice", during=lambda: ask(bus, "bob", "direct"))
    short = next(line.strip() for line in prompt.splitlines() if line.startswith("  agenttalk reply "))
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"
    answer_work(bus, kind, answer_anchor(prompt, kind))
    assert bus.valid_messages()[-1].recipient == "alice"
    assert "bob" in owed_hints(bus, capsys)


@pytest.mark.parametrize("alice_asks_first", [False, True])
@pytest.mark.parametrize("bob_sends", [["review-request", "question"], ["question", "review-request"]],
                         ids="-then-".join)
def test_a_review_result_answers_its_own_review_when_another_seat_sends_one_during_the_turn(tmp_path, alice_asks_first,
                                                                                              bob_sends):
    """Reviews without work tags can share a request id. The verdict stays with Alice's review request."""
    bus = setup_bus(tmp_path)
    if alice_asks_first:
        ask(bus, "alice", "direct")
    work = send_work(bus, "review-request", tagged=False)
    bus.advance_cursor("carol", work.id)
    send_detail(bus)
    prompt = turn_prompt(bus, "alice", during=lambda: [
        bus.send(sender="bob", recipient="carol", kind=kind, body="mine", meta={"request_id": RID})
        for kind in bob_sends])
    assert [m.kind for m in bus.valid_messages() if m.sender == "bob"] == bob_sends
    answer_work(bus, "review-request", answer_anchor(prompt, "review-request"))
    reply = bus.valid_messages()[-1]
    assert (reply.kind, reply.recipient, reply.meta["in_reply_to"]) == ("review-result", "alice", work.id)


def reply_to(bus, sender, message, *extra):
    assert run(bus, "reply", "--from", sender, "--to-id", message.id, *extra, "-m", "text", "--quiet") == 0
    return bus.valid_messages()[-1]


def details_for(bus, review):
    """Carol asks for details about this review request, and Alice gives them."""
    asked = reply_to(bus, "carol", review, "--kind", "review-result", "--meta", "status=needs-info", "--meta",
                     "verdict=HOLD")
    return reply_to(bus, "alice", asked)


@pytest.mark.parametrize("details", [False, True], ids=["follow-up", "second follow-up after a request for details"])
def test_a_review_result_stays_in_its_own_thread_when_the_request_id_would_reach_somebody_else(tmp_path, details):
    """Bob's question came first, so the request id alone leads to him. The verdict answers what it would answer if he
    had not asked: the board can order it after the request for details."""
    bus = setup_bus(tmp_path)
    bus.set_role("alice", "lead")
    ask(bus, "bob", "direct")
    named = send_work(bus, "review-request")
    if details:
        named = details_for(bus, named)
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    send_detail(bus)
    anchor = answer_anchor(turn_prompt(bus, "alice"), "review-request")
    assert anchor == f"--to-id {named.id}"
    answer_work(bus, "review-request", anchor)
    assert review_board(bus) == ("alice", ["FIX"], "fix_round", "unresolved FIX without replacement review")


@pytest.mark.parametrize("asks", [["alice", "bob"], ["bob", "alice"], ["bob"], []], ids="-then-".join)
@pytest.mark.parametrize("later", [*WORK, "review-request with details"])
@pytest.mark.parametrize("turn", ["request", "follow-up", "details"])
def test_a_review_result_never_answers_later_work_of_the_same_sender(tmp_path, turn, later, asks):
    """Alice sends other work without tags under the same id before Carol's turn for the first review request."""
    bus = setup_bus(tmp_path)
    named = send_work(bus, "review-request", tagged=False)
    if turn != "request":
        named = details_for(bus, named) if turn == "details" else named
        bus.advance_cursor("carol", bus.valid_messages()[-1].id)
        send_detail(bus)
    second = send_work(bus, later.split()[0], tagged=False)
    if later.endswith("details"):
        details_for(bus, second)
    for sender in asks:
        ask(bus, sender, "direct")
    assert answer_anchor(turn_prompt(bus, "alice"), "review-request") == f"--to-id {named.id}"


@pytest.mark.parametrize("bob_asks", [False, True])
@pytest.mark.parametrize("details", [False, True])
def test_a_review_result_never_answers_an_earlier_review_of_the_same_sender(tmp_path, details, bob_asks):
    """The details of the first review came last before the second one, whose turn this is."""
    bus = setup_bus(tmp_path)
    details_for(bus, send_work(bus, "review-request", tagged=False))
    named = send_work(bus, "review-request", tagged=False)
    if details:
        named = details_for(bus, named)
    if bob_asks:
        ask(bus, "bob", "direct")
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    send_detail(bus)
    assert answer_anchor(turn_prompt(bus, "alice"), "review-request") == f"--to-id {named.id}"


@pytest.mark.parametrize("bob_asks", [False, True])
@pytest.mark.parametrize("history, turn, named", [
    ("first ask1 second give1 ask2 give2", "give1", "give1"),  # the reviewer's sequence
    ("first ask1 second give1 ask2 give2", "give2", "give2"),
    ("first ask1 second ask2 give2 give1", "give2", "give2"),
    ("first ask1 second ask2 give2 give1", "give1", "give1"),
    ("first ask1 second give1", "first", "give1"),  # the turn of the first request runs again
    ("first ask1 second give1", "second", "second"),
    ("first ask1 second give1 detail", "detail", "second"),  # answers nothing, so it follows what was sent last
    ("first ask1 second ask2 give2 give1 ask1 give1 ask2 give2", "give1", "give1"),
    ("first ask1 task give1 asktask givetask", "give1", "give1"),
    ("first ask1 give1 task asktask givetask", "givetask", "give1"),
    ("first ask1 task detail", "detail", "detail"),  # it can be the details that Carol asked for
])
def test_a_review_result_follows_the_replies_back_to_its_review_when_two_reviews_alternate(
        tmp_path, history, turn, named, bob_asks):
    """Alice goes back to her first review request after she sent other work under the same id: her details belong to
    the message that they answer. For a step that comes twice, the last one is meant."""
    bus = setup_bus(tmp_path)
    at = {}
    for step in history.split():
        if step in ("first", "second", "task"):
            at[step] = send_work(bus, "task" if step == "task" else "review-request", tagged=False)
        elif step == "detail":
            at[step] = send_detail(bus)
        else:  # ask... comes from Carol and answers the newest message of that work, give... is Alice's answer to it
            work = {"1": "first", "2": "second", "k": "task"}[step[-1]]
            asks, name = step.startswith("ask"), step.removeprefix("ask").removeprefix("give")
            before = at.get(f"give{name}", at[work]) if asks else at[f"ask{name}"]
            typed = ["--kind", "review-result", "--meta", "status=needs-info", "--meta", "verdict=HOLD"]
            at[step] = reply_to(bus, "carol" if asks else "alice", before,
                                *(typed if asks and work != "task" else []))
    if bob_asks:
        ask(bus, "bob", "direct")
    earlier = [m.id for m in bus.valid_messages() if m.id < at[turn].id]
    if earlier:  # the turn's message can be the very first: then the read position stays at the start (#1199)
        bus.advance_cursor("carol", max(earlier))
    prompt = turn_prompt(bus, "alice")
    assert f"agenttalk reply --from carol --to-id {at[turn].id} " in prompt
    anchor = answer_anchor(prompt, "review-request")
    assert anchor == f"--to-id {at[named].id}"
    answer_work(bus, "review-request", anchor)
    result = bus.valid_messages()[-1]
    assert (result.recipient, result.meta["in_reply_to"]) == ("alice", at[named].id)


def test_a_review_result_never_answers_a_message_from_before_its_review_request(tmp_path):
    """Carol had asked Alice for a review under the same id. By the rule for the whole id, Alice's request for details
    about that one is what Carol has to answer."""
    bus = setup_bus(tmp_path)
    other = bus.send(sender="carol", recipient="alice", kind="review-request", body="mine", meta={"request_id": RID})
    reply_to(bus, "alice", other, "--kind", "review-result", "--meta", "status=needs-info", "--meta", "verdict=HOLD")
    named = send_work(bus, "review-request", tagged=False)
    bus.advance_cursor("carol", named.id)
    send_detail(bus)
    assert answer_anchor(turn_prompt(bus, "alice"), "review-request") == f"--to-id {named.id}"


def test_a_follow_up_to_work_stays_with_the_work_when_its_sender_asks_later(tmp_path):
    bus = setup_bus(tmp_path)
    send_work(bus, "task")
    bus.advance_cursor("carol", bus.valid_messages()[-1].id)
    follow_up = send_detail(bus)
    ask(bus, "alice", "direct")
    short, _ = turn_commands(bus, "alice")
    assert short == f"agenttalk reply --from carol --to-id {follow_up.id} -m 'your answer here'"
    assert follow(bus, short.replace(" -m 'your answer here'", "")) == "alice"


MIXED = {  # who asks or sends the work, in order; every work answer belongs to the sender of the work
    "work, then two askers": ["alice work", "bob direct", "dave direct"],
    "work, then two askers to the group": ["alice work", "bob group", "dave group"],
    "a question, work, then another asker": ["alice direct", "alice work", "bob direct"],
    "another asker first, then work and a question": ["bob direct", "alice work", "dave direct"],
    "work, then its sender and another asker": ["alice work", "alice direct", "bob direct"],
    "work from two senders, then two askers": ["bob work", "alice work", "bob direct", "dave direct"],
    "answered work, then two askers": ["alice work", "carol answers", "bob direct", "dave direct"],
}


def mixed_history(bus, kind, history):
    """The history; the id of the work that Carol answers is returned."""
    work = None
    for sender, what in map(str.split, history):
        if what == "answers":
            answer_work(bus, kind, f"--to-request {RID}")
        elif what == "work":
            work = bus.send(sender=sender, recipient="carol", kind=kind, body="work", meta={"request_id": RID}).id
        else:
            ask(bus, sender, what)
    return work


@pytest.mark.parametrize("history", MIXED.values(), ids=MIXED)
@pytest.mark.parametrize("kind", WORK)
def test_the_answer_to_work_goes_to_its_sender_when_several_seats_ask_too(tmp_path, kind, history):
    bus = setup_four(tmp_path)
    work = mixed_history(bus, kind, history)
    answer_work(bus, kind, f"--to-request {RID}")
    reply = bus.valid_messages()[-1]
    assert (reply.recipient, reply.meta["in_reply_to"]) == ("alice", work)


@pytest.mark.parametrize("kind", WORK)
@pytest.mark.parametrize("history", MIXED.values(), ids=MIXED)
def test_an_ordinary_answer_by_number_beside_work_is_refused_while_several_wait(tmp_path, kind, history):
    """Rule 3 (#1145): it went to the latest asker; the work's sender and the askers all wait, so nothing is sent."""
    bus = setup_four(tmp_path)
    mixed_history(bus, kind, history)
    before = len(bus.valid_messages())
    assert run(bus, "reply", "--from", "carol", "--to-request", RID, "-m", "answer", "--quiet") == 2
    assert len(bus.valid_messages()) == before


OWN_WORK = {  # Carol's own work to Dave, then other seats ask Carol under the same id (#1145, case B, table line 5)
    "review, two askers": ("review-request", ["bob direct", "alice direct"]),
    "task, two askers": ("task", ["alice direct", "bob direct"]),
    "proposal, two askers": ("proposal", ["bob direct", "alice direct"]),
    "review, one asker": ("review-request", ["alice direct"]),
    "proposal, nobody else asks": ("proposal", []),
}


def own_work_history(bus, kind, asks):
    """Carol sends Dave work, the seats in ``asks`` ask Carol, and Dave asks Carol for details: his message."""
    work = bus.send(sender="carol", recipient="dave", kind=kind, body="work", meta={"request_id": RID})
    for sender, how in map(str.split, asks):
        ask(bus, sender, how)
    typed = ["--kind", "review-result", "--meta", "status=needs-info", "--meta", "verdict=HOLD"] * (
        kind == "review-request"
    )
    assert run(bus, "reply", "--from", "dave", "--to-id", work.id, *typed, "-m", "which one?", "--quiet") == 0
    return bus.valid_messages()[-1]


@pytest.mark.parametrize("kind, asks", OWN_WORK.values(), ids=OWN_WORK)
def test_the_details_for_the_seats_own_work_go_to_the_seat_that_asked_for_them(
    tmp_path, capsys, monkeypatch, kind, asks
):
    """The command that ``sync`` prints once Carol has read her mail, and the one in her wrapped turn. A plain message
    about a task or a proposal leaves Carol waiting for Dave: there ``sync`` prints a wait, not a reply."""
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    for where in ["sync", "turn"] if kind == "review-request" else ["turn"]:
        bus = setup_four(tmp_path / where)
        details = own_work_history(bus, kind, asks)
        if where == "sync":
            bus.advance_cursor("carol", details.id)
            command = owed_hints(bus, capsys)["dave"].split("   #")[0]
        else:
            command = turn_commands(bus, "dave")[0].replace(" -m 'your answer here'", "")
        printed = " --from carol --file <answer-file>" if where == "sync" else ""  # the turn's line is built elsewhere
        assert command.endswith(f" --to-id {details.id}{printed}"), where  # one message, also with one asker (Rule 1)
        assert follow(bus, command) == "dave", where
        assert bus.valid_messages()[-1].meta["in_reply_to"] == details.id, where


def test_a_typed_answer_to_other_work_than_was_sent_is_refused(tmp_path):
    """Rule 2 (#1145): no task was sent, so a task answer has nobody to go to; it went to the latest asker."""
    bus = setup_four(tmp_path)
    mixed_history(bus, "proposal", ["alice work", "bob direct", "dave direct"])
    assert typed_answer(bus, "task") == (2, [])


def test_a_dashboard_answer_to_a_proposal_goes_to_its_sender_when_several_seats_ask_too(tmp_path):
    bus = setup_four(tmp_path)
    bus.set_role("carol", "lead")
    mixed_history(bus, "proposal", ["alice work", "bob direct", "dave direct"])
    # a plain answer by number went to Dave, the latest asker; Bob and Dave both wait, so it is refused (Rule 3)
    for extra, receiver in [({"reply_kind": "proposal-response", "status": "accepted"}, "alice"), ({}, None)]:
        before = len(bus.valid_messages())
        intent = bus.write_intent("reply", {"to_request": RID, "body": "answer", **extra})
        intents.drain_intents(bus, pid=123, max_per_tick=1)
        assert bus.read_intent(intent["intent_id"])["state"] == ("applied" if receiver else "denied")
        assert [m.recipient for m in bus.valid_messages()[before:]] == ([receiver] if receiver else [])


def rescind(bus, sender, capsys):
    """Run ``rescind`` as ``sender``: the exit code, the seats that got a message, and what was said on stderr."""
    before = len(bus.valid_messages())
    capsys.readouterr()
    code = run(bus, "rescind", "--from", sender, "--to-request", RID, "-m", "no longer needed", "--quiet")
    sent = bus.valid_messages()[before:]
    assert all((m.sender, m.kind) == (sender, "rescind") for m in sent)
    return code, sorted(m.recipient for m in sent), capsys.readouterr().err


@pytest.mark.parametrize("canceller, other", [("alice", "bob"), ("bob", "alice")])
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
def test_each_asker_cancels_only_its_own_question(tmp_path, capsys, order, canceller, other):
    bus = setup_bus(tmp_path)
    for sender, how in order:
        ask(bus, sender, how)
    before = asked_by(bus, other)
    asked = ["carol"] if dict(order)[canceller] == "direct" else sorted({"carol", other})
    assert rescind(bus, canceller, capsys) == (0, asked, "")
    assert asked_by(bus, canceller)["carol"] == asked_by(bus, canceller)[canceller] == ["closed-superseded"]
    assert asked_by(bus, other) == before and before["carol"] == ["owed-inbound"]
    assert list(owed_hints(bus, capsys)) == [other]


def test_a_cancellation_does_not_reach_a_seat_that_only_the_other_asker_asked(tmp_path, capsys):
    bus = setup_four(tmp_path)
    for sender, recipient in [("alice", "carol"), ("bob", "dave")]:
        assert run(bus, "send", "--from", sender, "--to", recipient, "--kind", "question",
                   "--meta", f"request_id={RID}", "-m", "question", "--quiet") == 0
    assert rescind(bus, "alice", capsys) == (0, ["carol"], "")
    assert asked_by(bus, "bob")["dave"] == ["owed-inbound"]
    assert rescind(bus, "bob", capsys) == (0, ["dave"], "")
    assert asked_by(bus, "bob")["dave"] == ["closed-superseded"]


def test_a_seat_that_did_not_ask_may_not_cancel(tmp_path, capsys):
    bus = setup_four(tmp_path)
    ask(bus, "alice", "direct")
    assert run(bus, "send", "--from", "carol", "--to", "alice", "--kind", "question", "--meta", f"request_id={RID}",
               "-m", "which one?", "--quiet") == 0  # asked back: Carol is not an asker
    refusal = "agenttalk rescind: only the requester ({}) may rescind thread 'q-1122'; {!r} did not open it\n"
    for seat in ["bob", "carol", "dave"]:
        assert rescind(bus, seat, capsys) == (2, [], refusal.format("'alice'", seat))
    ask(bus, "bob", "direct")
    for seat in ["carol", "dave"]:
        assert rescind(bus, seat, capsys) == (2, [], refusal.format("'alice' or 'bob'", seat))


def test_with_one_asker_a_cancellation_goes_where_it_always_went(tmp_path, capsys):
    bus = setup_four(tmp_path)
    ask(bus, "alice", "direct")
    assert run(bus, "send", "--from", "carol", "--to", "alice", "--kind", "question", "--meta", f"request_id={RID}",
               "-m", "which one?", "--quiet") == 0  # asked back: a copy to Alice herself, as before #1122
    assert rescind(bus, "alice", capsys) == (0, ["alice", "carol"], "")


def test_the_already_cancelled_note_is_about_the_askers_own_question(tmp_path, capsys):
    bus = setup_bus(tmp_path)
    broadcast(bus, "bob")
    broadcast(bus, "alice")
    assert rescind(bus, "alice", capsys)[2] == ""
    assert rescind(bus, "bob", capsys)[2] == ""
    assert "was already superseded" in rescind(bus, "bob", capsys)[2]


def relay_answer(bus, capsys, *extra, rid=RID, body="answer"):
    """Run ``relay operator-answer`` as Carol: the exit code, who got the answer, and what was said on stderr."""
    before = len(bus.valid_messages())
    capsys.readouterr()
    code = run(bus, "relay", "operator-answer", "--from", "carol", "--to-request", rid, *extra, "-m", body, "--quiet")
    return code, [m.recipient for m in bus.valid_messages()[before:]], capsys.readouterr().err


def newest_question(bus, sender):
    return [m.id for m in bus.valid_messages() if (m.kind, m.sender, m.recipient) == ("question", sender, "carol")][-1]


def several(**askers):
    """What ``relay_answer`` gives when these agents asked the operator under the request id: a ready command for
    each open question (#1319), none for an asker with nothing pending."""
    return 2, [], (
        f"agenttalk relay operator-answer: {len(askers)} agents asked the operator under request id 'q-1122', so "
        "nothing was sent; answer one with:"
        + "".join(f"\n  from {asker}:\n  agenttalk relay operator-answer --to-request q-1122 --to-id {question}"
                  for asker, question in sorted(askers.items()) if question != "nothing pending") + "\n")


def pending_askers(bus):
    return sorted(t.opener_sender for t in threads.pending_operator_questions(bus, bus.valid_messages()))


@pytest.mark.parametrize("operator_first", [False, True])
@pytest.mark.parametrize("how", ["direct", "group"])
def test_the_operator_answer_goes_to_the_seat_that_asked_the_operator(tmp_path, capsys, how, operator_first):
    bus = setup_four(tmp_path)
    if operator_first:
        ask_the_operator(bus, "bob", "carol")
    ask(bus, "alice", how)
    if not operator_first:
        ask_the_operator(bus, "bob", "carol")
    assert relay_answer(bus, capsys) == (0, ["bob"], "")
    assert pending_askers(bus) == []
    assert asked_by(bus, "alice")["carol"] == ["owed-inbound"] and asked_by(bus, "bob")["carol"] == ["closed"]
    code, sent, said = relay_answer(bus, capsys)
    assert (code, sent) == (2, []) and "is not pending" in said


@pytest.mark.parametrize("chosen, other", [("alice", "bob"), ("bob", "alice")])
def test_with_two_operator_questions_the_operator_chooses_one_by_its_message_id(tmp_path, capsys, chosen, other):
    bus = setup_four(tmp_path)
    ids = {}
    for sender in ["alice", "bob"]:
        ask_the_operator(bus, sender, "carol")
        ids[sender] = bus.valid_messages()[-1].id
    assert relay_answer(bus, capsys) == several(alice=ids["alice"], bob=ids["bob"])
    assert pending_askers(bus) == ["alice", "bob"]
    assert relay_answer(bus, capsys, "--to-id", ids[chosen]) == (0, [chosen], "")
    assert pending_askers(bus) == [other]
    code, sent, said = relay_answer(bus, capsys, "--to-id", ids[chosen])  # a repeat must not reach the other asker
    # batch 4 (#1193): a question already answered is refused with its own line, "nothing was sent"
    assert (code, sent, said) == (2, [], (
        f"agenttalk relay operator-answer: question {ids[chosen]} was already answered; nothing was sent.\n"))
    assert relay_answer(bus, capsys) == several(**{chosen: "nothing pending", other: ids[other]})
    assert relay_answer(bus, capsys, "--to-id", ids[other]) == (0, [other], "")


@pytest.mark.parametrize("bob_asks", ["direct", "group"])
def test_a_repeated_answer_does_not_go_to_a_seat_that_asked_the_operator_later(tmp_path, capsys, bob_asks):
    """The command for Alice's answer, run again after Bob asked, must not give her answer to him."""
    bus = setup_four(tmp_path)
    ask_the_operator(bus, "alice", "carol")
    assert relay_answer(bus, capsys) == (0, ["alice"], "")
    if bob_asks == "group":  # a group question is answered with reply, but Bob asked the operator all the same
        assert run(bus, "broadcast", "--from", "bob", "--all", "--kind", "question", "--meta", f"request_id={RID}",
                   "--meta", "needs_operator=true", "-m", "question", "--quiet") == 0
        ask_the_operator(bus, "alice", "carol")
        assert relay_answer(bus, capsys) == several(alice=newest_question(bus, "alice"), bob="nothing pending")
        return
    ask_the_operator(bus, "bob", "carol")
    assert relay_answer(bus, capsys) == several(alice="nothing pending", bob=newest_question(bus, "bob"))
    assert pending_askers(bus) == ["bob"]
    assert relay_answer(bus, capsys, "--to-id", newest_question(bus, "bob")) == (0, ["bob"], "")


@pytest.mark.parametrize("answered", [True, False], ids=["answered", "still open"])
@pytest.mark.parametrize("others", [[], ["bob"]], ids=["one asker", "two askers"])
def test_the_message_id_names_the_question_being_answered(tmp_path, capsys, answered, others):
    """--to-id names the question being answered: an open one is accepted and the answer is linked to it, an answered
    one is refused, and an answer to Alice's first question does not close the one she asked after it (#1256)."""
    bus = setup_four(tmp_path)
    ask_the_operator(bus, "alice", "carol")
    old = newest_question(bus, "alice")
    if answered:
        assert relay_answer(bus, capsys, "--to-id", old) == (0, ["alice"], "")
    for sender in ["alice", *others]:
        ask_the_operator(bus, sender, "carol")
    new = newest_question(bus, "alice")
    if answered:
        assert relay_answer(bus, capsys, "--to-id", old) == (2, [], (  # batch 4 (#1193): its own line
            f"agenttalk relay operator-answer: question {old} was already answered; nothing was sent.\n"))
    else:
        assert relay_answer(bus, capsys, "--to-id", old) == (0, ["alice"], "")
        assert bus.valid_messages()[-1].meta["in_reply_to"] == old
    assert pending_askers(bus) == ["alice", *others]
    assert relay_answer(bus, capsys, "--to-id", new) == (0, ["alice"], "")
    assert bus.valid_messages()[-1].meta["in_reply_to"] == new
    assert pending_askers(bus) == others


def test_one_asker_who_asks_again_needs_the_message_id(tmp_path, capsys):
    """The first and only question takes the request id alone; after the asker asked again the request id alone is
    refused with the complete command for the new question: whoever types only the number has perhaps read the old
    question (the maintainers' decision for #1145 with #1256)."""
    bus = setup_four(tmp_path)
    ask(bus, "bob", "direct")  # an ordinary question does not make Bob an asker of the operator
    ask_the_operator(bus, "alice", "carol")
    assert relay_answer(bus, capsys) == (0, ["alice"], "")
    code, sent, said = relay_answer(bus, capsys)
    assert (code, sent) == (2, []) and "is not pending" in said
    ask_the_operator(bus, "alice", "carol")
    again = newest_question(bus, "alice")
    assert relay_answer(bus, capsys) == (2, [], (
        "agenttalk relay operator-answer: the question changed; answer it by its message id: "
        f"agenttalk relay operator-answer --to-request q-1122 --to-id {again}\n"))
    assert pending_askers(bus) == ["alice"]
    assert relay_answer(bus, capsys, "--to-id", again) == (0, ["alice"], "")
    code, sent, said = relay_answer(bus, capsys)
    assert (code, sent) == (2, []) and "is not pending" in said


def fail_the_question_file(monkeypatch, bus, question, times):
    """Make the file of ``question`` unreadable for the first ``times`` reads of the step that decides who gets the
    operator's answer; the store then returns the other messages. The list of the failed reads is returned."""
    path, read, failed = bus.messages_dir / f"{question}.json", Path.read_text, []

    def read_text(self, *args, **kwargs):
        caller = sys._getframe(1)
        while caller and caller.f_code.co_name not in {"resolve_operator_answer_target", "read_for_operator_answer"}:
            caller = caller.f_back
        if caller and self == path and len(failed) < times:
            failed.append(self)
            raise PermissionError(13, "the file is in use just now")
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    return failed


def unreadable(question):
    return ("Cannot check which agents asked the operator because these files in .agenttalk/messages could not be "
            f"read: {question}.json; no answer was sent. ")


@pytest.mark.parametrize("extra", [False, True], ids=["request id", "message id"])
@pytest.mark.parametrize("others", [["bob"], []], ids=["two askers", "one asker"])
def test_no_operator_answer_is_sent_while_a_question_cannot_be_read(tmp_path, capsys, monkeypatch, others, extra):
    bus = setup_four(tmp_path)
    for sender in ["alice", *others, "alice"]:
        ask_the_operator(bus, sender, "carol")
    hidden, chosen = first_question(bus, "alice").id, newest_question(bus, "alice")
    with monkeypatch.context() as patch:
        failed = fail_the_question_file(patch, bus, hidden, times=1000)
        code, sent, said = relay_answer(bus, capsys, *(["--to-id", chosen] if extra else []))
    assert failed and (code, sent) == (2, [])
    assert said.startswith(f"agenttalk relay operator-answer: {unreadable(hidden)}")
    assert pending_askers(bus) == ["alice", *others]


@pytest.mark.parametrize("odd", ["20261301-000000-000000-Abcd", "20260101-990000-000000-Abcd"],
                         ids=["month 13", "hour 99"])
def test_no_operator_answer_is_sent_while_a_question_with_an_impossible_date_cannot_be_read(tmp_path, capsys,
                                                                                               monkeypatch, odd):
    """The store checks the shape of a message ID, not its date, so such a message counts like any other."""
    bus = setup_four(tmp_path)
    for sender in ["alice", "bob"]:
        ask_the_operator(bus, sender, "carol")
    path = bus.messages_dir / f"{first_question(bus, 'alice').id}.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    path.unlink()
    (bus.messages_dir / f"{odd}.json").write_text(json.dumps({**stored, "id": odd}), encoding="utf-8")
    assert pending_askers(bus) == ["alice", "bob"]
    with monkeypatch.context() as patch:
        failed = fail_the_question_file(patch, bus, odd, times=1000)
        code, sent, said = relay_answer(bus, capsys)
    assert failed and (code, sent) == (2, [])
    assert unreadable(odd) in said
    assert pending_askers(bus) == ["alice", "bob"]


def test_a_question_file_that_is_in_use_for_a_moment_does_not_stop_the_answer(tmp_path, capsys, monkeypatch):
    bus = setup_four(tmp_path)
    ask_the_operator(bus, "alice", "carol")
    failed = fail_the_question_file(monkeypatch, bus, newest_question(bus, "alice"), times=1)
    assert relay_answer(bus, capsys) == (0, ["alice"], "")
    assert failed


def test_a_message_id_that_is_not_an_operator_question_is_refused(tmp_path, capsys):
    bus = setup_four(tmp_path)
    ask(bus, "alice", "direct")
    ordinary = bus.valid_messages()[-1].id
    ask_the_operator(bus, "bob", "carol")
    code, sent, said = relay_answer(bus, capsys, "--to-id", ordinary)
    assert (code, sent) == (2, []) and "is not an operator escalation" in said
    elsewhere = bus.send(sender="bob", recipient="carol", kind="question", body="x", meta={"request_id": "q-2"}).id
    for unknown in ["no-such-message", elsewhere]:
        assert relay_answer(bus, capsys, "--to-id", unknown) == (2, [], (
            f"agenttalk relay operator-answer: message {unknown!r} is not from an asker of request id 'q-1122'.\n"))


def dashboard_answer(bus):
    """Queue an answer as the dashboard does and let the bus deliver it: the intent's record afterwards."""
    intent = bus.write_intent("answer_escalation", {"to_request": "esc-1122", "body": "answer"})
    intents.drain_intents(bus, pid=123, max_per_tick=1)
    return bus.read_intent(intent["intent_id"])


def test_a_dashboard_answer_goes_to_the_seat_that_asked_the_operator(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "RID", "esc-1122")  # the dashboard answers only esc- ids
    bus = setup_four(tmp_path)
    bus.set_role("carol", "lead")
    ask(bus, "alice", "direct")
    ask_the_operator(bus, "bob", "carol")
    assert dashboard_answer(bus)["state"] == "applied"
    assert (bus.valid_messages()[-1].sender, bus.valid_messages()[-1].recipient) == ("carol", "bob")
    assert pending_askers(bus) == []


def test_a_dashboard_answer_to_two_operator_questions_is_refused_with_both_askers(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "RID", "esc-1122")
    bus = setup_four(tmp_path)
    bus.set_role("carol", "lead")
    for sender in ["alice", "bob"]:
        ask_the_operator(bus, sender, "carol")
    record = dashboard_answer(bus)
    assert (record["state"], record["code"]) == ("denied", "several_askers")
    command = f"agenttalk relay operator-answer --to-request {RID} --to-id"
    assert all(f"from {m.sender}:\n  {command} {m.id}" in record["error"]
               for m in bus.valid_messages())  # ready (#1319), the name above its command
    assert pending_askers(bus) == ["alice", "bob"]
    assert relay_answer(bus, capsys, "--to-id", newest_question(bus, "alice"), rid=RID) == (0, ["alice"], "")
    record = dashboard_answer(bus)  # also when only Bob's question is left
    assert (record["state"], record["code"]) == ("denied", "several_askers")
    assert f"from bob:\n  agenttalk relay operator-answer --to-request {RID} --to-id {newest_question(bus, 'bob')}" in (
        record["error"]) and "from alice:" not in record["error"]


def test_a_dashboard_answer_says_that_a_question_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "RID", "esc-1122")
    bus = setup_four(tmp_path)
    bus.set_role("carol", "lead")
    for sender in ["alice", "bob"]:
        ask_the_operator(bus, sender, "carol")
    hidden = newest_question(bus, "alice")
    with monkeypatch.context() as patch:
        fail_the_question_file(patch, bus, hidden, times=1000)
        record = dashboard_answer(bus)
    assert (record["state"], record["code"]) == ("denied", "unreadable_history")
    assert record["error"].startswith(unreadable(hidden))
    assert pending_askers(bus) == ["alice", "bob"]


def test_an_answer_for_a_named_asker_is_not_refused_when_another_asks_too(tmp_path):
    """The dashboard fixes the receiver first and sends later; a second operator question may arrive in between."""
    bus = setup_four(tmp_path)
    for sender in ["alice", "bob"]:
        ask_the_operator(bus, sender, "carol")
    for sender in ["bob", "alice"]:
        result = bus.send_operator_answer_atomic(actor="carol", request_id=RID, body="answer",
                                                 expected_recipient=sender)
        assert result.ok and result.message.recipient == sender
    assert pending_askers(bus) == []


def wait_for(bus, seat, capsys, timeout="0.2"):
    """The exit code and the text of a short ``wait`` of ``seat`` on the shared request id."""
    capsys.readouterr()
    code = run(bus, "wait", "--for", seat, "--to-request", RID, "--timeout", timeout, "--interval", "0.1",
               "--grace", "0")
    return code, capsys.readouterr().out


def bob_and_alice_ask(bus, bob_first):
    """Bob asks Carol directly and Alice asks everybody, so Alice's question reaches Bob too; Bob has read it."""
    for sender, how in [("bob", "direct"), ("alice", "group")][::1 if bob_first else -1]:
        ask(bus, sender, how)
    bus.advance_cursor("bob", bus.valid_messages()[-1].id)


@pytest.mark.parametrize("bob_first", [True, False])
def test_a_wait_for_your_own_question_goes_on_when_another_asker_cancels(tmp_path, capsys, bob_first):
    bus = setup_four(tmp_path)
    bob_and_alice_ask(bus, bob_first)
    assert rescind(bus, "alice", capsys) == (0, ["bob", "carol", "dave"], "")
    code, text = wait_for(bus, "bob", capsys)
    assert code == 1 and text.startswith("(timeout: no new messages")
    question = first_question(bus, "bob")
    assert run(bus, "reply", "--from", "carol", "--to-id", question.id, "-m", "the answer", "--quiet") == 0
    code, text = wait_for(bus, "bob", capsys)
    assert code == 0 and "the answer" in text


@pytest.mark.parametrize("bob_first", [True, False])
@pytest.mark.parametrize("canceller, ends", [("alice", False), ("bob", True)])
def test_a_cancel_during_a_wait_ends_it_only_for_the_waiting_askers_own_question(tmp_path, capsys, monkeypatch,
                                                                                bob_first, canceller, ends):
    bus = setup_four(tmp_path)
    bob_and_alice_ask(bus, bob_first)
    pauses = []

    def pause(_seconds):
        pauses.append(1)
        if len(pauses) == 1:
            if ends:  # this cancel goes to Carol only, so Bob's wait looks again when Alice's cancel arrives
                assert run(bus, "rescind", "--from", "bob", "--to-request", RID, "--quiet") == 0
            assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "--quiet") == 0
        elif len(pauses) == 3 and not ends:
            question = first_question(bus, "bob")
            assert run(bus, "reply", "--from", "carol", "--to-id", question.id, "-m", "the answer", "--quiet") == 0
        assert len(pauses) < 50

    monkeypatch.setattr(cli.time, "sleep", pause)
    code, text = wait_for(bus, "bob", capsys, timeout="60")
    assert pauses and code == (3 if ends else 0)
    assert ("RESCIND  bob -> " in text) if ends else ("the answer" in text and "RESCINDED" not in text)


@pytest.mark.parametrize("bob_first", [True, False])
def test_a_wait_for_your_own_cancelled_question_ends_while_another_question_is_open(tmp_path, capsys, bob_first):
    bus = setup_four(tmp_path)
    bob_and_alice_ask(bus, bob_first)
    assert rescind(bus, "bob", capsys)[0] == 0
    code, text = wait_for(bus, "bob", capsys)
    assert code == 3 and "RESCIND  bob -> carol" in text


def check_for(bus, seat, capsys):
    """The exit codes of ``check`` for ``seat``, its text, and its JSON."""
    capsys.readouterr()
    codes = [run(bus, "check", "--for", seat, "--to-request", RID)]
    text = capsys.readouterr().out
    codes.append(run(bus, "check", "--for", seat, "--to-request", RID, "--epoch", "--gates", "--json"))
    return codes, text, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("canceller, other", [("alice", "bob"), ("bob", "alice")])
@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS)
def test_check_stops_when_one_received_question_is_cancelled_and_names_the_open_one(tmp_path, capsys, order, canceller,
                                                                                   other):
    bus = setup_bus(tmp_path)
    for sender, how in order:
        ask(bus, sender, how)
    assert check_for(bus, "carol", capsys)[0] == [0, 0]
    assert rescind(bus, canceller, capsys)[0] == 0
    cancel_message = bus.valid_messages()[-1]
    codes, text, record = check_for(bus, "carol", capsys)
    reason = (f"A question under this request ID was cancelled (from {canceller}). Still open: {other}. Before you "
              "act, have the question re-asked under a fresh request ID.")
    assert codes == [3, 3]
    assert text.startswith(f"superseded  {RID}\n  rescinded by {canceller} at ") and f"\n  {reason}\n" in text
    assert "do NOT act on this request" in text
    assert set(record) == {"request_id", "state", "rescind", "superseded_reason"}
    assert (record["state"], record["rescind"]["by"], record["superseded_reason"]) == ("superseded", canceller, reason)
    assert record["rescind"]["reason"] == cancel_message.body == "no longer needed"
    for shown in [text, json.dumps(record)]:  # no command: it would teach an answer under the stopped id
        assert "agenttalk" not in shown and "--" not in shown


def test_check_names_only_the_questions_that_are_still_open(tmp_path, capsys):
    bus = setup_four(tmp_path)
    for sender in ["alice", "bob", "dave"]:
        assert run(bus, "send", "--from", sender, "--to", "carol", "--kind", "question", "--meta", f"request_id={RID}",
                   "-m", "question", "--quiet") == 0
    assert rescind(bus, "alice", capsys)[0] == 0
    assert ("(from alice). Still open: bob, dave. Before you act, have the question re-asked under a fresh request ID."
            in check_for(bus, "carol", capsys)[2]["superseded_reason"])
    assert run(bus, "reply", "--from", "carol", "--to-id", first_question(bus, "bob").id, "-m", "answer",
               "--quiet") == 0
    assert "Still open: dave. Before you act, " in check_for(bus, "carol", capsys)[2]["superseded_reason"]
    assert rescind(bus, "dave", capsys)[0] == 0
    codes, text, record = check_for(bus, "carol", capsys)
    assert codes == [3, 3]
    assert record["superseded_reason"] == "A question under this request ID was cancelled (from alice, dave)."


def test_check_for_an_asker_whose_own_question_was_not_cancelled_or_received(tmp_path, capsys):
    """Only questions that the checking member received count: Alice asked Carol, not Bob, so Bob's check goes on."""
    bus = setup_bus(tmp_path)
    ask(bus, "bob", "direct")
    ask(bus, "alice", "direct")
    assert rescind(bus, "alice", capsys)[0] == 0
    codes, text, record = check_for(bus, "bob", capsys)
    assert codes == [0, 0] and "cancelled" not in text and "superseded_reason" not in record


@pytest.mark.parametrize("how", ["direct", "group"])
def test_check_after_the_only_askers_cancel_has_no_new_reason(tmp_path, capsys, how):
    bus = setup_bus(tmp_path)
    ask(bus, "alice", how)
    assert rescind(bus, "alice", capsys)[0] == 0
    codes, text, record = check_for(bus, "carol", capsys)
    assert codes == [3, 3] and "Still open" not in text and "under this request ID" not in text
    assert set(record) == {"request_id", "state", "rescind"}


@pytest.mark.parametrize("where", ["reply", "dashboard"])
def test_the_answer_to_withdrawn_work_is_refused_and_never_goes_to_another_asker(tmp_path, where):
    """Alice withdraws her work and question, then Bob asks; both answer paths refuse Alice's withdrawn work."""
    bus = setup_four(tmp_path)
    bus.set_role("carol", "lead")
    kind = "review-request" if where == "reply" else "proposal"  # the dashboard answers only a proposal by its kind
    bus.send(sender="alice", recipient="carol", kind=kind, body="work", meta={"request_id": RID})
    ask(bus, "alice", "direct")
    assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
    ask(bus, "bob", "direct")
    before = bus.valid_messages()
    if where == "reply":
        assert run(bus, *shlex.split(f"reply --from carol --to-request {RID} {WORK[kind][1]} -m answer --quiet")) == 3
    else:
        intent = bus.write_intent("reply", {"to_request": RID, "body": "answer", "reply_kind": "proposal-response",
                                            "status": "accepted"})
        intents.drain_intents(bus, pid=123, max_per_tick=1)
        result = bus.read_intent(intent["intent_id"])
        assert result["state"] != "applied"
        assert "rescind" in result["error"].lower()
    assert bus.valid_messages()[len(before):] == []


@pytest.mark.parametrize("history", [["alice work", "bob direct", "dave direct"],
                                     ["alice work", "alice direct", "bob direct"]],
                         ids=["two askers", "alice asks too"])
@pytest.mark.parametrize("kind", WORK)
def test_the_printed_command_for_work_answers_its_sender_when_another_seat_asked_last(tmp_path, capsys, monkeypatch,
                                                                                     kind, history):
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_four(tmp_path)
    work = mixed_history(bus, kind, history)
    assert follow(bus, owed_hints(bus, capsys)["alice"]) == "alice"
    assert bus.valid_messages()[-1].meta["in_reply_to"] == work


@pytest.mark.parametrize("own", ["answered", "withdrawn"])
def test_a_wait_for_a_received_question_goes_on_when_the_seats_own_question_ends(tmp_path, own):
    """Alice asks Carol, and Carol asks Dave under the same id: the end of Carol's question does not end Alice's."""
    bus = setup_four(tmp_path)
    ask(bus, "alice", "direct")
    assert run(bus, "send", "--from", "carol", "--to", "dave", "--kind", "question",
               "--meta", f"request_id={RID}", "-m", "which one?", "--quiet") == 0
    if own == "answered":
        assert run(bus, "reply", "--from", "dave", "--to-request", RID, "-m", "this one", "--quiet") == 0
    else:
        assert run(bus, "rescind", "--from", "carol", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0

    def scoped():
        bus.advance_cursor("carol", bus.valid_messages()[-1].id)
        state = recv_api.poll(bus, "carol", scoped_request_id=RID)["scoped"]
        return state["closed"], state["superseded"]

    assert scoped() == (False, False)
    assert run(bus, "reply", "--from", "carol", "--to-id", first_question(bus, "alice").id, "-m", "a", "--quiet") == 0
    assert scoped()[0]  # nothing received is open now: the seat's own row decides


def test_a_dashboard_answer_goes_to_the_asker_of_the_chosen_row(tmp_path):
    """Alice and Bob ask Carol under one id; the answer typed on Alice's row went to Bob, the latest asker."""
    bus = setup_four(tmp_path)
    bus.set_role("carol", "lead")
    alice = bus.send(sender="alice", recipient="carol", kind="question", body="A?", meta={"request_id": RID})
    bus.send(sender="bob", recipient="carol", kind="question", body="B?", meta={"request_id": RID})
    other = bus.send(sender="alice", recipient="carol", kind="question", body="C?", meta={"request_id": "q-other"})
    to_dave = bus.send(sender="alice", recipient="dave", kind="question", body="D?", meta={"request_id": RID})
    rows = web._derive_root_thread_sets(bus, bus.valid_messages(), ["alice", "bob", "carol", "dave"], None).active
    chosen = next(r for r in rows if r["request_id"] == RID and r["opener"] == "alice")
    assert chosen["question_id"] == alice.id

    def answer(question_id):
        before = len(bus.valid_messages())
        intent = bus.write_intent("reply", {"to_request": RID, "to_id": question_id, "body": "answer"})
        intents.drain_intents(bus, pid=123, max_per_tick=1)
        return bus.read_intent(intent["intent_id"])["state"], [m.recipient for m in bus.valid_messages()[before:]]

    assert answer(other.id) == ("denied", [])  # a question under another number
    assert answer(to_dave.id) == ("denied", [])  # a question that was not sent to Carol
    assert answer(chosen["question_id"]) == ("applied", ["alice"])


def test_a_wait_edge_uses_the_waiters_own_row_when_another_seat_asked_it_under_the_same_id(tmp_path):
    """Dave asks Alice, then Alice asks the group under the same id and waits: Dave's row for Alice came first."""
    bus = setup_four(tmp_path)
    bus.send(sender="dave", recipient="alice", kind="question", body="D?", meta={"request_id": RID})
    broadcast(bus, "alice")
    bus.write_waiting(
        "alice",
        {"pid": os.getpid(), "to_request": RID, "since": "2026-01-01T00:00:00Z", "deadline_epoch": time.time() + 60},
    )
    edges, _ = coordination_stall._wait_edges(bus, bus.valid_messages(), {}, now_epoch=time.time())
    assert [(e.waiter, e.request_id, e.responders) for e in edges] == [("alice", RID, ("bob", "carol", "dave"))]


# The maintainers' table for the last round (#1145): one test per line, for a task, a review and a proposal. Rule 1:
# a printed answer command names one message. Rule 2: a typed answer goes to the sender of that kind of work, or it is
# refused. Line 5 is test_the_details_for_the_seats_own_work_go_to_the_seat_that_asked_for_them above.


def typed_answer(bus, kind, rid=RID):
    """Carol's typed answer to the work by its request id: the exit code and who got it."""
    before = len(bus.valid_messages())
    code = run(bus, *shlex.split(f"reply --from carol --to-request {rid} {WORK[kind][1]} -m answer --quiet"))
    return code, [m.recipient for m in bus.valid_messages()[before:]]


def send_alices(bus, kind, rid=RID, **meta):
    return bus.send(sender="alice", recipient="carol", kind=kind, body="work", meta={"request_id": rid, **meta})


@pytest.mark.parametrize("kind", WORK)
def test_table_1_a_typed_answer_to_withdrawn_work_is_refused_when_another_seat_asks(tmp_path, kind):
    """Alice sends work and withdraws it, Bob asks, Carol gives a typed answer: refused."""
    bus = setup_four(tmp_path)
    send_alices(bus, kind)
    assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
    ask(bus, "bob", "direct")
    assert typed_answer(bus, kind) == (3, [])


@pytest.mark.parametrize("kind", WORK)
def test_table_2_a_typed_answer_goes_to_the_work_when_another_seat_asked_first(tmp_path, kind):
    """Bob asks, Alice sends work, Carol gives a typed answer: Alice."""
    bus = setup_four(tmp_path)
    ask(bus, "bob", "direct")
    work = send_alices(bus, kind)
    assert typed_answer(bus, kind) == (0, ["alice"])
    assert bus.valid_messages()[-1].meta["in_reply_to"] == work.id


@pytest.mark.parametrize("kind", WORK)
def test_table_3_a_printed_command_keeps_its_receiver_when_others_ask_later(tmp_path, capsys, monkeypatch, kind):
    """Alice sends work, the command is printed, Bob and Dave ask, the command is used: Alice. Printed by sync while
    Alice is the only one who asked (Rule 1), and in the wrapped turn of the work."""
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    for where in ["sync", "turn"]:
        bus = setup_four(tmp_path / where)
        work = send_alices(bus, kind)
        if where == "sync":
            command = owed_hints(bus, capsys)["alice"].split("   #")[0]
        else:
            command = turn_commands(bus, "alice")[0].split(" --kind")[0].replace(" -m 'your answer here'", "")
        ask(bus, "bob", "direct")
        ask(bus, "dave", "direct")
        assert follow(bus, command) == "alice", where
        printed = " --from carol --file <answer-file>" if where == "sync" else ""
        assert command.endswith(f" --to-id {work.id}{printed}"), where


@pytest.mark.parametrize("kind", ["task", "review-request"])  # the store replaces only these two (work_tags.OPENERS)
def test_table_4_a_command_for_replaced_work_goes_to_its_sender_when_another_seat_asks(
    tmp_path, capsys, monkeypatch, kind
):
    """Alice replaces her work by a new number, Bob asks under the old one, the printed command is used at once:
    Alice. Also a typed answer to the old work by its number goes to Alice (Rule 2)."""
    monkeypatch.setenv("AGENTTALK_SELF", "carol")
    bus = setup_four(tmp_path)
    tags = {"work_item": "issue-1", "stage": WORK[kind][0], "work_cycle": "2", "work_round": "3"}
    old = send_alices(bus, kind, **tags)
    send_alices(bus, kind, rid="q-new", supersedes=RID, **tags)
    ask(bus, "bob", "direct")
    command = owed_hints(bus, capsys)["alice"].split("   #")[0]
    assert follow(bus, command) == "alice"
    assert command.endswith(f" --to-id {old.id} --from carol --file <answer-file>")
    assert typed_answer(bus, kind) == (0, ["alice"])


def test_dashboard_answer_to_withdrawn_proposal_is_refused_when_another_seat_asks(tmp_path):
    """A question under the same number does not make a withdrawn proposal answerable."""
    bus = setup_four(tmp_path)
    bus.set_role("carol", "lead")
    send_alices(bus, "proposal")
    assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
    ask(bus, "bob", "direct")
    before = len(bus.valid_messages())
    intent = bus.write_intent(
        "reply", {"to_request": RID, "body": "answer", "reply_kind": "proposal-response", "status": "accepted"}
    )
    intents.drain_intents(bus, pid=123, max_per_tick=1)
    result = bus.read_intent(intent["intent_id"])
    assert result["state"] != "applied"
    assert "rescind" in result["error"].lower()
    assert bus.valid_messages()[before:] == []


@pytest.mark.parametrize("kind", WORK)
def test_a_typed_answer_without_that_kind_of_work_is_refused(tmp_path, capsys, kind):
    """Rule 2 without any work: only Bob asked, so a typed answer has nobody to go to."""
    bus = setup_four(tmp_path)
    ask(bus, "bob", "direct")
    capsys.readouterr()
    assert typed_answer(bus, kind) == (2, [])
    assert f"no {kind} under that request_id was sent to carol" in capsys.readouterr().err


# Rule 2 (#1145), each typed answer against each other kind of work: Alice sent Carol only that other work
OTHER_WORK = [(typed, sent) for typed in WORK for sent in WORK if sent != typed]


@pytest.mark.parametrize("typed, sent", OTHER_WORK, ids=[f"{WORK[t][1].split()[1]}-to-{s}" for t, s in OTHER_WORK])
def test_a_typed_answer_to_another_kind_of_work_is_refused_before_it_is_sent(tmp_path, capsys, typed, sent):
    """The refusal names the answer that fits the work that was sent (the #1018 guidance)."""
    bus = setup_bus(tmp_path)
    send_alices(bus, sent)
    capsys.readouterr()
    assert typed_answer(bus, typed) == (2, [])
    error = capsys.readouterr().err
    assert f"no {typed} under that request_id was sent to carol" in error
    assert f"--kind {WORK[sent][1].split()[1]}" in error


@pytest.mark.parametrize("sent", ["task", "review-request"])  # the dashboard gives a typed answer only to a proposal
def test_a_dashboard_proposal_answer_to_another_kind_of_work_is_refused_before_it_is_sent(tmp_path, sent):
    bus = setup_bus(tmp_path)
    bus.set_role("carol", "lead")
    send_alices(bus, sent)
    before = len(bus.valid_messages())
    intent = bus.write_intent(
        "reply", {"to_request": RID, "body": "answer", "reply_kind": "proposal-response", "status": "accepted"}
    )
    intents.drain_intents(bus, pid=123, max_per_tick=1)
    stored = bus.read_intent(intent["intent_id"])
    assert (stored["state"], stored["code"]) == (Store.INTENT_DENIED, "reply_anchor_not_found")
    assert f"no proposal under request_id '{RID}' was sent to 'carol'" in stored["error"]
    assert bus.valid_messages()[before:] == []
