"""#1418: the clean-up must not delete a person's own new file or folder because of its name."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from agenttalk import janitor
from test_janitor import _git, _init_repo

OWN_FILES = (".agenttalk-notes.md", ".agenttalk-todo.txt", ".review-notes.md")
OWN_FOLDERS = ("gateway-payments", "probe-results")


def _config(tmp_path: Path, **scratch) -> janitor.JanitorConfig:
    repo = tmp_path / "repo"
    if not repo.exists():
        _init_repo(repo)
        (repo / ".git/info/exclude").write_text(".agenttalk/\n", encoding="utf-8")
    settings = {"root": str(tmp_path / "scratch"), "tmp_root": str(tmp_path / "temp"), **scratch}
    (repo / ".agenttalk").mkdir(exist_ok=True)
    (repo / ".agenttalk/config.json").write_text(json.dumps({"scratch": settings}), encoding="utf-8")
    return janitor.JanitorConfig.load(repo)


def _old(path: Path, *, folder: bool = True) -> Path:
    if folder:
        path.mkdir(parents=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("mine\n", encoding="utf-8")
    then = time.time() - 10 * 86400
    os.utime(path, (then, then))
    return path


def _preview(cfg: janitor.JanitorConfig) -> str:
    return janitor.format_report(janitor.build_report(cfg), cfg, apply=False)


def _line(text: str, path: Path) -> str:
    (found,) = [line for line in text.splitlines() if str(path) in line]
    return found


def test_a_persons_own_names_are_neither_listed_nor_deleted(tmp_path):
    cfg = _config(tmp_path)
    files = [_old(cfg.repo / name, folder=False) for name in OWN_FILES]
    folders = [_old(cfg.repo / name) for name in OWN_FOLDERS]
    owned = _old(cfg.repo / ".review-owned")

    report = janitor.build_report(cfg)
    text = janitor.apply(cfg, report)

    assert [c.path for c in report.candidates] == [owned], text
    assert all(path.exists() for path in files + folders), text
    assert not owned.exists(), text


def test_a_persons_own_task_qa_and_probe_names_stay(tmp_path):
    cfg = _config(tmp_path)
    own = [_old(cfg.repo / name) for name in (".tasks-for-monday", ".qa-notes", ".probe-results")]

    report = janitor.build_report(cfg)
    text = janitor.apply(cfg, report)

    assert report.candidates == [] and all(path.is_dir() for path in own), text


def test_a_name_from_the_settings_still_counts(tmp_path):
    cfg = _config(tmp_path, repo_dir_families=["probe-*"], repo_file_families=[".agenttalk-*.md"])
    notes = _old(cfg.repo / ".agenttalk-notes.md", folder=False)
    probe = _old(cfg.repo / "probe-results")

    text = _preview(cfg)

    assert _line(text, notes).endswith("(leftover name .agenttalk-*.md)"), text
    assert _line(text, probe).endswith("(leftover name probe-*)"), text


def test_each_line_of_the_preview_says_why_it_is_there(tmp_path):
    cfg = _config(tmp_path, tmp_families=["orchard-*"])
    expected = {
        _old(cfg.repo / ".review-owned"): "(leftover name .review-*)",
        _old(cfg.repo / ".coverage", folder=False): "(leftover name .coverage)",
        _old(cfg.repo / ".worktrees" / "plain"): "(a folder under .worktrees/)",
        _old(cfg.scratch_root / "seat" / "task"): "(an old task folder in the scratch root)",
        _old(cfg.tmp_root / "orchard-build"): "(an old temporary item, name orchard-*)",
    }

    text = _preview(cfg)

    for path, why in expected.items():
        assert _line(text, path).endswith(why), text


def test_the_closing_line_says_what_is_deleted_without_a_copy(tmp_path):
    text = _preview(_config(tmp_path))

    assert text.splitlines()[-1] == (
        "re-run with --apply to delete and prune. Before a registered checkout is removed, the changes that Git can "
        "see are saved as a commit. Ignored files in it, and every other file or folder marked for removal above, are "
        "deleted without a copy.")


def test_every_item_marked_for_removal_is_named(tmp_path):
    cfg = _config(tmp_path)
    owned = [_old(cfg.repo / f".review-{number:02}") for number in range(17)]

    text = _preview(cfg)

    assert "candidates: 17 " in text and "more marked" not in text, text
    assert all(_line(text, path) for path in owned), text


def test_without_gits_list_nothing_is_offered_for_removal(tmp_path):
    cfg = _config(tmp_path)
    owned = _old(cfg.repo / ".review-owned")
    report = janitor.build_report(cfg, listing=(None, "broken"))
    text = janitor.format_report(report, cfg, apply=False)

    assert "candidates: 0 " in text and _line(text, owned).startswith("  NOT CHECKED (kept) "), text
    assert "re-run with --apply to delete" not in text, text
    assert text.splitlines()[-1] == (
        "`--apply` would remove nothing: Git's registered checkouts were not listed, so no item above was checked.")


def test_a_link_is_called_a_link(tmp_path):
    cfg = _config(tmp_path)
    for reason, why in (("worktrees-dir", "a link under .worktrees/"),
                        ("scratch-stale", "an old link in the scratch root")):
        candidate = janitor.Candidate(path=cfg.repo / "x", mtime=0, reason=reason, link=True)
        assert janitor._why_listed(candidate, cfg) == why


def test_a_zip_that_both_lists_name_is_named_by_the_file_list(tmp_path):
    cfg = _config(tmp_path)
    archive = _old(cfg.repo / ".review-mine.zip", folder=False)

    assert _line(_preview(cfg), archive).endswith("(leftover name .review-*.zip)")


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
def test_a_kept_checkout_is_not_counted_as_a_candidate(tmp_path, apply):
    cfg = _config(tmp_path)
    busy = cfg.repo / ".worktrees" / "busy"
    _git(cfg.repo, "worktree", "add", "-qb", "busy", str(busy))
    (busy / ".env").write_text("keep", encoding="utf-8")  # any keep reason
    (cfg.repo / ".git/info/exclude").write_text(".agenttalk/\n.env\n", encoding="utf-8")
    _old(cfg.repo / ".review-owned")

    report = janitor.build_report(cfg)
    text = janitor.apply(cfg, report) if apply else janitor.format_report(report, cfg, apply=False)

    assert busy.exists() and len(report.candidates) == 2, text
    assert "candidates: 1 " in text, text
