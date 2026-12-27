"""One rule for links (#1347): a file reached through a link that leads to a sign-in is left out of a backup.

Real links and invented sign-in bytes only. Skipped where this system does not let a test make a link.
"""

import os
from pathlib import Path

import pytest

from agenttalk import recovery
from test_recovery import _store

SECRET = b"invented-1347-link-rule-sign-in"
REFUSAL = "could not check whether"


def _link(link: Path, target: Path, **kwargs) -> None:
    try:
        link.symlink_to(target, **kwargs)
    except OSError as exc:
        pytest.skip(f"this system does not let the test make a link: {exc}")


def _signed_in(tmp_path):
    store = _store(tmp_path / "project")
    auth = store.dir / "codex-home" / "alpha" / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_bytes(SECRET)
    (auth.parent / "config.toml").write_text("model = 'invented'", encoding="utf-8")
    return store, auth


def _numbers(monkeypatch, drive):
    """What the drive says a file's number is: its own, none, or the same for every file."""
    real = recovery._identity

    def identity(path):
        found = real(path)
        if not found or found[2] is None or drive == "numbers":
            return found
        return (None if drive == "no numbers" else (1, 42), *found[1:])

    monkeypatch.setattr(recovery, "_identity", identity)


def _held(result) -> list[str]:
    """The files of the backup that hold the invented sign-in."""
    return sorted(p.relative_to(result.destination).as_posix()
                  for p in result.destination.rglob("*") if p.is_file() and SECRET in p.read_bytes())


def test_a_link_to_the_sign_in_is_left_out_on_a_drive_without_file_numbers(tmp_path, monkeypatch):
    store, auth = _signed_in(tmp_path)
    _link(store.dir / "state" / "alias", auth)
    _numbers(monkeypatch, "no numbers")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert _held(result) == [] and "state/alias" not in result.files


def test_a_link_to_a_sign_in_replaced_during_the_backup_is_left_out(tmp_path, monkeypatch):
    store, auth = _signed_in(tmp_path)
    _link(store.dir / "state" / "alias", auth)
    copy = recovery.shutil.copy2
    replaced = []

    def copy_then_replace(src, dst, **kwargs):
        # config.json is copied after every sign-in has been looked at and before "state/alias" is reached
        if Path(src).name == "config.json" and not replaced:
            new = auth.with_name("new")
            new.write_bytes(SECRET + b"-new")
            os.replace(new, auth)
            replaced.append(True)
        return copy(src, dst, **kwargs)

    monkeypatch.setattr(recovery.shutil, "copy2", copy_then_replace)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert replaced and _held(result) == [] and "state/alias" not in result.files


def test_the_file_a_sign_in_link_leads_to_is_left_out_when_replaced_during_the_backup(tmp_path, monkeypatch):
    store, auth = _signed_in(tmp_path)
    own = store.dir / "state" / "own.json"
    auth.replace(own)
    _link(auth, own)
    copy = recovery.shutil.copy2
    replaced = []

    def copy_then_replace(src, dst, **kwargs):
        if Path(src).name == "config.json" and not replaced:
            new = own.with_name("new")
            new.write_bytes(SECRET + b"-new")
            os.replace(new, own)
            replaced.append(True)
        return copy(src, dst, **kwargs)

    monkeypatch.setattr(recovery.shutil, "copy2", copy_then_replace)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert replaced and _held(result) == [] and "state/own.json" not in result.files


def _hard_link(store, auth, tmp_path):
    os.link(auth, store.dir / "state" / "alias")


def _link_to_the_file(store, auth, tmp_path):
    _link(store.dir / "state" / "alias", auth)


def _link_to_a_folder(store, auth, tmp_path):
    folder = store.dir / "archived"
    if folder.exists():
        folder.rmdir()
    _link(folder, auth.parent, target_is_directory=True)


def _link_out_of_the_store(store, auth, tmp_path):
    outside = tmp_path / "own-codex.json"
    auth.replace(outside)
    _link(auth, outside)
    _link(store.dir / "state" / "alias", outside)


def _broken_link(store, auth, tmp_path):
    _link(store.dir / "state" / "alias", tmp_path / "nothing-here")


# What each kind of link gives on each drive. "left out": the backup is made without the other name;
# "stopped": no backup, with a message.
TABLE = [
    (_hard_link, "state/alias", {"numbers": "left out", "no numbers": "stopped", "repeated": "left out"}),
    (_link_to_the_file, "state/alias", {"numbers": "left out", "no numbers": "left out", "repeated": "left out"}),
    (_link_to_a_folder, "archived/auth.json",
     {"numbers": "left out", "no numbers": "left out", "repeated": "left out"}),
    (_link_out_of_the_store, "state/alias", {"numbers": "left out", "no numbers": "left out", "repeated": "left out"}),
    (_broken_link, "state/alias", {"numbers": "stopped", "no numbers": "stopped", "repeated": "stopped"}),
]


@pytest.mark.parametrize("drive", ["numbers", "no numbers", "repeated"])
@pytest.mark.parametrize("make,other,expected", TABLE, ids=[row[0].__name__.strip("_") for row in TABLE])
def test_kind_of_link_by_drive(tmp_path, monkeypatch, make, other, expected, drive):
    store, auth = _signed_in(tmp_path)
    make(store, auth, tmp_path)
    _numbers(monkeypatch, drive)
    backups = tmp_path / "backups"
    if expected[drive] == "stopped":
        with pytest.raises(recovery.BackupLinkRefused) as error:
            recovery.create_backup(store, dest_root=backups)
        assert ("points nowhere" if make is _broken_link else REFUSAL) in str(error.value)
        assert not list(backups.rglob("manifest.json"))
        return
    result = recovery.create_backup(store, dest_root=backups)
    assert _held(result) == [] and other not in result.files
    assert "config.json" in result.files
    if make is _link_to_a_folder:
        assert "archived/config.toml" in result.files  # only the sign-in is left out, not its neighbours


@pytest.mark.parametrize("gone", ["a temporary file behind a link", "the sign-in"])
def test_a_file_that_is_gone_meanwhile_starts_a_new_attempt(tmp_path, monkeypatch, gone):
    store, auth = _signed_in(tmp_path)
    os.link(auth, store.dir / "state" / "second")  # so that every file is asked who it is
    victim = auth
    if gone != "the sign-in":
        real_folder = tmp_path / "messages"
        (store.dir / "messages").rename(real_folder)
        _link(store.dir / "messages", real_folder, target_is_directory=True)
        victim = real_folder / "half-written.tmp"
        victim.write_bytes(b"temporary")
    real = recovery._identity

    def remove_then_look(path):
        if Path(path).name == victim.name and victim.exists():
            victim.unlink()
        return real(path)

    monkeypatch.setattr(recovery, "_identity", remove_then_look)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert not victim.exists() and "config.json" in result.files
    if gone == "the sign-in":
        assert _held(result) == ["state/second"]  # the older second name: not recognised, docs/BACKUP.md says so
