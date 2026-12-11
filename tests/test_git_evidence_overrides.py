"""Repository evidence must belong to the requested checkout (#947)."""

import os
import subprocess
from types import SimpleNamespace

import pytest

from agenttalk import acceptance, acceptance_audit, assurance, checkpoint, dev_gate
from agenttalk import git_index_safety as safety
from agenttalk import knowledge, knowledge_pack, work_board_facts
from agenttalk.comprehension import privacy


@pytest.fixture(scope="module")
def repositories(tmp_path_factory):
    parent = tmp_path_factory.mktemp("evidence-repositories")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    repos = []
    for name in ("requested", "unrelated"):
        root = parent / name
        root.mkdir()

        def git(*args, root=root):
            return subprocess.check_output(["git", "-C", str(root), *args], env=env).decode().strip()

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        (root / "source.txt").write_text(name, encoding="utf-8")
        (root / ".gitignore").write_text(".agenttalk/\n", encoding="utf-8")
        git("add", ".")
        git("commit", "-qm", name)
        repos.append((root, git("rev-parse", "HEAD")))
    return repos


@pytest.fixture(params=safety.GIT_REPOSITORY_OVERRIDES)
def override(request, repositories, monkeypatch):
    other = repositories[1][0]
    values = {
        "GIT_DIR": other / ".git",
        "GIT_WORK_TREE": other,
        "GIT_COMMON_DIR": other / ".git",
        "GIT_INDEX_FILE": other / ".git/index",
        "GIT_OBJECT_DIRECTORY": other / ".git/objects",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": other / ".git/objects",
    }
    monkeypatch.setenv(request.param, str(values[request.param]))
    return request.param


@pytest.fixture
def no_git(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("a blocked repository read started a process")

    monkeypatch.setattr(subprocess, "run", forbidden)


@pytest.mark.parametrize("empty", [False, True])
def test_checkpoint_returns_unknown(repositories, override, empty, monkeypatch, no_git):
    if empty:
        monkeypatch.setenv(override, "")
    assert checkpoint.collect_git_state(repositories[0][0]) == {
        "head": None, "branch": None, "dirty_files": None,
        "reason": safety.git_override_text(override),
    }


@pytest.mark.parametrize("empty", [False, True])
def test_pack_revision_refuses(repositories, override, empty, monkeypatch, no_git):
    if empty:
        monkeypatch.setenv(override, "")
    with pytest.raises(knowledge.KnowledgeError, match=override):
        knowledge_pack._git_head(repositories[0][0])


@pytest.mark.parametrize("reader", [
    safety.check_hidden_index, safety.check_materialized_submodules, safety.check_close_submodules,
])
@pytest.mark.parametrize("empty", [False, True])
def test_default_index_reads_are_unknown(repositories, override, reader, empty, monkeypatch, no_git):
    if empty:
        monkeypatch.setenv(override, "")
    result = reader(repositories[0][0])
    assert result.state == "unverifiable"
    assert result.reason == safety.git_override_text(override)
    assert str(repositories[1][0]) not in result.reason


@pytest.mark.parametrize("reader", [
    "_git_available", "_git_output", "_git_worktree_dirty", "_git_index_tracks_path",
    "_changed_files", "_git_status_changed_files", "_git_diff_findings", "collect_provenance",
])
@pytest.mark.parametrize("empty", [False, True])
def test_assurance_refuses_instead_of_reporting_success(
    repositories, override, reader, empty, monkeypatch, no_git,
):
    if empty:
        monkeypatch.setenv(override, "")
    root = repositories[0][0]
    args = {
        "_git_output": (["rev-parse", "HEAD"],),
        "_git_index_tracks_path": (root / "missing.json",),
        "collect_provenance": ({}, "change"),
    }.get(reader, ())
    kwargs = {"changed_from": None, "changed_to": None} if reader == "_changed_files" else {}
    with pytest.raises(assurance.AssuranceUsageError, match=override) as caught:
        getattr(assurance, reader)(root, *args, **kwargs)
    assert str(repositories[1][0]) not in str(caught.value)


@pytest.mark.parametrize("reader", ["preflight", "published", "ignore"])
@pytest.mark.parametrize("empty", [False, True])
def test_privacy_refuses_without_claiming_git_absent(
    repositories, override, reader, empty, monkeypatch, no_git,
):
    if empty:
        monkeypatch.setenv(override, "")
    root = repositories[0][0]
    with pytest.raises(privacy.VcsPrivacyRefused, match=override) as caught:
        if reader == "preflight":
            privacy.run_privacy_preflight(root)
        elif reader == "published":
            privacy.verify_store_ignored(root, ".agenttalk/comprehension")
        else:
            privacy._check_ignore_one(root, ".agenttalk/comprehension/probe")
    assert caught.value.vcs_kind == "git"
    assert str(repositories[1][0]) not in str(caught.value)
    assert "clear it and run again" in str(caught.value)
    assert "--acknowledge-unignored-private-store" not in str(caught.value)


@pytest.mark.parametrize("root_verified", [False, True])
def test_explicit_clean_environment_still_checks_requested_index(repositories, override, root_verified):
    env = {k: v for k, v in os.environ.items() if k not in safety.GIT_REPOSITORY_OVERRIDES}
    root = repositories[0][0]
    assert safety.check_hidden_index(root, env=env, _root_verified=root_verified).state == "safe"
    assert safety.check_close_submodules(root, env=env, _root_verified=root_verified).state == "safe"


@pytest.mark.parametrize("name", safety.GIT_REPOSITORY_OVERRIDES)
@pytest.mark.parametrize("empty", [False, True])
def test_explicit_override_environment_is_unknown(repositories, monkeypatch, no_git, name, empty):
    monkeypatch.delenv(name, raising=False)
    env = {**os.environ, name: "" if empty else str(repositories[1][0] / ".git")}
    root = repositories[0][0]
    for root_verified in (False, True):
        for reader in (safety.check_hidden_index, safety.check_close_submodules):
            result = reader(root, env=env, _root_verified=root_verified)
            assert result.state == "unverifiable"
            assert result.reason == safety.git_override_text(name)
            assert str(repositories[1][0]) not in result.reason


def test_cleaned_runners_keep_reading_requested_repository(repositories, override):
    root, head = repositories[0]
    project = acceptance.verify_project(root, head)
    assert project["revision"] == head
    assert acceptance_audit._git(project, "rev-parse", "HEAD").stdout.decode().strip() == head
    assert dev_gate._git(root, ["rev-parse", "HEAD"]).strip() == head
    result = work_board_facts._git(root, "rev-parse", "--verify", f"{head}^{{commit}}")
    assert result.returncode == 0 and result.stdout.decode().strip() == head


def test_unset_environment_reads_requested_repository(repositories):
    root, head = repositories[0]
    assert checkpoint.collect_git_state(root)["head"] == head
    assert knowledge_pack._git_head(root) == head
    assert assurance._git_output(root, ["rev-parse", "HEAD"]) == head
    assert assurance._git_worktree_dirty(root) is False
    assert privacy.run_privacy_preflight(root).vcs_privacy == "ignored"


def test_empty_explicit_environment_does_not_fall_back_to_parent(repositories, override):
    root = repositories[0][0]
    assert safety.check_hidden_index(root, env={}).state == "safe"
    assert safety.check_close_submodules(root, env={}).state == "safe"


def test_assurance_command_refuses_without_an_artifact(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GIT_DIR", "")
    assert assurance.main(["--root", str(tmp_path), "--json-only"]) == 2
    captured = capsys.readouterr()
    assert "GIT_DIR" in captured.err
    assert not captured.out
    assert not list(tmp_path.rglob("artifact.json"))


def test_assurance_builtin_cannot_skip_a_blocked_read(repositories, override, no_git):
    plan = SimpleNamespace(root=repositories[0][0], profile="change", manifest={})
    spec = {"built_in": "git_diff", "tool_id": "git-diff-check", "dimension": "encoding", "required": True}
    record, findings, _ = assurance._run_builtin(plan, spec)
    assert record["status"] == "fail-blocking"
    assert override in findings[0]["message"]


@pytest.mark.parametrize("reader", ["checkpoint", "pack", "index", "assurance", "privacy"])
def test_real_foreign_repository_cannot_supply_evidence(repositories, monkeypatch, reader):
    root = repositories[0][0]
    monkeypatch.setenv("GIT_DIR", str(repositories[1][0] / ".git"))
    if reader == "checkpoint":
        assert checkpoint.collect_git_state(root)["head"] is None
    elif reader == "pack":
        with pytest.raises(knowledge.KnowledgeError, match="GIT_DIR"):
            knowledge_pack._git_head(root)
    elif reader == "index":
        assert safety.check_hidden_index(root).state == "unverifiable"
    elif reader == "assurance":
        with pytest.raises(assurance.AssuranceUsageError, match="GIT_DIR"):
            assurance.collect_provenance(root, {}, "change")
    else:
        with pytest.raises(privacy.VcsPrivacyRefused, match="GIT_DIR"):
            privacy.run_privacy_preflight(root)
