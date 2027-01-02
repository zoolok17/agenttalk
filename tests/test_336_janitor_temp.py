"""Temporary names can be shared by unrelated projects (#336)."""

import json
import os
from pathlib import Path

import pytest

from agenttalk import cli, doctor, janitor
from test_janitor import _backdate, _backdate_tree, _directory_link, _init_repo


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    repo, temp = root / "project", root / "shared"
    _init_repo(repo)
    (repo / ".agenttalk").mkdir()
    temp.mkdir()
    monkeypatch.setattr(janitor.tempfile, "gettempdir", lambda: str(temp))
    return repo, temp


def _configure(repo, **options):
    settings = {"root": str(repo.parent / "work"), **options}
    (repo / ".agenttalk/config.json").write_text(json.dumps({"scratch": settings}), encoding="utf-8")


def _run(repo, capsys, *flags):
    code = cli.main(["--root", str(repo), "janitor", *flags])
    result = capsys.readouterr()
    assert code == 0, result
    return result.out


def test_gate_run_folders_are_only_reported_when_old(project, capsys):
    repo, temp = project
    _configure(repo)
    old = temp / "agenttalk-dev-gate-old"
    old.mkdir()
    extra = old / "someone-elses-work"
    extra.write_bytes(b"keep")
    _backdate_tree(old, 4)
    young = temp / "agenttalk-dev-gate-young"
    young.mkdir()
    (young / "recent").touch()
    _backdate(young, 4)
    evidence = temp / "agenttalk-dev-gate-result.json"
    evidence.write_bytes(b"{}")
    _backdate(evidence, 4)

    for flags in [(), ("--apply",)]:
        output = _run(repo, capsys, *flags)
        assert f"KEPT {old}" in output
        assert young.name not in output and evidence.name not in output
        assert extra.read_bytes() == b"keep" and evidence.read_bytes() == b"{}"
        assert (young / "recent").exists()


def test_custom_temp_patterns_leave_unmatched_gate_folder_alone(project, capsys):
    repo, temp = project
    _configure(repo, tmp_families=["my-project-*"])
    old = temp / "agenttalk-dev-gate-old"
    old.mkdir()
    _backdate(old, 4)

    preview = _run(repo, capsys)
    applied = _run(repo, capsys, "--apply")
    assert old.is_dir()
    assert old.name not in preview and old.name not in applied


def test_gate_folder_link_is_not_reported_or_removed(project, capsys):
    repo, temp = project
    _configure(repo)
    target = repo.parent / "unrelated"
    target.mkdir()
    link = temp / "agenttalk-dev-gate-link"
    _directory_link(link, target)
    _backdate(link, 4, follow_symlinks=False)

    preview = _run(repo, capsys)
    applied = _run(repo, capsys, "--apply")
    assert janitor.is_link_like(link) and target.is_dir()
    assert link.name not in preview and link.name not in applied


def test_gate_folder_with_denied_status_is_left_alone(project, capsys, monkeypatch):
    repo, temp = project
    _configure(repo)
    old = temp / "agenttalk-dev-gate-denied"
    old.mkdir()
    _backdate(old, 4)
    is_dir = Path.is_dir

    def deny_status(path):
        if path == old:
            raise PermissionError("access denied")
        return is_dir(path)

    monkeypatch.setattr(Path, "is_dir", deny_status)
    _run(repo, capsys, "--apply")
    assert old.exists()


@pytest.mark.parametrize("kind", ["folder", "file", "link"])
@pytest.mark.parametrize("selection", ["missing", "empty", "text", "valid", "foreign", "age", "mixed", "null"])
def test_shared_temp(project, capsys, kind, selection):
    repo, temp = project
    names = {"folder": "pytest-of-team", "file": "surefire-report.txt", "link": "agenttalk-review-link"}
    item = temp / names[kind]
    target = repo.parent / "unrelated"
    target.mkdir()
    sentinel = target / "only-copy"
    sentinel.write_bytes(b"keep")
    if kind == "link":
        _directory_link(item, target)
        _backdate(item, 4, follow_symlinks=False)
    elif kind == "folder":
        item.mkdir()
        (item / "report").write_bytes(b"results")
        _backdate_tree(item, 4)
    else:
        item.write_bytes(b"results")
        _backdate(item, 4)
    other = temp / "unrelated.txt"
    other.write_bytes(b"other project")
    _backdate(other, 4)
    patterns = ["surefire*", "pytest-of-*", "agenttalk-review-*"]
    options = {
        "missing": {}, "age": {"tmp_keep_days": 0}, "empty": {"tmp_families": []},
        "text": {"tmp_families": "surefire*"}, "valid": {"tmp_families": patterns},
        "foreign": {"tmp_families": patterns, "foreign": [item.name]},
        "mixed": {"tmp_families": ["*", 3]}, "null": {"tmp_families": None},
    }
    _configure(repo, **options[selection])
    preview = _run(repo, capsys)
    check = doctor._check_scratch_hygiene(repo)
    applied = _run(repo, capsys, "--apply")
    remove = selection == "valid"
    assert os.path.lexists(item) != remove, applied
    assert sentinel.read_bytes() == b"keep" and other.read_bytes() == b"other project"
    for text in (preview, applied):
        assert f"candidates: {int(remove)} " in text
        if selection in {"text", "mixed", "null"}:
            assert 'scratch.tmp_families' in text and '["my-project-*"]' in text
        if not remove:
            assert any(item.name in line and "kept" in line.lower() for line in text.splitlines())
    if remove:
        assert str(item) in preview and check.data["outside_candidates"] == 1
        assert ("--apply" in check.fix) == (check.data["outside_worktrees"] is not None)
    else:
        assert check is None or (check.data["outside_candidates"] == 0 and "--apply" not in check.fix)
        if kind == "link":
            assert janitor.is_link_like(item)
        else:
            assert (item / "report" if kind == "folder" else item).read_bytes() == b"results"


def test_every_built_in_temporary_name_is_shown_as_kept_without_any_setting(project, capsys):
    """The names stand here in full, not read from the program: a name that is dropped or changed there must fail."""
    repo, temp = project
    names = ["pytest-of-old", "agenttalk-review-old", "agenttalk-reply-old", "agenttalk-gate-old",
             "agenttalk-probe-old", "agenttalk-wf-old", "mockitoboot-old", "surefire-old"]
    for name in names:
        (temp / name).mkdir()
        _backdate_tree(temp / name, 4)
    _configure(repo)
    for flags in ((), ("--apply",)):
        lines = _run(repo, capsys, *flags).splitlines()
        missing = [name for name in names if not any(name in line and "kept" in line.lower() for line in lines)]
        assert not missing, "\n".join(lines)
    assert sorted(entry.name for entry in temp.iterdir()) == sorted(names)


@pytest.mark.parametrize("kind", ["folder", "file", "link"])
def test_older_kept_items_cannot_hide_a_removal_in_the_preview(project, capsys, kind):
    repo, temp = project
    _configure(repo)
    target = repo.parent / "outside"
    target.mkdir()
    (target / "sentinel").write_bytes(b"safe")
    names = [f"{pattern[:-1]}{n}" for pattern in janitor.DEFAULT_TMP_FAMILIES for n in range(2)]
    for name in names:
        path = temp / name
        if kind == "folder":
            path.mkdir()
        elif kind == "link":
            _directory_link(path, target)
        else:
            path.touch()
        _backdate(path, 4, follow_symlinks=kind != "link")
    eligible = repo / ".review-owned"
    eligible.mkdir()
    _backdate(eligible, 2)
    preview = _run(repo, capsys)
    assert "candidates: 1 " in preview and str(eligible) in preview
    assert preview.index(str(eligible)) < preview.index("  KEPT ")
    assert sum(str(temp / name) in preview for name in names) == 15
    assert "1 more kept" in preview and "scratch.tmp_families" in preview
    assert "more marked for removal" not in preview
    _run(repo, capsys, "--apply")
    assert not eligible.exists() and all((temp / name).exists() for name in names)
    assert (target / "sentinel").read_bytes() == b"safe"


def test_the_limit_is_for_kept_temporary_items_only(project, capsys):
    repo, temp = project
    _configure(repo)
    for n in range(17):
        item = temp / f"pytest-of-{n}"
        item.mkdir()
        _backdate(item, 4)
    for n in range(16):
        (repo / f".review-{n}").mkdir()
    preview = _run(repo, capsys)
    assert preview.count(str(repo / ".review-")) == 16 and "more marked for removal" not in preview
    assert preview.rindex(str(repo / ".review-")) < preview.index("  KEPT ")
    assert "2 more kept in the temporary folder" in preview


def test_string_with_wildcard_cannot_select_unrelated_names(project, capsys):
    repo, temp = project
    _configure(repo, tmp_families="surefire*")
    item = temp / "another-project"
    item.write_bytes(b"keep")
    _backdate(item, 4)
    for output in (_run(repo, capsys), _run(repo, capsys, "--apply")):
        assert output.count("scratch.tmp_families") == 1 and '["my-project-*"]' in output
        assert "candidates: 0 " in output
    assert item.read_bytes() == b"keep"


@pytest.mark.parametrize("overlap", ["parent", "item", "contents"])
def test_shared_temp_overlapping_a_task_cannot_be_removed_by_a_second_scan(project, capsys, overlap):
    repo, temp = project
    if overlap == "parent":
        temp = temp / "agent" / "task"
    elif overlap == "item":
        temp = temp / "agent"
    _configure(repo, root=str(repo.parent / "shared"), tmp_root=str(temp))
    shared = temp / "pytest-of-others"
    task = shared / "job"
    task.mkdir(parents=True)
    (task / "results").write_bytes(b"keep")
    _backdate_tree(shared, 12)
    applied = _run(repo, capsys, "--apply")
    assert (task / "results").read_bytes() == b"keep", applied
    assert "candidates: 0 " in applied
