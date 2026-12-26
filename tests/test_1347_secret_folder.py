"""A secret folder is listed completely, or the backup stops (#1347). Invented token bytes only.

``_dir_link`` makes a real symlink to a folder, and on Windows a junction.
"""

import os
from pathlib import Path

import pytest

from agenttalk import recovery
from test_recovery import _dir_link, _store

SECRET = b"invented-1347-secret-folder-token"


def _setup(tmp_path, *, linked):
    """A store with an agent's ``.sandbox-secrets``, either a plain folder or a link to a folder elsewhere."""
    store = _store(tmp_path / "project")
    home = store.dir / "codex-home" / "alpha"
    home.mkdir(parents=True)
    secrets = home / ".sandbox-secrets"
    real = tmp_path / "elsewhere" if linked else secrets
    (real / "plain").mkdir(parents=True)
    (real / "plain" / "key.json").write_bytes(SECRET)
    if linked:
        _dir_link(secrets, real)
    os.link(real / "plain" / "key.json", store.dir / "state" / "key-alias.json")
    return store, secrets, real


def _inner_link(tmp_path, store, real):
    """A link inside the secret folder to a folder with a token, and a second name of that token in the store."""
    tokens = tmp_path / "tokens"
    tokens.mkdir()
    (tokens / "token.json").write_bytes(SECRET)
    _dir_link(real / "inner", tokens)
    os.link(tokens / "token.json", store.dir / "state" / "alias.json")


def _holding(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix()
                  for p in folder.rglob("*") if p.is_file() and SECRET in p.read_bytes())


def _stops(store, tmp_path, *named):
    backups = tmp_path / "backups"
    with pytest.raises(recovery.BackupLinkRefused) as error:
        recovery.create_backup(store, dest_root=backups)
    message = str(error.value)
    assert all(part in message for part in ("nothing was written", "Do not delete", *named)), message
    assert not list(backups.rglob("manifest.json")) and _holding(backups) == []


@pytest.mark.parametrize("linked", [True, False], ids=["linked secret folder", "plain secret folder"])
def test_a_link_to_a_folder_inside_a_secret_folder_stops_the_backup(tmp_path, linked):
    store, secrets, real = _setup(tmp_path, linked=linked)
    _inner_link(tmp_path, store, real)
    _stops(store, tmp_path, str(secrets / "inner"))


@pytest.mark.parametrize("linked", [True, False], ids=["linked secret folder", "plain secret folder"])
def test_a_folder_inside_a_secret_folder_that_may_not_be_read_stops_the_backup(tmp_path, monkeypatch, linked):
    store, secrets, _ = _setup(tmp_path, linked=linked)
    scandir = os.scandir

    def refuse_the_inner_folder(path="."):
        if not isinstance(path, int) and Path(path) == secrets / "plain":  # an int is an open folder (rmtree)
            raise PermissionError(13, "Permission denied", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refuse_the_inner_folder)
    if linked and os.name != "nt":
        _stops(store, tmp_path, str(secrets / "plain"))
        return
    # The listing of the store reads this folder itself (a plain folder, or a Windows junction) and stops there
    # with the system's message, which names the place.
    backups = tmp_path / "backups"
    with pytest.raises(PermissionError) as error:
        recovery.create_backup(store, dest_root=backups)
    assert Path(error.value.filename) == secrets / "plain"
    assert not list(backups.rglob("manifest.json")) and _holding(backups) == []


@pytest.mark.parametrize("linked", [True, False], ids=["linked secret folder", "plain secret folder"])
def test_a_secret_folder_without_inner_links_is_left_out_as_before(tmp_path, linked):
    store, _, _ = _setup(tmp_path, linked=linked)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert _holding(result.destination) == [] and "config.json" in result.files
    assert "state/key-alias.json" not in result.files
