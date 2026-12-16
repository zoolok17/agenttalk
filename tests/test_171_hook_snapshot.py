"""The eager ledger must see the same history as the authoritative replay."""

import json
from pathlib import Path

import pytest

from agenttalk.store import Store
from agenttalk.tagged_reask import TaggedReaskRefused
from agenttalk.wrapper import loop, obligations
from test_1069_tagged_reask import _team


@pytest.mark.parametrize("missed_hook", [False, True])
def test_eager_hook_matches_full_replay_after_a_missed_hook(tmp_path, monkeypatch, missed_hook):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", body="wake")
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    assert gate.path.is_file()
    if missed_hook:
        with monkeypatch.context() as patch:

            def fail(*args, **kwargs):
                raise OSError("injected missed hook")

            patch.setattr(obligations, "note_bus_message", fail)
            store.send(sender="lead", recipient="alpha", body="missed")
    bad = store.send(sender="lead", recipient="alpha", body="damaged")
    (store.messages_dir / f"{bad.id}.json").write_text("{broken", encoding="utf-8")
    seen = []
    original = obligations.DetectionCommitGate._index_messages

    def capture(self, messages, **kwargs):
        seen.append(([message.id for message in messages], kwargs.get("invalid_records")))
        return original(self, messages, **kwargs)

    monkeypatch.setattr(obligations.DetectionCommitGate, "_index_messages", capture)
    store.send(sender="lead", recipient="alpha", body="new")
    assert seen[-1] == ([m.id for m in store.publication_ordered_messages()], store.list_invalid_messages())
    eager = json.loads(gate.path.read_text(encoding="utf-8"))
    gate._validated_messages()
    assert json.loads(gate.path.read_text(encoding="utf-8")) == eager


def test_hook_includes_a_publication_between_snapshot_and_lock(tmp_path, monkeypatch):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", body="wake")
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    other = Store(tmp_path)
    original = Store.valid_messages
    inserted = []

    def interleave(self):
        result = original(self)
        if self is store and not inserted:
            inserted.append(other.send(sender="lead", recipient="alpha", body="interleaved").id)
        return result

    monkeypatch.setattr(Store, "valid_messages", interleave)
    seen = []
    index = obligations.DetectionCommitGate._index_messages

    def capture(self, messages, **kwargs):
        seen.append([message.id for message in messages])
        return index(self, messages, **kwargs)

    monkeypatch.setattr(obligations.DetectionCommitGate, "_index_messages", capture)
    store.send(sender="lead", recipient="alpha", body="new")
    assert inserted[0] in seen[-1]
    assert seen[-1] == [m.id for m in store.publication_ordered_messages()]


@pytest.mark.parametrize("change", ["signing", "roster", "empty_roster"])
def test_hook_rechecks_trust_after_snapshot(tmp_path, monkeypatch, change):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", body="wake")
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    state = {"changed": False}
    original_read = Store.valid_messages
    original_roster = Store._known_roster
    original_signing = Store.signing_enforced

    def read_then_change(self):
        result = original_read(self)
        state["changed"] = True
        return result

    monkeypatch.setattr(Store, "valid_messages", read_then_change)
    monkeypatch.setattr(
        Store,
        "signing_enforced",
        lambda self: True if change == "signing" and state["changed"] else original_signing(self),
    )

    def current_roster(cfg):
        if state["changed"] and change == "empty_roster":
            return []
        if state["changed"] and change == "roster":
            return ["lead", "beta"]
        return original_roster(cfg)

    monkeypatch.setattr(Store, "_known_roster", staticmethod(current_roster))
    seen = []
    index = obligations.DetectionCommitGate._index_messages

    def capture(self, messages, **kwargs):
        seen.append(([message.id for message in messages], kwargs.get("invalid_records")))
        return index(self, messages, **kwargs)

    monkeypatch.setattr(obligations.DetectionCommitGate, "_index_messages", capture)
    store.send(sender="lead", recipient="alpha", body="new", sign=False)
    assert seen[-1] == ([m.id for m in store.publication_ordered_messages()], store.list_invalid_messages())


@pytest.mark.parametrize("change", ["damaged", "removed"])
def test_hook_refreshes_changed_or_removed_history(tmp_path, monkeypatch, change):
    store = _team(tmp_path)
    old = store.send(sender="lead", recipient="alpha", body="wake")
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    original = Store.valid_messages
    changed = []
    reads = []
    old_path = store.messages_dir / f"{old.id}.json"
    read_text = Path.read_text

    def count_reads(self, *args, **kwargs):
        if self == old_path:
            reads.append(self)
        return read_text(self, *args, **kwargs)

    def read_then_change(self):
        result = original(self)
        if self is store and not changed:
            changed.append(True)
            path = store.messages_dir / f"{old.id}.json"
            if change == "damaged":
                path.write_text("{broken", encoding="utf-8")
            else:
                path.unlink()
        return result

    monkeypatch.setattr(Store, "valid_messages", read_then_change)
    monkeypatch.setattr(Path, "read_text", count_reads)
    seen = []
    index = obligations.DetectionCommitGate._index_messages

    def capture(self, messages, **kwargs):
        seen.append(([message.id for message in messages], kwargs.get("invalid_records")))
        return index(self, messages, **kwargs)

    monkeypatch.setattr(obligations.DetectionCommitGate, "_index_messages", capture)
    store.send(sender="lead", recipient="alpha", body="new")
    assert len(reads) == (2 if change == "damaged" else 1)
    assert seen[-1] == ([m.id for m in store.publication_ordered_messages()], store.list_invalid_messages())


def test_hook_retries_a_temporarily_unreadable_old_file(tmp_path, monkeypatch):
    store = _team(tmp_path)
    old = store.send(sender="lead", recipient="alpha", body="wake")
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    path = store.messages_dir / f"{old.id}.json"
    read_text = Path.read_text
    reads = []

    def temporarily_unreadable(self, *args, **kwargs):
        if self == path:
            reads.append(self)
            if len(reads) == 1:
                raise OSError("temporarily unreadable")
        return read_text(self, *args, **kwargs)

    seen = []
    index = obligations.DetectionCommitGate._index_messages

    def capture(self, messages, **kwargs):
        seen.append(([message.id for message in messages], kwargs.get("invalid_records")))
        return index(self, messages, **kwargs)

    monkeypatch.setattr(Path, "read_text", temporarily_unreadable)
    monkeypatch.setattr(obligations.DetectionCommitGate, "_index_messages", capture)
    store.send(sender="lead", recipient="alpha", body="new")
    assert len(reads) == 2
    assert seen[-1] == ([m.id for m in store.publication_ordered_messages()], store.list_invalid_messages())


def test_direct_hook_without_snapshot_repairs_a_missed_message(tmp_path, monkeypatch):
    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", body="wake")
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError("injected missed hook")

        patch.setattr(obligations, "note_bus_message", fail)
        missed = store.send(sender="lead", recipient="alpha", body="missed")
    assert missed.id not in json.loads(gate.path.read_text(encoding="utf-8"))["messages"]
    obligations.note_bus_message(store, missed)
    assert missed.id in json.loads(gate.path.read_text(encoding="utf-8"))["messages"]


def test_changed_answer_is_seen_before_the_task_reask_guard(tmp_path, monkeypatch):
    store = _team(tmp_path)
    opener = store.send(
        sender="lead",
        recipient="alpha",
        kind="task",
        body="work",
        meta={"request_id": "changed-answer", "work_item": "item", "stage": "build"},
    )
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "changed-answer", "in_reply_to": opener.id, "status": "done"},
    )
    path = store.messages_dir / f"{answer.id}.json"
    content = path.read_text(encoding="utf-8")
    path.write_text("{broken", encoding="utf-8")
    original = Store.valid_messages
    changed = []

    def restore_after_read(self):
        messages = original(self)
        if self is store and not changed:
            changed.append(True)
            path.write_text(content, encoding="utf-8")
        return messages

    monkeypatch.setattr(Store, "valid_messages", restore_after_read)
    before = {p.name for p in store.messages_dir.glob("*.json")}
    with pytest.raises(TaggedReaskRefused, match="fresh request id"):
        store.send(
            sender="lead",
            recipient="alpha",
            kind="task",
            body="again",
            meta={"request_id": "changed-answer", "work_item": "item", "stage": "build", "epoch_at_send": None},
        )
    assert {p.name for p in store.messages_dir.glob("*.json")} == before


@pytest.mark.parametrize("wrapped", [False, True])
def test_changed_old_file_is_included_before_order_repair(tmp_path, monkeypatch, wrapped):
    store = _team(tmp_path)
    old = [store.send(sender="lead", recipient="alpha", body=f"old {index}") for index in range(3)]
    if wrapped:
        gate = obligations.DetectionCommitGate(
            store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test"
        )
        loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    store._message_publication_order_path.unlink()
    store._message_publication_order_anchor_path.unlink()
    path = store.messages_dir / f"{old[1].id}.json"
    content = path.read_text(encoding="utf-8")
    path.write_text("{broken", encoding="utf-8")
    original = Store.valid_messages
    changed = []

    def restore_after_read(self):
        messages = original(self)
        if self is store and not changed:
            changed.append(True)
            path.write_text(content, encoding="utf-8")
        return messages

    monkeypatch.setattr(Store, "valid_messages", restore_after_read)
    new = store.send(sender="lead", recipient="alpha", body="new", meta={"epoch_at_send": None})
    assert [message.id for message in store.publication_ordered_messages()] == [m.id for m in old] + [new.id]


def test_task_still_refuses_when_validation_roster_is_empty(tmp_path, monkeypatch):
    store = _team(tmp_path)
    monkeypatch.setattr(Store, "_known_roster", staticmethod(lambda cfg: []))
    with pytest.raises(ValueError, match="roster is empty"):
        store.send(
            sender="lead",
            recipient="alpha",
            kind="task",
            body="work",
            meta={"request_id": "empty-roster", "epoch_at_send": None},
        )
