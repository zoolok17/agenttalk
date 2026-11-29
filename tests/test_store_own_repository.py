"""#946: `janitor` and `lane gc` refuse a store folder that has no Git repository of its own.

A store (the folder with `.agenttalk`) inside another repository, with no `.git` of its own, makes Git find the OUTER
repository from the store folder. The janitor and `lane gc` then pruned and counted the registrations of that whole
repository as the store's. Each refused command is compared with the outer repository's references and registrations
before and after. Lanes keep working in such a store on purpose (#788: `lane assign`, `deliver` and `abandon` act on
lanes agenttalk made), and an ordinary repository and a linked worktree are the controls that keep working."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import git_index_safety as safety
from agenttalk.store import Store

WHY = "no Git repository of its own"


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout


def _init_repo(folder: Path) -> str:
    """A repository with one commit on `main` and a branch `feature`; returns the commit."""
    folder.mkdir(parents=True, exist_ok=True)
    _git(folder, "init", "-q", "-b", "main")
    (folder / ".gitignore").write_text(".agenttalk/\n.worktrees/\n", encoding="utf-8")
    (folder / "src" / "core").mkdir(parents=True)
    (folder / "src" / "core" / "a.py").write_text("base\n", encoding="utf-8")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-q", "-m", "base")
    _git(folder, "branch", "feature")
    return _git(folder, "rev-parse", "HEAD").strip()


def _store(folder: Path) -> Store:
    """An initialised store with the `core` domain; the janitor's folders stay inside the test's own folder."""
    store = Store(folder)
    store.init(["lead", "dev"])
    store.set_role("lead", "lead")
    (store.dir / "domains.json").write_text(json.dumps({"schema_version": 1, "domains": {"core": {
        "title": "Core", "owners": {"agents": ["dev"]}, "owned_globs": ["src/core/**"]}}, "shared_paths": []}),
        encoding="utf-8")
    config = json.loads((store.dir / "config.json").read_text(encoding="utf-8"))
    config["scratch"] = {"root": str(folder.parent / "scratch"), "tmp_root": str(folder.parent / "tmp")}
    (store.dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return store


def _outer_state(outer: Path) -> str:
    """Every reference and every checkout registration of the repository: it must not change when a command refuses."""
    return _git(outer, "for-each-ref") + _git(outer, "worktree", "list", "--porcelain")


@pytest.fixture
def nested(tmp_path):
    """An outer repository and, inside it, a store with no `.git` of its own."""
    outer = tmp_path / "outer"
    base = _init_repo(outer)
    team = outer / "team"
    team.mkdir()
    _store(team)
    return outer, team, base


def _run(root: Path, *argv: str) -> int:
    return cli.main(["--root", str(root), *argv])


def _assign(root: Path, base: str, lane: str, *extra: str) -> int:
    return _run(root, "lane", "assign", "--id", lane, "--from", "lead", "--assignee", "dev", "--domain", "core",
                "--base", base, "--target", "main", *extra)


ADVISORY = ("--advisory", "--no-worktree", "--worktree-waiver-reason", "advisory test")


def _stale_registration(outer: Path, tmp_path: Path) -> Path:
    """A checkout registered in `outer` whose folder is gone: what `git worktree prune` would delete."""
    gone = tmp_path / "gone"
    _git(outer, "worktree", "add", "-q", "-b", "gone", str(gone), "main")
    shutil.rmtree(gone)
    return outer / ".git" / "worktrees" / "gone"


def test_lanes_keep_working_in_a_nested_store(nested, capsys):
    """Nothing here is refused: the lane's checkout and branch are made by agenttalk, in the repository it sits in."""
    outer, team, base = nested
    assert _assign(team, base, "n1", "--worktrees-root", ".worktrees") == 0, capsys.readouterr().err
    assert "lane/n1" in _git(outer, "branch", "--list", "lane/n1")
    assert _run(team, "lane", "abandon", "--id", "n1", "--target", "main") == 0, capsys.readouterr().err


@pytest.mark.parametrize("flags", [[], ["--delete"]], ids=["discover", "delete"])
def test_lane_gc_refuses_a_nested_store(nested, tmp_path, capsys, flags):
    """`lane gc` lists the registered checkouts and, with --delete, removes them and their branches."""
    outer, team, _base = nested
    stale = _stale_registration(outer, tmp_path)
    before = _outer_state(outer)
    code = _run(team, "lane", "gc", *flags)
    err = capsys.readouterr().err
    assert code == 2 and WHY in err and "agenttalk lane gc" in err, (code, err)
    assert stale.is_dir() and _outer_state(outer) == before


@pytest.mark.parametrize("flags", [[], ["--apply"]], ids=["report", "apply"])
def test_janitor_refuses_a_nested_store_and_leaves_the_outer_registrations(nested, tmp_path, capsys, flags):
    outer, team, _base = nested
    stale = _stale_registration(outer, tmp_path)
    before = _outer_state(outer)
    code = _run(team, "janitor", *flags)
    captured = capsys.readouterr()
    assert code == 2 and WHY in captured.err and "agenttalk janitor" in captured.err, (code, captured.err)
    assert "gone" not in captured.out                     # the outer registrations are not counted as the store's
    assert stale.is_dir() and _outer_state(outer) == before


def test_janitor_release_refuses_a_nested_store(nested, tmp_path, capsys):
    outer, team, _base = nested
    before = _outer_state(outer)
    code = _run(team, "janitor", "--release", str(tmp_path / "somewhere"))
    err = capsys.readouterr().err
    assert code == 2 and WHY in err, (code, err)
    assert _outer_state(outer) == before


# --- the controls: a store with a repository of its own keeps working ------------------------------------------------

def test_an_ordinary_repository_store_keeps_working(tmp_path, capsys):
    base = _init_repo(tmp_path / "repo")
    repo = tmp_path / "repo"
    _store(repo)
    assert _assign(repo, base, "c1", "--worktrees-root", ".worktrees") == 0, capsys.readouterr().err
    assert "lane/c1" in _git(repo, "branch", "--list", "lane/c1")
    assert _run(repo, "janitor") == 0


def test_a_linked_worktree_store_keeps_working(tmp_path, capsys):
    """The `.git` of a linked worktree is a file: Git's top level is still the store folder, so nothing is refused."""
    base = _init_repo(tmp_path / "main-checkout")
    side = tmp_path / "side"
    _git(tmp_path / "main-checkout", "worktree", "add", "-q", "-b", "side", str(side), "main")
    assert (side / ".git").is_file()
    _store(side)
    assert _assign(side, base, "c2", "--worktrees-root", ".worktrees") == 0, capsys.readouterr().err
    assert _run(side, "janitor") == 0


# --- the check itself -------------------------------------------------------------------------------------------------

def test_the_check_names_a_store_that_is_not_its_repositorys_top_level(nested, tmp_path):
    outer, team, _base = nested
    text = safety.store_repository_text(team)
    assert text and WHY in text and str(outer) not in text and str(team) not in text   # no path is printed
    assert safety.store_repository_text(outer) is None                                  # the top level itself
    plain = tmp_path / "plain"
    plain.mkdir()
    assert safety.store_repository_text(plain) is None    # no repository at all: nothing to confuse


@pytest.mark.parametrize("failure", [FileNotFoundError("git"), subprocess.TimeoutExpired("git", 15)],
                         ids=["not-started", "no-answer"])
def test_the_check_never_takes_a_silent_git_as_the_store_owning_the_repository(nested, monkeypatch, failure):
    """Git that cannot be started or does not answer is not "no outer repository": the janitor refuses to go on."""
    _outer, team, _base = nested

    def no_git(*args, **kwargs):
        raise failure

    monkeypatch.setattr(subprocess, "run", no_git)
    assert safety.store_repository_text(team) == safety.STORE_REPOSITORY_UNKNOWN
    assert _run(team, "janitor") == 2
