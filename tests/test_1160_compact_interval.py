"""A stopped automatic cleanup is throttled without recording a completion."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def damaged_store(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    messages = [store.send(sender="alice", recipient="bob", body=str(i)) for i in range(6)]
    for agent in ("alice", "bob"):
        store.set_cursor(agent, messages[-1].id)
    path = store.messages_dir / f"{messages[4].id}.json"
    path.write_text("{", encoding="utf-8")
    cfg = json.loads(store.config_path.read_text(encoding="utf-8"))
    cfg["compact"] = {
        "enabled": True,
        "trigger_threshold": 1,
        "keep_count": 2,
        "keep_age_days": 0,
        "min_interval_seconds": 3600,
    }
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    return store, path


def test_stopped_waits_are_throttled_and_expire(damaged_store, monkeypatch, capsys):
    store, path = damaged_store
    count = 0
    original = cli._run_compaction

    def run(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_run_compaction", run)
    now = time.time()
    for offset in range(5):
        cli._maybe_auto_compact(store, now_epoch=now + offset)
    err = capsys.readouterr().err
    assert count == 1
    assert len(err.splitlines()) == 1 and path.name in err and "auto-compacted 0" in err
    assert store.read_compact_stamp() is None
    os.utime(store.state_dir / "compact.json", (now - 3601, now - 3601))
    cli._maybe_auto_compact(store, now_epoch=now)
    assert count == 2


def test_five_wait_commands_scan_and_warn_once(damaged_store, monkeypatch, capsys):
    store, path = damaged_store
    count = 0
    original = cli._run_compaction

    def run(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_run_compaction", run)
    for _ in range(5):
        cli.main(["--root", str(store.root), "wait", "--for", "bob", "--timeout", "0.01", "--grace", "0", "--quiet"])
    err = capsys.readouterr().err
    assert count == 1
    assert len(err.splitlines()) == 1 and path.name in err


def test_slow_failed_wait_starts_interval_after_scan(damaged_store, monkeypatch, capsys):
    # A wait that began more than one interval ago stands for an attempt slower than the interval.
    store, path = damaged_store
    original = cli._run_compaction
    attempts, ended = [], []

    def scan(*args, **kwargs):
        attempts.append(1)
        result = original(*args, **kwargs)
        time.sleep(0.2)  # the scan takes time: the wait must start after it, not when it began
        ended.append(time.time())
        return result

    monkeypatch.setattr(cli, "_run_compaction", scan)
    cli._maybe_auto_compact(store, now_epoch=time.time() - 3601)
    cli._maybe_auto_compact(store, now_epoch=time.time())
    assert len(attempts) == 1
    assert (store.state_dir / "compact.json").stat().st_mtime >= ended[0] - 0.05
    assert path.name in capsys.readouterr().err


def test_failed_wait_is_throttled_when_stderr_is_unavailable(damaged_store, monkeypatch):
    store, _ = damaged_store
    original = cli._run_compaction
    attempts = []

    def scan(*args, **kwargs):
        attempts.append(1)
        return original(*args, **kwargs)

    class BrokenStderr:
        def write(self, text):
            raise OSError("stderr unavailable")

    monkeypatch.setattr(cli, "_run_compaction", scan)
    with monkeypatch.context() as fault:
        fault.setattr(cli.sys, "stderr", BrokenStderr())
        for _ in range(3):
            cli.main(
                ["--root", str(store.root), "wait", "--for", "bob", "--timeout", "0.01", "--grace", "0", "--quiet"]
            )
    assert len(attempts) == 1
    assert (store.state_dir / "compact.json").exists()


def test_stopped_run_keeps_previous_completion_and_reports_partial_count(damaged_store, monkeypatch, capsys):
    store, path = damaged_store
    now = time.time()
    previous = {"at_epoch": now - 7200, "archived": 7}
    store.write_compact_stamp(previous)
    os.utime(store.state_dir / "compact.json", (now - 7200, now - 7200))
    original = store.archive_messages_batched
    move = store.archive_messages_below
    saved = path.read_bytes()
    path.unlink()
    calls = []

    def corrupt_after_first(*args, **kwargs):
        records = move(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            path.write_bytes(saved)
        return records

    monkeypatch.setattr(store, "archive_messages_below", corrupt_after_first)
    monkeypatch.setattr(
        store, "archive_messages_batched", lambda f, dry_run: original(f, dry_run=dry_run, batch_size=2)
    )
    cli._maybe_auto_compact(store, now_epoch=now)
    assert "auto-compacted 2 message(s)" in capsys.readouterr().err
    assert store.read_compact_stamp() == previous
    cli._maybe_auto_compact(store, now_epoch=now + 1)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("action", ["prune", "compact"])
def test_repair_or_manual_compact_rearms_auto(damaged_store, monkeypatch, capsys, action):
    store, _ = damaged_store
    count = 0
    original = cli._run_compaction

    def run(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_run_compaction", run)
    now = time.time()
    cli._maybe_auto_compact(store, now_epoch=now)
    cli._maybe_auto_compact(store, now_epoch=now + 0.5)
    assert count == 1
    args = ["prune", "--invalid"] if action == "prune" else ["compact"]
    assert cli.main(["--root", str(store.root), *args]) == 0
    before = count
    cli._maybe_auto_compact(store, now_epoch=now + 1)
    assert count == before + 1


def test_manual_dry_run_preserves_stopped_wait(damaged_store, monkeypatch, capsys):
    store, path = damaged_store
    calls = []
    original = cli._run_compaction

    def run(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_run_compaction", run)
    now = time.time()
    cli._maybe_auto_compact(store, now_epoch=now)
    assert path.name in capsys.readouterr().err
    cli._maybe_auto_compact(store, now_epoch=now + 1)
    assert len(calls) == 1
    assert cli.main(["--root", str(store.root), "compact", "--dry-run"]) == 0
    capsys.readouterr()
    cli._maybe_auto_compact(store, now_epoch=now + 2)
    assert len(calls) == 2  # The automatic run and the preview only.
    assert capsys.readouterr().err == ""


def test_completed_manual_compact_starts_wait(damaged_store, monkeypatch, capsys):
    store, path = damaged_store
    path.unlink()
    calls = []
    original = cli._run_compaction

    def run(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_run_compaction", run)
    assert cli.main(["--root", str(store.root), "compact"]) == 0
    assert store.read_compact_stamp() is not None
    capsys.readouterr()
    cli._maybe_auto_compact(store, now_epoch=time.time() + 1)
    assert len(calls) == 1
    assert capsys.readouterr().err == ""


def test_future_stamp_does_not_prevent_auto_compact(damaged_store, capsys):
    store, path = damaged_store
    now = time.time()
    store.write_compact_stamp({})
    os.utime(store.state_dir / "compact.json", (now + 7200, now + 7200))
    cli._maybe_auto_compact(store, now_epoch=now)
    assert path.name in capsys.readouterr().err


def test_wait_holds_when_clock_and_stamp_are_the_same_instant(damaged_store, monkeypatch):
    # One instant, rounded two ways: the file's float reading lands just above the clock's.
    # Both readings are fixed here, so neither the disk nor this Python's rounding decides them.
    store, _ = damaged_store
    stamp = store.state_dir / "compact.json"
    instant = 1_700_000_000_000_000_600
    reading = SimpleNamespace(st_mtime=1700000000.0000007, st_mtime_ns=instant)
    real_stat = Path.stat
    calls = []
    idle = {"reason": None, "archived": []}
    monkeypatch.setattr(cli, "_run_compaction", lambda *args, **kwargs: calls.append(1) or idle)
    monkeypatch.setattr(Path, "stat", lambda path, **kw: reading if path == stamp else real_stat(path, **kw))
    monkeypatch.setattr(cli.time, "time", lambda: 1700000000.0000005)
    monkeypatch.setattr(cli.time, "time_ns", lambda: instant)
    cli._maybe_auto_compact(store, now_epoch=1700000000.0000005)
    assert calls == []
