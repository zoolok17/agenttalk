"""A linked sign-in with no file number must not leak through its target."""

import os
from pathlib import Path

import pytest

from agenttalk import recovery
from test_1272_backup_links import _model_links
from test_recovery import _store


def test_sign_in_link_into_store_without_file_number_is_not_published(tmp_path, monkeypatch):
    store = _store(tmp_path / "project")
    secret = b"invented-1347-symlink-sign-in"
    auth = store.dir / "codex-home" / "alpha" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_bytes(secret)
    target = store.dir / "state" / "ordinary.json"
    target.write_bytes(secret)
    _model_links(monkeypatch, {auth: "file"})
    identity = recovery._identity
    realpath = os.path.realpath

    def missing_number(path):
        value = identity(path)
        return (None, 1, value[2], value[3]) if Path(path) == auth else value

    monkeypatch.setattr(recovery, "_identity", missing_number)
    monkeypatch.setattr(recovery.os.path, "realpath", lambda path, *a, **k: str(target) if Path(path) == auth
                        else realpath(path, *a, **k))
    backups = tmp_path / "backups"
    with pytest.raises(recovery.BackupLinkRefused) as error:
        recovery.create_backup(store, dest_root=backups)
    assert "auth.json" in str(error.value) and "do not delete it" in str(error.value).lower()
    assert not list(backups.rglob("manifest.json"))
