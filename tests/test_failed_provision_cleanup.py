"""Failed worktree removal must retain the branch that checkout still uses."""

import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli

# The one single-command template the cleanup advice prints (#800): captures skip exactly it, so any other
# command printed on its own is still captured.
CONTAINS_TEMPLATES = ["git -C {repo} branch --contains {base}"]


def _real_git(repo, *args, check=True):
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=check
    )


def _test_repo(tmp_path):
    repo = tmp_path / "repo space & dollar $"
    repo.mkdir()
    _real_git(repo, "init", "-b", "master")
    _real_git(repo, "config", "user.name", "Example")
    _real_git(repo, "config", "user.email", "example@example.invalid")
    (repo / "tracked.txt").write_text("base", encoding="utf-8")
    _real_git(repo, "add", "tracked.txt")
    _real_git(repo, "commit", "-m", "base")
    return repo, _real_git(repo, "rev-parse", "HEAD").stdout.strip()


def _printed_note(repo, base, monkeypatch, *, timeout, lane_id="retained"):
    target = repo.parent / "checkout space & dollar $"
    target.mkdir(exist_ok=True)
    with monkeypatch.context() as patch:
        patch.setattr(cli, "_git_write", lambda *args: (1, "", "refused"))
        patch.setattr(cli, "_lane_entry_present", lambda path: True)
        patch.setattr(cli, "_git", _after_owned_checkout(repo, target, lane_id, _no_registration))
        return cli._cleanup_failed_provision(
            SimpleNamespace(root=repo), lane_id=lane_id, base_sha=base,
            created_path=target, cleanup_branch=True, add_timed_out=timeout,
        )


def _printed_git(note, repo, branch, fragment):
    commands = note.split("`")[1::2]
    command = next(command for command in commands if fragment in command)
    argv = [token.replace("<repo>", str(repo)).replace("<branch>", branch) for token in command.split()]
    return subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603


@pytest.mark.parametrize("timeout", [False, True])
def test_printed_tip_check_uses_branch_not_same_named_tag(tmp_path, monkeypatch, timeout):
    repo, base = _test_repo(tmp_path)
    _real_git(repo, "branch", "lane/retained", base)
    _real_git(repo, "tag", "lane/retained", base)
    _real_git(repo, "checkout", "lane/retained")
    (repo / "tracked.txt").write_text("new work", encoding="utf-8")
    _real_git(repo, "commit", "-am", "new work")
    tip = _real_git(repo, "rev-parse", "HEAD").stdout.strip()
    _real_git(repo, "checkout", "master")
    note = _printed_note(repo, base, monkeypatch, timeout=timeout)
    assert _printed_git(note, repo, "lane/retained", "rev-parse --verify").stdout.strip() == tip
    assert tip != base and _real_git(repo, "show-ref", "--verify", "refs/heads/lane/retained").returncode == 0
    assert "whole" in note and "prefix only once" in note
    assert note.count("not a ready command") == 1
    _real_git(repo, "branch", "lane/unchanged", base)
    unchanged = _printed_note(repo, base, monkeypatch, timeout=timeout, lane_id="unchanged")
    assert _printed_git(unchanged, repo, "lane/unchanged", "rev-parse --verify").stdout.strip() == base
    assert _printed_git(unchanged, repo, "lane/unchanged", "branch -D --").returncode == 0


def test_printed_base_recovery_explains_unreferenced_commit(tmp_path, monkeypatch):
    repo, _ = _test_repo(tmp_path)
    _real_git(repo, "checkout", "--detach")
    (repo / "tracked.txt").write_text("detached work", encoding="utf-8")
    _real_git(repo, "commit", "-am", "detached")
    base = _real_git(repo, "rev-parse", "HEAD").stdout.strip()
    _real_git(repo, "branch", "lane/retained", base)
    note = _printed_note(repo, base, monkeypatch, timeout=True)
    delete = next(command for command in note.split("`")[1::2] if "branch -D --" in command)
    normal_delete = next(command for command in note.split("`")[1::2] if "branch -d --" in command)
    contains = next(command for command in note.split("`")[1::2] if "branch --contains" in command)
    assert note.index(delete) < note.index(normal_delete) < note.index(contains)
    assert _printed_git(note, repo, "lane/retained", "branch -D --").returncode == 0
    result = _printed_git(note, repo, "lane/retained", "branch --contains")
    assert result.returncode == 0 and "(HEAD detached" in result.stdout
    assert all("(HEAD detached" in line for line in result.stdout.splitlines())
    assert "detached HEAD line does not" in note and "tags and remote-tracking branches" in note
    assert "if the check succeeds and no branch name is listed" in note and "create a branch or tag" in note
    _real_git(repo, "branch", "saved", base)
    assert "saved" in _printed_git(note, repo, "lane/retained", "branch --contains").stdout
    _real_git(repo, "branch", "-D", "saved")
    # A tag and a remote-tracking branch also hold the base, yet the printed check lists neither: only the detached
    # HEAD line. That is why the note names them.
    _real_git(repo, "tag", "saved-tag", base)
    assert _real_git(repo, "rev-parse", "refs/tags/saved-tag").stdout.strip() == base
    listed = _printed_git(note, repo, "lane/retained", "branch --contains")
    assert listed.returncode == 0 and "saved-tag" not in listed.stdout, listed.stdout
    assert "(HEAD detached" in listed.stdout, listed.stdout  # the detached line is still shown, so empty output fails
    assert all("(HEAD detached" in line for line in listed.stdout.splitlines()), listed.stdout
    _real_git(repo, "tag", "-d", "saved-tag")
    _real_git(repo, "update-ref", "refs/remotes/origin/saved", base)
    assert _real_git(repo, "rev-parse", "refs/remotes/origin/saved").stdout.strip() == base
    listed = _printed_git(note, repo, "lane/retained", "branch --contains")
    assert listed.returncode == 0 and "origin/saved" not in listed.stdout, listed.stdout
    assert "(HEAD detached" in listed.stdout, listed.stdout  # the detached line is still shown, so empty output fails
    assert all("(HEAD detached" in line for line in listed.stdout.splitlines()), listed.stdout


def test_timeout_refused_branch_delete_explains_next_steps(tmp_path, monkeypatch):
    repo, base = _test_repo(tmp_path)
    _real_git(repo, "checkout", "-b", "lane/retained")
    (repo / "tracked.txt").write_text("unmerged", encoding="utf-8")
    _real_git(repo, "commit", "-am", "unmerged")
    _real_git(repo, "checkout", "master")
    note = _printed_note(repo, base, monkeypatch, timeout=True)
    result = _printed_git(note, repo, "lane/retained", "branch -d --")
    assert result.returncode != 0
    delete = next(command for command in note.split("`")[1::2] if "branch -d --" in command)
    assert "if branch -d refuses, keep or merge the branch, or assign a new lane id" in note
    assert note.index(delete) < note.index("if branch -d refuses") < note.index("the base commit")


def _no_registration(root, argv):
    if argv == ["worktree", "list", "--porcelain", "-z"]:
        return 0, f"worktree {root}\0HEAD {'a' * 40}\0\0"
    return 0, "a" * 40


def _after_owned_checkout(root, target, lane_id, after):
    """Supply ownership before the existing removal-outcome scenario."""
    first = True

    def read(repo, argv):
        nonlocal first
        if first and argv == ["worktree", "list", "--porcelain", "-z"]:
            first = False
            return 0, f"worktree {target.as_posix()}\0branch {cli.lane_mod.lane_ref(lane_id)}\0\0"
        return after(repo, argv)

    return read


# #848 (the maintainers' D1', 2026-12-27): once Git's add has run, the undo removes nothing and deletes no branch,
# whatever Git's checkout records or the folder show. The old removal-outcome tests here (a failed or refused removal,
# a removal that worked, a folder gone after the attempt, a locked or unreadable record, a checkout of another branch,
# a detached or unlisted one, the lane branch checked out elsewhere, a garbled listing, a relative folder, a branch
# delete Git refused) each named one of these records; each is now one row of the listing below, with one outcome.
_848_LISTINGS = {
    "ours": "worktree {t}\0HEAD {a}\0branch refs/heads/lane/ours\0\0",
    "locked": "worktree {t}/.\0HEAD {a}\0branch refs/heads/lane/ours\0locked initializing\0\0",
    "other-branch": "worktree {t}\0HEAD {a}\0branch refs/heads/operator-other\0\0",
    "detached": "worktree {t}\0HEAD {a}\0detached\0\0",
    "unlisted": "",
    "branch-elsewhere": "worktree {r}/moved\0HEAD {a}\0branch refs/heads/lane/ours\0\0",
    "garbled": "worktree {r}/\ufffd\0\0",
    "unreadable": None,
}


@pytest.mark.parametrize("entry", ["missing", "present", "unknown"])
@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("branch", [True, False], ids=["branch", "no-branch"])
def test_848_the_undo_after_the_add_never_writes_and_reads_the_same_whatever_git_lists(
    tmp_path, monkeypatch, entry, relative, branch
):
    root = tmp_path / "repo"
    (root / "subfolder").mkdir(parents=True)
    monkeypatch.chdir(root / "subfolder")  # a relative folder is read from the store folder
    target = root / "checkout"
    if entry == "present":
        target.mkdir()
    elif entry == "unknown":
        monkeypatch.setattr(cli, "_lane_entry_present", lambda path: (_ for _ in ()).throw(PermissionError("denied")))
    writes = []
    monkeypatch.setattr(cli, "_git_write", lambda *args, **kwargs: writes.append(args) or (0, "", ""))
    notes = set()
    for listing in _848_LISTINGS.values():

        def read(repo, argv, listing=listing):
            if argv == ["worktree", "list", "--porcelain", "-z"]:
                records = f"worktree {root.as_posix()}\0HEAD {'a' * 40}\0\0"
                if listing is None:
                    return -1, ""
                return 0, records + listing.format(t=target.as_posix(), r=root.as_posix(), a="a" * 40)
            if argv == ["rev-parse", "--verify", "refs/heads/lane/ours^{commit}"]:
                return (0, "a" * 40) if branch else (128, "")
            return 1, ""  # symbolic-ref: not a link

        monkeypatch.setattr(cli, "_git", read)
        notes.add(
            cli._cleanup_failed_provision(
                SimpleNamespace(root=root), lane_id="ours", base_sha="a" * 40,
                created_path=Path("checkout") if relative else target, cleanup_branch=True,
            )
        )
    assert writes == [] and len(notes) == 1  # no write, and Git's records never change the answer
    (note,) = notes
    if entry == "missing" and not branch:
        assert note is None  # the add left nothing: no talk of leftovers
    elif entry == "unknown":  # a folder nobody can look into gets no command (#790)
        assert note.startswith("branch kept: nothing was removed; do not remove " + str(target) + " by hand")
        assert "worktree remove" not in note and "lane/ours" in note
    else:
        assert note.startswith("branch kept: the setup failed after Git's add ran, so nothing was removed")
        folder, repo = shlex.quote(str(target)), shlex.quote(str(root))  # ready commands: the paths, quoted
        assert f"git -C {repo} -c status.showUntrackedFiles=all worktree remove -- {folder}" in note
        assert "cannot tell" in note and "a new lane id" in note and "\n" not in note
        assert "lists no checkout on the branch lane/ours, run" in note
        assert f"git -C {repo} branch -d -- lane/ours" in note
        assert note.endswith("ready commands use PowerShell or POSIX quoting")


def test_unowned_branch_is_not_changed_or_reported_as_ours(tmp_path, monkeypatch):
    (tmp_path / "checkout").mkdir()
    monkeypatch.setattr(cli, "_git_write", lambda root, argv: (1, "", "refused"))

    def unexpected(root, argv):
        assert argv == ["worktree", "list", "--porcelain", "-z"]
        return -1, ""

    monkeypatch.setattr(cli, "_git", unexpected)
    note = cli._cleanup_failed_provision(
        SimpleNamespace(root=tmp_path),
        lane_id="retained",
        base_sha="a" * 40,
        created_path=Path(tmp_path / "checkout"),
        cleanup_branch=False,
    )
    assert note is None  # unreadable ownership prevents even attempting removal


# #848: no "guard" case any more: the undo makes no Git write, so the removal guard (#790) is never reached from it.
@pytest.mark.parametrize("case", ["link", "store", "unseen", "timeout-unseen", "path-words"])
def test_every_kept_branch_note_without_steps_names_the_branch(tmp_path, monkeypatch, case):
    target = tmp_path / "checkout"
    target.mkdir()
    reason = "removal refused"
    warning = {"link": "link", "store": "store", "unseen": "folder that could not be looked into",
               "path-words": "link"}
    kind = warning.get(case.removeprefix("timeout-"))
    # a path may hold the warning's words; only the reason itself counts
    at = "x/folder that could not be looked into" if case == "path-words" else "x"
    monkeypatch.setattr(cli, "_git_write", lambda *args: (1, "", reason))
    monkeypatch.setattr(cli, "_lane_entry_present", lambda path: True)
    found = f"do not remove {at} by hand: it is, or holds, a {kind}: {at}" if kind else ""
    monkeypatch.setattr(cli, "_lane_by_hand", lambda folder, advice: found)
    monkeypatch.setattr(cli, "_git", _no_registration)
    monkeypatch.setattr(cli, "_git", _after_owned_checkout(tmp_path, target, "retained", cli._git))
    note = cli._cleanup_failed_provision(
        SimpleNamespace(root=tmp_path), lane_id="retained", base_sha="a" * 40, created_path=target,
        cleanup_branch=True, add_timed_out=case.startswith("timeout"),
    )
    assert "branch kept:" in note and "lane/retained" in note and "worktree remove" not in note
    assert ("save or move any work" in note) == case.endswith("unseen")


def test_kept_branch_note_does_not_claim_a_branch_a_hook_deleted(tmp_path):
    repo, base = _test_repo(tmp_path)
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\ngit update-ref -d refs/heads/lane/retained\nmkdir .agenttalk\n", newline="\n")
    hook.chmod(0o755)
    target = repo / ".worktrees" / "retained"
    _real_git(repo, "worktree", "add", "-b", "lane/retained", str(target), base)
    assert _real_git(repo, "rev-parse", "--verify", "refs/heads/lane/retained", check=False).returncode != 0
    note = cli._cleanup_failed_provision(
        SimpleNamespace(root=repo), lane_id="retained", base_sha=base, created_path=target, cleanup_branch=True
    )
    assert "branch kept:" in note and "Git keeps the branch" not in note
    assert "setup asked for the branch lane/retained, and this cleanup did not delete it" in note
    assert target.is_dir()


def test_kept_branch_recovery_commands_do_not_embed_shell_metacharacters(tmp_path, monkeypatch):
    target = tmp_path / "kept folder; ' & $(x)\nnext"
    monkeypatch.setattr(cli, "_git_write", lambda *args: (1, "", "refused"))
    monkeypatch.setattr(cli, "_lane_entry_present", lambda path: True)
    monkeypatch.setattr(cli, "_lane_by_hand", lambda folder, advice: advice)  # no such folder exists to look into
    monkeypatch.setattr(cli, "_git", _no_registration)
    monkeypatch.setattr(cli, "_git", _after_owned_checkout(tmp_path, target, "recover-me", cli._git))
    note = cli._cleanup_failed_provision(
        SimpleNamespace(root=tmp_path),
        lane_id="recover-me",
        base_sha="a" * 40,
        created_path=target,
        cleanup_branch=True,
    )
    assert "\n" not in note
    assert cli.pc.line(str(target)) in note
    assert cli.pc.shown(str(target), cli.pc.PATH_SHOWN_MAX_CHARACTERS) in note
    assert '"lane/recover-me"' in note
    commands = [piece for index, piece in enumerate(note.split("`")) if index % 2]
    assert commands == [
        "git -C <repo> worktree list --porcelain",
        "git -C <repo> worktree unlock -- <folder>",
        "git -C <folder> status --short --ignored --untracked-files=all",
        "git -C <repo> -c status.showUntrackedFiles=all worktree remove -- <folder>",
        "git -C <repo> worktree list --porcelain",  # #848: the branch steps wait for a listing without the checkout
        "git -C <repo> rev-parse --verify refs/heads/<branch>",
        "git -C <repo> branch -D -- <branch>",
        "git -C <repo> branch -d -- <branch>",
        # the store's own folder can be written safely, so that check is ready to run as printed
        f"git -C {shlex.quote(str(tmp_path))} branch --contains " + "a" * 40,
    ]
    assert "not a ready command" in note


@pytest.mark.parametrize(
    "failure",
    [
        "timeout", "unreaped-timeout", "reap-oserror", "wait-oserror", "count-fails", "fast", "timeout-text",
        "verify-timeout",
    ],
)
def test_assignment_add_timeout_keeps_checkout_and_branch(tmp_path, monkeypatch, capsys, failure):
    import contextlib
    import subprocess

    target = tmp_path / "checkout ; & $"
    store = SimpleNamespace(
        root=tmp_path,
        load_config=lambda: {"agents": ["lead", "dev"]},
        current_epoch=lambda: 0,
        _config_lock=contextlib.nullcontext,
    )
    state = {"branch": False, "registered": False}
    writes = []
    monkeypatch.setattr(cli, "_get_store", lambda args: store)
    monkeypatch.setattr(
        cli,
        "_load_domain_registry",
        lambda store: SimpleNamespace(
            data={"domains": {"core": {}}},
            registry_hash="a" * 64,
        ),
    )
    monkeypatch.setattr(cli, "_lane_resolve", lambda store, ref: "a" * 40)
    monkeypatch.setattr(cli, "_lane_assignment_fingerprint", lambda store: ())
    monkeypatch.setattr(cli, "_prepare_worktrees_root", lambda store, configured: tmp_path)
    monkeypatch.setattr(cli, "_mint_worktree_path", lambda *args: target)
    monkeypatch.setattr(cli.lane_mod, "load_lanes", lambda store: {"lanes": {}})
    saved = []
    monkeypatch.setattr(cli.lane_mod, "save_lanes", lambda *args: saved.append(args))

    def read(root, argv, **_options):
        if argv == ["worktree", "list", "--porcelain", "-z"]:
            listing = f"worktree {tmp_path.as_posix()}\0HEAD {'a' * 40}\0\0"
            if state["registered"]:
                listing += f"worktree {target.as_posix()}\0branch refs/heads/lane/slow\0\0"
            return 0, listing
        if argv == ["config", "--show-origin", "--get-regexp", r"^includeif\.onbranch:"]:  # #797: none
            return 1, ""
        if argv == ["config", "--bool", "--get", "core.ignoreStat"]:  # #797: read before anything is created
            return 1, ""  # not set
        if argv == ["symbolic-ref", "-q", "refs/heads/lane/slow"]:  # #848: a link counts as taken
            return 1, ""
        assert argv == ["rev-parse", "--verify", "refs/heads/lane/slow^{commit}"]
        return (0, "a" * 40) if state["branch"] else (1, "")

    class TimedOutGit:
        calls = 0

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1 or failure in {"unreaped-timeout", "wait-oserror"}:
                raise subprocess.TimeoutExpired("git", timeout)
            if failure == "reap-oserror":
                raise OSError("simulated pipe failure")
            return "", ""

        def kill(self):
            pass

        def wait(self, timeout=None):
            if failure == "wait-oserror":
                raise OSError("simulated wait failure")
            return -9

    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: TimedOutGit())
    real_write = cli._git_write

    def write(root, argv):
        writes.append(argv)
        if argv[:2] == ["worktree", "add"]:
            state["branch"] = True
            if failure == "fast":
                raise cli.GitWriteError("fast add failure")
            target.mkdir()
            (target / "tracked.txt").write_bytes(b"base\n")
            state["registered"] = True
            if failure == "timeout-text":
                raise cli.GitWriteError("mutating git timed out in unrelated diagnostic text")
            if failure == "verify-timeout":
                return 0, "", ""
            if failure == "count-fails":  # #920: Git's Windows job, whose live count cannot be read after the time-out
                from _git_job_fake import FakeWorld

                from agenttalk import git_job

                with pytest.MonkeyPatch.context() as patch:
                    FakeWorld().install(patch, (("timeout",), ("return", "", "")))
                    patch.setattr(git_job.GitJob, "count_after_stop", lambda job, deadline: 1 / 0)
                    return real_write(root, argv, timeout=0.01)
            return real_write(root, argv, timeout=0.01)
        if argv[:2] == ["worktree", "remove"]:
            (target / "tracked.txt").unlink()
            target.rmdir()
            state["registered"] = False
        else:
            assert argv == ["branch", "-D", "--", "lane/slow"]
            state["branch"] = False
        return 0, "", ""

    def verify(*args, **kwargs):
        try:
            raise subprocess.TimeoutExpired("verification", 1)
        except subprocess.TimeoutExpired as exc:
            raise cli.GitWriteError("verification failed") from exc

    monkeypatch.setattr(cli, "_git", read)
    monkeypatch.setattr(cli, "_git_write", write)
    monkeypatch.setattr(cli, "_verify_lane_worktree", verify)
    args = SimpleNamespace(
        lane_cmd="assign",
        id="slow",
        actor="lead",
        assignee="dev",
        domain="core",
        base="main",
        target="main",
        path=["src/"],
        force=False,
        notes=None,
    )
    assert cli.cmd_lane(args) == 2
    error = capsys.readouterr().err
    assert saved == []
    if failure in {"timeout", "unreaped-timeout", "reap-oserror", "wait-oserror", "count-fails"}:
        assert len(writes) == 1
        assert state == {"branch": True, "registered": True}
        assert (target / "tracked.txt").read_bytes() == b"base\n"
        # #848: the same keep-and-print message as any failure, after a wait for a hook that may still run
        assert "setup timed out; wait until no hook or checkout runs in " + cli.pc.line(str(target)) in error
        assert "cannot tell" in error and "removing it deletes ignored files" in error and "--force" not in error
        assert "git -C <folder> status --short --ignored --untracked-files=all" in error
        assert "git -C <repo> -c status.showUntrackedFiles=all worktree remove -- <folder>" in error
        assert "git -C <repo> branch -d -- <branch>" in error
        assert "not a ready command" in error
        unlock = "`git -C <repo> worktree unlock -- <folder>`"
        assert "if its record says locked and nothing runs in it, run " + unlock in error
    else:  # #848: a failure that is no time-out keeps both too, with the printed steps
        assert len(writes) == 1 and state["branch"] is True and (failure == "fast") != target.is_dir()
        assert "hook or checkout may still be running" not in error
        assert "branch kept: the setup failed after Git's add ran, so nothing was removed" in error


def _timeout_note(monkeypatch, root, target, *, timed_out=True, lane_id="ours", read=None):
    """The undo's note for `target`, with every Git write refused as a test failure (the undo never writes)."""
    monkeypatch.setattr(cli, "_git_write", lambda *args, **kwargs: pytest.fail("the undo must not write to Git"))
    if read is not None:
        monkeypatch.setattr(cli, "_git", read)
    return cli._cleanup_failed_provision(
        SimpleNamespace(root=root), lane_id=lane_id, base_sha="a" * 40, created_path=target, cleanup_branch=True,
        add_timed_out=timed_out,
    )


# #848 (review round 1): a timed-out add goes through the same presence check and the same keep-and-print message as
# every other failure, after a wait for a hook or checkout that may still run. The old timeout-only advice (a status
# without ignored files, "an empty status allows removal", a forced removal, deleting index.lock) is gone; only the
# index rebuild and the write-back of missing files stay, both for a stopped setup only. These replace the six that
# checked the old advice.
@pytest.mark.parametrize("present", [False, True])
@pytest.mark.parametrize("record", ["locked", "unlocked", "unreadable"])
def test_timeout_always_prints_conditional_unlock_and_never_mutates(tmp_path, monkeypatch, present, record):
    target = tmp_path / "checkout ; & $"
    if present:
        target.mkdir()
        (target / "precious.txt").write_bytes(b"keep these bytes")
    listing = f"worktree {target.as_posix()}\0branch refs/heads/lane/ours\0"
    listing += "locked initializing\0\0" if record == "locked" else "\0"
    captured, real_cmds = [], cli.pc.cmds

    def capture(templates, **values):
        result = real_cmds(templates, **values)
        if list(templates) != CONTAINS_TEMPLATES:
            captured.append((templates, values, result))
        return result

    monkeypatch.setattr(cli.pc, "cmds", capture)
    read = (lambda *args: (-1, "")) if record == "unreadable" else (lambda *args: (0, listing))
    note = _timeout_note(monkeypatch, tmp_path, target, read=read)
    assert target.exists() == present
    if present:
        assert (target / "precious.txt").read_bytes() == b"keep these bytes"
    if not present and record == "unreadable":  # no folder and no branch Git can show: nothing left to talk about
        assert note is None and captured == []
        return
    assert len(captured) == 1
    templates, values, (commands, _) = captured[0]
    assert templates == [
        "git -C {repo} worktree list --porcelain",
        "git -C {repo} worktree unlock -- {folder}",
        "git -C {folder} status --short --ignored --untracked-files=all",
        "git -C {folder} reset --mixed HEAD",
        "git -C {folder} checkout-index -a",
        "git -C {repo} -c status.showUntrackedFiles=all worktree remove -- {folder}",
        "git -C {repo} rev-parse --verify refs/heads/{branch}",
        "git -C {repo} branch -D -- {branch}",
        "git -C {repo} branch -d -- {branch}",
    ]
    assert values["folder"] == str(target) and values["branch"] == "lane/ours"
    wait = "branch kept: setup timed out; wait until no hook or checkout runs in "
    assert note.startswith(wait + cli.pc.line(str(target)))
    assert "if its record says locked and nothing runs in it, run" in note
    assert all(f"`{command}`" in note for command in commands)
    assert note.index(f"`{commands[0]}`") < note.index(f"`{commands[1]}`") < note.index(f"`{commands[2]}`")
    assert len(note.splitlines()) == 1


def test_timeout_index_repair_is_conditional_and_content_safe(tmp_path, monkeypatch):
    target = tmp_path / "checkout"
    target.mkdir()
    timed_out = _timeout_note(monkeypatch, tmp_path, target)
    other = _timeout_note(monkeypatch, tmp_path, target, timed_out=False)
    printed = timed_out.split("`")[1::2]
    reset = next(command for command in printed if command.endswith("reset --mixed HEAD"))
    condition = "if that shows staged deletions (D in the first column) of files that are there"
    assert condition in timed_out and timed_out.index(condition) < timed_out.index(f"`{reset}`")
    assert "rebuilds only the index" in timed_out
    restore = next(command for command in printed if command.endswith("checkout-index -a"))
    missing = "if status then shows files as missing ( D), "
    assert timed_out.index(f"`{reset}`") < timed_out.index(missing) < timed_out.index(f"`{restore}`")
    assert "writes back only those and leaves each file that is there" in timed_out
    assert all(
        word not in command for command in printed for word in ("--hard", "--force", " clean", " -f", "--all")
    )
    for repair in ("reset --mixed", "checkout-index", condition, missing):  # the repair is only for a stopped setup
        assert repair not in other


def test_timeout_note_explains_how_to_check_recovery_conditions(tmp_path, monkeypatch):
    target = tmp_path / "checkout ; & $"
    target.mkdir()
    note = _timeout_note(monkeypatch, tmp_path, target)
    assert "which lists each checkout with its branch" in note
    assert "If it lists a checkout at " + cli.pc.line(str(target)) in note
    assert "if its record says locked and nothing runs in it" in note
    assert "which also lists ignored files" in note and "removing it deletes ignored files" in note
    assert "cannot tell whether they are this setup's" in note and "a new lane id works at once" in note
    assert "succeeds and lists no checkout on the branch lane/ours, run" in note
    assert len(note.splitlines()) == 1


@pytest.mark.parametrize("timed_out", [False, True])
def test_recovery_deletes_unmerged_base_only_after_the_printed_tip_check(tmp_path, monkeypatch, timed_out):
    target = tmp_path / "checkout"
    target.mkdir()
    note = _timeout_note(monkeypatch, tmp_path, target, timed_out=timed_out, lane_id="retained")
    printed = note.split("`")[1::2]
    repo = shlex.quote(str(tmp_path))
    assert printed[-4:-1] == [
        f"git -C {repo} rev-parse --verify refs/heads/lane/retained",
        f"git -C {repo} branch -D -- lane/retained",
        f"git -C {repo} branch -d -- lane/retained",
    ]
    assert "only if it succeeds and prints exactly " + "a" * 40 in note
    assert "otherwise use" in note and "stays available by its id until Git's clean-up" in note


def test_timeout_offers_no_forced_removal_no_overwrite_and_no_lock_file_deletion(tmp_path, monkeypatch):
    target = tmp_path / "checkout"
    target.mkdir()
    note = _timeout_note(monkeypatch, tmp_path, target, lane_id="retained")
    assert "--force" not in note and "index.lock" not in note
    assert [c for c in note.split("`")[1::2] if "checkout-index" in c] == [
        f"git -C {shlex.quote(str(target))} checkout-index -a"  # without -f it never replaces a file that is there
    ]


@pytest.mark.parametrize("relative", [True, False], ids=["relative-root", "absolute-control"])
def test_timeout_recovery_uses_one_store_root_folder_from_a_subfolder(tmp_path, monkeypatch, relative):
    root = tmp_path / "repo"
    cwd = root / "subfolder"
    cwd.mkdir(parents=True)
    monkeypatch.chdir(cwd)
    # Older or hand-made records may still contain a relative checkout path.
    # Assignment now makes it absolute before minting, so build that input directly.
    raw = Path("managed") / "relative-timeout-aaaaaaaaaaaa-legacy"
    assert not raw.is_absolute()
    actual, decoy = root / raw, cwd / raw
    assert actual != decoy
    for folder, content in [(actual, b"actual unfinished work"), (decoy, b"decoy unfinished work")]:
        folder.mkdir(parents=True)
        (folder / "precious.txt").write_bytes(content)
    monkeypatch.setattr(cli, "_git", lambda *args, **kwargs: pytest.fail("a present folder needs no Git read"))
    note = _timeout_note(monkeypatch, root, raw if relative else actual, lane_id="relative-timeout")
    assert "wait until no hook or checkout runs in " + cli.pc.line(str(actual)) in note
    folder_steps = [command for command in note.split("`")[1::2] if f"-C {shlex.quote(str(actual))} " in command]
    assert len(folder_steps) == 3  # the status and the two repairs run in the checkout itself
    assert note.count(f"-- {shlex.quote(str(actual))}") == 2  # unlock and remove name it too
    assert str(decoy) not in note and cli.pc.line(str(decoy)) not in note
    assert (actual / "precious.txt").read_bytes() == b"actual unfinished work"
    assert (decoy / "precious.txt").read_bytes() == b"decoy unfinished work"
