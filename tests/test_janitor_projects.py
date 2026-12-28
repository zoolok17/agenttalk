"""A project can sit below the scratch folder, or the scratch folder below the project."""

import json
import os

import pytest

from agenttalk import cli, janitor
from test_1375_janitor_tracked import _watch_index
from test_janitor import _backdate_tree, _directory_link, _git, _init_repo


def _both(repo, scratch, temp, capsys, *, default=False):
    settings = {"tmp_root": str(temp), "tmp_families": ["agenttalk-probe-*"]}
    if not default:
        settings["root"] = str(scratch)
    (repo / ".agenttalk").mkdir()
    (repo / ".agenttalk/config.json").write_text(json.dumps({"scratch": settings}), encoding="utf-8")
    _backdate_tree(repo, 30)
    args = ["--root", str(repo), "janitor"]
    preview = cli.main(args)
    first = capsys.readouterr()
    header = f"agenttalk janitor  repo={repo}  tmp={temp}  scratch={scratch}  mode=REPORT"
    assert first.out.partition("\n")[0] == header, first
    applied = cli.main([*args, "--apply"])
    return (preview, applied), (first.out, capsys.readouterr().out)


def _task(path):
    path.mkdir(parents=True)
    (path / "notes").write_bytes(b"only copy")
    _backdate_tree(path, 30)
    return path


@pytest.mark.parametrize("layout", ["parent", "default", "default-parent"])
def test_projects_beside_a_stale_seat(tmp_path, capsys, monkeypatch, layout):
    base = tmp_path.resolve()
    scratch = base / "atk-scratch"
    repo = (base if layout == "default" else scratch) / "project"
    if layout == "default-parent":
        # The real default is a sibling. Also exercise an enclosing default without a root setting.
        monkeypatch.setattr(janitor, "default_scratch_root", lambda _: scratch)
    other = scratch / "other"
    for project in (repo, other):
        _init_repo(project)
        _task(project / "src")
        _backdate_tree(project, 30)
    stale = _task(scratch / "seat/old")
    calls = _watch_index(monkeypatch)
    codes, reports = _both(repo, scratch, base / "temp", capsys, default=layout != "parent")
    assert not stale.exists(), reports
    for project in (repo, other):
        assert (project / ".git/HEAD").is_file() and (project / "src/notes").read_bytes() == b"only copy", reports
        _git(project, "show", "HEAD:tracked.txt")
        if project.parent == scratch:
            for report in reports:
                assert report.count(f"(kept) {project}\n") == 1, report
                assert str(project / "src") not in report and str(project / ".git") not in report
    assert codes == (0, 0) and not calls
    assert str(stale) in reports[0]


def test_project_markers_and_names_ignore_case(tmp_path, capsys):
    base = tmp_path.resolve()
    repo, scratch = base / "project", base / "atk-scratch"
    _init_repo(repo)
    for name in (".GiT", ".AgentTalk"):
        _task(scratch / name / "old")
        child = scratch / ("with" + name)
        _task(child / "old")
        (child / name).touch()
    codes, reports = _both(repo, scratch, base / "temp", capsys, default=True)
    for child in scratch.iterdir():
        assert (child / "old/notes").is_file(), reports
        assert all(report.count(f"(kept) {child}\n") == 1 for report in reports)
    assert codes == (0, 0)


@pytest.mark.parametrize("case", ["committed", "edited", "denied", "temp", "link", "dotdot"])
def test_tracked_work_below_the_project(tmp_path, capsys, monkeypatch, case):
    base = tmp_path.resolve()
    repo = base / "project"
    _init_repo(repo)
    scratch, temp = repo / "src", base / "temp"
    saved = _task(scratch / "seat/old/deep") / "notes"
    stale = _task(scratch / "seat/older")
    item = saved.parent.parent
    if case == "temp":
        scratch, temp = base / "scratch", item.parent
        item = item.rename(temp / "agenttalk-probe-old")
        saved = item / "deep/notes"
        stale = stale.rename(temp / "agenttalk-probe-older")
    _git(repo, "add", "--", saved.relative_to(repo).as_posix())
    _git(repo, "commit", "-qm", "save")
    if case == "edited":
        saved.write_bytes(b"unfinished")
    if case == "link":
        _directory_link(base / "alias", scratch)
        scratch = base / "alias"
    if case == "dotdot":
        scratch = repo / "../project/src"
    calls = _watch_index(monkeypatch, "denied" if case == "denied" else None)
    try:
        codes, reports = _both(repo, scratch, temp, capsys)
    finally:
        if case == "link":
            scratch.rmdir() if os.name == "nt" else scratch.unlink()
    assert saved.is_file() and saved.read_bytes() == (b"unfinished" if case == "edited" else b"only copy"), reports
    if case == "link":
        assert codes == (1, 1) and not calls and stale.exists()
        assert all("scan refused" in report for report in reports)
    elif case == "denied":
        assert codes == (1, 1) and stale.exists() and len(calls) == 2
        for report in reports:
            assert "not checked" in report and str(stale) in report and str(item) in report
    else:
        assert codes == (0, 0) and not stale.exists() and len(calls) == 2
        listed = item if case == "temp" else scratch / "seat/old"
        for report in reports:
            assert f"REFUSED (kept) {listed}: Git tracks" in report
