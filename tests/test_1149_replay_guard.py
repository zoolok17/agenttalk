"""Replay must not read the entire old message history under publication lock."""

import contextlib
from pathlib import Path

import pytest

from agenttalk import store as store_module
from agenttalk.store import LockContention, Store
from agenttalk.wrapper.obligations import DetectionCommitGate, DispatchPermit, PolicySnapshot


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
def test_unstable_pre_read_refreshes_without_full_guarded_read(tmp_path, monkeypatch, damage):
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
    assert len(valid_calls) == 1


def test_message_arriving_during_pre_read_opens_only_the_new_file(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    existing = [store.send(sender="alpha", recipient="beta", body=str(i)) for i in range(3)]
    gate = DetectionCommitGate(store, "beta", PolicySnapshot.inactive("beta"), fence="test")
    original_valid = Store.valid_messages
    original_lock = Store._message_publication_lock
    original_read = Path.read_text
    held = False
    injecting = False
    new_path = None
    opened = []
    seen = []

    def valid(self):
        nonlocal injecting, new_path
        result = original_valid(self)
        if self is store and new_path is None and not injecting:
            injecting = True
            try:
                message = store.send(sender="alpha", recipient="beta", body="arrived during scan")
                new_path = store.messages_dir / f"{message.id}.json"
            finally:
                injecting = False
        return result

    @contextlib.contextmanager
    def lock(self, **kwargs):
        nonlocal held
        with original_lock(self, **kwargs):
            previous = held
            held = True
            try:
                yield
            finally:
                held = previous

    def read(path, *args, **kwargs):
        if held and not injecting and path.parent == store.messages_dir and path.suffix == ".json":
            opened.append(path)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Store, "valid_messages", valid)
    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(gate, "_exact_landed_response", lambda record, messages: seen.extend(messages))
    gate.resolve_landed_response({})
    assert new_path is not None
    assert opened == [new_path]
    assert {message.id for message in seen} == {message.id for message in existing} | {new_path.stem}


@pytest.mark.parametrize("site", ["reserve_dispatch", "record_retry_barrier"])
def test_guarded_dispatch_replay_does_not_reopen_old_files(tmp_path, monkeypatch, site):
    from test_owed_action_detection import _gate, _question, _record, _store

    store = _store(tmp_path)
    _question(store)
    gate = _gate(store)
    record = _record(store)
    resolution = gate.admit_or_finalize(record)
    assert resolution.key is not None
    if site == "record_retry_barrier":
        gate.reserve_dispatch(resolution, purpose="initial")
        resolution = gate.resolve(record)
    original_lock = Store._message_publication_lock
    original_read = Path.read_text
    original_replay = DetectionCommitGate._validated_messages
    held = False
    replaying = False
    opened = []
    replay_calls = []

    @contextlib.contextmanager
    def lock(self, **kwargs):
        nonlocal held
        with original_lock(self, **kwargs):
            previous = held
            held = True
            try:
                yield
            finally:
                held = previous

    def replay(self, *args, **kwargs):
        nonlocal replaying
        replay_calls.append(held)
        replaying = True
        try:
            return original_replay(self, *args, **kwargs)
        finally:
            replaying = False

    def read(path, *args, **kwargs):
        if held and replaying and path.parent == store.messages_dir and path.suffix == ".json":
            opened.append(path)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(DetectionCommitGate, "_validated_messages", replay)
    monkeypatch.setattr(Path, "read_text", read)
    if site == "reserve_dispatch":
        gate.reserve_dispatch(resolution, purpose="initial")
    else:
        gate.record_retry_barrier(
            resolution.key, category="operation_infra", expected_revision=resolution.scoped_revision
        )
    assert replay_calls == [True]
    assert opened == []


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


def _permit(key, tmp_path):
    return DispatchPermit(key.digest, "0" * 32, "composing", "initial", 1, tmp_path / "draft")


def test_a_message_that_arrives_during_the_long_search_is_not_replayed_under_the_guard(tmp_path, monkeypatch):
    """#1310: the search for a sent answer can take minutes, so the pre-read comes after it, not before."""
    from test_owed_action_detection import _gate, _question, _record, _store

    store = _store(tmp_path)
    _question(store)
    gate = _gate(store)
    record = _record(store)
    key = gate.admit_or_finalize(record).key

    class ReachedReplay(Exception):
        pass

    original_search = Store.find_operation_copy
    original_replay = DetectionCommitGate._validated_messages
    original_read = Path.read_text
    arrived, opened = [], []
    replaying = False

    def search(self, *args, **kwargs):
        result = original_search(self, *args, **kwargs)
        if kwargs.get("ahead"):
            sent = store.send(sender="alpha", recipient="beta", body="arrived during the search")
            arrived.append(store.messages_dir / f"{sent.id}.json")
        return result

    def replay(self, *args, **kwargs):
        nonlocal replaying
        replaying = True
        original_replay(self, *args, **kwargs)
        raise ReachedReplay

    def read(path, *args, **kwargs):
        if replaying and path in arrived:
            opened.append(path)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Store, "find_operation_copy", search)
    monkeypatch.setattr(DetectionCommitGate, "_validated_messages", replay)
    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(ReachedReplay):
        gate.fail_head_local_corruption_or_block(
            record, key, _permit(key, tmp_path), reason="test", expected_revision=0
        )
    assert len(arrived) == 1
    assert opened == []


@pytest.mark.parametrize(
    "site",
    [
        "operator_resolve",
        "transfer",
        "delivery_failed",
        "resolve_landed_response",
        "_recover_authorized_legacy_terminal",
        "_persist_post_budget_composing",
        "_persist_unsatisfied_attempts",
        "reserve_dispatch",
        "record_retry_barrier",
        "fail_head_local_corruption_or_block",
        "validate_no_admission_authority",
        "authorize_no_admission_drive",
        "retain_landed_response",
        "record_no_admission_success",
    ],
)
def test_each_guarded_replay_reuses_the_pre_read(tmp_path, monkeypatch, site):
    """Every caller performs its guarded replay without opening unchanged message files."""
    import sys
    from dataclasses import replace

    from agenttalk.wrapper.obligations import Resolution, ResolverState
    from test_owed_action_detection import _gate, _policy, _question, _record, _store

    store = _store(tmp_path)
    _question(store)
    store.send(sender="alpha", recipient="beta", body="another message")
    gate = _gate(store, policy_agents=("beta", "gamma"))
    record = _record(store)
    resolution = gate.admit_or_finalize(record)
    assert resolution.key is not None
    key = resolution.key
    roster = gate.roster_snapshot()
    legacy = Resolution(ResolverState.INACTIVE, "test", ledger_revision=0)
    composing = replace(resolution, reason="post_budget_composing", evidence_id="test")

    class ReachedReplay(Exception):
        pass

    original_lock = Store._message_publication_lock
    original_read = Path.read_text
    original_replay = DetectionCommitGate._validated_messages
    original_pre_read = DetectionCommitGate._pre_read_replay

    held = replaying = False
    opened = []
    reached = []
    pre_read_held = []

    @contextlib.contextmanager
    def lock(self, **kwargs):
        nonlocal held
        with original_lock(self, **kwargs):
            previous = held
            held = True
            try:
                yield
            finally:
                held = previous

    def pre_read(self):
        if sys._getframe(1).f_code.co_name == site:
            pre_read_held.append(held)
        return original_pre_read(self)

    def replay(self, *args, **kwargs):
        nonlocal replaying
        target = sys._getframe(1).f_code.co_name == site
        if target:
            reached.append(held)
            replaying = True
        try:
            result = original_replay(self, *args, **kwargs)
        finally:
            replaying = False
        if target:
            raise ReachedReplay
        return result

    def read(path, *args, **kwargs):
        if held and (replaying or site == "resolve_landed_response") and path.parent == store.messages_dir:
            opened.append(path)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(DetectionCommitGate, "_validated_messages", replay)
    monkeypatch.setattr(DetectionCommitGate, "_pre_read_replay", pre_read)
    if site == "resolve_landed_response":
        monkeypatch.setattr(gate, "_exact_landed_response", lambda *_: reached.append(True))
    calls = {
        "operator_resolve": lambda: gate.operator_resolve(
            record, key, actor="lead", reason="test", expected_roster_revision=roster["revision"]
        ),
        "transfer": lambda: gate.transfer(
            record,
            key,
            destination="gamma",
            new_inbound_id=record["id"],
            destination_policy=_policy("gamma", "beta"),
            actor="lead",
            expected_roster_revision=roster["revision"],
            expected_revision=resolution.scoped_revision,
        ),
        "delivery_failed": lambda: gate.delivery_failed(
            record, key, reason="test", expected_revision=resolution.scoped_revision
        ),
        "resolve_landed_response": lambda: gate.resolve_landed_response(record),
        "_recover_authorized_legacy_terminal": lambda: gate._recover_authorized_legacy_terminal(record),
        "_persist_post_budget_composing": lambda: gate._persist_post_budget_composing(composing),
        "_persist_unsatisfied_attempts": lambda: gate._persist_unsatisfied_attempts(resolution),
        "reserve_dispatch": lambda: gate.reserve_dispatch(resolution, purpose="initial"),
        "record_retry_barrier": lambda: gate.record_retry_barrier(
            key, category="operation_infra", expected_revision=resolution.scoped_revision
        ),
        "fail_head_local_corruption_or_block": lambda: gate.fail_head_local_corruption_or_block(
            record, key, _permit(key, tmp_path), reason="test", expected_revision=resolution.scoped_revision
        ),
        "validate_no_admission_authority": lambda: gate.validate_no_admission_authority(record, legacy),
        "authorize_no_admission_drive": lambda: gate.authorize_no_admission_drive(record, legacy),
        "retain_landed_response": lambda: gate.retain_landed_response(record, legacy, None),
        "record_no_admission_success": lambda: gate.record_no_admission_success(record, legacy),
    }
    try:
        calls[site]()
    except ReachedReplay:
        pass
    assert reached == [True], f"{site} did not reach its guarded replay"
    assert opened == [], f"{site} reopened {opened} under the publication guard"
    assert pre_read_held == [False], f"{site} did not pre-read before the publication guard"
