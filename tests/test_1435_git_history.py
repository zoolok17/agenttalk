"""#1435. Git history can live outside a folder named .git."""

import os
import stat
from pathlib import Path

import pytest

from agenttalk import janitor
from test_1366_janitor_settings import _run
from test_1427_janitor_names import _head
from test_janitor import _backdate_tree, _directory_link, _git, _init_repo


@pytest.mark.parametrize("own", [False, True], ids=["other", "own"])
@pytest.mark.parametrize("layout", ["one.git", "a/task1/two.git", "three.git"])
def test_history_survives_scratch_cleanup(tmp_path, capsys, own, layout):
    base = tmp_path.resolve()
    project, scratch = base / "project", base / "work"
    history = scratch / layout
    history.parent.mkdir(parents=True)
    source = project if own and layout != "three.git" else base / "source"
    _init_repo(source)
    if layout == "three.git":
        _git(source, "clone", "--bare", "--no-hardlinks", str(source), str(history))
        if own:
            _git(history, "worktree", "add", "--detach", str(project), "HEAD")
    else:
        _git(source, "init", "-q", "--separate-git-dir", str(history))
    if not own:
        _init_repo(project)
    (project / ".agenttalk").mkdir()
    stale = scratch / "a/old"
    stale.mkdir(parents=True)
    protected = history if history.parent == scratch else history.parent
    (protected / "notes").write_bytes(b"keep")
    before = _head(history)
    _backdate_tree(scratch, 30)

    results = _run(project, capsys, keep_days=3)
    assert (protected / "notes").is_file() and (history / "objects").is_dir(), results
    assert _head(history) == before and not stale.exists(), results
    _git(history, "show", "HEAD:tracked.txt")
    if own:
        assert _head(project) == before
    for code, out, err in results:
        assert not err
        if protected == history:
            assert code == 0 and f"(kept) {history}" in out, out
        else:
            assert code == 1 and "task1" in out and "Git history" in out, out


@pytest.mark.parametrize("where", ["task", "checkout"])
def test_bare_repository_without_suffix_is_never_a_registered_pointer(tmp_path, capsys, where):
    project = tmp_path.resolve() / "project"
    _init_repo(project)
    (project / ".agenttalk").mkdir()
    if where == "checkout":
        checkout = project / ".worktrees/draft"
        _git(project, "worktree", "add", "-qb", "draft", str(checkout))
        history = checkout / "backup"
    else:
        history = project.parent / "work/seat/backup"
    _git(project, "clone", "--bare", "--no-hardlinks", str(project), str(history))
    before = _head(project)
    _backdate_tree(history, 30)
    results = _run(project, capsys, keep_days=3)
    assert (history / "objects").is_dir() and _head(history) == before, results
    if where == "checkout":
        assert _head(checkout) == before
    assert janitor._tree_contains_git_entry(history)
    for code, out, err in results:
        assert code == 1 and "Git history" in out and not err, results


@pytest.mark.parametrize("case", ["missing-refs", "linked-head", "denied-HEAD", "denied-objects"])
def test_possible_history_kept_beside_old_task(tmp_path, capsys, monkeypatch, case):
    project = tmp_path.resolve() / "project"
    _init_repo(project)
    (project / ".agenttalk").mkdir()
    seat = project.parent / "work/seat"
    stale = seat / "old"
    stale.mkdir(parents=True)
    history = seat / "task/backup"
    _git(project, "clone", "--bare", "--no-hardlinks", str(project), str(history))
    if case == "missing-refs":
        (history / "refs").rename(project.parent / "saved-refs")
    if case == "linked-head" and os.name != "nt":
        head = history / "HEAD"
        head.symlink_to(head.rename(history / "saved-head"))
    elif case != "missing-refs":
        marker = history / ("HEAD" if case == "linked-head" else case.removeprefix("denied-"))
        original = Path.lstat

        def lstat(path):
            if path != marker:
                return original(path)
            if case == "linked-head":  # Windows can require special permission to make file links.
                return os.stat_result((stat.S_IFLNK, *original(path)[1:]))
            raise PermissionError("cannot inspect")

        monkeypatch.setattr(Path, "lstat", lstat)
    notes = history.parent / "notes"
    notes.write_bytes(b"keep")
    _backdate_tree(seat, 30)
    results = _run(project, capsys, keep_days=3)
    assert notes.is_file() and (history / "objects").is_dir() and not stale.exists(), results
    for code, out, err in results:
        assert code == 1 and not err, results
        assert f"[scratch] {Path('seat/task')}: This folder may hold Git history." in out, out


@pytest.mark.parametrize("marker", ["HEAD", "refs", "files", "link"])
def test_partial_history_is_an_ordinary_old_task(tmp_path, capsys, marker):
    project = tmp_path.resolve() / "project"
    _init_repo(project)
    (project / ".agenttalk").mkdir()
    task = project.parent / "work/seat/task"
    task.mkdir(parents=True)
    if marker != "refs":
        (task / "HEAD").touch()
    if marker == "refs":
        (task / "refs").mkdir()
    if marker == "files":
        (task / "objects").touch()
        (task / "refs").touch()
    if marker == "link":
        _directory_link(task / "link", project / ".git")
    try:
        results = _run(project, capsys)
        assert not task.exists(), results
        _git(project, "show", "HEAD:tracked.txt")
    finally:
        if (task / "link").exists():
            (task / "link").rmdir() if os.name == "nt" else (task / "link").unlink()
