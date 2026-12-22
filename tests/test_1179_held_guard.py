"""Guard open refusals wait, but persistent failures remain terminal."""

import contextlib
import json
import logging
import os
import stat
import subprocess
import sys
import time

import pytest

from agenttalk import store as store_mod
from agenttalk.store import Store


@pytest.mark.parametrize("stage", ["acquire", "release"])
@pytest.mark.parametrize("persistent", [False, True], ids=["freed", "timeout"])
def test_existing_guard_open_waits(tmp_path, monkeypatch, caplog, stage, persistent):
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
            # At release the work is done: the same explanation is a warning, not an error (#1184).
            refused = pytest.raises(TimeoutError) if stage == "acquire" else contextlib.nullcontext()
            with caplog.at_level(logging.WARNING), refused as error:
                with store._exclusive_lock(lock, timeout=0.12, poll=0.01):
                    if stage == "acquire":
                        pytest.fail("a denied guard must not be acquired")
                    completed.append(1)
                    fault.setattr(store_mod, "_open_existing_lock_file", held)
            assert error is None or type(error.value) is store_mod.GuardOpenTimeout
            explanation = caplog.text if error is None else str(error.value)
            assert str(guard) in explanation
            assert "read-only" in explanation and "held by another program" in explanation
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
    assert type(error.value) is store_mod.GuardOpenTimeout
    assert str(guard) in str(error.value)
    assert "read-only" in str(error.value) and "held by another program" in str(error.value)


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only file attribute")
def test_dead_owner_read_only_marker_explains_contention(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    assert child.wait(timeout=10) == 0
    assert store_mod._process_liveness(child.pid) == store_mod.PROC_DEAD
    lock.write_text(json.dumps({"pid": child.pid, "protocol": "o_excl_v2", "generation": "dead"}), encoding="utf-8")
    os.chmod(lock, stat.S_IREAD)
    try:
        with pytest.raises(store_mod.LockContention) as error:
            with store._exclusive_lock(lock, timeout=0.15, poll=0.01):
                pytest.fail("a read-only marker must not be recovered")
        assert str(lock) in str(error.value)
        assert "could not be opened for writing" in str(error.value)
        assert "read-only" in str(error.value) and "held by another program" in str(error.value)
        assert lock.exists()
    finally:
        os.chmod(lock, stat.S_IREAD | stat.S_IWRITE)


def test_live_writable_marker_does_not_claim_write_open_failed(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    lock.write_text(json.dumps({"pid": os.getpid(), "protocol": "o_excl_v2", "generation": "live"}), encoding="utf-8")
    with pytest.raises(store_mod.LockContention) as error:
        with store._exclusive_lock(lock, timeout=0.05, poll=0.01):
            pytest.fail("a live owner's marker must not be recovered")
    assert "could not be opened for writing" not in str(error.value)
    assert lock.exists()


@pytest.mark.skipif(os.name != "nt", reason="real Windows sharing rules")
def test_own_left_behind_marker_held_by_another_program_explains_contention(tmp_path, monkeypatch):
    """#1179, the maintainers' case: retaking this process's own left-behind marker while a reader holds it."""
    from test_1198_startup_lock import READ_ONLY_HOLDER

    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    guard = lock.with_name(f".{lock.name}.generation")
    original_open = store_mod._open_existing_lock_file

    def refuse_guard(path, *args, **kwargs):
        if path == guard:
            raise OSError("injected guard refusal")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patch, contextlib.suppress(OSError):
        with store._exclusive_lock(lock, timeout=0.05):
            patch.setattr(store_mod, "_open_existing_lock_file", refuse_guard)
    assert lock.stat().st_size > 0  # the release could not finish: this process's own marker stays
    ready, release = tmp_path / "ready", tmp_path / "release"
    holder = subprocess.Popen([sys.executable, "-I", "-c", READ_ONLY_HOLDER, str(lock), str(ready), str(release)])
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert holder.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        with pytest.raises(store_mod.LockContention) as error:
            with store._exclusive_lock(lock, timeout=0.3, poll=0.01):
                pytest.fail("a marker another program holds must not be taken")
        # The retake tried to move the marker away, not to open it for writing (#1179).
        assert "could not be moved or removed" in str(error.value)
        assert "opened for writing" not in str(error.value)
        assert "read-only" in str(error.value) and "held by another program" in str(error.value)
    finally:
        release.write_text("x")
        holder.wait(timeout=20)
    with store._exclusive_lock(lock, timeout=1.0, poll=0.01):
        pass
    assert not lock.exists()
