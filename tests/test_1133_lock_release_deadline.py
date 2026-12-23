"""Release respects the caller's deadline without repeating completed work."""

import logging
import os
import stat
import subprocess
import sys
import time

import pytest

from agenttalk import store as store_mod
from agenttalk.store import LockContention, Store


@pytest.fixture(autouse=True)
def isolate_store_os(tmp_path, monkeypatch):
    class StoreOS:
        def __getattr__(self, name):
            return getattr(os, name)

    monkeypatch.setattr(store_mod, "os", StoreOS())
    yield
    with store_mod._STRANDED_MARKERS_LOCK:
        entries = list(store_mod._STRANDED_MARKERS.values())
    for path, _, generation in entries:
        if tmp_path in path.parents:
            store_mod._forget_stranded_marker(path, generation)


@pytest.mark.skipif(os.name != "nt", reason="Windows guard-open behavior")
@pytest.mark.parametrize("refusal", ["read-only", "held-open"])
def test_existing_guard_refusal_at_release_logs_marker_once(tmp_path, caplog, refusal):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    guard = lock.with_name(f".{lock.name}.generation")
    holder = None
    try:
        with caplog.at_level(logging.WARNING):  # the work is done, so this is no error (#1184)
            with store._exclusive_lock(lock, timeout=0.05):
                assert guard.is_file() and lock.exists()
                if refusal == "read-only":
                    os.chmod(guard, stat.S_IREAD)
                else:
                    code = (
                        "import _winapi,sys; "
                        "h=_winapi.CreateFile(sys.argv[1],0x80000000,0,0,3,0,0); "
                        "print('held',flush=True); sys.stdin.readline(); _winapi.CloseHandle(h)"
                    )
                    holder = subprocess.Popen(
                        [sys.executable, "-B", "-c", code, str(guard)],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    assert holder.stdout.readline().strip() == "held"
        assert lock.exists()
        warnings = [r.getMessage() for r in caplog.records if "marker left behind" in r.getMessage()]
        assert len(warnings) == 1 and str(lock) in warnings[0] and str(os.getpid()) in warnings[0]
    finally:
        if holder is not None:
            holder.communicate("release\n", timeout=10)
        if guard.exists():
            os.chmod(guard, stat.S_IWRITE)


def test_existing_guard_second_open_oserror_logs_marker_once(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    guard = lock.with_name(f".{lock.name}.generation")
    original_open = store_mod._open_existing_lock_file
    attempted = []

    def refuse_guard(path, *args, **kwargs):
        if path == guard:
            attempted.append(path)
            raise OSError("unsafe lock path: simulated access denial")
        return original_open(path, *args, **kwargs)

    with caplog.at_level(logging.WARNING), pytest.raises(OSError, match="unsafe lock path"):
        with store._exclusive_lock(lock, timeout=0.05):
            assert guard.exists() and lock.exists()
            monkeypatch.setattr(store_mod, "_open_existing_lock_file", refuse_guard)
    warnings = [r.getMessage() for r in caplog.records if "marker left behind" in r.getMessage()]
    assert attempted == [guard] and lock.exists()
    assert len(warnings) == 1 and str(lock) in warnings[0] and str(os.getpid()) in warnings[0]


def test_marker_inspection_error_does_not_replace_release_error(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    failure = OSError("unsafe lock path: original error")
    original_lstat = store_mod.os.lstat

    def refuse_open(*args, **kwargs):
        raise failure

    def refuse_inspection(path, *args, **kwargs):
        if path == lock:
            raise OSError("inspection failed")
        return original_lstat(path, *args, **kwargs)

    with monkeypatch.context() as changes:
        with pytest.raises(OSError) as caught:
            with store._exclusive_lock(lock, timeout=0.05):
                changes.setattr(store_mod, "_open_existing_lock_file", refuse_open)
                changes.setattr(store_mod.os, "lstat", refuse_inspection)
    assert caught.value.__cause__ is failure and lock.exists()  # wrapped since #1184


def test_renamed_copy_warning_when_a_new_lock_appears(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    real_unlink = store_mod.os.unlink

    def deny_copy(path, *args, **kwargs):
        if str(path).endswith(".unlink"):
            lock.write_text("new owner", encoding="utf-8")
            raise PermissionError("copy deletion refused")
        return real_unlink(path, *args, **kwargs)

    with caplog.at_level(logging.WARNING), pytest.raises(OSError, match="could not release"):
        with store._exclusive_lock(lock, timeout=0.05):
            monkeypatch.setattr(store_mod.os, "unlink", deny_copy)
    assert lock.read_text(encoding="utf-8") == "new owner"
    assert store_mod._stranded_key(lock) not in store_mod._STRANDED_MARKERS
    assert len(caplog.records) == 1 and "this lock is released" in caplog.text
    assert "marker left behind" not in caplog.text


def test_finished_work_stops_waiting_and_a_dead_owner_can_be_recovered(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    lock = store.state_dir / "operation-publication.lock"
    code = """
import os, sys, time
from pathlib import Path
from agenttalk.store import Store, LOCK_WAIT_UNTIL_ENV
store = Store(Path(sys.argv[1]))
lock = store.state_dir / 'operation-publication.lock'
with store._exclusive_lock(lock):
    print('held', flush=True)
    sys.stdin.readline()
    os.environ[LOCK_WAIT_UNTIL_ENV] = str(time.time() + 0.5)
print('done', flush=True)
"""
    child = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)  # fmt: skip
    try:
        assert child.stdout.readline().strip() == "held"
        original = lock.read_bytes()
        with store._lock_generation_guard(lock, deadline=time.monotonic() + 5, poll=0.01, what="test"):
            began = time.monotonic()
            try:
                stdout, stderr = child.communicate("release\n", timeout=3)
                elapsed = time.monotonic() - began
                timed_out = False
            except subprocess.TimeoutExpired:
                timed_out = True
            assert lock.read_bytes() == original
        if timed_out:
            stdout, stderr = child.communicate(timeout=15)
        assert not timed_out and elapsed < 3
        assert child.returncode == 0 and stdout.strip() == "done", stderr
        with store._exclusive_lock(lock, timeout=3):
            assert lock.exists()
        assert not lock.exists()
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()


class Clock:
    def __init__(self, tick=0):
        self.now, self.tick, self.sleeps = 0.0, tick, []

    def monotonic(self):
        self.now += self.tick
        return self.now

    def sleep(self, duration):
        self.sleeps.append(duration)
        self.now += duration
        assert len(self.sleeps) < 100


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha"])
    lock = store.state_dir / "operation-publication.lock"
    with store._lock_generation_guard(lock, deadline=time.monotonic() + 5, poll=0.01, what="test"):
        pass
    clock = Clock()
    monkeypatch.setattr(store_mod.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(store_mod.time, "sleep", clock.sleep)
    return store, lock, clock


def test_denied_guard_open_wait_is_clamped_and_remains_an_error(setup, monkeypatch):
    store, lock, clock = setup
    guard = lock.with_name(f".{lock.name}.generation")
    real_open = store_mod.os.open

    def denied(path, *args):
        if str(path) == str(guard):
            raise PermissionError("simulated denial")
        return real_open(path, *args)

    monkeypatch.setattr(store_mod.os, "open", denied)
    with pytest.raises(TimeoutError, match="could not open"):
        with store._lock_generation_guard(lock, deadline=0.025, poll=0.1, what="test"):
            pass
    assert clock.sleeps == pytest.approx([0.025]) and clock.now <= 0.025


@pytest.mark.parametrize("what", ["test", "retirement/message publication"])
@pytest.mark.parametrize("deadline", [0.0, 0.025, 0.075])
def test_guard_polling_never_sleeps_past_deadline(setup, monkeypatch, what, deadline):
    store, lock, clock = setup
    calls = []
    monkeypatch.setattr(store_mod, "_try_acquire_file_lock", lambda fd: calls.append(fd) and False)
    with pytest.raises(LockContention):
        with store._lock_generation_guard(lock, deadline=deadline, poll=0.1, what=what):
            pass
    expected = [deadline] if deadline else []
    if what == "retirement/message publication" and deadline > 0.04:
        expected = [0.04, deadline - 0.04]
    assert clock.sleeps == pytest.approx(expected) and clock.now <= deadline
    if not deadline:
        assert len(calls) == 1


def test_disappearing_guard_open_checks_deadline(setup, monkeypatch):
    store, lock, clock = setup
    clock.tick = 0.01
    calls = []

    def vanished(*args):
        calls.append(1)
        assert len(calls) < 10
        raise FileNotFoundError("simulated race")

    monkeypatch.setattr(store_mod, "_open_existing_lock_file", vanished)
    with pytest.raises(LockContention):
        with store._lock_generation_guard(lock, deadline=0.025, poll=0.1, what="test"):
            pass
    assert len(calls) <= 3


@pytest.mark.parametrize("deadline, expected", [(0.025, [0.01, 0.01, 0.005]), (0, [])])
def test_marker_removal_respects_deadline_and_tries_once(setup, monkeypatch, deadline, expected):
    store, lock, clock = setup
    monkeypatch.setattr(store_mod.time, "time", lambda: 1000 + clock.now)
    monkeypatch.setenv(store_mod.LOCK_WAIT_UNTIL_ENV, str(1000 + deadline))
    lock.write_text("owned", encoding="utf-8")
    identity = os.lstat(lock)
    calls = []

    def denied(*args):
        calls.append(1)
        raise PermissionError("simulated denial")

    monkeypatch.setattr(store_mod, "_unlink_if_same_file", denied)
    with pytest.raises(OSError, match="could not release"):
        store._release_owned_marker(lock, identity, deadline=2, poll=0.1, what="test")
    assert clock.sleeps == pytest.approx(expected)
    assert len(calls) == len(expected) + 1 and lock.exists()


def test_stranded_warning_names_marker_and_owner(setup, monkeypatch, caplog):
    store, lock, _clock = setup
    real = store._release_owned_marker

    def busy(*args, **kwargs):
        raise LockContention("busy", what="test", lock_file=lock.name)

    monkeypatch.setattr(store, "_release_owned_marker", busy)
    with caplog.at_level(logging.WARNING), store._exclusive_lock(lock):
        pass
    assert str(lock) in caplog.text and str(os.getpid()) in caplog.text
    monkeypatch.setattr(store, "_release_owned_marker", real)
    with store._exclusive_lock(lock):
        pass


def test_no_caller_limit_preserves_marker_removal_retry(setup, monkeypatch):
    store, lock, clock = setup
    monkeypatch.delenv(store_mod.LOCK_WAIT_UNTIL_ENV, raising=False)
    real = store_mod._unlink_if_same_file
    calls = []

    def retry(path, identity):
        calls.append(1)
        if len(calls) <= 6:
            raise PermissionError("simulated sharing violation")
        return real(path, identity)

    with store._exclusive_lock(lock, timeout=0.05):
        monkeypatch.setattr(store_mod, "_unlink_if_same_file", retry)
    assert len(calls) == 7 and clock.now == pytest.approx(0.06)
    assert not lock.exists()


def test_removal_failure_logs_owner_and_still_raises(setup, monkeypatch, caplog):
    store, lock, clock = setup
    monkeypatch.setattr(store_mod.time, "time", lambda: 1000 + clock.now)
    monkeypatch.setenv(store_mod.LOCK_WAIT_UNTIL_ENV, "1000")

    def denied(*args):
        raise PermissionError("simulated sharing violation")

    with (
        monkeypatch.context() as patch,
        caplog.at_level(logging.WARNING),
        pytest.raises(OSError, match="could not release"),
    ):
        with store._exclusive_lock(lock, timeout=0.05):
            patch.setattr(store_mod, "_unlink_if_same_file", denied)
    assert lock.exists() and str(lock) in caplog.text and str(os.getpid()) in caplog.text
    assert sum("marker left behind" in r.getMessage() for r in caplog.records) == 1
    assert store_mod._stranded_key(lock) in store_mod._STRANDED_MARKERS
    assert store.complete_stranded_lock_releases() == 1 and not lock.exists()


def test_guard_open_timeout_logs_marker_and_owner(setup, monkeypatch, caplog):
    store, lock, _clock = setup
    guard = lock.with_name(f".{lock.name}.generation")
    real_open = store_mod.os.open
    attempts = []

    def denied(path, *args):
        if str(path) == str(guard):
            attempts.append(1)
            raise PermissionError("simulated guard denial")
        return real_open(path, *args)

    with caplog.at_level(logging.WARNING):  # the work is done, so this is no error (#1184)
        with store._exclusive_lock(lock, timeout=0.025):
            monkeypatch.setattr(store_mod.os, "open", denied)
    assert attempts and lock.exists()
    assert str(lock) in caplog.text and str(os.getpid()) in caplog.text
    assert "marker left behind" in caplog.text and "could not open" in caplog.text


@pytest.mark.parametrize("wait", [0, 0.025])
def test_denied_renamed_copy_delete_does_not_claim_lock_left_behind(setup, monkeypatch, caplog, wait):
    store, lock, clock = setup
    monkeypatch.setattr(store_mod.time, "time", lambda: 1000 + clock.now)
    monkeypatch.setenv(store_mod.LOCK_WAIT_UNTIL_ENV, str(1000 + wait))
    real_unlink = store_mod.os.unlink
    refused = []

    def deny_copy(path, *args, **kwargs):
        if str(path).endswith(".unlink"):
            refused.append(str(path))
            raise PermissionError("simulated copy deletion denial")
        return real_unlink(path, *args, **kwargs)

    with caplog.at_level(logging.WARNING), pytest.raises(OSError, match="could not release"):
        with store._exclusive_lock(lock, timeout=0.05):
            monkeypatch.setattr(store_mod.os, "unlink", deny_copy)
    assert len(refused) == 1 and not lock.exists()
    assert str(lock) in caplog.text and refused[0] in caplog.text
    assert "renamed copy" in caplog.text and "this lock is released" in caplog.text
    assert "marker left behind" not in caplog.text
    assert len(caplog.records) == 1
