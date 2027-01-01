"""Real local remotes and checkouts; every possible deletion is inside tmp_path."""
import contextlib
import json
import os
import shutil
import subprocess
import threading
import types
from pathlib import Path

import pytest

from agenttalk import janitor, lane_occupancy, worktree_release
from agenttalk.store import Store
from git_launches import read_after_root


def git(repo, *args):
    result = subprocess.run([shutil.which("git"), "-C", str(repo), *args],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def estate(tmp_path, monkeypatch, request):
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    # resolve /var on macOS only in the fixture, never in the command under test.
    base = tmp_path.resolve()
    repo = base / "repo"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test Author")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "config", "gc.auto", "0")
    if hasattr(request, "param"):
        git(repo, "config", "core.autocrlf", request.param)
    # Exact bytes: a text write on Windows makes CRLF, which Git then stores as LF or CRLF by the machine's setting.
    (repo / "source.txt").write_bytes(b"original\n")
    (repo / ".gitignore").write_bytes(b".agenttalk/\n.worktrees/\n.env\n*.db\n__pycache__/\n.pytest_cache/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    remote = base / "remote.git"
    git(repo, "clone", "--bare", str(repo), str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    scratch = base / "scratch-parent" / "scratch"
    scratch.mkdir(parents=True)
    temp = base / "temp"
    temp.mkdir()
    (repo / ".agenttalk").mkdir()
    (repo / ".agenttalk/config.json").write_text(json.dumps({
        "scratch": {"root": str(scratch), "tmp_root": str(temp)}}))
    wt = scratch / "done"
    git(repo, "worktree", "add", "-b", "finished", str(wt))
    return repo, wt, janitor.JanitorConfig.load(repo)


def run(cfg, target):
    from agenttalk.worktree_release import release
    return release(cfg, target)


@pytest.mark.parametrize("field", ["worktree_path", "worktree_toplevel_canonical"])
def test_acknowledged_damage_allows_an_unrelated_checkout_release(estate, field, capsys):

    from agenttalk import cli, lanes

    from test_lane_checkout_paths import _follow_the_whitespace_advice
    from test_lanes import _lane

    repo, wt, cfg = estate

    store = Store(repo)

    config = json.loads(store.config_path.read_text())

    config["agents"] = ["lead", "dev"]

    store.config_path.write_text(json.dumps(config))

    row = _lane(lane_id="retired", worktree_path=str(repo / "other"), worktree_toplevel_canonical=str(repo / "other"))

    row[field] = "\t"

    lanes.save_lanes(store, {"schema_version": 1, "lanes": {"retired": row}})

    _follow_the_whitespace_advice(store, capsys, field, "\t", lane_id="retired")  # refused, advice followed

    assert cli.main(["--root", str(repo), "lane", "abandon", "--id", "retired", "--acknowledge-missing-worktree"]) == 0

    before = lanes.lanes_path(store).read_bytes()

    code, text = run(cfg, wt)

    assert code == 0 and "REMOVED" in text, text

    assert not wt.exists()

    assert lanes.lanes_path(store).read_bytes() == before


@pytest.mark.parametrize("field", ["worktree_path", "worktree_toplevel_canonical"])
@pytest.mark.parametrize("damage", ["", "\t"])
def test_acknowledged_damage_preserves_surviving_path_and_occupancy(estate, monkeypatch, field, damage):

    from agenttalk import lanes

    from test_lanes import _lane

    repo, wt, cfg = estate

    row = _lane(
        lane_id="retired",
        status=lanes.STATUS_ABANDONED,
        worktree_state=lanes.STATUS_CLEANUP_ACKNOWLEDGED,
        worktree_path=str(wt),
        worktree_toplevel_canonical=str(wt),
    )

    row[field] = damage

    monkeypatch.setattr(worktree_release, "_activity", lambda *_: {"retired": row})

    claims = []

    if field == "worktree_path" and damage:
        # Only whitespace is non-absolute as stored, so retiring "damage" never hides it: it may still name a checkout.
        # The release reader refuses (fails closed) and takes no occupancy claim; it never drops the field.
        with pytest.raises(worktree_release.Refused, match="worktree_path"):
            worktree_release._free_lanes(cfg, wt, lambda _, lane_id: claims.append(lane_id))
        assert claims == []
        return

    assert worktree_release._free_lanes(cfg, wt, lambda _, lane_id: claims.append(lane_id)) == ["retired"]

    assert claims == ["retired"]

    with pytest.raises(worktree_release.Refused, match="in use"):
        worktree_release._free_lanes(cfg, wt, lambda *_: lane_occupancy.IN_USE)


def directory_link(link, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("case,reason", [
    ("dirty", "uncommitted"), ("untracked", "untracked"),
    ("ignored", "ignored"), ("store", ".agenttalk"),
    ("unmerged", "ancestor"), ("squash", "squash"), ("local-only-merge", "ancestor"),
    ("link", "link"), ("unregistered", "registered"),
    ("outside", "scanned"), ("lane", "lane"),
    ("launch", "launch"), ("corrupt", "read"),
])
def test_release_refusals_keep_checkout(estate, tmp_path, case, reason):
    repo, wt, cfg = estate
    state = repo / ".agenttalk/state"
    state.mkdir()
    link = None
    if case == "dirty":
        (wt / "source.txt").write_text("unfinished")
    elif case == "untracked":
        (wt / "new.txt").write_text("keep")
    elif case == "ignored":
        (wt / "work.db").write_text("keep")
    elif case == "store":
        (wt / ".agenttalk").mkdir()
        (wt / ".agenttalk/evidence").write_text("keep")
    elif case in {"unmerged", "squash", "local-only-merge"}:
        (wt / "source.txt").write_text("new work")
        git(wt, "commit", "-qam", "feature")
        if case == "squash":
            git(repo, "merge", "--squash", "finished")
            git(repo, "commit", "-qm", "squashed")
            git(repo, "push", "origin", "main")
        elif case == "local-only-merge":
            git(repo, "merge", "--ff-only", "finished")
    elif case == "link":
        target = tmp_path / "sentinel"
        target.mkdir()
        (target / "keep").write_text("keep")
        cache = wt / "__pycache__"
        cache.mkdir()
        link = cache / "linked"
        directory_link(link, target)
        assert git(wt, "status", "--porcelain", "--untracked-files=all") == ""
    elif case == "unregistered":
        wt = cfg.scratch_root / "ordinary"
        wt.mkdir()
        (wt / "source.txt").write_text("keep")
    elif case == "outside":
        wt = tmp_path / "outside"
        git(repo, "worktree", "add", "-b", "outside", str(wt))
    elif case == "lane":
        (state / "lanes.json").write_text(json.dumps({"lanes": {"one": {
            "status": "active", "worktree_path": str(wt)}}}))
    elif case == "launch":
        (state / "supervisor-state.json").write_text(json.dumps({"agents": {
            "seat": {"cwd": str(wt / "subdir")}}}))
    elif case == "corrupt":
        (state / "lanes.json").write_text("broken")
    before_head = git(repo, "rev-parse", "refs/heads/finished")
    try:
        code, text = run(cfg, wt)
        assert code != 0 and reason in text.lower(), text
        assert wt.is_dir() and (wt / "source.txt").exists()
        assert git(repo, "rev-parse", "refs/heads/finished") == before_head, "refusal must never WIP-commit"
    finally:
        if link is not None:
            link.rmdir() if os.name == "nt" else link.unlink()


def test_release_fetches_default_and_preserves_branch_and_commits(estate):
    repo, wt, cfg = estate
    (wt / "source.txt").write_text("finished work")
    git(wt, "commit", "-qam", "finished")
    head = git(wt, "rev-parse", "HEAD")
    git(repo, "push", "origin", "finished:main")
    (wt / "__pycache__").mkdir()
    (wt / "__pycache__/source.pyc").write_bytes(b"cache")
    code, text = run(cfg, wt)
    assert code == 0 and "REMOVED" in text, text
    assert not wt.exists()
    assert git(repo, "rev-parse", "finished") == head
    assert git(repo, "show", f"{head}:source.txt") == "finished work"
    assert str(wt).replace("\\", "/") not in git(repo, "worktree", "list", "--porcelain")


def test_report_lists_eligible_size_without_removing(estate):
    repo, wt, cfg = estate
    code, text = run(cfg, None)
    assert code == 0 and "WOULD RELEASE" in text and "bytes" in text and str(wt) in text
    assert wt.is_dir() and (wt / "source.txt").exists()
    assert "KEPT" in text  # main checkout is never a release target


def test_report_lists_both_and_release_removes_only_named_checkout(estate):
    repo, wt, cfg = estate
    second = cfg.scratch_root / "second"
    git(repo, "worktree", "add", "-b", "second", str(second))
    code, text = run(cfg, None)
    assert code == 0 and text.count("WOULD RELEASE") == 2 and str(second) in text
    assert run(cfg, wt)[0] == 0
    assert not wt.exists() and (second / "source.txt").exists()


@pytest.mark.parametrize("protected", [".agenttalk", ".env"])
def test_protected_data_inside_known_cache_is_kept(estate, protected):
    _, wt, cfg = estate
    cache = wt / "__pycache__"
    cache.mkdir()
    (cache / protected).write_text("keep")
    code, text = run(cfg, wt)
    assert code != 0 and protected in text
    assert (cache / protected).read_text() == "keep"


@pytest.mark.parametrize("swapped_folder", ["parent", "root"])
def test_parent_swap_after_check_refuses_before_git_remove(estate, tmp_path, monkeypatch, swapped_folder):
    from agenttalk import worktree_release as release_mod
    repo, wt, cfg = estate
    original = release_mod._check_worktree
    saved = tmp_path / "saved"
    decoy = tmp_path / "decoy"
    swapped_path = cfg.scratch_root.parent if swapped_folder == "parent" else cfg.scratch_root
    relative = wt.relative_to(swapped_path)
    (decoy / relative).mkdir(parents=True)
    sentinel = decoy / relative / "source.txt"
    sentinel.write_text("unrelated")
    swapped = False

    def swap(*args, **kwargs):
        nonlocal swapped
        result = original(*args, **kwargs)
        if not swapped:
            swapped_path.rename(saved)
            directory_link(swapped_path, decoy)
            swapped = True
        return result

    monkeypatch.setattr(release_mod, "_check_worktree", swap)
    try:
        code, text = run(cfg, wt)
        assert code != 0 and ("ancestor" in text or "link" in text), text
        assert sentinel.read_text() == "unrelated"
        assert (saved / relative / "source.txt").exists()
    finally:
        if swapped:
            swapped_path.rmdir() if os.name == "nt" else swapped_path.unlink()


def test_cli_release_flags_and_report(estate, capsys):
    from agenttalk.cli import main
    repo, wt, _ = estate
    assert main(["--root", str(repo), "janitor", "--release-report"]) == 0
    assert "WOULD RELEASE" in capsys.readouterr().out
    assert main(["--root", str(repo), "janitor", "--release", str(wt)]) == 0
    assert not wt.exists()


@pytest.mark.parametrize("case", ["main", "fetch-failure", "configured-launch", "queued-launch", "environment-file",
                                  "locked-registration", "missing-pointer"])
def test_additional_refusals(estate, case):
    repo, wt, cfg = estate
    if case == "main":
        wt = repo
    elif case == "fetch-failure":
        git(repo, "remote", "set-url", "origin", str(repo.parent / "missing.git"))
    elif case == "configured-launch":
        (repo / ".agenttalk/supervisor.json").write_text(json.dumps({"agents": {"seat": {"cwd": str(wt)}}}))
    elif case == "queued-launch":
        requests = repo / ".agenttalk/state/launch-requests"
        requests.mkdir(parents=True)
        (requests / "one.json").write_text(json.dumps({"state": "queued", "workspace_path": str(wt)}))
    elif case == "locked-registration":
        git(repo, "worktree", "lock", str(wt))
    elif case == "missing-pointer":
        (wt / ".git").rename(wt / "saved-pointer")
    else:
        (wt / ".env").write_text("private test data")
    code, text = run(cfg, wt)
    assert code != 0 and ("KEPT" in text or "FAILED" in text), text
    assert (wt / "source.txt").exists()


def test_report_does_not_offer_locked_or_dirty_checkout(estate):
    repo, wt, cfg = estate
    git(repo, "worktree", "lock", str(wt))
    code, text = run(cfg, None)
    assert code == 0 and "WOULD RELEASE" not in text and "locked" in text
    git(repo, "worktree", "unlock", str(wt))
    (wt / "source.txt").write_text("unfinished")
    code, text = run(cfg, None)
    assert code == 0 and "WOULD RELEASE" not in text and "uncommitted" in text


def test_git_environment_override_is_refused(estate, monkeypatch):
    repo, wt, cfg = estate
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    code, text = run(cfg, wt)
    assert code != 0 and "GIT_DIR" in text
    assert (wt / "source.txt").exists()


def test_release_from_secondary_checkout_refuses_missing_main_activity(estate):
    _, wt, cfg = estate
    import dataclasses
    code, text = run(dataclasses.replace(cfg, repo=wt), wt)
    assert code != 0 and "main repository" in text
    assert (wt / "source.txt").exists()


def test_unreadable_launch_directory_is_not_treated_as_empty(estate, monkeypatch):
    repo, wt, cfg = estate
    requests = repo / ".agenttalk/state/launch-requests"
    requests.mkdir(parents=True)
    original = Path.iterdir

    def denied(path):
        if path == requests:
            raise PermissionError("launch directory cannot be read")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", denied)
    code, text = run(cfg, wt)
    assert code != 0 and "cannot be read" in text
    assert (wt / "source.txt").exists()


def test_git_remove_failure_never_forces_or_deletes_files(estate, monkeypatch):
    from agenttalk import worktree_release as release_mod
    _, wt, cfg = estate
    original = release_mod._git
    removals = []

    def refused(repo, *args, **kwargs):
        if args[:2] == ("worktree", "remove"):
            removals.append(args)
            return 1, ""
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(release_mod, "_git", refused)
    code, text = run(cfg, wt)
    assert code != 0 and "KEPT" in text and "failed" in text
    assert removals == [("worktree", "remove", "--", str(wt))]
    assert (wt / "source.txt").exists()


def test_existing_parent_link_is_refused(estate, tmp_path):
    _, wt, cfg = estate
    link = tmp_path / "alias"
    directory_link(link, cfg.scratch_root)
    try:
        code, text = run(cfg, link / wt.name)
        assert code != 0 and "link" in text, text
        assert (wt / "source.txt").exists()
    finally:
        link.rmdir() if os.name == "nt" else link.unlink()


@pytest.mark.skipif(os.name != "nt", reason="Windows delete-sharing behavior; links above also run on POSIX")
def test_open_windows_file_keeps_all_checkout_files(estate):
    _, wt, cfg = estate
    before = sorted(p.name for p in wt.iterdir())
    with (wt / "source.txt").open("r"):
        code, text = run(cfg, wt)
    assert code != 0 and "Windows refused" in text, text
    assert sorted(p.name for p in wt.iterdir()) == before


def test_new_untracked_file_after_check_is_kept(estate, monkeypatch):
    from agenttalk import worktree_release as release_mod
    _, wt, cfg = estate
    original = release_mod._check_worktree

    def add_file(*args, **kwargs):
        result = original(*args, **kwargs)
        (wt / "late.txt").write_text("work started again")
        return result

    monkeypatch.setattr(release_mod, "_check_worktree", add_file)
    code, text = run(cfg, wt)
    assert code != 0 and "untracked" in text, text
    assert (wt / "late.txt").read_text() == "work started again"


def test_missing_identity_recheck_mutant_is_detected(estate, tmp_path, monkeypatch):
    """Seed the named fault, prove the ordinary parent-swap assertion catches it.

    The fake remove only records that the unsafe Git boundary was reached. Even
    deliberately broken code never removes the decoy or any other real folder.
    """
    from agenttalk import worktree_release as release_mod
    _, wt, cfg = estate
    original_check = release_mod._check_worktree
    original_git = release_mod._git
    original_unchanged = release_mod._unchanged
    saved = tmp_path / "saved-mutant"
    decoy = tmp_path / "decoy-mutant"
    (decoy / wt.name).mkdir(parents=True)
    checks = 0
    swapped = False
    reached_remove = []

    def swap(*args):
        nonlocal checks, swapped
        result = original_check(*args)
        checks += 1
        if checks == 2:  # after the last eligibility check, immediately before removal
            cfg.scratch_root.rename(saved)
            directory_link(cfg.scratch_root, decoy)
            swapped = True
        return result

    def fake_remove(repo, *args, **kwargs):
        if args[:2] == ("worktree", "remove"):
            reached_remove.append(True)
            return 0, ""
        return original_git(repo, *args, **kwargs)

    monkeypatch.setattr(release_mod, "_check_worktree", swap)
    monkeypatch.setattr(release_mod, "_git", fake_remove)
    monkeypatch.setattr(release_mod, "_unchanged", lambda ids: None)
    try:
        code, _ = run(cfg, wt)
        with pytest.raises(AssertionError, match="identity guard"):
            assert code != 0 and not reached_remove, "identity guard did not stop removal"
        assert reached_remove
        cfg.scratch_root.rmdir() if os.name == "nt" else cfg.scratch_root.unlink()
        saved.rename(cfg.scratch_root)
        swapped = False
        checks = 0
        reached_remove.clear()
        monkeypatch.setattr(release_mod, "_unchanged", original_unchanged)
        code, text = run(cfg, wt)
        assert code != 0 and "link" in text and not reached_remove
    finally:
        if swapped:
            cfg.scratch_root.rmdir() if os.name == "nt" else cfg.scratch_root.unlink()


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree", "both"])
@pytest.mark.parametrize("edited", [False, True])
def test_hidden_index_changes_are_kept(estate, flag, edited):
    _, wt, cfg = estate
    flags = ["--assume-unchanged", "--skip-worktree"] if flag == "both" else [flag]
    for option in flags:
        git(wt, "update-index", option, "source.txt")
    if edited:
        (wt / "source.txt").write_text("unfinished hidden work")
    expected = (wt / "source.txt").read_bytes()
    assert git(wt, "status", "--porcelain") == "", "reproduce the misleading clean status"
    code, text = run(cfg, wt)
    assert code != 0 and any(option[2:] in text for option in flags), text
    assert (wt / "source.txt").read_bytes() == expected


@pytest.mark.parametrize("state_directory", [False, True])
def test_official_supervisor_state_keeps_checkout(estate, state_directory):
    repo, wt, cfg = estate
    if state_directory:
        (repo / ".agenttalk/state").mkdir()
    (repo / ".agenttalk/supervisor-state.json").write_text(json.dumps({
        "agents": {"seat": {"cwd": str(wt)}}}))
    code, text = run(cfg, wt)
    assert code != 0 and "launch record" in text, text
    assert (wt / "source.txt").exists()


@pytest.mark.parametrize("field", ["cwd", "launch_cwd", "workspace_path", "worktree_path"])
def test_relative_activity_path_is_ambiguous(estate, field):
    repo, wt, cfg = estate
    (repo / ".agenttalk/supervisor.json").write_text(json.dumps({
        "agents": {"seat": {field: "seat/task"}}}))
    code, text = run(cfg, wt)
    assert code != 0 and "relative" in text and "ambiguous" in text, text
    assert (wt / "source.txt").exists()


def test_replacement_commit_cannot_fake_remote_ancestry(estate, monkeypatch):
    monkeypatch.delenv("GIT_NO_REPLACE_OBJECTS", raising=False)
    repo, wt, cfg = estate
    base = git(repo, "rev-parse", "main")
    (wt / "source.txt").write_text("not merged remotely")
    git(wt, "commit", "-qam", "unmerged")
    unmerged = git(wt, "rev-parse", "HEAD")
    git(repo, "replace", "--graft", base, unmerged)
    assert git(repo, "merge-base", "--is-ancestor", unmerged, base) == ""
    code, text = run(cfg, wt)
    assert code != 0 and "ancestor" in text, text
    assert (wt / "source.txt").read_text() == "not merged remotely"


def test_head_moves_between_checks_keeps_checkout(estate, monkeypatch):
    from agenttalk import worktree_release as release_mod
    repo, wt, cfg = estate
    base = git(wt, "rev-parse", "HEAD")
    (wt / "source.txt").write_text("merged work")
    git(wt, "commit", "-qam", "merged")
    git(wt, "push", "origin", "finished:main")
    original = release_mod._check_worktree
    checks = []

    def move_head(*args):
        result = original(*args)
        checks.append(result[1])
        if len(checks) == 1:
            git(wt, "checkout", "--detach", base)
        return result

    monkeypatch.setattr(release_mod, "_check_worktree", move_head)
    code, text = run(cfg, wt)
    assert len(checks) == 2 and checks[0] != checks[1], checks
    assert code != 0 and "HEAD changed" in text, text
    assert (wt / "source.txt").read_text() == "original\n"


@pytest.mark.parametrize("reason", ["unmerged", "dirty", "launch", "locked", "main", "unregistered"])
def test_cheap_refusal_does_not_walk_checkout(estate, monkeypatch, reason):
    from agenttalk import worktree_release as release_mod
    repo, wt, cfg = estate
    if reason == "unmerged":
        (wt / "source.txt").write_text("unmerged")
        git(wt, "commit", "-qam", "unmerged")
    elif reason == "dirty":
        (wt / "source.txt").write_text("unfinished")
    elif reason == "launch":
        (repo / ".agenttalk/supervisor.json").write_text(json.dumps({"cwd": str(wt)}))
    elif reason == "locked":
        git(repo, "worktree", "lock", str(wt))
    elif reason == "main":
        wt = repo
    else:
        wt = cfg.scratch_root / "ordinary"
        wt.mkdir()

    def walked(path):
        pytest.fail("walked a checkout that a cheap check should refuse")

    monkeypatch.setattr(release_mod, "_tree_size", walked)
    code, text = run(cfg, wt)
    assert code != 0 and "KEPT" in text, text
    assert wt.exists()


@pytest.mark.parametrize("held", [".git/settings.local", ".git"])
def test_842_another_checkout_inside_is_kept_by_release(estate, held):
    """#842, the control: worktree release already keeps a checkout with any `.git` below its own (a folder holding an
    ordinary file, or a linked checkout's `.git` file); the lane removals now apply the same rule."""
    repo, wt, cfg = estate
    kept = wt / ".worktrees" / "inner" / held
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("only copy", encoding="utf-8")
    code, text = run(cfg, wt)
    assert code != 0 and ("nested repository" in text or "another checkout" in text), text
    assert kept.read_text(encoding="utf-8") == "only copy"


@pytest.mark.parametrize("metadata", [".git", ".GIT"])
def test_nested_repository_in_cache_is_kept(estate, metadata):
    _, wt, cfg = estate
    nested = wt / "__pycache__" / "nested"
    nested.mkdir(parents=True)
    git(nested, "init")
    git(nested, "config", "user.name", "Test Author")
    git(nested, "config", "user.email", "test@example.invalid")
    (nested / "work.txt").write_text("unpushed work")
    git(nested, "add", ".")
    git(nested, "commit", "-qm", "only copy")
    head = git(nested, "rev-parse", "HEAD")
    if metadata != ".git":
        (nested / ".git").rename(nested / "metadata-temp")
        (nested / "metadata-temp").rename(nested / metadata)
    code, text = run(cfg, wt)
    assert code != 0 and "nested repository" in text, text
    assert (nested / "work.txt").read_text() == "unpushed work"
    assert git(nested, f"--git-dir={nested / metadata}", "rev-parse", "HEAD") == head


@pytest.mark.parametrize("when", ["before-checks", "before-remove"])
def test_stale_fsmonitor_cannot_hide_edits(estate, tmp_path, monkeypatch, when):
    from agenttalk import worktree_release as release_mod
    repo, wt, cfg = estate
    hook = tmp_path / "stale-monitor.sh"
    hook.write_bytes(b"#!/bin/sh\nprintf 'unchanged-token\\0'\n")
    hook.chmod(0o755)
    git(repo, "config", "core.fsmonitor", hook.as_posix())
    git(repo, "config", "core.untrackedCache", "true")
    for _ in range(2):
        git(wt, "status", "--porcelain")
    def edit():
        (wt / "source.txt").write_text("edit hidden by stale monitor\n")
        assert git(wt, "status", "--porcelain") == "", "the real hook must hide the edit"

    if when == "before-checks":
        edit()
    else:
        original = release_mod._check_worktree
        checks = 0

        def late_edit(*args):
            nonlocal checks
            result = original(*args)
            checks += 1
            if checks == 2:
                edit()
            return result

        monkeypatch.setattr(release_mod, "_check_worktree", late_edit)
    code, text = run(cfg, wt)
    reason = "uncommitted" if when == "before-checks" else "git worktree failed"
    assert code != 0 and reason in text, text
    assert (wt / "source.txt").read_text() == "edit hidden by stale monitor\n"


@pytest.mark.parametrize("report", [False, True])
def test_unrelated_relative_lanes_do_not_block_release(estate, report, monkeypatch):
    repo, wt, cfg = estate
    monkeypatch.chdir(repo)  # under the suite's fence a caller-relative spelling must lie inside it: here it does
    state = repo / ".agenttalk/state"
    state.mkdir()
    # Synthetic shape from the review: five relative lanes (three active),
    # three absolute active lanes. No desktop records are read by this test.
    lanes = {f"relative-{i}": {"status": "active" if i < 3 else "abandoned",
                              "worktree_path": f".worktrees/other-{i}"} for i in range(5)}
    lanes.update({f"absolute-{i}": {"status": "active",
                                  "worktree_path": str(repo / ".worktrees" / f"absolute-{i}")}
                  for i in range(3)})
    (state / "lanes.json").write_text(json.dumps({"lanes": lanes}))
    code, text = run(cfg, None if report else wt)
    assert code == 0 and ("WOULD RELEASE" if report else "REMOVED") in text, text
    assert wt.exists() == report


@pytest.mark.parametrize("binding", ["repo", "cwd", "canonical", "launch-lane"])
def test_relative_lane_still_protects_its_checkout(estate, tmp_path, monkeypatch, binding):
    repo, wt, cfg = estate
    state = repo / ".agenttalk/state"
    state.mkdir()
    row = {"status": "active", "worktree_path": os.path.relpath(wt, repo)}
    if binding == "cwd":
        monkeypatch.chdir(tmp_path)
        row["worktree_path"] = os.path.relpath(wt, tmp_path)
    elif binding == "canonical":
        row["worktree_path"] = "old-relative-spelling"
        row["worktree_toplevel_canonical"] = str(wt)
    elif binding == "launch-lane":
        row["status"] = "delivered"
        requests = state / "launch-requests"
        requests.mkdir()
        (requests / "request.json").write_text(json.dumps({"state": "pending", "lane_id": "held"}))
    (state / "lanes.json").write_text(json.dumps({"lanes": {"held": row}}))
    code, text = run(cfg, wt)
    assert code != 0 and "held" in text and "lanes.json" in text, text
    assert (wt / "source.txt").exists()


def test_bare_repository_in_cache_is_kept(estate):
    repo, wt, cfg = estate
    bare = wt / "__pycache__" / "backup.git"
    bare.parent.mkdir()
    git(repo, "clone", "--bare", str(repo), str(bare))
    # The only ref to this commit is in the nested bare repository.
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    git(bare, "config", "user.name", "Test Author")
    git(bare, "config", "user.email", "test@example.invalid")
    head = git(bare, "commit-tree", tree, "-m", "only nested copy")
    git(bare, "update-ref", "refs/heads/only-here", head)
    code, text = run(cfg, wt)
    assert code != 0 and "repository" in text, text
    assert git(bare, "rev-parse", "refs/heads/only-here") == head


@pytest.mark.parametrize("settings", [[], ["core.checkStat", "minimal"],
                                     ["core.trustctime", "false"], ["both"]])
def test_stat_identical_edit_is_kept(estate, settings):
    repo, wt, cfg = estate
    if settings == ["both"]:
        git(repo, "config", "core.checkStat", "minimal")
        git(repo, "config", "core.trustctime", "false")
    elif settings:
        git(repo, "config", *settings)
    source = wt / "source.txt"
    # Make the cached time older than the index without sleeps or a racy index.
    os.utime(source, (1_600_000_000, 1_600_000_000))
    git(wt, "update-index", "--refresh")
    before = source.stat()
    changed = b"X" + source.read_bytes()[1:]
    source.write_bytes(changed)
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    if settings == ["both"]:
        assert git(wt, "status", "--porcelain") == "", "reproduce the misleading stat cache"
    code, text = run(cfg, wt)
    assert code != 0 and ("content" in text or "uncommitted" in text), text
    assert source.read_bytes() == changed


@pytest.mark.parametrize("estate", ["false", "true", "input"], indirect=True)
@pytest.mark.parametrize("dirty", [False, True], ids=["clean", "edited"])
def test_crlf_tracked_content_release(estate, dirty):
    repo, wt, cfg = estate
    (wt / "source.txt").write_bytes(b"original\n")
    (wt / ".gitattributes").write_text("source.txt text eol=crlf\n")
    git(wt, "add", ".gitattributes")
    git(wt, "add", "--renormalize", "source.txt")
    git(wt, "commit", "-qm", "line ending policy")
    git(repo, "fetch", "origin")
    git(wt, "push", "origin", "finished:main")
    # Have Git write the checkout bytes and their index stat data together.
    # A manual LF-to-CRLF rewrite can leave a stat-dirty, content-clean fixture.
    (wt / "source.txt").unlink()
    git(wt, "checkout-index", "--force", "--index", "--", "source.txt")
    assert git(wt, "status", "--porcelain", "--untracked-files=all") == ""
    assert (wt / "source.txt").read_bytes() == b"original\r\n"
    if dirty:
        (wt / "source.txt").write_bytes(b"modified\r\n")
    code, text = run(cfg, wt)
    if dirty:
        assert code != 0 and "uncommitted" in text, text
        assert (wt / "source.txt").read_bytes() == b"modified\r\n"
    else:
        assert code == 0 and "REMOVED" in text, text


def _commit_exact(repo, wt, files, autocrlf):
    """Commit these exact bytes (no conversion), publish them, then turn the line-ending setting on."""
    for name, data in files.items():
        (wt / name).write_bytes(data)
    git(wt, "-c", "core.autocrlf=false", "add", "--", *files)
    git(wt, "commit", "-qm", "exact bytes")
    git(repo, "fetch", "origin")
    git(wt, "push", "origin", "finished:main")
    git(repo, "config", "core.autocrlf", autocrlf)
    assert git(wt, "status", "--porcelain", "--untracked-files=all") == ""


def _same_size_same_time_edit(wt, path):
    """Change a file without changing its size or time, so Git's status cannot see it."""
    # On Linux and macOS the rewrite moves the file's ctime, and with the default core.trustctime=true a second
    # boundary between the refresh and the rewrite would make status see the edit before the code under test runs.
    git(wt, "config", "core.trustctime", "false")
    os.utime(path, (1_600_000_000, 1_600_000_000))
    git(wt, "update-index", "--refresh")
    before = path.stat()
    changed = b"X" + path.read_bytes()[1:]
    path.write_bytes(changed)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert git(wt, "status", "--porcelain") == "", "reproduce the misleading stat cache"
    return changed


@pytest.mark.parametrize("setting", ["true", "input"])
@pytest.mark.parametrize("data", [b"one\r\ntwo\r\n", b"one\r\ntwo\nthree\r\n"], ids=["crlf", "mixed"])
def test_a_clean_worktree_with_a_committed_crlf_file_is_released(estate, setting, data):
    repo, wt, cfg = estate
    _commit_exact(repo, wt, {"crlf.txt": data}, setting)
    code, text = run(cfg, wt)
    assert code == 0 and "REMOVED" in text, text


# core.autocrlf is false for the base commit and its checkout, so on every machine source.txt is LF in the index
# and in the work tree when the rule for it arrives. The case's own setting comes on after that (see _commit_exact).
@pytest.mark.parametrize(
    ("estate", "setting"), [("false", "true"), ("false", "input")], ids=["true", "input"], indirect=["estate"]
)
@pytest.mark.parametrize(
    "rules", [b"* text=auto\r\n", b"source.txt text eol=crlf\r\n"], ids=["rule-for-all-guard", "rule-for-other-file"]
)
def test_a_gitattributes_committed_with_crlf_is_released(estate, rules, setting):
    # the second rule leaves .gitattributes itself out of the conversion: kept by master, released now
    repo, wt, cfg = estate
    _commit_exact(repo, wt, {".gitattributes": rules}, setting)
    code, text = run(cfg, wt)
    assert code == 0 and "REMOVED" in text, text


@pytest.mark.parametrize("edit", ["append", "same-size-same-time"])
def test_an_edit_to_a_committed_crlf_file_is_kept(estate, edit):
    repo, wt, cfg = estate
    _commit_exact(repo, wt, {"crlf.txt": b"one\r\ntwo\r\n"}, "true")
    path = wt / "crlf.txt"
    if edit == "append":
        changed = path.read_bytes() + b"three\r\n"
        path.write_bytes(changed)
    else:
        changed = _same_size_same_time_edit(wt, path)
    code, text = run(cfg, wt)
    assert code != 0 and ("uncommitted" if edit == "append" else "content differs") in text, text
    assert path.read_bytes() == changed


@pytest.mark.skipif(os.name == "nt", reason="a Windows file name cannot hold a carriage return or a line feed")
@pytest.mark.parametrize("name", ["odd\nname.txt", "odd\rname.txt", "odd\r"])
@pytest.mark.parametrize("edit", [False, True], ids=["clean", "edited"])
def test_a_tracked_name_holding_a_line_end_is_checked_one_file_at_a_time(estate, name, edit):
    repo, wt, cfg = estate
    _commit_exact(repo, wt, {name: b"one\ntwo\n"}, "false")
    changed = _same_size_same_time_edit(wt, wt / name) if edit else None
    code, text = run(cfg, wt)
    if edit:
        assert code != 0 and "content differs" in text and (wt / name).read_bytes() == changed, text
    else:
        assert code == 0 and "REMOVED" in text, text


@pytest.mark.parametrize("name", ['"source.txt"', '"./source.txt"'])
@pytest.mark.parametrize("flags", [(), ("--no-filters",)], ids=["converted", "raw"])
def test_a_name_starting_with_a_quote_is_never_read_as_a_different_file(estate, name, flags):
    # Git reads an input line that starts with a double quote as a quoted path and would hash source.txt instead;
    # the literal name does not exist here, so the one-file call must be the one that answers, with a refusal.
    _, wt, _ = estate
    with pytest.raises(worktree_release.Refused):
        worktree_release._hash_files(wt, [name], {name: 0}, frozenset(), *flags)


def test_the_full_check_refuses_a_quoted_name_that_is_not_on_disk(estate, monkeypatch):
    _, wt, _ = estate
    blob = git(wt, "rev-parse", "HEAD:source.txt")
    real = worktree_release._git

    def listing(repo, *args, **kwargs):
        if args[:3] == ("ls-files", "--stage", "-z"):
            return 0, f'100644 {blob} 0\t"source.txt"\0'
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_git", listing)
    with pytest.raises(worktree_release.Refused):
        worktree_release._check_tracked_content(wt)


@pytest.mark.skipif(os.name == "nt", reason="a Windows file name cannot hold a double quote")
def test_an_edit_to_a_file_whose_name_starts_with_a_quote_is_kept(estate):
    repo, wt, cfg = estate  # '"source.txt"' holds the same bytes as source.txt: the wrong file would hash the same
    _commit_exact(repo, wt, {'"source.txt"': b"original\n"}, "false")
    assert git(wt, "rev-parse", 'HEAD:"source.txt"') == git(wt, "rev-parse", "HEAD:source.txt")
    changed = _same_size_same_time_edit(wt, wt / '"source.txt"')
    code, text = run(cfg, wt)
    assert code != 0 and "content differs" in text and (wt / '"source.txt"').read_bytes() == changed, text


def test_a_hash_answer_that_does_not_match_the_names_sent_refuses(estate, monkeypatch):
    repo, wt, cfg = estate
    real = worktree_release._git

    def short(repo, *args, **kwargs):
        return (0, "") if "--stdin-paths" in args else real(repo, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_git", short)
    with pytest.raises(worktree_release.Refused, match="answer"):
        worktree_release._check_tracked_content(wt)


def test_git_untracked_cache_override_wins_over_repository_config(estate):
    from agenttalk import worktree_release as release_mod
    repo, wt, _ = estate
    git(repo, "config", "core.untrackedCache", "true")
    assert git(wt, "config", "--bool", "core.untrackedCache") == "true"
    # Ask Git for its effective setting through the same boundary used by
    # checks and removal. This pins the cache override independently of fsmonitor.
    assert release_mod._read_git(wt, "config", "--bool", "core.untrackedCache") == "false"
    assert git(wt, "config", "--bool", "core.untrackedCache") == "true", "do not edit user config"


def test_a_path_read_from_git_keeps_every_character_but_the_line_end(tmp_path):
    # Round 17, automated comment 4236579571: the fence check trimmed the spaces from the
    # address Git gave for origin. A path is now read as Git wrote it, line end removed only:
    # spaces at either end stay, and a carriage return is not turned into a line end.
    from agenttalk import worktree_release as release_mod
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    value = " a\rb "
    git(repo, "config", "test.value", value)
    assert release_mod._read_git_path(repo, "config", "--get", "test.value") == value


def _finished_lane(repo, wt, status):
    state = repo / ".agenttalk/state"
    state.mkdir(exist_ok=True)
    (state / "lanes.json").write_text(json.dumps({"lanes": {"one": {"status": status, "worktree_path": str(wt)}}}))


@contextlib.contextmanager
def _session_on_lane(repo):
    """The wrapper's side of the token, held for the block."""
    lane_occupancy.hold(Store(repo), "one")
    try:
        yield
    finally:
        lane_occupancy._close(lane_occupancy._HELD.pop("one"))


@pytest.mark.parametrize("status", ["delivered", "abandoned"])
def test_release_keeps_a_checkout_while_its_lane_token_is_held(estate, status):
    repo, wt, cfg = estate
    _finished_lane(repo, wt, status)

    with _session_on_lane(repo):
        code, text = run(cfg, wt)

    assert code == 1 and lane_occupancy.refusal("one", lane_occupancy.IN_USE) in text, text
    assert (wt / "source.txt").exists()
    code, text = run(cfg, wt)  # the session ended, and nothing of the refusal is left behind
    assert code == 0 and "REMOVED" in text, text
    assert not wt.exists()


@pytest.mark.parametrize("status", ["delivered", "abandoned"])
def test_release_keeps_a_checkout_whose_lane_token_cannot_be_checked(estate, status):
    repo, wt, cfg = estate
    _finished_lane(repo, wt, status)
    (repo / ".agenttalk/lane-occupancy/lane-one.token").mkdir(parents=True)  # not a plain file: never read as free

    code, text = run(cfg, wt)

    assert code == 1 and lane_occupancy.UNKNOWN in text, text
    assert (wt / "source.txt").exists()


def test_release_report_does_not_offer_a_checkout_whose_lane_is_in_use(estate):
    repo, wt, cfg = estate
    _finished_lane(repo, wt, "delivered")

    with _session_on_lane(repo):
        code, text = run(cfg, None)

    assert code == 0 and f"WOULD RELEASE {wt}" not in text
    assert lane_occupancy.refusal("one", lane_occupancy.IN_USE) in text
    assert wt.exists()


def test_release_report_does_not_offer_a_checkout_whose_token_folder_cannot_be_checked(estate):
    """R5-01: a token folder that is not a plain folder makes the lane's state unknown. The report must say so, as the
    release does, and must not replace or add anything."""
    repo, wt, cfg = estate
    _finished_lane(repo, wt, "delivered")
    damaged = repo / ".agenttalk/lane-occupancy"
    damaged.write_text("not a folder")

    code, text = run(cfg, None)

    assert code == 0 and f"WOULD RELEASE {wt}" not in text and lane_occupancy.UNKNOWN in text, text
    assert damaged.read_text() == "not a folder"
    code, text = run(cfg, wt)
    assert code == 1 and lane_occupancy.UNKNOWN in text, text
    assert (wt / "source.txt").exists()


@pytest.mark.parametrize("name", ["lane-occupancy", "lane-one.token"], ids=["the folder", "the token"])
def test_release_report_does_not_offer_a_checkout_whose_token_cannot_be_looked_at(estate, monkeypatch, name):
    """R6-01: a look the system refuses is not a missing token. The fake raises, as a real permission error would, and
    `os.path.lexists` hides that as "absent", as the standard library does."""
    repo, wt, cfg = estate
    _finished_lane(repo, wt, "delivered")
    (repo / ".agenttalk/lane-occupancy").mkdir()
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if os.fspath(path).endswith(name):
            raise PermissionError(13, "denied", os.fspath(path))
        return real(path, *args, **kwargs)

    def lexists(path):
        try:
            lstat(path)
        except OSError:
            return False
        return True

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os.path, "lexists", lexists)

    code, text = run(cfg, None)

    assert code == 0 and f"WOULD RELEASE {wt}" not in text and lane_occupancy.UNKNOWN in text, text
    assert wt.exists()


def test_release_report_creates_no_token(estate):
    repo, wt, cfg = estate
    _finished_lane(repo, wt, "delivered")

    code, text = run(cfg, None)

    assert code == 0 and f"WOULD RELEASE {wt}" in text, text
    assert not (repo / ".agenttalk/lane-occupancy").exists()


def test_a_session_that_starts_during_release_is_refused_until_the_checkout_is_gone(estate, monkeypatch):
    """Release first: the claim is taken before the last check and kept through the removal."""
    repo, wt, cfg = estate
    _finished_lane(repo, wt, "delivered")
    store, real, refused = Store(repo), worktree_release._read_git, []

    def read_git(where, *args, **kwargs):
        if args[:2] == ("worktree", "remove"):
            with pytest.raises(lane_occupancy.LaneOccupied):
                lane_occupancy.hold(store, "one")
            refused.append(True)
        return real(where, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_read_git", read_git)

    code, text = run(cfg, wt)

    assert code == 0 and refused == [True], text
    assert lane_occupancy.peek(store, "one") is None  # let go of when the removal is over


def test_release_refuses_when_the_lane_changes_after_its_last_full_check(estate, monkeypatch):
    """The token does not keep a lane writer out, so the lane is looked at once more under the config lock: a lane that
    recovery reactivated just before that lock keeps its checkout."""
    repo, wt, cfg = estate
    _finished_lane(repo, wt, "delivered")
    real_lock, fired = Store._config_lock, []

    def lock(self, *args, **kwargs):
        if not fired:
            fired.append(True)
            _finished_lane(repo, wt, "active")
        return real_lock(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_config_lock", lock)

    code, text = run(cfg, wt)

    assert fired and code == 1 and "active lane" in text, text
    assert (wt / "source.txt").exists()


def test_a_lane_writer_that_arrives_while_release_removes_the_checkout_waits_until_it_is_gone(estate, monkeypatch):
    repo, wt, cfg = estate
    _finished_lane(repo, wt, "delivered")
    store, real, events = Store(repo), worktree_release._read_git, []

    def writer():
        with store._config_lock():
            events.append("saved")

    thread = threading.Thread(target=writer)

    def read_git(where, *args, **kwargs):
        if args[:2] == ("worktree", "remove"):
            thread.start()
            thread.join(timeout=2.0)  # long enough for a writer that is not held back to get its save in
        result = real(where, *args, **kwargs)
        if args[:2] == ("worktree", "remove"):
            events.append("removed")
        return result

    monkeypatch.setattr(worktree_release, "_read_git", read_git)

    code, text = run(cfg, wt)
    thread.join(timeout=30)

    assert code == 0, text
    assert events == ["removed", "saved"]


@pytest.mark.parametrize("retained", [None, "bad", {}, [None], [7], [""]])
def test_release_refuses_damaged_retained_checkout_links(estate, retained):
    repo, wt, cfg = estate
    state = repo / ".agenttalk/state"
    state.mkdir()
    (state / "lanes.json").write_text(json.dumps({"lanes": {"reassigned": {
        "status": "active", "occupancy_worktrees": retained}}}))
    before = (wt / "source.txt").read_bytes()
    head = git(repo, "rev-parse", "finished")

    code, text = run(cfg, wt)

    assert code == 1 and "lanes.json lane reassigned: could not read retained occupancy worktrees" in text, text
    assert wt.is_dir() and (wt / "source.txt").read_bytes() == before
    assert git(repo, "rev-parse", "finished") == head


def _surviving_checkout_advice(damaged_field):
    """The advice for a lane whose OTHER saved checkout path names the real folder, which still exists: the
    acknowledgement ("the worktree is gone") would be refused, so it is not offered; repair the field, then retire."""
    other = "worktree_toplevel_canonical" if damaged_field == "worktree_path" else "worktree_path"
    return (
        f"the lane's other saved checkout path ({other}) names a folder that still exists, so retiring it as missing "
        f"is refused: inspect that folder, set {damaged_field} in lanes.json lane 'reassigned' to its real absolute "
        "folder, then run `lane abandon --id reassigned`"
    )


@pytest.mark.parametrize("field,damaged", [
    *(('occupancy_worktrees', value) for value in (None, "bad", {}, [None], [7], [""])),
    *((field, value) for field in ("worktree_path", "worktree_toplevel_canonical")
      for value in (7, {}, [], False)),
])
def test_assign_refuses_damaged_checkout_links(tmp_path, capsys, field, damaged):
    from test_lanes import _assign_worktree, _branch, _repo, _run_raw

    from agenttalk import lanes

    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "reassigned")
    checkout = Path(lane["worktree_path"])
    state = Store(root).state_dir / "lanes.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["lanes"]["reassigned"][field] = damaged
    state.write_text(json.dumps(data), encoding="utf-8")
    before = state.read_bytes()
    content = (checkout / "src/core/a.py").read_bytes()
    branch = git(root, "rev-parse", "lane/reassigned")
    capsys.readouterr()

    code = _run_raw(["lane", "assign", "--id", "reassigned", "--force", "--from", "lead",
                     "--assignee", "dev2", "--advisory", "--domain", "core", "--base", base,
                     "--target", _branch(root), "--path", "src/core", "--no-worktree",
                     "--worktree-waiver-reason", "second generation"], root)

    output = capsys.readouterr().err
    updated = lanes.load_lanes(Store(root))["lanes"]["reassigned"]
    reason = (
        "could not read retained occupancy worktrees"
        if field == "occupancy_worktrees"
        else f"lanes.json lane reassigned: could not read current checkout path {field}; "
        + _surviving_checkout_advice(field)
    )
    assert code == 2 and output == f"agenttalk lane assign: {reason}\n", output
    assert state.read_bytes() == before
    assert updated["assignee"] == "dev"
    assert (checkout / "src/core/a.py").read_bytes() == content
    assert git(root, "rev-parse", "lane/reassigned") == branch


@pytest.mark.parametrize("canonical", [None, ""])
def test_assign_checks_fallback_current_checkout_path(tmp_path, capsys, canonical):
    from test_lanes import _assign_worktree, _branch, _repo, _run_raw

    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "reassigned")
    checkout = Path(lane["worktree_path"])
    state = Store(root).state_dir / "lanes.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["lanes"]["reassigned"]["worktree_path"] = 7
    data["lanes"]["reassigned"]["worktree_toplevel_canonical"] = canonical
    state.write_text(json.dumps(data), encoding="utf-8")
    before = state.read_bytes()
    content = (checkout / "src/core/a.py").read_bytes()
    branch = git(root, "rev-parse", "lane/reassigned")
    capsys.readouterr()

    code = _run_raw(
        [
            "lane",
            "assign",
            "--id",
            "reassigned",
            "--force",
            "--from",
            "lead",
            "--assignee",
            "dev2",
            "--advisory",
            "--domain",
            "core",
            "--base",
            base,
            "--target",
            _branch(root),
            "--path",
            "src/core",
            "--no-worktree",
            "--worktree-waiver-reason",
            "second generation",
        ],
        root,
    )

    assert code == 2
    assert capsys.readouterr().err == (
        "agenttalk lane assign: lanes.json lane reassigned: could not read current checkout path worktree_path; "
        "to retire this lane without using its checkout, run "
        "`lane abandon --id reassigned --acknowledge-missing-worktree`\n"
    )
    assert state.read_bytes() == before
    assert (checkout / "src/core/a.py").read_bytes() == content
    assert git(root, "rev-parse", "lane/reassigned") == branch


@pytest.mark.parametrize("damaged", [False, 0, [], {}, "", None])
def test_assign_only_repairs_an_absent_fallback_checkout(tmp_path, capsys, damaged):
    from test_lanes import _assign_worktree, _branch, _repo, _run_raw

    from agenttalk import lanes

    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "reassigned")
    checkout = Path(lane["worktree_path"])
    state = Store(root).state_dir / "lanes.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["lanes"]["reassigned"]["worktree_path"] = damaged
    data["lanes"]["reassigned"]["worktree_toplevel_canonical"] = None
    state.write_text(json.dumps(data), encoding="utf-8")
    before = state.read_bytes()
    content = (checkout / "src/core/a.py").read_bytes()
    branch = git(root, "rev-parse", "lane/reassigned")
    capsys.readouterr()

    code = _run_raw(
        [
            "lane",
            "assign",
            "--id",
            "reassigned",
            "--force",
            "--from",
            "lead",
            "--assignee",
            "dev2",
            "--advisory",
            "--domain",
            "core",
            "--base",
            base,
            "--target",
            _branch(root),
            "--path",
            "src/core",
            "--no-worktree",
            "--worktree-waiver-reason",
            "repair empty checkout",
        ],
        root,
    )

    output = capsys.readouterr().err
    if damaged is not None:
        assert code == 2
        assert output == (
            "agenttalk lane assign: lanes.json lane reassigned: "
            "could not read current checkout path worktree_path; "
            "to retire this lane without using its checkout, run "
            "`lane abandon --id reassigned --acknowledge-missing-worktree`\n"
        )
        assert state.read_bytes() == before
        assert (checkout / "src/core/a.py").read_bytes() == content
        assert git(root, "rev-parse", "lane/reassigned") == branch
        return
    assert code == 0 and output == ""
    updated = lanes.load_lanes(Store(root))["lanes"]["reassigned"]
    assert updated["assignee"] == "dev2"
    assert "occupancy_worktrees" not in updated
    assert "worktree_path" not in updated and "worktree_toplevel_canonical" not in updated
    assert state.read_bytes() != before
    assert (checkout / "src/core/a.py").read_bytes() == content
    assert git(root, "rev-parse", "lane/reassigned") == branch


@pytest.mark.parametrize("field", ["worktree_path", "worktree_toplevel_canonical"])
@pytest.mark.parametrize("whitespace", ["   ", " \t\n "])
def test_assign_names_whitespace_checkout_path(tmp_path, capsys, field, whitespace):
    from test_lanes import _assign_worktree, _branch, _repo, _run_raw

    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "reassigned")
    checkout = Path(lane["worktree_path"])
    state = Store(root).state_dir / "lanes.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    data["lanes"]["reassigned"]["worktree_toplevel_canonical"] = None
    data["lanes"]["reassigned"][field] = whitespace
    state.write_text(json.dumps(data), encoding="utf-8")
    before = state.read_bytes()
    content = (checkout / "src/core/a.py").read_bytes()
    branch = git(root, "rev-parse", "lane/reassigned")
    capsys.readouterr()

    code = _run_raw(
        [
            "lane",
            "assign",
            "--id",
            "reassigned",
            "--force",
            "--from",
            "lead",
            "--assignee",
            "dev2",
            "--advisory",
            "--domain",
            "core",
            "--base",
            base,
            "--target",
            _branch(root),
            "--path",
            "src/core",
            "--no-worktree",
            "--worktree-waiver-reason",
            "second generation",
        ],
        root,
    )

    assert code == 2
    # A path of only whitespace is non-absolute as stored, so the advice for it starts with replacing or emptying it.
    first_step = (
        "replace worktree_path in lanes.json lane 'reassigned' with the checkout's real absolute folder (a relative "
        "path cannot be acknowledged as missing; if no folder with exactly that name exists anywhere, set "
        'worktree_path to empty text ("") instead), then '
        if field == "worktree_path"
        else ""
    )
    # a whitespace canonical path leaves the real worktree_path naming the folder that exists: no acknowledgement
    retire = (
        f"to retire this lane without using its checkout, {first_step}run "
        "`lane abandon --id reassigned --acknowledge-missing-worktree`"
        if field == "worktree_path"
        else _surviving_checkout_advice(field)
    )
    assert capsys.readouterr().err == (
        f"agenttalk lane assign: lanes.json lane reassigned: could not read current checkout path {field}; {retire}\n"
    )
    assert state.read_bytes() == before
    assert (checkout / "src/core/a.py").read_bytes() == content
    assert git(root, "rev-parse", "lane/reassigned") == branch


# ------------------------------------------------- #737: the content check works in bounded groups
MIB = 1024 * 1024


def _names(count, prefix="f"):
    return [f"{prefix}{i:05d}.txt" for i in range(count)]


class _FakeGit:
    """Stands in for ``subprocess.run`` under the real ``_git``: it answers ls-files, check-attr and hash-object for
    synthetic tracked files, with a different hash for every file, and records every call."""

    def __init__(self, names, attrs=None, crlf=(), edited=(), override=None, drivers=()):
        self.names = list(names)
        self.drivers = drivers
        self.blob = {n: f"{i + 1:040x}" for i, n in enumerate(self.names)}
        self.attrs, self.crlf, self.edited, self.override = attrs or {}, set(crlf), set(edited), override
        self.calls = []  # (command, names asked, flags, timeout, from stdin)

    def hash_of(self, name, raw):
        if name in self.edited or (name in self.crlf and not raw):
            return f"{int(self.blob[name], 16) + (1 << 100):040x}"  # the converted hash of a CRLF file, or any edit
        return self.blob[name]

    def __call__(self, cmd, **kwargs):
        args = cmd[11:]  # after `git -C <repo>` and the four -c options that _git adds
        command, data = args[0], kwargs.get("input")
        flags = tuple(a for a in args[1:] if a.startswith("--") and a not in ("--stdin-paths", "--stdin", "--"))
        asked = []
        if command == "ls-files":
            out = "".join(f"100644 {self.blob[n]} 0\t{n}\0" for n in self.names)
        elif command == "config":
            assert args == ["config", "--name-only", "--get-regexp", r"^filter\.(unset|unspecified)\.[^.]+$"]
            out = "".join(f"filter.{driver}.clean\n" for driver in self.drivers)
        elif command == "check-attr":
            asked = data.decode().split("\0")[:-1]
            out = "".join(f"{n}\0filter\0{self.attrs.get(n, 'unspecified')}\0" for n in asked)
        else:  # hash-object, from stdin or with one literal argument
            raw = "--no-filters" in flags
            asked = data.decode().split("\n")[:-1] if "--stdin-paths" in args else [args[-1]]
            out = "".join(self.hash_of(n, raw) + "\n" for n in asked)
        self.calls.append((command, asked, flags, kwargs.get("timeout"), "--stdin-paths" in args))
        result = types.SimpleNamespace(returncode=0, stdout=out if kwargs.get("text") else out.encode())
        if command == "config" and not self.drivers:
            result.returncode = 1
        return (self.override(self, len(self.calls), command, result) or result) if self.override else result

    def groups(self, raw):
        """The names of each stdin hash call of one pass."""
        return [c[1] for c in self.calls if c[0] == "hash-object" and c[4] and ("--no-filters" in c[2]) == raw]


@pytest.fixture
def fake_git(tmp_path, monkeypatch):
    """Install _FakeGit and file metadata; returns (the fake, the names whose metadata was read)."""
    real_which = shutil.which
    # These are subprocess doubles; resolving a real Git binary is not a prerequisite.
    monkeypatch.setattr(shutil, "which", lambda name: "git" if name == "git" else real_which(name))

    def install(names, sizes=None, lstat_error=None, recheck=None, **kwargs):
        fake, read, real = _FakeGit(names, **kwargs), [], Path.lstat
        known = {str(tmp_path / n): n for n in fake.names}

        def lstat(self, *args, **kw):
            name = known.get(str(self))
            if name is None:
                return real(self, *args, **kw)
            read.append(name)
            if lstat_error and name == lstat_error[0]:
                raise lstat_error[1]
            snapshot = types.SimpleNamespace(st_size=(sizes or {}).get(name, 1), st_mtime_ns=100)
            if read.count(name) == 2 and recheck:
                return recheck(name, snapshot, fake)
            return snapshot

        monkeypatch.setattr(worktree_release.subprocess, "run", fake)
        monkeypatch.setattr(Path, "lstat", lstat)
        return fake, read

    return install


@pytest.mark.parametrize(
    "count,expected", [(0, []), (1, [1]), (1024, [1024]), (1025, [1024, 1]), (2049, [1024, 1024, 1])]
)
@pytest.mark.parametrize("pass_two", [False, True], ids=["converted-matches", "converted-differs-raw-matches"])
def test_the_count_limit_splits_the_hash_calls_in_both_passes(tmp_path, fake_git, count, expected, pass_two):
    names = _names(count)
    fake, _ = fake_git(names, crlf=names if pass_two else ())

    worktree_release._check_tracked_content(tmp_path)

    assert [len(g) for g in fake.groups(raw=False)] == expected
    assert [len(g) for g in fake.groups(raw=True)] == (expected if pass_two else [])
    assert [g for group in fake.groups(raw=False) for g in group] == names  # every name once, in order
    assert sum(1 for c in fake.calls if c[0] == "check-attr") == (
        1 if count else 0
    )  # one query per check, none if empty
    assert {c[3] for c in fake.calls} == {60}  # every call, the query too, keeps its own minute
    assert all(len(g) * 59 / 1024 <= 60 for g in fake.groups(raw=False))  # a group fits a minute at 59/1024 s per file


@pytest.mark.parametrize(
    "value,filtered",
    [("lfs", True), ("set", True), ("custom-driver", True), ("unspecified", False), ("unset", False)],
)
def test_a_filtered_file_is_hashed_alone_and_any_other_value_is_not_a_filter(tmp_path, fake_git, value, filtered):
    fake, _ = fake_git(["before.txt", "target.txt", "after.txt"], attrs={"target.txt": value})

    worktree_release._check_tracked_content(tmp_path)

    assert fake.groups(raw=False) == (
        [["before.txt"], ["target.txt"], ["after.txt"]] if filtered else [["before.txt", "target.txt", "after.txt"]]
    )


@pytest.mark.parametrize("driver", ["unset", "unspecified"])
def test_746_configured_sentinel_driver_gets_its_own_calls(tmp_path, fake_git, driver):
    names = ["before.txt", "one.txt", "two.txt", "after.txt"]
    fake, _ = fake_git(names, attrs=dict.fromkeys(names[1:3], driver), drivers=[driver], crlf=names)

    worktree_release._check_tracked_content(tmp_path)

    assert fake.groups(raw=False) == [[n] for n in names]
    assert fake.groups(raw=True) == [names]
    assert sum(c[0] == "config" for c in fake.calls) == 1
    assert {c[3] for c in fake.calls} == {60}


def test_746_driver_query_is_once_per_check_not_per_group(tmp_path, fake_git):
    names = _names(2049)
    fake, _ = fake_git(names, crlf=names)

    for check in range(1, 3):
        worktree_release._check_tracked_content(tmp_path)
        assert sum(c[0] == "config" for c in fake.calls) == check
    assert [len(g) for g in fake.groups(raw=False)] == [1024, 1024, 1] * 2
    assert [len(g) for g in fake.groups(raw=True)] == [1024, 1024, 1] * 2


@pytest.mark.parametrize("rc,out", [(2, ""), (1, "filter.unset.clean\n"), (0, "unexpected\n"), (0, "")])
def test_746_uncertain_driver_query_refuses_before_hashing(tmp_path, fake_git, rc, out):
    def fail(fake, index, command, result):
        if command == "config":
            result.returncode, result.stdout = rc, out

    fake, _ = fake_git(_names(3), override=fail)
    with pytest.raises(worktree_release.Refused, match="filter driver"):
        worktree_release._check_tracked_content(tmp_path)
    assert not fake.groups(raw=False) and not fake.groups(raw=True)


@pytest.mark.parametrize("driver", ["unset", "unset.extra"])
def test_746_real_unset_clean_driver_gets_singleton_calls(estate, monkeypatch, driver):
    repo, wt, cfg = estate
    # Git's shell supplies tr on both POSIX and Git for Windows. Uppercase input
    # is lowered by the real driver, proving it ran rather than just being named.
    git(repo, "config", f"filter.{driver}.clean", "tr A-Z a-z")
    (wt / ".gitattributes").write_text(f"*.filtered filter={driver}\n*.plain -filter\n", encoding="utf-8")
    plain = ["plain-one.plain", "plain-two.plain"] if driver == "unset.extra" else []
    for name in ("one.filtered", "two.filtered", *plain):
        (wt / name).write_bytes(b"ORIGINAL\n")
    git(wt, "add", ".gitattributes", "one.filtered", "two.filtered", *plain)
    git(wt, "commit", "-qm", "filtered files")
    assert git(wt, "show", "HEAD:one.filtered") == "original"
    groups, queries, real = [], [], worktree_release._git

    def observe(target, *args, **kwargs):
        if args[0] == "config":
            queries.append(args)
        if args[0] == "hash-object" and "--no-filters" not in args:
            groups.append(kwargs["data"].decode().splitlines())
        return real(target, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_git", observe)
    worktree_release._check_tracked_content(wt)
    assert [g for g in groups if any(n.endswith(".filtered") for n in g)] == [["one.filtered"], ["two.filtered"]]
    if plain:
        assert any(all(name in group for name in plain) for group in groups), groups
    assert len(queries) == 1


@pytest.fixture
def real_content_calls(monkeypatch):
    calls, real = [], worktree_release._git

    def observe(target, *args, **kwargs):
        if args[0] == "hash-object":
            assert "--no-filters" not in args  # these unchanged files match in the converted pass
            calls.append(kwargs["data"].decode().splitlines())
        return real(target, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_git", observe)
    return calls


def test_746_smudge_only_driver_still_gets_singleton_calls(estate, real_content_calls):
    repo, wt, cfg = estate
    git(repo, "config", "filter.unset.smudge", "cat")
    assert git(repo, "config", "--local", "--get-regexp", r"^filter\.unset\.") == "filter.unset.smudge cat"
    (wt / ".gitattributes").write_text("*.filtered filter=unset\n", encoding="utf-8")
    for name in ("a.filtered", "b.filtered"):
        (wt / name).write_bytes(b"ORIGINAL\n")
    git(wt, "add", ".gitattributes", "a.filtered", "b.filtered")
    git(wt, "commit", "-qm", "smudge-only driver")
    assert git(wt, "show", "HEAD:a.filtered") == "ORIGINAL"  # there is no clean transformation

    worktree_release._check_tracked_content(wt)

    filtered_calls = [g for g in real_content_calls if any(n.endswith(".filtered") for n in g)]
    assert filtered_calls == [["a.filtered"], ["b.filtered"]]
    assert len(real_content_calls) == 4  # ordinary files before/after, plus two filtered singletons


@pytest.mark.parametrize("driver", ["unset", "unspecified"])
def test_746_plain_files_go_alone_with_an_ambiguous_driver(estate, real_content_calls, driver):
    repo, wt, cfg = estate
    git(repo, "config", f"filter.{driver}.clean", "cat")
    if driver == "unset":
        (wt / ".gitattributes").write_text("*.plain -filter\n", encoding="utf-8")
    # With unspecified there is no attributes file: every tracked file has no filter attribute.
    for name in ("a.plain", "b.plain"):
        (wt / name).write_bytes(b"unchanged\n")
    git(wt, "add", ".")
    git(wt, "commit", "-qm", "plain files")

    worktree_release._check_tracked_content(wt)

    assert ["a.plain"] in real_content_calls and ["b.plain"] in real_content_calls
    assert len(real_content_calls) == 4
    if driver == "unspecified":
        assert all(len(group) == 1 for group in real_content_calls)  # all four tracked files go alone


def test_746_failed_driver_query_keeps_checkout(estate, monkeypatch):
    repo, wt, cfg = estate
    real = worktree_release._git

    def fail(target, *args, **kwargs):
        if args[:3] == ("config", "--name-only", "--get-regexp"):
            return 2, ""
        return real(target, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_git", fail)
    code, text = run(cfg, wt)
    assert code == 1 and "KEPT" in text and "filter driver" in text and wt.exists(), text


def test_nine_filtered_files_make_nine_converted_calls_and_one_raw_call_each_within_a_minute(tmp_path, fake_git):
    filtered = _names(9, "lfs")
    names = ["a.txt", *filtered, "z.txt"]
    fake, _ = fake_git(names, attrs=dict.fromkeys(filtered, "lfs"), crlf=filtered)

    worktree_release._check_tracked_content(tmp_path)

    assert fake.groups(raw=False) == [["a.txt"], *[[n] for n in filtered], ["z.txt"]]
    assert fake.groups(raw=True) == [filtered]  # filters do not run in the raw pass: the nine share one call
    cost = 40  # seconds a slow filter needs per file: one file fits a minute, two do not
    assert max(len(g) for g in fake.groups(raw=False)) * cost <= 60 < 2 * cost


@pytest.mark.parametrize(
    "sizes,expected",
    [
        ([128 * MIB, 128 * MIB, 1], [2, 1]),
        ([256 * MIB], [1]),
        ([1, 256 * MIB + 1, 1], [1, 1, 1]),
        ([0, 0, 0], [3]),
        ([256 * MIB, 0], [2]),
        ([256 * MIB + 1, 0], [1, 1]),
    ],
)
def test_the_byte_limit_splits_groups_exactly_in_both_passes(tmp_path, fake_git, sizes, expected):
    names = _names(len(sizes))
    fake, _ = fake_git(names, sizes=dict(zip(names, sizes, strict=True)), crlf=names)

    worktree_release._check_tracked_content(tmp_path)

    assert [len(g) for g in fake.groups(raw=False)] == expected
    assert [len(g) for g in fake.groups(raw=True)] == expected


def test_a_name_that_must_be_asked_alone_does_not_shift_the_group_boundaries(tmp_path, fake_git):
    ordinary = _names(1024)
    for special in ("cr\rname.txt", "lf\nname.txt", '"quoted.txt'):
        names = [*ordinary[:500], special, *ordinary[500:]]
        fake, _ = fake_git(names)

        worktree_release._check_tracked_content(tmp_path)

        assert [len(g) for g in fake.groups(raw=False)] == [1024]  # the special name is not in any group
        asked_alone = [c for c in fake.calls if c[0] == "hash-object" and not c[4]]
        assert [c[1] for c in asked_alone] == [[special]]
        assert all(special not in g for g in fake.groups(raw=False))


def test_metadata_is_read_before_and_after_all_groups_never_the_content(tmp_path, fake_git):
    names = _names(5)
    fake, read = fake_git(names, crlf=names)  # both passes run; metadata is read only before and after them

    worktree_release._check_tracked_content(tmp_path)
    assert read == names * 2
    worktree_release._check_tracked_content(tmp_path)  # a second eligibility check measures again
    assert read == names * 4


@pytest.mark.parametrize("error", [FileNotFoundError(2, "gone"), PermissionError(13, "denied")])
def test_a_failed_size_read_refuses_before_any_hashing(tmp_path, fake_git, error):
    names = _names(3)
    fake, _ = fake_git(names, lstat_error=(names[1], error))

    with pytest.raises(worktree_release.Refused, match="could not read the size"):
        worktree_release._check_tracked_content(tmp_path)

    assert not [c for c in fake.calls if c[0] == "hash-object"]  # never a size of 0, never a skipped file


def test_the_attribute_query_sends_every_name_with_a_nul_and_hash_calls_never_send_the_special_ones(tmp_path, fake_git):
    names = ["a.txt", "cr\rname.txt", "lf\nname.txt", "trail\r", '"quoted.txt', " spaced name ", "né.txt"]
    fake, _ = fake_git(names)

    worktree_release._check_tracked_content(tmp_path)

    asked = next(c for c in fake.calls if c[0] == "check-attr")
    assert asked[1] == names and asked[4] is False  # all of them, special names included, in index order, NUL-separated
    assert fake.groups(raw=False) == [["a.txt", " spaced name ", "né.txt"]]
    assert [c[1] for c in fake.calls if c[0] == "hash-object" and not c[4]] == [[n] for n in names[1:5]]


def _break_attr(how):
    def override(fake, index, command, result):
        if command != "check-attr":
            return None
        out = result.stdout.decode()
        if how == "wrong-count":
            result.stdout = out.split("\0", 3)[3].encode()  # the first triple is missing
        elif how == "wrong-path":
            result.stdout = out.replace("f00001.txt", "other.txt", 1).encode()
        elif how == "wrong-attribute":
            result.stdout = out.replace("filter", "text", 1).encode()
        elif how == "missing-final-nul":
            result.stdout = out[:-1].encode()
        elif how == "one-extra-record":  # all the expected records, then one more that is complete and valid
            result.stdout = (out + "extra.txt\0filter\0unspecified\0").encode()
        elif how == "nonzero-with-valid-output":
            result.returncode = 1
        elif how == "undecodable":
            result.stdout = b"\xff\xfe"
        elif how == "timeout":
            raise subprocess.TimeoutExpired("git", 60)
        return result

    return override


@pytest.mark.parametrize(
    "how",
    [
        "wrong-count",
        "wrong-path",
        "wrong-attribute",
        "missing-final-nul",
        "one-extra-record",
        "nonzero-with-valid-output",
        "undecodable",
        "timeout",
    ],
)
def test_a_failed_or_odd_attribute_answer_refuses_and_nothing_is_hashed(tmp_path, fake_git, how):
    fake, _ = fake_git(_names(3), override=_break_attr(how))

    with pytest.raises(worktree_release.Refused):
        worktree_release._check_tracked_content(tmp_path)

    assert not [c for c in fake.calls if c[0] == "hash-object"]  # never "no filters, hash everything"


@pytest.mark.parametrize("edit_at", [0, 1023, 1024, 2048])
def test_a_real_edit_in_any_group_is_found_by_name(tmp_path, fake_git, edit_at):
    names = _names(2049)
    fake, _ = fake_git(names, edited=[names[edit_at]], crlf=names[1000:1010])  # raw matches for the CRLF files only

    with pytest.raises(worktree_release.Refused, match=f"differs from the index: {names[edit_at]}$"):
        worktree_release._check_tracked_content(tmp_path)


def test_clean_crlf_files_in_every_group_are_accepted(tmp_path, fake_git):
    names = _names(2049)
    fake_git(names, crlf=names)  # every converted hash differs, every raw hash matches

    worktree_release._check_tracked_content(tmp_path)  # must not raise


@pytest.mark.parametrize("raw", [False, True], ids=["converted-pass", "raw-pass"])
@pytest.mark.parametrize("how", ["too-few-answers", "too-many-answers", "nonzero-with-answers", "timeout"])
def test_a_later_group_that_fails_refuses_in_each_pass(tmp_path, fake_git, raw, how):
    names = _names(2049)

    def override(fake, index, command, result):
        stdin_hash = command == "hash-object" and fake.calls[-1][4] and ("--no-filters" in fake.calls[-1][2]) == raw
        if not stdin_hash or len(fake.groups(raw)) != 2:  # the second group of that pass
            return None
        if how == "too-few-answers":
            result.stdout = result.stdout[: -len(result.stdout.splitlines()[-1]) - 1]
        elif how == "too-many-answers":
            result.stdout = result.stdout + result.stdout.splitlines()[0] + b"\n"
        elif how == "nonzero-with-answers":
            result.returncode = 1
        else:
            raise subprocess.TimeoutExpired("git", 60)
        return result

    fake_git(names, crlf=names, override=override)

    with pytest.raises(worktree_release.Refused):
        worktree_release._check_tracked_content(tmp_path)


@pytest.mark.parametrize("hook_at", ["converted", "raw"])
@pytest.mark.parametrize("check", ["first", "last"])
def test_ctrl_c_during_the_content_check_keeps_the_checkout_and_lets_go_of_the_lane(
    estate, monkeypatch, hook_at, check
):
    repo, wt, cfg = estate
    _commit_exact(repo, wt, {"crlf.txt": b"one\r\ntwo\r\n"}, "true")  # a CRLF file, so the raw pass runs too
    _finished_lane(repo, wt, "delivered")
    seen, wanted, entered, left, removed = {"converted": 0, "raw": 0}, 1 if check == "first" else 2, [], [], []
    real_run, real_claim = subprocess.run, lane_occupancy.cleanup_claim

    @contextlib.contextmanager
    def claim(store, lane):
        entered.append(lane)
        with real_claim(store, lane) as busy:
            try:
                yield busy
            finally:
                left.append(lane)

    def run_git(cmd, *args, **kwargs):
        if "--stdin-paths" in cmd:  # the n-th hash call of the pass named by hook_at is interrupted
            kind = "raw" if "--no-filters" in cmd else "converted"
            seen[kind] += 1
            if kind == hook_at and seen[kind] == wanted:
                raise KeyboardInterrupt
        if "worktree" in cmd and "remove" in cmd:
            removed.append(cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(worktree_release.subprocess, "run", run_git)
    monkeypatch.setattr(lane_occupancy, "cleanup_claim", claim)

    with pytest.raises(KeyboardInterrupt):
        run(cfg, wt)

    assert wt.exists() and (wt / "crlf.txt").read_bytes() == b"one\r\ntwo\r\n" and not removed
    assert entered == left == ([] if check == "first" else ["one"])  # the final check holds the claim; it was let go of
    assert lane_occupancy.peek(Store(repo), "one") is None


def test_a_failed_attribute_query_keeps_the_checkout_in_targeted_and_report_mode(estate, monkeypatch):
    repo, wt, cfg = estate
    real_run = subprocess.run

    def run_git(cmd, *args, **kwargs):
        if "check-attr" in cmd:
            return subprocess.CompletedProcess(cmd, 1, b"", b"")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(worktree_release.subprocess, "run", run_git)

    code, text = run(cfg, wt)
    assert code == 1 and "KEPT" in text and "check-attr" in text and wt.exists(), text
    code, text = run(cfg, None)
    assert f"KEPT {wt}" in text and "check-attr" in text and wt.exists(), text



@pytest.mark.parametrize("change", ["size", "mtime", "missing", "unreadable", "unchanged"])
@pytest.mark.parametrize(
    "changed_name",
    ["ordinary.txt", '"quoted.txt', "line\nend.txt", "line\rend.txt"],
    ids=["ordinary", "leading-quote", "newline", "carriage-return"],
)
def test_metadata_recheck_after_the_last_hash_group(tmp_path, fake_git, change, changed_name):
    names = [changed_name, *_names(1025)]
    checked = []

    def recheck(name, snapshot, fake):
        assert len(fake.groups(raw=False)) == 2
        assert len(fake.groups(raw=True)) == 2
        checked.append(name)
        if name == names[0]:
            if change == "size":
                snapshot.st_size += 1
            elif change == "mtime":
                snapshot.st_mtime_ns += 1
            elif change == "missing":
                raise FileNotFoundError("gone during hashing")
            elif change == "unreadable":
                raise PermissionError("unreadable during hashing")
        return snapshot

    fake_git(names, crlf=names, recheck=recheck)
    if change == "unchanged":
        worktree_release._check_tracked_content(tmp_path)
        assert checked == names
    else:
        reason = "changed during the content check" if change in {"size", "mtime"} else "could not re-check"
        with pytest.raises(worktree_release.Refused, match=reason):
            worktree_release._check_tracked_content(tmp_path)


@pytest.mark.parametrize("change", ["size", "mtime", "missing", "unchanged"])
def test_real_git_metadata_change_after_hashing_keeps_checkout(estate, monkeypatch, change):
    _, wt, cfg = estate
    source = wt / "source.txt"
    before = source.lstat()
    real_git = worktree_release._git
    changed = False

    def during_hash(target, *args, **kwargs):
        nonlocal changed
        result = real_git(target, *args, **kwargs)
        if target == wt and args[0] == "hash-object" and not changed:
            changed = True
            if change == "size":
                source.write_bytes(b"changed size after hashing\n")
            elif change == "mtime":
                os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
                assert source.lstat().st_size == before.st_size
            elif change == "missing":
                source.unlink()
        return result

    monkeypatch.setattr(worktree_release, "_git", during_hash)
    code, message = run(cfg, wt)
    assert changed
    if change == "unchanged":
        assert code == 0, message
        assert not wt.exists()
    else:
        assert code != 0, message
        assert wt.exists()
        assert ("could not re-check" if change == "missing" else "changed during the content check") in message


@pytest.mark.parametrize("name", ["line\nKEPT forged.txt", "line\rKEPT forged.txt", "escape\x1b[31m.txt"])
@pytest.mark.parametrize("failure", ["changed", "missing", "content"])
def test_content_refusal_escapes_name_in_kept_line(tmp_path, fake_git, monkeypatch, name, failure):
    def recheck(checked, snapshot, fake):
        if failure == "missing":
            raise FileNotFoundError("removed after hashing")
        snapshot.st_size += 1
        return snapshot

    fake_git([name], edited=[name] if failure == "content" else [], recheck=recheck)
    cfg = types.SimpleNamespace(repo=tmp_path)
    monkeypatch.setattr(worktree_release, "_identities", lambda *args: {})
    monkeypatch.setattr(worktree_release, "_unchanged", lambda *args: None)
    monkeypatch.setattr(worktree_release, "_registered", lambda *args: [tmp_path])
    monkeypatch.setattr(worktree_release, "_fresh_default", lambda *args: "head")
    monkeypatch.setattr(janitor, "_same_worktree", lambda a, b: a == b)

    def check(cfg, target, default):
        worktree_release._check_tracked_content(target)
        pytest.fail("the changed tracked file must keep the checkout")

    monkeypatch.setattr(worktree_release, "_check_worktree", check)
    code, message = run(cfg, tmp_path)
    escaped = name.replace("\n", "\\x0a").replace("\r", "\\x0d").replace("\x1b", "\\x1b")
    reason = {
        "changed": "tracked file changed during the content check",
        "missing": "could not re-check a tracked file (FileNotFoundError)",
        "content": "tracked file content differs from the index",
    }[failure]
    assert code == 1
    assert message.splitlines() == [f"KEPT {tmp_path}: {reason}: {escaped}"]
    assert "\x1b" not in message


@pytest.mark.parametrize("name", ["line\nKEPT forged.txt", "line\rKEPT forged.txt"], ids=["LF", "CR"])
@pytest.mark.parametrize("failure", ["changed", "missing", "content"])
def test_real_git_content_refusal_keeps_one_escaped_line(estate, monkeypatch, name, failure):
    repo, wt, cfg = estate
    source = wt / name
    try:
        source.write_bytes(b"original\n")
    except OSError as exc:
        if exc.errno == 22 or getattr(exc, "winerror", None) == 123:
            pytest.skip(f"filesystem does not allow this tracked filename: {type(exc).__name__} ({exc.errno})")
        raise
    git(wt, "add", "--", name)
    git(wt, "commit", "-qm", "tracked control name")
    git(repo, "merge", "--ff-only", "finished")
    git(repo, "push", "origin", "main")
    real_git = worktree_release._git
    changed = False

    def during_content(target, *args, **kwargs):
        nonlocal changed
        result = real_git(target, *args, **kwargs)
        at_listing = args[0] == "ls-files" and "--stage" in args
        at_file = args[0] == "hash-object" and args[-1] == name
        boundary = at_listing if failure == "content" else at_file
        if target == wt and boundary and not changed:
            changed = True
            if failure == "missing":
                source.unlink()
            else:
                source.write_bytes(b"changed tracked contents after the check started\n")
        return result

    monkeypatch.setattr(worktree_release, "_git", during_content)
    code, message = run(cfg, wt)
    escaped = name.replace("\n", "\\x0a").replace("\r", "\\x0d")
    assert changed and code == 1 and wt.is_dir()
    assert len(message.splitlines()) == 1 and message.startswith(f"KEPT {wt}:")
    assert message.endswith(": " + escaped)
    assert (
        "content differs" if failure == "content" else "re-check" if failure == "missing" else "changed during"
    ) in message


@pytest.fixture
def report_cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(worktree_release, "_identities", lambda *args: {})
    monkeypatch.setattr(worktree_release, "_unchanged", lambda *args: None)
    monkeypatch.setattr(worktree_release, "_registered", lambda *args: [tmp_path])
    monkeypatch.setattr(worktree_release, "_fresh_default", lambda *args: "head")
    monkeypatch.setattr(janitor, "_same_worktree", lambda a, b: a == b)
    return types.SimpleNamespace(repo=tmp_path)


@pytest.mark.parametrize("name", ["line\nKEPT forged", "line\rKEPT forged", "escape\x1b[31m"])
@pytest.mark.parametrize("refusal", ["link", "mode", "size"])
def test_report_boundary_escapes_older_refusals(tmp_path, fake_git, monkeypatch, report_cfg, name, refusal):
    def mode(fake, call, command, result):
        if command == "ls-files":
            old, new = (b"100644", b"120000") if isinstance(result.stdout, bytes) else ("100644", "120000")
            result.stdout = result.stdout.replace(old, new)

    fake_git(
        [name],
        override=mode if refusal == "mode" else None,
        lstat_error=(name, PermissionError("cannot read metadata")) if refusal == "size" else None,
    )
    if refusal == "link":
        entry = types.SimpleNamespace(
            name=name,
            lstat=lambda: types.SimpleNamespace(st_mode=0o120777),
            relative_to=lambda root: Path(name),
        )
        real_iterdir = Path.iterdir
        monkeypatch.setattr(Path, "iterdir", lambda path: iter([entry]) if path == tmp_path else real_iterdir(path))
        monkeypatch.setattr(worktree_release, "_check_delete_access", lambda *args, **kwargs: None)

    def check(cfg, target, default):
        if refusal == "link":
            worktree_release._tree_size(target)
        else:
            worktree_release._check_tracked_content(target)
        pytest.fail("the damaged checkout must be kept")

    monkeypatch.setattr(worktree_release, "_check_worktree", check)
    code, message = run(report_cfg, tmp_path)
    reason = {
        "link": "link inside checkout",
        "mode": "tracked entry is not a plain file",
        "size": "could not read the size of a tracked file (PermissionError)",
    }[refusal]
    escaped = name.replace("\n", "\\x0a").replace("\r", "\\x0d").replace("\x1b", "\\x1b")
    assert code == 1
    assert message.splitlines() == [f"KEPT {tmp_path}: {reason}: {escaped}"]
    assert "\x1b" not in message


@pytest.mark.parametrize("route", ["kept", "failed"])
@pytest.mark.parametrize("name", ["line\nKEPT forged", "line\rKEPT forged", "escape\x1b[31m", r"already\x0a"])
def test_report_boundary_escapes_path_and_reason_once(tmp_path, monkeypatch, report_cfg, route, name):
    path = (tmp_path / name).absolute()
    reason = f"cannot inspect {path}"

    def refuse(*args):
        raise worktree_release.Refused(reason)

    monkeypatch.setattr(worktree_release, "_identities" if route == "failed" else "_check_worktree", refuse)
    code, message = run(report_cfg, path)
    escaped_path = str(path).replace("\n", "\\x0a").replace("\r", "\\x0d").replace("\x1b", "\\x1b")
    escaped_reason = f"cannot inspect {escaped_path}"
    expected = (
        f"FAILED: {escaped_reason}; nothing released" if route == "failed" else f"KEPT {escaped_path}: {escaped_reason}"
    )
    assert code == 1
    assert message.splitlines() == [expected]
    assert "\x1b" not in message


@pytest.mark.parametrize("name", ["line\nKEPT forged", "line\rKEPT forged"], ids=["LF", "CR"])
def test_real_git_symlink_refusal_is_one_kept_line(estate, name):
    repo, wt, cfg = estate
    link = wt / name
    try:
        link.symlink_to("source.txt")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(
            f"platform cannot create a symlink with this filename: {type(exc).__name__} ({getattr(exc, 'errno', None)})"
        )
    try:
        git(wt, "add", "--", name)
        git(wt, "commit", "-qm", "tracked symlink control name")
        git(repo, "merge", "--ff-only", "finished")
        git(repo, "push", "origin", "main")
        code, message = run(cfg, wt)
        escaped = name.replace("\n", "\\x0a").replace("\r", "\\x0d")
        assert code == 1 and wt.is_dir() and link.is_symlink()
        assert message.splitlines() == [f"KEPT {wt}: link inside checkout: {escaped}"]
    finally:
        link.unlink()


@pytest.mark.parametrize("branch", ["would", "removed"])
@pytest.mark.parametrize("name", ["line\nREMOVED forged", "line\rREMOVED forged", "escape\x1b[31m", r"already\x0a"])
def test_success_report_lines_escape_checkout_path(tmp_path, monkeypatch, report_cfg, branch, name):
    path = (tmp_path / name).absolute()
    monkeypatch.setattr(worktree_release, "_registered", lambda *args: [tmp_path, path])
    monkeypatch.setattr(worktree_release, "_free_lanes", lambda *args: [])
    monkeypatch.setattr(worktree_release, "_activity", lambda *args: None)
    removed = []
    monkeypatch.setattr(worktree_release, "_read_git", lambda *args: removed.append(args))

    def check(cfg, target, default):
        if target == tmp_path:
            raise worktree_release.Refused("main checkout")
        return 17, "head"

    monkeypatch.setattr(worktree_release, "_check_worktree", check)
    code, message = run(report_cfg, None if branch == "would" else path)
    escaped = str(path).replace("\n", "\\x0a").replace("\r", "\\x0d").replace("\x1b", "\\x1b")
    assert code == 0
    if branch == "would":
        assert message.splitlines() == [f"KEPT {tmp_path}: main checkout", f"WOULD RELEASE {escaped}: 17 bytes"]
        assert removed == []
    else:
        assert message.splitlines() == [f"REMOVED {escaped}: branch and commits kept"]
        assert removed == [(tmp_path, "worktree", "remove", "--", str(path))]
    assert "\x1b" not in message


@pytest.mark.parametrize("branch", ["would", "removed"])
@pytest.mark.parametrize(
    "name", ["done\nREMOVED forged", "done\rREMOVED forged", "done\x1b[31m"], ids=["LF", "CR", "ESC"]
)
def test_real_git_success_report_escapes_checkout_path(estate, branch, name):
    repo, wt, cfg = estate
    destination = cfg.scratch_root / name
    try:
        destination.mkdir()
    except OSError as exc:
        if exc.errno == 22 or getattr(exc, "winerror", None) == 123:
            pytest.skip(f"filesystem does not allow this checkout path: {type(exc).__name__} ({exc.errno})")
        raise
    destination.rmdir()
    git(repo, "worktree", "move", str(wt), str(destination))
    code, message = run(cfg, None if branch == "would" else destination)
    escaped = str(destination).replace("\n", "\\x0a").replace("\r", "\\x0d").replace("\x1b", "\\x1b")
    if "\r" in name:
        reported = escaped.replace("\\x0d", "\\x0a") if branch == "would" else escaped
        kept = f"KEPT {reported}: path is not a worktree registered to this repository"
        expected = (
            [f"KEPT {repo}: the main/current repository is never released", kept] if branch == "would" else [kept]
        )
        assert code == (0 if branch == "would" else 1)
        assert message.splitlines() == expected and destination.is_dir()
        return
    assert code == 0
    if branch == "would":
        lines = message.splitlines()
        assert len(lines) == 2
        assert lines[0] == f"KEPT {repo}: the main/current repository is never released"
        assert lines[1].startswith(f"WOULD RELEASE {escaped}: ") and lines[1].endswith(" bytes")
        assert destination.is_dir()
    else:
        assert message.splitlines() == [f"REMOVED {escaped}: branch and commits kept"]
        assert not destination.exists()
    assert "\x1b" not in message


@contextlib.contextmanager
def _no_use_check():
    yield


class _NoGuard:
    """The activity check (#858) reads a real config; this test uses a stand-in one and tests the report lines. The
    check has its own tests (test_janitor_active_lanes.py)."""

    def __init__(self, cfg, targets, **kwargs):
        pass

    def reread(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None

    final_window = staticmethod(_no_use_check)


def test_walk_every_report_line_kind_through_one_helper(tmp_path, monkeypatch):
    from agenttalk import store as store_mod

    name = "name\nline\r\x1b[31m"
    path = tmp_path / name
    cfg = types.SimpleNamespace(repo=path, tmp_root=path / "tmp", scratch_root=path / "scratch",
                                invalid_tmp_families=False, repo_dir_families=["*"], repo_file_families=[])
    outputs = set()
    real_line = getattr(store_mod, "report_line", str)

    def line(value):
        result = real_line(value)
        outputs.add(result)
        return result

    monkeypatch.setattr(store_mod, "report_line", line, raising=False)

    def checked(text, *, clear=True):
        assert text and "\r" not in text and "\x1b" not in text
        assert set(text.splitlines()) <= outputs, "every output line must pass through the shared helper"
        if clear:
            outputs.clear()

    candidates = [janitor.Candidate(path / str(i), 0, "repo-dir") for i in range(16)]
    report = janitor.JanitorReport(candidates, [], [path], [path], [(path, name)])
    checked(janitor.format_report(report, cfg, apply=False))
    with monkeypatch.context() as patch:
        patch.setattr(janitor, "_ancestor_change_reason", lambda *args: name)
        checked(janitor.apply(cfg, report))
    with monkeypatch.context() as patch:
        patch.setattr(janitor, "_ancestor_change_reason", lambda *args: None)
        patch.setattr(janitor, "_path_change_reason", lambda *args: name)
        patch.setattr(janitor, "_run_git", lambda *args: None)
        patch.setattr(janitor, "_strict_listing", lambda *args: ([], ""))
        checked(janitor.apply(cfg, report))

    # Exercise successful removal summaries and the separate prune-refusal line.
    with monkeypatch.context() as patch:
        empty = janitor.JanitorReport([], [], [], [], [])
        answers = iter([None, name])
        patch.setattr(janitor, "_ancestor_change_reason", lambda *args: next(answers))
        checked(janitor.apply(cfg, empty))
    with monkeypatch.context() as patch:
        clean = janitor.JanitorReport([candidates[0]], [], [], [], [])
        patch.setattr(janitor, "_ancestor_change_reason", lambda *args: None)
        patch.setattr(janitor, "_path_change_reason", lambda *args: None)
        patch.setattr(janitor, "remove_plainly", lambda *args: ("removed", None))
        patch.setattr(janitor, "_run_git", lambda *args: None)
        patch.setattr(janitor, "_strict_listing", lambda *args: ([], ""))
        checked(janitor.apply(cfg, clean))

    # The WIP/refused path is a separate source of user-controlled report text.
    with monkeypatch.context() as patch:
        cfg.repo = tmp_path
        cfg.default_branches = ["main"]
        report.candidates = [candidates[0]]
        report.registered_worktrees = [path]
        patch.setattr(worktree_release, "RemovalGuard", _NoGuard)  # a stand-in config: see _NoGuard
        patch.setattr(Path, "exists", lambda *args: True)
        patch.setattr(janitor, "_ancestor_change_reason", lambda *args: None)
        patch.setattr(janitor, "_path_change_reason", lambda *args: None)
        patch.setattr(janitor, "_contains_worktree", lambda *args: True)
        patch.setattr(janitor, "_same_worktree", lambda a, b: a == b)
        patch.setattr(janitor, "ignored_worktree_keep_reason", lambda *args: None)
        patch.setattr(janitor, "worktree_branch", lambda *args: "feature")
        patch.setattr(janitor, "is_dirty_worktree", lambda *args: True)

        def index_read(argv, **kwargs):
            if "--show-toplevel" in argv:
                return subprocess.CompletedProcess(argv, 0, os.fsencode(argv[2]) + b"\n", b"")
            rest, protected = read_after_root(argv)
            assert protected, argv  # the index listing ignores replace refs (#887)
            assert rest in [["ls-files", "--cached", option, "-z", "--full-name"] for option in ("-v", "--stage")]
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        patch.setattr(janitor.subprocess, "run", index_read)
        patch.setattr(janitor, "wip_commit_dirty_worktree", lambda *args, **kwargs: janitor.WipCommitResult(name, True))
        patch.setattr(janitor, "_run_git", lambda *args: None)
        patch.setattr(janitor, "_strict_listing", lambda *args: ([], ""))
        # A candidate equal to its worktree reaches the WIP decision.
        report.candidates = [janitor.Candidate(path, 0, "repo-dir")]
        patch.setattr(janitor, "_contains_worktree", lambda a, b: a == b)
        # A keep reason and a refused WIP message are separate line kinds.
        patch.setattr(janitor, "ignored_worktree_keep_reason", lambda *args: name)
        checked(janitor.apply(cfg, report))
        patch.setattr(janitor, "ignored_worktree_keep_reason", lambda *args: None)
        wip_calls = []

        def wip(worktree, **kwargs):
            wip_calls.append(worktree)
            return janitor.WipCommitResult(f"  REFUSED WIP: {name}", True)

        patch.setattr(janitor, "wip_commit_dirty_worktree", wip)
        checked(janitor.apply(cfg, report))
        assert wip_calls == [path]

    for kind in ("WOULD RELEASE", "REMOVED", "KEPT", "FAILED"):
        with monkeypatch.context() as patch:
            cfg.repo = tmp_path
            patch.setattr(worktree_release, "_identities", lambda *args: {})
            patch.setattr(worktree_release, "_unchanged", lambda *args: None)
            patch.setattr(worktree_release, "_registered", lambda *args: [path])
            patch.setattr(worktree_release, "_fresh_default", lambda *args: "head")
            patch.setattr(worktree_release, "_free_lanes", lambda *args: [])
            patch.setattr(worktree_release, "_activity", lambda *args: None)
            patch.setattr(worktree_release, "_read_git", lambda *args: None)
            patch.setattr(janitor, "_same_worktree", lambda *args: True)

            def check(*args, kind=kind):
                if kind in {"KEPT", "FAILED"}:
                    raise worktree_release.Refused(name)
                return 17, "head"

            patch.setattr(worktree_release, "_identities" if kind == "FAILED" else "_check_worktree", check)
            code, text = run(cfg, None if kind == "WOULD RELEASE" else path)
            assert code == (1 if kind in {"KEPT", "FAILED"} else 0)
            assert len(text.splitlines()) == 1 and text.startswith(kind)
            checked(text)

    fence_report = tmp_path / "fence-report.txt"
    monkeypatch.setenv(store_mod.STORE_FENCE_REPORT_ENV, str(fence_report))
    for why in ("outside", "unreadable", "linked", "unplaced"):
        with pytest.raises(store_mod.StoreFenceError) as exc:
            store_mod._refuse(path, path / "reached", tmp_path / "allowed", why=why)
        checked(str(exc.value), clear=False)
        # The file and exception are distinct outputs from the same refusal.
        data = fence_report.read_text()
        assert len(data.splitlines()) == 1 and "\r" not in data and "\x1b" not in data
        checked(data)
        fence_report.unlink()


# ----------------------------------------- #723 follow-up: a hash call that FAILS but prints a valid-looking answer
#
# Only "exit 0 and no answer" was tested before. A hash call that exits non-zero while its output has the right number
# of 40-hex lines must still keep the checkout: the answer of a failed call is never trusted.


def _exits_nonzero_with_its_answer(*, raw, from_stdin):
    """A _FakeGit override: the matching hash-object call exits 1, its output left as a complete, valid answer."""

    def override(fake, number, command, result):
        if command != "hash-object":
            return None
        _, _asked, flags, _timeout, stdin = fake.calls[-1]
        if ("--no-filters" in flags) == raw and stdin == from_stdin:
            result.returncode = 1
        return None

    return override


@pytest.mark.parametrize(
    "case,names,kwargs,raw,from_stdin",
    [
        pytest.param("converted group", ["a.txt", "b.txt"], {}, False, True, id="converted-group"),
        pytest.param("raw group", ["a.txt", "b.txt"], {"crlf": ["a.txt", "b.txt"]}, True, True, id="raw-group"),
        pytest.param("converted one-file", ['"quoted.txt', "a.txt"], {}, False, False, id="converted-one-file"),
        pytest.param(
            "raw one-file", ['"quoted.txt', "a.txt"], {"crlf": ['"quoted.txt']}, True, False, id="raw-one-file"
        ),
    ],
)
def test_a_hash_call_that_exits_non_zero_with_a_valid_looking_answer_refuses(
    tmp_path, fake_git, case, names, kwargs, raw, from_stdin
):
    fake, _ = fake_git(names, override=_exits_nonzero_with_its_answer(raw=raw, from_stdin=from_stdin), **kwargs)

    with pytest.raises(worktree_release.Refused, match=r"exit 1"):
        worktree_release._check_tracked_content(tmp_path)

    failed = [
        c for c in fake.calls if c[0] == "hash-object" and ("--no-filters" in c[2]) == raw and c[4] == from_stdin
    ]
    assert failed, f"the {case} call was never made, so this test did not reach the check it is about"


@pytest.mark.parametrize("mode", ["targeted", "report"])
def test_a_failed_hash_call_with_a_valid_looking_answer_keeps_the_checkout(estate, monkeypatch, mode):
    repo, wt, cfg = estate
    real_run = subprocess.run

    def run_git(cmd, *args, **kwargs):
        done = real_run(cmd, *args, **kwargs)
        if "hash-object" in cmd and "--stdin-paths" in cmd:  # the real, correct answer, but the call exits non-zero
            return subprocess.CompletedProcess(cmd, 1, done.stdout, done.stderr)
        return done

    monkeypatch.setattr(worktree_release.subprocess, "run", run_git)

    code, text = run(cfg, wt if mode == "targeted" else None)

    assert wt.exists() and "KEPT" in text and "git hash-object failed" in text, text
    if mode == "targeted":
        assert code == 1


@pytest.mark.parametrize("value", [" ", "\t"])
def test_status_shows_an_acknowledged_row_that_still_blocks_a_release_and_its_advice_clears_it(
    estate, capsys, value
):
    """A retired lane whose saved worktree_path is non-absolute as stored (spaces only included) is not cleared by the
    acknowledgement, so the release refuses every target, and `lane status` must show that row with the same advice
    (text and JSON) instead of "active lanes: none". Both say how to clear that exact row (replace the path, or empty
    it), not "use a new lane id". Following the advice lets an unrelated release go through."""
    from agenttalk import cli, lanes

    from test_lanes import _lane

    repo, wt, cfg = estate
    store = Store(repo)
    config = json.loads(store.config_path.read_text())
    config["agents"] = ["lead", "dev"]
    store.config_path.write_text(json.dumps(config))
    row = _lane(
        lane_id="retired",
        status=lanes.STATUS_ABANDONED,
        worktree_state=lanes.STATUS_CLEANUP_ACKNOWLEDGED,
        worktree_path=value,
        worktree_toplevel_canonical=str(repo / "other"),
    )
    lanes.save_lanes(store, {"schema_version": 1, "lanes": {"retired": row}})
    before = lanes.lanes_path(store).read_bytes()
    advice = "replace worktree_path in lanes.json lane 'retired' with the checkout's real absolute folder"

    code, text = run(cfg, wt)  # an unrelated target is refused by the retired row
    assert code != 0 and wt.exists()
    assert advice in text and 'empty text ("")' in text and "use a new lane id" not in text, text

    capsys.readouterr()
    assert cli.main(["--root", str(repo), "lane", "status"]) == 0
    shown = capsys.readouterr().out
    assert "damaged checkout:" in shown and advice in shown and 'empty text ("")' in shown, shown
    assert "use a new lane id" not in shown
    assert cli.main(["--root", str(repo), "lane", "status", "--json"]) == 0
    (item,) = [r for r in json.loads(capsys.readouterr().out) if r.get("lane_id") == "retired"]
    assert advice in item["checkout_path_error"] and 'empty text ("")' in item["checkout_path_error"]
    assert lanes.lanes_path(store).read_bytes() == before  # status only reads

    data = lanes.load_lanes(store)  # the advice, followed: empty the field
    data["lanes"]["retired"]["worktree_path"] = ""
    lanes.save_lanes(store, data)
    capsys.readouterr()
    assert cli.main(["--root", str(repo), "lane", "status"]) == 0
    assert capsys.readouterr().out.strip() == "active lanes: none"
    code, text = run(cfg, wt)
    assert code == 0 and "REMOVED" in text, text


# ---------------------------------------------------------------------------------------------------------------------
# #853: a recorded path that cannot be looked at is not "a different path". The activity check named the checkout with a
# tolerant `Path.resolve()`, which on Windows hands back a partial answer (still naming the link) when following a
# junction is denied or shared, so a record that names the checkout through that junction was read as unrelated and the
# checkout was removed. The paths that name activity are now resolved strictly; one that cannot be placed keeps the
# checkout, and says which record could not be checked.

# #849 condition 5: the #853 checks below also run with a delivered lane in the store whose cleanup stopped at a saved
# leftover (Git said it removed the checkout, but its folder is still there). That row must change none of their
# answers, and the leftover folder must still be there, untouched, after each of them.
_LEFTOVER_LANE = "left849"
_SAVED_LEFTOVER: dict = {}


def _write_lanes(state, rows):
    """lanes.json with `rows`, plus the saved-leftover row while the `saved_leftover` fixture holds one."""
    (state / "lanes.json").write_text(json.dumps({"lanes": {**rows, **_SAVED_LEFTOVER}}))


def put_saved_leftover(repo, folder=None):
    """A delivered lane whose cleanup stopped at a saved leftover: its folder, with a file, and its row (#849)."""
    folder = folder or repo / ".worktrees" / _LEFTOVER_LANE
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "kept.txt").write_text("left behind")
    row = {
        "lane_id": _LEFTOVER_LANE,
        "status": "delivered",
        "publish_pending": False,
        "cleanup_pending": True,
        "worktree_state": "cleanup_failed",
        "worktree_path": str(folder),
        "worktree_cleanup_error": f"Git reported the checkout removed, but its folder is still there: {folder}",
    }
    state = repo / ".agenttalk" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "lanes.json").write_text(json.dumps({"lanes": {_LEFTOVER_LANE: row}}))
    return folder, row


@pytest.fixture(params=["no-leftover", "saved-leftover"])
def saved_leftover(request, estate, monkeypatch):
    repo, _wt, cfg = estate
    if request.param == "no-leftover":
        yield None
        return
    folder, _SAVED_LEFTOVER[_LEFTOVER_LANE] = put_saved_leftover(repo)
    try:
        yield folder
    finally:
        _SAVED_LEFTOVER.clear()
    monkeypatch.undo()  # the test's own stand-ins (a resolver that cannot follow a link) end here
    assert (folder / "kept.txt").read_text() == "left behind", "the saved leftover was touched"


def test_the_release_report_keeps_and_names_a_saved_leftover_lane(estate):
    """#849: the report lists the folder Git no longer lists, as kept, with the lane that keeps it."""
    repo, wt, cfg = estate
    folder, _row = put_saved_leftover(repo)
    code, text = run(cfg, None)
    line = next((line for line in text.splitlines() if str(folder) in line), text)
    assert line.startswith(f"KEPT {folder}: ") and f"lanes.json lane {_LEFTOVER_LANE}" in line, text
    assert (folder / "kept.txt").read_text() == "left behind"
    assert f"WOULD RELEASE {wt}" in text, text  # the other checkout is still offered


def test_a_release_of_the_saved_leftover_keeps_it_and_names_its_lane(estate):
    repo, wt, cfg = estate
    folder, _row = put_saved_leftover(repo)
    code, text = run(cfg, folder)
    assert code == 1 and text.startswith(f"KEPT {folder}: ") and f"lanes.json lane {_LEFTOVER_LANE}" in text, text
    assert (folder / "kept.txt").read_text() == "left behind"


def test_the_release_report_names_a_held_checkout_that_was_removed_from_gits_list_by_hand(estate):
    """#849: a lane whose delivery is still to be published holds its checkout. Somebody removed that checkout from
    Git's list by hand, and its folder stayed. The report still lists the folder, as kept, with the lane."""
    repo, wt, cfg = estate
    folder = repo / ".worktrees" / "held"
    git(repo, "worktree", "add", "-q", "-b", "lane/held", str(folder))
    (folder / "only-copy.txt").write_text("only copy")
    shutil.rmtree(repo / ".git" / "worktrees" / "held")  # by hand: Git no longer lists it; the folder stays
    _write_record(repo, "pending-lane", folder)

    code, text = run(cfg, None)

    line = next((line for line in text.splitlines() if str(folder) in line), text)
    assert line.startswith(f"KEPT {folder}: ") and "lanes.json lane one" in line, text
    assert (folder / "only-copy.txt").read_text() == "only copy"


_RECORD_KINDS = [
    "active-lane",
    "pending-lane",
    "retained-lane",
    "supervisor-state",
    "store-supervisor",
    "launch-request",
]


def _write_record(repo, kind, path):
    """A record of `kind` that names `path`, in the place the release check reads it from."""
    store = repo / ".agenttalk"
    state = store / "state"
    state.mkdir(exist_ok=True)
    text = str(path)
    if kind == "active-lane":
        row = {"status": "active", "worktree_path": text}
        _write_lanes(state, {"one": row})
    elif kind == "pending-lane":
        row = {"status": "delivered", "publish_pending": {"x": 1}, "worktree_path": text}
        _write_lanes(state, {"one": row})
    elif kind == "retained-lane":
        row = {"status": "abandoned", "occupancy_worktrees": [text]}
        _write_lanes(state, {"one": row})
    elif kind == "supervisor-state":
        (state / "supervisor-state.json").write_text(json.dumps({"agents": {"seat": {"cwd": text}}}))
    elif kind == "store-supervisor":
        (store / "supervisor.json").write_text(json.dumps({"agents": {"seat": {"launch_cwd": text}}}))
    elif kind == "launch-request":
        (state / "launch-requests").mkdir(exist_ok=True)
        (state / "launch-requests" / "r.json").write_text(json.dumps({"state": "pending", "cwd": text}))
    else:
        raise AssertionError(kind)


def _resolver_cannot_follow(monkeypatch, alias, error, *, armed=lambda: True):
    """Make resolving `alias` fail the way Windows does: a plain call hands back the unresolved path, a strict one
    raises `error`. Everything else resolves as usual. Returns what each call asked for: True for strict, False for
    plain."""
    real = os.path.realpath
    wanted = os.path.normcase(os.path.normpath(os.fspath(alias)))
    asked: list[bool] = []

    def realpath(path, *args, strict=False, **kwargs):
        if armed() and os.path.normcase(os.path.normpath(os.fspath(path))) == wanted:
            asked.append(bool(strict))
            if strict:
                raise error
            return os.fspath(path)
        return real(path, *args, strict=strict, **kwargs)

    monkeypatch.setattr(os.path, "realpath", realpath)
    return asked


@pytest.fixture
def alias_to_the_checkout(estate):
    """A real junction (a symbolic link where there are none) that leads to the checkout, outside the folders
    the release looks at."""
    repo, wt, _cfg = estate
    alias = repo.parent / "alias-to-the-checkout"
    directory_link(alias, wt)
    yield alias
    with contextlib.suppress(OSError):
        alias.rmdir() if os.name == "nt" else alias.unlink()


_DENIED = [PermissionError(13, "access denied", None, 5), OSError(32, "sharing violation"), OSError(5, "I/O error")]


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("error", _DENIED, ids=["winerror-5", "winerror-32", "other-os-error"])
@pytest.mark.parametrize("kind", _RECORD_KINDS)
def test_a_recorded_path_that_cannot_be_followed_keeps_the_checkout(
    estate, alias_to_the_checkout, monkeypatch, kind, error
):
    repo, wt, cfg = estate
    alias = alias_to_the_checkout
    _write_record(repo, kind, alias)
    asked = _resolver_cannot_follow(monkeypatch, alias, error)
    before = git(repo, "rev-parse", "refs/heads/finished")

    code, text = run(cfg, wt)

    assert True in asked, "the recorded path was never looked up strictly"
    assert code != 0 and "KEPT" in text, text
    assert wt.is_dir() and (wt / "source.txt").exists()
    assert git(repo, "rev-parse", "refs/heads/finished") == before
    assert "could not establish where activity path" in text and "the checkout was kept" in text, text


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("kind", _RECORD_KINDS)
def test_the_report_does_not_offer_a_checkout_when_a_recorded_path_cannot_be_followed(
    estate, alias_to_the_checkout, monkeypatch, kind
):
    repo, wt, cfg = estate
    alias = alias_to_the_checkout
    _write_record(repo, kind, alias)
    asked = _resolver_cannot_follow(monkeypatch, alias, PermissionError(13, "access denied", None, 5))

    code, text = run_report(cfg)

    assert True in asked
    assert "WOULD RELEASE" not in text and f"KEPT {wt}" in text, text
    assert wt.is_dir()


def run_report(cfg):
    from agenttalk.worktree_release import release

    return release(cfg, None)


@pytest.mark.usefixtures("saved_leftover")
def test_the_activity_check_names_the_reason_and_the_record(estate, alias_to_the_checkout, monkeypatch):
    repo, wt, cfg = estate
    alias = alias_to_the_checkout
    _write_record(repo, "active-lane", alias)
    _resolver_cannot_follow(monkeypatch, alias, PermissionError(13, "access denied", None, 5))

    _code, text = run(cfg, wt)

    assert "lanes.json lane one: could not establish where activity path worktree_path leads" in text, text


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("kind", [k for k in _RECORD_KINDS if k != "retained-lane"])
def test_a_junction_to_the_checkout_still_names_it(estate, kind):
    """The control without a fault: the alias resolves into the checkout, so the record names it. (A retired lane that
    retains the checkout does not block: it is named, its occupancy token is claimed, and the removal goes on.)"""
    repo, wt, cfg = estate
    alias = repo.parent / "alias-to-the-checkout"
    directory_link(alias, wt)
    _write_record(repo, kind, alias)
    try:
        code, text = run(cfg, wt)
        assert code != 0 and "KEPT" in text, text
        assert wt.is_dir()
    finally:
        alias.rmdir() if os.name == "nt" else alias.unlink()


@pytest.mark.usefixtures("saved_leftover")
def test_an_unrelated_existing_path_does_not_block_release(estate):
    repo, wt, cfg = estate
    other = repo.parent / "somewhere-else"
    other.mkdir()
    _write_record(repo, "active-lane", other)
    code, text = run(cfg, wt)
    assert code == 0 and "REMOVED" in text, text


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("parts", [1, 2, 3])
@pytest.mark.parametrize("kind", ["active-lane", "supervisor-state", "retained-lane"])
def test_a_path_that_is_provably_absent_and_unrelated_does_not_block_release(estate, kind, parts):
    """One, two or three missing parts: an old record of a folder that is long gone must not hold the checkout."""
    repo, wt, cfg = estate
    gone = repo.parent / "long-gone"
    for number in range(1, parts):
        gone = gone / f"deeper{number}"
    _write_record(repo, kind, gone)
    assert not os.path.lexists(repo.parent / "long-gone")
    code, text = run(cfg, wt)
    assert code == 0 and "REMOVED" in text, text


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("parts", [1, 2, 3])
def test_a_missing_path_inside_the_checkout_still_names_it(estate, parts):
    repo, wt, cfg = estate
    inside = wt
    for number in range(parts):
        inside = inside / f"not-there{number}"
    _write_record(repo, "active-lane", inside)
    code, text = run(cfg, wt)
    assert code != 0 and "KEPT" in text, text
    assert wt.is_dir()


@pytest.mark.usefixtures("saved_leftover")
def test_a_missing_path_below_a_junction_into_the_checkout_still_names_it(estate):
    repo, wt, cfg = estate
    alias = repo.parent / "alias-to-the-checkout"
    directory_link(alias, wt)
    _write_record(repo, "active-lane", alias / "not-there" / "deeper")
    try:
        code, text = run(cfg, wt)
        assert code != 0 and "KEPT" in text, text
    finally:
        alias.rmdir() if os.name == "nt" else alias.unlink()


@pytest.mark.usefixtures("saved_leftover")
def test_a_dangling_link_is_not_proof_that_the_path_is_absent(estate, tmp_path):
    """A link whose target is gone cannot be placed: it might have led to the checkout, so the checkout is kept."""
    repo, wt, cfg = estate
    gone = tmp_path / "gone-target"
    gone.mkdir()
    alias = repo.parent / "dangling"
    directory_link(alias, gone)
    gone.rmdir()
    _write_record(repo, "active-lane", alias)
    try:
        code, text = run(cfg, wt)
        assert code != 0 and "KEPT" in text, text
        assert wt.is_dir()
    finally:
        with contextlib.suppress(OSError):
            alias.rmdir() if os.name == "nt" else alias.unlink()


@pytest.mark.usefixtures("saved_leftover")
def test_a_file_in_the_way_of_a_recorded_path_is_not_proof_that_the_path_is_absent(estate):
    repo, wt, cfg = estate
    blocker = repo.parent / "a-file"
    blocker.write_text("x")
    _write_record(repo, "active-lane", blocker / "child")
    code, text = run(cfg, wt)
    assert code != 0 and "KEPT" in text, text


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("kind", ["active-lane", "supervisor-state"])
def test_a_failure_to_follow_a_recorded_path_at_the_final_reread_keeps_the_checkout(estate, monkeypatch, kind):
    """The first reads are clean; at the read made under the locks, just before Git removes the checkout, the record
    cannot be followed. The removal must not go ahead on a tolerant second look."""
    repo, wt, cfg = estate
    other = repo.parent / "recorded-but-unrelated"
    other.mkdir()
    _write_record(repo, kind, other)
    calls = []
    real_activity = worktree_release._activity

    def counting(*args, **kwargs):
        calls.append(1)
        return real_activity(*args, **kwargs)

    monkeypatch.setattr(worktree_release, "_activity", counting)
    asked = _resolver_cannot_follow(
        monkeypatch, other, PermissionError(13, "access denied", None, 5), armed=lambda: len(calls) >= 4
    )

    code, text = run(cfg, wt)

    assert len(calls) >= 4 and True in asked, (len(calls), asked)
    assert code != 0 and "KEPT" in text, text
    assert wt.is_dir()


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("field", ["cwd", "launch_cwd", "workspace_path", "worktree_path"])
def test_every_activity_field_is_resolved_strictly_and_a_nested_one_too(
    estate, alias_to_the_checkout, monkeypatch, field
):
    repo, wt, cfg = estate
    alias = alias_to_the_checkout
    state = repo / ".agenttalk" / "state"
    state.mkdir(exist_ok=True)  # the saved-leftover fixture may have made it
    record = {"agents": {"seat": {"nested": [{"deep": {field: str(alias)}}]}}}
    (state / "supervisor-state.json").write_text(json.dumps(record))
    asked = _resolver_cannot_follow(monkeypatch, alias, PermissionError(13, "access denied", None, 5))
    code, text = run(cfg, wt)
    assert True in asked and code != 0 and "KEPT" in text, text
    assert wt.is_dir()


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("parts", [1, 2])
@pytest.mark.parametrize("kind", ["active-lane", "supervisor-state"])
def test_a_missing_recorded_path_that_becomes_a_link_at_the_final_reread_keeps_the_checkout(
    estate, monkeypatch, kind, parts
):
    """The race: at the read made under the locks, the lookup says the recorded name is absent, and the name is created
    as a junction to the checkout right after that answer. A placement made from the answer alone would call the path
    unrelated and release would remove a checkout the record now names. The names that were read as absent are looked at
    again just before Git removes the checkout, and anything that exists by then refuses."""
    repo, wt, cfg = estate
    gone = repo.parent / "long-gone"
    recorded = gone / "deeper" if parts == 2 else gone
    _write_record(repo, kind, recorded)
    calls = []
    real_activity = worktree_release._activity

    def counting(*args, **kwargs):
        calls.append(1)
        return real_activity(*args, **kwargs)

    monkeypatch.setattr(worktree_release, "_activity", counting)
    real_lstat = os.lstat
    fired = []
    wanted = os.path.normcase(os.fspath(gone))

    def lstat(path, *args, **kwargs):
        if len(calls) >= 4 and not fired and os.path.normcase(os.fspath(path)) == wanted:
            fired.append(1)
            directory_link(gone, wt)  # it appears now, and this lookup has already answered "absent"
            raise FileNotFoundError(2, "absent", os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    try:
        code, text = run(cfg, wt)
        assert fired, "the race seam never ran"
        assert code != 0 and "KEPT" in text, text
        assert wt.is_dir() and (wt / "source.txt").exists()
    finally:
        monkeypatch.undo()
        if os.path.lexists(gone):
            gone.rmdir() if os.name == "nt" else gone.unlink()


class _OsWithRules:
    """`worktree_release.os` for another platform's rules (separators, path module), with every other call real. The
    one name in `appears` is looked at as if it had just been created: the real folder `like` answers for it."""

    def __init__(self, name, sep, altsep, path_module, like):
        class Path:  # the other platform's path module, whose `realpath` here answers with the path as given
            def __getattr__(self, key):
                return getattr(path_module, key)

            @staticmethod
            def realpath(path, strict=False):
                return os.fspath(path)

        self.name, self.sep, self.altsep, self.path = name, sep, altsep, Path()
        self._like, self.appears = like, None

    def __getattr__(self, key):
        return getattr(os, key)

    def lstat(self, path, *args, **kwargs):
        if self.appears is not None and os.fspath(path) == self.appears:
            return os.lstat(self._like)
        return os.lstat(path, *args, **kwargs)


def _watch_a_missing_name(tmp_path, monkeypatch, rules, name):
    """Place `<tmp>/<name>` (a name that is not there) as the records are read under the locks, and return the watched
    names and the folder that exists."""
    shim = _OsWithRules(*rules, like=tmp_path)
    monkeypatch.setattr(worktree_release, "os", shim)
    with worktree_release._watching_absent() as seen:
        worktree_release._placed(f"{tmp_path.as_posix()}/{name}")
    return shim, list(seen)


def test_an_absent_recorded_name_ending_in_a_backslash_is_watched_exactly_on_posix_rules(tmp_path, monkeypatch):
    """On Linux and macOS a backslash is an ordinary character of a file name. `gone\\` and `gone` are two names, so
    watching `gone` for `gone\\` lets the real `gone\\` appear as a link to the checkout after the last read and be
    missed. With POSIX rules simulated (separator `/`, no alternative), the watched entry is the exact name, and when
    that name appears, the second look refuses, which keeps the checkout."""
    import posixpath

    shim, seen = _watch_a_missing_name(tmp_path, monkeypatch, ("posix", "/", None, posixpath), "gone\\")
    assert seen == [f"{tmp_path.as_posix()}/gone\\"]
    shim.appears = seen[0]  # the exact name is created now, as a link to the checkout
    with pytest.raises(worktree_release.Refused, match="exists now"):
        worktree_release._still_absent(seen)


def test_an_absent_recorded_name_with_trailing_separators_is_still_watched_without_them_on_posix_rules(
    tmp_path, monkeypatch
):
    import posixpath

    _shim, seen = _watch_a_missing_name(tmp_path, monkeypatch, ("posix", "/", None, posixpath), "gone/")
    assert seen == [f"{tmp_path.as_posix()}/gone"]


@pytest.mark.skipif(os.name != "nt", reason="the Windows rules need a Windows path module")
@pytest.mark.parametrize("name", ["gone\\", "gone/"], ids=["backslash", "slash"])
def test_an_absent_recorded_name_with_a_trailing_separator_is_watched_without_it_on_windows_rules(
    tmp_path, monkeypatch, name
):
    """On Windows both forms are separators, so a trailing one is stripped and the folder named before it is watched."""
    import ntpath

    _shim, seen = _watch_a_missing_name(tmp_path, monkeypatch, ("nt", "\\", "/", ntpath), name)
    assert [os.path.normcase(entry) for entry in seen] == [os.path.normcase(os.path.join(os.fspath(tmp_path), "gone"))]


# --- a checkout whose name ends in a backslash (a POSIX name): a missing child below it still names it ---------------


def _odd_checkout(repo, wt, name):
    where = wt.parent / name
    git(repo, "worktree", "add", "-q", "-b", "lane/odd", str(where))
    return where


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("name", ["second", pytest.param("second\\", id="trailing-backslash")])
def test_a_record_naming_a_missing_child_of_a_checkout_keeps_it(estate, name):
    """The control (an ordinary name) and the shape that Windows cannot make (a name ending in a literal backslash,
    run natively on Linux and macOS): a record naming a child that is not there still names the checkout below which it
    would be, so release keeps it."""
    if name.endswith("\\") and os.name == "nt":
        pytest.skip("Windows cannot make a folder whose name ends in a backslash")
    repo, wt, cfg = estate
    odd = _odd_checkout(repo, wt, name)
    _write_record(repo, "active-lane", odd / "gone")

    code, text = run(cfg, odd)

    assert code != 0 and "KEPT" in text, text
    assert odd.is_dir() and (odd / "source.txt").exists()


class _FakePosixFolders:
    """A tiny POSIX file system seen by `worktree_release` and `lanes` (so a folder named `co\\` can be had
    on any host): `folders` are the paths that exist. Every other call is the real one."""

    def __init__(self, monkeypatch, tmp_path, folders):
        import pathlib
        import posixpath

        from agenttalk import lanes

        self.exists = set(folders)
        some_folder = os.lstat(tmp_path)
        outer = self

        def lstat(path, *args, **kwargs):
            if os.fspath(path) in outer.exists:
                return some_folder
            raise FileNotFoundError(2, "absent", os.fspath(path))

        class Path:
            def __getattr__(self, key):
                return getattr(posixpath, key)

            @staticmethod
            def realpath(path, strict=False):
                if strict and os.fspath(path) not in outer.exists:
                    raise FileNotFoundError(2, "absent", os.fspath(path))
                return os.fspath(path)

        class FakeOs:
            name, sep, altsep, path = "posix", "/", None, Path()

            def __getattr__(self, key):
                return getattr(os, key)

        FakeOs.lstat = staticmethod(lstat)
        FakeOs.stat = staticmethod(lstat)

        monkeypatch.setattr(worktree_release, "os", FakeOs())
        monkeypatch.setattr(worktree_release, "Path", pathlib.PurePosixPath)
        monkeypatch.setattr(lanes, "os", FakeOs())
        self.purepath = pathlib.PurePosixPath

    def names(self, checkout, recorded):
        """Whether a record naming `recorded` names the checkout `checkout`, by the code under test."""
        return worktree_release._names_checkout(
            {"worktree_path": recorded}, self.purepath(checkout), self.purepath("/w/repo"), lane_id=None
        )

    def master_names(self, checkout, recorded):
        """What master decides for the same two paths: `resolve()` and path ancestry, no token."""
        where = self.purepath(recorded)
        return self.purepath(checkout) in (where, *where.parents)


_CHECKOUT_CASES = [
    # (the checkout, the recorded path, the folders that exist, what master says)
    ("/w/co\\", "/w/co\\/gone", ["/w", "/w/co\\"], True),  # the shape: a missing child of a name ending in `\`
    ("/w/co\\", "/w/co\\/a/b", ["/w", "/w/co\\"], True),  # two missing parts
    ("/w/co\\", "/w/co\\", ["/w", "/w/co\\"], True),  # the checkout itself
    ("/w/co", "/w/co/gone", ["/w", "/w/co"], True),  # the ordinary name: unchanged
    ("/w/co\\", "/w/other/gone", ["/w", "/w/co\\", "/w/other"], False),  # unrelated
    ("/w/co\\", "/w/co/gone", ["/w", "/w/co\\", "/w/co"], False),  # a different folder `co`, not `co\`
    # round 13: a checkout at the filesystem root. Its token is "/" (it already ends in the one separator), so the
    # prefix a child starts with is "/" and not "//".
    ("/", "/gone", ["/"], True),  # a missing child of the root
    ("/", "/a/b", ["/", "/a"], True),  # an existing folder, then a missing one
    ("/", "/", ["/"], True),  # the root itself
    ("/", "/w/co\\/gone", ["/", "/w", "/w/co\\"], True),  # below the root, through a name ending in a backslash
    ("/w/co\\", "/", ["/", "/w", "/w/co\\"], False),  # the other way round: a record naming the parent
    ("/w/co", "/w/co2/gone", ["/w", "/w/co", "/w/co2"], False),  # a sibling that only starts with the same letters
    ("/w/co", "/w/co/gone", ["/w", "/w/co"], True),  # the ordinary name: unchanged
]


@pytest.mark.parametrize("field", ["worktree_toplevel_canonical", "occupancy_worktrees"])
def test_release_refuses_a_guarded_saved_path(tmp_path, monkeypatch, field):
    import posixpath

    from agenttalk import lanes

    fake_os = types.SimpleNamespace(name="posix", path=posixpath)
    monkeypatch.setattr(lanes, "os", fake_os)
    damaged = tmp_path.as_posix() + "/old//checkout"
    row = {field: [damaged] if field == "occupancy_worktrees" else damaged}
    monkeypatch.setattr(worktree_release, "_activity", lambda cfg, target: {"earlier": row})
    cfg = types.SimpleNamespace(repo=tmp_path)
    with pytest.raises(worktree_release.Refused, match="older version.*real absolute folder"):
        worktree_release._free_lanes(cfg, tmp_path, lambda *args: None)


def test_healthy_retained_claim_names_checkout_beside_guarded_canonical(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENTTALK_STORE_FENCE", raising=False)
    world = _FakePosixFolders(monkeypatch, tmp_path, ["/w", "/w/target"])
    row = {"worktree_toplevel_canonical": "/w/old//checkout", "occupancy_worktrees": ["/w/target"]}
    monkeypatch.setattr(worktree_release, "_activity", lambda cfg, target: {"earlier": row})
    cfg, target = types.SimpleNamespace(repo=world.purepath("/w/repo")), world.purepath("/w/target")
    with pytest.raises(worktree_release.Refused, match="older version"):
        worktree_release._free_lanes(cfg, target, lambda *args: None)
    row.pop("worktree_toplevel_canonical")
    assert worktree_release._free_lanes(cfg, target, lambda *args: None) == ["earlier"]


def test_an_old_inside_backslash_claim_keeps_the_checkout(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENTTALK_STORE_FENCE")  # the stand-in paths are not real
    world = _FakePosixFolders(monkeypatch, tmp_path, ["/w", "/w/a\\b", "/w/a", "/w/a/b", "/w/else"])
    assert not world.names("/w/a\\b", "/w/a/b")  # an old claim collapsed the literal backslash
    assert world.names("/w/a\\b", "/w/a\\b")  # a launch record keeps its raw path
    row = {"status": "abandoned", "worktree_path": "/w/else", "occupancy_worktrees": ["/w/a/b"]}
    monkeypatch.setattr(worktree_release, "_activity", lambda cfg, target: {"old": row})
    cfg = types.SimpleNamespace(repo=world.purepath("/w/repo"))
    target = world.purepath("/w/a\\b")
    def busy(*args):
        return lane_occupancy.IN_USE
    with pytest.raises(worktree_release.Refused, match="lane 'old' is in use"):
        worktree_release._free_lanes(cfg, target, busy)
    row["occupancy_worktrees"] = ["/w/a\\b"]  # the current spelling still keeps it
    with pytest.raises(worktree_release.Refused, match="lane 'old' is in use"):
        worktree_release._free_lanes(cfg, target, busy)
    row["occupancy_worktrees"] = ["/w/else"]
    assert worktree_release._free_lanes(cfg, target, busy) == []
    row["occupancy_worktrees"] = ["/w/a\\/b".replace("\\", "/")]
    assert row["occupancy_worktrees"] == ["/w/a//b"]  # the old fold did not normalize again
    with pytest.raises(worktree_release.Refused, match="older version"):
        worktree_release._free_lanes(cfg, target, busy)


@pytest.mark.parametrize("checkout, recorded, folders, expected", _CHECKOUT_CASES)
def test_a_missing_child_of_a_backslash_named_checkout_is_judged_as_master_judges_it(
    tmp_path, monkeypatch, checkout, recorded, folders, expected
):
    """The comparison, on a stand-in POSIX file system (a real run of this shape is the native test above, on Linux and
    macOS): the check and master agree on every case, among them the one that was lost, a missing child of a checkout
    whose name ends in a backslash (the shared token turns that backslash into a slash, so the child was placed beside
    the checkout and not below it)."""
    monkeypatch.delenv("AGENTTALK_STORE_FENCE")  # made-up paths on a stand-in file system: the fence is not the point
    world = _FakePosixFolders(monkeypatch, tmp_path, folders)
    assert world.master_names(checkout, recorded) is expected
    assert world.names(checkout, recorded) is expected


# --- #858 fix round 13: a checkout registered at a drive root --------------------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="a drive root with a letter is a Windows thing")
@pytest.mark.parametrize(
    "where",
    ["existing-child", "missing-child", "two-missing", "forward-slashes", "the-root-itself", "just-below-the-root"],
)
def test_a_record_naming_a_folder_inside_a_checkout_at_a_drive_root_names_it(tmp_path, where, monkeypatch):
    """A checkout registered at a drive root has the token `c:/`, which already ends in a slash. Looking for children
    under `c://` found none, so a record naming a folder inside the drive read as unrelated and release could remove a
    checkout that was in use. This reads the real root of the drive the test folder is on and only compares paths:
    nothing is created or removed at the root. (A `subst` letter does not make this shape: Windows resolves it to
    the folder it points at.)"""
    monkeypatch.delenv("AGENTTALK_STORE_FENCE")  # only paths are compared; a drive root is outside the suite's fence
    root = Path(tmp_path.anchor)
    path = {
        "existing-child": tmp_path,  # a folder that is there, some levels down
        "missing-child": tmp_path / "gone",
        "two-missing": tmp_path / "gone" / "deeper",
        "forward-slashes": tmp_path.as_posix() + "/gone",
        "the-root-itself": root,
        "just-below-the-root": root / "agenttalk-858-no-such-folder",
    }[where]
    assert worktree_release._names_checkout({"worktree_path": str(path)}, root, tmp_path, lane_id=None) is True


@pytest.mark.skipif(os.name != "nt", reason="drive letters are a Windows thing")
def test_a_record_on_a_sibling_of_a_checkout_that_only_starts_with_its_name_is_unrelated_on_windows(tmp_path):
    """The control that the fix must not break: with an ordinary checkout `co`, `co/gone` is inside it, and `co2/gone`,
    which only starts with the same letters, is not."""
    (tmp_path / "co").mkdir()
    (tmp_path / "co2").mkdir()
    checkout = tmp_path / "co"
    inside = {"worktree_path": str(tmp_path / "co" / "gone")}
    beside = {"worktree_path": str(tmp_path / "co2" / "gone")}
    assert worktree_release._names_checkout(inside, checkout, tmp_path, lane_id=None) is True
    assert worktree_release._names_checkout(beside, checkout, tmp_path, lane_id=None) is False


@pytest.mark.usefixtures("saved_leftover")
def test_a_recorded_path_that_stays_absent_through_the_final_check_still_lets_release_go_on(estate):
    """The control for the race test: the same record, nothing created, so the checkout is removed as before."""
    repo, wt, cfg = estate
    _write_record(repo, "active-lane", repo.parent / "long-gone" / "deeper")
    code, text = run(cfg, wt)
    assert code == 0 and "REMOVED" in text, text


# --- #853 fix round (the maintainers' P1): an ended lane's paths are part of the last look too ---------------------


def _ended_lane_naming(repo, field, path):
    """An abandoned lane whose saved `worktree_path`, or one of its retained `occupancy_worktrees`, names `path`."""
    state = repo / ".agenttalk" / "state"
    state.mkdir(exist_ok=True)
    if field == "worktree_path":
        row = {"status": "abandoned", "worktree_path": str(path)}
    else:
        row = {"status": "abandoned", "occupancy_worktrees": [str(path)]}
    _write_lanes(state, {"one": row})


def _link_or_skip(kind, link, target):
    """A real folder link of `kind`: a junction (Windows) or a directory symlink (where the runner may make one)."""
    if kind == "junction":
        if os.name != "nt":
            pytest.skip("a junction is a Windows folder link")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:  # Windows without the symlink privilege or developer mode
        pytest.skip(f"this runner cannot make a directory symlink ({exc.strerror or exc})")


def _can_link(kind, where):
    probe_target = where / "link-probe-target"
    probe_target.mkdir()
    probe = where / "link-probe"
    _link_or_skip(kind, probe, probe_target)
    probe.rmdir() if os.name == "nt" else probe.unlink()
    probe_target.rmdir()


def _unlink(link):
    if os.path.lexists(link):
        if os.name == "nt":
            link.rmdir()
        elif link.is_dir() and not link.is_symlink():  # a real folder (the "folder" cases): unlink refuses it
            link.rmdir()
        else:
            link.unlink()


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("link_kind", ["junction", "symlink"])
@pytest.mark.parametrize("field", ["worktree_path", "occupancy_worktrees"])
def test_an_ended_lanes_missing_path_that_becomes_a_link_before_the_last_recheck_keeps_the_checkout(
    estate, monkeypatch, field, link_kind
):
    """The maintainers' probe: a session still holds the token of a lane that ended (abandoned), and the lane's saved
    path is missing. Right after the last read of the records, before the names read as absent are looked at again,
    that name becomes a link to the checkout. The ended lane's paths must be part of that second look, or release
    removes a checkout the running session uses."""
    repo, wt, cfg = estate
    _can_link(link_kind, repo.parent)
    gone = repo.parent / "long-gone"
    _ended_lane_naming(repo, field, gone)
    real = worktree_release._still_absent
    fired = []

    def recheck(seen):
        if not fired:
            fired.append(1)
            _link_or_skip(link_kind, gone, wt)  # it appears now: the last read has already answered "absent"
        return real(seen)

    monkeypatch.setattr(worktree_release, "_still_absent", recheck)
    try:
        with _session_on_lane(repo):
            assert lane_occupancy.peek(Store(repo), "one") == lane_occupancy.IN_USE  # the token is really held
            code, text = run(cfg, wt)
        assert fired, "the recheck seam never ran"
        assert code != 0 and f"KEPT {wt}" in text, text
        assert "exists now" in text and "run the release again" in text, text
        assert wt.is_dir() and (wt / "source.txt").exists()
    finally:
        _unlink(gone)


@pytest.mark.usefixtures("saved_leftover")
@pytest.mark.parametrize("link_kind", ["junction", "symlink"])
@pytest.mark.parametrize("field", ["worktree_path", "occupancy_worktrees"])
def test_an_ended_lane_that_names_the_checkout_only_at_the_last_read_keeps_it_while_its_session_runs(
    estate, monkeypatch, field, link_kind
):
    """The same session, but the link appears before the last read (during the checks inside the claims): the last read
    must see that the ended lane now names the checkout, try its token, and refuse because the session holds it."""
    repo, wt, cfg = estate
    _can_link(link_kind, repo.parent)
    gone = repo.parent / "long-gone"
    _ended_lane_naming(repo, field, gone)
    real = worktree_release._check_worktree
    calls = []

    def check(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:  # the re-check inside the claims, before the last read
            _link_or_skip(link_kind, gone, wt)
        return real(*args, **kwargs)

    monkeypatch.setattr(worktree_release, "_check_worktree", check)
    try:
        with _session_on_lane(repo):
            code, text = run(cfg, wt)
        assert len(calls) >= 2, "the seam never ran"
        assert code != 0 and lane_occupancy.refusal("one", lane_occupancy.IN_USE) in text, text
        assert wt.is_dir() and (wt / "source.txt").exists()
    finally:
        _unlink(gone)


@pytest.mark.usefixtures("saved_leftover")
def test_an_ended_lane_named_only_at_the_last_read_with_a_free_token_is_claimed_through_the_removal(
    estate, monkeypatch
):
    """The control: no session, so the newly named ended lane does not keep the checkout, but its token is claimed
    until the removal is over, so no session can start on it in between."""
    repo, wt, cfg = estate
    gone = repo.parent / "long-gone"
    _ended_lane_naming(repo, "worktree_path", gone)
    real_check, real_git = worktree_release._check_worktree, worktree_release._read_git
    calls, seen = [], {}

    def check(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            directory_link(gone, wt)
        return real_check(*args, **kwargs)

    def read_git(where, *args, **kwargs):
        if args[:2] == ("worktree", "remove"):
            seen["token"] = lane_occupancy.peek(Store(repo), "one")
        return real_git(where, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_check_worktree", check)
    monkeypatch.setattr(worktree_release, "_read_git", read_git)
    try:
        code, text = run(cfg, wt)
        assert code == 0 and "REMOVED" in text, text
        assert seen.get("token") is not None, "the newly named lane's token was free during the removal"
    finally:
        _unlink(gone)


# --- #909: a check that breaks is "could not check", counted, and the report fails --------------------------------

UNEXPECTED = [OSError(5, "denied\x1b[31m\nFAILED forged"), ValueError("a bad value"), TypeError("a bad type")]


def _break_for_the_checkout(monkeypatch, cfg, name, error):
    """`worktree_release.<name>` raises `error` for every checkout but the main repository."""
    real = getattr(worktree_release, name)

    def broken(cfg_, target, *rest):
        first = target[0] if isinstance(target, list) else target
        if not janitor._same_worktree(Path(first), cfg.repo):
            raise error
        return real(cfg_, target, *rest)

    monkeypatch.setattr(worktree_release, name, broken)


@pytest.mark.parametrize("error", UNEXPECTED, ids=["OSError", "ValueError", "TypeError"])
@pytest.mark.parametrize("name", ["check_unused", "_check_worktree"])
def test_release_report_unexpected_check_errors(estate, monkeypatch, name, error):
    """The release preview used to print a broken check as an ordinary KEPT and exit 0. Now it says it could not check,
    with the error's type and a one-line detail, counts it once and exits 1; the checkout is not touched."""
    repo, wt, cfg = estate
    _break_for_the_checkout(monkeypatch, cfg, name, error)

    code, text = run(cfg, None)

    assert code == 1, text
    assert f"KEPT {wt}: could not check ({type(error).__name__}): " in text, text
    assert "could not check: 1" in text and "WOULD RELEASE" not in text, text
    assert "\x1b" not in text and "\nFAILED forged" not in text, text
    assert (wt / "source.txt").exists()


def test_release_report_keeps_an_ordinary_refusal_uncounted(estate, monkeypatch):
    repo, wt, cfg = estate
    _break_for_the_checkout(monkeypatch, cfg, "check_unused", worktree_release.Refused("lane one is active (test)"))

    code, text = run(cfg, None)

    assert code == 0, text
    assert f"KEPT {wt}: lane one is active (test)" in text and "could not check" not in text, text


def test_release_of_one_checkout_keeps_its_old_wording_when_a_check_breaks(estate, monkeypatch):
    repo, wt, cfg = estate
    _break_for_the_checkout(monkeypatch, cfg, "_check_worktree", OSError(5, "denied"))

    code, text = run(cfg, wt)

    assert code == 1 and f"KEPT {wt}: " in text and "denied" in text, text
    assert "could not check" not in text and (wt / "source.txt").exists(), text


# --- #895: the preview looks again at the names it read as missing, as the release does -----------------------------


def _no_removal(monkeypatch):
    """Any `git worktree remove` fails the test before Git runs: a refusal that did not hold cannot delete anything."""
    real = worktree_release._read_git

    def read_git(where, *args, **kwargs):
        if args[:2] == ("worktree", "remove"):
            raise AssertionError("unexpected attempt to remove the checkout")
        return real(where, *args, **kwargs)

    monkeypatch.setattr(worktree_release, "_read_git", read_git)


def _after_the_previews_record_scan(monkeypatch, wt, act):
    """Runs `act()` once, right after the preview's record scan (`check_unused`) for `wt` has answered."""
    real = worktree_release.check_unused
    fired = []

    def check(cfg_, targets):
        real(cfg_, targets)
        if not fired and any(janitor._same_worktree(Path(target), wt) for target in targets):
            fired.append(1)
            act()

    monkeypatch.setattr(worktree_release, "check_unused", check)
    return fired


def _at_the_releases_second_look(monkeypatch, act):
    """Runs `act()` once, as the release's second look at the names read as absent begins."""
    real = worktree_release._still_absent
    fired = []

    def recheck(seen):
        if not fired and seen:
            fired.append(1)
            act()
        return real(seen)

    monkeypatch.setattr(worktree_release, "_still_absent", recheck)
    return fired


def _appear(how, gone, wt):
    if how == "folder":
        gone.mkdir()
    else:
        _link_or_skip(how, gone, wt)


@pytest.mark.parametrize("how", ["folder", "junction", "symlink"])
@pytest.mark.parametrize("field", ["worktree_path", "occupancy_worktrees"])
def test_895_the_preview_keeps_a_checkout_when_a_name_read_as_missing_appears_before_its_answer(
    estate, monkeypatch, field, how
):
    """An ended lane names a path that is missing. Right after the preview's record scan, that name appears (a folder,
    or a link to the checkout). The release would refuse here ("exists now"), so the preview must not promise it: it
    says KEPT with the release's own reason, and exits 0 as for any ordinary refusal. The release, with the same name
    appearing at its own second look, refuses and keeps the checkout as before."""
    repo, wt, cfg = estate
    if how != "folder":
        _can_link(how, repo.parent)
    gone = repo.parent / "gone895"
    _ended_lane_naming(repo, field, gone)
    _no_removal(monkeypatch)
    try:
        fired = _after_the_previews_record_scan(monkeypatch, wt, lambda: _appear(how, gone, wt))
        code, text = run(cfg, None)
        assert fired, "the preview seam never ran"
        assert code == 0, text
        assert f"KEPT {wt}: " in text and "exists now" in text and "run the release again" in text, text
        assert f"WOULD RELEASE {wt}" not in text, text
        _unlink(gone)

        fired = _at_the_releases_second_look(monkeypatch, lambda: _appear(how, gone, wt))
        code, text = run(cfg, wt)
        assert fired, "the release seam never ran"
        assert code == 1 and f"KEPT {wt}: " in text and "exists now" in text, text
        assert wt.is_dir() and (wt / "source.txt").exists()
    finally:
        _unlink(gone)


@pytest.mark.parametrize("depth", [1, 3], ids=["one-missing-part", "several-missing-parts"])
def test_895_a_name_that_stays_missing_lets_the_preview_and_the_release_go_on(estate, monkeypatch, depth):
    """The control: the same ended lane, nothing appears. The preview says WOULD RELEASE and the release removes the
    checkout, with one or several missing parts in the recorded path."""
    repo, wt, cfg = estate
    gone = repo.parent / "gone895"
    recorded = gone.joinpath(*["deeper"] * (depth - 1))
    _ended_lane_naming(repo, "worktree_path", recorded)
    fired = _after_the_previews_record_scan(monkeypatch, wt, lambda: None)

    code, text = run(cfg, None)

    assert fired and code == 0 and f"WOULD RELEASE {wt}" in text, text
    code, text = run(cfg, wt)
    assert code == 0 and f"REMOVED {wt}" in text, text


def test_895_several_missing_parts_are_looked_at_again_from_the_first_missing_one(estate, monkeypatch):
    """A recorded path with three missing parts: the first of them appearing is enough to keep the checkout."""
    repo, wt, cfg = estate
    gone = repo.parent / "gone895"
    _ended_lane_naming(repo, "worktree_path", gone / "deeper" / "deepest")
    _no_removal(monkeypatch)
    try:
        fired = _after_the_previews_record_scan(monkeypatch, wt, gone.mkdir)
        code, text = run(cfg, None)
        assert fired and code == 0, text
        assert f"KEPT {wt}: " in text and "exists now" in text and "WOULD RELEASE" not in text, text
    finally:
        _unlink(gone)


def test_895_a_name_that_cannot_be_looked_at_again_keeps_the_checkout_in_the_preview(estate, monkeypatch):
    """The second look itself fails for that name (access denied): the preview keeps the checkout with the release's
    own reason. It is an ordinary refusal (exit 0), not a broken check."""
    repo, wt, cfg = estate
    gone = repo.parent / "gone895"
    _ended_lane_naming(repo, "worktree_path", gone)
    real_lstat = os.lstat
    armed = []

    def lstat(path, *args, **kwargs):
        if armed and os.path.normcase(os.fspath(path)) == os.path.normcase(str(gone)):
            raise PermissionError(13, "injected: access denied", os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(worktree_release.os, "lstat", lstat)
    fired = _after_the_previews_record_scan(monkeypatch, wt, lambda: armed.append(1))

    code, text = run(cfg, None)

    assert fired and code == 0, text
    assert f"KEPT {wt}: " in text and "could not be looked at again" in text, text
    assert "WOULD RELEASE" not in text and "could not check" not in text, text


def test_895_a_name_that_already_names_a_checkout_in_use_keeps_it_in_both(estate, monkeypatch):
    """The control the other way: the ended lane's path already leads to the checkout, and its session holds the
    token. The preview and the release both keep the checkout, for the same reason, as before."""
    repo, wt, cfg = estate
    link = repo.parent / "gone895"
    _ended_lane_naming(repo, "worktree_path", link)
    directory_link(link, wt)
    _no_removal(monkeypatch)
    try:
        with _session_on_lane(repo):
            preview_code, preview = run(cfg, None)
            release_code, release = run(cfg, wt)
        refusal = lane_occupancy.refusal("one", lane_occupancy.IN_USE)
        assert preview_code == 0 and f"KEPT {wt}: " in preview and refusal in preview, preview
        assert "WOULD RELEASE" not in preview, preview
        assert release_code == 1 and refusal in release, release
        assert wt.is_dir() and (wt / "source.txt").exists()
    finally:
        _unlink(link)


def _tree(base: Path, skip: set[Path]) -> dict:
    """Every entry under `base` (but inside `skip`), with what a change would alter."""
    found = {}
    for folder, dirs, files in os.walk(base):
        dirs[:] = [name for name in dirs if Path(folder, name) not in skip]
        for name in dirs + files:
            entry = Path(folder, name)
            info = os.lstat(entry)
            found[str(entry.relative_to(base))] = (info.st_mode, info.st_size, info.st_mtime_ns)
    return found


def test_895_the_preview_takes_no_writer_lock_or_claim_and_changes_nothing_but_its_fetch(estate, monkeypatch):
    """The second look only reads: the preview takes no lane-writer lock, builds no removal guard (whose claims last
    through a removal), never asks Git to remove a checkout, and leaves every file as it was, apart from what its
    existing fetch of the default branch writes inside the repository's own Git folder."""
    from agenttalk import store as store_mod

    repo, wt, cfg = estate
    _ended_lane_naming(repo, "worktree_path", repo.parent / "gone895" / "deeper")
    _no_removal(monkeypatch)
    locks = []
    real_lock = store_mod.Store._config_lock

    def config_lock(self, *args, **kwargs):
        locks.append(1)
        return real_lock(self, *args, **kwargs)

    monkeypatch.setattr(store_mod.Store, "_config_lock", config_lock)

    class NoGuard:
        def __init__(self, *args, **kwargs):
            raise AssertionError("the preview built a removal guard")

    monkeypatch.setattr(worktree_release, "RemovalGuard", NoGuard)
    fired = _after_the_previews_record_scan(monkeypatch, wt, lambda: None)
    base = repo.parent
    before = _tree(base, {repo / ".git", base / "remote.git"})

    code, text = run(cfg, None)

    assert fired and code == 0 and f"WOULD RELEASE {wt}" in text, text
    assert not locks, "the preview took the lane-writer lock"
    assert _tree(base, {repo / ".git", base / "remote.git"}) == before
    assert lane_occupancy.peek(Store(repo), "one") != lane_occupancy.IN_USE
