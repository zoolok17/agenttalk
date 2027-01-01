"""A stopped direct write must leave one complete version for a person to use."""

import json
import os
from pathlib import Path

import pytest

from agenttalk import _atomic, lanes


@pytest.fixture(params=["lanes", "settings"])
def record(store, request):
    if request.param == "lanes":
        path = lanes.lanes_path(store)
        path.write_bytes(b'{"lanes": {}}')
        new = {"lanes": {"one": {"title": "café"}}}
        return path, new, lambda: lanes.save_lanes(store, new), lambda: lanes.load_lanes(store)
    new = {**store.load_config(), "agents": ["alpha", "beta", "gamma"]}
    return store.config_path, new, lambda: store._write_config(new), store.load_config


def interrupt(monkeypatch, target):
    def open_file(path, *args, **kwargs):
        stream = open(path, *args, **kwargs)
        if Path(path) == target and stream.writable():
            write = stream.write

            def stop(text):
                write(text[:len(text) // 2])
                raise OSError("write stopped")

            stream.write = stop
        return stream

    monkeypatch.setattr(_atomic, "open", open_file, raising=False)


@pytest.mark.parametrize("already_blocked", [False, True])
def test_cut_off_real_file_leaves_complete_copy(record, monkeypatch, already_blocked):
    path, new, save, read = record
    copy = path.with_suffix(".json.recover")
    previous = path.read_bytes()
    replace = _atomic._replace_with_retry

    def block(source, destination):
        if destination == path:
            raise PermissionError("replace blocked")
        replace(source, destination)

    monkeypatch.setattr(_atomic, "_is_windows", lambda: True)
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", already_blocked)
    monkeypatch.setattr(_atomic, "_replace_with_retry", block)
    interrupt(monkeypatch, path)
    with pytest.raises(OSError, match="write stopped"):
        save()
    cut = path.read_bytes()
    assert cut and cut != previous
    with pytest.raises(ValueError) as error:
        read()
    assert copy.is_file()
    assert json.loads(copy.read_bytes()) == new
    assert copy.read_bytes().startswith(cut)
    assert copy.name in str(error.value)
    assert f"copy it over {path.name}" in str(error.value)
    assert path.read_bytes() == cut


def test_cut_off_copy_leaves_original_untouched(record, monkeypatch):
    path, _, save, read = record
    copy = path.with_suffix(".json.recover")
    previous = path.read_bytes()
    copy.write_bytes(previous)
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", True)
    interrupt(monkeypatch, copy)
    with pytest.raises(OSError, match="write stopped"):
        save()
    assert path.read_bytes() == previous
    assert read() == json.loads(previous)
    assert copy.read_bytes()
    path.write_bytes(b"{")
    with pytest.raises(ValueError) as error:
        read()
    assert copy.name not in str(error.value)


@pytest.mark.parametrize("invalid", [b"", b"\xff", b"{}", b"[]", b"[" * 5000])
def test_bad_copy_never_recommended(record, invalid):
    path, _, _, read = record
    copy = path.with_suffix(".json.recover")
    copy.write_bytes(invalid)
    path.write_bytes(b"{")
    with pytest.raises(ValueError) as error:
        read()
    assert copy.name not in str(error.value)


def test_leftover_copy_is_ignored_and_can_be_reused(record, monkeypatch):
    path, new, save, read = record
    copy = path.with_suffix(".json.recover")
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", True)
    previous = path.read_bytes()
    save()
    assert path.read_bytes() == copy.read_bytes()
    copy.write_bytes(previous + b" " * 1000)
    assert read() == new
    save()
    assert path.read_bytes() == copy.read_bytes()


def test_ordinary_replace_needs_no_copy(record, monkeypatch):
    path, new, save, read = record
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", False)
    save()
    assert read() == new
    assert not path.with_suffix(".json.recover").exists()


def test_init_and_reset_update_only_the_settings_copy(store, monkeypatch):
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", True)
    copy = store.dir / "config.json.recover"
    store.init(["alpha", "beta"], force=True)
    first = copy.read_bytes()
    assert first == store.config_path.read_bytes()
    store.reset(archive=True)
    assert first != copy.read_bytes() == store.config_path.read_bytes()
    assert list(store.dir.rglob("*.recover")) == [copy]


def test_a_reset_that_saves_a_missing_session_number_leaves_a_complete_copy(store, monkeypatch):
    """The reset saves a made-up number before it moves anything (#1215): a stop there may not cost the settings."""
    settings = json.loads(store.config_path.read_bytes())
    del settings["session_id"]
    store.config_path.write_text(json.dumps(settings), encoding="utf-8")
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", True)
    interrupt(monkeypatch, store.config_path)
    with pytest.raises(OSError, match="write stopped"):
        store.reset()
    with pytest.raises(ValueError, match=r"config\.json\.recover"):
        store.load_config()
    saved = json.loads((store.dir / "config.json.recover").read_bytes())
    assert saved.pop("session_id") and saved == settings
    assert store.messages_dir.is_dir() and not (store.dir / "archived").exists()


def test_failed_copy_flush_preserves_original(record, monkeypatch):
    path, _, save, _ = record
    before = path.read_bytes()
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", True)
    sync = os.fsync
    copy = path.with_suffix(".json.recover")

    def fail_for_copy(fd):
        if copy.exists() and os.path.samestat(copy.stat(), os.fstat(fd)):
            raise OSError("sync failed")
        sync(fd)

    monkeypatch.setattr(os, "fsync", fail_for_copy)
    with pytest.raises(OSError, match="sync failed"):
        save()
    assert before == path.read_bytes()


@pytest.mark.parametrize("symbolic", [False, True])
def test_linked_copy_is_neither_written_nor_suggested(record, store, monkeypatch, symbolic):
    path, _, save, read = record
    previous = path.read_bytes()
    outside = store.root / "other"
    outside.write_bytes(previous)
    copy = path.with_suffix(".json.recover")
    try:
        (copy.symlink_to if symbolic else copy.hardlink_to)(outside)
    except OSError as exc:
        pytest.skip(f"Cannot create link here: {exc}")
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", True)
    with pytest.raises(OSError):
        save()
    assert outside.read_bytes() == path.read_bytes() == previous
    path.write_bytes(b"{")
    with pytest.raises(ValueError) as error:
        read()
    assert copy.name not in str(error.value)
