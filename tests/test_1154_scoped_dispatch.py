"""Scoped dispatch uses the history already refreshed under publication lock."""

import contextlib
import json
from pathlib import Path

import pytest

from agenttalk.store import Message, Store, _now_iso
from agenttalk.wrapper import recv_api
from test_owed_action_detection import (
    _gate,
    _policy,
    _question,
    _record,
    _record_delivery_exhaustion,
    _store,
    _transfer_question,
)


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


@pytest.mark.parametrize("site", ["retry", "corruption", "failure", "transfer"])
def test_other_scoped_paths_do_not_reopen_history_under_guard(tmp_path, monkeypatch, site):
    store = _store(tmp_path)
    _question(store)
    for i in range(4):
        store.send(sender="alpha", recipient="gamma", body=str(i))
    gate = _gate(store, policy_agents=("beta", "gamma"))
    record = _record(store, "q-1")
    admission = gate.admit_or_finalize(record)
    roster = gate.roster_snapshot()
    if site != "transfer":
        permit = gate.reserve_dispatch(admission, purpose="initial")
        if site != "retry":
            gate.dispatch_record(record, permit)
            gate.mark_dispatch_result(permit, action_attempted=True, action_infra=True)
    else:
        policy = _policy("gamma", "beta")
        transfer_question = _transfer_question(store, admission.key, "gamma", policy)
    current = gate.resolve(record)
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
    if site == "retry":
        gate.record_retry_barrier(admission.key, category="operation_infra", expected_revision=current.scoped_revision)
    elif site == "corruption":
        gate.fail_head_local_corruption_or_block(
            record, admission.key, permit, reason="test", expected_revision=current.scoped_revision
        )
    elif site == "failure":
        gate.delivery_failed(record, admission.key, reason="test", expected_revision=current.scoped_revision)
    else:
        gate.transfer(
            record,
            admission.key,
            destination="gamma",
            new_inbound_id=transfer_question.id,
            destination_policy=policy,
            actor="lead",
            expected_roster_revision=roster["revision"],
            expected_revision=current.scoped_revision,
        )
    assert opened == []


def test_failed_delivery_reasked_with_older_id_uses_publication_order(tmp_path):
    store = _store(tmp_path)
    store.send(sender="gamma", recipient="alpha", kind="message", body="notice", meta={"request_id": "q-f"})
    gate = _gate(store)
    _record_delivery_exhaustion(store, gate, request_id="q-f", compliance_dominant=False)
    mid = "20200101-000000-000001-aaaa"
    message = Message(
        id=mid,
        ts=_now_iso(),
        sender="alpha",
        recipient="beta",
        kind="question",
        body="again",
        meta={"request_id": "q-f"},
    )
    store._reserve_message_publication_sequence(mid, store.valid_messages())
    (store.messages_dir / f"{mid}.json").write_text(json.dumps(message.to_dict()), encoding="utf-8")
    with store._message_publication_lock():
        history, _ = gate._validated_messages(gate._pre_read_replay())
        records = recv_api.records(store, "alpha", scoped_request_id="q-f", messages=history)
    assert records and records[0]["scoped"]["delivery_failed"] is None
