"""#962: Git configuration carried by the environment can hide new files from agenttalk's dirty checks.

`core.excludesFile`, set through GIT_CONFIG_PARAMETERS or a numbered GIT_CONFIG_COUNT pair and naming a file that holds
`*`, hides an unsaved new file from `git status`: the checkout then looked clean. The status reads that inherit the
environment (the janitor's runner, the CLI's `_git`, the release status line) now ask Git where `core.excludesFile`
comes from and do not report a checkout clean when the answer is "the command line" (the environment) or cannot be had.

Four cases are paired: the hidden new file, a normal global ignore file, a harmless environment setting, and a read
that fails. `acceptance.verify_project` and dev-gate's status helper already remove every `GIT_` variable; they get
regression checks only.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agenttalk import acceptance, cli, dev_gate, janitor
from agenttalk import git_index_safety as safety
from test_worktree_release import estate, run  # noqa: F401 - the release status line needs a registered checkout

FORMS = ["count-pair", "parameters"]
STATUS = ["status", "--porcelain=v1", "--untracked-files=all"]


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, encoding="utf-8", check=True).stdout


@pytest.fixture(autouse=True)
def _isolated_git(tmp_path, monkeypatch):
    """Git sees none of the machine's own configuration and no carrier unless a test sets one."""
    empty = tmp_path / "empty.gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_SYSTEM"):
        monkeypatch.delenv(name, raising=False)


def _carry_excludes_file(monkeypatch, form: str, path: Path) -> None:
    if form == "count-pair":
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.excludesFile")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", path.as_posix())
    else:
        monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'core.excludesfile'='{path.as_posix()}'")


def users_own_global(monkeypatch, tmp_path: Path, text: str) -> None:
    """The user's own global config, found the normal way (under HOME), not through GIT_CONFIG_GLOBAL."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(text, encoding="utf-8")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


@pytest.fixture
def checkout(tmp_path):
    """A committed checkout with one UNSAVED NEW file, and a file that holds `*`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("v1", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "base")
    (repo / "new.txt").write_text("unsaved work", encoding="utf-8")
    hide = tmp_path / "hide-everything"
    hide.write_text("*\n", encoding="utf-8")
    return repo, hide


# --- 1. the hidden new file ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("form", FORMS)
def test_a_carried_excludes_file_does_not_make_a_checkout_with_new_work_look_clean(checkout, monkeypatch, form):
    repo, hide = checkout
    _carry_excludes_file(monkeypatch, form, hide)
    assert _git(repo, "status", "--porcelain") == ""          # the carrier really hides the new file from Git
    assert janitor.is_dirty_worktree(repo) is True            # the janitor's yes/no: unconfirmed counts as dirty
    assert cli._worktree_clean(repo) is None                  # the CLI's: unavailable, never True


# --- 2. a normal global ignore file keeps working -----------------------------------------------------------------

def test_a_users_global_ignore_file_keeps_hiding_what_it_names(checkout, tmp_path, monkeypatch):
    repo, _hide = checkout
    (repo / "new.txt").unlink()
    ignore = tmp_path / "my-ignores"
    ignore.write_text("*.log\n", encoding="utf-8")
    users_own_global(monkeypatch, tmp_path, f"[core]\n\texcludesFile = {ignore.as_posix()}\n")
    (repo / "editor.log").write_text("noise", encoding="utf-8")
    assert janitor.is_dirty_worktree(repo) is False and cli._worktree_clean(repo) is True
    (repo / "real-work.txt").write_text("unsaved", encoding="utf-8")
    assert janitor.is_dirty_worktree(repo) is True


# --- 3. a harmless environment setting -----------------------------------------------------------------------------

@pytest.mark.parametrize("key, value", [("user.name", "someone"), ("core.autocrlf", "false")])
def test_a_harmless_environment_setting_changes_nothing(checkout, monkeypatch, key, value):
    repo, _hide = checkout
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", key)
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", value)
    assert janitor.is_dirty_worktree(repo) is True            # the new file shows, as always
    assert cli._worktree_clean(repo) is False


# --- 4. a read that fails or cannot be verified is never clean ---------------------------------------------------

def _broken_origin_read(how):
    """`subprocess.run` that fails only the question about where core.excludesFile comes from."""
    real = subprocess.run

    def broken(command, *args, **kwargs):
        if "--show-origin" in command:
            if how == "not-started":
                raise FileNotFoundError("git")
            if how == "timeout":
                raise subprocess.TimeoutExpired(command, 15)
            return subprocess.CompletedProcess(command, 128, b"", b"fatal: bad config")
        return real(command, *args, **kwargs)

    return broken


@pytest.mark.parametrize("how", ["not-started", "exit-128", "timeout"])
def test_a_failed_origin_read_is_never_reported_clean(checkout, monkeypatch, how):
    repo, _hide = checkout
    monkeypatch.setattr(subprocess, "run", _broken_origin_read(how))
    (repo / "new.txt").unlink()                                # nothing to show: clean but for the unverified read
    assert janitor.is_dirty_worktree(repo) is True
    assert cli._worktree_clean(repo) is None


# --- the origin check itself --------------------------------------------------------------------------------------

@pytest.mark.parametrize("form", FORMS)
def test_the_check_names_a_setting_carried_by_the_environment_and_nothing_else(checkout, tmp_path, monkeypatch, form):
    repo, hide = checkout
    assert safety.excludes_file_reason(repo) is None                          # set nowhere
    _carry_excludes_file(monkeypatch, form, hide)
    assert safety.excludes_file_reason(repo) == safety.EXCLUDES_FROM_ENVIRONMENT
    for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"):  # own global file is not "command"
        monkeypatch.delenv(name, raising=False)
    users_own_global(monkeypatch, tmp_path, f"[core]\n\texcludesFile = {hide.as_posix()}\n")
    assert safety.excludes_file_reason(repo) is None


@pytest.mark.parametrize("how", ["not-started", "exit-128", "timeout"])
def test_the_check_says_it_could_not_tell_when_the_read_fails(checkout, monkeypatch, how):
    repo, _hide = checkout
    monkeypatch.setattr(subprocess, "run", _broken_origin_read(how))
    assert safety.excludes_file_reason(repo) == safety.EXCLUDES_UNKNOWN


# --- the release status line ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("form", FORMS)
def test_release_names_the_environment_when_a_carried_setting_could_hide_new_files(estate, tmp_path, monkeypatch, form):  # noqa: F811
    _repo, wt, cfg = estate
    (wt / "new.txt").write_text("unsaved work", encoding="utf-8")
    hide = tmp_path / "hide-all"
    hide.write_text("*\n", encoding="utf-8")
    _carry_excludes_file(monkeypatch, form, hide)
    code, text = run(cfg, wt)
    assert code != 0 and "core.excludesFile" in text and "environment" in text, text
    assert (wt / "new.txt").read_text(encoding="utf-8") == "unsaved work"


# --- regression checks: these callers already remove every GIT_ variable ------------------------------------------

@pytest.mark.parametrize("form", FORMS)
def test_acceptance_and_dev_gate_still_see_the_new_file_with_a_carrier_set(checkout, monkeypatch, form):
    repo, hide = checkout
    _carry_excludes_file(monkeypatch, form, hide)
    head = _git(repo, "rev-parse", "HEAD").strip()
    with pytest.raises(acceptance.AcceptanceError) as raised:
        acceptance.verify_project(repo, head)
    assert "dirty" in str(raised.value) and "new.txt" in str(raised.value)
    assert "new.txt" in str(dev_gate._git(repo, STATUS))
