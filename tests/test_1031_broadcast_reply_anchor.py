"""Broadcast answers reach the broadcaster even after a member's side note."""

import json
from dataclasses import replace

import pytest

from agenttalk import cli, intents, threads
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "alice", "bob"])
    store.set_role("lead", "lead")
    return store


def run(bus, *args):
    return cli.main(["--root", str(bus.root), *args])


def broadcast(bus, *, kind="question", extra=()):
    assert (
        run(
            bus,
            "broadcast",
            "--from",
            "lead",
            "--all",
            "--kind",
            kind,
            "--meta",
            "request_id=b-1031",
            *extra,
            "-m",
            "Question?",
            "--quiet",
        )
        == 0
    )
    return [m for m in bus.valid_messages() if m.meta.get("broadcast_id") == "b-1031"]


def send(bus, sender, recipient, kind="message", rid="b-1031", **meta):
    return bus.send(sender=sender, recipient=recipient, kind=kind, body="note", meta={"request_id": rid, **meta})


def counts(bus, capsys):
    capsys.readouterr()
    assert run(bus, "threads", "--for", "lead", "--all", "--json") == 0
    rows = json.loads(capsys.readouterr().out)["threads"]
    row = next(row for row in rows if row["request_id"] == "b-1031")
    return set(row["responded"]), set(row["pending"])


@pytest.mark.parametrize("position", [0, 1])
@pytest.mark.parametrize("followup", [False, True])
def test_broadcast_answer_reaches_broadcaster_and_is_counted(bus, capsys, position, followup):
    copies = broadcast(bus)
    own, other = copies[position], copies[1 - position]
    target = send(bus, "lead", own.recipient) if followup else own
    send(bus, other.recipient, own.recipient)
    assert counts(bus, capsys) == (set(), {own.recipient, other.recipient})
    assert run(bus, "reply", "--from", own.recipient, "--to-request", "b-1031", "-m", "Answer", "--quiet") == 0
    answer = bus.valid_messages()[-1]
    assert answer.recipient == "lead"
    assert answer.meta["in_reply_to"] == target.id
    assert answer.meta["request_id"] == "b-1031"
    assert counts(bus, capsys) == ({own.recipient}, {other.recipient})


@pytest.mark.parametrize("position", [0, 1])
def test_planned_reply_reaches_broadcaster(bus, position):
    copies = broadcast(bus)
    own, other = copies[position], copies[1 - position]
    send(bus, other.recipient, own.recipient)
    record = bus.write_intent("reply", {"to_request": "b-1031", "body": "answer"})
    assert [item["recipient"] for item in intents.build_plan(bus, own.recipient, record)["deliveries"]] == ["lead"]


@pytest.mark.parametrize("position", [0, 1])
def test_explicit_side_note_reply_does_not_count(bus, capsys, position):
    copies = broadcast(bus)
    own, other = copies[position], copies[1 - position]
    note = send(bus, other.recipient, own.recipient)
    assert counts(bus, capsys) == (set(), {own.recipient, other.recipient})
    assert run(bus, "reply", "--from", own.recipient, "--to-id", note.id, "-m", "answer", "--quiet") == 0
    answer = bus.valid_messages()[-1]
    assert answer.recipient == other.recipient and answer.meta["in_reply_to"] == note.id
    assert answer.meta["request_id"] == "b-1031"
    assert counts(bus, capsys) == (set(), {own.recipient, other.recipient})


@pytest.mark.parametrize("guard", ["rescinded", "replaced"])
def test_closed_broadcast_keeps_latest_side_note(bus, guard):
    if guard == "replaced":
        for member in ("alice", "bob"):
            bus.write_health(member, {"state": "running", "agenttalk_version": "0.88.0"})
    copies = (
        broadcast(bus, kind="task", extra=("--meta", "work_item=item", "--meta", "stage=build"))
        if guard == "replaced"
        else broadcast(bus)
    )
    own, other = copies[0], copies[1]
    if guard == "rescinded":
        send(bus, "lead", own.recipient, "rescind")
    else:
        assert (
            run(
                bus,
                "task",
                "--from",
                "lead",
                "--to",
                other.recipient,
                "--work-item",
                "item",
                "--stage",
                "build",
                "--supersedes",
                "b-1031",
                "--meta",
                "request_id=new",
                "-m",
                "replacement",
                "--quiet",
            )
            == 0
        )
    note = send(bus, other.recipient, own.recipient)
    assert threads.reply_anchor(bus.valid_messages(), own.recipient, "b-1031").id == note.id


def test_broadcaster_and_no_broadcaster_message_keep_fallback(bus):
    copies = broadcast(bus)
    note = send(bus, copies[0].recipient, "lead")
    assert threads.reply_anchor(bus.valid_messages(), "lead", "b-1031").id == note.id
    no_copy = [m for m in bus.valid_messages() if m.recipient != copies[1].recipient]
    side = replace(note, recipient=copies[1].recipient)
    assert threads.reply_anchor(no_copy + [side], copies[1].recipient, "b-1031").id == side.id


def test_broadcast_marker_on_ordinary_followup_does_not_change_anchor(bus):
    opener = send(bus, "lead", "alice", "task", "ordinary")
    send(bus, "lead", "alice", "message", "ordinary")
    send(bus, "bob", "alice", "message", "ordinary", broadcast_id="bc-side")
    assert threads.reply_anchor(bus.valid_messages(), "alice", "ordinary").id == opener.id


def test_rescinded_broadcast_question_answer_exit_code(bus):
    copies = broadcast(bus)
    own, other = copies[0], copies[1]
    send(bus, "lead", own.recipient, "rescind")
    send(bus, other.recipient, own.recipient)
    assert (
        run(
            bus,
            "reply",
            "--from",
            own.recipient,
            "--to-request",
            "b-1031",
            "--kind",
            "task-response",
            "--meta",
            "status=done",
            "-m",
            "answer",
            "--quiet",
        )
        == 0
    )


def test_rescinded_task_and_missing_recipient_exit_codes(bus):
    send(bus, "lead", "alice", "task", "task-1031")
    send(bus, "lead", "alice", "rescind", "task-1031")
    assert (
        run(
            bus,
            "reply",
            "--from",
            "alice",
            "--to-request",
            "task-1031",
            "--kind",
            "task-response",
            "--meta",
            "status=done",
            "-m",
            "answer",
            "--quiet",
        )
        == 3
    )
    assert run(bus, "reply", "--from", "bob", "--to-request", "task-1031", "-m", "answer", "--quiet") == 2
