"""#962 round 4: an include.path carried by the environment, or a config file a variable redirects, can hide new files
just like core.excludesFile set directly. Git says which one it was as a scope: `command` is the environment (including
what an include.path pulled in, however deeply nested); `global` or `system` while GIT_CONFIG_GLOBAL or
GIT_CONFIG_SYSTEM is set is a file a variable chose. The user's own files, found through HOME, stay trusted.
"""
# ruff: noqa: F811
import subprocess

import pytest

from agenttalk import assurance, checkpoint, cli, janitor
from agenttalk import git_index_safety as safety
from test_env_excludes_file import _git, _isolated_git, checkout, users_own_global  # noqa: F401 - fixtures
from test_worktree_release import estate, run  # noqa: F401 - fixtures

ROUTES = ["count-include", "parameters-include", "nested-include"]


def _carry_include(monkeypatch, route: str, tmp_path, hide) -> None:
    """core.excludesFile reaches Git only through an include.path that the environment carries."""
    inner = tmp_path / "inner.cfg"
    inner.write_text(f"[core]\n\texcludesFile = {hide.as_posix()}\n", encoding="utf-8")
    target = inner
    if route == "nested-include":
        outer = tmp_path / "outer.cfg"
        outer.write_text(f"[include]\n\tpath = {inner.as_posix()}\n", encoding="utf-8")
        target = outer
    if route == "parameters-include":
        monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'include.path'='{target.as_posix()}'")
    else:
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "include.path")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", target.as_posix())


@pytest.mark.parametrize("route", ROUTES)
def test_an_include_the_environment_carries_is_refused_as_the_environment(checkout, tmp_path, monkeypatch, route):
    repo, hide = checkout
    _carry_include(monkeypatch, route, tmp_path, hide)
    assert _git(repo, "status", "--porcelain") == ""  # the include really hides the new file
    assert safety.excludes_file_reason(repo) == safety.EXCLUDES_FROM_ENVIRONMENT


@pytest.mark.parametrize("route", ROUTES)
def test_every_guarded_reader_refuses_to_call_the_checkout_clean_through_an_include(checkout, tmp_path, monkeypatch,
                                                                                    route):
    repo, hide = checkout
    _carry_include(monkeypatch, route, tmp_path, hide)
    assert janitor.is_dirty_worktree(repo) is True
    assert cli._worktree_clean(repo) is None
    assert cli._git(repo, safety.STATUS_ARGS)[0] == -1
    assert assurance._git_worktree_dirty(repo) is not False
    state = checkpoint.collect_git_state(repo)
    assert state["dirty_files"] is None
    assert state["reason"] == safety.EXCLUDES_FROM_ENVIRONMENT
    assert str(hide) not in state["reason"] and hide.as_posix() not in state["reason"]


@pytest.mark.parametrize("route", ROUTES)
def test_release_refuses_through_an_include_and_keeps_the_checkout(estate, tmp_path, monkeypatch, route):
    _repo, wt, cfg = estate
    (wt / "new.txt").write_text("unsaved work", encoding="utf-8")
    hide = tmp_path / "hide-all"
    hide.write_text("*\n", encoding="utf-8")
    _carry_include(monkeypatch, route, tmp_path, hide)
    code, text = run(cfg, wt)
    assert code != 0 and "core.excludesFile" in text and "environment" in text, text
    assert (wt / "new.txt").read_text(encoding="utf-8") == "unsaved work"


@pytest.mark.parametrize("variable", ["GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"])
def test_a_config_file_a_variable_redirects_is_refused_and_the_variable_is_named(checkout, tmp_path, monkeypatch,
                                                                                variable):
    repo, hide = checkout
    config = tmp_path / "redirected.gitconfig"
    config.write_text(f"[core]\n\texcludesFile = {hide.as_posix()}\n", encoding="utf-8")
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    monkeypatch.setenv(variable, str(config))
    assert _git(repo, "status", "--porcelain") == ""
    reason = safety.excludes_file_reason(repo)
    assert reason is not None and variable in reason and "core.excludesFile" in reason
    assert str(config) not in reason and config.name not in reason  # the name, never the value
    assert "clear" not in reason.lower()
    assert janitor.is_dirty_worktree(repo) is True and cli._worktree_clean(repo) is None
    state = checkpoint.collect_git_state(repo)
    assert state["head"] and state["branch"]
    assert state["dirty_files"] is None
    assert state["reason"] == reason == safety.EXCLUDES_FROM_CONFIG_VARIABLE.format(name=variable)
    assert str(config) not in state["reason"] and config.name not in state["reason"]
    assert str(hide) not in state["reason"] and hide.as_posix() not in state["reason"]


def test_the_users_own_global_file_still_passes_and_so_does_the_repositorys_own_setting(checkout, tmp_path,
                                                                                         monkeypatch):
    repo, hide = checkout
    ignore = tmp_path / "my-ignores"
    ignore.write_text("*.log\n", encoding="utf-8")
    users_own_global(monkeypatch, tmp_path, f"[core]\n\texcludesFile = {ignore.as_posix()}\n")
    assert safety.excludes_file_reason(repo) is None
    _git(repo, "config", "--local", "core.excludesFile", hide.as_posix())
    assert safety.excludes_file_reason(repo) is None  # the repository's own config is the repository's own


OLD_GIT = (129, b"", b"error: unknown option `show-scope'")
UNKNOWN_SCOPE = (0, b"nowhere\tfile:x\ty\n", b"")


@pytest.mark.parametrize("answer", [OLD_GIT, UNKNOWN_SCOPE])
def test_a_git_that_cannot_say_the_scope_refuses(checkout, monkeypatch, answer):
    repo, _hide = checkout
    real = subprocess.run

    def old_git(command, *args, **kwargs):
        if "--show-scope" in command:
            return subprocess.CompletedProcess(command, answer[0], answer[1], answer[2])
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", old_git)
    assert safety.excludes_file_reason(repo) == safety.EXCLUDES_UNKNOWN
    assert janitor.is_dirty_worktree(repo) is True and cli._worktree_clean(repo) is None
