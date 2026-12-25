"""Rule 3 of #1145: a plain answer by number never guesses.

One seat waits for an answer from you under the number: the answer goes to it. Several wait: nothing is sent, and one
ready ``--to-id`` command is shown for each of them. Nobody waits: as before.
"""

from contextlib import suppress
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import shlex
import shutil

import pytest

from agenttalk import cli, coordination_stall, deadman, doctor, intents, lead_loop_cadence, threads, web
from agenttalk.store import CONTROL_KINDS, OPENER_KINDS, RescindedResponseRefused, Store
from agenttalk.wrapper import recv_api

RID = "q-1145"
SEATS = ["alice", "bob", "carol", "dave"]
NEEDS_INFO = ["--kind", "review-result", "--meta", "status=needs-info", "--meta", "verdict=HOLD"]


def setup(tmp_path):
    bus = Store(tmp_path)
    bus.init(SEATS)
    return bus


def run(bus, *args):
    return cli.main(["--root", str(bus.root), *args])


def ask(bus, sender, to="carol"):
    return bus.send(sender=sender, recipient=to, kind="question", body="?", meta={"request_id": RID})


def plain_answer(bus, capsys, *extra):
    """Carol answers by number alone: the exit code, who got it (and what it answers), and what was said."""
    before = len(bus.valid_messages())
    capsys.readouterr()
    code = run(bus, "reply", "--from", "carol", "--to-request", RID, *extra, "-m", "answer", "--quiet")
    sent = [(m.recipient, m.meta.get("in_reply_to")) for m in bus.valid_messages()[before:]]
    return code, sent, capsys.readouterr().err


def owed_peers(bus, capsys):
    """The seats that ``sync`` says Carol owes an answer under the number, once she has read everything."""
    assert run(bus, "ack", "--for", "carol") == 0
    capsys.readouterr()
    assert run(bus, "sync", "--for", "carol", "--json") == 0
    rows = json.loads(capsys.readouterr().out)["threads"]
    return {t["peer"] for t in rows if t["request_id"] == RID and t["state"] == "owed-inbound"}


# --- story 1: Carol asks Alice for a review and Bob a question; Alice asks for details, Bob answers -------------------


@pytest.mark.parametrize("bob_last", [True, False], ids=["bob answers last", "alice asks last"])
def test_review_details_are_refused_when_another_recipient_also_wrote_back(tmp_path, capsys, bob_last):
    bus = setup(tmp_path)
    review = bus.send(sender="carol", recipient="alice", kind="review-request", body="r", meta={"request_id": RID})
    question = ask(bus, "carol", to="bob")
    replies = [["--from", "alice", "--to-id", review.id, *NEEDS_INFO], ["--from", "bob", "--to-id", question.id]]
    for reply in replies if bob_last else replies[::-1]:
        assert run(bus, "reply", *reply, "-m", "text", "--quiet") == 0
    details = next(m for m in bus.valid_messages() if m.kind == "review-result")
    bob = next(m for m in bus.valid_messages() if m.sender == "bob" and m.recipient == "carol")
    code, sent, said = plain_answer(bus, capsys)
    assert (code, sent) == (2, [])
    assert f"agenttalk reply --to-id {details.id}   # alice" in said
    assert f"agenttalk reply --to-id {bob.id}   # bob" in said
    assert run(bus, "reply", "--from", "carol", "--to-id", details.id, "-m", "answer", "--quiet") == 0
    assert bus.valid_messages()[-1].recipient == "alice"


# --- story 3: Carol sends Dave work, Dave asks for details, Alice asks Carol a question ------------------------------


@pytest.mark.parametrize("alice_first", [False, True], ids=["dave first", "alice first"])
def test_a_plain_answer_is_refused_when_the_reviewer_and_an_asker_both_wait(tmp_path, capsys, alice_first):
    """Master sent it to Dave, the previous head to Alice; both wait for Carol, so it is a guess either way."""
    bus = setup(tmp_path)
    question = ask(bus, "alice") if alice_first else None
    review = bus.send(sender="carol", recipient="dave", kind="review-request", body="r", meta={"request_id": RID})
    assert run(bus, "reply", "--from", "dave", "--to-id", review.id, *NEEDS_INFO, "-m", "which?", "--quiet") == 0
    details = bus.valid_messages()[-1]
    question = question or ask(bus, "alice")
    code, sent, said = plain_answer(bus, capsys)
    assert (code, sent) == (2, [])
    assert "2 agents wait for your answer" in said
    assert f"agenttalk reply --to-id {question.id}   # alice" in said
    assert f"agenttalk reply --to-id {details.id}   # dave" in said
    for command, who in [(f"--to-id {question.id}", "alice"), (f"--to-id {details.id}", "dave")]:
        assert run(bus, "reply", "--from", "carol", *command.split(), "-m", "answer", "--quiet") == 0
        assert bus.valid_messages()[-1].recipient == who


@pytest.mark.parametrize("alice_first", [False, True], ids=["dave first", "alice first"])
def test_a_plain_answer_is_refused_when_an_asker_waits_and_the_worker_of_a_task_wrote_back(tmp_path, capsys,
                                                                                          alice_first):
    """The maintainers' addition (7978331501): only Alice waits in the lists, but Dave, who has Carol's open task, wrote
    "which one?" and has no reply yet. Master sent it to Dave, the round-17 head to Alice: either is a guess."""
    bus = setup(tmp_path)
    question = ask(bus, "alice") if alice_first else None
    task = bus.send(sender="carol", recipient="dave", kind="task", body="t", meta={"request_id": RID})
    assert run(bus, "reply", "--from", "dave", "--to-id", task.id, "-m", "which?", "--quiet") == 0
    which = bus.valid_messages()[-1]
    question = question or ask(bus, "alice")
    code, sent, said = plain_answer(bus, capsys)
    assert (code, sent) == (2, []) and "2 agents wait for your answer" in said
    for message, who in [(question, "alice"), (which, "dave")]:
        command = f"agenttalk reply --to-id {message.id}   # {who}"
        assert command in said
        program, *args = shlex.split(command, comments=True)
        assert run(bus, *args, "--from", "carol", "-m", "answer", "--quiet") == 0
        assert (bus.valid_messages()[-1].recipient, bus.valid_messages()[-1].meta["in_reply_to"]) == (who, message.id)


def test_a_group_task_with_notes_from_two_members_works_as_on_master(tmp_path, capsys):
    """Nobody waits for Carol, so the notes of two members of her group task do not make her answer refused."""
    bus = setup(tmp_path)
    bus.set_role("carol", "lead")
    for seat in ["alice", "bob", "dave"]:
        bus.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(bus, "broadcast", "--from", "carol", "--all", "--kind", "task", "--meta", f"request_id={RID}",
               "-m", "task", "--quiet") == 0
    for member in ["alice", "bob"]:
        copy = next(m for m in bus.valid_messages() if m.kind == "task" and m.recipient == member)
        assert run(bus, "reply", "--from", member, "--to-id", copy.id, "-m", "note", "--quiet") == 0
    history = bus.valid_messages()
    before = threads.reply_anchor(history, "carol", RID)
    assert threads.waiting_answers(history, "carol", RID) == {}
    assert plain_answer(bus, capsys)[:2] == (0, [(before.sender, before.id)])


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")], ids=["alice first", "bob first"])
@pytest.mark.parametrize("group", [False, True], ids=["direct", "to the group"])
def test_a_plain_answer_is_refused_while_two_askers_wait(tmp_path, capsys, order, group):
    bus = setup(tmp_path)
    for sender in order:
        if group:
            assert run(bus, "broadcast", "--from", sender, "--all", "--kind", "question",
                       "--meta", f"request_id={RID}", "-m", "q", "--quiet") == 0
        else:
            ask(bus, sender)
    code, sent, said = plain_answer(bus, capsys)
    assert (code, sent) == (2, []) and said.count("agenttalk reply --to-id ") == 2
    first = next(m for m in bus.valid_messages() if m.sender == order[0] and m.recipient == "carol")
    assert run(bus, "reply", "--from", "carol", "--to-id", first.id, "-m", "answer", "--quiet") == 0
    last = next(m for m in bus.valid_messages() if m.sender == order[1] and m.recipient == "carol")
    assert plain_answer(bus, capsys) == (0, [(order[1], last.id)], "")  # now only one waits


# --- as before -------------------------------------------------------------------------------------------------------


def test_a_group_question_answered_by_several_members_works_as_before(tmp_path, capsys):
    bus = setup(tmp_path)
    assert run(bus, "broadcast", "--from", "carol", "--all", "--kind", "question",
               "--meta", f"request_id={RID}", "-m", "q", "--quiet") == 0
    for member in ["alice", "bob"]:
        assert run(bus, "reply", "--from", member, "--to-request", RID, "-m", "a", "--quiet") == 0
    history = bus.valid_messages()
    before = threads.reply_anchor(history, "carol", RID)
    assert plain_answer(bus, capsys)[:2] == (0, [(before.sender, before.id)])  # its unread-reminder is not Rule 3
    assert threads.waiting_answers(history, "carol", RID) == {}  # nobody waits: as before


def test_one_agent_asking_twice_works_as_before(tmp_path, capsys):
    bus = setup(tmp_path)
    first = ask(bus, "alice")
    newest = ask(bus, "alice")
    assert threads.reply_anchor(bus.valid_messages(), "carol", RID).id == first.id  # the message it answered before
    # the same question sent again is one question, answered by its newest copy (the maintainers' rule, #1319)
    assert plain_answer(bus, capsys) == (0, [("alice", newest.id)], "")


# --- the texts -------------------------------------------------------------------------------------------------------


def test_the_typed_answer_refusal_names_the_question_to_answer(tmp_path, capsys):
    bus = setup(tmp_path)
    question = ask(bus, "alice")
    code, sent, said = plain_answer(bus, capsys, "--kind", "task-response", "--meta", "status=done",
                                    "--meta", "verdict=done")
    assert (code, sent) == (2, [])
    printed = f"\n  agenttalk reply --to-id {question.id}   # alice\n"
    assert said.endswith(f"To answer a question, leave out --kind:{printed}")
    program, *args = shlex.split(said.splitlines()[-1].split("   #")[0])  # copied as it stands (#1319)
    assert program == "agenttalk" and run(bus, *args, "--from", "carol", "-m", "answer", "--quiet") == 0
    assert (bus.valid_messages()[-1].recipient, bus.valid_messages()[-1].meta["in_reply_to"]) == ("alice", question.id)


def test_an_answer_after_only_the_opener_was_archived_by_hand_says_so(tmp_path, capsys):
    """Normal clean-up never leaves this state; master sent the answer to the later message, now it is refused."""
    bus = setup(tmp_path)
    review = bus.send(sender="alice", recipient="carol", kind="review-request", body="r", meta={"request_id": RID})
    bus.send(sender="alice", recipient="carol", kind="message", body="ping", meta={"request_id": RID})
    (path,) = Path(bus.messages_dir).rglob(f"{review.id}.json")
    path.unlink()
    code, sent, said = plain_answer(bus, capsys, "--kind", "review-result", "--meta", "status=rejected",
                                    "--meta", "verdict=FIX")
    assert (code, sent) == (2, [])
    assert "no matching work in the live history; ask for a new request" in said.lower()
    assert "leave out --kind" not in said  # a plain answer would not reach the archived work either


# --- the dashboard (story 2): Alice and Bob ask Carol, the operator opens Alice's conversation -----------------------


def dashboard_answer(bus, **payload):
    before = len(bus.valid_messages())
    intent = bus.write_intent("reply", {"to_request": RID, "body": "answer", **payload})
    intents.drain_intents(bus, pid=123, max_per_tick=1)
    record = bus.read_intent(intent["intent_id"])
    return record["state"], [m.recipient for m in bus.valid_messages()[before:]], json.dumps(record)


def rows_of(bus):
    return web._derive_root_thread_sets(bus, bus.valid_messages(), SEATS, None)


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")], ids=["alice first", "bob first"])
def test_the_dashboard_refuses_a_plain_answer_by_number_while_two_wait(tmp_path, order):
    """A list that does not know the asker (the agent page, the learning page, a line with work) sends the number."""
    bus = setup(tmp_path)
    bus.set_role("carol", "lead")
    for sender in order:
        ask(bus, sender)
    state, sent, record = dashboard_answer(bus)
    assert (state, sent) == ("denied", []) and "open the conversation of the agent you mean" in record


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")], ids=["alice first", "bob first"])
def test_the_dashboard_line_with_work_is_refused_while_its_sender_and_an_asker_wait(tmp_path, order):
    bus = setup(tmp_path)
    bus.set_role("carol", "lead")
    for sender in order:
        if sender == "alice":
            bus.send(sender="alice", recipient="carol", kind="task", body="t", meta={"request_id": RID})
        else:
            ask(bus, "bob")
    work = [r for r in rows_of(bus).active if r["request_id"] == RID and r["opener_kind"] == "task"]
    assert all("question_id" not in r for r in work)  # a line with work does not know an asker's question
    assert dashboard_answer(bus)[:2] == ("denied", [])


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")], ids=["alice first", "bob first"])
def test_the_dashboard_answer_from_an_active_or_archived_line_goes_to_its_asker(tmp_path, order):
    """The active list ("Active threads" and the conversation list share its rows) and the archived list."""
    bus = setup(tmp_path)
    bus.set_role("carol", "lead")
    asked = {sender: ask(bus, sender) for sender in order}
    active = {r["opener"]: r["question_id"] for r in rows_of(bus).active if r["request_id"] == RID}
    assert active == {"alice": asked["alice"].id, "bob": asked["bob"].id}
    assert dashboard_answer(bus, to_id=active["alice"])[:2] == ("applied", ["alice"])
    assert run(bus, "ack", "--for", "alice") == 0  # Alice has read it: her line is archived
    archived = {r["opener"]: r.get("question_id") for r in rows_of(bus).terminal if r["request_id"] == RID}
    assert archived == {"alice": asked["alice"].id}  # only Bob waits now
    assert dashboard_answer(bus, to_id=archived["alice"])[:2] == ("applied", ["alice"])
    assert dashboard_answer(bus)[:2] == ("applied", ["bob"])  # by number: the only one that waits


@pytest.mark.parametrize("order", [("alice", "bob"), ("bob", "alice")], ids=["alice first", "bob first"])
def test_an_active_threads_row_opens_the_conversation_of_its_question(tmp_path, order):
    """The rows that "Active threads" lists (``threads`` in the dashboard state) carry the question id that the row
    passes when it opens the conversation: the answer typed there goes to Alice, not to the latest asker."""
    bus = setup(tmp_path)
    bus.set_role("carol", "lead")
    asked = {sender: ask(bus, sender) for sender in order}
    listed, _, _ = web._derive_root_threads(bus, bus.valid_messages(), SEATS, None)
    alice = next(r for r in listed if r["request_id"] == RID and r["opener"] == "alice")
    assert alice["question_id"] == asked["alice"].id
    assert dashboard_answer(bus, to_id=alice["question_id"])[:2] == ("applied", ["alice"])


def closed_then_later_broadcasts(bus, answer_dave):
    """Alice asks the group and Carol closes the number by hand; then Bob and Dave ask the group under it."""
    bus.set_role("carol", "lead")
    for sender in ["alice", "bob", "dave"]:
        assert run(bus, "broadcast", "--from", sender, "--all", "--kind", "question", "--meta", f"request_id={RID}",
                   "-m", "q", "--quiet") == 0
        if sender == "alice":
            assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
    if answer_dave:
        dave = next(m for m in bus.valid_messages() if m.sender == "dave" and m.recipient == "carol")
        assert run(bus, "reply", "--from", "carol", "--to-id", dave.id, "-m", "answer", "--quiet") == 0
    return next(m for m in bus.valid_messages() if m.sender == "bob" and m.recipient == "carol")


@pytest.mark.parametrize("where", ["dashboard", "cli"])
def test_a_close_by_hand_keeps_its_boundary_and_the_answer_reaches_the_later_asker(tmp_path, capsys, where):
    """Codex reviewer, round 17: the dashboard read the close as "everything closed" and sent this to Dave, who already
    had his answer. Bob, who asked after the close, is the only one that waits."""
    bus = setup(tmp_path)
    bob = closed_then_later_broadcasts(bus, answer_dave=True)
    closed = cli._closed_rids(bus, "carol")
    assert set(threads.waiting_answers(bus.valid_messages(), "carol", RID, closed)) == {"bob"}
    if where == "dashboard":
        assert dashboard_answer(bus)[:2] == ("applied", ["bob"])
    else:
        assert plain_answer(bus, capsys)[:2] == (0, [("bob", bob.id)])


@pytest.mark.parametrize("where", ["dashboard", "cli"])
def test_a_close_by_hand_then_two_later_askers_is_refused(tmp_path, capsys, where):
    bus = setup(tmp_path)
    closed_then_later_broadcasts(bus, answer_dave=False)
    if where == "dashboard":
        assert dashboard_answer(bus)[:2] == ("denied", [])
    else:
        assert plain_answer(bus, capsys)[:2] == (2, [])


# Bob asks Carol directly under one number, Carol closes it by hand (``ack --to-request``), and questions follow.
# "answer x" is Carol's answer by x's exact message id. The receiver on master b69e3f10 was measured in throwaway
# stores (round 19, git archive of b69e3f10, command line and dashboard alike): Bob, answering bob1, every time. Since
# #1319 the command line links Bob's newest copy of the same question: equal copies are one question (maintainers).
DIRECT_CLOSE = {
    # the Codex reviewer's story (round 18): the head sent it to Alice, who already had her answer
    "re-asked after the close, the other asker answered": (["bob1", "close", "bob2", "alice3", "answer alice3"], "bob"),
    "re-asked before the close, the other answered": (["bob1", "bob2", "close", "alice3", "answer alice3"], "bob"),
    "re-asked after the close, alone": (["bob1", "close", "bob2"], "bob"),
    "the other asker before the close, re-asked after it": (["bob1", "alice2", "close", "bob3"], "bob"),
    "nothing after the close": (["bob1", "alice2", "close"], "bob"),
    # Bob and Alice both wait after the close: Rule 3 refuses (master: Bob)
    "two later askers": (["bob1", "close", "bob2", "alice3"], None),
}


@pytest.mark.parametrize("where", ["cli", "dashboard"])
@pytest.mark.parametrize("steps, receiver", DIRECT_CLOSE.values(), ids=DIRECT_CLOSE)
def test_a_close_by_hand_of_direct_questions_keeps_its_boundary(tmp_path, capsys, where, steps, receiver):
    bus = setup(tmp_path)
    bus.set_role("carol", "lead")
    asked = {}
    for step in steps:
        if step == "close":
            assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
        elif step.startswith("answer "):
            assert run(bus, "reply", "--from", "carol", "--to-id", asked[step.split()[1]].id, "-m", "a", "--quiet") == 0
        else:
            asked[step] = ask(bus, step.rstrip("0123456789"))
    if where == "dashboard":
        assert dashboard_answer(bus)[:2] == (("applied", [receiver]) if receiver else ("denied", []))
    else:
        newest = [q for step, q in asked.items() if step.startswith("bob")][-1]
        assert plain_answer(bus, capsys)[:2] == ((0, [(receiver, newest.id)]) if receiver else (2, []))


@pytest.mark.parametrize("after", [[], ["bob"], ["bob", "alice"]], ids=["nothing", "bob asks again", "both ask"])
def test_sync_shows_a_direct_question_asked_after_a_close_by_hand(tmp_path, capsys, after):
    """Questions at or before the close stay closed; one asked after it waits again, as a group question does."""
    bus = setup(tmp_path)
    ask(bus, "bob")
    ask(bus, "alice")
    assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
    for sender in after:
        ask(bus, sender)
    assert owed_peers(bus, capsys) == set(after)


def master_reply_anchor(messages, agent, request_id):
    """``threads.reply_anchor`` as it is on master b69e3f10 (threads.py:708), copied for the judge of the random test:
    the receiver of a plain answer by number when nobody waits must be master's. Its helpers are unchanged there."""
    group = sorted((m for m in messages if (m.meta or {}).get("request_id") == request_id), key=lambda m: m.id)
    matches = [m for m in group if m.recipient == agent and m.kind not in CONTROL_KINDS]
    if not matches:
        return None
    fallback = matches[-1]
    opener = next((m for m in group if m.kind in OPENER_KINDS), None)
    if opener is None:
        return fallback
    if threads._find_superseding_rescind(group, opener.sender, opener.id) is not None:
        return fallback
    if any((m.meta or {}).get("supersedes") == request_id and m.kind in OPENER_KINDS for m in messages):
        return fallback
    if (opener.meta or {}).get("broadcast_id"):
        return next((m for m in reversed(matches) if m.sender == opener.sender), fallback)
    if agent not in (opener.sender, opener.recipient):
        return fallback
    requester, responder = opener.sender, opener.recipient
    anchor = opener if responder == agent else None
    ball, terminal = responder, False
    for m in group:
        if m.id <= opener.id or m.kind in CONTROL_KINDS or m.kind == "rescind":
            continue
        old_ball, old_terminal = ball, terminal
        moved, ball, terminal = threads._replay_step(opener, m, requester, responder, ball, terminal)
        if moved and m.recipient == agent and ball == agent and (old_terminal or old_ball != agent):
            anchor = m
    return anchor or fallback


# Bob asks Carol, Carol closes the number by hand, and Bob withdraws it (``rescind``). On master b69e3f10 (round 20,
# measured in throwaway stores) none of these shows Bob as waiting or prints a command to answer him, ``check`` says 3
# (withdrawn), and an answer by number goes to the receiver below. Bob asking again after his withdrawal is refused by
# the bus (exit 3) on master and head alike.
RESCIND_CLOSE = {
    "re-asked after the close, then withdrawn": (["bob", "close", "bob", "rescind"], "bob"),
    "withdrawn before the close": (["bob", "rescind", "close"], "bob"),
    "re-asked, withdrawn, re-asked again": (["bob", "close", "bob", "rescind", "bob"], "bob"),
    "withdrawn after the close, then asked again": (["bob", "close", "rescind", "bob"], "bob"),
    # Alice's own question after the close waits (round 19); master kept it closed, and sent the answer to her too
    "Alice asks after Bob withdrew": (["bob", "close", "bob", "rescind", "alice"], "alice"),
}


def withdrawn_story(bus, steps):
    for step in steps:
        if step == "close":
            assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
        elif step == "rescind":
            assert run(bus, "rescind", "--from", "bob", "--to-request", RID, "-m", "withdrawn") == 0
        elif step == "bob" and any(m.kind == "rescind" for m in bus.valid_messages()):
            assert run(bus, "send", "--from", "bob", "--to", "carol", "--kind", "question", "--meta",
                       f"request_id={RID}", "-m", "?") == 3
        else:
            ask(bus, step)


@pytest.mark.parametrize("steps, receiver", RESCIND_CLOSE.values(), ids=RESCIND_CLOSE)
def test_a_withdrawn_request_stays_withdrawn_after_a_close_by_hand(tmp_path, capsys, steps, receiver):
    """Codex reviewer, round 19: the question after the close reopened Bob's row, and the close then hid his
    withdrawal, so sync printed a ready answer to a request Bob had withdrawn."""
    bus = setup(tmp_path)
    withdrawn_story(bus, steps)
    assert run(bus, "ack", "--for", "carol") == 0
    capsys.readouterr()
    assert run(bus, "sync", "--for", "carol", "--json") == 0
    rows = [t for t in json.loads(capsys.readouterr().out)["threads"] if t["request_id"] == RID]
    assert run(bus, "sync", "--for", "carol") == 0
    text = capsys.readouterr().out
    bob = [m.id for m in bus.valid_messages() if m.sender == "bob"]
    assert [(t["peer"], t["state"]) for t in rows] == ([] if receiver == "bob" else [("alice", "owed-inbound")])
    assert not any(i in (t["hint"] or "") for t in rows for i in bob)
    assert not any(f"--to-id {i}" in text for i in bob)
    assert run(bus, "check", "--for", "carol", "--to-request", RID) == 3
    master = master_reply_anchor(bus.valid_messages(), "carol", RID)
    assert plain_answer(bus, capsys)[:2] == (0, [(receiver, master.id)])


# Each reader builds the close map with its boundary and reads the rows' states. (The doctor's stale-task check reads
# only tasks the seat gave itself: a question to that seat, which is what reopens a row, never reaches it.)
CLOSE_READERS = {
    # an answer owed for over a second is an alarm (a broken setup is an error, never "ok")
    "deadman": lambda bus, later: deadman.check(bus, threshold_seconds=1, now=later)[1]["status"] != "ok",
    # a lead without a heartbeat is warned about only while it has open work
    "doctor": lambda bus, later: doctor._check_lead_unarmed(bus),
    "lead_loop_cadence": lambda bus, later: lead_loop_cadence.build_cadence_snapshot(
        bus, "carol", now_epoch=later.timestamp())["threads"],
    # the wrapper stops waiting on a withdrawn request: (closed, withdrawn)
    "recv_api": lambda bus, later: recv_api._terminal_state(bus, "carol", RID) != (True, True),
    "coordination_stall": lambda bus, later: coordination_stall._row_for(
        coordination_stall._thread_rows(bus, bus.valid_messages(), "carol", later), RID).state != "closed-superseded",
}


@pytest.mark.parametrize("open_work", CLOSE_READERS.values(), ids=CLOSE_READERS)
def test_the_other_readers_of_closes_do_not_count_a_withdrawn_reopened_request(tmp_path, open_work):
    bus = setup(tmp_path)
    bus.set_role("carol", "lead")
    withdrawn_story(bus, ["bob", "close", "bob", "rescind"])
    assert run(bus, "ack", "--for", "carol") == 0
    assert not open_work(bus, datetime.now(timezone.utc) + timedelta(hours=1))


def test_every_dashboard_list_that_knows_the_asker_sends_its_question():
    js = (Path(cli.__file__).parent / "web_static" / "console.js").read_text(encoding="utf-8")
    assert js.count("openThread(t.request_id, t.question_id)") == 2  # the active threads and the conversation list
    assert "openThread(t.request_id)" not in js


# --- random histories: a plain answer reaches the only agent that waits, or nobody ------------------------------------


def random_history(bus, rng):
    """Questions direct and to the group, asked again; work both ways; details and notes back; answers by id; closes
    by hand (``ack --to-request``); and requests withdrawn (``rescind``)."""
    others = ["alice", "bob", "dave"]
    steps = ["ask", "ask", "group", "work", "own review", "own task", "details", "note", "answer", "close", "withdraw"]
    refused = suppress(RescindedResponseRefused)  # the bus refuses new work under a number its sender withdrew
    for _ in range(rng.randint(1, 7)):
        seat, step = rng.choice(others), rng.choice(steps)
        mine = [m for m in bus.valid_messages() if m.recipient == "carol"]
        given = [m for m in bus.valid_messages() if m.sender == "carol" and m.kind in ("task", "review-request")]
        if step == "ask":
            with refused:
                ask(bus, seat)
        elif step == "withdraw":
            run(bus, "rescind", "--from", seat, "--to-request", RID, "-m", "withdrawn")
        elif step == "group":
            run(bus, "broadcast", "--from", seat, "--all", "--kind", "question", "--meta", f"request_id={RID}",
                "-m", "q", "--quiet")
        elif step == "work":
            with refused:
                bus.send(sender=seat, recipient="carol", kind=rng.choice(["task", "review-request"]), body="w",
                         meta={"request_id": RID})
        elif step in ("own review", "own task"):
            kind = "task" if step == "own task" else "review-request"
            with refused:
                bus.send(sender="carol", recipient=seat, kind=kind, body="w", meta={"request_id": RID})
        elif step == "close":
            run(bus, "ack", "--for", "carol", "--to-request", RID)
        elif step in ("details", "note") and given:
            work = rng.choice(given)
            typed = NEEDS_INFO if step == "details" and work.kind == "review-request" else []
            run(bus, "reply", "--from", work.recipient, "--to-id", work.id, *typed, "-m", "which?", "--quiet")
        elif step == "answer" and mine:
            run(bus, "reply", "--from", "carol", "--to-id", rng.choice(mine).id, "-m", "a", "--quiet")


@pytest.mark.parametrize("seed", range(60))
def test_random_histories_a_plain_answer_reaches_the_only_agent_that_waits_or_nobody(tmp_path, capsys, seed):
    """On the command line and on the dashboard (a copy of the same store). ``sync`` is the judge: when it shows one
    seat waiting, the answer reaches that seat, unless the rule finds a second one (then it says which)."""
    bus = setup(tmp_path / "cli")
    bus.set_role("carol", "lead")
    random_history(bus, random.Random(seed))  # noqa: S311 - reproducible test histories
    waiting = owed_peers(bus, capsys)
    history = bus.valid_messages()
    found = threads.waiting_answers(history, "carol", RID, cli._closed_rids(bus, "carol"))
    before = master_reply_anchor(history, "carol", RID)  # nobody waits: as on master, not the head's own choice
    shutil.copytree(tmp_path / "cli", tmp_path / "dash")
    code, sent, _ = plain_answer(bus, capsys)
    state, delivered, _ = dashboard_answer(Store(tmp_path / "dash"))
    for where, got in [("cli", [who for who, _ in sent]), ("dashboard", delivered)]:
        assert waiting <= set(found), (where, waiting, found)  # what sync shows waiting is never hidden from the rule
        if len(found) > 1:
            assert got == [], (where, found)
        elif found:
            assert got == list(found), (where, found)
        elif before is not None:
            assert got == [before.sender], (where, before)  # nobody waits: as on master
        if len(waiting) == 1 and got != list(waiting):
            assert got == [] and len(found) > 1, (where, f"sync shows {waiting}, the rule also finds {found}")
    assert (code == 0) == bool(sent) and (state == "applied") == bool(delivered)
    if len(found) == 1:
        assert sent == [(next(iter(found)), next(iter(found.values())).id)]
    elif not found and before is not None:
        assert sent == [(before.sender, before.id)]  # the same message as master


def test_printed_refusal_commands_are_ready_to_run(tmp_path, capsys):
    bus = setup(tmp_path)
    ask(bus, "alice")
    ask(bus, "bob")
    _, _, said = plain_answer(bus, capsys)
    commands = [line.split("   #")[0].strip() for line in said.splitlines() if "agenttalk reply --to-id" in line]
    program, *args = shlex.split(commands[0])
    assert program == "agenttalk" and run(bus, *args, "--from", "carol", "-m", "answer", "--quiet") == 0
