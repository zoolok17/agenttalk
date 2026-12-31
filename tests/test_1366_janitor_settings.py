"""#1366. Check both modes in throwaway projects with their own two cleanup folders."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agenttalk import cli, janitor
from test_janitor import _directory_link, _git, _init_repo

LONG = "\\\\?\\"
WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows path syntax")


@pytest.fixture
def repo(tmp_path):
    project = tmp_path.resolve() / "repo"
    _init_repo(project)
    (project / ".agenttalk").mkdir()
    (project / ".review-old").mkdir()
    return project


def _run(repo, capsys, *, long_project=False, **settings):
    scratch = {"root": str(repo.parent / "work"), "tmp_root": str(repo.parent / "temp"),
               "keep_days": 0, "tmp_keep_days": 0, **settings}
    (repo / ".agenttalk/config.json").write_text(json.dumps({"scratch": scratch}), encoding="utf-8")
    args = ["--root", (LONG if long_project else "") + str(repo), "janitor"]
    results = []
    for flags in ([], ["--apply"]):
        code = cli.main([*args, *flags])
        output = capsys.readouterr()
        results.append((code, output.out, output.err))
    return results


def _refused(repo, results, key, value, reason):
    for code, out, err in results:
        assert code == 2 and not out, results
        assert f"scratch.{key}" in err and value in err and reason in err.lower(), err
        assert "nothing was removed" in err.lower() and "use " in err.lower(), err
    assert (repo / ".review-old").is_dir()


@pytest.mark.parametrize("key", ["root", "tmp_root"])
@pytest.mark.parametrize(
    "folder", [".worktrees", ".WorkTrees/left", ".git", ".GIT/objects", ".agenttalk", ".AgentTalk/a"])
def test_protected_path(repo, capsys, key, folder):
    value = (repo / folder).as_posix()
    results = _run(repo, capsys, **{key: value})
    _refused(repo, results, key, value, folder.split("/")[0].lower())


@pytest.mark.parametrize("marker", [".Git", ".AgentTalk"])
@pytest.mark.parametrize("key", ["root", "tmp_root"])
def test_other_project(repo, capsys, key, marker):
    other = repo.parent / "other"
    other.mkdir()
    (other / marker).touch()
    results = _run(repo, capsys, **{key: str(other)})
    _refused(repo, results, key, str(other), marker.lower())


@pytest.mark.parametrize("where", ["written", "destination", "missing-child"])
def test_link(repo, capsys, where):
    link = repo.parent / (".worktrees" if where == "written" else "alias")
    target = repo.parent / ("safe" if where == "written" else ".worktrees")
    target.mkdir()
    _directory_link(link, target)
    try:
        value = str(link / "missing" if where == "missing-child" else link)
        results = _run(repo, capsys, tmp_root=value)
        _refused(repo, results, "tmp_root", value, ".worktrees")
    finally:
        link.rmdir() if os.name == "nt" else link.unlink()


def test_failed_inspection_stops_before_listing(repo, capsys, monkeypatch):
    closed = repo.parent / "closed"
    closed.mkdir()
    original = os.listdir

    def denied(path):
        if str(path) == str(closed):
            raise PermissionError("denied")
        return original(path)

    monkeypatch.setattr(os, "listdir", denied)
    monkeypatch.setattr(janitor, "_strict_listing", lambda *_: pytest.fail("already listing checkouts"))
    results = _run(repo, capsys, tmp_root=str(closed))
    _refused(repo, results, "tmp_root", str(closed), "could not check the folder")
    for _, _, error in results:
        assert "denied" in error and ".agenttalk/config.json" in error and "under scratch" in error


def test_project_as_scratch_keeps_git_and_draft(repo, capsys):
    lane = repo / ".worktrees/lane"
    _git(repo, "worktree", "add", "-qb", "lane", str(lane))
    (lane / "draft").write_bytes(b"saved")
    _git(lane, "add", "draft")
    _git(lane, "commit", "-qm", "save draft")
    (lane / "draft").write_bytes(b"still editing")

    def history():
        return {p: p.read_bytes() if p.is_file() else None for p in (repo / ".git").rglob("*")}

    before = history()
    results = _run(repo, capsys, root=str(repo))
    show = subprocess.run(["git", "-C", str(repo), "show", "lane:draft"], capture_output=True, timeout=30)
    assert show.returncode == 0 and show.stdout == b"saved", results
    assert history() == before and (lane / "draft").read_bytes() == b"still editing"
    _refused(repo, results, "root", str(repo), "project")


@WINDOWS
@pytest.mark.parametrize("key", ["root", "tmp_root"])
@pytest.mark.parametrize("long_setting,long_project", [(True, False), (False, True), (True, True)])
def test_store_and_env(repo, capsys, monkeypatch, key, long_setting, long_project):
    # The test fence treats a prefixed drive as a different drive. Model an ordinary local invocation.
    monkeypatch.delenv("AGENTTALK_STORE_FENCE", raising=False)
    top = repo / ".worktrees"
    task = top / "left/agenttalk-probe-task"
    (task / ".agenttalk").mkdir(parents=True)
    files = [task / ".agenttalk/records", task / ".env"]
    for file in files:
        file.write_bytes(b"keep")
    value = (LONG if long_setting else "") + str(top if key == "root" else task.parent)
    results = _run(repo, capsys, long_project=long_project, **{key: value})
    assert [file.read_bytes() for file in files] == [b"keep", b"keep"], results
    _refused(repo, results, key, value, "ordinary" if long_setting else ".worktrees")


@WINDOWS
@pytest.mark.parametrize("key", ["root", "tmp_root"])
def test_final_dot_keeps_both_folders(repo, capsys, monkeypatch, key):
    monkeypatch.delenv("AGENTTALK_STORE_FENCE", raising=False)
    plain = repo.parent / "data"
    dotted = Path(LONG + str(plain) + ".")
    tasks = [folder / "agenttalk-probe-seat/task" for folder in (plain, dotted)]
    try:
        for task in tasks:
            task.mkdir(parents=True)
        assert not plain.samefile(dotted)
        results = _run(repo, capsys, **{key: str(dotted)})
        assert all(task.is_dir() for task in tasks), results
        _refused(repo, results, key, str(dotted), "ordinary")
    finally:
        if dotted.exists():
            shutil.rmtree(dotted)


@WINDOWS
def test_device_prefix(repo, capsys, monkeypatch):
    monkeypatch.delenv("AGENTTALK_STORE_FENCE", raising=False)
    value = "\\\\.\\" + str(repo.parent / "work")
    results = _run(repo, capsys, root=value)
    _refused(repo, results, "root", value, "ordinary")


@pytest.mark.parametrize("case", ["usual", "slashes", "missing", "inside", "above"])
def test_ordinary_cleanup(repo, capsys, case):
    root = (repo if case == "inside" else repo.parent) / "scratch"
    temp = repo.parent if case == "above" else repo.parent / "temp"
    tasks = [root / "seat/task", temp / "agenttalk-probe-old"]
    if case != "missing":
        for task in tasks:
            task.mkdir(parents=True)
    path = Path.as_posix if case == "slashes" else str
    results = _run(repo, capsys, root=path(root), tmp_root=path(temp), tmp_families=["agenttalk-probe-*"])
    assert [code for code, _, _ in results] == [0, 0], results
    assert ".review-old" in results[0][1] and not (repo / ".review-old").exists()
    assert not any(task.exists() for task in tasks)
    assert (repo / ".git").is_dir()
