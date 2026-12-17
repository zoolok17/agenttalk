"""Git process budget and live-state safety at the real CLI boundary."""

from contextlib import nullcontext
import os
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest
import test_acceptance as fixtures

from agenttalk import acceptance, acceptance_audit, close
from agenttalk.store import Store
from git_launches import ignores_replace_refs, protected_project_read, split_launch
from test_acceptance import command, git, open_attempt, publish_hold

case = fixtures.case


@pytest.mark.parametrize("template_name", ["acceptance_project_template", "acceptance_candidate_template"])
def test_templates_disable_automatic_maintenance(request, template_name):
    project, _ = request.getfixturevalue(template_name)
    for key, expected in (("gc.auto", "0"), ("maintenance.auto", "false"), ("gc.autoDetach", "false")):
        assert git(project, "config", "--get", key) == expected


def test_templates_disable_maintenance_before_any_commit(tmp_path_factory, monkeypatch):
    import conftest
    original = subprocess.check_output
    commits = []

    def checked(args, *a, **kw):
        if args[3] == "commit":
            for key, expected in (("gc.auto", b"0"), ("maintenance.auto", b"false"),
                                  ("gc.autoDetach", b"false")):
                assert original(args[:3] + ["config", "--get", key]).strip() == expected
            commits.append(args)
        return original(args, *a, **kw)

    monkeypatch.setattr(subprocess, "check_output", checked)
    base = conftest.acceptance_project_template.__wrapped__(tmp_path_factory)
    conftest.acceptance_candidate_template.__wrapped__(base, tmp_path_factory)
    assert len(commits) == 2


@pytest.mark.parametrize("cmd, expected_reads", [("close", 1), ("serve", 2)])
def test_cli_metadata_scope_is_limited_to_close(monkeypatch, cmd, expected_reads):
    from agenttalk import cli
    from agenttalk.acceptance_git import read_once
    reads = []

    def handler(args):
        for _ in range(2):
            read_once("probe", lambda: reads.append("read"))
        return 0

    args = SimpleNamespace(cmd=cmd, func=handler)
    monkeypatch.setattr(cli, "build_parser", lambda: SimpleNamespace(parse_args=lambda argv: args))
    assert cli.main([]) == 0
    assert len(reads) == expected_reads


def test_project_locator_must_name_checkout_root(case):
    sub = case["project"] / "sub"
    sub.mkdir()
    with pytest.raises(acceptance.AcceptanceError, match="project locator must name the checkout root") as error:
        acceptance.verify_project(sub, case["sha"])
    assert error.value.code == "acceptance_project_unverified"


def test_resolver_reuses_enclosing_cli_command_scope(case, monkeypatch):
    assert open_attempt(case) == 0
    original_resolve = acceptance.resolve
    original_run = subprocess.run
    metadata_reads = []
    resolved = []

    def counted(args, *a, **kw):
        if "--show-toplevel" in args:
            metadata_reads.append(args)
        return original_run(args, *a, **kw)

    def resolve(*args, **kwargs):
        acceptance.verify_project(case["project"], case["sha"])
        result = original_resolve(*args, **kwargs)
        resolved.append(result)
        return result

    monkeypatch.setattr(subprocess, "run", counted)
    monkeypatch.setattr(acceptance, "resolve", resolve)
    assert command(case, "check", "--id", "attempt", "--json") == 3
    assert resolved
    # One combined fixed-commit metadata read, and one live root read for
    # each of the explicit and resolver calls within the command scope.
    commands = [split_launch(args)[1] for args in metadata_reads]
    assert commands.count(["rev-parse", "--show-toplevel", "--verify", "--end-of-options",
                           f"{case['sha']}^{{commit}}"]) == 1
    assert commands.count(["rev-parse", "--show-toplevel"]) == 2
    assert len(commands) == 3


def test_command_reads_project_metadata_once_but_rechecks_live_state(case, monkeypatch):
    calls = []
    original = subprocess.run

    def counted(args, *a, **kw):
        if args[0] == "git" and split_launch(args)[0].path == str(case["project"]):
            calls.append(split_launch(args)[1])
        return original(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", counted)
    assert open_attempt(case) == 0
    # Open verifies twice: one combined fixed-commit metadata read, two
    # independent live checkout-root reads, and two live status reads.
    metadata = ["rev-parse", "--show-toplevel", "--verify", "--end-of-options", f"{case['sha']}^{{commit}}"]
    root_read = ["rev-parse", "--show-toplevel"]
    assert calls.count(metadata) == 1
    assert calls.count(root_read) == 2
    assert sum("--show-toplevel" in args for args in calls) == 3
    assert sum(args[0] == "status" for args in calls) == 2
    calls.clear()
    assert command(case, "check", "--id", "attempt", "--json") == 3
    # Check has its own command scope and verifies the checkout once.
    assert calls.count(metadata) == 1
    assert calls.count(root_read) == 1
    assert sum("--show-toplevel" in args for args in calls) == 2


@pytest.mark.parametrize("change", ["dirty", "head"])
def test_command_cannot_reuse_live_success_after_prepare(case, monkeypatch, capsys, change):
    original = acceptance.prepare

    def prepare(*args, **kwargs):
        result = original(*args, **kwargs)
        (case["project"] / "source.txt").write_text("changed during command\n", encoding="utf-8")
        if change == "head":
            git(case["project"], "commit", "-qam", "moved during command")
        return result

    monkeypatch.setattr(acceptance, "prepare", prepare)
    assert open_attempt(case) != 0
    assert "acceptance_project_unverified" in capsys.readouterr().err


def test_index_is_rechecked_within_one_command_scope(case):
    from agenttalk.acceptance_git import command_scope

    with command_scope():
        acceptance.verify_project(case["project"], case["sha"])
        git(case["project"], "update-index", "--assume-unchanged", "source.txt")
        with pytest.raises(acceptance.AcceptanceError, match="index is not verifiably clean"):
            acceptance.verify_project(case["project"], case["sha"])


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("remove_checkout", [False, True])
def test_checkout_root_is_rechecked_within_command_scope(tmp_path, live, remove_checkout):
    from agenttalk.acceptance_git import command_scope

    parent = tmp_path / "parent"
    parent.mkdir()
    git(parent, "init")
    git(parent, "config", "user.email", "test@example.invalid")
    git(parent, "config", "user.name", "Test")
    (parent / "source.txt").write_text("original\n", encoding="utf-8")
    (parent / ".gitignore").write_text("/nested/\n", encoding="utf-8")
    git(parent, "add", "source.txt", ".gitignore")
    git(parent, "commit", "-m", "initial")
    git(parent, "clone", ".", "nested")
    nested = parent / "nested"
    sha = git(nested, "rev-parse", "HEAD").strip()
    with command_scope():
        assert acceptance.verify_project(nested, sha, live=live)["revision"] == sha
        if remove_checkout:
            (nested / ".git").rename(tmp_path / "saved-git")
            (nested / "source.txt").write_text("unverified change\n", encoding="utf-8")
            assert git(nested, "rev-parse", "--show-toplevel").strip().replace("\\", "/").lower() == (
                str(parent).replace("\\", "/").lower()
            )
            with pytest.raises(acceptance.AcceptanceError, match="checkout root"):
                acceptance.verify_project(nested, sha, live=live)
        else:
            assert acceptance.verify_project(nested, sha, live=live)["revision"] == sha


def test_direct_project_reads_are_fresh_without_a_command(case):
    acceptance.verify_project(case["project"], case["sha"])
    (case["project"] / "source.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(acceptance.AcceptanceError, match="dirty"):
        acceptance.verify_project(case["project"], case["sha"])


@pytest.mark.parametrize("revision", ["--help", "HEAD source.txt", "HEAD^{tree}", "f" * 40])
def test_project_revision_still_requires_one_verified_commit(case, revision):
    with pytest.raises(acceptance.AcceptanceError) as error:
        acceptance.verify_project(case["project"], revision)
    assert error.value.code == "acceptance_project_unverified"


def test_project_read_scopes_reset_on_nested_calls_and_exceptions(case, monkeypatch):
    from agenttalk.acceptance_git import command_scope
    calls = []
    original = subprocess.run

    def counted(args, *a, **kw):
        if "--show-toplevel" in args:
            calls.append(args)
        return original(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", counted)
    with pytest.raises(RuntimeError, match="abort"):
        with command_scope():
            first = acceptance.verify_project(case["project"], case["sha"], live=False)
            first["roots"].clear()
            with command_scope():
                acceptance.verify_project(case["project"], case["sha"], live=False)
            again = acceptance.verify_project(case["project"], case["sha"], live=False)
            assert again["roots"] == [case["sha"]]
            commands = [split_launch(args)[1] for args in calls]
            metadata = ["rev-parse", "--show-toplevel", "--verify", "--end-of-options",
                        f"{case['sha']}^{{commit}}"]
            root_read = ["rev-parse", "--show-toplevel"]
            # Two scopes each fetch fixed-commit metadata; all three calls
            # independently recheck the live checkout root.
            assert commands.count(metadata) == 2
            assert commands.count(root_read) == 3
            assert len(commands) == 5
            raise RuntimeError("abort")
    acceptance.verify_project(case["project"], case["sha"], live=False)
    commands = [split_launch(args)[1] for args in calls]
    # The scope exited exceptionally, so this call gets fresh metadata and root.
    assert commands.count(metadata) == 3
    assert commands.count(root_read) == 4
    assert len(commands) == 7


def test_template_copy_keeps_objects_index_and_config_independent(case, acceptance_project_template):
    template, sha = acceptance_project_template
    git(case["project"], "config", "user.name", "Changed test author")
    (case["project"] / "source.txt").write_text("test-local change\n", encoding="utf-8")
    git(case["project"], "commit", "-qam", "test-local commit")
    obj = case["project"] / ".git" / "objects" / sha[:2] / sha[2:]
    obj.chmod(0o600)
    obj.write_bytes(b"test-local corruption")
    assert git(template, "rev-parse", "HEAD") == sha
    assert git(template, "status", "--porcelain") == ""
    assert git(template, "config", "user.name") == "Synthetic Author"
    assert git(template, "cat-file", "-t", sha) == "commit"


def test_symbolic_revision_is_resolved_again_within_a_command(case):
    from agenttalk.acceptance_git import command_scope
    with command_scope():
        before = acceptance.verify_project(case["project"], "HEAD", live=False)
        (case["project"] / "source.txt").write_text("new revision\n", encoding="utf-8")
        git(case["project"], "commit", "-qam", "move symbolic ref")
        after = acceptance.verify_project(case["project"], "HEAD", live=False)
    assert before["revision"] == case["sha"]
    assert after["revision"] != before["revision"]


@pytest.mark.parametrize("fault", [OSError("unavailable"), subprocess.TimeoutExpired("git", 10)])
def test_project_query_failure_remains_unverified(case, monkeypatch, fault):
    def unavailable(*args, **kwargs):
        raise fault

    monkeypatch.setattr(subprocess, "run", unavailable)
    with pytest.raises(acceptance.AcceptanceError) as error:
        acceptance.verify_project(case["project"], case["sha"])
    assert error.value.code == "acceptance_project_unverified"


@pytest.mark.parametrize("held, limit", [(False, 60), (True, 10)], ids=["unlocked", "locked"])
@pytest.mark.parametrize("helper", ["project", "audit"])
@pytest.mark.parametrize("slow", [True, False], ids=["slow", "missing"])
def test_git_that_is_too_slow_is_named_and_refused(tmp_path, monkeypatch, helper, slow, held, limit):
    store = Store(tmp_path / "bus")
    store.init(["lead"])
    limits = []

    def fail(args, **kwargs):
        limits.append(kwargs["timeout"])
        if slow:
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", fail)
    lock = close._acceptance_writer_lock(store, timeout=1) if held else nullcontext()
    with lock, pytest.raises(acceptance.AcceptanceError) as error:
        if helper == "project":
            acceptance._project_git(tmp_path, "rev-parse", "HEAD")
        else:
            acceptance_audit._git({"locator": str(tmp_path)}, "merge-base", "a", "b")
    subject = "project" if helper == "project" else "source identity"
    code = "acceptance_project_unverified" if helper == "project" else "acceptance_cold_missing"
    assert error.value.code == code
    assert str(error.value) == f"{subject} Git " + (f"took longer than {limit} s" if slow else "unavailable")
    assert limits == [limit]


def test_only_a_lock_record_of_this_process_shortens_the_git_limit(monkeypatch):
    """A forked child inherits its parent's thread-local record, but not the lock itself."""
    monkeypatch.setattr(close, "_writer_locks", threading.local())
    assert not close.holds_writer_lock() and acceptance.git_timeout_s() == 60
    close._writer_locks.held = {(os.getpid() + 1, "another/store")}
    assert not close.holds_writer_lock() and acceptance.git_timeout_s() == 60
    close._writer_locks.held.add((os.getpid(), "this/store"))
    assert close.holds_writer_lock() and acceptance.git_timeout_s() == 10


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_a_forked_child_does_not_inherit_the_short_git_limit(tmp_path):
    store = Store(tmp_path / "bus")
    store.init(["lead"])
    read, write = os.pipe()
    with close._acceptance_writer_lock(store, timeout=1):
        assert acceptance.git_timeout_s() == 10
        pid = os.fork()
        if pid == 0:  # the child holds a copy of the record, not the lock
            code = 0 if acceptance.git_timeout_s() == 60 else 1
            os.write(write, str(code).encode())
            os._exit(0)
        os.waitpid(pid, 0)
    os.close(write)
    assert os.read(read, 1) == b"0"
    os.close(read)


def test_project_git_reads_disable_replace_objects_on_fresh_and_cached_verify(case, monkeypatch):
    from agenttalk.acceptance_git import command_scope

    calls = []
    original = subprocess.run

    def observed(args, *a, **kw):
        if args and args[0] == "git":
            calls.append(list(args))
        return original(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", observed)
    with command_scope():
        acceptance.verify_project(case["project"], case["sha"])
        first = len(calls)
        acceptance.verify_project(case["project"], case["sha"])
    # A fresh live verification: 5 project reads (commit and toplevel, tree and HEAD, roots, the live toplevel, status)
    # and the 2 index listings of the index-safety helper; a cached one: the 3 live project reads (toplevel, HEAD,
    # status) and the same 2 listings.
    fresh, cached = calls[:first], calls[first:]
    subcommands = lambda group: sorted(split_launch(call)[1][0] for call in group)  # noqa: E731
    assert subcommands(fresh) == ["ls-files", "ls-files", "rev-list", "rev-parse", "rev-parse", "rev-parse", "status"]
    assert subcommands(cached) == ["ls-files", "ls-files", "rev-parse", "rev-parse", "status"]
    assert len(fresh) == 7 and len(cached) == 5
    # Each launch carries the option wherever it sits, and the configuration pair that also reaches the Git that a
    # submodule's status starts: the two launchers write them in different places.
    assert all(ignores_replace_refs(call) and protected_project_read(call) for call in calls)
    assert all("--is-shallow-repository" not in call for call in calls)


@pytest.mark.parametrize("shallow", [True, False])
def test_project_mismatch_adds_shallow_advice_only_when_applicable(case, monkeypatch, shallow):
    original = subprocess.run
    calls = []

    def observed(args, *a, **kw):
        if "--is-shallow-repository" in args:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "true\n" if shallow else "false\n", "")
        return original(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", observed)
    with pytest.raises(acceptance.AcceptanceError) as error:
        acceptance._project_mismatch(case["project"], "project changed")
    assert error.value.code == "acceptance_project_unverified"
    assert str(error.value).count("shallow clone") == int(shallow)
    assert len(calls) == 1


def test_shallow_clone_still_verifies_and_explains_mismatch(case, tmp_path):
    shallow = tmp_path / "shallow clone"
    subprocess.run(
        ["git", "clone", "--quiet", "--depth=1", case["project"].as_uri(), str(shallow)],
        check=True,
        capture_output=True,
    )
    project = acceptance.verify_project(shallow, case["sha"])
    assert project["revision"] == case["sha"]
    with pytest.raises(acceptance.AcceptanceError) as error:
        acceptance._project_mismatch(shallow, "project changed")
    assert error.value.code == "acceptance_project_unverified"
    assert str(error.value).count("shallow clone") == 1


def test_slow_git_in_publish_does_not_fail_an_unrelated_operator_answer(case, monkeypatch):
    # Scaled down: Git needs 12 s, the answer waits 8 s for the lock, and the locked limit is 1 s.
    store = case["store"]
    assert open_attempt(case) == 0
    store.send(sender="runner-a", recipient="lead", kind="question", subject="help", body="?",
               meta={"request_id": "esc-help", "needs_operator": "true"})
    monkeypatch.setattr(acceptance, "LOCKED_GIT_TIMEOUT_S", 1, raising=False)
    original = subprocess.run
    stalled = threading.Event()

    def slow(args, *a, **kw):
        if args[0] == "git" and getattr(close._writer_locks, "held", None) and not stalled.is_set():
            stalled.set()
            time.sleep(min(12, kw["timeout"]))
            if kw["timeout"] < 12:
                raise subprocess.TimeoutExpired(args, kw["timeout"])
        return original(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", slow)
    publisher = threading.Thread(target=publish_hold, args=(case,))
    publisher.start()
    try:
        assert stalled.wait(60), "publish asked Git nothing under the writer lock"
        answer = store.send_operator_answer_atomic(actor="lead", request_id="esc-help", body="yes",
                                                   lock_timeout=8)
    finally:
        publisher.join(60)
    assert not publisher.is_alive()
    assert answer.ok, (answer.denial_code, answer.detail)
