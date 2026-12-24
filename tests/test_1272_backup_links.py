"""Backups include supported linked folders or explain why they cannot."""

import errno
import os
from pathlib import Path

import pytest

from agenttalk import cli, recovery
from test_recovery import _dir_link, _store


def _model_links(monkeypatch, mapping):
    """Model directory entries on systems without symlink privileges."""
    original = os.scandir

    class Entry:
        def __init__(self, entry, kind):
            self.entry, self.kind = entry, kind

        def __getattr__(self, name):
            return getattr(self.entry, name)

        def is_symlink(self):
            return True

        def is_dir(self, *, follow_symlinks=True):
            if follow_symlinks and self.kind == "loop":
                raise OSError(errno.ELOOP, "loop")
            return follow_symlinks and self.kind == "directory"

        def is_file(self, *, follow_symlinks=True):
            if follow_symlinks and self.kind == "denied":
                raise PermissionError(errno.EACCES, "Permission denied")
            return follow_symlinks and self.kind == "file"

    class Scan:
        def __init__(self, path):
            self.scan = original(path)

        def __enter__(self):
            self.scan.__enter__()
            return self

        def __iter__(self):
            return self

        def __next__(self):
            entry = next(self.scan)
            return Entry(entry, mapping[Path(entry.path)]) if Path(entry.path) in mapping else entry

        def __exit__(self, *args):
            return self.scan.__exit__(*args)

    monkeypatch.setattr(os, "scandir", Scan)


@pytest.mark.parametrize("folder", ["messages", "archived"])
def test_modeled_root_link_is_copied(tmp_path, monkeypatch, folder):
    store = _store(tmp_path / "project", n_seed_messages=2)
    path = store.dir / folder
    path.mkdir(exist_ok=True)
    if folder == "archived":
        (path / "old.json").write_text("old", encoding="utf-8")
    _model_links(monkeypatch, {path: "directory"})
    if folder == "messages":
        monkeypatch.setattr(recovery._store_mod, "backup_messages_folder_name", lambda _root: None)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert result.sequence_at_snapshot == 2
    expected = {p.name for p in path.iterdir() if p.is_file()}
    assert expected <= {p.name for p in (result.destination / folder).iterdir()}
    assert "files other than messages" not in recovery.mode_summary(result)


@pytest.mark.parametrize(
    "relative,kind",
    [
        ("messages", "broken"),
        ("knowledge", "directory"),
        ("messages/nested", "directory"),
        ("archived/nested", "directory"),
        ("messages", "loop"),
    ],
)
def test_unsupported_link_refuses_cli_and_publishes_nothing(tmp_path, monkeypatch, capsys, relative, kind):
    store = _store(tmp_path / "project", n_seed_messages=2)
    path = store.dir / relative
    path.mkdir(parents=True, exist_ok=True)
    _model_links(monkeypatch, {path: kind})
    destination = tmp_path / "backups"
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(destination))
    assert cli.main(["--root", str(store.root), "backup"]) == 2
    out = capsys.readouterr()
    assert relative.replace("/", os.sep) in out.err or relative in out.err
    if kind == "directory":
        assert "normal folder" in out.err and "save" in out.err
    else:  # #1286: a broken or looping link is told to put back what it pointed to, not to use a folder
        assert "Put back the file or folder it pointed to" in out.err and "normal folder" not in out.err
    assert not list(destination.rglob("manifest.json"))
    assert not list(destination.rglob(".tmp-*"))
    assert not list((destination / store.project_id()).iterdir())


def test_lock_named_link_is_ignored(tmp_path, monkeypatch):
    store = _store(tmp_path / "project")
    path = store.dir / "ignored.lock"
    path.mkdir()
    _model_links(monkeypatch, {path: "directory"})
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert "ignored.lock" not in result.files


def test_link_to_a_file_stays_in_backup(tmp_path, monkeypatch):
    store = _store(tmp_path / "project")
    path = store.dir / "linked-file.txt"
    path.write_text("contents", encoding="utf-8")
    _model_links(monkeypatch, {path: "file"})
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert (result.destination / path.name).read_text(encoding="utf-8") == "contents"


def test_empty_linked_archive_is_restored_as_a_folder(tmp_path, monkeypatch):
    store = _store(tmp_path / "project")
    path = store.dir / "archived"
    path.mkdir(exist_ok=True)
    _model_links(monkeypatch, {path: "directory"})
    original = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda p: Path(p) == path or original(p))
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert (result.destination / "archived").is_dir()


@pytest.mark.skipif(os.name != "nt", reason="case-insensitive Windows folder name")
def test_modeled_windows_messages_link_with_different_case_is_copied(tmp_path, monkeypatch):
    store = _store(tmp_path / "project", n_seed_messages=2)
    original = store.messages_dir
    temporary = store.dir / "moving-messages"
    temporary_name = store.dir / "MESSAGES"
    original.rename(temporary)
    temporary.rename(temporary_name)
    _model_links(monkeypatch, {temporary_name: "directory"})
    monkeypatch.setattr(recovery._store_mod, "backup_messages_folder_name", lambda _root: None)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert len(list((result.destination / "messages").glob("*.json"))) == 2


@pytest.mark.parametrize("folder", ["messages", "archived"])
def test_real_root_symlink_is_backed_up_as_a_normal_folder(tmp_path, folder):
    store = _store(tmp_path / "project", n_seed_messages=2)
    path, target = store.dir / folder, tmp_path / "external"
    path.mkdir(exist_ok=True)
    if folder == "archived":
        (path / "old.json").write_text("old", encoding="utf-8")
    path.rename(target)
    try:
        os.symlink(target, path, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"folder symlinks are unavailable: {exc}")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert {p.name for p in target.iterdir()} <= {p.name for p in (result.destination / folder).iterdir()}
    assert not (result.destination / folder).is_symlink()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction regression")
def test_windows_junction_stays_in_backup(tmp_path):
    store = _store(tmp_path / "project", n_seed_messages=2)
    path, target = store.messages_dir, tmp_path / "external"
    path.rename(target)
    _dir_link(path, target)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert {p.name for p in target.iterdir()} <= {p.name for p in (result.destination / "messages").iterdir()}
    assert "files other than messages" not in recovery.mode_summary(result)
