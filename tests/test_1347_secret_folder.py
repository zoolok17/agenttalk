"""A secret folder is listed completely, or the backup stops (#1347). Invented token bytes only.

``_dir_link`` makes a real symlink to a folder, and on Windows a junction.
"""

import os
import stat
import time
from pathlib import Path
from types import SimpleNamespace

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


class _AsJunction:
    """A folder link as Windows lists a junction: not a symbolic link, but a folder."""

    def __init__(self, entry):
        self.name, self.path = entry.name, entry.path

    def __fspath__(self):
        return self.path

    def is_symlink(self):
        return False

    def is_dir(self, follow_symlinks=True):
        return True

    def is_file(self, follow_symlinks=True):
        return False


class _Listing:
    """What ``os.scandir`` gives back: ``os.walk`` steps through it with ``next`` up to Python 3.13."""

    def __init__(self, entries):
        self._entries = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._entries)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _watch(monkeypatch, *junctions, limit=20.0):
    """Fail a listing that goes on past ``limit`` seconds. Outside Windows, also show each folder link with one of
    the names in ``junctions`` as a Windows junction (the stand-in)."""
    scandir, lstat, end = os.scandir, os.lstat, time.monotonic() + limit
    tag = 0xA0000003

    def stands_in(path):
        return os.name != "nt" and os.path.basename(path) in junctions and stat.S_ISLNK(lstat(path).st_mode)

    def watched_scandir(path="."):
        assert time.monotonic() < end, f"the backup did not end within {limit} s"
        if isinstance(path, int):
            return scandir(path)
        with scandir(path) as entries:
            found = list(entries)
        return _Listing(_AsJunction(e) if e.is_symlink() and stands_in(e.path) else e for e in found)

    def tagged_lstat(path, *args, **kwargs):
        found = lstat(path, *args, **kwargs)
        if isinstance(path, int) or kwargs or not stat.S_ISLNK(found.st_mode):
            return found
        if os.path.basename(path) not in junctions:
            return found
        fields = {name: getattr(found, name) for name in dir(found) if name.startswith("st_")}
        fields["st_mode"] = stat.S_IFDIR | stat.S_IMODE(found.st_mode)  # a junction is not a symbolic link
        return SimpleNamespace(**fields, st_reparse_tag=tag)

    monkeypatch.setattr(os, "scandir", watched_scandir)
    if os.name != "nt":
        monkeypatch.setattr(recovery, "_JUNCTION_TAG", tag)
        monkeypatch.setattr(os, "lstat", tagged_lstat)


@pytest.mark.parametrize("case", ["two point back", "one points back", "empty target", "filled target",
                                  "secret folder is itself a junction"])
def test_a_junction_inside_a_secret_folder_stops_the_backup_and_the_backup_ends(tmp_path, monkeypatch, case):
    store = _store(tmp_path / "project")
    secrets = store.dir / "codex-home" / "alpha" / ".sandbox-secrets"
    secrets.parent.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    if case == "secret folder is itself a junction":
        real = tmp_path / "elsewhere"
        real.mkdir()
        _dir_link(secrets, real)
    else:
        secrets.mkdir()
    (secrets / "key.json").write_bytes(SECRET)
    if case == "filled target":
        (other / "token.json").write_bytes(SECRET)
        os.link(other / "token.json", store.dir / "state" / "alias.json")
    for name in ("j", "k") if case == "two point back" else ("j",):
        _dir_link(secrets / name, secrets if "back" in case else other)
    _watch(monkeypatch, "j", "k", ".sandbox-secrets")
    _stops(store, tmp_path, str(secrets / "j")[:-1])


@pytest.mark.skipif(os.name == "nt", reason="Windows lets this test make no symbolic link to a folder")
def test_a_junction_inside_a_symlinked_secret_folder_stops_the_backup(tmp_path, monkeypatch):
    # The listing of the store does not go through a symbolic link, so only the walk of the secret folder sees this.
    store = _store(tmp_path / "project")
    secrets = store.dir / "codex-home" / "alpha" / ".sandbox-secrets"
    secrets.parent.mkdir(parents=True)
    real, other = tmp_path / "elsewhere", tmp_path / "other"
    real.mkdir()
    other.mkdir()
    os.symlink(real, secrets, target_is_directory=True)
    _dir_link(secrets / "inner", other)
    _watch(monkeypatch, "inner")
    _stops(store, tmp_path, str(secrets / "inner"))
