"""Archived messages remain evidence for unsent draft decisions."""

import json
import os

import pytest

from agenttalk import reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import unsent_drafts
from test_task_done_draft_1015 import prove


@pytest.fixture
def draft_store(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    store.advance_cursor("builder", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    prove(store, "builder", draft, "draft")
    return store, task, draft


def test_archive_opt_in_returns_all_valid_messages(draft_store):
    store, task, _ = draft_store
    second = store.send(sender="lead", recipient="builder", body="two")
    third = store.send(sender="lead", recipient="builder", body="three")
    store.archive_messages_below(third.id)
    messages, problems = store.validated_messages_with_problems(archived=True, task_id=task.id)
    assert not problems
    assert {m.id for m in messages} == {task.id, second.id, third.id}


def test_archived_task_remains_eligible(draft_store):
    store, task, draft = draft_store
    store.archive_messages_below("9999")
    assert unsent_drafts.eligible_task(store, "builder", draft).id == task.id


@pytest.mark.parametrize("kind", ["answer", "withdrawal"])
def test_archived_terminal_evidence_suppresses_draft_and_notice(draft_store, kind):
    store, task, draft = draft_store
    if kind == "answer":
        store.send(
            sender="builder",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": "task-1", "status": "done"},
        )
    else:
        store.send(sender="lead", recipient="builder", kind="rescind", body="withdrawn", meta={"request_id": "task-1"})
    store.archive_messages_below("9999")
    assert unsent_drafts.eligible_task(store, "builder", draft) is None
    assert unsent_drafts.notify_unknown(store, "builder", draft)
    assert not [m for m in store.valid_messages() if m.meta.get("stray_reply_draft") == "true"]


def test_older_archived_group_copy_holds_back(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder", "other"])
    store.set_role("lead", "lead")
    meta = {"request_id": "group-1", "broadcast_id": "group-1"}
    store.send(sender="lead", recipient="other", kind="task", body="work", meta=meta)
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta=meta)
    store.mark_thread_seen("builder", "group-1", task.id)
    store.advance_cursor("builder", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    prove(store, "builder", draft, "draft")
    store.archive_messages_below(task.id)
    assert unsent_drafts.eligible_task(store, "builder", draft) is None


def test_older_archived_task_with_same_request_is_offered(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    meta = {"request_id": "task-1"}
    store.send(sender="lead", recipient="builder", kind="task", body="first", meta=meta)
    task = store.send(sender="lead", recipient="builder", kind="task", body="second", meta=meta)
    store.mark_thread_seen("builder", "task-1", task.id)
    store.advance_cursor("builder", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    prove(store, "builder", draft, "draft")
    store.archive_messages_below(task.id)
    assert unsent_drafts.eligible_task(store, "builder", draft).id == task.id


def test_missing_older_archived_name_blocks_draft(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    old = store.send(sender="lead", recipient="builder", body="old")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    store.advance_cursor("builder", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    prove(store, "builder", draft, "draft")
    store.archive_messages_below(task.id)
    path = store.compacted_dir / f"{old.id}.json"
    path.rename(path.with_suffix(".missing"))
    assert unsent_drafts.eligible_task(store, "builder", draft) is None


def test_damaged_later_archived_message_blocks_draft(draft_store):
    store, task, draft = draft_store
    later = store.send(sender="lead", recipient="builder", body="later")
    store.archive_messages_below("9999")
    (store.compacted_dir / f"{later.id}.json").write_text("broken", encoding="utf-8")
    assert unsent_drafts.eligible_task(store, "builder", draft) is None


def test_unknown_task_position_validates_old_archive(draft_store):
    store, task, _ = draft_store
    store.archive_messages_below("9999")
    (store.compacted_dir / f"{task.id}.json").write_text("broken", encoding="utf-8")
    messages, problems = store.validated_messages_with_problems(archived=True, task_id="unknown")
    assert not messages
    assert any(p["id"] == task.id for p in problems)


def test_damaged_archived_answer_reports_uncertainty(draft_store):
    store, _, draft = draft_store
    answer = store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-1", "status": "done"},
    )
    store.archive_messages_below("9999")
    (store.compacted_dir / f"{answer.id}.json").write_text("broken", encoding="utf-8")
    assert unsent_drafts.eligible_task(store, "builder", draft) is None
    assert unsent_drafts.notify_unknown(store, "builder", draft)
    assert any(m.meta.get("stray_reply_draft") == "true" for m in store.valid_messages())


def test_notify_reads_archive_once(draft_store, monkeypatch):
    store, _, draft = draft_store
    store.archive_messages_below("9999")
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    scan = os.scandir
    visits = []

    def counted(path):
        if path == store.compacted_dir:
            visits.append(path)
        return scan(path)

    monkeypatch.setattr(os, "scandir", counted)
    assert unsent_drafts.notify(store, "builder", draft, digest, "ignored")
    assert len(visits) == 1
    state = json.loads(draft.with_suffix(".unsent.json").read_text(encoding="utf-8"))
    assert state["contents"][digest]["state"] == "notified"


def test_message_moved_before_live_scan_is_found_in_archive(draft_store, monkeypatch):
    store, task, draft = draft_store
    moved = store.send(sender="lead", recipient="builder", body="moved")
    snapshot = store._validated_message_snapshot
    store.compacted_dir.mkdir(parents=True, exist_ok=True)
    pending = store.messages_dir / f"{moved.id}.json"

    def move_then_scan(*args, **kwargs):
        if kwargs.get("paths") is None and pending.exists():
            pending.rename(store.compacted_dir / pending.name)
        return snapshot(*args, **kwargs)

    monkeypatch.setattr(store, "_validated_message_snapshot", move_then_scan)
    assert unsent_drafts.eligible_task(store, "builder", draft).id == task.id


def test_missing_publication_order_does_not_hide_archived_answer(draft_store, monkeypatch):
    store, _, draft = draft_store
    answer = store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-1", "status": "done"},
    )
    store.compacted_dir.mkdir(parents=True, exist_ok=True)
    path = store.messages_dir / f"{answer.id}.json"
    path.rename(store.compacted_dir / path.name)
    monkeypatch.setattr(store, "_read_message_publication_order", lambda: None)
    assert unsent_drafts.eligible_task(store, "builder", draft) is None


def test_missing_publication_order_and_damaged_archived_answer_hold_draft(draft_store, monkeypatch):
    store, _, draft = draft_store
    answer = store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-1", "status": "done"},
    )
    store.compacted_dir.mkdir(parents=True, exist_ok=True)
    path = store.messages_dir / f"{answer.id}.json"
    archived = path.rename(store.compacted_dir / path.name)
    archived.write_text("broken", encoding="utf-8")
    monkeypatch.setattr(store, "_read_message_publication_order", lambda: None)
    assert unsent_drafts.eligible_task(store, "builder", draft) is None


def test_unknown_task_position_checks_unordered_archived_answer(draft_store, monkeypatch):
    store, _, draft = draft_store
    other = store.send(sender="lead", recipient="builder", body="other")
    answer = store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-1", "status": "done"},
    )
    store.compacted_dir.mkdir(parents=True, exist_ok=True)
    path = store.messages_dir / f"{answer.id}.json"
    path.rename(store.compacted_dir / path.name)
    monkeypatch.setattr(store, "_read_message_publication_order", lambda: {"messages": {other.id: 1}})
    assert unsent_drafts.eligible_task(store, "builder", draft) is None


def test_finish_reads_archive_once(draft_store, monkeypatch):
    store, _, draft = draft_store
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    store.archive_messages_below("9999")
    scan = os.scandir
    visits = []

    def counted(path):
        if path == store.compacted_dir:
            visits.append(path)
        return scan(path)

    monkeypatch.setattr(os, "scandir", counted)
    assert (
        unsent_drafts.finish(store, "builder", draft, digest, "aaaaaaaaaaaa", delivered=True, clean=True) == "ignored"
    )
    assert len(visits) == 1


def test_a_plain_file_in_place_of_the_archive_folder_finds_nothing_and_does_not_stop(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="one")
    (store.messages_dir / f"{message.id}.json").unlink()
    if store.compacted_dir.exists():
        store.compacted_dir.rmdir()
    store.compacted_dir.parent.mkdir(parents=True, exist_ok=True)
    store.compacted_dir.write_bytes(b"not a folder")
    _, problems = store.validated_messages_with_problems(archived=True, task_id=message.id)
    assert [p["id"] for p in problems] == [message.id]
