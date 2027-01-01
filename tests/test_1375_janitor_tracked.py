"""#1375. A matching name alone cannot make a project's tracked work disposable."""

import json
import os
import subprocess

import pytest

from agenttalk import cli, janitor
from test_janitor import _git, _init_repo


def _configure(project):
    (project / ".agenttalk").mkdir(parents=True)
    settings = {"root": str(project.parent / "scratch"), "tmp_root": str(project.parent / "temp"),
                "keep_days": 0, "tmp_keep_days": 0, "tmp_families": ["agenttalk-probe-*"],
                "repo_file_families": [".review-*.md"]}  # #1418: no longer a standard name
    (project / ".agenttalk/config.json").write_text(json.dumps({"scratch": settings}), encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    project = tmp_path.resolve() / "project"
    _init_repo(project)
    _configure(project)
    return project


def _both(repo, capsys):
    args = ["--root", str(repo), "janitor"]
    preview = cli.main(args)
    first = capsys.readouterr()
    applied = cli.main([*args, "--apply"])
    return (preview, applied), (first, capsys.readouterr())


@pytest.mark.parametrize("case", ["edited", "staged", "folder", "accent", "skip", "case", "gitlink"])
def test_git_keeps_the_whole_item(repo, capsys, case):
    if case == "case" and os.name != "nt":
        pytest.skip("Windows case change")
    name = {"folder": ".review-work/deep/notes", "accent": ".review-café notes.md",
            "case": ".review-NOTES.md", "gitlink": ".review-module"}.get(case, ".review-notes.md")
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if case == "gitlink":
        # A folder recorded in Git as a submodule, without a checkout of its own.
        head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], timeout=15).strip().decode()
        _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},{name}")
        path.mkdir()
        path /= "local"
    else:
        path.write_bytes(b"first version")
        _git(repo, "add", "--", name)
        if case != "staged":
            _git(repo, "commit", "-qm", "save")
    if case == "skip":
        _git(repo, "update-index", "--skip-worktree", "--", name)
    if case == "case":
        path = path.rename(repo / "other").rename(repo / ".review-notes.md")
    path.write_bytes(b"unsaved edit")
    item = repo / path.relative_to(repo).parts[0]
    if case == "folder":
        (item / "untracked").write_bytes(b"same folder")
    codes, outputs = _both(repo, capsys)
    assert path.read_bytes() == b"unsaved edit", outputs
    if case == "folder":
        assert (item / "untracked").read_bytes() == b"same folder"
    assert codes == (0, 0), outputs
    for output in outputs:
        assert f"REFUSED (kept) {item}: Git tracks" in output.out, output
        assert "review your changes" in output.out.lower(), output


def test_ignored_and_similarly_named_untracked_files_are_cleaned(repo, capsys):
    (repo / ".git/info/exclude").write_bytes(b".review-ignored.md\n")
    (repo / ".review-copy.md.bak").write_bytes(b"saved")
    _git(repo, "add", ".review-copy.md.bak")
    files = [repo / ".review-ignored.md", repo / ".review-copy.md"]
    for file in files:
        file.touch()
    codes, outputs = _both(repo, capsys)
    assert codes == (0, 0), outputs
    assert all(str(file) in outputs[0].out and not file.exists() for file in files)


def test_nested_project_still_refused_and_report_uses_project_relative_names(repo, capsys):
    nested = repo / "sub"
    _configure(nested)
    file = nested / ".review-notes.md"
    file.write_bytes(b"local")
    _git(repo, "add", "--", "sub/.review-notes.md")
    codes, outputs = _both(nested, capsys)
    assert codes == (2, 2) and all("repository of its own" in out.err for out in outputs)
    assert file.read_bytes() == b"local"
    cfg = janitor.JanitorConfig.load(nested)
    preview = janitor.format_report(janitor.build_report(cfg), cfg, apply=False)
    assert f"REFUSED (kept) {file}: Git tracks" in preview


def _watch_index(monkeypatch, failure=None, only=None):
    real = subprocess.run
    calls = []

    def run(argv, **kwargs):
        if "ls-files" in argv and (only is None or only in argv):  # only: this folder's list
            calls.append(argv)
            if failure == "denied":
                raise PermissionError("no access")
            if failure == "timeout":
                raise subprocess.TimeoutExpired(argv, 15)
            if failure:
                code, data = {"partial": (1, b"other\0"), "cut": (0, b"other"), "bad": (0, b"../other\0")}[failure]
                return subprocess.CompletedProcess(argv, code, data, b"")
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize("failure", ["denied", "timeout", "partial", "cut", "bad"])
def test_no_reliable_list_keeps_every_project_candidate(repo, capsys, monkeypatch, failure):
    file = repo / ".review-notes.md"
    file.write_bytes(b"local")
    folder = repo / ".review-work"
    folder.mkdir()
    _watch_index(monkeypatch, failure)
    codes, outputs = _both(repo, capsys)
    assert file.read_bytes() == b"local" and folder.is_dir(), outputs
    assert codes == (1, 1)
    for output in outputs:
        assert "not checked" in output.out and "Git" in output.out and "could not check: 2" in output.out, output
        assert str(file) in output.out and str(folder) in output.out


def test_many_candidates_share_one_list_per_command(repo, capsys, monkeypatch):
    files = [repo / f".review-{i}.md" for i in range(24)]
    for file in files:
        file.touch()
    _git(repo, "add", "--", *(f.name for f in files))
    calls = _watch_index(monkeypatch)
    codes, outputs = _both(repo, capsys)
    assert all(file.exists() for file in files), outputs
    assert codes == (0, 0) and len(calls) == 2, calls
    assert all("core.fsmonitor=false" in args and "-z" in args for args in calls)
    assert "refused: 24" in outputs[1].out


def test_other_cleanup_locations_do_not_need_the_project_file_list(repo, capsys, monkeypatch):
    folders = [repo.parent / "scratch/seat/task", repo.parent / "temp/agenttalk-probe-old", repo / ".worktrees/left"]
    _git(repo, "worktree", "add", "-qb", "left", str(folders[2]))  # #842: a folder Git does not list is kept
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".review-notes.md").touch()
    calls = _watch_index(monkeypatch, "denied", only=str(repo))  # a listed checkout reads its own list
    codes, outputs = _both(repo, capsys)
    assert codes == (0, 0) and not calls, outputs
    assert all(not folder.exists() for folder in folders)
