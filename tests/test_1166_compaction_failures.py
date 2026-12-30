"""Automatic cleanup claims failed attempts and moves without unsafe copies."""

import contextlib
import errno
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from agenttalk import cli, store as store_mod
from agenttalk.store import Store


@pytest.fixture
def ready_store(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    messages = [store.send(sender="alice", recipient="bob", body=str(i)) for i in range(6)]
    for agent in ("alice", "bob"):
        store.set_cursor(agent, messages[-1].id)
    cfg = json.loads(store.config_path.read_text(encoding="utf-8"))
    cfg["compact"] = {
        "enabled": True,
        "trigger_threshold": 1,
        "keep_count": 2,
        "keep_age_days": 0,
        "min_interval_seconds": 3600,
    }
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    return store, messages


def end_the_interval(store):
    """The wait is measured with the real clock, so the last attempt is made older instead."""
    past = time.time() - 3601
    os.utime(store.state_dir / "compact.json", (past, past))


class OSProxy:
    def __getattr__(self, name):
        return getattr(os, name)


def test_directory_failure_is_throttled_and_explained(ready_store, monkeypatch, capsys):
    store, _ = ready_store
    scans = []
    original = store._scan_messages_with_paths
    archive = store.compacted_dir

    def scan(*args, **kwargs):
        scans.append(1)
        return original(*args, **kwargs)

    class RefusedDirectory(type(archive)):
        def mkdir(self, *args, **kwargs):
            raise PermissionError("archive folder refused")

    monkeypatch.setattr(Store, "compacted_dir", property(lambda self: RefusedDirectory(archive)))
    monkeypatch.setattr(store, "_scan_messages_with_paths", scan)
    now = time.time()
    cli._maybe_auto_compact(store, now_epoch=now)
    first_run_scans = len(scans)
    cli._maybe_auto_compact(store, now_epoch=now + 1)
    err = capsys.readouterr().err
    assert first_run_scans > 0
    assert len(scans) == first_run_scans
    assert len(err.splitlines()) == 1
    assert "archive folder refused" in err and "preparing the archive failed" in err  # the step, as #1290 words it


def test_broken_warning_still_claims_the_interval(ready_store, monkeypatch):
    store, _ = ready_store
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise OSError("archive unavailable")

    class BrokenStderr:
        def write(self, text):
            raise OSError("stderr unavailable")

    monkeypatch.setattr(store, "archive_messages_below", fail)
    now = time.time()
    with monkeypatch.context() as fault:
        fault.setattr(cli.sys, "stderr", BrokenStderr())
        cli._maybe_auto_compact(store, now_epoch=now)
        cli._maybe_auto_compact(store, now_epoch=now + 1)
    assert calls == [1]
    # Windows can give a file a time that is a fraction of a microsecond later than time.time().
    assert now <= (store.state_dir / "compact.json").stat().st_mtime <= time.time() + 0.001


def test_refused_rename_never_leaves_archive_copy_across_intervals(ready_store, monkeypatch, capsys):
    store, messages = ready_store
    source = store.messages_dir / f"{messages[0].id}.json"
    proxy = OSProxy()
    attempts = []

    def blocked(src, dst):
        if Path(src) == source:
            attempts.append(1)
            raise PermissionError(errno.EACCES, "file held open", src)
        return os.rename(src, dst)

    proxy.rename = blocked
    monkeypatch.setattr(store_mod, "os", proxy)
    with source.open("rb"):
        for _ in range(2):
            cli._maybe_auto_compact(store, now_epoch=time.time())
            cli._maybe_auto_compact(store, now_epoch=time.time())
            end_the_interval(store)
    assert source.exists()
    assert not list(store.compacted_dir.glob(source.name + "*"))
    assert attempts == [1, 1]
    assert len(capsys.readouterr().err.splitlines()) == 2


def test_failed_manual_move_clears_wait_but_preview_does_not(ready_store, monkeypatch, capsys):
    store, _ = ready_store
    stamp = store.state_dir / "compact.json"
    store.write_compact_stamp({"at_epoch": 10})
    now = time.time()
    os.utime(stamp, (now, now))
    proxy = OSProxy()

    def blocked(src, dst):
        if Path(src).parent == store.messages_dir:
            raise PermissionError(errno.EACCES, "file held open", src)
        return os.rename(src, dst)

    proxy.rename = blocked
    monkeypatch.setattr(store_mod, "os", proxy)
    assert cli.main(["--root", str(store.root), "compact", "--dry-run"]) == 0
    assert stamp.stat().st_mtime == pytest.approx(now, abs=0.01)
    assert cli.main(["--root", str(store.root), "compact"]) == 2
    assert "file held open" in capsys.readouterr().err
    assert stamp.stat().st_mtime == 0


def test_cross_device_move_falls_back_and_finishes(ready_store, monkeypatch):
    store, messages = ready_store
    proxy = OSProxy()
    attempts = []

    def cross_device(src, dst):
        attempts.append((src, dst))
        raise OSError(errno.EXDEV, "different filesystem")

    proxy.rename = cross_device
    monkeypatch.setattr(store_mod, "os", proxy)
    records = store.archive_messages_below(messages[-1].id)
    assert len(attempts) == len(records) > 0
    for record in records:
        assert not Path(record["from"]).exists()
        assert Path(record["to"]).exists()


def test_busy_lock_retries_each_interval_and_eventually_cleans(ready_store, monkeypatch, capsys):
    store, _ = ready_store
    attempts = []
    original = store._operation_turn

    @contextlib.contextmanager
    def busy_then_free(what):
        attempts.append(1)
        if len(attempts) <= 2:
            raise store_mod.LockContention("operation lock held")
        with original(what):
            yield

    monkeypatch.setattr(store, "_operation_turn", busy_then_free)
    now = time.time()
    for _ in range(2):
        cli._maybe_auto_compact(store, now_epoch=now)
        cli._maybe_auto_compact(store, now_epoch=now)
        end_the_interval(store)
    cli._maybe_auto_compact(store, now_epoch=now)
    err = capsys.readouterr().err
    assert len(attempts) == 3
    assert err.lower().count("busy") == 2
    assert "failed unexpectedly" not in err
    next_time = datetime.fromtimestamp(now + 3600, timezone.utc).strftime("%Y-%m-%d %H:%M")
    assert next_time in err
    # the clean-up runs again only when an agent starts to wait, so the time is the earliest one, not a promise
    assert err.count(f"not before {next_time}") == 2 and "next attempt" not in err
    assert store.read_compact_stamp() is not None
    assert any(store.compacted_dir.iterdir())


@pytest.mark.parametrize("failure", ["move", "busy", "folder", "stopped"])
def test_a_slow_failed_attempt_waits_from_when_it_ended(ready_store, monkeypatch, capsys, failure):
    """A failed or stopped attempt that takes longer than the interval still waits a whole interval afterwards:
    the wait counts from when the failure is recorded, not from when the wait began."""
    store, messages = ready_store
    stamp_path = store.state_dir / "compact.json"
    source = store.messages_dir / f"{messages[0].id}.json"
    calls = []

    def slow_attempt(*args, **kwargs):
        calls.append(1)
        past = time.time() - 3601  # the attempt outlasted the one-hour interval
        os.utime(stamp_path, (past, past))
        if failure == "busy":
            raise store_mod.LockContention("lock busy")
        if failure == "move":
            raise store_mod.CompactMoveError(source, PermissionError(errno.EACCES, "file held open"), [])
        if failure == "folder":
            raise OSError("archive folder could not be made")
        return {"archived": [], "reason": "stopped at a damaged file."}

    monkeypatch.setattr(cli, "_run_compaction", slow_attempt)
    cli._maybe_auto_compact(store, now_epoch=time.time())
    cli._maybe_auto_compact(store, now_epoch=time.time())
    assert calls == [1]
    assert len(capsys.readouterr().err.splitlines()) == 1


@pytest.mark.parametrize("failure", ["folder", "stopped"])
def test_a_wait_that_cannot_be_restarted_says_cleanup_may_retry(ready_store, monkeypatch, capsys, failure):
    """When the wait was claimed but cannot be restarted after the attempt, the warning says so."""
    store, _ = ready_store

    def attempt(*args, **kwargs):
        if failure == "folder":
            raise OSError("archive folder could not be made")
        return {"archived": [], "reason": "stopped at a damaged file."}

    monkeypatch.setattr(cli, "_run_compaction", attempt)
    monkeypatch.setattr(cli, "_restart_compact_wait", lambda stamp_path: False)
    cli._maybe_auto_compact(store, now_epoch=time.time())
    err = capsys.readouterr().err
    assert "could not set the automatic cleanup wait; it may retry immediately" in err
    assert len(err.splitlines()) == 2
