"""#1286: a backup stopped by a broken link names the link and says what to do.

A Windows junction (the folder link Windows makes without administrator rights) whose target is gone, for example a
disk that is not plugged in, or that loops, used to end with "the store kept changing ... run the backup again" or a
raw Windows error, without naming the link. A broken symbolic link to a single file was told to use a normal folder.
"""

import os
import stat
import types
from pathlib import Path

import pytest

from agenttalk import cli, recovery
from test_1272_backup_links import _model_links
from test_recovery import _store

FOLDER_ADVICE = "Put a normal folder in its place, or save that folder yourself."
BROKEN_ADVICE = "Put back the file or folder it pointed to, or replace the link with a normal copy of it."


def _refused(tmp_path, monkeypatch, capsys, store, relative) -> str:
    """The backup command refuses with exit 2, names the link and publishes nothing; returns what it printed."""
    destination = tmp_path / "backups"
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(destination))
    assert cli.main(["--root", str(store.root), "backup"]) == 2
    err = capsys.readouterr().err
    assert f"link {Path(relative)}:" in err, err
    assert "kept changing" not in err and "WinError" not in err, err
    assert not list(destination.rglob("manifest.json"))
    assert not list(destination.rglob(".tmp-*"))
    return err


def _junction(link: Path, target: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions; the faked junction below runs everywhere")
@pytest.mark.parametrize("relative", ["knowledge", "messages/nested", "archived"])
def test_a_broken_windows_junction_is_named_and_told_to_put_back_what_it_pointed_to(
    tmp_path, monkeypatch, capsys, relative
):
    """A real junction to a folder that is gone (a disk that is not plugged in). A real looping junction is faked
    below: the test suite's own store fence cannot resolve a path through a loop and stops the test first."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    link, target = store.dir / relative, tmp_path / "disk-not-plugged-in"
    link.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()
    _junction(link, target)
    target.rmdir()
    err = _refused(tmp_path, monkeypatch, capsys, store, relative)
    assert BROKEN_ADVICE in err and FOLDER_ADVICE not in err
    assert os.path.lexists(link)  # nothing was changed in the store


@pytest.mark.skipif(os.name != "nt", reason="Windows junctions")
def test_a_working_junction_is_still_followed_and_copied(tmp_path):
    store = _store(tmp_path / "project", n_seed_messages=2)
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "note.md").write_text("kept", encoding="utf-8")
    _junction(store.dir / "knowledge", target)
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert (result.destination / "knowledge" / "note.md").read_text(encoding="utf-8") == "kept"


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "The system cannot find the file specified"),
        OSError(22, "The name of the file cannot be resolved by the system"),  # a junction that loops (WinError 1921)
    ],
    ids=["broken", "loop"],
)
def test_a_faked_broken_or_looping_junction_is_named_and_told_to_put_back_what_it_pointed_to(
    tmp_path, monkeypatch, capsys, error
):
    """The same on any system: the folder answers as a junction (its own mark) whose target cannot be reached."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    link = store.dir / "knowledge"
    link.mkdir(exist_ok=True)
    lstat, real_stat = os.lstat, os.stat

    def fake_lstat(path, *args, **kwargs):
        if Path(path) == link:
            return types.SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=stat.IO_REPARSE_TAG_MOUNT_POINT, st_file_attributes=0x410
            )
        return lstat(path, *args, **kwargs)

    def fake_stat(path, *args, **kwargs):
        if Path(path) == link and kwargs.get("follow_symlinks", True):
            raise error
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", fake_lstat)
    monkeypatch.setattr(os, "stat", fake_stat)
    err = _refused(tmp_path, monkeypatch, capsys, store, "knowledge")
    assert BROKEN_ADVICE in err and FOLDER_ADVICE not in err


def test_a_broken_link_to_a_single_file_is_told_to_put_the_file_back_not_to_use_a_folder(tmp_path, monkeypatch, capsys):
    """Modelled, so it runs without the right to make symbolic links: a link to a file that is gone."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    link = store.dir / "linked-file.txt"
    link.write_text("stand-in", encoding="utf-8")
    _model_links(monkeypatch, {link: "broken"})
    err = _refused(tmp_path, monkeypatch, capsys, store, "linked-file.txt")
    assert BROKEN_ADVICE in err and FOLDER_ADVICE not in err


def test_a_real_broken_file_symlink_is_told_to_put_the_file_back_not_to_use_a_folder(tmp_path, monkeypatch, capsys):
    store = _store(tmp_path / "project", n_seed_messages=2)
    link = store.dir / "linked-file.txt"
    try:
        os.symlink(tmp_path / "gone.txt", link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"file symlinks are unavailable here (no right to make them): {exc}")
    err = _refused(tmp_path, monkeypatch, capsys, store, "linked-file.txt")
    assert BROKEN_ADVICE in err and FOLDER_ADVICE not in err


@pytest.mark.parametrize("relative", ["knowledge", "messages/nested"])
def test_a_link_to_a_folder_keeps_its_folder_advice(tmp_path, monkeypatch, capsys, relative):
    store = _store(tmp_path / "project", n_seed_messages=2)
    link = store.dir / relative
    link.mkdir(parents=True, exist_ok=True)
    _model_links(monkeypatch, {link: "directory"})
    err = _refused(tmp_path, monkeypatch, capsys, store, relative)
    assert FOLDER_ADVICE in err and BROKEN_ADVICE not in err
