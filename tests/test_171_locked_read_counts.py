import builtins
import contextlib
import io
import os
import pathlib
from pathlib import Path

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import DetectionCommitGate, PolicySnapshot
from test_1069_tagged_reask import _team


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("plain", 0),
        ("task", 0),
        ("review", 0),
        ("tagged_task", 0),
        ("tagged_review", 0),
        ("rescind", 0),
        ("question", 0),
        ("repair_order", 0),
        ("guard_gap", 15),  # planted read after guard acquisition, before publication
        # Known full-read paths: deliberate follow-up candidates.
        ("task_answer", 15),
        ("question_answer", 0),
        ("review_result", 15),
        ("task_broadcast", 15),
        ("review_broadcast", 15),
        ("replacement", 15),
        ("replacement_older", 15),
        # A first untagged requeue takes no extra full read in this setup.
        ("requeue", 0),
    ],
)
@pytest.mark.parametrize("wrapped", [False, True], ids=["fresh", "wrapped"])
def test_message_file_reads_during_publication(tmp_path, monkeypatch, case, expected, wrapped):
    store = _team(tmp_path)
    if case == "replacement_older":
        for index in range(5):
            damaged = store.send(sender="lead", recipient="alpha", body=f"damaged {index}")
            (store.messages_dir / f"{damaged.id}.json").write_text("{broken", encoding="utf-8")
    task = store.send(
        sender="lead",
        recipient="alpha",
        kind="task",
        body="task",
        meta={"request_id": "old-task", "work_item": "item", "stage": "build"},
    )
    if wrapped:
        gate = DetectionCommitGate(store, "alpha", PolicySnapshot.inactive("alpha"), fence="test")
        assert (
            loop.run_loop(
                store, "alpha", lambda rec: True, clock=lambda: 0.0, sleep=lambda _: None, max_polls=1, commit_gate=gate
            )
            == 1
        )
        assert (store.state_dir / "owed-action" / "ledger.json").is_file()
    review = store.send(
        sender="lead", recipient="alpha", kind="question" if case == "question_answer" else "review-request",
        body="review", meta={"request_id": "old-review"}
    )
    # The wrapped turn ended without answering the task, so alpha told lead: one notice, one more stored message.
    notices = [(m.sender, m.recipient, m.meta["missing_answer_message_id"])
               for m in store.valid_messages() if m.subject == "missing answer"]
    assert notices == ([("alpha", "lead", task.id)] if wrapped else [])
    for index in range(8):
        store.send(sender="lead", recipient="alpha", body=f"good {index}")
    if case != "replacement_older":
        for index in range(5):
            damaged = store.send(sender="lead", recipient="alpha", body=f"damaged {index}")
            (store.messages_dir / f"{damaged.id}.json").write_text("{broken", encoding="utf-8")
    names = {path.name for path in store.messages_dir.glob("*.json")}
    assert len(names) == 15 + wrapped and len(store.valid_messages()) == 10 + wrapped
    if case == "repair_order":
        store._message_publication_order_path.unlink()
        store._message_publication_order_anchor_path.unlink()

    extra = {}
    if case == "requeue":
        dead = store.send(
            sender="lead", recipient="alpha", kind="task", body="dead", meta={"request_id": "dead-request"}
        )
        store.dead_letter(
            "alpha", dead.to_dict(), reason="test", failure_class="poison", at="2026-12-15T00:00:00.000000Z"
        )
        extra["_requeue_source"] = ("alpha", dead.id)

    meta = {"request_id": "new-request", "epoch_at_send": None}
    sender, recipient, kind = "lead", "alpha", "message"
    if case in ("task", "tagged_task"):
        kind = "task"
    elif case in ("review", "tagged_review"):
        kind = "review-request"
    elif case in ("rescind", "question"):
        kind = case
    elif case == "task_answer":
        sender, recipient, kind = "alpha", "lead", "task-response"
        meta.update(request_id="old-task", in_reply_to=task.id, status="accepted")
    elif case == "review_result":
        sender, recipient, kind = "alpha", "lead", "review-result"
        meta.update(request_id="old-review", in_reply_to=review.id, status="needs-info")
    elif case == "question_answer":
        sender, recipient, kind = "alpha", "lead", "message"
        meta.update(request_id="old-review", in_reply_to=review.id)
    elif case in ("task_broadcast", "review_broadcast"):
        kind = "task" if case == "task_broadcast" else "review-request"
        meta["broadcast_id"] = "new-request"
    elif case in ("replacement", "replacement_older"):
        kind = "task"
        meta.update(supersedes="old-task", work_item="item", stage="build")
    elif case == "requeue":
        kind = "task"
    if case in ("tagged_task", "tagged_review"):
        meta.update(work_item="new-item", stage="build")

    guard_depth = 0
    reads = []
    guard = Store._lock_generation_guard
    publication = Store._message_publication_lock
    io_open, builtin_open, os_open = io.open, builtins.open, os.open

    def record(path):
        if guard_depth and isinstance(path, (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(path))
            if path.parent == store.messages_dir and path.suffix == ".json":
                reads.append(path.name)

    @contextlib.contextmanager
    def watched_guard(self, lock, *, deadline, poll, what):
        nonlocal guard_depth
        with guard(self, lock, deadline=deadline, poll=poll, what=what) as fd:
            guard_depth += 1
            try:
                yield fd
            finally:
                guard_depth -= 1

    @contextlib.contextmanager
    def watched_publication(self, **kwargs):
        if case == "guard_gap":
            assert guard_depth
            self.valid_messages()
        with publication(self, **kwargs):
            yield

    def watched_io_open(path, mode="r", *args, **kwargs):
        if "r" in mode or "+" in mode:
            record(path)
        return io_open(path, mode, *args, **kwargs)

    def watched_builtin_open(path, mode="r", *args, **kwargs):
        if "r" in mode or "+" in mode:
            record(path)
        return builtin_open(path, mode, *args, **kwargs)

    def watched_os_open(path, flags, *args, **kwargs):
        if not flags & os.O_WRONLY:
            record(path)
        return os_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(Store, "_lock_generation_guard", watched_guard)
    monkeypatch.setattr(Store, "_message_publication_lock", watched_publication)
    monkeypatch.setattr(io, "open", watched_io_open)
    if hasattr(pathlib, "_NormalAccessor"):
        monkeypatch.setattr(pathlib._NormalAccessor, "open", staticmethod(watched_io_open))
    monkeypatch.setattr(builtins, "open", watched_builtin_open)
    monkeypatch.setattr(os, "open", watched_os_open)
    #1136: a replacement after newer damaged files is refused (maintainers' rule)
    if case == "replacement":
        with pytest.raises(ValueError, match="prune --invalid") as refusal:
            store.send(sender=sender, recipient=recipient, kind=kind, body="new", meta=meta, **extra)
        assert {path.name for path in store.messages_dir.glob("*.json")} == names
        for path in store.messages_dir.glob("*.json"):
            if path.read_text(encoding="utf-8") == "{broken":
                assert path.name in str(refusal.value)
        return
    store.send(sender=sender, recipient=recipient, kind=kind, body="new", meta=meta, **extra)
    assert len(reads) == (expected + wrapped if expected else 0), (case, reads)  # a full read covers the notice too
    if expected:
        assert set(reads) == names


@pytest.mark.parametrize("wrapped, expected", [(False, 0), (True, 1)], ids=["without-ledger", "with-ledger"])
def test_signed_plain_send_only_checks_invalid_entries_for_a_ledger(tmp_path, monkeypatch, wrapped, expected):
    from agenttalk import signing

    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "test-signing.key"))
    store = _team(tmp_path)
    signing.init_key(store.project_id())
    store.send(sender="lead", recipient="alpha", body="signed history")
    if wrapped:
        gate = DetectionCommitGate(store, "alpha", PolicySnapshot.inactive("alpha"), fence="test")
        loop.run_loop(
            store, "alpha", lambda rec: True, clock=lambda: 0.0, sleep=lambda _: None, max_polls=1, commit_gate=gate
        )
        assert (store.state_dir / "owed-action" / "ledger.json").is_file()

    depth = 0
    checks = []
    publication = Store._message_publication_lock
    invalid = Store._invalid_file_entries

    @contextlib.contextmanager
    def watched_publication(self, **kwargs):
        nonlocal depth
        with publication(self, **kwargs):
            depth += 1
            try:
                yield
            finally:
                depth -= 1

    def watched_invalid(self, *args, **kwargs):
        if depth:
            checks.append(1)
        return invalid(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_message_publication_lock", watched_publication)
    monkeypatch.setattr(Store, "_invalid_file_entries", watched_invalid)
    store.send(sender="lead", recipient="alpha", body="new signed message")
    assert len(checks) == expected
