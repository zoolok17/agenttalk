"""A refused release can recover only the marker this process left behind."""

import json

import pytest

from agenttalk import store as store_mod
from agenttalk.store import LockContention, Store
from test_171_operation_lock_wait import HOLD_OPERATION, _holder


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
        with store._exclusive_lock(lock, timeout=0.05):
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
        with store._exclusive_lock(lock, timeout=0.1):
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
