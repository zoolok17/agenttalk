"""#1366: `janitor --apply` keeps a folder below `.worktrees` that Git does not list when it holds a store.

The table: a folder Git lists or not, against what is in it, in the preview and with `--apply`. Real Git in
throwaway repositories.
"""

import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from agenttalk import janitor
from test_janitor import _git, _init_repo

CONTENT = ("store-top", "store-deep", "env-file", "link-out", "unreadable", "ordinary")
UNLISTED_KEPT = "protected worktree content: "
# What the report says about the folder, for each cell that keeps it: (Git lists it, content).
SAYS = {
    (True, "store-top"): "protected worktree content: .agenttalk",
    (True, "store-deep"): "protected worktree content: .agenttalk",
    (True, "env-file"): "protected worktree content: .env",
    (True, "link-out"): "ignored content is not disposable",
    (True, "unreadable"): "refusing to remove",  # already refused when the list is made, listed or not
    (False, "store-top"): UNLISTED_KEPT + ".agenttalk",
    (False, "store-deep"): UNLISTED_KEPT + ".agenttalk",
    (False, "env-file"): UNLISTED_KEPT + ".env",
    (False, "unreadable"): "refusing to remove",
    # #842 point 4 (B): a folder in .worktrees that Git does not list and that has no .git is kept for a person to look
    # at, whatever it holds (zteam: keeping ordinary unknown folders there is what we want).
    (False, "link-out"): "has no .git file",
    (False, "ordinary"): "has no .git file",
}
STORES = {"store-top": ".agenttalk/records", "store-deep": "a/b/.AgentTalk/records", "env-file": "a/.env"}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))  # the sweep also looks at the temporary folder
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / ".git/info/exclude").write_text(".agenttalk/\n.env\nout\n", encoding="utf-8")
    (repo / ".worktrees").mkdir()
    return janitor.JanitorConfig.load(repo)


def _folder(cfg, listed: bool) -> Path:
    folder = cfg.repo / ".worktrees" / "left"
    if listed:
        _git(cfg.repo, "worktree", "add", "-qb", "left", str(folder))
    else:
        folder.mkdir()
        (folder / "notes.txt").write_text("x", encoding="utf-8")
    return folder


def _put(folder: Path, content: str, tmp_path: Path, monkeypatch) -> Path | None:
    """Fill the folder as the column says. The file whose survival the table reports, if there is one."""
    if content in STORES:
        kept = folder / STORES[content]
        kept.parent.mkdir(parents=True)
        kept.write_text("irreplaceable", encoding="utf-8")
        return kept
    if content == "link-out":
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "precious.txt").write_text("irreplaceable", encoding="utf-8")
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(outside), str(folder / "out"))
        else:
            os.symlink(outside, folder / "out", target_is_directory=True)
        return outside / "precious.txt"
    if content == "unreadable":
        closed = folder / "closed"
        closed.mkdir()
        real = janitor._safe_iterdir
        monkeypatch.setattr(
            janitor, "_safe_iterdir",
            lambda path: ([], (path, "access is denied")) if Path(path).name == "closed" else real(path))
    return None


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
@pytest.mark.parametrize("content", CONTENT)
@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
def test_leftover_table(listed, content, apply, cfg, tmp_path, monkeypatch):
    folder = _folder(cfg, listed)
    watched = _put(folder, content, tmp_path, monkeypatch)
    report = janitor.build_report(cfg)
    text = janitor.apply(cfg, report) if apply else janitor.format_report(report, cfg, apply=False)
    there, file_there = folder.exists(), watched is not None and watched.exists()
    lines = [line for line in text.splitlines() if "left" in line or "protected" in line or "refusing" in line]
    if os.environ.get("TABLE_OUT"):  # record a cell (used to compare the base) instead of judging it
        with open(os.environ["TABLE_OUT"], "a", encoding="utf-8") as out:
            out.write(json.dumps([listed, content, apply, there, file_there, lines]) + "\n")
        return
    says = SAYS.get((listed, content))
    if listed and content == "link-out" and os.name != "nt":
        pytest.skip("a symbolic link in a listed checkout is judged by the existing rules, not by this change")
    if says and not (listed and not apply):  # the preview does not look into a listed checkout
        assert says.casefold() in text.casefold(), text  # a name is shown as it is spelled on disk
    assert there == (not apply or says is not None), text
    if watched is not None:
        assert file_there == (there or content == "link-out"), text


@pytest.mark.parametrize("when", ["after-the-list", "at-the-delete"])
def test_a_store_made_after_the_list_keeps_the_folder(cfg, monkeypatch, when):
    folder = _folder(cfg, listed := when == "at-the-delete")  # #842 point 4 keeps an unlisted one at the first look
    report = janitor.build_report(cfg)

    def make_store():
        (folder / ".agenttalk").mkdir(exist_ok=True)

    if when == "after-the-list":
        make_store()
    else:  # after every check made before the delete but the last
        real = janitor._checkouts_changed
        monkeypatch.setattr(janitor, "_checkouts_changed", lambda *args: (make_store(), real(*args))[1])
    text = janitor.apply(cfg, report)
    assert (folder / ".agenttalk").is_dir() and (folder / (".git" if listed else "notes.txt")).exists(), text
    assert "REFUSED (kept)" in text and UNLISTED_KEPT in text, text


def test_a_part_that_can_no_longer_be_read_keeps_the_folder(cfg, tmp_path, monkeypatch):
    folder = _folder(cfg, listed=False)
    report = janitor.build_report(cfg)
    _put(folder, "unreadable", tmp_path, monkeypatch)
    text = janitor.apply(cfg, report)
    assert (folder / "notes.txt").is_file() and "could not check worktree contents" in text, text


@pytest.mark.parametrize(
    "settings,store",
    [
        ({"root": ".worktrees"}, "left/task/.agenttalk/records"),
        ({"repo_dir_families": [".work*"]}, "left/task/.agenttalk/records"),
        ({}, ".AgentTalk/records"),
        ({"root": ".worktrees/left"}, "left/.agenttalk/a/records"),
    ],
    ids=["scratch-root-is-worktrees", "a-family-names-worktrees", "the-store-is-the-leftover", "a-rule-inside-a-store"],
)
def test_no_rule_takes_a_store_below_worktrees(cfg, settings, store):
    files = [cfg.repo / ".worktrees" / store, cfg.repo / ".worktrees" / Path(store).parts[0] / "other.txt"]
    for file in files:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("irreplaceable", encoding="utf-8")
    if "root" in settings:
        cfg.scratch_root, cfg.keep_days = cfg.repo / settings["root"], 0
    cfg.repo_dir_families = settings.get("repo_dir_families", cfg.repo_dir_families)
    text = janitor.apply(cfg, janitor.build_report(cfg))
    assert files[0].read_text(encoding="utf-8") == "irreplaceable", text
    if store.startswith("left/task"):  # the task folder that holds the store is kept whole
        assert files[0].parent.parent.is_dir(), text


@pytest.mark.parametrize("apply", [False, True], ids=["preview", "apply"])
def test_a_scratch_root_elsewhere_sweeps_as_before(cfg, tmp_path, apply):
    cfg.scratch_root, cfg.keep_days = tmp_path / "scratch", 0
    task = cfg.scratch_root / "agent" / "task"  # a throwaway project of a test, with a store of its own
    (task / ".agenttalk").mkdir(parents=True)
    report = janitor.build_report(cfg)
    text = janitor.apply(cfg, report) if apply else janitor.format_report(report, cfg, apply=False)
    assert task.exists() == (not apply) and "protected" not in text, text


def test_a_folder_that_is_gone_after_the_list_is_absent_not_kept(cfg, tmp_path):
    folder = _folder(cfg, listed=False)
    report = janitor.build_report(cfg)
    folder.rename(tmp_path / "moved-away")
    text = janitor.apply(cfg, report)
    assert "absent: 1" in text and "REFUSED" not in text, text


def test_a_failed_look_at_a_folder_is_not_taken_as_gone(cfg, monkeypatch):
    folder = _folder(cfg, listed=False)
    candidate = janitor.Candidate(path=folder, mtime=0, reason="worktrees-dir")

    def cannot_tell(path):
        raise PermissionError(13, "access is denied")

    monkeypatch.setattr(janitor, "_exists", cannot_tell)
    monkeypatch.setattr(janitor, "_safe_iterdir", lambda path: ([], (path, "access is denied")))
    assert "could not check" in janitor._leftover_keep_reason(candidate, cfg)


def test_a_scratch_folder_with_a_store_is_still_swept(cfg):
    task = cfg.tmp_root / "pytest-of-someone"  # a throwaway project of a test run
    (task / ".agenttalk").mkdir(parents=True)
    candidate = janitor.Candidate(path=task, mtime=0, reason="tmp")
    assert janitor._leftover_keep_reason(candidate, cfg) is None


def test_a_delete_that_fails_part_way_does_not_send_a_person_to_a_store(cfg, monkeypatch):
    folder = _folder(cfg, listed=True)  # #842 point 4: an unlisted one is kept before any delete
    report = janitor.build_report(cfg)

    def fails_and_leaves_a_store(path):
        shutil.rmtree(path)
        (path / ".agenttalk").mkdir(parents=True)
        raise PermissionError(13, "access is denied")

    monkeypatch.setattr(janitor, "_rmtree", fails_and_leaves_a_store)
    text = janitor.apply(cfg, report)
    assert report.apply_failed and folder.exists(), text
    assert "removal started and stopped, do not remove it by hand" in text, text
    assert "protected worktree content" in text and "before you remove the rest" not in text, text
