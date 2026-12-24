"""Check every received request against its own sender's withdrawals."""

import itertools
import json

import pytest

from agenttalk import cli
from agenttalk.store import Store


RID = "q-1145"


def make_bus(path):
    bus = Store(path)
    bus.init(["alice", "bob", "carol", "dave"])
    return bus


def run(bus, *args):
    return cli.main(["--root", str(bus.root), *args])


def send(bus, sender, recipient, kind):
    return bus.send(sender=sender, recipient=recipient, kind=kind, body="request", meta={"request_id": RID})


def check(bus, capsys, *flags):
    capsys.readouterr()
    code = run(bus, "check", "--for", "carol", "--to-request", RID, "--json", *flags)
    return code, json.loads(capsys.readouterr().out)


def test_unreceived_request_stays_unknown_after_withdrawal(tmp_path, capsys):
    bus = make_bus(tmp_path)
    send(bus, "alice", "dave", "question")
    for withdrawn in (False, True):
        if withdrawn:
            assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
        for flags in ((), ("--epoch",), ("--gates",), ("--epoch", "--gates")):
            code, result = check(bus, capsys, *flags)
            assert (code, result["state"]) == (4, "unknown"), (withdrawn, flags)


@pytest.mark.parametrize("kind", ["direct", "review"])
def test_withdrawn_received_request_stops_before_and_after_ack(tmp_path, capsys, kind):
    bus = make_bus(tmp_path)
    if kind == "direct":
        send(bus, "alice", "dave", "question")
        send(bus, "alice", "carol", "question")
        send(bus, "bob", "carol", "question")
    else:
        send(bus, "alice", "carol", "review-request")
        assert (
            run(
                bus,
                "broadcast",
                "--from",
                "bob",
                "--all",
                "--kind",
                "question",
                "--meta",
                f"request_id={RID}",
                "-m",
                "question",
                "--quiet",
            )
            == 0
        )
    assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
    for acked in (False, True):
        if acked:
            assert run(bus, "ack", "--for", "carol", "--to-request", RID) == 0
        for flags in ((), ("--epoch",), ("--gates",), ("--epoch", "--gates")):
            code, result = check(bus, capsys, *flags)
            assert (code, result["state"]) == (3, "superseded")
            assert result["rescind"]["by"] == "alice"


def test_withdrawal_matrix_uses_received_request_oracle(tmp_path, capsys):
    """Carol may also have sent a question under the id and withdrawn it, before or after Alice's request: only the
    requests that Carol received decide. Or Carol gave Dave a task, Dave asked back and Carol withdrew the task: a
    question asked back is not a request that Carol received (#1145, case A). The sent role takes turns, so each kind
    meets all of them; when Alice sends Carol nothing, Carol always sent something."""
    kinds = ("direct", "group", "task", "review-request", "proposal", "nothing")
    for n, (kind, two, first, earlier, withdrawn) in enumerate(
        itertools.product(kinds, (False, True), (False, True), (False, True), (False, True))
    ):
        sent = (None, "before", "after", "asked back")[n % 4] or ("asked back" if kind == "nothing" else None)
        case = tmp_path / str(n)
        case.mkdir()
        bus = make_bus(case)
        opener_kind = "question" if kind in ("direct", "group", "nothing") else kind
        if sent == "before":
            send(bus, "carol", "dave", "question")
            send(bus, "carol", "dave", "rescind")
        if earlier:
            send(bus, "alice", "dave", opener_kind)
        if kind == "group":
            assert (
                run(
                    bus,
                    "broadcast",
                    "--from",
                    "alice",
                    "--all",
                    "--kind",
                    "question",
                    "--meta",
                    f"request_id={RID}",
                    "-m",
                    "question",
                    "--quiet",
                )
                == 0
            )
        elif kind != "nothing":
            send(bus, "alice", "carol", opener_kind)

        for action in ("withdraw", "other") if first else ("other", "withdraw"):
            if action == "other" and two:
                send(bus, "bob", "carol", "question")
            elif action == "withdraw" and withdrawn and kind != "nothing":
                send(bus, "alice", "carol", "rescind")
        if sent == "after":
            send(bus, "carol", "dave", "question")
            send(bus, "carol", "dave", "rescind")
        if sent == "asked back":
            send(bus, "carol", "dave", "task")
            send(bus, "dave", "carol", "question")
            send(bus, "carol", "dave", "rescind")
        messages = bus.valid_messages()
        # The specification's oracle uses only sender, recipient and ordering,
        # not derived rows or the code that implements check.
        openers = ("question", "task", "review-request", "proposal")
        carols_requests = [m for m in messages if m.sender == "carol" and m.kind in openers]
        requests = [
            m
            for m in messages
            if m.recipient == "carol"
            and m.kind in openers
            and not (m.kind == "question" and any(o.recipient == m.sender and o.id < m.id for o in carols_requests))
        ]
        # without a received request Carol's own withdrawal decides
        decides = requests or carols_requests
        expected = any(r.sender == w.sender and w.kind == "rescind" and w.id > r.id for r in decides for w in messages)
        code, result = check(bus, capsys)
        assert (code, result["state"]) == ((3, "superseded") if expected else (0, "current")), (
            kind,
            two,
            first,
            earlier,
            withdrawn,
            sent,
        )


@pytest.mark.parametrize("kind", ["task", "review-request", "proposal", "question"])
def test_a_question_asked_back_does_not_keep_the_seats_own_withdrawn_request_valid(tmp_path, capsys, kind):
    """Carol gives Alice work, Alice asks back under the same id, Carol withdraws the work (#1145, case A)."""
    bus = make_bus(tmp_path)
    send(bus, "carol", "alice", kind)
    send(bus, "alice", "carol", "question")
    assert run(bus, "rescind", "--from", "carol", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
    for flags in ((), ("--epoch",), ("--gates",), ("--epoch", "--gates")):
        code, result = check(bus, capsys, *flags)
        assert (code, result["state"]) == (3, "superseded"), flags
        assert result["rescind"]["by"] == "carol"


@pytest.mark.parametrize("withdrawn", [False, True])
def test_a_seat_that_only_sent_keeps_the_answer_for_its_own_request(tmp_path, capsys, withdrawn):
    bus = make_bus(tmp_path)
    send(bus, "carol", "dave", "question")
    if withdrawn:
        send(bus, "carol", "dave", "rescind")
    code, result = check(bus, capsys)
    assert (code, result["state"]) == ((3, "superseded") if withdrawn else (0, "current"))


def test_answered_question_is_not_named_open_after_two_answers(tmp_path, capsys):
    bus = make_bus(tmp_path)
    send(bus, "alice", "carol", "question")
    bob = send(bus, "bob", "carol", "question")
    assert run(bus, "reply", "--from", "carol", "--to-id", bob.id, "-m", "answer", "--quiet") == 0
    bob = send(bus, "bob", "carol", "question")
    assert run(bus, "reply", "--from", "carol", "--to-id", bob.id, "-m", "answer", "--quiet") == 0
    assert run(bus, "rescind", "--from", "alice", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
    code, result = check(bus, capsys)
    assert code == 3
    assert "bob" not in result.get("superseded_reason", "")


def test_received_request_without_withdrawal_is_current(tmp_path, capsys):
    bus = make_bus(tmp_path)
    send(bus, "alice", "carol", "review-request")
    send(bus, "bob", "carol", "question")
    code, result = check(bus, capsys, "--epoch", "--gates")
    assert (code, result["state"]) == (0, "current")
