"""#946: `janitor` and `lane gc` refuse a store folder that has no Git repository of its own.

A store (the folder with `.agenttalk`) inside another repository, with no `.git` of its own, makes Git find the OUTER
repository from the store folder. The janitor and `lane gc` then pruned and counted the registrations of that whole
repository as the store's. Each refused command is compared with the outer repository's references and registrations
before and after. Lanes keep working in such a store on purpose (#788: `lane assign`, `deliver` and `abandon` act on
lanes agenttalk made), and an ordinary repository and a linked worktree are the controls that keep working."""

from __future__ import annotations

import json
import os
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
    common = _git(outer, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    return Path(common) / "worktrees" / "gone"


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


@pytest.fixture
def bare_nested(tmp_path):
    """A BARE outer repository with a store inside it (`outer.git/team`): Git finds no work tree there, yet the
    repository's checkout registrations are still reachable from the store folder."""
    src = tmp_path / "src"
    base = _init_repo(src)
    outer = tmp_path / "outer.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(src), str(outer)], check=True)
    team = outer / "team"
    team.mkdir()
    _store(team)
    return outer, team, base


@pytest.mark.parametrize("argv", [("janitor",), ("janitor", "--apply"), ("lane", "gc")],
                         ids=["janitor-report", "janitor-apply", "lane-gc"])
def test_a_store_inside_a_bare_repository_is_refused(bare_nested, tmp_path, capsys, argv):
    """Git's answer there is "must be run in a work tree", not "not a git repository": it is not "no repository"."""
    outer, team, _base = bare_nested
    stale = _stale_registration(outer, tmp_path)
    before = _outer_state(outer)
    code = _run(team, *argv)
    err = capsys.readouterr().err
    assert code == 2 and "could not establish" in err, (code, err)
    assert stale.is_dir() and _outer_state(outer) == before


# --- the controls: a store with a repository of its own keeps working ------------------------------------------------

def test_an_ordinary_repository_store_keeps_working(tmp_path, capsys):
    base = _init_repo(tmp_path / "repo")
    repo = tmp_path / "repo"
    _store(repo)
    assert _assign(repo, base, "c1", "--worktrees-root", ".worktrees") == 0, capsys.readouterr().err
    assert "lane/c1" in _git(repo, "branch", "--list", "lane/c1")
    assert _run(repo, "janitor") == 0


def test_a_store_with_no_repository_at_all_keeps_working(tmp_path, capsys):
    """Only Git's own "not a git repository" answer means there is nothing to confuse."""
    folder = tmp_path / "plain"
    folder.mkdir()
    _store(folder)
    assert safety.store_repository_text(folder) is None
    assert cli._store_repository_refusal("janitor", folder) is None and capsys.readouterr().err == ""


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


def _git_answers(returncode, stdout=b"", stderr=b""):
    return lambda command, **kwargs: subprocess.CompletedProcess(command, returncode, stdout, stderr)


@pytest.mark.parametrize("answer, owns_nothing", [
    (_git_answers(128, stderr=b"fatal: not a git repository (or any of the parent directories): .git"), True),
    (_git_answers(128, stderr=b"fatal: detected dubious ownership in repository at 'x'"), False),
    (_git_answers(128, stderr=b"fatal: this operation must be run in a work tree"), False),
    (_git_answers(1, stderr=b"fatal: something else"), False),
    (_git_answers(0, stdout=b"not-a-folder" + os.linesep.encode()), False),
], ids=["not-a-repository", "dubious-ownership", "bare", "other-failure", "unusable-answer"])
def test_only_gits_own_not_a_repository_answer_means_no_repository(tmp_path, monkeypatch, answer, owns_nothing):
    """Every other failure to find the top level refuses (fail closed): the bot's P2 on #965."""
    monkeypatch.setattr(subprocess, "run", answer)
    assert (safety.store_repository_text(tmp_path) is None) is owns_nothing


def test_words_in_a_path_cannot_turn_another_git_failure_into_no_repository(tmp_path, capsys):
    """Git quotes paths in other errors. In a repository under a folder named "not a git repository", an invalid `.git`
    file says "invalid gitfile format: <path>": the repository exists, so the store is not "without a repository"."""
    outer = tmp_path / "not a git repository"
    _init_repo(outer)
    team = outer / "team"
    team.mkdir()
    (team / ".git").write_text("not a gitfile", encoding="utf-8")
    _store(team)
    assert safety.store_repository_text(team) == safety.STORE_REPOSITORY_UNKNOWN
    assert _run(team, "janitor") == 2 and "could not establish" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["not a git repository", "an ordinary name"])
def test_a_missing_folder_is_not_no_repository_whatever_its_name_says(tmp_path, name):
    """Git: "cannot change to '<path>'": a folder that is not there is a failure Git cannot answer, not a verdict."""
    assert safety.store_repository_text(tmp_path / name / "team") == safety.STORE_REPOSITORY_UNKNOWN


@pytest.mark.parametrize("flags", [[], ["--delete"]], ids=["discover", "delete"])
def test_lane_gc_refuses_before_it_reads_the_configuration(nested, monkeypatch, capsys, flags):
    _outer, team, _base = nested
    reads = []
    real = Store.load_config
    monkeypatch.setattr(Store, "load_config", lambda self, *a, **k: (reads.append(1), real(self, *a, **k))[1])
    assert _run(team, "lane", "gc", *flags) == 2
    assert WHY in capsys.readouterr().err and reads == []


def test_lane_gc_shows_the_repository_refusal_even_when_the_configuration_is_malformed(nested, capsys):
    _outer, team, _base = nested
    (team / ".agenttalk" / "config.json").write_text("{not json", encoding="utf-8")
    code = _run(team, "lane", "gc")
    err = capsys.readouterr().err
    assert code == 2 and WHY in err, err
