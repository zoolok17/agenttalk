"""A refused release can recover only the marker this process left behind."""

import json
import time

import pytest

from agenttalk import store as store_mod
from agenttalk.store import LockContention, Store
from test_171_operation_lock_wait import HOLD_OPERATION, _holder


@pytest.fixture(autouse=True)
def isolate_stranded_markers(tmp_path):
    previous = store_mod._STRANDED_MARKERS
    store_mod._STRANDED_MARKERS = {}
    try:
        yield
    finally:
        try:
            Store(tmp_path).complete_stranded_lock_releases()
        finally:
            store_mod._STRANDED_MARKERS = previous


class _RetryClock:
    """Advance lock retry time on sleeps, independently of filesystem latency."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


def _leave_marker(store, lock, monkeypatch):
    guard = lock.with_name(f".{lock.name}.generation")
    original = store_mod._open_existing_lock_file
    attempts = []

    def refuse_guard(path, *args, **kwargs):
        if path == guard:
            attempts.append(path)
            raise OSError("injected guard refusal")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch, pytest.raises(OSError, match="injected guard refusal"):
        with store._exclusive_lock(lock, timeout=10):
            assert lock.exists() and guard.exists()
            patch.setattr(store_mod, "_open_existing_lock_file", refuse_guard)
    assert attempts == [guard] and lock.exists()


@pytest.mark.parametrize("recovery", ["retake", "sweep"])
def test_guard_refusal_remembers_own_marker_for_recovery(tmp_path, monkeypatch, recovery):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    _leave_marker(store, lock, monkeypatch)
    if recovery == "retake":
        with store._exclusive_lock(lock, timeout=10):
            assert lock.exists()
    else:
        assert store.complete_stranded_lock_releases() == 1
    assert not lock.exists()


@pytest.mark.parametrize("replacement", ["generation", "identity"])
def test_guard_refusal_never_recovers_a_replacement_marker(tmp_path, monkeypatch, replacement):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    _leave_marker(store, lock, monkeypatch)
    original = lock.read_text(encoding="utf-8")
    if replacement == "generation":
        record = json.loads(original)
        record["generation"] = "different-generation"
        lock.write_text(json.dumps(record), encoding="utf-8")
    else:
        lock.rename(lock.with_name("previous-marker"))
        lock.write_text(original, encoding="utf-8")
    replacement_bytes = lock.read_bytes()
    with pytest.raises(LockContention):
        with store._exclusive_lock(lock, timeout=0.03, poll=0.01):
            pytest.fail("must not acquire another marker")
    assert lock.read_bytes() == replacement_bytes
    assert store.complete_stranded_lock_releases() == 0
    assert lock.read_bytes() == replacement_bytes


def test_guard_refusal_never_recovers_a_live_other_process_marker(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    _leave_marker(store, lock, monkeypatch)
    lock.rename(lock.with_name("previous-marker"))
    with _holder(store, HOLD_OPERATION):
        other_marker = lock.read_bytes()
        with pytest.raises(LockContention):
            with store._exclusive_lock(lock, timeout=0.1, poll=0.01):
                pytest.fail("must not acquire another process's marker")
        assert store.complete_stranded_lock_releases() == 0
        assert lock.read_bytes() == other_marker
    assert not lock.exists()


def test_retake_waits_for_a_held_remembered_marker(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    _leave_marker(store, lock, monkeypatch)
    unlink = store_mod._unlink_if_same_file
    attempts = []

    def held(path, identity):
        if path == lock:
            attempts.append(1)
            if len(attempts) <= 3:
                raise PermissionError("marker held open")
        return unlink(path, identity)

    with monkeypatch.context() as fault:
        fault.setattr(store_mod, "_unlink_if_same_file", held)
        fault.setattr(store_mod, "time", _RetryClock())
        with store._exclusive_lock(lock, timeout=10, poll=0.01):
            assert lock.exists()
    assert len(attempts) >= 4
    assert not lock.exists()


def test_retake_times_out_as_contention_if_remembered_marker_stays_held(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    _leave_marker(store, lock, monkeypatch)
    unlink = store_mod._unlink_if_same_file
    attempts = []

    def held(path, identity):
        if path == lock:
            attempts.append(1)
            raise PermissionError("marker held open")
        return unlink(path, identity)

    clock = _RetryClock()
    with monkeypatch.context() as fault:
        fault.setattr(store_mod, "time", clock)
        fault.setattr(store_mod, "_unlink_if_same_file", held)
        with pytest.raises(LockContention):
            with store._exclusive_lock(lock, timeout=0.05, poll=0.01):
                pytest.fail("must not acquire a held marker")
    assert attempts
    assert clock.now >= 0.05
    assert lock.exists()
    with store._exclusive_lock(lock, timeout=10):
        assert lock.exists()
    assert not lock.exists()


def test_retake_reports_a_held_renamed_copy(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    _leave_marker(store, lock, monkeypatch)
    unlink = store_mod._unlink_if_same_file
    copied = lock.with_name("held-copy")
    calls = []

    def held_after_rename(path, identity):
        if path == lock and not calls:
            calls.append(1)
            lock.rename(copied)
            error = PermissionError("copy held open")
            error._renamed_copy = copied
            raise error
        return unlink(path, identity)

    with monkeypatch.context() as fault:
        fault.setattr(store_mod, "_unlink_if_same_file", held_after_rename)
        with store._exclusive_lock(lock, timeout=10, poll=0.01):
            assert lock.exists()
    assert copied.exists()
    assert "Could not delete renamed copy" in caplog.text
    assert store.complete_stranded_lock_releases() == 0


def test_retake_rechecks_marker_identity_after_a_refusal(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    _leave_marker(store, lock, monkeypatch)
    original = lock.read_bytes()
    unlink = store_mod._unlink_if_same_file
    attempts = []

    def replace_then_refuse(path, identity):
        if path == lock and not attempts:
            attempts.append(1)
            lock.rename(lock.with_name("previous-marker"))
            lock.write_bytes(original)
            raise PermissionError("marker held open")
        return unlink(path, identity)

    with monkeypatch.context() as fault:
        fault.setattr(store_mod, "_unlink_if_same_file", replace_then_refuse)
        fault.setattr(store_mod, "time", _RetryClock())
        with pytest.raises(LockContention):
            with store._exclusive_lock(lock, timeout=0.05, poll=0.01):
                pytest.fail("must not acquire a replacement marker")
    assert attempts == [1]
    assert lock.read_bytes() == original


@pytest.mark.parametrize("held_until_deadline", [False, True], ids=["freed", "timeout"])
def test_held_dead_owner_marker_waits_or_times_out(tmp_path, monkeypatch, held_until_deadline):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    lock.write_text(json.dumps({"pid": 999999999, "protocol": "o_excl_v2", "generation": "dead"}), encoding="utf-8")
    original_marker = lock.read_bytes()
    unlink = store_mod._unlink_if_same_file
    attempts = []

    def held(path, identity):
        if path == lock:
            attempts.append(1)
            if held_until_deadline or len(attempts) <= 3:
                raise PermissionError("dead owner marker held open")
        return unlink(path, identity)

    with monkeypatch.context() as fault:
        fault.setattr(store_mod, "_process_liveness", lambda pid: store_mod.PROC_DEAD)
        fault.setattr(store_mod, "_existing_os_lock_available", lambda path: True)
        fault.setattr(store_mod, "_unlink_if_same_file", held)
        if held_until_deadline:
            clock = _RetryClock()
            fault.setattr(store_mod, "time", clock)
            with pytest.raises(LockContention):
                with store._exclusive_lock(lock, timeout=0.05, poll=0.01):
                    pytest.fail("the held marker must remain")
            assert clock.now >= 0.05
            assert lock.read_bytes() == original_marker
        else:
            fault.setattr(store_mod, "time", _RetryClock())
            with store._exclusive_lock(lock, timeout=10, poll=0.01):
                assert lock.exists()
    assert len(attempts) >= (1 if held_until_deadline else 4)
    if held_until_deadline:
        with monkeypatch.context() as fault:
            fault.setattr(store_mod, "_process_liveness", lambda pid: store_mod.PROC_DEAD)
            with store._exclusive_lock(lock, timeout=10, poll=0.01):
                assert lock.exists()
    assert not lock.exists()


def test_dead_owner_renamed_copy_is_reported(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    lock.write_text(json.dumps({"pid": 999999999, "protocol": "o_excl_v2", "generation": "dead"}), encoding="utf-8")
    copied = lock.with_name("held-copy")
    unlink = store_mod._unlink_if_same_file
    attempts = []

    def held_after_rename(path, identity):
        if path == lock and not attempts:
            attempts.append(1)
            lock.rename(copied)
            error = PermissionError("copy held open")
            error._renamed_copy = copied
            raise error
        return unlink(path, identity)

    with monkeypatch.context() as fault:
        fault.setattr(store_mod, "_process_liveness", lambda pid: store_mod.PROC_DEAD)
        fault.setattr(store_mod, "_existing_os_lock_available", lambda path: True)
        fault.setattr(store_mod, "_unlink_if_same_file", held_after_rename)
        with store._exclusive_lock(lock, timeout=10, poll=0.01):
            assert lock.exists()
    assert copied.exists()
    assert "Could not delete renamed copy" in caplog.text


def test_held_generation_guard_times_out(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    with store._exclusive_lock(lock, timeout=10):
        pass
    guard = lock.with_name(f".{lock.name}.generation")
    original = store_mod._open_existing_lock_file
    attempts = []

    def refuse_guard(path, *args, **kwargs):
        if path == guard:
            attempts.append(1)
            raise PermissionError("generation guard held open")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(store_mod, "_open_existing_lock_file", refuse_guard)
    clock = _RetryClock()
    monkeypatch.setattr(store_mod, "time", clock)
    with pytest.raises(TimeoutError, match="could not open the generation guard"):
        with store._exclusive_lock(lock, timeout=0.05, poll=0.01):
            pytest.fail("must not acquire while guard cannot be opened")
    # It keeps trying until its deadline instead of giving up after the first refusal.
    assert len(attempts) >= 2 and clock.now >= 0.05


def test_non_dead_marker_removal_keeps_its_existing_error(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    record = json.dumps({"pid": 999999998, "generation": "legacy"})
    lock.write_text(record.ljust(store_mod._LOCK_METADATA_BYTES), encoding="utf-8")
    unlink = store_mod._unlink_if_same_file

    def held(path, identity):
        if path == lock:
            raise PermissionError("legacy marker held open")
        return unlink(path, identity)

    monkeypatch.setattr(store_mod, "_process_liveness", lambda pid: store_mod.PROC_ALIVE)
    monkeypatch.setattr(store_mod, "_existing_os_lock_available", lambda path: True)
    monkeypatch.setattr(store_mod, "_unlink_if_same_file", held)
    with pytest.raises(PermissionError, match="legacy marker held open"):
        with store._exclusive_lock(lock, timeout=0.1, poll=0.01):
            pytest.fail("the held marker must remain")
    assert lock.exists()


@pytest.mark.parametrize("owner,held_until_deadline", [("dead", False), ("dead", True), ("live", True)])
def test_marker_write_open_refusal_waits(tmp_path, monkeypatch, owner, held_until_deadline):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    lock.write_text(json.dumps({"pid": 999999999, "protocol": "o_excl_v2", "generation": "owner"}), encoding="utf-8")
    original_marker = lock.read_bytes()
    open_existing = store_mod._open_existing_lock_file
    attempts = []

    def refuse_write(path, flags, *args, **kwargs):
        if path == lock and flags == store_mod.os.O_RDWR:
            attempts.append(1)
            if held_until_deadline or len(attempts) <= 3:
                raise PermissionError("marker held read-only")
        return open_existing(path, flags, *args, **kwargs)

    monkeypatch.setattr(store_mod, "_open_existing_lock_file", refuse_write)
    monkeypatch.setattr(
        store_mod, "_process_liveness", lambda pid: store_mod.PROC_DEAD if owner == "dead" else store_mod.PROC_ALIVE
    )
    if held_until_deadline:
        clock = _RetryClock()
        monkeypatch.setattr(store_mod, "time", clock)
        with pytest.raises(LockContention):
            with store._exclusive_lock(lock, timeout=0.1, poll=0.01):
                pytest.fail("must not acquire a held marker")
        assert clock.now >= 0.1
        assert lock.read_bytes() == original_marker
    else:
        monkeypatch.setattr(store_mod, "time", _RetryClock())
        with store._exclusive_lock(lock, timeout=10, poll=0.01):
            assert lock.exists()
        assert not lock.exists()
    assert len(attempts) >= (1 if held_until_deadline else 4)
