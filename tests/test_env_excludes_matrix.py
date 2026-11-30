"""#962 round 5: an oracle matrix for the core.excludesFile guard.

The guard asks `git config` where core.excludesFile comes from, but what matters is whether `git status` hides a new
file. The two can read different configuration (GIT_CONFIG redirects only `git config`). This test asks real Git the
second question directly (status with and without `-c core.excludesFile=`) for every combination of a carrier and a
query-only redirect, and requires the guard to refuse whenever the file is hidden by anything but the user's own files.
"""
# ruff: noqa: F811
import pytest

from agenttalk import checkpoint, janitor
from agenttalk import git_index_safety as safety
from test_env_excludes_file import _carry_excludes_file, _git, _isolated_git, checkout, users_own_global  # noqa: F401
from test_env_excludes_include import _carry_include

STATUS = ["status", "--porcelain", "--untracked-files=all"]
CARRIERS = ["none", "count", "parameters", "include-count", "include-parameters", "global-file", "system-file", "home"]
REDIRECTS = ["none", "empty", "missing", "harmless"]


def _carry(kind, monkeypatch, tmp_path, hide) -> None:
    if kind in ("count", "parameters"):
        _carry_excludes_file(monkeypatch, "count-pair" if kind == "count" else "parameters", hide)
    elif kind in ("include-count", "include-parameters"):
        route = "count-include" if kind == "include-count" else "parameters-include"
        _carry_include(monkeypatch, route, tmp_path, hide)
    elif kind in ("global-file", "system-file"):
        config = tmp_path / "carrier.gitconfig"
        config.write_text(f"[core]\n\texcludesFile = {hide.as_posix()}\n", encoding="utf-8")
        if kind == "system-file":
            monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
        monkeypatch.setenv("GIT_CONFIG_GLOBAL" if kind == "global-file" else "GIT_CONFIG_SYSTEM", str(config))
    elif kind == "home":
        users_own_global(monkeypatch, tmp_path, f"[core]\n\texcludesFile = {hide.as_posix()}\n")


def _redirect(kind, monkeypatch, tmp_path) -> None:
    """A variable that changes what `git config` reads but not what `git status` reads."""
    if kind == "none":
        return
    target = tmp_path / "query-only.cfg"
    if kind == "empty":
        target.write_text("", encoding="utf-8")
    elif kind == "harmless":
        other = tmp_path / "harmless-ignores"
        other.write_text("*.nothing\n", encoding="utf-8")
        target.write_text(f"[core]\n\texcludesFile = {other.as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG", str(target))


@pytest.mark.parametrize("redirect", REDIRECTS)
@pytest.mark.parametrize("carrier", CARRIERS)
def test_the_guard_refuses_whenever_status_hides_the_new_file_except_for_the_users_own_files(
        checkout, tmp_path, monkeypatch, carrier, redirect):
    repo, hide = checkout
    _carry(carrier, monkeypatch, tmp_path, hide)
    _redirect(redirect, monkeypatch, tmp_path)
    shown = _git(repo, "-c", "core.excludesFile=", *STATUS)
    hidden = _git(repo, *STATUS) != shown
    assert "new.txt" in shown  # the oracle itself works
    reason = safety.excludes_file_reason(repo)
    if carrier == "none":
        assert not hidden and reason is None
    elif carrier == "home":
        assert hidden and reason is None  # the trust line: the user's own file
    else:
        assert hidden, "this route no longer hides the file, so the matrix does not test it"
        assert reason is not None, f"status hides the new file through {carrier} with GIT_CONFIG={redirect}"


RUNTIME_CARRIERS = ["count", "parameters", "include-count", "include-parameters", "global-file", "system-file"]


@pytest.mark.parametrize("carrier", RUNTIME_CARRIERS)
def test_a_git_config_redirect_does_not_let_janitor_or_checkpoint_call_the_checkout_clean(
        checkout, tmp_path, monkeypatch, carrier):
    repo, hide = checkout
    _carry(carrier, monkeypatch, tmp_path, hide)
    _redirect("empty", monkeypatch, tmp_path)
    assert janitor.is_dirty_worktree(repo) is True
    assert checkpoint.collect_git_state(repo)["dirty_files"] != 0
