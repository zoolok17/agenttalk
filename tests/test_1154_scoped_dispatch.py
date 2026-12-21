"""Scoped dispatch uses the history already refreshed under publication lock."""

import contextlib
from pathlib import Path

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from test_owed_action_detection import _gate, _question, _record, _record_delivery_exhaustion, _store


def test_scoped_reservation_does_not_reopen_history_under_guard(tmp_path, monkeypatch):
    store = _store(tmp_path)
    question = _question(store)
    for i in range(4):
        store.send(sender="alpha", recipient="beta", kind="message", body=str(i))
    gate = _gate(store)
    record = _record(store, "q-1")
    resolution = gate.admit_or_finalize(record)
    assert resolution.key is not None and resolution.key.inbound_id == question.id
    original_lock, original_read = Store._message_publication_lock, Path.read_text
    held = False
    opened = []

    @contextlib.contextmanager
    def lock(self, **kwargs):
        nonlocal held
        with original_lock(self, **kwargs):
            previous, held = held, True
            try:
                yield
            finally:
                held = previous

    def read(path, *args, **kwargs):
        if held and path.parent == store.messages_dir and path.suffix == ".json":
            opened.append(path.name)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(Path, "read_text", read)
    gate.reserve_dispatch(resolution, purpose="initial")
    assert opened == []


@pytest.mark.parametrize("case", ["unread", "closed", "rescinded"])
def test_scoped_history_matches_full_read(tmp_path, case):
    store = _store(tmp_path)
    _question(store)
    store.send(sender="alpha", recipient="beta", kind="message", body="later", meta={"request_id": "q-1"})
    if case == "closed":
        store.close_thread("beta", "q-1")
    elif case == "rescinded":
        store.send(sender="alpha", recipient="beta", kind="rescind", body="stop", meta={"request_id": "q-1"})
    baseline = recv_api.records(store, "beta", scoped_request_id="q-1")
    history = list(reversed(store.publication_ordered_messages()))
    replayed = recv_api.records(store, "beta", scoped_request_id="q-1", messages=history)
    assert replayed == baseline
    assert baseline and baseline[0]["scoped"]["closed"] is (case != "unread")


def test_failed_delivery_uses_same_history_without_guarded_reread(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.send(sender="gamma", recipient="alpha", kind="message", body="notice", meta={"request_id": "q-fail"})
    gate = _gate(store)
    _record_delivery_exhaustion(store, gate, request_id="q-fail", compliance_dominant=False)
    baseline = recv_api.records(store, "alpha", scoped_request_id="q-fail")
    assert baseline and baseline[0]["scoped"]["delivery_failed"] is not None
    history = store.publication_ordered_messages()

    def unexpected(*args, **kwargs):
        raise AssertionError("reused history must not be read again")

    monkeypatch.setattr(store, "publication_ordered_messages", unexpected)
    monkeypatch.setattr(store, "valid_messages", unexpected)
    replayed = recv_api.records(store, "alpha", scoped_request_id="q-fail", messages=history)
    assert replayed == baseline
