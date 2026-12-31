"""#1381: what agenttalk says and returns after a reset that was only partly done.

A reset that is refused puts the folders it set aside back. When one of them cannot be put back (another program holds
it), it lies aside. Going on with a new reset then finishes that reset and starts one more: the open requests are
listed under two old sessions, and a new question under one of their numbers is refused. Starting an agent first
finishes the stopped reset alone, so the list now says to do that before going on (the maintainers' second way).
"""

from __future__ import annotations

import errno
import json
import re
import sys
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import store as store_mod
from agenttalk.store import Store
from test_1215_reset_keeps_refusals import RID, _outcome, _task, _withdrawn

GO_ON = re.compile(r"agenttalk --root \S+ reset(?: --archive)? --seen-list (?P<mark>[0-9a-f]+)")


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


def _mark(err: str) -> str:
    found = GO_ON.search(err)
    assert found, err
    return found["mark"]


def _read_all(store: Store) -> None:
    for agent in store.load_config()["agents"]:
        if mine := store.messages_for(agent):
            store.advance_cursor(agent, mine[-1].id)


def _ask(store: Store, body: str = "?"):
    return store.send(sender="lead", recipient="alpha", kind="question", body=body, meta={"request_id": "r-1"})


def _answer(capsys, store: Store) -> None:
    rc, _, err = _run(capsys, store, "reply", "--from", "alpha", "--to-request", "live", "--kind", "task-response",
                      "--meta", "status=done", "-m", "done")
    assert rc == 0, err


def _assert_only_a_session_number_is_new(store: Store, before: dict) -> None:
    after = json.loads(store.config_path.read_text(encoding="utf-8"))
    store_mod.validate_session_id(after["session_id"])
    assert after == {**before, "session_id": after["session_id"]}


def _refuse(monkeypatch, refused) -> None:
    real = store_mod.os.rename

    def rename(source, target, *args, **kwargs):
        if refused(Path(source), Path(target)):
            raise PermissionError(13, "refused [by the test]", str(source))
        return real(source, target, *args, **kwargs)

    monkeypatch.setattr(store_mod.os, "rename", rename)


def test_main_after_a_reset_left_state_aside_the_list_says_to_start_an_agent_first(tmp_path, capsys, monkeypatch):
    """The issue: checkpoints/ cannot be moved, so the reset is refused, and state/ cannot be put back. The messages are
    back. The next reset names the folder that lies aside and says to start an agent before going on; done so, a new
    question under the same number goes through."""
    store = _team(tmp_path)
    _ask(store)
    (store.dir / "checkpoints").mkdir()
    session = store.load_config()["session_id"]
    mark = _mark(_run(capsys, store, "reset")[2])
    with monkeypatch.context() as patch:
        _refuse(patch, lambda source, target: source.name == "checkpoints" or target.name == "state")
        rc, _, err = _run(capsys, store, "reset", "--seen-list", mark)
    assert rc == 2 and "could not be put back" in err, err
    aside = f"state.reset-drop.{session}"
    assert sorted(p.name for p in store.dir.glob("*.reset-*")) == [aside] and store.messages_dir.is_dir()
    rc, _, err = _run(capsys, store, "reset")
    text = " ".join(err.split())
    assert rc == 2 and aside in text, text
    assert "Start the agent before you go on" in text and "refused" in text, text
    store.finish_stopped_reset()  # what an agent does when it starts
    assert not list(store.dir.glob("*.reset-*")) and store.load_config()["session_id"] != session
    rc, out, err = _run(capsys, store, "reset")  # nothing open any more: it goes through
    assert rc == 0, (out, err)
    _ask(store, "again")  # accepted: no PreparedMessageRefused


@pytest.mark.parametrize("mode", [[], ["--archive"]], ids=["plain", "archive"])
def test_exit_a_folder_that_cannot_go_into_the_archive_gives_exit_code_1(tmp_path, capsys, monkeypatch, mode):
    """codex-rev on 10c19ccf: the reset is done, but a folder set aside could not be moved into the archive. It said
    so, and ended with 0 ("everything went well"); a script would not notice. Now it ends with 1."""
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="message", body="hello")
    _read_all(store)  # nothing open: the reset goes straight on
    _refuse(monkeypatch, lambda source, target: source.name.startswith("messages.reset-"))
    rc, out, err = _run(capsys, store, "reset", *mode)
    assert rc == 1, (out, err)
    assert "only partly archived" in out and "nothing was deleted" in out, out


def test_help_the_reset_help_begins_with_stop_the_agents_first(capsys):
    with pytest.raises(SystemExit):
        cli.main(["reset", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    about = text[text.index("Stop the agents first") :]
    assert text.index("Stop the agents first") < text.index("Start a fresh session"), text
    assert about.index("Start a fresh session") < about.index("10 seconds"), text


def test_same_lines_a_second_question_under_the_same_number_is_named(tmp_path, capsys):
    """Our trial: a second question under the same number leaves every line as it was. The reset rightly stops again,
    and now says that the lines are the same and what changed behind them."""
    store = _team(tmp_path)
    _ask(store)
    _read_all(store)
    rc, _, err = _run(capsys, store, "reset")
    lines, mark = err.split("To reset anyway")[0], _mark(err)
    _ask(store, "a second question")
    _read_all(store)
    rc, _, err = _run(capsys, store, "reset", "--seen-list", mark)
    assert rc == 2 and err.split("To reset anyway")[0].split("\n")[1:] == lines.split("\n")[1:], err
    text = " ".join(err.split())
    assert "its lines look the same" in text and "a second message under a listed request number" in text, text


def test_same_lines_a_list_that_really_changed_does_not_say_its_lines_look_the_same(tmp_path, capsys):
    store = _team(tmp_path)
    _ask(store)
    mark = _mark(_run(capsys, store, "reset")[2])
    store.send(sender="lead", recipient="beta", kind="question", body="?", meta={"request_id": "r-2"})
    rc, _, err = _run(capsys, store, "reset", "--seen-list", mark)
    assert rc == 2 and "the list has changed since" in err and "look the same" not in err, err


def test_r2_a_damaged_index_stops_the_reset_before_it_finishes_a_stopped_one(tmp_path, capsys, monkeypatch):
    """The maintainers' second trial: a reset stopped half-way, then its index was damaged. The next reset finished the
    stopped one first (its folders went into the archive), then refused itself and said that nothing had moved. Now the
    damaged index stops the new reset before it finishes the stopped one, so "nothing was sent or moved" is true."""
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", kind="message", body="hello")
    _read_all(store)

    def power_cut(self, cfg):
        raise KeyboardInterrupt

    with monkeypatch.context() as cut, pytest.raises(KeyboardInterrupt):
        cut.setattr(Store, "_reset_new_session", power_cut)
        store.reset()
    session, aside = store.load_config()["session_id"], sorted(p.name for p in store.dir.glob("*.reset-*"))
    assert aside, "the reset did not stop half-way"
    (store.dir / "reset-index.json").write_text("{broken", encoding="utf-8")
    rc, _, err = _run(capsys, store, "reset", "--seen-list", _mark(_run(capsys, store, "reset")[2]))
    text = " ".join(err.split())
    assert rc == 2 and "reset-index.json" in text and "To go on, restore it or move it out" in text, text
    assert "nothing was sent or moved" in text and "a stopped reset is now finished" not in text, text
    assert sorted(p.name for p in store.dir.glob("*.reset-*")) == aside and store.load_config()["session_id"] == session
    assert not [p for p in (store.dir / "archived").rglob("*") if p.is_file()]  # nothing moved yet


def test_old_mark_a_mark_of_the_older_form_does_not_claim_that_the_list_changed(tmp_path, capsys):
    store = _team(tmp_path)
    _ask(store)
    mark = _mark(_run(capsys, store, "reset")[2])
    rc, _, err = _run(capsys, store, "reset", "--seen-list", mark[:8])  # 0.112.0 printed eight characters
    text = " ".join(err.split())
    assert rc == 2 and "older, shorter form" in text and "or the list has changed since" in text, text
    assert _mark(err) == mark and "lines look the same" not in text


@pytest.mark.parametrize("folder", ["messages", "state"], ids=["first-move", "second-move"])
@pytest.mark.parametrize("number", ["missing", "null"])
def test_no_session_number_a_refusal_that_moves_nothing_adds_only_a_session_number_to_the_settings(
        tmp_path, capsys, monkeypatch, number, folder):
    """The number that the reset made up stays in the settings. Nothing else changes, and the open work goes on."""
    store = _team(tmp_path)
    cfg = store.load_config()
    if number == "missing":
        del cfg["session_id"]
    else:
        cfg["session_id"] = None
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    _ask(store)
    store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": "live"})
    mark = _mark(_run(capsys, store, "reset")[2])
    with monkeypatch.context() as patch:
        _refuse(patch, lambda source, target: source.name == folder)
        rc, _, err = _run(capsys, store, "reset", "--seen-list", mark)
    assert rc == 2 and "nothing was changed" in err, err
    assert not list(store.dir.glob("*.reset-*")) and not (store.dir / "reset-index.json").exists()
    _assert_only_a_session_number_is_new(store, cfg)
    _ask(store, "again")
    _answer(capsys, store)


@pytest.mark.parametrize("earlier", [False, True], ids=["first-reset", "after-a-reset"])
@pytest.mark.parametrize("number", ["missing", "null", "saved"])
def test_a_list_that_cannot_be_saved_stays_as_it_was_and_the_settings_gain_at_most_a_session_number(
        tmp_path, capsys, monkeypatch, number, earlier):
    """A list that names requests which never moved makes agenttalk look for them in the archive: then a live task
    cannot be answered and a question under a listed number is refused."""
    store = _team(tmp_path)
    if earlier:  # a list of an earlier reset is there already
        store.send(sender="lead", recipient="alpha", kind="question", body="old", meta={"request_id": "r-0"})
        assert _run(capsys, store, "reset", "--seen-list", _mark(_run(capsys, store, "reset")[2]))[0] == 0
    cfg = store.load_config()
    if number == "missing":
        del cfg["session_id"]
    elif number == "null":
        cfg["session_id"] = None
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    question = _ask(store)
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": "live"})
    index = store.dir / "reset-index.json"
    before = index.read_bytes() if earlier else None
    mark = _mark(_run(capsys, store, "reset")[2])
    real = store_mod._atomic_write_text

    def write(path, *args, **kwargs):
        if Path(path) == index:
            raise PermissionError(13, "Access is denied", str(path))
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "_atomic_write_text", write)
        rc, _, err = _run(capsys, store, "reset", "--seen-list", mark)
    assert rc == 2 and index.name in err, err
    if number == "saved":
        assert json.loads(store.config_path.read_text(encoding="utf-8")) == cfg
    else:
        _assert_only_a_session_number_is_new(store, cfg)
    assert (index.read_bytes() if index.exists() else None) == before
    assert not store._reset_asides() and [m.id for m in store.valid_messages()] == [question.id, task.id]
    _ask(store, "again")  # accepted: no PreparedMessageRefused
    _answer(capsys, store)


@pytest.mark.parametrize("number", ["missing", "null", "saved"])
def test_a_list_write_that_reports_an_error_after_the_new_list_arrived_leaves_the_task_answerable(
        tmp_path, capsys, monkeypatch, number):
    store = _team(tmp_path)
    cfg = store.load_config()
    if number == "missing":
        del cfg["session_id"]
    elif number == "null":
        cfg["session_id"] = None
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": "live"})
    index = store.dir / "reset-index.json"
    mark = _mark(_run(capsys, store, "reset")[2])
    real = store_mod._atomic_write_text

    def write(path, *args, **kwargs):
        real(path, *args, **kwargs)
        if Path(path) == index:
            raise OSError(5, "the disk reports an error", str(path))

    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "_atomic_write_text", write)
        rc, _, err = _run(capsys, store, "reset", "--seen-list", mark)
    assert rc == 2 and "the disk reports an error" in err and "live" in index.read_text(encoding="utf-8"), err
    _answer(capsys, store)


@pytest.mark.parametrize("earlier", [False, True], ids=["first-reset", "after-a-reset"])
@pytest.mark.parametrize("fault", [
    "while-naming-the-held-file",
    pytest.param("while-looking-at-the-next-folder", marks=pytest.mark.skipif(
        sys.version_info >= (3, 14), reason="Path.exists hides a read error there")),
])
def test_a_read_error_after_the_first_move_keeps_the_entry_of_what_lies_aside(
        tmp_path, capsys, monkeypatch, fault, earlier):
    """messages/ is aside then and goes into the archive later. Without its entry in the list, a task that was
    withdrawn before the reset would be accepted again under its number."""
    store = _team(tmp_path)
    if earlier:
        store.reset()
    _withdrawn(store)
    expected = _outcome(store, _task())
    assert expected.startswith("RescindedTaskRefused"), expected
    mark = GO_ON.search(_run(capsys, store, "reset")[2])
    argv = ["reset", "--seen-list", mark["mark"]] if mark else ["reset"]
    broken = OSError(errno.EIO, "read error")
    real = Path.stat

    def stat(path, *args, **kwargs):
        if path == store.state_dir and list(store.dir.glob("messages.reset-*")):
            raise broken
        return real(path, *args, **kwargs)

    def held(folder):
        raise broken

    with monkeypatch.context() as patch:
        if fault == "while-naming-the-held-file":
            _refuse(patch, lambda source, target: Path(source).name == "state")
            patch.setattr(store_mod, "_held_file", held)
        else:
            patch.setattr(Path, "stat", stat)
        rc, _, err = _run(capsys, store, *argv)
    assert rc == 2 and "read error" in err, err
    (aside,) = store._reset_asides()
    assert aside[1] == "messages" and RID in store._reset_index()[aside[3]]
    store.finish_stopped_reset()  # what the start of `agenttalk wrap` does
    assert not store._reset_asides() and (store.dir / "archived" / aside[3] / "messages").is_dir()
    assert _outcome(store, _task()) == expected


@pytest.mark.parametrize("earlier", [False, True], ids=["first-reset", "after-a-reset"])
def test_a_store_that_cannot_be_listed_after_a_refusal_keeps_the_entry_of_what_lies_aside(
        tmp_path, capsys, monkeypatch, earlier):
    """The refusal already names messages/ as aside. A second look at the store must not be needed: one that fails
    would show no folder at all."""
    store = _team(tmp_path)
    if earlier:
        store.reset()
    _withdrawn(store)
    expected = _outcome(store, _task())
    mark = GO_ON.search(_run(capsys, store, "reset")[2])
    argv = ["reset", "--seen-list", mark["mark"]] if mark else ["reset"]
    refused, asides = Store._reset_refused, Store._reset_asides
    known: list[Path] = []

    def refuse(self, *args):
        error = refused(self, *args)
        known.extend(error.left)
        return error

    with monkeypatch.context() as patch:
        _refuse(patch, lambda source, target: source.name == "state" or target.name == "messages")
        patch.setattr(Store, "_reset_refused", refuse)
        patch.setattr(Store, "_reset_asides", lambda self: [] if known else asides(self))
        rc, _, err = _run(capsys, store, *argv)
    assert rc == 2 and "could not be put back" in err, err
    assert [path.name.split(".")[0] for path in known] == ["messages"] and known[0].is_dir()
    store.finish_stopped_reset()
    assert not store._reset_asides() and _outcome(store, _task()) == expected
