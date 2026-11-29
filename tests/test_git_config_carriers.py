"""#949: Git's configuration carriers cannot move the work tree of agenttalk's `git -C <root>` reads.

Each carrier sets core.worktree to a decoy whose files equal the last commit, so a read that followed it would see a
clean checkout at the decoy. Git honours core.worktree only from the repository's own config (P1) and GIT_WORK_TREE
(P2, refused since #945); the two controls prove these checks see a real move.
"""

import subprocess
from pathlib import Path

import pytest

from agenttalk import git_index_safety, janitor


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A dirty checkout (an edited file and a new one), a decoy holding its last commit, and Git isolated from the
    machine's own configuration."""
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty.cfg"))
    for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_SYSTEM"):
        monkeypatch.delenv(name, raising=False)
    repo, decoy = tmp_path / "intended", tmp_path / "decoy"
    decoy.mkdir()
    (decoy / "f.txt").write_bytes(b"v1\n")
    assert _git("init", "-q", str(repo)).returncode == 0
    (repo / "f.txt").write_bytes(b"v1\n")
    _git("-C", str(repo), "add", "f.txt")
    assert _git("-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid",
                "commit", "-q", "-m", "v1").returncode == 0
    (repo / "f.txt").write_bytes(b"v2 unsaved\n")
    (repo / "u.txt").write_bytes(b"unsaved\n")
    sets = tmp_path / "worktree.cfg"
    sets.write_text(f"[core]\n\tworktree = {decoy.as_posix()}\n", encoding="utf-8")
    includes = tmp_path / "include.cfg"
    includes.write_text(f"[include]\n\tpath = {sets.as_posix()}\n", encoding="utf-8")
    return repo, decoy, sets, includes


def _seen(repo):
    """What the read runners see: `_checkout_root`'s top level and the janitor's status lines."""
    top = _git("-C", str(repo), "rev-parse", "--show-toplevel").stdout.strip()
    status = _git("-C", str(repo), *git_index_safety.STATUS_ARGS).stdout.splitlines()
    return Path(top).resolve(), status


@pytest.mark.parametrize("form", ["F1-count-pair", "F2-parameters", "F3-global-file", "F4-system-file",
                                  "F5-global-include"])
def test_a_configuration_carrier_does_not_move_the_work_tree(checkout, monkeypatch, form):
    repo, decoy, sets, includes = checkout
    carrier = {"F1-count-pair": {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.worktree",
                                 "GIT_CONFIG_VALUE_0": decoy.as_posix()},
               "F2-parameters": {"GIT_CONFIG_PARAMETERS": f"'core.worktree'='{decoy.as_posix()}'"},
               "F3-global-file": {"GIT_CONFIG_GLOBAL": str(sets)},
               "F4-system-file": {"GIT_CONFIG_SYSTEM": str(sets)},
               "F5-global-include": {"GIT_CONFIG_GLOBAL": str(includes)}}[form]
    for name, value in carrier.items():
        monkeypatch.setenv(name, value)
    if form == "F4-system-file":
        monkeypatch.delenv("GIT_CONFIG_NOSYSTEM")
    assert _seen(repo) == (repo.resolve(), [" M f.txt", "?? u.txt"])
    assert janitor.is_dirty_worktree(repo)
    assert git_index_safety.check_hidden_index(repo).state == "safe"


@pytest.mark.parametrize("control", ["P1-repository-config", "P2-GIT_WORK_TREE"])
def test_the_controls_show_a_real_move(checkout, monkeypatch, control):
    repo, decoy, _sets, _includes = checkout
    if control == "P1-repository-config":
        _git("-C", str(repo), "config", "core.worktree", decoy.as_posix())
    else:
        monkeypatch.setenv("GIT_WORK_TREE", decoy.as_posix())
        assert git_index_safety.git_repository_override() == "GIT_WORK_TREE"  # agenttalk refuses it (#945)
    assert _seen(repo) == (decoy.resolve(), [])  # a moved work tree looks clean at the decoy
