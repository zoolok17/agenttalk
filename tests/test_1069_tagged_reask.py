"""#1069: a re-ask of a done, work-tagged task is refused when it is sent (option A; red first, no product code).

A lead who re-asks a done, work-tagged task with the same request id is refused while its completion is live and is
told to send a new task with a fresh request id. If the task and answer have been compacted, the re-ask can pass; the
archive-aware board still warns. Untagged tasks keep today's behaviour. Old histories are not rewritten: the board and
the thread view show the same "ambiguous tagged re-ask" warning and keep every message visible.

What this file pins (the contract; the exact wording is the builder's within the key words below):

* the refusal names the reused request id and contains the key words of ``REFUSAL_WORDS`` (case-insensitive), and
  never suggests that raising ``work_round`` alone repairs a reused id (``ROUND_ONLY``);
* a refused send publishes nothing (the store holds the same messages) and the command exits 2 without a traceback;
  ``Store.send`` itself refuses (the analysis puts the check under the publication lock that send already takes), so
  no caller below the command line can bypass it;
* stripping, changing or adding tags (including ``work_round``) on the re-ask does not bypass the refusal, and an
  untagged task re-asked with tags is refused too; a broadcast that includes the finished member is refused whole;
* a missing or unreadable opener with a recorded answer fails closed (refused, nothing published);
* an old store that already holds the bad sequence (seeded below the command line) shows ``WARNING`` and
  ``RECOVERY`` on the board item and on the thread view of both seats, places the item in ``unknown``, lists both
  openers and the earlier answer as evidence, and refuses the worker's later answer with the recovery instruction.

Controls (green today, each pinned): an untagged re-ask and its later answer; a tagged broadcast to different members;
a finished member inside a tagged broadcast while another member works on; ``broadcast --resume`` of a partial tagged
fan-out after one member finished; a dead-letter requeue of a tagged copy after another member finished; rescind;
the task authority check; a valid fresh tagged round.
"""

from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from agenttalk import cli, threads
from agenttalk import store as store_mod
from agenttalk import work_board as W
from agenttalk.store import Message, Store

ITEM = "issue-1069"
RID = "tk-1069-first"
FRESH = "tk-1069-next"
GATES = "tracked outside local gates"
REFUSAL_WORDS = ("new task", "fresh request id", "same work item")
ROUND_ONLY = re.compile(r"(rais|increas|increment|bump)\w*\s+(the\s+)?`?(work_)?round", re.IGNORECASE)
WARNING = "ambiguous tagged re-ask"
RECOVERY = "fresh request id"


# ---------------------------------------------------------------- helpers


def _team(root: Path, seats=("lead", "alpha", "beta")) -> Store:
    store = Store(root)
    store.init(list(seats))
    store.set_role("lead", "lead")
    for seat in seats[1:]:
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    return store


def _cli(capsys, root: Path, *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    try:
        rc = cli.main(["--root", str(root), *argv])
    except SystemExit as exc:
        rc = 0 if exc.code is None else exc.code
    out = capsys.readouterr()
    return int(rc or 0), out.out, out.err


def _tags(stage="build", item=ITEM, **extra) -> list[str]:
    args = ["--work-item", item, "--stage", stage, "--meta", f"no_gates_reason={GATES}"]
    for key, value in extra.items():
        args += ["--meta", f"{key}={value}"]
    return args


def _task(capsys, store: Store, rid: str, to: str = "alpha", tags=None, sender="lead", body="work"):
    tags = _tags() if tags is None else tags
    return _cli(
        capsys, store.root, "task", "--from", sender, "--to", to, "--meta", f"request_id={rid}", *tags, "-m", body
    )


def _answer(capsys, store: Store, member: str, rid: str, status: str):
    extra = ["--meta", "verdict=done"] if status == "done" else []
    return _cli(
        capsys,
        store.root,
        "reply",
        "--from",
        member,
        "--to-request",
        rid,
        "--kind",
        "task-response",
        "--meta",
        f"status={status}",
        *extra,
        "-m",
        status,
    )


def _ok(result):
    rc, out, err = result
    assert rc == 0, f"exit {rc}: {err}"
    return result


def _openers(store: Store, rid: str) -> list[Message]:
    return [m for m in store.valid_messages() if m.kind == "task" and m.meta.get("request_id") == rid]


def _item(store: Store) -> dict:
    items = [i for i in W.reduce(store.valid_messages(), lead="lead")["items"] if i["work_item"] == ITEM]
    assert len(items) == 1, items
    return items[0]


def _obligations(store: Store, rid: str) -> list[dict]:
    return [o for o in _item(store)["obligations"] if o["request_id"] == rid]


def _thread(capsys, root: Path, agent: str, rid: str) -> dict:
    rc, out, err = _cli(capsys, root, "threads", "--for", agent, "--all", "--json")
    assert rc == 0, err
    rows = [r for r in json.loads(out)["threads"] if r["request_id"] == rid]
    assert len(rows) == 1, rows
    return rows[0]


def _state(store: Store, agent: str, rid: str) -> str:
    """The thread state with every message read (cursor at the newest id), so it shows who owes the move."""
    messages = store.valid_messages()
    rows = [
        t
        for t in threads.derive_threads(messages, agent=agent, cursor=max(m.id for m in messages))
        if t.request_id == rid
    ]
    assert len(rows) == 1, rows
    return rows[0].state


def _views(capsys, store: Store, rid: str) -> str:
    """One line describing what the board and both thread views say, for failure messages."""
    items = [i for i in W.reduce(store.valid_messages(), lead="lead")["items"] if i["work_item"] == ITEM]
    seats = {a: _state(store, a, rid) for a in ("lead", "alpha")}
    board = (
        "no tagged item"
        if not items
        else (
            f"column={items[0]['workflow_column']!r} reason={items[0]['reason']!r} obligations="
            f"{[(o['recipient'], o['state']) for o in items[0]['obligations'] if o['request_id'] == rid]}"
        )
    )
    return f"board: {board}; threads: {seats} (the worker's row reopened while the board has no open obligation)"


def _assert_refusal(text: str, rid: str) -> None:
    lowered = text.casefold()
    missing = [w for w in REFUSAL_WORDS if w not in lowered]
    assert not missing, f"refusal lacks {missing}: {text!r}"
    assert rid in text, f"refusal does not name the reused request id {rid}: {text!r}"
    assert not ROUND_ONLY.search(text), f"refusal implies raising the round repairs a reused id: {text!r}"
    assert "Traceback" not in text


def _done_once(capsys, store: Store, rid: str = RID, tags=None) -> Message:
    _ok(_task(capsys, store, rid, tags=tags))
    _ok(_answer(capsys, store, "alpha", rid, "done"))
    return _openers(store, rid)[0]


def _assert_reask_refused(capsys, store: Store, *, tags=None, rid: str = RID, to: str = "alpha") -> str:
    before = [m.id for m in store.valid_messages()]
    rows = {a: (_state(store, a, rid), _thread(capsys, store.root, a, rid)["last_msg_id"]) for a in ("lead", "alpha")}
    rc, out, err = _task(capsys, store, rid, to=to, tags=tags, body="again")
    after = [m.id for m in store.valid_messages()]
    assert rc == 2 and after == before, (
        f"the re-ask of done tagged request {rid} was published (exit {rc}, {len(after) - len(before)} new "
        f"message(s)); afterwards {_views(capsys, store, rid) if rc == 0 else err}"
    )
    _assert_refusal(err, rid)
    assert {
        a: (_state(store, a, rid), _thread(capsys, store.root, a, rid)["last_msg_id"]) for a in ("lead", "alpha")
    } == rows  # both views unchanged
    return err


def _seed_reask(store: Store, original: Message, body: str = "again") -> Message:
    """Write a same-id re-ask straight into the message folder, below the command line: the shape an old store
    already holds (the fixed send would refuse to publish it)."""
    seeded = Message(
        id=store_mod._new_id(),
        ts=store_mod._now_iso(),
        sender=original.sender,
        recipient=original.recipient,
        kind=original.kind,
        subject=original.subject,
        body=body,
        meta=dict(original.meta),
    )
    path = store.messages_dir / f"{seeded.id}.json"
    path.write_text(json.dumps(seeded.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    assert seeded.id in {m.id for m in store.valid_messages()}
    return seeded


# ---------------------------------------------------------------- (1) the re-ask is refused at sending


@pytest.mark.parametrize("tagged", [False, True])
def test_reask_after_done_replying_to_clarification(tmp_path, tagged):
    store = _team(tmp_path)
    meta = {"request_id": RID}
    if tagged:
        meta.update({"work_item": ITEM, "stage": "build"})
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    question = store.send(
        sender="alpha",
        recipient="lead",
        kind="question",
        body="which?",
        meta={"request_id": RID, "in_reply_to": task.id},
    )
    note = store.send(
        sender="lead",
        recipient="alpha",
        kind="note",
        body="this one",
        meta={"request_id": RID, "in_reply_to": question.id},
    )
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": note.id, "status": "done"},
    )
    assert threads.terminal_responses(store.valid_messages(), "lead")[RID] == (task, answer)
    if tagged:
        with pytest.raises(ValueError, match="fresh request id"):
            store.send(sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID})
    else:
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID})
        assert _state(store, "alpha", RID) == "owed-inbound"


@pytest.mark.parametrize("damage", ["missing", "other-request", "cycle", "wrong-pair"])
def test_unresolved_reply_ancestry_allows_untagged_reask(tmp_path, damage):
    from dataclasses import replace
    from types import SimpleNamespace
    from agenttalk import tagged_reask

    store = _team(tmp_path)
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID})
    question = store.send(
        sender="alpha",
        recipient="lead",
        kind="question",
        body="which?",
        meta={"request_id": RID, "in_reply_to": task.id},
    )
    note = store.send(
        sender="lead",
        recipient="alpha",
        kind="note",
        body="this one",
        meta={"request_id": RID, "in_reply_to": question.id},
    )
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": note.id, "status": "done"},
    )
    if damage == "missing":
        note = replace(note, meta={"request_id": RID, "in_reply_to": "absent"})
    elif damage == "other-request":
        question = replace(question, meta={"request_id": "other", "in_reply_to": task.id})
    elif damage == "cycle":
        question = replace(question, meta={"request_id": RID, "in_reply_to": note.id})
    else:
        task = replace(task, sender="other")
    history = [task, question, note, answer]
    fake = SimpleNamespace(valid_messages=lambda: history)
    tagged_reask.refuse(fake, {}, "lead", {"alpha"}, {"request_id": RID})


def test_damaged_ancestor_refuses_send_but_not_readable_untagged_reask(tmp_path):
    from agenttalk import tagged_reask

    store = _team(tmp_path)
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID})
    note = store.send(
        sender="lead", recipient="alpha", kind="note", body="detail", meta={"request_id": RID, "in_reply_to": task.id}
    )
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": note.id, "status": "done"},
    )
    (store.messages_dir / f"{note.id}.json").write_text("{broken", encoding="utf-8")
    before = sorted(p.name for p in store.messages_dir.glob("*.json"))
    with pytest.raises(store_mod.PreparedMessageRefused) as exc:
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID})
    assert f"{note.id}.json" in str(exc.value)
    assert sorted(p.name for p in store.messages_dir.glob("*.json")) == before
    history = store.valid_messages()
    assert note.id not in {message.id for message in history}
    tagged_reask.refuse(store, {}, "lead", {"alpha"}, {"request_id": RID}, history=history)


def test_task_reuses_one_locked_history_scan(tmp_path, monkeypatch):
    store = _team(tmp_path)
    scans = []
    actual = store._validated_message_snapshot

    def counted(*args, **kwargs):
        scans.append(True)
        return actual(*args, **kwargs)

    monkeypatch.setattr(store, "_validated_message_snapshot", counted)
    store.send(
        sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID, "epoch_at_send": None}
    )
    assert len(scans) == 1


def test_escaped_live_request_id_still_refuses_tagged_reask(tmp_path):
    store = _team(tmp_path)
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "status": "done"},
    )
    for message in (task, answer):
        path = store.messages_dir / f"{message.id}.json"
        path.write_text(path.read_text(encoding="utf-8").replace(RID, r"\u0074" + RID[1:]), encoding="utf-8")
    with pytest.raises(ValueError, match="fresh request id"):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)


def test_unreadable_unrelated_message_does_not_block_fresh_task(tmp_path, monkeypatch):
    store = _team(tmp_path)
    note = store.send(sender="lead", recipient="alpha", kind="note", body="unrelated")
    unreadable = store.messages_dir / f"{note.id}.json"
    actual = Path.read_text

    def read(path, *args, **kwargs):
        if path == unreadable:
            raise OSError("injected unreadable message")
        return actual(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID})
    assert task.meta["request_id"] == RID


def test_unreadable_done_answer_leaves_the_live_task_to_refuse_the_reask(tmp_path, monkeypatch):
    """An unreadable live completion is treated as absent; the task itself is live, so #1102 refuses the re-ask."""
    store = _team(tmp_path)
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "status": "done"},
    )
    unreadable = store.messages_dir / f"{answer.id}.json"
    actual = Path.read_text

    def read(path, *args, **kwargs):
        if path == unreadable:
            raise OSError("injected unreadable completion")
        return actual(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(ValueError, match="would have ambiguous work openers"):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)
    assert sorted(p.stem for p in store.messages_dir.glob("*.json")) == [task.id, answer.id]


def test_unreadable_opener_with_visible_done_still_refuses(tmp_path, monkeypatch):
    store = _team(tmp_path)
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "status": "done"},
    )
    unreadable = store.messages_dir / f"{task.id}.json"
    actual = Path.read_text

    def read(path, *args, **kwargs):
        if path == unreadable:
            raise OSError("injected unreadable opener")
        return actual(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(ValueError, match="fresh request id"):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)


def test_tagged_reask_after_done_is_refused_and_publishes_nothing(tmp_path, capsys):
    """Red today: the second tagged send succeeds; the board then reports ambiguous openers with two done
    obligations while the thread view reopens the task (the failure message shows both)."""
    store = _team(tmp_path)
    _done_once(capsys, store)
    _assert_reask_refused(capsys, store)
    assert [o["state"] for o in _obligations(store, RID)] == ["done"]
    assert not [i for i in _item(store)["issues"] if "ambiguous" in i]
    assert _state(store, "alpha", RID) == "closed"


def test_store_send_refuses_the_reask_itself(tmp_path, capsys):
    """Below the command line: Store.send raises ValueError with the same key words and publishes nothing."""
    store = _team(tmp_path)
    original = _done_once(capsys, store)
    before = [m.id for m in store.valid_messages()]
    with pytest.raises(ValueError) as caught:
        store.send(
            sender="lead",
            recipient="alpha",
            kind="task",
            body="again",
            meta={k: v for k, v in original.meta.items() if k not in ("assignee_model_vendors", "epoch_at_send")},
        )
    _assert_refusal(str(caught.value), RID)
    assert [m.id for m in store.valid_messages()] == before


def test_legacy_done_without_status_refuses_reask(tmp_path):
    store = _team(tmp_path)
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "verdict": "done"},
    )
    with pytest.raises(ValueError, match="fresh request id"):
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)


@pytest.mark.parametrize("tagged,clarification", [(False, False), (True, False), (False, True)])
def test_compacted_reply_ancestor_is_absent_at_send(tmp_path, tagged, clarification):
    from agenttalk.envelope_snapshot import SnapshotService

    store = _team(tmp_path)
    meta = {"request_id": RID}
    if tagged:
        meta.update({"work_item": ITEM, "stage": "build"})
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    anchor = task
    if clarification:
        anchor = store.send(
            sender="lead",
            recipient="alpha",
            kind="note",
            body="clarification",
            meta={"request_id": RID, "in_reply_to": task.id},
        )
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": anchor.id, "status": "done"},
    )
    store.compacted_dir.mkdir(parents=True, exist_ok=True)
    (store.messages_dir / f"{task.id}.json").replace(store.compacted_dir / f"{task.id}.json")
    reask = store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)
    assert reask.id != task.id
    if tagged:
        board = SnapshotService(store)
        assert board.refresh()
        item = next(item for item in board.board()["items"] if item["work_item"] == ITEM)
        assert WARNING in item["reason"]
        assert item["workflow_column"] == "unknown"
        assert {task.id, answer.id, reask.id} <= set(item["evidence"])


def test_compacted_done_reask_is_accepted_and_board_warns(tmp_path):
    from agenttalk.envelope_snapshot import SnapshotService

    store = _team(tmp_path)
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "status": "done", "verdict": "done"},
    )
    archived = store.archive_messages_below("z")
    assert {task.id, answer.id} <= {entry["id"] for entry in archived}
    reask = store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)
    board = SnapshotService(store)
    assert board.refresh()
    feed = board.board()
    assert feed["coverage"]["status"] == "complete"
    item = next(item for item in feed["items"] if item["work_item"] == ITEM)
    assert WARNING in item["reason"]
    assert item["workflow_column"] == "unknown"
    assert {task.id, answer.id, reask.id} <= set(item["evidence"])


@pytest.mark.parametrize("anchor", ["nowhere", "crafted-path"])
def test_an_anchor_not_in_the_compacted_folder_stays_untraceable(tmp_path, monkeypatch, anchor):
    """A well-formed id that exists nowhere, and a crafted path whose file exists outside the store, both leave the
    answer untraceable: the re-ask is refused, and no file outside the compacted folder is looked at."""
    from dataclasses import replace
    from types import SimpleNamespace

    from agenttalk import tagged_reask

    store = _team(tmp_path / "store")
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID})
    note = store.send(
        sender="lead", recipient="alpha", kind="note", body="detail", meta={"request_id": RID, "in_reply_to": task.id}
    )
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": note.id, "status": "done"},
    )
    if anchor == "nowhere":
        target = store_mod._new_id()
        assert store_mod._ID_RE.fullmatch(target)
        expected = [store.compacted_dir / f"{target}.json"]
    else:
        target = "../../../../evil"
        evil = tmp_path / "evil.json"
        evil.write_text(json.dumps(task.to_dict()), encoding="utf-8")
        assert (store.compacted_dir / f"{target}.json").resolve() == evil.resolve()
        expected = []
    note = replace(note, meta={"request_id": RID, "in_reply_to": target})
    looked = []
    actual = Path.is_file

    def is_file(path, *args, **kwargs):
        looked.append(path)
        return actual(path, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)
    fake = SimpleNamespace(valid_messages=lambda: [task, note, answer], compacted_dir=store.compacted_dir)
    with pytest.raises(tagged_reask.TaggedReaskRefused):
        tagged_reask.refuse(fake, {}, "lead", {"alpha"}, {"request_id": RID, "work_item": ITEM})
    assert looked == expected


@pytest.mark.parametrize("tagged", [False, True])
def test_an_error_checking_the_compacted_folder_fails_closed(tmp_path, monkeypatch, tagged):
    """If the compacted-folder check itself fails (for example access denied), the link counts as untraceable: the
    normal refusal, not a raw file error, and nothing is published."""
    store = _team(tmp_path)
    meta = {"request_id": RID}
    if tagged:
        meta.update({"work_item": ITEM, "stage": "build"})
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "status": "done"},
    )
    store.compacted_dir.mkdir(parents=True, exist_ok=True)
    compacted = store.compacted_dir / f"{task.id}.json"
    (store.messages_dir / f"{task.id}.json").replace(compacted)
    actual = Path.is_file

    def is_file(path, *args, **kwargs):
        if path == compacted:
            raise PermissionError("injected: access denied")
        return actual(path, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)
    before = sorted(p.name for p in store.messages_dir.glob("*.json"))
    if tagged:
        with pytest.raises(ValueError) as caught:
            store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)
        _assert_refusal(str(caught.value), RID)
        assert sorted(p.name for p in store.messages_dir.glob("*.json")) == before
    else:
        store.send(sender="lead", recipient="alpha", kind="task", body="again", meta=meta)
        assert len(list(store.messages_dir.glob("*.json"))) == len(before) + 1


def test_a_new_lead_cannot_reuse_a_done_tagged_request(tmp_path):
    store = _team(tmp_path, seats=("lead", "newlead", "alpha"))
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="alpha", kind="task", body="work", meta=meta)
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "status": "done", "verdict": "done"},
    )
    store.set_role("newlead", "lead")
    with pytest.raises(ValueError, match="fresh request id"):
        store.send(sender="newlead", recipient="alpha", kind="task", body="again", meta=meta)


def test_done_published_while_reask_waits_for_lock_is_seen(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    original = _openers(store, RID)[0]
    writer = Store(tmp_path)
    waiting = threading.Event()
    results = []
    lock = writer._message_publication_lock

    @contextmanager
    def observed_lock():
        waiting.set()
        with lock():
            yield

    monkeypatch.setattr(writer, "_message_publication_lock", observed_lock)

    def send_reask():
        try:
            writer.send(
                sender="lead",
                recipient="alpha",
                kind="task",
                body="again",
                meta={k: v for k, v in original.meta.items() if k not in ("assignee_model_vendors", "epoch_at_send")},
            )
        except ValueError as exc:
            results.append(str(exc))

    with store._message_publication_lock():
        worker = threading.Thread(target=send_reask)
        worker.start()
        assert waiting.wait(10), "sender did not reach the publication lock"
        answer = Message(
            id=store_mod._new_id(),
            ts=store_mod._now_iso(),
            sender="alpha",
            recipient="lead",
            kind="task-response",
            subject="",
            body="done",
            meta={"request_id": RID, "in_reply_to": original.id, "status": "done", "verdict": "done"},
        )
        (store.messages_dir / f"{answer.id}.json").write_text(json.dumps(answer.to_dict()), encoding="utf-8")
    worker.join(10)
    assert not worker.is_alive()
    assert len(results) == 1
    _assert_refusal(results[0], RID)
    assert len(_openers(store, RID)) == 1


# ---------------------------------------------------------------- (2) tags cannot bypass it; history fails closed


@pytest.mark.parametrize(
    "tags",
    [
        [],  # tags stripped: an untagged re-ask of a tagged request
        _tags(stage="fix"),  # another stage
        _tags(item="issue-9999"),  # another work item
        _tags(work_round="2"),  # a raised round alone does not repair a reused id
        _tags(work_cycle="2"),  # nor does a new cycle
    ],
    ids=["stripped", "other-stage", "other-item", "round-2", "cycle-2"],
)
def test_changing_the_tags_on_the_reask_does_not_bypass_it(tmp_path, capsys, tags):
    store = _team(tmp_path)
    _done_once(capsys, store)
    _assert_reask_refused(capsys, store, tags=tags)


def test_adding_tags_to_a_reask_of_an_untagged_done_task_is_refused(tmp_path, capsys):
    """Untagged to tagged: the new opener would be the request's first tagged copy beside a finished untagged one."""
    store = _team(tmp_path)
    _done_once(capsys, store, tags=[])
    _assert_reask_refused(capsys, store, tags=_tags())


def test_a_broadcast_that_includes_the_finished_member_is_refused_whole(tmp_path, capsys):
    store = _team(tmp_path)
    _done_once(capsys, store)
    before = [m.id for m in store.valid_messages()]
    rc, out, err = _cli(
        capsys,
        tmp_path,
        "broadcast",
        "--from",
        "lead",
        "--all",
        "--kind",
        "task",
        "--meta",
        f"request_id={RID}",
        "--meta",
        f"work_item={ITEM}",
        "--meta",
        "stage=build",
        "--meta",
        f"no_gates_reason={GATES}",
        "-m",
        "again",
        "--quiet",
    )
    assert (rc, [m.id for m in store.valid_messages()]) == (2, before), f"broadcast re-ask published (exit {rc})"
    _assert_refusal(err, RID)


def test_reasking_the_finished_member_of_a_tagged_broadcast_is_refused(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(
        _cli(
            capsys,
            tmp_path,
            "broadcast",
            "--from",
            "lead",
            "--all",
            "--kind",
            "task",
            "--meta",
            f"request_id={RID}",
            "--meta",
            f"work_item={ITEM}",
            "--meta",
            "stage=build",
            "--meta",
            f"no_gates_reason={GATES}",
            "-m",
            "work",
            "--quiet",
        )
    )
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    _assert_reask_refused(capsys, store)


@pytest.mark.parametrize("damage", ["missing", "unreadable"])
def test_a_missing_or_unreadable_opener_fails_closed(tmp_path, capsys, damage):
    """The answer is recorded but its opener is gone or cannot be read: the send cannot prove the re-ask is safe, so
    it refuses (fail closed) instead of treating the request id as new."""
    store = _team(tmp_path)
    original = _done_once(capsys, store)
    path = store.messages_dir / f"{original.id}.json"
    if damage == "missing":
        path.unlink()
    else:
        path.write_text('{"id": "' + original.id + '", "truncated', encoding="utf-8")
    assert original.id not in {m.id for m in store.valid_messages()}
    before = sorted(p.name for p in store.messages_dir.glob("*.json"))
    rc, out, err = _task(capsys, store, RID, body="again")
    after = sorted(p.name for p in store.messages_dir.glob("*.json"))
    assert (rc, after) == (2, before), f"a re-ask over a {damage} opener was published (exit {rc})"
    assert RECOVERY in err.casefold(), err
    assert "Traceback" not in err


# ---------------------------------------------------------------- (3) the way out: a fresh request id


def test_after_the_refusal_a_fresh_request_id_opens_and_finishes_on_both_views(tmp_path, capsys):
    store = _team(tmp_path)
    _done_once(capsys, store)
    _assert_reask_refused(capsys, store)
    _ok(_task(capsys, store, FRESH, tags=_tags(work_round="2"), body="next round"))
    fresh = _openers(store, FRESH)
    assert len(fresh) == 1
    # Both views open together.
    assert [o["state"] for o in _obligations(store, FRESH)] == ["outstanding"]
    assert (_state(store, "lead", FRESH), _state(store, "alpha", FRESH)) == ("open-outbound", "owed-inbound")
    _ok(_answer(capsys, store, "alpha", FRESH, "accepted"))
    _ok(_answer(capsys, store, "alpha", FRESH, "done"))
    # The result belongs to the new request; the first request keeps its own single answer.
    opener, reply = threads.terminal_responses(store.valid_messages(), "lead")[FRESH]
    assert (opener.id, reply.meta["request_id"], reply.meta["in_reply_to"]) == (fresh[0].id, FRESH, fresh[0].id)
    assert [o["state"] for o in _obligations(store, FRESH)] == ["done"]
    assert [o["state"] for o in _obligations(store, RID)] == ["done"]
    assert (_state(store, "alpha", FRESH), _state(store, "alpha", RID)) == ("closed", "closed")


# ---------------------------------------------------------------- (4) an old store that already holds the sequence


def test_an_old_store_with_the_bad_sequence_warns_the_same_on_board_and_threads(tmp_path, capsys):
    store = _team(tmp_path)
    original = _done_once(capsys, store)
    done = next(m for m in store.valid_messages() if m.kind == "task-response")
    seeded = _seed_reask(store, original)
    ids = {m.id for m in store.valid_messages()}
    item = _item(store)
    board_text = json.dumps(item).casefold()
    assert WARNING in board_text and RECOVERY in board_text, f"board item: {item['reason']!r} {item['issues']!r}"
    assert item["workflow_column"] == "unknown"
    assert {original.id, seeded.id, done.id} <= set(item["evidence"]), item["evidence"]
    assert all(ob["state"] == "unknown" and ob["verdict"] is None for ob in _obligations(store, RID))
    for agent in ("lead", "alpha"):
        row = json.dumps(_thread(capsys, tmp_path, agent, RID)).casefold()
        assert WARNING in row and RECOVERY in row, f"{agent} thread row: {row}"
        rc, out, err = _cli(capsys, tmp_path, "threads", "--for", agent, "--all")
        assert rc == 0 and WARNING in out.casefold(), f"{agent} threads text: {out}"
    # Every message stays visible; nothing is rewritten or hidden.
    assert ids == {m.id for m in store.valid_messages()} and {original.id, seeded.id, done.id} <= ids
    # The worker's later answer is refused, and the refusal says how to recover.
    rc, out, err = _answer(capsys, store, "alpha", RID, "done")
    assert rc == 2 and {m.id for m in store.valid_messages()} == ids, f"later answer published (exit {rc})"
    assert RECOVERY in err.casefold(), err


def test_legacy_reask_by_another_requester_stays_unknown(tmp_path, capsys):
    store = _team(tmp_path, seats=("lead", "newlead", "alpha"))
    original = _done_once(capsys, store)
    done = next(m for m in store.valid_messages() if m.kind == "task-response")
    seeded = Message(
        id=store_mod._new_id(),
        ts=store_mod._now_iso(),
        sender="newlead",
        recipient="alpha",
        kind="task",
        subject=original.subject,
        body="again",
        meta=dict(original.meta),
    )
    (store.messages_dir / f"{seeded.id}.json").write_text(json.dumps(seeded.to_dict()), encoding="utf-8")
    item = _item(store)
    assert item["workflow_column"] == "unknown"
    assert WARNING in json.dumps(item).casefold()
    assert {original.id, done.id, seeded.id} <= set(item["evidence"])
    assert RID not in threads.terminal_responses(store.valid_messages(), "lead")
    for agent in ("lead", "alpha"):
        assert WARNING in json.dumps(_thread(capsys, tmp_path, agent, RID)).casefold()


# ---------------------------------------------------------------- (5) controls, green today


def test_control_untagged_reask_reopens_and_its_later_answer_closes(tmp_path, capsys):
    store = _team(tmp_path)
    _done_once(capsys, store, tags=[])
    _ok(_task(capsys, store, RID, tags=[], body="again"))
    assert len(_openers(store, RID)) == 2
    assert _state(store, "alpha", RID) == "owed-inbound"  # reopened
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    assert _state(store, "alpha", RID) == "closed"


def _tagged_broadcast(capsys, store: Store, *flags):
    return _cli(
        capsys,
        store.root,
        "broadcast",
        "--from",
        "lead",
        "--all",
        "--kind",
        "task",
        "--meta",
        f"request_id={RID}",
        "--meta",
        f"work_item={ITEM}",
        "--meta",
        "stage=build",
        "--meta",
        f"no_gates_reason={GATES}",
        "-m",
        "work",
        "--quiet",
        *flags,
    )


def test_control_tagged_broadcast_to_different_members(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_tagged_broadcast(capsys, store))
    assert sorted(m.recipient for m in _openers(store, RID)) == ["alpha", "beta"]
    for member in ("alpha", "beta"):
        _ok(_answer(capsys, store, member, RID, "done"))
    assert sorted((o["recipient"], o["state"]) for o in _obligations(store, RID)) == [
        ("alpha", "done"),
        ("beta", "done"),
    ]
    assert _item(store)["issues"] == []


def test_control_a_finished_member_inside_a_broadcast_does_not_block_the_others(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_tagged_broadcast(capsys, store))
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    _ok(_answer(capsys, store, "beta", RID, "accepted"))
    assert sorted((o["recipient"], o["state"]) for o in _obligations(store, RID)) == [
        ("alpha", "done"),
        ("beta", "outstanding"),
    ]
    _ok(_answer(capsys, store, "beta", RID, "done"))
    assert sorted((o["recipient"], o["state"]) for o in _obligations(store, RID)) == [
        ("alpha", "done"),
        ("beta", "done"),
    ]
    assert _item(store)["issues"] == []


def test_control_resume_of_a_partial_tagged_broadcast_after_one_member_finished(tmp_path, capsys, monkeypatch):
    """broadcast --resume delivers a missing copy to a member that never had one: not a re-ask."""
    from test_1037_task_broadcast_threads import failing_send

    store = _team(tmp_path)
    monkeypatch.setattr(Store, "send", failing_send(2))
    rc, out, err = _tagged_broadcast(capsys, store)
    monkeypatch.undo()
    assert rc == 5 and [m.recipient for m in _openers(store, RID)] == ["alpha"], (rc, err)
    _ok(_answer(capsys, store, "alpha", RID, "done"))
    _ok(_cli(capsys, tmp_path, "broadcast", "--from", "lead", "--resume", RID, "--quiet"))
    assert sorted(m.recipient for m in _openers(store, RID)) == ["alpha", "beta"]
    _ok(_answer(capsys, store, "beta", RID, "done"))
    assert sorted((o["recipient"], o["state"]) for o in _obligations(store, RID)) == [
        ("alpha", "done"),
        ("beta", "done"),
    ]
    assert _item(store)["issues"] == []


def test_dead_letter_requeue_of_completed_tagged_task_is_refused_without_claim(tmp_path, monkeypatch, capsys):
    from test_dead_letter import _dead_payload, _requeue, _requeue_store

    store = _requeue_store(tmp_path, monkeypatch, False)
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="beta", kind="task", body="work", meta=meta)
    store.send(
        sender="beta",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": task.id, "status": "done"},
    )
    _dead_payload(store, task)
    before = {m.id for m in store.valid_messages()}
    capsys.readouterr()
    assert _requeue(store, task) == 2
    assert "fresh request id" in capsys.readouterr().err
    assert {m.id for m in store.valid_messages()} == before
    assert store._read_requeue_state("beta", task.id) is None


def test_repeat_requeue_after_its_copy_finished_and_died_gives_the_repeat_refusal(tmp_path, monkeypatch, capsys):
    """Round 9: requeueing the same dead letter twice is refused as a repeat (#706), and that refusal wins over this
    file's, even when the first copy was answered done and then dead-lettered too. Only the read-only repeat check
    that runs before this file's check decides that here."""
    from test_dead_letter import _dead_payload, _requeue, _requeue_store

    store = _requeue_store(tmp_path, monkeypatch, False)
    meta = {"request_id": RID, "work_item": ITEM, "stage": "build"}
    task = store.send(sender="lead", recipient="beta", kind="task", body="work", meta=meta)
    _dead_payload(store, task)
    assert _requeue(store, task) == 0
    copy = next(m for m in store.messages_for("beta") if m.meta.get("requeued_from") == task.id)
    store.send(
        sender="beta",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": copy.id, "status": "done"},
    )
    _dead_payload(store, copy)
    before = {m.id for m in store.valid_messages()}
    record = store._read_requeue_state("beta", task.id)
    capsys.readouterr()
    assert _requeue(store, task) == 2
    err = capsys.readouterr().err
    assert "already requeued" in err and copy.id in err, err
    assert "fresh request id" not in err.split("The copy")[0], err  # only named as why the copy cannot be retried
    assert {m.id for m in store.valid_messages()} == before
    assert store._read_requeue_state("beta", task.id) == record


def test_control_dead_letter_requeue_of_a_tagged_copy_after_another_member_finished(tmp_path, monkeypatch):
    """A requeue re-delivers a copy that left the live store: a retry, not a re-ask."""
    from test_dead_letter import _board_request, _dead_payload, _dispatch_copies, _requeue, _requeue_store

    store = _requeue_store(tmp_path, monkeypatch, False)
    beta_copy, gamma_copy = _dispatch_copies(store, "task")
    store.send(
        sender="gamma",
        recipient="lead",
        kind="task-response",
        body="ok",
        meta={"request_id": "tk-fan", "in_reply_to": gamma_copy.id, "status": "done", "verdict": "GO"},
    )
    _dead_payload(store, beta_copy)
    assert _requeue(store, beta_copy) == 0
    requeued = store.messages_for("beta")[-1]
    store.send(
        sender="beta",
        recipient="lead",
        kind="task-response",
        body="ok",
        meta={"request_id": "tk-fan", "in_reply_to": requeued.id, "status": "done", "verdict": "GO"},
    )
    assert not _board_request(store)["issues"]


def test_control_rescind_still_ends_a_tagged_task_and_refuses_its_later_answer(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID))
    _ok(_cli(capsys, tmp_path, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop"))
    assert _state(store, "alpha", RID) == "closed-superseded"
    count = len(store.valid_messages())
    rc, out, err = _answer(capsys, store, "alpha", RID, "done")
    assert rc == 3 and "rescinded" in err and len(store.valid_messages()) == count, (rc, err)


def test_control_only_the_lead_may_send_a_task(tmp_path, capsys):
    store = _team(tmp_path)
    _done_once(capsys, store)
    count = len(store.valid_messages())
    rc, out, err = _task(capsys, store, FRESH, to="beta", sender="alpha")
    assert rc == 2 and "is not the roster's lead" in err and len(store.valid_messages()) == count, (rc, err)


def test_control_a_valid_fresh_tagged_round(tmp_path, capsys):
    store = _team(tmp_path)
    _done_once(capsys, store)
    _ok(_task(capsys, store, FRESH, tags=_tags(work_round="2"), body="next round"))
    _ok(_answer(capsys, store, "alpha", FRESH, "accepted"))
    _ok(_answer(capsys, store, "alpha", FRESH, "done"))
    assert sorted((o["request_id"], o["state"]) for o in _item(store)["obligations"]) == [
        (RID, "done"),
        (FRESH, "done"),
    ]
    assert not [i for i in _item(store)["issues"] if "ambiguous" in i]


def test_missing_opener_with_untagged_reask_is_allowed(tmp_path, capsys):
    store = _team(tmp_path)
    original = _done_once(capsys, store)
    (store.messages_dir / f"{original.id}.json").unlink()
    before = sorted(p.name for p in store.messages_dir.glob("*.json"))
    _ok(_task(capsys, store, RID, tags=[]))
    assert len(list(store.messages_dir.glob("*.json"))) == len(before) + 1


def test_legacy_reask_arriving_after_reply_validation_is_refused_under_lock(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    original = _done_once(capsys, store)
    writer = Store(tmp_path)
    publication = writer._message_publication_lock
    inserted = []

    @contextmanager
    def after_normalization():
        inserted.append(_seed_reask(writer, original))
        with publication():
            yield

    monkeypatch.setattr(writer, "_message_publication_lock", after_normalization)
    with pytest.raises(ValueError, match="ambiguous tagged re-ask"):
        writer.send(
            sender="alpha",
            recipient="lead",
            kind="task-response",
            body="late",
            meta={"request_id": RID, "in_reply_to": original.id, "status": "done", "verdict": "done"},
        )
    assert len(inserted) == 1
    assert not any(m.body == "late" for m in store.valid_messages())


def test_broadcast_refuses_whole_when_later_member_is_finished(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, to="beta"))
    _ok(_answer(capsys, store, "beta", RID, "done"))
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _tagged_broadcast(capsys, store)
    assert rc == 2
    _assert_refusal(err, RID)
    assert [m.id for m in store.valid_messages()] == before
    assert [m.recipient for m in _openers(store, RID)] == ["beta"]


def _publish_between_copies(monkeypatch, tmp_path, publish):
    """Start a second store after alpha and record if it finished before beta."""
    original_send = Store.send
    finished = threading.Event()
    completed_in_window = []
    errors = []
    workers = []

    def side_writer():
        try:
            publish(Store(tmp_path))
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()

    def intercepted(self, **kwargs):
        result = original_send(self, **kwargs)
        if kwargs.get("kind") == "task" and kwargs.get("recipient") == "alpha":
            worker = threading.Thread(target=side_writer)
            workers.append(worker)
            worker.start()
            completed_in_window.append(finished.wait(2))
        return result

    monkeypatch.setattr(Store, "send", intercepted)
    return workers, errors, completed_in_window


def test_other_publisher_can_send_between_broadcast_copies(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    workers, errors, finished = _publish_between_copies(
        monkeypatch, tmp_path, lambda writer: writer.send(sender="beta", recipient="lead", body="side note")
    )
    rc, _, err = _tagged_broadcast(capsys, store)
    for worker in workers:
        worker.join(10)
        assert not worker.is_alive()
    assert rc == 0, err
    assert not errors
    assert finished == [True], "another publisher could not publish between the two copies"
    assert any(m.body == "side note" for m in store.valid_messages())


def test_done_between_broadcast_copies_is_partial_and_no_reask_is_published(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    _ok(_tagged_broadcast(capsys, store))
    copies = _openers(store, RID)
    original = next(m for m in copies if m.recipient == "beta")
    alpha = next(m for m in copies if m.recipient == "alpha")
    (store.messages_dir / f"{alpha.id}.json").unlink()
    beta_file = store.messages_dir / f"{original.id}.json"
    payload = beta_file.read_bytes()
    beta_file.unlink()  # a live copy of beta would stop the broadcast before its first copy (#1102)

    def finish_beta(writer):
        beta_file.write_bytes(payload)
        writer.send(
            sender="beta",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": RID, "in_reply_to": original.id, "status": "done", "verdict": "done"},
        )

    workers, errors, finished = _publish_between_copies(monkeypatch, tmp_path, finish_beta)
    rc, out, err = _tagged_broadcast(capsys, store)
    for worker in workers:
        worker.join(10)
        assert not worker.is_alive()
    assert finished == [True] and not errors
    assert rc == 5 and "PARTIAL" in err and "alpha" in out and "beta" in out
    _assert_refusal(err, RID)
    assert sorted(m.recipient for m in _openers(store, RID)) == ["alpha", "beta"]
    assert sum(m.recipient == "beta" for m in _openers(store, RID)) == 1
