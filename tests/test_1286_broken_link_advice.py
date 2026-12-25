"""#1286: a backup stopped by a broken link names the link and says what to do.

A Windows junction (the folder link Windows makes without administrator rights) whose target is gone, for example a
disk that is not plugged in, or that loops, used to end with "the store kept changing ... run the backup again" or a
raw Windows error, without naming the link. A broken symbolic link to a single file was told to use a normal folder.
"""

import errno
import os
import stat
import types
from pathlib import Path

import pytest

from agenttalk import cli, recovery
from test_1272_backup_links import _model_links
from test_recovery import _store

FOLDER_ADVICE = "Replace the link with a normal folder before retrying, or save that folder separately."
BROKEN_ADVICE = (
    "Put back the file or folder it pointed to, replace the link with a normal copy of it, or remove the link if "
    "nothing is left to copy."
)
# Linux and macOS have no such name; the faked junctions below use the same stand-in as recovery.py.
JUNCTION_TAG = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
ACCESS_ADVICE = "Check that you may read the link and what it points to, then run the backup again."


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


@pytest.mark.parametrize("windows_name", ["as-here", "absent-as-on-linux"])
def test_an_ordinary_project_with_a_subfolder_is_backed_up_on_every_system(tmp_path, monkeypatch, windows_name):
    """The normal case: a store folder with a subfolder. Linux and macOS have no stat.IO_REPARSE_TAG_MOUNT_POINT;
    the second case takes the name away, so the check runs the Linux way on every system."""
    if windows_name == "absent-as-on-linux":
        monkeypatch.delattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", raising=False)
    store = _store(tmp_path / "project", n_seed_messages=2)
    (store.dir / "knowledge" / "notes").mkdir(parents=True, exist_ok=True)
    (store.dir / "knowledge" / "notes" / "note.md").write_text("kept", encoding="utf-8")
    result = recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert (result.destination / "knowledge" / "notes" / "note.md").read_text(encoding="utf-8") == "kept"
    assert list((result.destination / "messages").glob("*.json"))


WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="a Windows error number exists only on Windows")


@pytest.mark.parametrize(
    ("error", "advice", "reason"),
    [
        pytest.param(
            FileNotFoundError(2, "The system cannot find the file specified"),
            BROKEN_ADVICE,
            "it points nowhere.",
            id="broken",
        ),
        pytest.param(
            OSError(errno.ELOOP, "Too many levels of symbolic links"),
            BROKEN_ADVICE,
            "it loops back on itself.",
            id="loop",
        ),
        pytest.param(  # how Windows reports a junction that loops (WinError 1921)
            OSError(22, "The name of the file cannot be resolved by the system", None, 1921),
            BROKEN_ADVICE,
            "it loops back on itself.",
            id="windows-loop",
            marks=WINDOWS_ONLY,
        ),
        pytest.param(
            PermissionError(errno.EACCES, "Permission denied"), ACCESS_ADVICE, "it cannot be read", id="no-access"
        ),
        pytest.param(OSError(errno.EIO, "Input/output error"), ACCESS_ADVICE, "it cannot be read", id="other-error"),
    ],
)
def test_a_faked_junction_that_cannot_be_followed_is_named_with_advice_for_the_real_failure(
    tmp_path, monkeypatch, capsys, error, advice, reason
):
    """The same on any system: the folder answers as a junction (its own mark) whose target cannot be reached. Only a
    target that is missing or loops is told to put it back; one that cannot be read is told to check the rights."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    link = store.dir / "knowledge"
    link.mkdir(exist_ok=True)
    lstat, real_stat = os.lstat, os.stat

    def fake_lstat(path, *args, **kwargs):
        if Path(path) == link:
            return types.SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=JUNCTION_TAG, st_file_attributes=0x410
            )
        return lstat(path, *args, **kwargs)

    def fake_stat(path, *args, **kwargs):
        if Path(path) == link and kwargs.get("follow_symlinks", True):
            raise error
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", fake_lstat)
    monkeypatch.setattr(os, "stat", fake_stat)
    err = _refused(tmp_path, monkeypatch, capsys, store, "knowledge")
    assert advice in err and FOLDER_ADVICE not in err
    assert (BROKEN_ADVICE in err) == (advice == BROKEN_ADVICE)
    assert f"link knowledge: {reason}" in err, err  # a loop is not called a link that points nowhere


def test_a_symbolic_link_that_cannot_be_read_is_told_to_check_the_rights_not_to_put_it_back(
    tmp_path, monkeypatch, capsys
):
    """Modelled: a working link whose target this user may not read (Linux: Permission denied)."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    link = store.dir / "knowledge"
    link.mkdir(exist_ok=True)
    _model_links(monkeypatch, {link: "denied"})
    err = _refused(tmp_path, monkeypatch, capsys, store, "knowledge")
    assert ACCESS_ADVICE in err and "Permission denied" in err
    assert BROKEN_ADVICE not in err and FOLDER_ADVICE not in err


def test_a_working_mixed_case_messages_link_without_a_lowercase_folder_gets_the_folder_advice(tmp_path, monkeypatch):
    """A case-sensitive disk (Linux): a link spelled Messages that works, and no real messages folder. It is not the
    store's own messages folder, so it is an ordinary folder link, not a broken one. Simulated where the disk ignores
    case: the lowercase spelling is answered as missing."""
    store = _store(tmp_path / "project", n_seed_messages=2)
    mixed = store.dir / "Messages"
    store.messages_dir.rename(store.dir / "moving")
    (store.dir / "moving").rename(mixed)
    lowercase = os.path.join(str(store.dir), "messages")
    lstat, lexists = os.lstat, os.path.lexists

    def case_sensitive_lstat(path, *args, **kwargs):
        if os.fspath(path) == lowercase:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", lowercase)
        return lstat(path, *args, **kwargs)

    _model_links(monkeypatch, {mixed: "directory"})
    monkeypatch.setattr(os, "lstat", case_sensitive_lstat)
    # Windows answers lexists without os.lstat, so the case-sensitive answer is given there too.
    monkeypatch.setattr(os.path, "lexists", lambda path: os.fspath(path) != lowercase and lexists(path))
    monkeypatch.setattr(recovery._store_mod, "backup_messages_folder_name", lambda _root: None)
    with pytest.raises(recovery.BackupLinkRefused) as refused:
        recovery.create_backup(store, dest_root=tmp_path / "backups")
    assert "link Messages:" in str(refused.value)
    assert FOLDER_ADVICE in str(refused.value) and BROKEN_ADVICE not in str(refused.value)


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
