"""Only invented sign-in bytes are used in these backup identity tests."""

import os
from pathlib import Path

import pytest

from agenttalk import recovery
from test_recovery import _store

SECRET = b"invented-1347-sign-in-bytes"


def setup_store(tmp_path, *, alias=True):
    store = _store(tmp_path / "project", n_seed_messages=2)
    auth = store.dir / "codex-home" / "alpha" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_bytes(SECRET)
    other = store.dir / "state" / "needed.json"
    other.parent.mkdir(exist_ok=True)
    other.write_text("independent restore data", encoding="utf-8")
    second = store.dir / "state" / "second.json"
    if alias:
        os.link(auth, second)
    return store, auth, other, second


def assert_safe(result, other):
    assert all(SECRET not in p.read_bytes() for p in result.destination.rglob("*") if p.is_file())
    assert "config.json" in result.files
    assert "state/needed.json" in result.files
    assert (result.destination / "state" / "needed.json").read_bytes() == other.read_bytes()


@pytest.mark.parametrize("names", [2, None], ids=["multiple-names", "unknown-count"])
def test_unreadable_identity_for_linked_sign_in_stops_without_publishing(tmp_path, monkeypatch, names):
    store, auth, other, second = setup_store(tmp_path)
    real = recovery._identity
    monkeypatch.setattr(recovery, "_identity", lambda path: (None, names, 0, 0) if Path(path) == auth else real(path))
    backups = tmp_path / "backups"
    with pytest.raises(recovery.BackupLinkRefused) as exc:
        recovery.create_backup(store, dest_root=backups)
    message = str(exc.value).lower()
    assert "auth.json" in message and "name" in message and "do not delete it" in message and "remove" not in message
    assert not list(backups.rglob("manifest.json"))


def test_missing_identity_with_one_name_still_allows_a_safe_backup(tmp_path, monkeypatch):
    store, auth, other, second = setup_store(tmp_path, alias=False)
    real = recovery._identity
    monkeypatch.setattr(recovery, "_identity", lambda path: (None, 1, 0, 0) if Path(path) == auth else real(path))
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert_safe(result, other)
    assert result.secrets_left_out == 1


def test_constant_file_number_keeps_unrelated_restore_files(tmp_path, monkeypatch):
    store, auth, other, second = setup_store(tmp_path)
    real = recovery._identity
    def identity(path):
        found = real(path)
        return ((1, 42), 2, found[2], found[3]) if found else None
    monkeypatch.setattr(recovery, "_identity", identity)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert_safe(result, other)
    assert "state/second.json" not in result.files
    assert result.secrets_left_out == 2


@pytest.mark.parametrize("difference", ["size", "date", "names"])
def test_same_number_with_different_details_is_a_distinct_file(tmp_path, monkeypatch, difference):
    store, auth, other, second = setup_store(tmp_path)
    real = recovery._identity
    def identity(path):
        found = real(path)
        if not found:
            return None
        if Path(path) in (auth, second):
            return ((1, 42), 2, 100, 100)
        if Path(path) == other:
            return ((1, 42), 3 if difference == "names" else 2,
                    101 if difference == "size" else 100, 101 if difference == "date" else 100)
        return ((1, 42), 2, found[2], found[3])
    monkeypatch.setattr(recovery, "_identity", identity)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert_safe(result, other)
    assert "state/second.json" not in result.files
    assert result.secrets_left_out == 2


def test_a_secret_changed_since_first_look_is_checked_again(tmp_path, monkeypatch):
    store, auth, other, second = setup_store(tmp_path)
    real = recovery._identity
    changed = False

    def identity(path):
        nonlocal changed
        if Path(path) == second and not changed:
            auth.write_bytes(SECRET + b"-changed")
            changed = True
        return real(path)

    monkeypatch.setattr(recovery, "_identity", identity)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert changed
    assert_safe(result, other)
    assert result.secrets_left_out == 2


def test_changed_secret_does_not_hide_a_different_old_match(tmp_path, monkeypatch):
    store, auth, other, second = setup_store(tmp_path)
    other.write_bytes(b"x" * len(SECRET))
    old = auth.stat()
    os.utime(other, ns=(old.st_atime_ns, old.st_mtime_ns))
    another = store.dir / "state" / "needed-second.json"
    os.link(other, another)
    changed = False

    def identity(path):
        nonlocal changed
        if Path(path) == another and not changed:
            auth.write_bytes(SECRET + b"-changed")
            changed = True
        found = real(path)
        return ((1, 42), 2, found[2], found[3]) if found else None

    real = recovery._identity
    monkeypatch.setattr(recovery, "_identity", identity)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert changed
    assert_safe(result, other)
    assert "state/needed-second.json" in result.files
    assert result.secrets_left_out == 2


def test_unreadable_sign_in_stat_refuses_without_publishing(tmp_path, monkeypatch):
    store, auth, other, second = setup_store(tmp_path)
    real_stat = os.stat

    def stat_path(path, *args, **kwargs):
        if Path(path) == auth:
            raise PermissionError("invented unreadable file")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(recovery.os, "stat", stat_path)
    backups = tmp_path / "backups"
    with pytest.raises(recovery.BackupLinkRefused) as exc:
        recovery.create_backup(store, dest_root=backups)
    assert "auth.json" in str(exc.value) and "do not delete it" in str(exc.value).lower()
    assert not list(backups.rglob("manifest.json"))
