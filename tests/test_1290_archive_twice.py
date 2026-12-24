"""A clean-up never puts the same message into the archive twice (#1290)."""

import errno
import os
import stat
from pathlib import Path

import pytest

from agenttalk import cli, store as store_mod
from agenttalk import threads as th
from agenttalk.envelope_snapshot import SnapshotService
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    sent = store.send(sender="alice", recipient="bob", kind="question", body="old", meta={"request_id": "q-1"})
    live = store.messages_dir / f"{sent.id}.json"
    return store, sent, live, store.compacted_dir / live.name


def _clean(store):
    return store.archive_messages_below("9")


def _copies(store):
    return sorted(p.name for p in store.compacted_dir.glob("*"))


def _two_drives(monkeypatch, store):
    """The archive cannot be reached in one step, as on another drive."""
    real = os.rename

    def rename(src, dst, *args, **kwargs):
        if Path(dst).parent == store.compacted_dir:
            raise OSError(errno.EXDEV, "other drive", str(src))
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", rename)


def _refuse_removal(monkeypatch, target, fault=None):
    """Removing ``target`` is refused; with no ``fault`` only while it is read-only, as Windows does."""
    real = os.unlink

    def unlink(path, *args, **kwargs):
        if Path(path) == target and (fault or not os.stat(path).st_mode & stat.S_IWUSR):
            raise fault or PermissionError(errno.EACCES, "removal refused", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)


def test_a_read_only_message_leaves_no_copy_however_often_the_cleanup_runs(bus, monkeypatch):
    store, _sent, live, _dst = bus
    _two_drives(monkeypatch, store)
    _refuse_removal(monkeypatch, live)
    live.chmod(stat.S_IRUSR)
    try:
        for _ in range(3):
            with pytest.raises(OSError) as failed:
                _clean(store)
        assert live.exists() and _copies(store) == []
        assert live.name in str(failed.value) and "moving it to the archive" in str(failed.value)
    finally:
        live.chmod(stat.S_IRUSR | stat.S_IWUSR)


def test_a_stop_between_copy_and_removal_does_not_double_the_message(bus, monkeypatch):
    store, sent, live, dst = bus
    with monkeypatch.context() as cut:
        _two_drives(cut, store)
        _refuse_removal(cut, live, KeyboardInterrupt())
        with pytest.raises(KeyboardInterrupt):
            _clean(store)
    assert live.exists() and dst.read_bytes() == live.read_bytes()
    rows = th.derive_threads(store.valid_messages(), agent="bob", cursor="")
    assert [r.request_id for r in rows] == ["q-1"]

    assert [r["to"] for r in _clean(store)] == [str(dst)]
    assert not live.exists() and _copies(store) == [live.name]
    assert th.derive_threads(store.valid_messages(), agent="bob", cursor="") == []
    dashboard = SnapshotService(store)
    assert dashboard.refresh()
    seen = dashboard.current.envelopes + dashboard.current.archives
    assert [e.id for e in seen] == [sent.id]


def test_other_content_under_the_same_name_is_kept_beside_it(bus):
    store, _sent, live, dst = bus
    body = live.read_bytes()
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b"something else")
    _clean(store)
    assert dst.read_bytes() == b"something else" and not live.exists()
    assert sorted(p.read_bytes() for p in dst.parent.iterdir()) == sorted([b"something else", body])


def test_an_equal_copy_under_a_dated_name_is_found(bus):
    store, _sent, live, dst = bus
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b"something else")
    dated = dst.parent / f"{live.name}.2026-01-01T00-00-00Z"
    dated.write_bytes(live.read_bytes())
    _clean(store)
    assert not live.exists() and len(_copies(store)) == 2


def test_the_original_is_never_removed_when_the_copy_is_the_same_file(bus):
    store, _sent, live, dst = bus
    body = live.read_bytes()
    dst.parent.mkdir(parents=True)
    os.link(live, dst)
    _clean(store)
    assert dst.read_bytes() == body and len(_copies(store)) == 2


def _old_note(tmp_path):
    """A store whose one message both agents have read, so the command may archive it."""
    store = Store(tmp_path / "note")
    store.root.mkdir()
    store.init(["alice", "bob"])
    sent = store.send(sender="alice", recipient="bob", body="old")
    newer = store.send(sender="alice", recipient="bob", body="newer")     # what both have read up to stays
    for agent in ("alice", "bob"):
        store.set_cursor(agent, newer.id)
    live = store.messages_dir / f"{sent.id}.json"
    return store, live, store.compacted_dir / live.name


def _compact(store):
    return cli.main(["--root", str(store.root), "compact", "--keep-count", "0", "--keep-age-days", "0"])


@pytest.mark.parametrize("archived_already", [True, False])
def test_the_command_names_the_message_and_the_step(tmp_path, monkeypatch, capsys, archived_already):
    store, live, dst = _old_note(tmp_path)
    if archived_already:
        dst.parent.mkdir(parents=True)
        dst.write_bytes(live.read_bytes())
        step = "removing the original (the archive already holds it)"
    else:
        _two_drives(monkeypatch, store)
        step = "moving it to the archive"
    _refuse_removal(monkeypatch, live, PermissionError(errno.EACCES, "removal refused", str(live)))
    for _ in range(2):
        assert _compact(store) == 2
        assert f"could not archive {live.name}: {step} failed: removal refused." in capsys.readouterr().err
    assert live.exists() and _copies(store) == ([live.name] if archived_already else [])


@pytest.mark.parametrize("written", [b"", b"cut"])
def test_a_copy_that_does_not_read_back_equal_is_taken_back(bus, monkeypatch, written):
    store, _sent, live, _dst = bus
    _two_drives(monkeypatch, store)
    monkeypatch.setattr(store_mod.shutil, "copyfile", lambda src, dst: Path(dst).write_bytes(written))
    with pytest.raises(OSError):
        _clean(store)
    assert live.exists() and _copies(store) == []
