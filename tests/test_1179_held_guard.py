"""Guard open refusals wait, but persistent failures remain terminal."""

import time

import pytest

from agenttalk import store as store_mod
from agenttalk.store import Store


@pytest.mark.parametrize("stage", ["acquire", "release"])
@pytest.mark.parametrize("persistent", [False, True], ids=["freed", "timeout"])
def test_existing_guard_open_waits(tmp_path, monkeypatch, stage, persistent):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    guard = lock.with_name(f".{lock.name}.generation")
    with store._exclusive_lock(lock, timeout=0.8):
        pass
    real_open = store_mod._open_existing_lock_file
    attempts = []
    completed = []

    def held(path, *args, **kwargs):
        if path == guard:
            attempts.append(1)
            if persistent or len(attempts) <= 3:
                raise PermissionError("guard held read-only")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as fault:
        start = time.monotonic()
        if stage == "acquire":
            fault.setattr(store_mod, "_open_existing_lock_file", held)
        if persistent:
            with pytest.raises(TimeoutError) as error:
                with store._exclusive_lock(lock, timeout=0.12, poll=0.01):
                    if stage == "acquire":
                        pytest.fail("a denied guard must not be acquired")
                    completed.append(1)
                    fault.setattr(store_mod, "_open_existing_lock_file", held)
            assert type(error.value) is TimeoutError
            assert str(guard) in str(error.value)
            assert "read-only" in str(error.value) and "held by another program" in str(error.value)
            assert time.monotonic() - start >= 0.12
        else:
            with store._exclusive_lock(lock, timeout=0.8, poll=0.01):
                completed.append(1)
                if stage == "release":
                    fault.setattr(store_mod, "_open_existing_lock_file", held)
        assert len(attempts) >= 2
    if stage == "release" and persistent:
        assert completed == [1] and lock.exists()
        assert store.complete_stranded_lock_releases() == 1
    else:
        assert completed == ([] if persistent else [1])
    assert not lock.exists()


def test_create_guard_refusal_has_the_same_explanation(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    guard = lock.with_name(f".{lock.name}.generation")
    original_os = store_mod.os

    class StoreOS:
        def __getattr__(self, name):
            return getattr(original_os, name)

        def open(self, path, *args, **kwargs):
            if str(path) == str(guard):
                raise PermissionError("guard creation denied")
            return original_os.open(path, *args, **kwargs)

    monkeypatch.setattr(store_mod, "os", StoreOS())
    with pytest.raises(TimeoutError) as error:
        with store._exclusive_lock(lock, timeout=0.05, poll=0.01):
            pytest.fail("a denied guard must not be acquired")
    assert type(error.value) is TimeoutError
    assert str(guard) in str(error.value)
    assert "read-only" in str(error.value) and "held by another program" in str(error.value)
