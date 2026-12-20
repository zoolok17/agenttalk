"""Replay must not read the entire old message history under publication lock."""

import contextlib
from pathlib import Path

import pytest

from agenttalk import store as store_module
from agenttalk.store import LockContention, Store
from agenttalk.wrapper.obligations import DetectionCommitGate, PolicySnapshot


def test_landed_replay_reads_old_files_before_publication_lock(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="hello")
    old_path = store.messages_dir / f"{message.id}.json"
    gate = DetectionCommitGate(store, "beta", PolicySnapshot.inactive("beta"), fence="test")
    held = False
    reads = []
    original_lock = Store._message_publication_lock
    original_read = Path.read_text

    @contextlib.contextmanager
    def lock(self, **kwargs):
        nonlocal held
        with original_lock(self, **kwargs):
            held = True
            try:
                yield
            finally:
                held = False

    def read(path, *args, **kwargs):
        if path == old_path:
            reads.append(held)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(Path, "read_text", read)
    gate.resolve_landed_response({})
    assert reads and not any(reads)


@pytest.mark.parametrize("damage", ["changed", "unreadable"])
def test_unstable_pre_read_uses_the_full_guarded_read(tmp_path, monkeypatch, damage):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="hello")
    old_path = store.messages_dir / f"{message.id}.json"
    gate = DetectionCommitGate(store, "beta", PolicySnapshot.inactive("beta"), fence="test")
    original_valid = Store.valid_messages
    original_read = Path.read_text
    events = []
    valid_calls = []

    def read(path, *args, **kwargs):
        if path == old_path and damage == "unreadable" and not events:
            events.append("unreadable")
            raise OSError("injected unreadable file")
        return original_read(path, *args, **kwargs)

    def valid(self):
        valid_calls.append(True)
        result = original_valid(self)
        if self is store and not events:
            events.append("changed")
            old_path.write_text("{}", encoding="utf-8")
        return result

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(Store, "valid_messages", valid)
    gate.resolve_landed_response({})
    assert len(valid_calls) >= 2


def test_unchanged_fingerprint_replays_the_pre_read_copy(tmp_path, monkeypatch):
    """Named #1149 limit: later unreadability alone does not invalidate a cached copy."""
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="hello")
    old_path = store.messages_dir / f"{message.id}.json"
    gate = DetectionCommitGate(store, "beta", PolicySnapshot.inactive("beta"), fence="test")
    original_valid = Store.valid_messages
    original_read = Path.read_text
    unavailable = False
    seen = []

    def valid(self):
        nonlocal unavailable
        result = original_valid(self)
        unavailable = True
        return result

    def read(path, *args, **kwargs):
        if path == old_path and unavailable:
            raise OSError("file became unreadable")
        return original_read(path, *args, **kwargs)

    def capture(record, messages):
        seen.extend(messages)
        return None

    monkeypatch.setattr(Store, "valid_messages", valid)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(gate, "_exact_landed_response", capture)
    gate.resolve_landed_response({})
    assert message.id in [item.id for item in seen]


def test_generation_guard_timeout_reports_actual_wait(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    monkeypatch.setattr(store_module, "_try_acquire_file_lock", lambda fd: False)
    with pytest.raises(LockContention, match=r"after waiting \d+\.\d s"):
        with store._message_publication_lock(timeout=0.01, poll=0.001):
            pass


@pytest.mark.parametrize("changed", [False, True])
def test_guarded_replay_opens_only_changed_message_files(tmp_path, monkeypatch, changed):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    messages = [store.send(sender="alpha", recipient="beta", body=str(i)) for i in range(3)]
    paths = {store.messages_dir / f"{message.id}.json" for message in messages}
    changed_path = store.messages_dir / f"{messages[0].id}.json"
    gate = DetectionCommitGate(store, "beta", PolicySnapshot.inactive("beta"), fence="test")
    original_lock = Store._message_publication_lock
    original_read = Path.read_text
    held = False
    opened = []

    @contextlib.contextmanager
    def lock(self, **kwargs):
        nonlocal held
        if changed:
            changed_path.write_text(original_read(changed_path, encoding="utf-8") + " ", encoding="utf-8")
        with original_lock(self, **kwargs):
            held = True
            try:
                yield
            finally:
                held = False

    def read(path, *args, **kwargs):
        if held and path in paths:
            opened.append(path)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(Path, "read_text", read)
    gate.resolve_landed_response({})
    assert opened == ([changed_path] if changed else [])


def test_changed_file_unreadable_on_refresh_falls_back_to_full_read(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    messages = [store.send(sender="alpha", recipient="beta", body=str(i)) for i in range(2)]
    changed_path = store.messages_dir / f"{messages[0].id}.json"
    gate = DetectionCommitGate(store, "beta", PolicySnapshot.inactive("beta"), fence="test")
    original_lock = Store._message_publication_lock
    original_read = Path.read_text
    original_valid = Store.valid_messages
    held = False
    full_reads = []

    @contextlib.contextmanager
    def lock(self, **kwargs):
        nonlocal held
        changed_path.write_text(original_read(changed_path, encoding="utf-8") + " ", encoding="utf-8")
        with original_lock(self, **kwargs):
            held = True
            try:
                yield
            finally:
                held = False

    def read(path, *args, **kwargs):
        if held and path == changed_path:
            raise OSError("injected unreadable changed file")
        return original_read(path, *args, **kwargs)

    def valid(self):
        if held:
            full_reads.append(True)
        return original_valid(self)

    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(Store, "valid_messages", valid)
    monkeypatch.setattr(Path, "read_text", read)
    gate.resolve_landed_response({})
    assert full_reads == [True]
