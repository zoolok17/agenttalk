"""#1215 step 1: `compact` says what holds old messages back, how many, and what to do."""

import json

import pytest

from agenttalk import cli
from agenttalk.store import Store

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


def test_a_withdrawn_request_is_named_with_what_it_costs_and_how_many_more_hold(team, capsys):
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
    assert "Kept on purpose: nothing to do." in text
    assert "1 more request(s)" in text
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
