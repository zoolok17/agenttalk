"""#787 point 1: `lane deliver` records the cleanup as done only when the folder is gone and Git no longer lists
it, and a saved relative path is never read from the folder the command was typed in. Real Git, throwaway folders."""

import os
import shutil
from pathlib import Path

import pytest

from agenttalk import cli, lanes
from agenttalk.store import Store
from test_lanes import _assign_worktree, _commit, _git, _repo, _run_raw

LANE = "rel"


def _delivered_with_cleanup_pending(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root, base = _repo(tmp_path)
    worktree = Path(_assign_worktree(root, base, LANE)["worktree_path"])
    _commit(worktree, "src/core/a.py", "base\nwork\n")
    real = cli._git_write

    def removal_fails(r, argv, **kw):
        if argv[:2] == ["worktree", "remove"]:
            return 1, "", "injected: a program still holds the folder"
        return real(r, argv, **kw)

    with monkeypatch.context() as m:
        m.setattr(cli, "_git_write", removal_fails)
        assert _run_raw(["lane", "deliver", "--id", LANE, "--from", "dev"], root) == 0
    assert _row(root)["cleanup_pending"] is True
    return root, worktree


def _row(root):
    return lanes.load_lanes(Store(root))["lanes"][LANE]


def _edit_row(root, **fields):
    store = Store(root)
    data = lanes.load_lanes(store)
    for key, value in fields.items():
        if value is None:
            data["lanes"][LANE].pop(key, None)
        else:
            data["lanes"][LANE][key] = value
    lanes.save_lanes(store, data)


def _listed(root, worktree):
    out = _git(root, "worktree", "list", "--porcelain")
    return worktree.name in str(getattr(out, "stdout", out))


def _retry(root, capsys):
    capsys.readouterr()
    assert _run_raw(["lane", "deliver", "--id", LANE, "--from", "dev"], root) == 0
    return capsys.readouterr()


def _from_elsewhere(tmp_path, monkeypatch):
    other = tmp_path / "typed" / "here"
    other.mkdir(parents=True)
    monkeypatch.chdir(other)


def _assert_pending(root, shown):
    assert _row(root)["cleanup_pending"] is True
    assert "could not confirm that the checkout" in _row(root)["worktree_cleanup_error"]
    assert "cleanup is pending" in shown.err and "cleanup pending" in shown.out


@pytest.mark.parametrize("full_path_saved", [True, False], ids=["full-path-saved", "old-record"])
def test_a_relative_path_is_never_read_from_the_folder_the_command_was_typed_in(
        tmp_path, monkeypatch, capsys, full_path_saved):
    root, worktree = _delivered_with_cleanup_pending(tmp_path, monkeypatch)
    # With a full path saved the relative spelling may be anything; an old record is read from the store folder.
    spelled = os.path.join("nowhere", "rel") if full_path_saved else os.path.relpath(worktree, root)
    _edit_row(root, worktree_path=spelled, **({} if full_path_saved else {"worktree_toplevel_canonical": None}))
    _from_elsewhere(tmp_path, monkeypatch)
    _retry(root, capsys)
    assert _row(root)["cleanup_pending"] is False
    assert not worktree.exists() and not _listed(root, worktree)


def test_an_old_record_that_cannot_be_decided_stays_pending(tmp_path, monkeypatch, capsys):
    root, worktree = _delivered_with_cleanup_pending(tmp_path, monkeypatch)
    # Written against some other folder: read from the store folder it names nothing, and Git still has the checkout.
    _edit_row(root, worktree_path=os.path.join("nowhere", "rel"), worktree_toplevel_canonical=None)
    _assert_pending(root, _retry(root, capsys))
    assert worktree.is_dir() and _listed(root, worktree)


def test_a_deleted_folder_that_git_still_lists_stays_pending_until_it_is_pruned(tmp_path, monkeypatch, capsys):
    root, worktree = _delivered_with_cleanup_pending(tmp_path, monkeypatch)
    shutil.rmtree(worktree)
    _assert_pending(root, _retry(root, capsys))
    _git(root, "worktree", "prune")
    _retry(root, capsys)
    assert _row(root)["cleanup_pending"] is False


@pytest.mark.parametrize("left", ["folder-and-listing", "folder-only", "list-unreadable"])
def test_a_removal_that_reports_success_is_checked(tmp_path, monkeypatch, capsys, left):
    root, worktree = _delivered_with_cleanup_pending(tmp_path, monkeypatch)
    real = cli._git_write

    def removal_says_done(r, argv, **kw):
        if argv[:2] != ["worktree", "remove"]:
            return real(r, argv, **kw)
        if left == "folder-only":  # Git forgets the checkout but its folder stays
            shutil.rmtree(Path(root) / ".git" / "worktrees" / worktree.name)
        if left == "list-unreadable":
            assert real(r, argv, **kw)[0] == 0
            monkeypatch.setattr(cli, "_worktree_records", lambda _root: None)
        return 0, "", ""

    monkeypatch.setattr(cli, "_git_write", removal_says_done)
    shown = _retry(root, capsys)
    if left == "list-unreadable":
        _assert_pending(root, shown)
        return
    # #849: Git said it removed the checkout, but the folder is still there, so a person looks first: the clean-up
    # stays pending with a reason that names the folder, and everything in the folder is kept.
    row = _row(root)
    assert row["cleanup_pending"] is True and (worktree / "src" / "core" / "a.py").is_file(), row
    assert str(worktree) in row["worktree_cleanup_error"], row
    monkeypatch.setattr(cli, "_git_write", real)
    shutil.rmtree(worktree)  # the person removes it by hand
    if left == "folder-and-listing":
        _git(root, "worktree", "prune")
    _retry(root, capsys)
    assert _row(root)["cleanup_pending"] is False and not _listed(root, worktree)


def test_a_deleted_folder_with_special_letters_that_git_still_lists_stays_pending(tmp_path, monkeypatch, capsys):
    """The listing is read line by line; this keeps it true that real Git names such a folder plainly there."""
    (tmp_path / "lane-é ü ж").mkdir()
    root, worktree = _delivered_with_cleanup_pending(tmp_path / "lane-é ü ж", monkeypatch)
    shutil.rmtree(worktree)
    _assert_pending(root, _retry(root, capsys))
