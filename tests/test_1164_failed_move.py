"""Failed automatic moves retain progress and respect the retry interval."""

import json
import os
import time
from pathlib import Path

import pytest

from agenttalk import cli, store as store_mod
from agenttalk.store import Store


@pytest.fixture
def ready_store(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    messages = [store.send(sender="alice", recipient="bob", body=str(i)) for i in range(8)]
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


@pytest.mark.parametrize("failed_index", [1, 3])
def test_failed_move_warns_once_keeps_partial_progress_and_retries(ready_store, monkeypatch, capsys, failed_index):
    store, messages = ready_store
    previous = {"at_epoch": 1, "archived": 9}
    store.write_compact_stamp(previous)
    os.utime(store.state_dir / "compact.json", (1, 1))
    failed = store.messages_dir / f"{messages[failed_index].id}.json"
    original_move = store_mod.move_one_file
    original_batch = Store.archive_messages_batched
    attempts = []
    blocked = [True]

    def move(src, dst):
        if Path(src) == failed and blocked[0]:
            attempts.append(src)
            raise PermissionError(13, "move refused", src)
        return original_move(src, dst)

    def small_batches(self, floor_fn, *, dry_run=False, batch_size=200):
        return original_batch(self, floor_fn, dry_run=dry_run, batch_size=2)

    monkeypatch.setattr(store_mod, "move_one_file", move)
    monkeypatch.setattr(Store, "archive_messages_batched", small_batches)
    for _ in range(3):
        cli.main(["--root", str(store.root), "wait", "--for", "bob", "--timeout", "0.01", "--grace", "0", "--quiet"])
    err = capsys.readouterr().err
    assert len(attempts) == 1
    assert len(err.splitlines()) == 1
    assert failed.name in err and "move refused" in err and f"auto-compacted {failed_index} message(s)" in err
    assert failed.exists()
    assert store.read_compact_stamp() == previous
    assert len(list(store.compacted_dir.iterdir())) == failed_index
    blocked[0] = False
    past = time.time() - 3601
    os.utime(store.state_dir / "compact.json", (past, past))
    cli._maybe_auto_compact(store, now_epoch=time.time())
    assert not failed.exists()
    assert store.read_compact_stamp() != previous


def test_manual_compact_still_reports_original_move_error(ready_store, monkeypatch, capsys):
    store, _ = ready_store

    def fail(src, dst):
        raise PermissionError(13, "move refused", src)

    monkeypatch.setattr(store_mod, "move_one_file", fail)
    assert cli.main(["--root", str(store.root), "compact"]) == 2
    assert "move refused" in capsys.readouterr().err
    assert store.read_compact_stamp() is None


def test_failed_cooldown_write_is_reported(ready_store, monkeypatch, capsys):
    store, _ = ready_store
    original_utime = os.utime

    def fail_move(src, dst):
        raise OSError("move refused")

    def fail_stamp(path, *args, **kwargs):
        if Path(path) == store.state_dir / "compact.json":
            raise PermissionError(13, "stamp refused")
        return original_utime(path, *args, **kwargs)

    monkeypatch.setattr(store_mod, "move_one_file", fail_move)

    class CliOS:
        utime = staticmethod(fail_stamp)

        def __getattr__(self, name):
            return getattr(os, name)

    monkeypatch.setattr(cli, "os", CliOS())
    cli._maybe_auto_compact(store, now_epoch=time.time())
    err = capsys.readouterr().err
    assert "move refused" in err and "could not" in err and "wait" in err


def test_unexpected_move_exception_is_not_silent(ready_store, monkeypatch, capsys):
    store, _ = ready_store

    def fail(src, dst):
        raise RuntimeError("unexpected test error")

    monkeypatch.setattr(store_mod, "move_one_file", fail)
    cli._maybe_auto_compact(store, now_epoch=time.time())
    assert "RuntimeError" in capsys.readouterr().err
    assert store.read_compact_stamp() is None


def test_unavailable_stderr_does_not_break_wait(ready_store, monkeypatch):
    store, _ = ready_store

    def fail(src, dst):
        raise PermissionError(13, "move refused", src)

    class BrokenStderr:
        def write(self, text):
            raise OSError("stderr unavailable")

    monkeypatch.setattr(store_mod, "move_one_file", fail)
    with monkeypatch.context() as fault:
        fault.setattr(cli.sys, "stderr", BrokenStderr())
        cli._maybe_auto_compact(store, now_epoch=time.time())


def test_cleanup_completed_after_wait_started_is_not_repeated(ready_store, monkeypatch, capsys):
    store, _ = ready_store
    wait_started = time.time() - 10
    assert cli.main(["--root", str(store.root), "compact"]) == 0
    assert (store.state_dir / "compact.json").stat().st_mtime > wait_started
    capsys.readouterr()
    calls = []
    original = cli._run_compaction

    def run(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_run_compaction", run)
    cli._maybe_auto_compact(store, now_epoch=wait_started)
    assert calls == []
    assert capsys.readouterr().err == ""


def test_archive_folder_setup_failure_warns_once_and_waits(ready_store, monkeypatch, capsys):
    store, messages = ready_store
    store.compacted_dir.parent.mkdir(parents=True, exist_ok=True)
    store.compacted_dir.write_text("not a folder", encoding="utf-8")
    attempts = []
    original = cli._run_compaction

    def run(*args, **kwargs):
        attempts.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(cli, "_run_compaction", run)
    for _ in range(3):
        cli._maybe_auto_compact(store, now_epoch=time.time())
    err = capsys.readouterr().err
    assert len(attempts) == 1
    assert len(err.splitlines()) == 1
    assert "auto-compacted 0 message(s)" in err and messages[0].id in err
    assert "failed unexpectedly" not in err
    assert (store.state_dir / "compact.json").exists()
    assert all((store.messages_dir / f"{message.id}.json").exists() for message in messages)
