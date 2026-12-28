"""#1215, step 1: a reset first lists the open work it would take out of every list, and stops.

Before this, `agenttalk reset` (with or without `--archive`) moved or deleted everything at once: open requests and
unread messages silently dropped out of every list. Now the reset reads that work first, before any lock. When there is
any, it moves nothing, exits 2 and prints the whole command to go on; that command carries a short mark of the list
just shown, so nobody confirms a list they have not seen. When the list has changed since, the command stops again
and shows the new list (the maintainers' decisions D1 and D2).
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest

from agenttalk import checkpoint, cli, reply_transport
from agenttalk import lanes as lane_mod
from agenttalk.store import Store

GO_ON = re.compile(r"agenttalk --root \S+ reset(?P<archive> --archive)? --seen-list (?P<mark>[0-9a-f]{12})")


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


@pytest.mark.parametrize("archive", [["--archive"], []], ids=["archive", "plain"])
def test_p1_a_send_that_lands_after_the_list_was_read_stops_the_reset(tmp_path, capsys, monkeypatch, archive):
    """The reviewer's race: the list is read and empty, then a question arrives before the reset takes its locks."""
    store = _team(tmp_path)
    read, sent = cli._reset_open_work, []

    def then_a_send(s):
        found = read(s)
        if not sent:  # once, right after the list was read
            meta = {"request_id": "r-late"}
            sent.append(s.send(sender="lead", recipient="alpha", kind="question", body="?", meta=meta))
        return found

    monkeypatch.setattr(cli, "_reset_open_work", then_a_send)
    session = store.load_config()["session_id"]
    rc, out, err = _run(capsys, store, "reset", *archive)
    assert rc == 2, (out, err)
    assert "request r-late: alpha owes the answer" in err, err
    assert f"{sent[0].id}.json" in _files(store)
    assert store.load_config()["session_id"] == session
    assert not (store.dir / "archived").exists()


def test_under_the_lock_the_reset_reads_no_message_again(tmp_path, capsys, monkeypatch):
    """The maintainers' decision 2: the reset reads the messages before the lock; under it, only the file names and
    the few files behind the list (round 8)."""
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="note", body="fyi", meta={"request_id": "r-done"})
    _read_all(store)
    reads, locked = [], []
    scan, reset_locked = Store._scan_messages_with_paths, Store._reset_locked

    def counted_scan(self, **kw):
        reads.append(bool(locked))
        return scan(self, **kw)

    def under_the_lock(self, **kw):
        locked.append(True)
        try:
            return reset_locked(self, **kw)
        finally:
            locked.clear()

    monkeypatch.setattr(Store, "_scan_messages_with_paths", counted_scan)
    monkeypatch.setattr(Store, "_reset_locked", under_the_lock)
    rc, out, err = _run(capsys, store, "reset", "--archive")
    assert rc == 0, (out, err)
    assert True not in reads and False in reads, reads  # read before the lock, never under it
    (index,) = json.loads((store.dir / "reset-index.json").read_text(encoding="utf-8")).values()
    assert "r-done" in index  # written from the messages read before the lock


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


WHEN = "2026-12-27T10:00:00Z"


def _activate(store: Store, key: str, assignee: str = "alpha", instance: str = "1" * 32) -> None:
    data = lane_mod.load_lanes(store)
    data["lanes"][key] = {  # a hand-built ACTIVE row
        "lane_id": key,
        "status": lane_mod.STATUS_ACTIVE,
        "assignee": assignee,
        "assigned_at": WHEN,
        "instance_id": instance,
    }
    lane_mod.save_lanes(store, data)


def _lane(key: str, assignee: str = "alpha", instance: str = "1" * 32) -> str:
    return f"lane {key} is active for {assignee}"  # the mark covers the whole record, the instance too


@pytest.mark.parametrize("archive", [["--archive"], []], ids=["archive", "plain"])
def test_an_active_lane_is_open_work_named_in_the_stop_and_covered_by_the_mark(tmp_path, capsys, archive):
    """The maintainers' rehearsal, point 1: six active lanes were warned about, then gone. Now they stop it."""
    store = _team(tmp_path)
    _activate(store, "l1")
    rc, out, err = _run(capsys, store, "reset", *archive)
    assert rc == 2, (out, err)
    assert f"  - {_lane('l1')}\n" in err and "nothing was moved" in err, err
    assert [key for key, _ in lane_mod.active_lane_items(lane_mod.load_lanes(store))] == ["l1"]
    argv, mark = _go_on(err)
    _activate(store, "l2")  # the list has changed since: the old mark no longer fits
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2 and "the list has changed since" in err and _lane("l2") in err, (out, err)
    argv, _ = _go_on(err)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 0, (out, err)
    assert "warning" not in err, err  # the old warning is gone: the list says it
    assert lane_mod.active_lane_items(lane_mod.load_lanes(store)) == []


def test_a_lane_that_becomes_active_after_the_list_was_read_stops_the_reset(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="note", body="fyi", meta={"request_id": "r-done"})
    _read_all(store)
    read, calls = cli._reset_open_work, []

    def then_a_lane_starts(s):
        found = read(s)
        if not calls:
            _activate(store, "late")  # after the list was read, before the lane lock
        calls.append(found[0])
        return found

    monkeypatch.setattr(cli, "_reset_open_work", then_a_lane_starts)
    session = store.load_config()["session_id"]
    rc, out, err = _run(capsys, store, "reset", "--archive")
    assert rc == 2, (out, err)
    assert calls == [[], [_lane("late")]], calls  # read again, and the new list names the lane
    assert _lane("late") in err, err
    assert store.load_config()["session_id"] == session and not (store.dir / "archived").exists()


def test_a_set_aside_task_with_a_later_done_answer_is_not_listed(tmp_path, capsys):
    """Point 2: finished work must not look open. A set-aside task is in the dead-letter sink, which a reset keeps, so
    the list never shows it, answered or not."""
    store = _team(tmp_path)
    for rid in ("r-done", "r-open"):
        task = store.send(sender="lead", recipient="alpha", kind="task", body="do", meta={"request_id": rid})
        store.dead_letter("alpha", {"id": task.id}, reason="poison", failure_class="poison", at="2026-12-27T00:00:00Z")
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "r-done", "status": "done", "verdict": "done"},
    )
    _read_all(store)
    assert len(store.list_dead_letters()) == 2
    lines, ids, _ = cli._reset_open_work(store)
    assert lines == [] and ids == [], (lines, ids)


@pytest.mark.parametrize("archive", [["--archive"], []], ids=["archive", "plain"])
def test_after_a_reset_that_stopped_half_way_the_list_says_so_and_what_to_do(tmp_path, capsys, monkeypatch, archive):
    """The maintainers' checklist, point 2: a reset cut short (a power cut, a closed window) after the folders moved and
    before the new session. The next reset says plainly that a reset was interrupted, and what to do, and stops."""
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="question", body="?", meta={"request_id": "r-open"})
    _, _, err = _run(capsys, store, "reset", *archive)
    argv, _ = _go_on(err)

    def power_cut(self, cfg):
        raise KeyboardInterrupt

    with monkeypatch.context() as cut:
        cut.setattr(Store, "_reset_new_session", power_cut)
        _run(capsys, store, *argv)
    aside = sorted(p.name for p in store.dir.glob("*.reset-*"))
    assert aside and all(name.startswith(("messages.", "state.", "sessions.")) for name in aside), aside
    rc, out, err = _run(capsys, store, "reset", *archive)
    assert rc == 2, (out, err)
    assert "a reset was interrupted" in err and aside[0] in err, err
    assert "start an agent with `agenttalk wrap` before you go on" in err, err
    assert sorted(p.name for p in store.dir.glob("*.reset-*")) == aside  # nothing moved
    rc, out, err = _run(capsys, store, *_go_on(err)[0])
    assert rc == 0 and not list(store.dir.glob("*.reset-*")), (out, err)


def test_one_number_with_two_different_texts_shows_both_open_messages(tmp_path):
    """The maintainers' checklist, point 3: one number sent twice with different texts. The list names the number once
    per agent, counts both messages as unread, and the mark covers both, also after they were read."""
    store = _team(tmp_path)
    first = store.send(sender="lead", recipient="alpha", kind="question", body="first text", meta={"request_id": "r-2"})
    second = store.send(
        sender="lead", recipient="alpha", kind="question", body="other text", meta={"request_id": "r-2"}
    )
    both = {f"{first.id}.json", f"{second.id}.json"}
    lines, ids, _ = cli._reset_open_work(store)
    assert lines.count("request r-2: alpha owes the answer") == 1 and "alpha has 2 unread message(s)" in lines, lines
    assert both <= {Path(i[65:]).name for i in ids}, ids  # a checksum, then the path
    _read_all(store)
    lines, ids, _ = cli._reset_open_work(store)
    assert sorted(lines) == ["request r-2: alpha owes the answer", "request r-2: lead is waiting for the answer"], lines
    assert both <= {Path(i[65:]).name for i in ids}, ids  # a checksum, then the path


@pytest.mark.parametrize(
    "again", [{"assignee": "beta", "instance": "2" * 32}, {"instance": "2" * 32}], ids=["other-seat", "same-seat"]
)
def test_a_lane_assigned_again_under_the_same_name_is_new_work_for_the_mark(tmp_path, capsys, again):
    """codex-rev on 406d3d3c: l1 active for one seat, the list confirmed, then l1 ended and assigned again. The old
    confirmation was accepted and the new lane was gone. Who has it, since when and its instance are in the list now."""
    store = _team(tmp_path)
    _activate(store, "l1")
    rc, out, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    _activate(store, "l1", **again)  # ended and assigned again under the same name
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2 and "the list has changed since" in err and _lane("l1", **again) in err, (out, err)
    assert lane_mod.load_lanes(store)["lanes"]["l1"]["instance_id"] == "2" * 32


def test_a_lane_assigned_again_after_the_list_was_read_stops_the_reset(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    _activate(store, "l1")
    rc, out, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    read, calls = cli._reset_open_work, []

    def then_assigned_again(s):
        found = read(s)
        if not calls:
            _activate(store, "l1", instance="2" * 32)  # after the list was read, before the lane lock
        calls.append(found[0])
        return found

    monkeypatch.setattr(cli, "_reset_open_work", then_assigned_again)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2, (out, err)
    assert calls == [[_lane("l1")], [_lane("l1")]], calls  # the same line, but another record: read again
    assert lane_mod.load_lanes(store)["lanes"]["l1"]["instance_id"] == "2" * 32


# The maintainers' general rule 2: the mark covers what would be lost with its content, not only its name: each file
# behind the list by a checksum, each active lane by its whole stored record. Change one thing after the other: the
# old mark is refused each time.
ROW = {
    "lane_id": "l1",
    "status": lane_mod.STATUS_ACTIVE,
    "assignee": "alpha",
    "assigned_at": WHEN,
    "instance_id": "1" * 32,
    "generation": 1,
    "domain_id": "core",
    "path_subset": ["src/core"],
    "notes": None,
}
CHANGES = [
    ("assignee", "beta"),
    ("assigned_at", "2026-12-28T10:00:00Z"),
    ("instance_id", "2" * 32),
    ("generation", 2),
    ("domain_id", "docs"),
    ("path_subset", ["src/other"]),
    ("notes", "a note"),
    ("a-field-added-later", "any value"),
]


@pytest.mark.parametrize("field, value", CHANGES, ids=[field for field, _ in CHANGES])
def test_any_field_of_an_active_lane_changes_the_mark(tmp_path, capsys, field, value):
    store = _team(tmp_path)
    lane_mod.save_lanes(store, {"schema_version": lane_mod.SCHEMA_VERSION, "lanes": {"l1": dict(ROW)}})
    _, _, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    lane_mod.save_lanes(store, {"schema_version": lane_mod.SCHEMA_VERSION, "lanes": {"l1": {**ROW, field: value}}})
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2 and "the list has changed since" in err, (out, err)
    assert lane_mod.active_lane_items(lane_mod.load_lanes(store)) == [("l1", {**ROW, field: value})]


def _open_question(store: Store) -> Path:
    message = store.send(sender="lead", recipient="alpha", kind="question", body="?", meta={"request_id": "r-open"})
    return store.messages_dir / f"{message.id}.json"


def _with_draft(store: Store) -> Path:
    draft = reply_transport.reply_draft_path(store, "beta", "20261227-000000-000000-abcd")
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("half an answer", encoding="utf-8")
    return draft


def _with_saved_state(store: Store) -> Path:
    saved = checkpoint.checkpoint_path(store, "lead")
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text('{"agent": "lead"}', encoding="utf-8")
    return saved


def _one_more_byte(path: Path) -> None:
    path.write_bytes(path.read_bytes() + b"\n")  # still the same message, draft or state, but no longer the same file


def _other_text(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "body": "another text"}), encoding="utf-8")


FILES = {
    "message-one-more-byte": (_open_question, _one_more_byte),
    "message-other-text": (_open_question, _other_text),
    "unsent-reply-draft": (_with_draft, lambda p: p.write_text("another half", encoding="utf-8")),
    "saved-conversation-state": (_with_saved_state, _one_more_byte),
}


@pytest.mark.parametrize("what", FILES)
def test_a_change_inside_a_file_behind_the_list_changes_the_mark(tmp_path, capsys, what):
    store = _team(tmp_path)
    make, change = FILES[what]
    path = make(store)
    _, _, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    change(path)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2 and "the list has changed since" in err, (out, err)
    assert path.exists()


def _active_lane(store: Store) -> Store:
    _activate(store, "l1")
    return store


def _now(thing: Path | Store) -> object:
    return thing.read_bytes() if isinstance(thing, Path) else lane_mod.load_lanes(thing)["lanes"]


LATE = {**FILES, "lane-assigned-again": (_active_lane, lambda s: _activate(s, "l1", instance="2" * 32))}


@pytest.mark.parametrize("archive", [["--archive"], []], ids=["archive", "plain"])
@pytest.mark.parametrize("what", LATE)
def test_p1_a_a_change_just_before_the_lock_is_seen_where_the_reset_commits(
    tmp_path, capsys, monkeypatch, what, archive
):
    """The reviewer's race, round 8: the person confirmed the list; then a file behind it or a lane changes after the
    list was read, before the reset takes the lock. Under the lock the reset compares the same content the mark covers:
    nothing moves or is deleted, and the list is read again."""
    store = _team(tmp_path)
    make, change = LATE[what]
    thing = make(store)
    _, _, err = _run(capsys, store, "reset", *archive)
    argv, _ = _go_on(err)
    reset, changed = Store.reset, []

    def changed_just_before_the_lock(self, **kw):
        if not changed:  # once: after the list and the lane check, before the publication lock
            change(thing)
            changed.append(_now(thing))
        return reset(self, **kw)

    monkeypatch.setattr(Store, "reset", changed_just_before_the_lock)
    session = store.load_config()["session_id"]
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2 and "the list has changed since" in err, (out, err)
    assert _now(thing) == changed[0] and store.load_config()["session_id"] == session
    assert not (store.dir / "archived").exists()


# Round 9, the maintainers' way 2: a reset deletes nothing. Plain or with --archive, it moves the old session into
# archived/<session id>/, says where, and names in one line what it moved that was not on the list the person confirmed.
NOT_LISTED = "not on the list you confirmed, kept in "


@pytest.mark.parametrize("archive", [["--archive"], []], ids=["archive", "plain"])
def test_way_2_every_reset_keeps_the_old_session_and_says_where(tmp_path, capsys, archive):
    store = _team(tmp_path)
    export = store.sessions_dir / "transcript.md"
    export.parent.mkdir(parents=True, exist_ok=True)
    export.write_text("an exported transcript", encoding="utf-8")
    before = {p: p.read_bytes() for p in (_open_question(store), _with_draft(store), _with_saved_state(store))}
    session = store.load_config()["session_id"]
    _, _, err = _run(capsys, store, "reset", *archive)
    argv, _ = _go_on(err)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 0, (out, err)
    kept = store.dir / "archived" / session
    assert {p: (kept / p.relative_to(store.dir)).read_bytes() for p in before} == before
    exported = kept / "sessions" / "transcript.md" if archive else export  # a plain reset leaves sessions/ alone
    assert exported.read_text(encoding="utf-8") == "an exported transcript"
    assert f"archived previous session to: {kept}" in out, out
    assert "takes disk space until you remove that folder" in " ".join(out.split()), out
    assert NOT_LISTED not in out, out  # all of it was on the list


def _draft_rewritten(store: Store):
    draft = _with_draft(store)
    return [draft], lambda: draft.write_text("written after the last check", encoding="utf-8")


def _draft_new(store: Store):
    _with_draft(store)
    late = reply_transport.reply_draft_path(store, "beta", "20261227-000000-000001-abcd")  # beside the listed one
    return [late], lambda: late.write_text("a draft begun after the last check", encoding="utf-8")


def _saved_state_rewritten(store: Store):
    saved = _with_saved_state(store)
    return [saved], lambda: saved.write_text('{"agent": "lead", "summary": "after the last check"}', encoding="utf-8")


LAST = {
    "draft-rewritten": _draft_rewritten,
    "draft-new": _draft_new,
    "saved-state-rewritten": _saved_state_rewritten,
}


@pytest.mark.parametrize("archive", [["--archive"], []], ids=["archive", "plain"])
@pytest.mark.parametrize("what", LAST)
def test_way_2_a_change_after_the_last_check_is_kept_and_named(tmp_path, capsys, monkeypatch, what, archive):
    """The reviewer's last window: a file changes after the check under the lock, just before the move. It is not
    lost: it lies in the archived session, and the reset names it in one line with where it lies now."""
    store = _team(tmp_path)
    paths, change = LAST[what](store)
    _, _, err = _run(capsys, store, "reset", *archive)
    argv, _ = _go_on(err)
    set_aside, changed = Store._reset_set_aside, {}

    def changed_just_before_the_move(self, *a, **kw):
        if not changed:  # once: after the last check, before anything is moved
            change()
            changed.update({p: p.read_bytes() for p in paths})
        return set_aside(self, *a, **kw)

    monkeypatch.setattr(Store, "_reset_set_aside", changed_just_before_the_move)
    session = store.load_config()["session_id"]
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 0, (out, err)
    kept = store.dir / "archived" / session
    assert {p: (kept / p.relative_to(store.dir)).read_bytes() for p in changed} == changed  # nothing is gone
    (line,) = [line for line in out.splitlines() if NOT_LISTED in line]
    for p in paths:
        assert str(kept / p.relative_to(store.dir)) in line, line


def test_a_checkpoint_save_during_the_reset_waits_and_never_lands_in_between(tmp_path, capsys, monkeypatch):
    """Round 9, the lock-order question. A seat that saves its state while the reset runs (another thread, as another
    process would) needs the acceptance lock the reset holds: it waits, gives up after its 2 s and writes nothing. The
    same save from inside the reset's own thread, as the reviewer's probe did it, is refused by the lock-order check:
    it would take that lock after the publication lock. That order is the probe's, not the command's."""
    store = _team(tmp_path)
    first = checkpoint.save_checkpoint(store, "lead", {"agent": "lead", "summary": "before the list"}).read_bytes()
    _, _, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    set_aside, outcome = Store._reset_set_aside, {}

    def save(where):
        try:
            checkpoint.save_checkpoint(store, "lead", {"agent": "lead", "summary": "during the reset"})
            outcome[where] = "saved"
        except TimeoutError as exc:
            outcome[where] = str(exc)

    def during_the_reset(self, *a, **kw):
        if not outcome:
            worker = threading.Thread(target=save, args=("another thread",))
            worker.start()
            worker.join(30)
            save("the reset's own thread")
        return set_aside(self, *a, **kw)

    monkeypatch.setattr(Store, "_reset_set_aside", during_the_reset)
    session = store.load_config()["session_id"]
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 0, (out, err)
    assert "acceptance store writer lock" in outcome["another thread"], outcome
    assert "lock order inversion" in outcome["the reset's own thread"], outcome
    assert (store.dir / "archived" / session / "checkpoints" / "lead.json").read_bytes() == first


def test_way_2_a_late_file_beside_an_older_copy_is_named_too(tmp_path, capsys, monkeypatch):
    """When archived/<session id>/state/ is there already, the reset keeps its folder under a dated name beside it;
    a late draft in there is named all the same."""
    store = _team(tmp_path)
    paths, change = _draft_new(store)
    session = store.load_config()["session_id"]
    (store.dir / "archived" / session / "state").mkdir(parents=True)
    _, _, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    set_aside = Store._reset_set_aside

    def changed_just_before_the_move(self, *a, **kw):
        change()
        return set_aside(self, *a, **kw)

    monkeypatch.setattr(Store, "_reset_set_aside", changed_just_before_the_move)
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 0, (out, err)
    (dated,) = list((store.dir / "archived" / session).glob("state.*"))
    (line,) = [line for line in out.splitlines() if NOT_LISTED in line]
    assert str(dated / paths[0].relative_to(store.state_dir)) in line, line
    assert "20261227-000000-000000-abcd.md" not in line, line  # the listed draft, unchanged, is not named


# Round 12, the maintainers' trial: agents no longer on the team still have open work. It is one line for all of them
# together, and their drafts and saved states count for the mark and for the comparison after the move.
RETIRED = "1 agent(s) no longer on the team also have open work: 2 request(s), 1 unread message(s), 1 unsent reply draft(s), 1 saved conversation state(s)"  # noqa: E501


def _retired_with_work(store: Store) -> Path:
    store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "t-1"})
    store.send(sender="beta", recipient="lead", kind="question", body="?", meta={"request_id": "q-2"})
    draft = _with_draft(store)  # beta's
    checkpoint.save_checkpoint(store, "beta", {"agent": "beta", "summary": "before the list"})
    store.retire_agent("beta")
    return draft


def _former_member_line(*, agents=1, requests=0, unread=0, drafts=0, saved=0):
    return (f"{agents} agent(s) no longer on the team also have open work: {requests} request(s), "
            f"{unread} unread message(s), {drafts} unsent reply draft(s), {saved} saved conversation state(s)")


@pytest.mark.parametrize(("item", "retired", "expected"), [
    ("unread", True, [_former_member_line(unread=1)]),
    ("unread_both", True, [_former_member_line(agents=2, unread=3)]),
    ("draft", True, [_former_member_line(drafts=1)]),
    ("saved", True, [_former_member_line(saved=1)]),
    ("owed", True, [_former_member_line(requests=1)]),
    ("nothing", True, []),
    ("unread", False, ["beta has 1 unread message(s)"]),
    ("draft", False, ["beta has 1 unsent reply draft(s)"]),
    ("saved", False, ["beta has a saved conversation state"]),
    ("owed", False, ["request r: beta owes the answer"]),
    ("waiting", False, ["request r: lead is waiting for the answer"]),
    # An unread reply necessarily also counts as an unread message.
    ("reply", False, ["request r: lead has a reply it has not read", "lead has 1 unread message(s)"]),
    ("invalid", False, ["1 message file(s) cannot be read or are not valid"]),
    ("unavailable", False, ["the message history cannot be read (read failed)"]),
])
def test_reset_warns_for_each_kind_of_work_alone(tmp_path, capsys, monkeypatch, item, retired, expected):
    store = _team(tmp_path)
    if item in ("unread", "unread_both", "nothing"):
        store.send(sender="lead", recipient="beta", kind="note", body="news")
        if item == "unread_both":
            store.send(sender="lead", recipient="beta", kind="note", body="more news")
        if item == "nothing":
            _read_all(store)
    elif item == "draft":
        _with_draft(store)
    elif item == "saved":
        checkpoint.save_checkpoint(store, "beta", {"agent": "beta", "summary": "saved"})
    elif item in ("owed", "waiting", "reply"):
        question = store.send(sender="lead", recipient="beta", kind="question", body="?", meta={"request_id": "r"})
        _read_all(store)
        if item == "reply":
            store.send(sender="beta", recipient="lead", kind="message", body="yes", meta={"request_id": "r"})
        else:
            # Only the other side of this read question should still have work.
            store.close_thread("lead" if item == "owed" else "beta", "r", seen_msg_id=question.id)
    elif item == "invalid":
        (store.messages_dir / "20261227-000000-000000-abcd.json").write_text("{", encoding="utf-8")
    elif item == "unavailable":
        def fail_read(self, **kwargs):
            raise OSError("read failed")

        monkeypatch.setattr(Store, "_validated_message_snapshot", fail_read)
    if retired:
        store.retire_agent("beta")
        store.add_agent("gamma")
        if item == "unread_both":
            store.send(sender="lead", recipient="gamma", kind="note", body="news")
        store.retire_agent("gamma")

    rc, out, err = _run(capsys, store, "reset")
    assert rc == (2 if expected else 0), (out, err)
    assert [line[4:] for line in err.splitlines() if line.startswith("  - ")] == expected, err
    assert ("nothing was moved" in err) == bool(expected), err


def test_a_retired_agents_open_work_is_one_line_for_all_of_them(tmp_path, capsys):
    store = _team(tmp_path)
    _retired_with_work(store)
    rc, out, err = _run(capsys, store, "reset")
    assert rc == 2 and RETIRED in err, (out, err)
    assert not [line for line in err.splitlines() if "beta" in line], err  # no line per retired agent


def test_a_retired_agents_draft_changed_after_the_list_changes_the_mark(tmp_path, capsys):
    store = _team(tmp_path)
    draft = _retired_with_work(store)
    _, _, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    draft.write_text("another half", encoding="utf-8")
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 2 and "the list has changed since" in err, (out, err)
    assert draft.read_text(encoding="utf-8") == "another half"


def test_a_retired_agents_draft_changed_after_the_last_check_is_named(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    draft = _retired_with_work(store)
    _, _, err = _run(capsys, store, "reset")
    argv, _ = _go_on(err)
    set_aside, changed = Store._reset_set_aside, []

    def changed_just_before_the_move(self, *a, **kw):
        if not changed:
            draft.write_text("written after the last check", encoding="utf-8")
            changed.append(True)
        return set_aside(self, *a, **kw)

    monkeypatch.setattr(Store, "_reset_set_aside", changed_just_before_the_move)
    session = store.load_config()["session_id"]
    rc, out, err = _run(capsys, store, *argv)
    assert rc == 0, (out, err)
    (line,) = [line for line in out.splitlines() if NOT_LISTED in line]
    assert str(store.dir / "archived" / session / draft.relative_to(store.dir)) in line, line
