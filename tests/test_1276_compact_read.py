"""An unreadable message during the move must keep its whole conversation live."""

import errno
import json
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "alice", "bob"])
    return store


def conversation(store, kind, rid):
    meta = {"request_id": rid}
    if kind == "broadcast":
        store.set_role("lead", "lead")
        for seat in ("alice", "bob"):
            store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
        args = ["--root", str(store.root), "broadcast", "--from", "lead", "--all", "--kind", "task"]
        assert cli.main([*args, "--meta", f"request_id={rid}", "-m", "work", "--quiet"]) == 0
        for seat in ("alice", "bob"):
            store.send(
                sender=seat, recipient="lead", kind="task-response", body="done", meta={**meta, "status": "done"}
            )
    elif kind == "review":
        store.send(sender="lead", recipient="alice", kind="review-request", body="read", meta=meta)
        store.send(
            sender="alice", recipient="lead", kind="review-result", body="ok", meta={**meta, "status": "approved"}
        )
    else:
        store.send(sender="lead", recipient="alice", kind="task", body="work", meta=meta)
        if kind == "withdrawn":
            store.send(sender="lead", recipient="alice", kind="rescind", body="stop", meta=meta)
        else:
            store.send(
                sender="alice", recipient="lead", kind="task-response", body="ok", meta={**meta, "status": "done"}
            )
            store.send(sender="lead", recipient="alice", kind="note", body="thanks", meta=meta)
    return [m.id for m in store.valid_messages() if m.meta.get("request_id") == rid]


def finish(store):
    last = store.send(sender="lead", recipient="bob", kind="note", body="tail")
    for seat in store.load_config()["agents"]:
        store.set_cursor(seat, last.id)
    return last.id


def compact(store, *extra):
    assert cli.main(["--root", str(store.root), "compact", "--keep-count", "0", "--keep-age-days", "0", *extra]) == 0


def check_files(store, live, archived):
    assert sorted(p.stem for p in store.messages_dir.iterdir() if p.suffix == ".json") == sorted(live)
    assert sorted(p.stem for p in store.compacted_dir.iterdir()) == sorted(archived)


@contextmanager
def unreadable_during_move(monkeypatch, store, mid, fault):
    path = store.messages_dir / f"{mid}.json"
    move = Store.archive_messages_below
    attempts = []

    def blocked(self, *args, **kwargs):
        if fault == "lock":
            import msvcrt

            with path.open("r+b") as handle:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                with pytest.raises(OSError):
                    path.read_text(encoding="utf-8")
                attempts.append(path)
                return move(self, *args, **kwargs)
        read = Path.read_text

        def fail_once(file, *args, **kwargs):
            if file == path:
                attempts.append(file)
                if len(attempts) == fault:
                    raise PermissionError("busy")
            return read(file, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_text", fail_once)
            return move(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "archive_messages_below", blocked)
        yield attempts
    assert attempts


WINDOWS_LOCK = pytest.param("lock", marks=pytest.mark.skipif(os.name != "nt", reason="Windows"))


@pytest.mark.parametrize("fault", [1, 2, WINDOWS_LOCK])
@pytest.mark.parametrize("kind,index", [("task", 0), ("task", -1), ("broadcast", 1), ("review", 1), ("withdrawn", 0)])
def test_move_keeps_conversation_and_retries(team, capsys, monkeypatch, kind, index, fault):
    other = conversation(team, "review", "other")
    group = conversation(team, kind, "selected")
    if kind == "broadcast":
        assert len(group) == 4
    tail = finish(team)
    capsys.readouterr()
    with unreadable_during_move(monkeypatch, team, group[index], fault):
        compact(team)
    out = capsys.readouterr().out
    check_files(team, [*group, tail], other)
    assert "archived 2 message(s)" in out
    if kind == "withdrawn":
        assert "withdrawal" in out and "could not read" not in out
    else:
        assert "1 conversation" in out and out.count("could not read") == 1
    compact(team, "--json")
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == ""
    if kind == "withdrawn":
        check_files(team, [*group, tail], other)
    else:
        check_files(team, [tail], [*other, *group])


@pytest.mark.skipif(os.name != "nt", reason="Windows denies rename while a reader has the file open")
def test_refused_rename_never_leaves_two_copies(team):
    first, second = conversation(team, "review", "review")
    tail = finish(team)
    with (team.messages_dir / f"{second}.json").open("rb"):
        assert cli.main(["--root", str(team.root), "compact", "--keep-count", "0", "--keep-age-days", "0"]) == 2
    check_files(team, [second, tail], [first])
    compact(team)
    check_files(team, [tail], [first, second])


@pytest.fixture
def cross_disk_message(team, monkeypatch):
    message = team.send(sender="lead", recipient="alice", kind="note", body="archive me")
    tail = finish(team)
    source = team.messages_dir / f"{message.id}.json"
    rename = Path.rename

    def across_disks(src, dst):
        if src == source:
            raise OSError(errno.EXDEV, "different disks", src)
        return rename(src, dst)

    monkeypatch.setattr(Path, "rename", across_disks)
    return source, tail


def test_cross_disk_archive_preserves_message_and_time(team, cross_disk_message):
    source, tail = cross_disk_message
    contents = source.read_bytes()
    os.utime(source, (1000000000, 1000000000))
    compact(team)
    check_files(team, [tail], [source.stem])
    archived = team.compacted_dir / source.name
    assert archived.read_bytes() == contents
    assert archived.stat().st_mtime == 1000000000


@pytest.mark.parametrize("failure", ["delete", "copy"])
def test_cross_disk_failure_keeps_only_original_and_retries(team, cross_disk_message, monkeypatch, capsys, failure):
    source, tail = cross_disk_message
    contents = source.read_bytes()
    unlink = Path.unlink

    def refuse_delete(path, **kwargs):
        if path == source:
            raise PermissionError(errno.EACCES, "delete refused", path)
        return unlink(path, **kwargs)

    def partial_copy(src, dst):
        dst.write_bytes(contents[:10])
        raise OSError(errno.ENOSPC, "copy refused", dst)

    with monkeypatch.context() as fault:
        if failure == "delete":
            fault.setattr(Path, "unlink", refuse_delete)
        else:
            fault.setattr(shutil, "copy2", partial_copy)
        assert cli.main(["--root", str(team.root), "compact", "--keep-count", "0", "--keep-age-days", "0"]) == 2
    err = capsys.readouterr().err
    assert source.name in err and f"{failure} refused" in err
    check_files(team, [source.stem, tail], [])
    assert source.read_bytes() == contents
    compact(team)
    check_files(team, [tail], [source.stem])


def test_count_is_per_conversation_for_the_whole_run(team, monkeypatch, capsys):
    task = conversation(team, "task", "first")
    review = conversation(team, "review", "second")
    other = conversation(team, "review", "other")
    tail = finish(team)
    batched = Store.archive_messages_batched

    def single(self, floor_fn, **kwargs):
        return batched(self, floor_fn, batch_size=1, **kwargs)

    monkeypatch.setattr(Store, "archive_messages_batched", single)
    with (
        unreadable_during_move(monkeypatch, team, task[0], 1),
        unreadable_during_move(monkeypatch, team, task[1], 1),
        unreadable_during_move(monkeypatch, team, review[-1], 2),
    ):
        compact(team, "--json")
    result = json.loads(capsys.readouterr().out)
    assert result["reason"].count("2 conversations") == 1
    check_files(team, [*task, *review, tail], other)


@pytest.mark.parametrize("fault", [1, WINDOWS_LOCK])
def test_automatic_retry_waits_for_interval(team, monkeypatch, capsys, fault):
    group = conversation(team, "task", "first")
    other = conversation(team, "review", "other")
    tail = finish(team)
    cfg = team.load_config()
    cfg["compact"] = {
        "enabled": True, "trigger_threshold": 1, "keep_count": 0, "keep_age_days": 0, "min_interval_seconds": 600,
    }
    team.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    with unreadable_during_move(monkeypatch, team, group[0], fault) as attempts:
        cli._maybe_auto_compact(team, now_epoch=time.time())
        count = len(attempts)
        for _ in range(2):
            cli._maybe_auto_compact(team, now_epoch=time.time())
        assert len(attempts) == count
    check_files(team, [*group, tail], other)
    [line] = capsys.readouterr().err.splitlines()
    assert "1 conversation" in line and "auto-compacted 2 message(s)" in line
    os.utime(team.state_dir / "compact.json", (1, 1))
    cli._maybe_auto_compact(team, now_epoch=time.time())
    check_files(team, [tail], [*other, *group])
