"""The link count may be unavailable and the sign-in can change during a pass."""

import os
from pathlib import Path

import pytest

from agenttalk import recovery
from test_recovery import _store

SECRET = b"invented-1347-more-sign-in"


def fixtures(tmp_path):
    store = _store(tmp_path / "project")
    auth = store.dir / "codex-home" / "alpha" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_bytes(SECRET)
    alias = store.dir / "state" / "alias.json"
    os.link(auth, alias)
    return store, auth, alias


def check_safe(result):
    assert "config.json" in result.files
    assert "state/alias.json" not in result.files
    assert all(SECRET not in p.read_bytes() for p in result.destination.rglob("*") if p.is_file())


@pytest.mark.parametrize("names", [None, 0])
def test_unknown_name_count_with_valid_number_still_hides_alias(tmp_path, monkeypatch, names):
    store, auth, alias = fixtures(tmp_path)
    real = recovery._identity
    def identity(path):
        value = real(path)
        return (value[0], names, value[2], value[3]) if Path(path) == auth else value
    monkeypatch.setattr(recovery, "_identity", identity)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    check_safe(result)


def test_secret_changed_during_comparison_restarts_the_pass(tmp_path, monkeypatch):
    store, auth, alias = fixtures(tmp_path)
    real = recovery._identity
    reads = 0
    def identity(path):
        nonlocal reads
        if Path(path) == auth:
            reads += 1
            if reads == 3:
                auth.write_bytes(SECRET + b" changed")
        return real(path)
    monkeypatch.setattr(recovery, "_identity", identity)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert reads >= 4
    check_safe(result)
