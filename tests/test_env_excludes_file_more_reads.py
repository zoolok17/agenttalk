"""Environment-carried excludes must not hide files from the remaining readers."""
# ruff: noqa: F811

import os
from pathlib import Path

import pytest

from agenttalk import acceptance, assurance, dev_gate, git_index_safety as safety
from agenttalk.comprehension import privacy
from agenttalk.comprehension.errors import VcsPrivacyRefused
from test_env_excludes_file import _git, _isolated_git, checkout  # noqa: F401
from test_env_excludes_include import _carry_include
from test_env_excludes_matrix import _carry
from test_lane_cross_store_cleanup import two_stores  # noqa: F401

ROUTES = ["count", "parameters", "include-count", "include-parameters", "nested", "global-file", "system-file"]


def carry(route, monkeypatch, tmp_path, hide):
    if route == "nested":
        _carry_include(monkeypatch, "nested-include", tmp_path, hide)
    else:
        _carry(route, monkeypatch, tmp_path, hide)


@pytest.mark.parametrize("route", ROUTES)
def test_assurance_changed_files_refuses_carried_excludes(checkout, monkeypatch, tmp_path, route):
    repo, hide = checkout
    assert "new.txt" in assurance._changed_files(repo, changed_from=None, changed_to=None)
    carry(route, monkeypatch, tmp_path, hide)
    assert _git(repo, "status", "--porcelain") == ""
    with pytest.raises(assurance.AssuranceUsageError, match="core.excludesFile") as error:
        assurance._changed_files(repo, changed_from=None, changed_to=None)
    assert str(tmp_path) not in str(error.value) and tmp_path.as_posix() not in str(error.value)


@pytest.mark.parametrize("route", ROUTES)
def test_private_store_proof_refuses_carried_excludes(checkout, monkeypatch, tmp_path, route):
    repo, hide = checkout
    store = repo / "private"
    store.mkdir()
    (store / "secret").write_text("private", encoding="utf-8")
    with pytest.raises(VcsPrivacyRefused) as normal:
        privacy.verify_store_ignored(repo, "private")
    assert normal.value.acknowledge_allowed
    carry(route, monkeypatch, tmp_path, hide)
    with pytest.raises(VcsPrivacyRefused, match="core.excludesFile") as error:
        privacy.verify_store_ignored(repo, "private")
    assert not error.value.acknowledge_allowed
    assert str(tmp_path) not in str(error.value) and tmp_path.as_posix() not in str(error.value)


@pytest.mark.parametrize("route", ROUTES)
def test_submodule_status_refuses_carried_excludes(checkout, monkeypatch, tmp_path, route):
    source, hide = checkout
    (source / "new.txt").unlink()
    parent = tmp_path / "parent"
    parent.mkdir()
    _git(parent, "init", "-q", "-b", "main")
    _git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "module")
    _git(parent, "commit", "-q", "-m", "submodule")
    nested = parent / "module" / "new.txt"
    nested.write_text("unsaved", encoding="utf-8")
    assert safety.check_close_submodules(parent).state == "hidden"
    carry(route, monkeypatch, tmp_path, hide)
    assert _git(parent / "module", "status", "--porcelain") == ""
    result = safety.check_close_submodules(parent)
    assert result.state == "unverifiable" and "core.excludesFile" in result.reason
    assert str(tmp_path) not in result.reason and tmp_path.as_posix() not in result.reason
    assert nested.read_text(encoding="utf-8") == "unsaved"


@pytest.mark.parametrize("route", ROUTES)
def test_already_filtered_acceptance_and_dev_gate_still_see_new_file(checkout, monkeypatch, tmp_path, route):
    repo, hide = checkout
    (repo / "dev-gate.json").write_text('{"schema_version": 1}\n', encoding="utf-8")
    runner = repo / "src" / "agenttalk" / "dev_gate.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("# runner\n", encoding="utf-8")
    _git(repo, "add", "dev-gate.json", "src/agenttalk/dev_gate.py")
    _git(repo, "commit", "-q", "-m", "candidate")
    head = _git(repo, "rev-parse", "HEAD").strip()
    carry(route, monkeypatch, tmp_path, hide)
    with pytest.raises(acceptance.AcceptanceError, match="new.txt"):
        acceptance.verify_project(repo, head)
    binding = dev_gate.capture_candidate_binding(repo)
    assert not binding.clean and any("new.txt" in entry for entry in binding.dirty_entries)


def test_submodule_guard_uses_the_status_environment(checkout, monkeypatch, tmp_path):
    source, hide = checkout
    (source / "new.txt").unlink()
    parent = tmp_path / "parent"
    parent.mkdir()
    _git(parent, "init", "-q", "-b", "main")
    _git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "module")
    _git(parent, "commit", "-q", "-m", "submodule")
    clean_env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    carry("count", monkeypatch, tmp_path, hide)
    assert safety.check_close_submodules(parent, env=clean_env).state == "safe"


@pytest.mark.parametrize("kind", ["gitignore", "info-exclude", "home", "xdg"])
def test_normal_ignore_files_remain_trusted(checkout, monkeypatch, tmp_path, kind):
    repo, hide = checkout
    (repo / "new.txt").unlink()
    store = repo / "private"
    store.mkdir()
    (store / "secret").write_text("private", encoding="utf-8")
    hide.write_text("private/\n", encoding="utf-8")
    if kind == "gitignore":
        (repo / ".gitignore").write_text("private/\n", encoding="utf-8")
    elif kind == "info-exclude":
        (repo / ".git" / "info" / "exclude").write_text("private/\n", encoding="utf-8")
    else:
        monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
        home = tmp_path / "own-home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        config = home / ".gitconfig"
        if kind == "xdg":
            xdg = tmp_path / "xdg"
            (xdg / "git").mkdir(parents=True)
            monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
            config = xdg / "git" / "config"
        config.write_text(f"[core]\nexcludesFile = {hide.as_posix()}\n", encoding="utf-8")
    assert "private/secret" not in assurance._changed_files(repo, changed_from=None, changed_to=None)
    privacy.verify_store_ignored(repo, "private")
    assert safety.excludes_file_reason(repo) is None


def test_unverifiable_config_fails_closed(checkout, monkeypatch):
    import subprocess

    repo, _ = checkout
    real_run = subprocess.run

    def fail_origin(command, *args, **kwargs):
        if "--show-origin" in command:
            raise subprocess.TimeoutExpired(command, 15)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fail_origin)
    with pytest.raises(assurance.AssuranceUsageError, match=r"\(for example Git older than 2\.26\)"):
        assurance._changed_files(repo, changed_from=None, changed_to=None)
    with pytest.raises(VcsPrivacyRefused, match="could not check") as error:
        privacy.verify_store_ignored(repo, "private")
    assert not error.value.acknowledge_allowed


def test_assurance_scan_refuses_without_writing_an_artifact(checkout, monkeypatch, tmp_path, capsys):
    repo, hide = checkout
    carry("count", monkeypatch, tmp_path, hide)
    out = repo / "artifacts"
    assert assurance.main(["--root", str(repo), "--profile", "change", "--out", str(out), "--json-only"]) != 0
    assert "core.excludesFile" in capsys.readouterr().err
    assert not list(out.rglob("artifact.json")) if out.exists() else True


def test_lane_abandon_keeps_a_materialized_submodule_with_hidden_new_work(checkout, two_stores, monkeypatch, tmp_path):
    from agenttalk import cli
    from test_lane_cross_store_cleanup import _assign

    source, hide = checkout
    (source / "new.txt").unlink()
    _, root, base, target = two_stores
    row = _assign(root, base, target)
    lane = Path(row["worktree_path"])
    _git(lane, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "module")
    _git(lane, "commit", "-q", "-m", "add module")
    precious = lane / "module" / "new.txt"
    precious.write_text("unsaved submodule work", encoding="utf-8")
    carry("count", monkeypatch, tmp_path, hide)
    cli.main(["--root", str(root), "lane", "abandon", "--id", "x"])
    assert precious.read_text(encoding="utf-8") == "unsaved submodule work"


@pytest.mark.parametrize("kind", ["home", "xdg"])
def test_submodule_respects_user_global_excludes(checkout, monkeypatch, tmp_path, kind):
    source, hide = checkout
    (source / "new.txt").unlink()
    parent = tmp_path / "parent"
    parent.mkdir()
    _git(parent, "init", "-q", "-b", "main")
    _git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "module")
    _git(parent, "commit", "-q", "-m", "submodule")
    (parent / "module" / "noise.log").write_text("ignored", encoding="utf-8")
    hide.write_text("*.log\n", encoding="utf-8")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    home = tmp_path / "own-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    config = home / ".gitconfig"
    if kind == "xdg":
        xdg = tmp_path / "xdg"
        (xdg / "git").mkdir(parents=True)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
        config = xdg / "git" / "config"
    config.write_text(f"[core]\nexcludesFile = {hide.as_posix()}\n", encoding="utf-8")
    assert safety.check_close_submodules(parent).state == "safe"


def test_assurance_without_git_preserves_prior_behavior(checkout, monkeypatch, tmp_path):
    repo, _ = checkout
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert assurance._changed_files(repo, changed_from=None, changed_to=None) == []


@pytest.mark.parametrize("route", ROUTES)
def test_privacy_preflight_refuses_environment_ignores(checkout, monkeypatch, tmp_path, route):
    repo, hide = checkout
    carry(route, monkeypatch, tmp_path, hide)
    with pytest.raises(VcsPrivacyRefused, match="core.excludesFile") as error:
        privacy.run_privacy_preflight(repo)
    assert not error.value.acknowledge_allowed
    assert str(tmp_path) not in str(error.value) and tmp_path.as_posix() not in str(error.value)
