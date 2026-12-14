"""#171: a send must not read every message file while it holds the retirement guard.

Each send held the retirement/message-publication guard while it re-read and validated the whole message folder,
only to find message files missing from the publication order. That work grows with the store, and on a slow
Windows runner the other senders waiting for the guard could pass their 10-second limit (LockContention). The test
stalls that read inside the guard, the way a slow disk or a virus scanner does, and checks that a second sender
still gets through.
"""

import contextlib
import threading

import pytest

from agenttalk.store import LockContention, Store

STALL_CAP = 30.0  # seconds; bounds the test if the stalled read is never released


def test_a_stalled_message_read_inside_the_guard_does_not_block_another_sender(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="before")  # the publication order exists from here on

    holder = threading.local()
    first_in_guard = threading.Event()
    second_done = threading.Event()
    stalled = []
    guard = Store._lock_generation_guard
    read_all = Store.valid_messages

    @contextlib.contextmanager
    def watched_guard(self, lock, *, deadline, poll, what):
        with guard(self, lock, deadline=deadline, poll=poll, what=what) as fd:
            holder.depth = getattr(holder, "depth", 0) + 1
            if threading.current_thread().name == "first":
                first_in_guard.set()
            try:
                yield fd
            finally:
                holder.depth -= 1

    def slow_read_all(self):
        if threading.current_thread().name == "first" and getattr(holder, "depth", 0):
            stalled.append(True)
            second_done.wait(STALL_CAP)  # a slow read of every message file, while the guard is held
        return read_all(self)

    monkeypatch.setattr(Store, "_lock_generation_guard", watched_guard)
    monkeypatch.setattr(Store, "valid_messages", slow_read_all)
    errors = []

    def send(body):
        try:
            store.send(sender="alpha", recipient="beta", body=body)
        except Exception as exc:  # noqa: BLE001 - reported by the assertion below
            errors.append(exc)

    first = threading.Thread(target=send, args=("first",), name="first")
    first.start()
    assert first_in_guard.wait(STALL_CAP)
    try:
        send("second")
    finally:
        second_done.set()
        first.join(STALL_CAP)

    assert not [e for e in errors if isinstance(e, LockContention)], errors
    assert not errors, errors
    assert not stalled  # the guarded part of a send no longer reads every message
    assert sorted(m.body for m in store.messages_for("beta")) == ["before", "first", "second"]


def test_sends_to_a_new_store_read_no_message_file_inside_the_guard(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    held = []
    reads_inside = []
    guard = Store._lock_generation_guard
    read_all = Store.valid_messages

    @contextlib.contextmanager
    def watched_guard(self, lock, *, deadline, poll, what):
        with guard(self, lock, deadline=deadline, poll=poll, what=what) as fd:
            held.append(None)
            try:
                yield fd
            finally:
                held.pop()

    def counted_read_all(self):
        if held:
            reads_inside.append(None)
        return read_all(self)

    monkeypatch.setattr(Store, "_lock_generation_guard", watched_guard)
    monkeypatch.setattr(Store, "valid_messages", counted_read_all)
    store.send(sender="alpha", recipient="beta", body="first")  # no publication order and no message yet
    store.send(sender="alpha", recipient="beta", body="second")
    assert reads_inside == []
    monkeypatch.undo()
    assert [m.body for m in store.messages_for("beta")] == ["first", "second"]


def test_a_send_into_a_store_with_a_corrupt_ordered_message_publishes_nothing(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    first = store.send(sender="alpha", recipient="beta", body="first")  # now listed in the publication order
    (store.messages_dir / f"{first.id}.json").write_bytes(b"\xff")  # no longer valid UTF-8
    order_before = store._message_publication_order_path.read_bytes()

    with pytest.raises(UnicodeDecodeError):
        store.send(sender="alpha", recipient="beta", body="second")

    assert sorted(p.name for p in store.messages_dir.iterdir()) == [f"{first.id}.json"]
    assert store._message_publication_order_path.read_bytes() == order_before
