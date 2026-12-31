"""#1215, step 2: what agenttalk refuses directly before `reset --archive`, it still refuses directly after it.

Before this, the checks for "already completed" and "withdrawn" read only the live message folder. After a reset with
`--archive` that folder is empty, so a completed or withdrawn request was accepted again under its old number. Now the
reset first writes a small index (request number -> the names of its archived messages). A send under a number in the
index adds exactly those archived messages to the history the existing checks read, and the existing checks decide:
no more and no less than before the reset (the maintainers' rule). A file named in the index that is missing or cannot
be read refuses the send under that one number (D4). Older archives have no index and are not covered.

Each case runs the same send twice: on a copy of the store taken just before the reset, and on the store after it.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import store as store_mod
from agenttalk.store import Store

TAGS = {"work_item": "w-1215", "stage": "design"}
RID = "r-1215"
ARCHIVE_UNREADABLE = "PreparedMessageRefused: Cannot read the archived files of request r-1215 (see reset-index.json)"


def _healthy(store: Store) -> None:
    for seat in ("alpha", "beta"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})


def _team(root: Path) -> Store:
    root.mkdir(parents=True, exist_ok=True)
    store = Store(root)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    _healthy(store)
    return store


def _cli(store: Store, *argv: str) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(["--root", str(store.root), *argv])
        except SystemExit as exc:
            rc = 0 if exc.code is None else exc.code
    return int(rc or 0), err.getvalue()


def _outcome(store: Store, attempt) -> str:
    try:
        result = attempt(store)
    except Exception as exc:  # noqa: BLE001 - the outcome is compared, whatever it is
        return f"{type(exc).__name__}: {exc}"
    if isinstance(result, tuple):  # a command: its exit code and what it printed, without the store's own folder
        return f"exit {result[0]}: {result[1]}".replace(str(store.root), "<root>")
    return "accepted"


def _copy(store: Store, where: Path) -> Store:
    shutil.copytree(store.dir, where / ".agenttalk")
    return Store(where)


def _before_and_after(store: Store, tmp_path: Path, attempt, reset=None) -> tuple[str, str]:
    before = _outcome(_copy(store, tmp_path / "copy"), attempt)
    (reset or (lambda s: s.reset(archive=True)))(store)
    _healthy(store)
    return before, _outcome(store, attempt)


def _task(rid: str = RID, to: str = "alpha", **meta):
    return lambda s: s.send(sender="lead", recipient=to, kind="task", body="again", meta={"request_id": rid, **meta})


def _completed(store: Store) -> None:
    store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID, **TAGS})
    rc, err = _cli(
        store,
        "reply",
        "--from",
        "alpha",
        "--to-request",
        RID,
        "--kind",
        "task-response",
        "--meta",
        "status=done",
        "--meta",
        "verdict=done",
        "-m",
        "done",
    )
    assert rc == 0, err


def _withdrawn(store: Store, rid: str = RID) -> None:
    store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": rid})
    rc, err = _cli(store, "rescind", "--from", "lead", "--to-request", rid, "-m", "stop")
    assert rc == 0, err


def _index(store: Store) -> dict:
    return json.loads((store.dir / "reset-index.json").read_text(encoding="utf-8"))


def test_t5_a_completed_tagged_task_is_still_refused(tmp_path):
    store = _team(tmp_path / "s")
    _completed(store)
    before, after = _before_and_after(store, tmp_path, _task(**TAGS))
    assert before.startswith("TaggedReaskRefused: request r-1215 was completed"), before
    assert after == before


def test_t6_a_withdrawn_task_is_still_refused(tmp_path):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    before, after = _before_and_after(store, tmp_path, _task())
    assert before.startswith("RescindedTaskRefused: request r-1215 was rescinded by lead"), before
    assert after == before


@pytest.mark.parametrize("to, refused", [("alpha", True), ("beta", False)])
def test_t7_a_number_used_again_after_its_withdrawal_gets_the_same_answer(tmp_path, to, refused):
    """Before the reset the number went to beta after alpha's task was withdrawn: alpha is still refused, while
    another task to beta is accepted (green on the base for beta, by design: nothing more is refused)."""
    store = _team(tmp_path / "s")
    _withdrawn(store)
    _task(to="beta")(store)
    before, after = _before_and_after(store, tmp_path, _task(to=to))
    assert before.startswith("RescindedTaskRefused") is refused, before
    assert before == "accepted" or refused, before
    assert after == before


def test_an_answer_to_a_withdrawn_request_is_still_refused(tmp_path):
    store = _team(tmp_path / "s")
    _withdrawn(store)

    def answer(s):
        return s.send(
            sender="alpha",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": RID, "status": "done", "verdict": "done"},
        )

    before, after = _before_and_after(store, tmp_path, answer)
    assert before.startswith("RescindedResponseRefused"), before
    assert after == before


def test_a_failed_delivery_of_a_withdrawn_request_put_back_after_the_reset_is_still_refused(tmp_path):
    from agenttalk.wrapper import recv_api

    store = _team(tmp_path / "s")
    task = store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": RID})
    rc, err = _cli(store, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop")
    assert rc == 0, err
    record = next(r for r in recv_api.records(store, "beta") if r["id"] == task.id)
    store.dead_letter("beta", record, reason="failed", failure_class="poison", at="2026-12-27T00:00:00Z")

    def requeue(s):
        return _cli(s, "dead-letter", "requeue", "--agent", "beta", "--id", task.id)

    before, after = _before_and_after(store, tmp_path, requeue)
    assert before.startswith("exit 3: ") and "was rescinded by lead" in before, before
    assert after == before


def test_a_group_message_withdrawn_is_still_refused(tmp_path):
    store = _team(tmp_path / "s")
    rc, err = _cli(
        store, "broadcast", "--from", "lead", "--all", "--kind", "question", "--meta", f"request_id={RID}", "-m", "q"
    )
    assert rc == 0, err
    rc, err = _cli(store, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop")
    assert rc == 0, err

    def again(s):
        return _cli(
            s,
            "broadcast",
            "--from",
            "lead",
            "--all",
            "--kind",
            "question",
            "--meta",
            f"request_id={RID}",
            "-m",
            "again",
        )

    before, after = _before_and_after(store, tmp_path, again)
    assert before.startswith("exit 3: agenttalk broadcast: this batch was cancelled"), before
    assert after == before


def test_two_resets_one_after_the_other_keep_both_refusals(tmp_path):
    store = _team(tmp_path / "s")
    _completed(store)
    store.reset(archive=True)
    _healthy(store)
    _withdrawn(store, "r-second")
    first, second = _task(**TAGS), _task("r-second")
    copy = _copy(store, tmp_path / "copy")
    before = (_outcome(copy, first), _outcome(copy, second))
    store.reset(archive=True)
    _healthy(store)
    assert before[0].startswith("TaggedReaskRefused") and before[1].startswith("RescindedTaskRefused"), before
    assert (_outcome(store, first), _outcome(store, second)) == before
    assert len(_index(store)) == 2


def test_a_reset_cut_short_and_finished_at_the_next_start_keeps_the_refusal(tmp_path, monkeypatch):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    dispose = Store._reset_dispose
    monkeypatch.setattr(Store, "_reset_dispose", lambda self, **kw: [])  # the reset stops after the new session
    before, cut_short = _before_and_after(store, tmp_path, _task())
    assert before.startswith("RescindedTaskRefused"), before
    assert cut_short.startswith(ARCHIVE_UNREADABLE), cut_short
    monkeypatch.setattr(Store, "_reset_dispose", dispose)
    store.finish_stopped_reset()  # what a wrapper does when it starts
    assert _outcome(store, _task()) == before


def test_control_a_fresh_order_for_the_same_work_under_a_new_number_is_accepted(tmp_path):
    """Green on the base by design: a new number is never refused because of the archive."""
    store = _team(tmp_path / "s")
    _completed(store)
    before, after = _before_and_after(store, tmp_path, _task("r-new", **TAGS))
    assert before == after == "accepted"


@pytest.mark.parametrize("damage", ["missing", "unreadable"])
def test_t9_an_archived_file_that_is_missing_or_damaged_refuses_that_number_only(tmp_path, damage):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    session = store.load_config()["session_id"]
    store.reset(archive=True)
    _healthy(store)
    path = store.dir / "archived" / session / "messages" / f"{_index(store)[session][RID][0]}.json"  # ids only
    assert path.exists()
    path.unlink() if damage == "missing" else path.write_text("{not json", encoding="utf-8")
    refused = _outcome(store, _task())
    assert refused.startswith(ARCHIVE_UNREADABLE), refused
    assert "nothing was published" in refused, refused
    assert _outcome(store, _task("r-other")) == "accepted"


def test_t10_a_send_under_a_new_number_opens_no_archived_file(tmp_path, monkeypatch):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    store.reset(archive=True)
    _healthy(store)
    opened = []
    scan = Store._scan_messages_with_paths

    def spy(self, **kw):
        opened.extend(str(p) for p in kw.get("paths") or () if "archived" in Path(p).parts)
        return scan(self, **kw)

    monkeypatch.setattr(Store, "_scan_messages_with_paths", spy)
    assert _outcome(store, _task("r-other")) == "accepted"
    assert opened == []
    assert _outcome(store, _task()).startswith("RescindedTaskRefused")
    assert len(opened) == 2  # the task and its withdrawal, nothing else


def test_the_index_is_written_before_anything_moves(tmp_path, monkeypatch):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    seen = []
    aside = Store._reset_set_aside

    def check(self, session_id, *, keep):
        seen.append(((store.dir / "reset-index.json").exists(), len(list(store.messages_dir.glob("*.json")))))
        return aside(self, session_id, keep=keep)

    monkeypatch.setattr(Store, "_reset_set_aside", check)
    store.reset(archive=True)
    assert seen == [(True, 2)]  # the index is there while both messages are still live


def test_a_damaged_index_refuses_every_numbered_request_and_a_reset(tmp_path):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    store.reset(archive=True)
    _healthy(store)
    (store.dir / "reset-index.json").write_text("[1, 2", encoding="utf-8")
    refused = _outcome(store, _task("r-other"))
    assert refused.startswith("PreparedMessageRefused: Cannot read"), refused
    with pytest.raises(store_mod.PreparedMessageRefused):
        store.reset(archive=True)


DAMAGED = "PreparedMessageRefused: Cannot read <root>"


@pytest.mark.parametrize(
    "entry",
    [
        [],
        [1],
        ["not-an-id"],
        ["../../config"],
        None,
        "",
        5,
        {"x": 1},
        ["20261227-104414-010015-RqF", "20261227-104414-010015-RqFfx"],
        ["x" * 27],
        {"20261227-104414-010015-RqFf": 1},
    ],
    ids=[
        "empty",
        "number",
        "word",
        "path",
        "null",
        "text",
        "count",
        "object",
        "lengths-26-and-28",
        "shape",
        "object-with-an-id-key",
    ],
)
def test_p1_an_empty_or_malformed_index_entry_refuses_and_erases_no_refusal(tmp_path, entry):
    """The reviewer's case: an empty list for a withdrawn request let the task through again. Now any damage in the
    index refuses every send with a request number (the maintainers' decision 4), this number and every other."""
    store = _team(tmp_path / "s")
    _withdrawn(store)
    session = store.load_config()["session_id"]
    store.reset(archive=True)
    _healthy(store)
    index = _index(store)
    index[session][RID] = entry
    (store.dir / "reset-index.json").write_text(json.dumps(index), encoding="utf-8")
    for rid in (RID, "r-other"):
        refused = _outcome(store, _task(rid)).replace(str(store.root), "<root>")
        assert refused.startswith(DAMAGED), (rid, refused)


KINDS = ("task", "question", "review-request", "proposal", "task-response", "review-result", "proposal-response")


def test_a_damaged_index_refuses_every_send_with_a_request_number_whatever_its_kind(tmp_path):
    """The maintainers' decision 4: with a damaged index nobody can know which numbers are missing, so every send that
    carries a request number is refused, all kinds the same. A message or note without a number still goes out."""
    store = _team(tmp_path / "s")
    (store.dir / "reset-index.json").write_text("{broken", encoding="utf-8")
    for kind, rid in [(kind, RID) for kind in (*KINDS, "message", "note")] + [("message", None), ("note", None)]:
        sender, to = ("alpha", "lead") if kind.endswith(("-response", "-result")) else ("lead", "alpha")
        meta = {"request_id": rid, **({"status": "done", "verdict": "done"} if kind == "task-response" else {})}
        meta = {key: value for key, value in meta.items() if value is not None}

        def send(s, kind=kind, sender=sender, to=to, meta=meta):
            return s.send(sender=sender, recipient=to, kind=kind, body="x", meta=meta)

        got = _outcome(store, send).replace(str(store.root), "<root>")
        assert got.startswith(DAMAGED) if rid else got == "accepted", (kind, rid, got)


def test_what_a_person_sees_with_a_damaged_index(tmp_path):
    """It names the file, says how to go on, and what that costs."""
    store = _team(tmp_path / "s")
    (store.dir / "reset-index.json").write_text("{broken", encoding="utf-8")
    rc, err = _cli(
        store, "send", "--from", "lead", "--to", "alpha", "--kind", "message", "--meta", f"request_id={RID}", "-m", "x"
    )
    text = " ".join(err.replace(str(store.root), "<root>").split())
    assert rc != 0, text
    for words in (
        "reset-index.json",
        "nothing was sent or moved",
        "To go on, restore it or move it out",
        "agenttalk no longer knows the archived request numbers",
    ):
        assert words in text, (words, text)


@pytest.mark.parametrize("damage", ["ids-of-26-and-28-characters", "an-object-with-the-message-id-as-key"])
def test_p1_a_damaged_entry_without_the_withdrawn_number_refuses_the_number_and_the_next_reset(tmp_path, damage):
    """codex-rev on 9e11de58: the check added up the lengths, so two ids of 26 and 28 characters passed as two of 27.
    codex-rev on 406d3d3c: an entry that is an object, not a list, gave its keys, and a real message id as key passed.
    With the withdrawn number's entry replaced by either, a new task under the withdrawn number was accepted and the
    next reset --archive went through, from the store and from the command. Now both are damage."""
    store = _team(tmp_path / "s")
    _withdrawn(store)
    session = store.load_config()["session_id"]
    store.reset(archive=True)
    _healthy(store)
    index = _index(store)
    assert RID in index[session]
    lengths, real = ["20261227-104414-010015-RqF", "20261227-104414-010015-RqFfx"], {index[session][RID][0]: 1}
    index[session] = {"r-q": lengths if damage.startswith("ids") else real}  # the withdrawn number is missing
    (store.dir / "reset-index.json").write_text(json.dumps(index), encoding="utf-8")
    for rid in (RID, "r-other"):
        refused = _outcome(store, _task(rid)).replace(str(store.root), "<root>")
        assert refused.startswith(DAMAGED), (rid, refused)
    with pytest.raises(store_mod.PreparedMessageRefused):
        store.reset(archive=True)
    session, archived = store.load_config()["session_id"], sorted((store.dir / "archived").iterdir())
    rc, err = _cli(store, "reset", "--archive")
    assert rc == 2 and "Cannot read" in err and "reset-index.json" in err, (rc, err)
    assert store.load_config()["session_id"] == session and sorted((store.dir / "archived").iterdir()) == archived


# The maintainers' general rule 1: the index has exactly the shape `reset --archive` writes,
# {session id: {request id: [message ids, each once]}}; anything else is damage. Every other kind of value, in every
# place: the whole document, a session, a request's entry, an item in an entry.
SHAPES = {
    "document-nothing": lambda ix, s, r, i: None,
    "document-number": lambda ix, s, r, i: 5,
    "document-text": lambda ix, s, r, i: "x",
    "document-list": lambda ix, s, r, i: [ix],
    "session-name-not-a-session": lambda ix, s, r, i: {"not-a-session": ix[s]},
    "session-nothing": lambda ix, s, r, i: {s: None},
    "session-number": lambda ix, s, r, i: {s: 5},
    "session-text": lambda ix, s, r, i: {s: "x"},
    "session-list": lambda ix, s, r, i: {s: [ix[s]]},
    "session-empty-list": lambda ix, s, r, i: {s: []},
    "entry-nothing": lambda ix, s, r, i: {s: {r: None}},
    "entry-number": lambda ix, s, r, i: {s: {r: 5}},
    "entry-text": lambda ix, s, r, i: {s: {r: i}},
    "entry-nested-object": lambda ix, s, r, i: {s: {r: {i: 1}}},
    "entry-empty-list": lambda ix, s, r, i: {s: {r: []}},
    "entry-empty-object": lambda ix, s, r, i: {s: {r: {}}},
    "item-nothing": lambda ix, s, r, i: {s: {r: [None]}},
    "item-number": lambda ix, s, r, i: {s: {r: [5]}},
    "item-text": lambda ix, s, r, i: {s: {r: ["x"]}},
    "item-empty-text": lambda ix, s, r, i: {s: {r: [""]}},
    "item-list": lambda ix, s, r, i: {s: {r: [[i]]}},
    "item-nested-object": lambda ix, s, r, i: {s: {r: [{i: 1}]}},
    "item-empty-object": lambda ix, s, r, i: {s: {r: [{}]}},
    "same-id-twice-in-one-entry": lambda ix, s, r, i: {s: {r: [i, i]}},
    "same-id-in-two-entries": lambda ix, s, r, i: {s: {r: [i], "r-q": [i]}},
    # round 8: the keys too, sessions and request numbers, exactly as the writer makes them
    "request-number-empty": lambda ix, s, r, i: {s: {"": ix[s][r]}},
    "request-number-a-space": lambda ix, s, r, i: {s: {" ": ix[s][r]}},
    "request-number-only-blanks-and-a-line-break": lambda ix, s, r, i: {s: {" \t\n": ix[s][r]}},
    "request-number-of-another-type": lambda ix, s, r, i: {s: {5: ix[s][r]}},
    "session-empty": lambda ix, s, r, i: {"": ix[s]},
    "session-of-another-type": lambda ix, s, r, i: {5: ix[s]},
    "session-with-a-space-after": lambda ix, s, r, i: {s + " ": ix[s]},
    "session-with-a-line-break-after": lambda ix, s, r, i: {s + "\n": ix[s]},
    "session-in-small-letters": lambda ix, s, r, i: {s.lower(): ix[s]},
    "session-without-the-z": lambda ix, s, r, i: {s[:-1]: ix[s]},
    "session-with-a-five-letter-suffix": lambda ix, s, r, i: {s[:15] + "-abcdeZ": ix[s]},
}


@pytest.mark.parametrize("shape", SHAPES)
def test_the_index_has_exactly_the_shape_agenttalk_writes_and_anything_else_is_damage(tmp_path, shape):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    session = store.load_config()["session_id"]
    store.reset(archive=True)
    _healthy(store)
    index = _index(store)
    damaged = SHAPES[shape](index, session, RID, index[session][RID][0])
    assert not store_mod._reset_index_shape(damaged)  # the rule itself, also for keys a JSON file cannot hold
    if json.loads(json.dumps(damaged)) != damaged:
        return  # a key of another type turns into text in the file; the cases with text keys cover that
    (store.dir / "reset-index.json").write_text(json.dumps(damaged), encoding="utf-8")
    for rid in (RID, "r-new"):
        refused = _outcome(store, _task(rid)).replace(str(store.root), "<root>")
        assert refused.startswith(DAMAGED), (rid, refused)
    with pytest.raises(store_mod.PreparedMessageRefused):
        store.reset(archive=True)


def test_the_index_as_agenttalk_writes_it_passes_the_shape_check(tmp_path):
    """The control for the table above: two archive resets, a withdrawn number and a session without any number. A
    request number of blanks only, which no command makes, is not written into the index, so the index stays whole."""
    store = _team(tmp_path / "s")
    _withdrawn(store)
    store.send(sender="lead", recipient="alpha", kind="note", body="blank number", meta={"request_id": " "})
    store.reset(archive=True)
    store.reset(archive=True)
    _healthy(store)
    assert any(not rids for rids in _index(store).values()) and any(_index(store).values())
    assert _outcome(store, _task(RID)) != "accepted" and _outcome(store, _task("r-new")) == "accepted"


def test_way_2_a_plain_reset_keeps_the_refusals_too(tmp_path):
    """Round 9: a plain reset now keeps the old session as --archive does, so it keeps what agenttalk refused."""
    store = _team(tmp_path / "s")
    _withdrawn(store)
    store.reset()
    _healthy(store)
    assert _outcome(store, _task(RID)) != "accepted" and _outcome(store, _task("r-new")) == "accepted"


# Round 11, the maintainers' P1 and P2: a reset that is refused before anything is kept leaves the list of archived
# requests exactly as it was, so nothing it names is missing later.
INDEX = "reset-index.json"


def _refused_reset(store: Store, monkeypatch, *, undo_refused: bool = False) -> store_mod.ResetRefused:
    """The system refuses to move state/ (a file in it held open on Windows): messages/ was moved already and is put
    back, unless ``undo_refused``."""
    real = store_mod.os.rename

    def rename(source, target, *args, **kwargs):
        refused = Path(source).name == "state" or (undo_refused and Path(target).name == "messages")
        if refused:
            raise PermissionError(13, "refused [by the test]", str(source))
        return real(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store_mod.os, "rename", rename)
        with pytest.raises(store_mod.ResetRefused) as refused:
            store.reset()
    return refused.value


def _without_session_number(store: Store) -> None:
    cfg = store.load_config()
    cfg.pop("session_id")
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")


THEN = {
    "init-force-gives-a-new-session-number": lambda s: _cli(s, "init", "--agents", "lead,alpha,beta", "--force"),
    "no-session-number-in-the-settings": _without_session_number,
}


@pytest.mark.parametrize("then", THEN)
def test_p1_a_refused_reset_leaves_the_list_of_archived_requests_as_it_was(tmp_path, monkeypatch, then):
    """The maintainers' path: a task is open, the reset is refused and puts everything back, the session gets a new
    number (or has none), and the answer to the task must still go through."""
    store = _team(tmp_path / "s")
    store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "t-1"})
    assert not _refused_reset(store, monkeypatch).left
    THEN[then](store)
    _healthy(store)
    argv = ["reply", "--from", "beta", "--to-request", "t-1", "--kind", "task-response", "-m", "done"]
    rc, err = _cli(store, *argv, "--meta", "status=done", "--meta", "verdict=done")
    assert rc == 0, err
    assert not (store.dir / INDEX).exists()  # as before the reset: there was no list


def test_p1_an_older_list_is_put_back_byte_for_byte(tmp_path, monkeypatch):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    store.reset(archive=True)
    _healthy(store)
    before = (store.dir / INDEX).read_bytes()
    store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "t-1"})
    _refused_reset(store, monkeypatch)
    assert (store.dir / INDEX).read_bytes() == before


def test_p1_when_a_folder_cannot_be_put_back_the_entry_stays(tmp_path, monkeypatch):
    """messages/ still lies aside, so the next start of an agent archives it: the list must keep naming its files."""
    store = _team(tmp_path / "s")
    store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "t-1"})
    session = store.load_config()["session_id"]
    assert _refused_reset(store, monkeypatch, undo_refused=True).left
    assert "t-1" in _index(store)[session]


def test_p2_a_file_named_archived_stops_the_reset_before_anything_changes(tmp_path):
    store = _team(tmp_path / "s")
    store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "t-1"})
    (store.dir / "archived").write_text("not a folder", encoding="utf-8")
    session, files = store.load_config()["session_id"], sorted(p.name for p in store.messages_dir.iterdir())
    with pytest.raises(OSError):
        store.reset()
    assert store.load_config()["session_id"] == session
    assert sorted(p.name for p in store.messages_dir.iterdir()) == files
    assert not list(store.dir.glob("*.reset-*")) and not (store.dir / INDEX).exists()


# Round 13, codex-rev on 995edc46: the copy of the list taken before a reset is taken as bytes.
@pytest.mark.parametrize("argv", [["reset"], ["reset", "--archive"]], ids=["plain", "archive"])
def test_p2_a_list_that_is_not_utf8_gets_the_damaged_list_message(tmp_path, argv):
    """The copy read the list as text, so a list that is not UTF-8 stopped the reset with a bare codec error. Now the
    damaged-list message comes first again: it names the file and says how to go on."""
    store = _team(tmp_path / "s")
    (store.dir / INDEX).write_bytes(b'{"\xff": {}}')
    session = store.load_config()["session_id"]
    rc, err = _cli(store, *argv)
    text = " ".join(err.split())
    assert rc == 2, text
    for words in ("Cannot read", INDEX, "To go on, restore it or move it out"):
        assert words in text, (words, text)
    assert store.load_config()["session_id"] == session and (store.dir / INDEX).read_bytes() == b'{"\xff": {}}'


def test_p3_a_list_with_windows_line_ends_is_put_back_byte_for_byte(tmp_path, monkeypatch):
    store = _team(tmp_path / "s")
    _withdrawn(store)
    store.reset(archive=True)
    _healthy(store)
    before = json.dumps(_index(store), indent=1).replace("\n", "\r\n").encode("utf-8")
    (store.dir / INDEX).write_bytes(before)
    store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "t-1"})
    _refused_reset(store, monkeypatch)
    assert (store.dir / INDEX).read_bytes() == before
