"""#1215, step 1: a reset first lists the open work it would take out of every list, and stops.

Before this, `agenttalk reset` (with or without `--archive`) moved or deleted everything at once: open requests and
unread messages silently dropped out of every list. Now the reset reads that work first, before any lock. When there is
any, it moves nothing, exits 2 and prints the whole command to go on; that command carries a short mark of the list
just shown, so nobody confirms a list they have not seen. When the list has changed since, the command stops again
and shows the new list (the maintainers' decisions D1 and D2).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agenttalk import checkpoint, cli, reply_transport
from agenttalk.store import Store

GO_ON = re.compile(r"agenttalk --root \S+ reset(?P<archive> --archive)? --seen-list (?P<mark>[0-9a-f]{8})")


def _team(root: Path) -> Store:
    store = Store(root)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    return store


def _run(capsys, store: Store, *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    try:
        rc = cli.main(["--root", str(store.root), *argv])
    except SystemExit as exc:
        rc = 0 if exc.code is None else exc.code
    out = capsys.readouterr()
    return int(rc or 0), out.out, out.err


def _read_all(store: Store) -> None:
    for agent in store.load_config()["agents"]:
        mine = store.messages_for(agent)
        if mine:
            store.advance_cursor(agent, mine[-1].id)


def _files(store: Store) -> list[str]:
    return sorted(p.name for p in store.messages_dir.iterdir())


def _go_on(err: str) -> tuple[list[str], str]:
    found = GO_ON.search(err)
    assert found, err
    return found[0].split()[3:], found["mark"]


@pytest.mark.parametrize("archive", [["--archive"], []], ids=["archive", "plain"])
def test_t1_an_open_request_is_listed_and_nothing_moves(tmp_path, capsys, archive):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="question", body="?", meta={"request_id": "r-open"})
    session, before = store.load_config()["session_id"], _files(store)
    rc, out, err = _run(capsys, store, "reset", *archive)
    assert rc == 2, (out, err)
    assert "request r-open: alpha owes the answer" in err, err
    assert "request r-open: lead is waiting for the answer" in err, err
    assert "alpha has 1 unread message(s)" in err, err
    assert "nothing was moved" in err, err
    argv, _ = _go_on(err)
    assert argv[:1] == ["reset"] and ("--archive" in argv) == bool(archive), err
    assert _files(store) == before
    assert store.load_config()["session_id"] == session
    assert not (store.dir / "archived").exists()


def test_t2_the_printed_command_resets(tmp_path, capsys):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="question", body="?", meta={"request_id": "r-open"})
    session = store.load_config()["session_id"]
    _, _, err = _run(capsys, store, "reset", "--archive")
    argv, _ = _go_on(err)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 0, (out, err)
    assert _files(store) == []
    assert (store.dir / "archived" / session / "messages").is_dir()


def test_d1_a_list_that_changed_since_stops_the_command_again(tmp_path, capsys):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="question", body="?", meta={"request_id": "r-open"})
    _, _, err = _run(capsys, store, "reset", "--archive")
    argv, mark = _go_on(err)
    store.send(sender="beta", recipient="lead", kind="question", body="?", meta={"request_id": "r-later"})
    before = _files(store)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2, (out, err)
    assert "changed since" in err and "request r-later: lead owes the answer" in err, err
    _, new_mark = _go_on(err)
    assert new_mark != mark
    assert _files(store) == before


def test_t3_control_nothing_open_resets_at_once(tmp_path, capsys):
    """Green on the base by design: with nothing open the reset goes on as before."""
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="note", body="fyi")
    _read_all(store)
    rc, out, err = _run(capsys, store, "reset", "--archive")
    assert rc == 0, (out, err)
    assert _files(store) == []


def test_t4_unread_note_reply_draft_and_saved_state_are_listed(tmp_path, capsys):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="note", body="fyi")
    draft = reply_transport.reply_draft_path(store, "beta", "20261227-000000-000000-abcd")
    draft.parent.mkdir(parents=True)
    draft.write_text("half an answer", encoding="utf-8")
    saved = checkpoint.checkpoint_path(store, "lead")
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text('{"agent": "lead"}', encoding="utf-8")
    rc, out, err = _run(capsys, store, "reset")
    assert rc == 2, (out, err)
    assert "alpha has 1 unread message(s)" in err, err
    assert "beta has 1 unsent reply draft(s)" in err, err
    assert "lead has a saved conversation state" in err, err
    assert draft.exists() and saved.exists()


def test_p1_a_second_question_under_the_same_number_stops_the_old_command(tmp_path, capsys):
    """The reviewer's case: the summary line stays the same, but the mark covers the messages behind it."""
    store = _team(tmp_path)
    first = store.send(sender="lead", recipient="alpha", kind="question", body="first", meta={"request_id": "r-open"})
    store.advance_cursor("alpha", first.id)
    _, _, err = _run(capsys, store, "reset", "--archive")
    argv, mark = _go_on(err)
    second = store.send(sender="lead", recipient="alpha", kind="question", body="other", meta={"request_id": "r-open"})
    store.advance_cursor("alpha", second.id)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2, (out, err)
    assert "changed since" in err, err
    assert _go_on(err)[1] != mark
    assert {f"{first.id}.json", f"{second.id}.json"} <= set(_files(store))


def test_help_names_what_moves_and_what_stays_and_warns(capsys):
    with pytest.raises(SystemExit):
        cli.main(["reset", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    for words in (
        "unsent reply drafts",
        "saved conversation states",
        "roster",
        "dead letters",
        "open requests and unread messages drop out of every list",
        "--seen-list",
    ):
        assert words in text, (words, text)
