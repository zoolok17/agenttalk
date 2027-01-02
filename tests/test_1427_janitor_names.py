"""#1427. Bad lists cannot widen cleanup, and even valid lists cannot select .git."""

import os
import subprocess

import pytest

from test_1366_janitor_settings import _run
from test_janitor import _backdate, _directory_link, _git, _init_repo


@pytest.fixture
def project(tmp_path):
    repo = tmp_path.resolve() / "project"
    _init_repo(repo)
    (repo / ".agenttalk").mkdir()
    return repo


def _head(repo):
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"], timeout=15)


@pytest.mark.parametrize("key", ["repo_dir_families", "repo_file_families"])
@pytest.mark.parametrize("bad", ["probe-*", ["*", 3], ["*", ""], ["*", "  "], []])
@pytest.mark.parametrize("other", ["missing", "null"])
def test_only_the_other_list_uses_standard_names(project, capsys, key, bad, other):
    folder = project / ".review-folder"
    folder.mkdir()
    file = project / ".review-old.zip"
    file.touch()
    unrelated = project / "draft"
    unrelated.touch()
    (project / "notes").mkdir()
    if key == "repo_dir_families":
        other_key, kept, removed = "repo_file_families", folder, file
    else:
        other_key, kept, removed = "repo_dir_families", file, folder
    settings = {key: bad}
    if other == "null":
        settings[other_key] = None
    before = _head(project)
    results = _run(project, capsys, **settings)
    assert _head(project) == before
    assert kept.exists() and unrelated.exists() and (project / "notes").is_dir()
    assert not removed.exists()
    assert str(removed) in results[0][1] and str(kept) not in results[0][1]
    for code, out, err in results:
        assert code == 0 and not err, results
        assert f"scratch.{other_key}" not in out
        warnings = [line for line in out.splitlines() if f"scratch.{key}" in line]
        assert len(warnings) == int(bad != [])
        if warnings:
            assert "invalid" in warnings[0] and '["my-project-*"]' in warnings[0]


@pytest.mark.parametrize("pattern", ["*", ".g*"])
@pytest.mark.parametrize("kind", ["folder", "file", "link"])
@pytest.mark.parametrize("name", [".git", pytest.param(".GIT", marks=pytest.mark.skipif(
    os.name != "nt", reason="Windows ignores case"))])
def test_git_survives_matching_lists(project, capsys, pattern, kind, name):
    git = project / ".git"
    if kind == "file":
        _git(project, "init", "-q", "--separate-git-dir", str(project.parent / "history"))
        assert git.is_file()
    if kind == "link":
        target = git.rename(project.parent / "history")
        _directory_link(git, target)
    if name != ".git":
        git = git.rename(project / "rename").rename(project / name)
        pattern = pattern.upper()
    before = _head(project)
    leftover = project / (".gone" if name == ".git" else ".GONE")
    leftover.touch()
    results = _run(project, capsys, repo_dir_families=[pattern], repo_file_families=[pattern])
    assert _head(project) == before
    assert not leftover.exists() and str(leftover) in results[0][1]
    for code, out, err in results:
        assert code == 0 and not err, results
        assert str(git) not in out


@pytest.mark.parametrize("bad", [5, True, [""], ["  "], [["x"]], "shared-work"])
def test_text_cannot_remove_a_protected_temporary_folder(project, capsys, bad):
    folder = project.parent / "temp" / "shared-work"
    folder.mkdir(parents=True)
    _backdate(folder, 3)
    results = _run(project, capsys, foreign=bad, tmp_families=["shared-*"])
    assert folder.is_dir()
    for code, _, err in results:
        assert code == 2 and "scratch.foreign" in err and '["' in err


@pytest.mark.parametrize("bad", [5, True, [""], ["  "], [["x"]], "stable"])
def test_text_cannot_commit_a_protected_branch(project, capsys, bad):
    checkout = project / ".worktrees" / "draft"
    _git(project, "worktree", "add", "-qb", "stable", str(checkout))
    before = _head(checkout)
    (checkout / "tracked.txt").write_bytes(b"still editing")
    results = _run(project, capsys, default_branches=bad)
    assert subprocess.check_output(["git", "-C", str(project), "rev-parse", "stable"], timeout=15) == before
    assert _head(checkout) == before and (checkout / "tracked.txt").read_bytes() == b"still editing"
    for code, _, err in results:
        assert code == 2 and "scratch.default_branches" in err and '["' in err
