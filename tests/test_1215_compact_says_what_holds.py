"""#1215 step 1: `compact` says what holds old messages back, how many, and what to do."""

import json

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store
from test_1107_cancellation_compact import RID, seed

LIMITS = ("--keep-count", "0", "--keep-age-days", "0")


def compact(store, capsys, *extra):
    capsys.readouterr()
    assert cli.main(["--root", str(store.root), "compact", "--dry-run", *LIMITS, *extra]) == 0
    return capsys.readouterr().out


def held(store, capsys, *extra):
    return json.loads(compact(store, capsys, "--json", *extra))["held"]


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    return store


def read_all(store, *agents):
    last = store.valid_messages()[-1].id
    for agent in agents:
        store.advance_cursor(agent, last)


def notes(store, count):
    for number in range(count):
        store.send(sender="lead", recipient="builder", kind="note", body=str(number))


def task(store, rid, *, answered=True, withdrawn=False):
    sent = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": rid})
    if answered:
        store.send(sender="builder", recipient="lead", kind="task-response", body="done",
                   meta={"request_id": rid, "status": "done", "in_reply_to": sent.id})
    if withdrawn:
        store.send(sender="lead", recipient="builder", kind="rescind", body="", meta={"request_id": rid})


def test_an_agent_that_never_read_is_named(team, capsys):
    notes(team, 3)
    read_all(team, "lead")
    text = compact(team, capsys)
    assert "agent builder has never read anything" in text
    assert "3 message(s)" in text
    assert "Retiring an agent is permanent" in text
    [row] = held(team, capsys)
    assert (row["kind"], row["agents"], row["messages"]) == ("never_read", ["builder"], 3)


def test_a_withdrawn_request_is_named_with_what_it_costs(team, capsys):
    task(team, "first")
    task(team, "gone", answered=False, withdrawn=True)
    task(team, "gone-too", answered=False, withdrawn=True)
    notes(team, 2)
    read_all(team, "lead", "builder")
    row, tail = held(team, capsys)
    assert (row["kind"], row["request"], row["messages"]) == ("withdrawn", "gone", 5)
    assert (tail["kind"], tail["messages"]) == ("read_position", 1)
    text = compact(team, capsys)
    assert "request gone has a withdrawal" in text
    assert "compact: would archive 2 message(s)" in text


def test_an_unfinished_request_says_who_owes_it(team, capsys):
    task(team, "open", answered=False)
    notes(team, 1)
    read_all(team, "lead", "builder")
    row, tail = held(team, capsys)
    assert (row["kind"], row["request"], row["messages"]) == ("open", "open", 1)
    assert (tail["kind"], tail["messages"]) == ("read_position", 1)
    text = compact(team, capsys)
    assert "request open is not finished: builder owes the answer" in text
    assert "rescind" not in text and "withdraw" not in text


def test_two_holders_share_the_held_messages_in_order(team, capsys):
    task(team, "gone", answered=False, withdrawn=True)
    team.advance_cursor("lead", team.valid_messages()[-1].id)
    team.advance_cursor("builder", team.valid_messages()[-1].id)
    notes(team, 4)
    read_all(team, "lead")
    rows = held(team, capsys)
    assert [(r["kind"], r["messages"]) for r in rows] == [("withdrawn", 1), ("unread", 5)]
    assert sum(r["messages"] for r in rows) == 6


def test_nothing_held_says_nothing_more(team, capsys):
    task(team, "first")
    read_all(team, "lead", "builder")
    assert held(team, capsys)[0]["kind"] == "read_position"
    assert held(team, capsys, "--keep-count", "5") == []
    assert "Held back" not in compact(team, capsys, "--keep-count", "5")


def test_a_line_drawn_by_a_linked_reply_names_its_request(team, capsys):
    first = team.send(sender="builder", recipient="lead", kind="message", body="why")
    team.send(sender="lead", recipient="builder", kind="task", body="work",
              meta={"request_id": "gone", "in_reply_to": first.id})
    team.send(sender="lead", recipient="builder", kind="rescind", body="", meta={"request_id": "gone"})
    read_all(team, "lead", "builder")
    assert held(team, capsys)[0]["request"] == "gone"


def test_the_existing_fields_stay_and_a_real_run_reports_too(team, capsys):
    task(team, "first")
    task(team, "open", answered=False)
    read_all(team, "lead", "builder")
    out = json.loads(compact(team, capsys, "--json"))
    assert set(out) == {"dry_run", "keep_floor", "capped_by", "archived_count", "archived_ids", "components",
                        "reason", "files", "held"}
    assert not any(key.startswith("_") for key in out["components"])
    capsys.readouterr()
    assert cli.main(["--root", str(team.root), "compact", *LIMITS]) == 0
    text = capsys.readouterr().out
    assert "compact: archived 2 message(s)" in text and "request open is not finished" in text


# Repair round 1: the report never breaks the command, and it says nothing wrong.
def test_a_list_of_retired_agents_that_cannot_be_read_keeps_everything_and_still_reports(team, capsys, monkeypatch):
    task(team, "first")
    read_all(team, "lead", "builder")

    def unreadable(_self):
        raise OSError("busy")

    monkeypatch.setattr(Store, "retired_agents", unreadable)
    out = json.loads(compact(team, capsys, "--json"))
    assert out["archived_count"] == 0 and isinstance(out["held"], list)


@pytest.mark.parametrize("later", ["unreadable", "moved on"])
def test_the_report_uses_the_reading_positions_that_decided(team, capsys, monkeypatch, later):
    task(team, "first")
    notes(team, 2)
    read_all(team, "lead", "builder")
    move, position = Store.archive_messages_batched, Store.cursor

    def changed(self, agent):
        if later == "unreadable":
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return "99999999-999999-999999-zzzz"

    def move_then_change(*args, **kwargs):
        result = move(*args, **kwargs)
        monkeypatch.setattr(Store, "cursor", changed)
        return result

    monkeypatch.setattr(Store, "archive_messages_batched", move_then_change)
    out = json.loads(compact(team, capsys, "--json"))
    assert Store.cursor is not position
    assert [(row["kind"], row["agents"]) for row in out["held"]] == [("read_position", ["lead", "builder"])]


def test_two_limits_at_one_message_are_marked_as_the_same_messages(team, capsys):
    team.send(sender="lead", recipient="builder", kind="note", body="first")
    opener = team.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "gone"})
    team.send(sender="lead", recipient="builder", kind="rescind", body="", meta={"request_id": "gone"})
    notes(team, 2)
    for agent in ("lead", "builder"):
        team.advance_cursor(agent, opener.id)
    rows = held(team, capsys)
    assert [row["shared"] for row in rows] == [True, True]
    assert "the same messages as another line" in compact(team, capsys)


def test_every_agent_that_holds_at_one_message_is_named(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "builder", "reviewer"])
    first = store.send(sender="lead", recipient="builder", kind="note", body="first")
    notes(store, 2)
    for agent in ("lead", "builder", "reviewer"):
        store.advance_cursor(agent, first.id)
    [row] = held(store, capsys)
    assert sorted(row["agents"]) == ["builder", "lead", "reviewer"]
    text = compact(store, capsys)
    assert "lead, builder, reviewer" in text and "builder has unread messages" in text


# Repair round 2: the report says why messages stay, never whether a request must still be done.
def withdrawn_text(rid):
    return f"request {rid} has a withdrawal; its messages are kept on purpose. Later requests may hold messages too."


@pytest.mark.parametrize("broadcast", [False, True], ids=["direct", "broadcast"])
def test_a_task_after_an_effective_withdrawal_gets_no_advice(tmp_path, capsys, broadcast):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    seed(store, broadcast=broadcast)
    row = held(store, capsys)[0]
    assert (row["kind"], row["request"], row["text"]) == ("withdrawn", RID, withdrawn_text(RID))


@pytest.mark.parametrize("later", ["open task", "finished task", "question"])
def test_every_request_with_a_withdrawal_gets_the_same_text(team, capsys, later):
    team.send(sender="lead", recipient="builder", kind="rescind", body="", meta={"request_id": "again"})
    if later == "question":
        team.send(sender="lead", recipient="builder", kind="question", body="why", meta={"request_id": "again"})
    else:
        task(team, "again", answered=later == "finished task")
    read_all(team, "lead", "builder")
    row = held(team, capsys)[0]
    assert (row["kind"], row["text"]) == ("withdrawn", withdrawn_text("again"))


def test_a_batch_that_fails_does_not_report_the_numbers_of_the_one_before(team, capsys, monkeypatch):
    notes(team, 6)
    read_all(team, "lead", "builder")
    batched, below = Store.archive_messages_batched, Store.archive_messages_below
    spoiled = team.messages_dir / f"{team.valid_messages()[-2].id}.json"

    def one_at_a_time(self, floor_fn, **kwargs):
        return batched(self, floor_fn, batch_size=1, **kwargs)

    def move_then_spoil(self, *args, **kwargs):
        moved = below(self, *args, **kwargs)
        spoiled.write_text("{", encoding="utf-8")
        return moved

    monkeypatch.setattr(Store, "archive_messages_batched", one_at_a_time)
    monkeypatch.setattr(Store, "archive_messages_below", move_then_spoil)
    capsys.readouterr()
    assert cli.main(["--root", str(team.root), "compact", "--json", "--keep-count", "2", "--keep-age-days", "0"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["archived_count"], out["capped_by"], out["held"]) == (1, "fail-safe", [])


def test_a_hand_off_line_says_what_to_do_without_a_result(team, capsys):
    team.set_role("lead", "lead")
    team.send(sender="builder", recipient="lead", kind="message", body="please", meta={"waiting_on": "R"})
    notes(team, 1)
    read_all(team, "lead", "builder")
    assert "record it as unresolved" in compact(team, capsys)


@pytest.mark.parametrize("later_before_withdrawal", [False, True], ids=["after", "before"])
def test_reused_request_number_names_the_older_withdrawn_message(tmp_path, capsys, later_before_withdrawal):
    team = Store(tmp_path)
    team.init(["lead", "builder", "other"])
    old = team.send(sender="lead", recipient="builder", kind="question", body="old",
                    meta={"request_id": "reuse"})
    if not later_before_withdrawal:
        team.send(sender="lead", recipient="builder", kind="rescind", body="withdrawn", meta={"request_id": "reuse"})
    team.send(sender="other", recipient="builder", kind="question", body="live", meta={"request_id": "reuse"})
    if later_before_withdrawal:
        team.send(sender="lead", recipient="builder", kind="rescind", body="withdrawn", meta={"request_id": "reuse"})
    notes(team, 1)
    read_all(team, "lead", "builder", "other")
    row = held(team, capsys)[0]
    states = threads.derive_threads(team.valid_messages(), agent="builder", cursor=team.cursor("builder"))
    assert any(thread.request_id == "reuse" and thread.opener_sender == "other" and thread.state == "owed-inbound"
               for thread in states), [
        (thread.opener_sender, thread.state) for thread in states
    ]
    assert "kept because an older request under the same number was withdrawn" in row["text"]
    assert old.id in row["text"]
    assert row["text"] in compact(team, capsys)


def test_withdrawn_newer_opener_does_not_count_as_live_reuse(tmp_path, capsys):
    team = Store(tmp_path)
    team.init(["lead", "builder", "other", "first"])
    team.send(sender="first", recipient="builder", kind="question", body="live", meta={"request_id": "reuse"})
    team.send(sender="lead", recipient="builder", kind="question", body="old", meta={"request_id": "reuse"})
    team.send(sender="other", recipient="builder", kind="question", body="withdrawn", meta={"request_id": "reuse"})
    for sender in ("lead", "other"):
        team.send(sender=sender, recipient="builder", kind="rescind", body="withdrawn", meta={"request_id": "reuse"})
    notes(team, 1)
    read_all(team, "lead", "builder", "other", "first")
    assert held(team, capsys)[0]["text"] == withdrawn_text("reuse")
