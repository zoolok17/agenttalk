"""#1037: a task broadcast gives every delivered member its own row, and the sender one combined row.

Each member's row comes from its own copy and the ordinary task replay; the sender's row has a question broadcast's
shape (audience, responded, pending), where a member has responded only when its own task replay has ended. The
lead's result (``terminal_responses``) appears only when every delivered member has finished.
"""

import time

import pytest

from agenttalk import checkpoint, cli, coordination_stall, threads
from agenttalk.store import Store
from agenttalk.wrapper import recv_api

RID = "tb-1"


def run(root, *args):
    try:
        return cli.main(["--root", str(root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


@pytest.fixture
def team(tmp_path, capsys):
    """lead broadcasts one task to the builders alpha and beta; gamma is on the team but gets no copy."""
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta", "gamma"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.set_role(seat, "builder")
    for seat in ("alpha", "beta", "gamma"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(tmp_path, "broadcast", "--from", "lead", "--to-role", "builder", "--kind", "task",
               "--meta", f"request_id={RID}", "-m", "work", "--quiet") == 0
    capsys.readouterr()
    return store


def answer(store, seat, kind="task-response", **meta):
    return store.send(sender=seat, recipient="lead", kind=kind, body="x", meta={"request_id": RID, **meta})


def row(store, seat, cursor=""):
    rows = threads.derive_threads(store.valid_messages(), agent=seat, cursor=cursor,
                                  retired=set(store.retired_agents()))
    return next((t for t in rows if t.request_id == RID), None)


def result(store):
    return threads.terminal_responses(store.valid_messages(), "lead", retired=set(store.retired_agents())).get(RID)


def sender_view(store, cursor=""):
    t = row(store, "lead", cursor)
    return t.state, t.audience, t.responded, t.pending


def test_every_delivered_member_gets_its_own_row_and_the_sender_one_combined_row(team):
    for seat in ("alpha", "beta"):
        t = row(team, seat)
        assert (t.state, t.opener_recipient, t.peer, t.is_broadcast) == ("owed-inbound", seat, "lead", False)
    assert row(team, "lead").is_broadcast
    assert sender_view(team) == ("open-outbound", ["alpha", "beta"], [], ["alpha", "beta"])
    assert row(team, "gamma") is None


def test_check_with_epoch_and_gates_is_current_for_every_member(team, capsys):
    for seat in ("lead", "alpha", "beta"):
        assert run(team.root, "check", "--for", seat, "--to-request", RID, "--epoch", "--gates") == 0, seat
    assert run(team.root, "check", "--for", "gamma", "--to-request", RID) == 4  # no copy: unknown, as before


def test_accepted_wakes_the_sender_but_never_counts_as_responded(team):
    accepted = answer(team, "alpha", status="accepted")
    assert sender_view(team) == ("reply-waiting", ["alpha", "beta"], [], ["alpha", "beta"])
    assert sender_view(team, cursor=accepted.id) == ("open-outbound", ["alpha", "beta"], [], ["alpha", "beta"])
    assert row(team, "alpha").state == "owed-inbound"  # still owes the completion
    assert result(team) is None


def test_chatter_never_counts_and_never_wakes_the_sender(team):
    answer(team, "alpha", kind="message")
    assert sender_view(team) == ("open-outbound", ["alpha", "beta"], [], ["alpha", "beta"])
    assert row(team, "alpha").state == "owed-inbound"


@pytest.mark.parametrize("meta", [{"status": "done"}, {"status": "declined", "reason": "no"}, {"verdict": "GO"}],
                         ids=["done", "declined", "legacy-verdict-only"])
def test_a_finished_member_closes_only_its_own_row(team, meta):
    answer(team, "alpha", **meta)
    assert row(team, "alpha").state == "closed"
    assert row(team, "beta").state == "owed-inbound"  # another member's answer is not replayed on beta's row
    assert sender_view(team)[1:] == (["alpha", "beta"], ["alpha"], ["beta"])
    assert result(team) is None


def test_the_lead_result_appears_only_when_every_delivered_member_has_finished(team):
    answer(team, "alpha", status="done")
    answer(team, "gamma", status="done")  # gamma has no copy: it cannot finish the request
    assert result(team) is None and sender_view(team)[2] == ["alpha"]
    last = answer(team, "beta", status="done")
    assert result(team) == (min(team.valid_messages(), key=lambda m: m.id), last)
    assert sender_view(team, cursor=last.id) == ("closed", ["alpha", "beta"], ["alpha", "beta"], [])


def test_a_note_with_the_broadcast_id_is_not_a_copy(team, capsys):
    team.send(sender="lead", recipient="gamma", kind="message", body="fyi",
              meta={"request_id": RID, "broadcast_id": RID})
    assert row(team, "gamma") is None
    assert sender_view(team)[1] == ["alpha", "beta"]
    assert run(team.root, "check", "--for", "gamma", "--to-request", RID) == 4


@pytest.mark.parametrize("finished", [False, True], ids=["nobody-finished", "everybody-finished"])
def test_a_rescind_closes_every_row_and_gives_no_result(team, capsys, finished):
    if finished:
        answer(team, "alpha", status="done")
        answer(team, "beta", status="done")
        assert result(team) is not None
    assert run(team.root, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop", "--quiet") == 0
    assert {seat: row(team, seat).state for seat in ("lead", "alpha", "beta")} == dict.fromkeys(
        ("lead", "alpha", "beta"), "closed-superseded")
    assert result(team) is None
    assert run(team.root, "check", "--for", "beta", "--to-request", RID) == 3
    assert recv_api._terminal_state(team, "beta", RID) == (True, True)


def test_a_later_member_answer_by_request_reaches_the_sender_and_closes_only_that_member(team, capsys):
    assert run(team.root, "reply", "--from", "beta", "--to-request", RID, "--kind", "task-response",
               "--meta", "status=done", "-m", "done", "--quiet") == 0
    assert team.valid_messages()[-1].recipient == "lead"
    assert (row(team, "beta").state, row(team, "alpha").state) == ("closed", "owed-inbound")
    assert sender_view(team)[2:] == (["beta"], ["alpha"])


def test_a_later_member_cannot_answer_not_applicable(team, capsys):
    assert run(team.root, "reply", "--from", "beta", "--to-request", RID, "--na", "--quiet") == 2
    assert "--na is not valid on a task thread" in capsys.readouterr().err


def test_a_retired_member_without_an_answer_no_longer_blocks_the_result(team):
    done = answer(team, "alpha", status="done")
    team.retire_agent("beta")
    assert result(team) == (min(team.valid_messages(), key=lambda m: m.id), done)
    assert sender_view(team, cursor=done.id)[2:] == (["alpha"], [])


def test_a_member_that_finished_and_then_retired_keeps_its_answer(team):
    first = answer(team, "beta", status="done")
    last = answer(team, "alpha", status="done")
    team.retire_agent("beta")
    assert sender_view(team, cursor=last.id)[2] == ["alpha", "beta"]
    assert result(team)[1] == last and result(team)[1] != first  # the completing answer does not move


READERS = {
    "check and reply's guard": lambda s: cli._thread_row_for(s, "beta", RID),
    "forwarding gate": lambda s: s._open_thread_for("beta", RID),
    "rename drain check": lambda s: s._drain_check("beta"),
    "coordination stall": lambda s: coordination_stall._thread_rows(
        s, s.valid_messages(), "beta", threads.datetime.now(threads.timezone.utc)),
    "checkpoint": lambda s: checkpoint._collect_bus_state(s, "beta", deadline=time.monotonic() + 60),
}


@pytest.mark.parametrize("reader", READERS)
def test_every_row_reader_sees_the_later_member_row(team, reader):
    assert RID in repr(READERS[reader](team))
