"""#848 (the maintainers' D1', D3, 2026-12-27): once Git's add has run, a failed `lane assign` removes nothing and
deletes no branch. A look taken after the add cannot tell this run's checkout from one another store made at the same
folder, so the person decides: the message prints the exact steps, which work when run as printed."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import cli, lanes
from agenttalk.store import Store
from test_lanes import _786_assign_args, _branch, _commit, _git_rc, _lane_branch_present, _repo, _run_raw

SPACED = ".worktrees/with space"


def _assign(root, base, lane_id="race", wt_root=SPACED):
    return _run_raw(
        [
            "lane",
            "assign",
            "--id",
            lane_id,
            "--from",
            "lead",
            "--assignee",
            "dev",
            "--domain",
            "core",
            "--base",
            base,
            "--target",
            _branch(root),
            "--path",
            "src/core",
            "--worktrees-root",
            str(root / wt_root),
        ],
        root,
    )


def _note(err: str) -> str:
    return next(line for line in err.splitlines() if "cleanup note:" in line)


def _record_writes(monkeypatch, after_add=True):
    """Every Git write after the add (or every one, `after_add=False`), as argv lists."""
    calls, seen_add, real = [], [not after_add], cli._git_write

    def write(git_root, argv, **kwargs):
        if seen_add[0]:
            calls.append(list(argv))
        if argv[:3] == ["worktree", "add", "-b"]:
            seen_add[0] = True
        return real(git_root, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", write)
    return calls


def _no_removal(calls):
    assert not [c for c in calls if c[:2] == ["worktree", "remove"] or c[:1] == ["branch"]], calls


def _fail_verification(monkeypatch):
    def verify(store, lane, **kwargs):
        raise cli.lane_mod.LaneError("injected verification failure")

    monkeypatch.setattr(cli, "_verify_lane_worktree", verify)


# Every command the steps may print, by what it does; a printed command that is none of these fails the run below.
_STEPS = {
    "listing": "worktree list --porcelain",
    "unlock": "worktree unlock --",
    "status": "status --short --ignored --untracked-files=all",
    "remove": "worktree remove --",
    "tip": "rev-parse --verify",
    "force-delete": "branch -D --",
    "delete": "branch -d --",
    "contains": "branch --contains",
}


def _shell(command: str) -> subprocess.CompletedProcess:
    """`command` exactly as printed, in the shell the message names: PowerShell on Windows, a POSIX shell elsewhere."""
    if os.name == "nt":
        argv = [shutil.which("pwsh") or "powershell", "-NoProfile", "-NonInteractive", "-Command", command]
    else:
        argv = ["sh", "-c", command]
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8")


def _run_steps(note: str, root: Path, folder: Path, lane_id: str, base: str) -> None:
    """The printed steps, each command copied out of the note and run as printed, in the order the note gives."""
    assert "ready commands use PowerShell or POSIX quoting" in note and "not a ready command" not in note
    printed = note.split("`")[1::2]
    named = {key: next((c for c in printed if fragment in c), None) for key, fragment in _STEPS.items()}
    assert all(any(fragment in c for fragment in _STEPS.values()) for c in printed), printed

    def run(key):
        result = _shell(named[key])
        assert result.returncode == 0, (named[key], result.stdout, result.stderr)
        return result.stdout

    def listed():
        records = [r.split("\n") for r in run("listing").replace("\r\n", "\n").split("\n\n") if r.strip()]
        return {Path(r[0][9:]): r[1:] for r in records if r[0].startswith("worktree ")}

    if (record := listed().get(folder)) is not None:  # "If it lists a checkout at the folder"
        if any(field.startswith("locked") for field in record):
            run("unlock")
        assert run("status") == ""  # clean, with ignored files shown too
        run("remove")
    assert not any(f"branch refs/heads/lane/{lane_id}" in fields for fields in listed().values())
    chosen = "force-delete" if run("tip").strip() == base else "delete"
    run(chosen)
    run("contains")
    assert not folder.exists() and not _lane_branch_present(root, lane_id)


def test_848_replacement_between_the_add_and_the_first_look_is_kept(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    (root / ".git" / "info").mkdir(exist_ok=True)
    (root / ".git" / "info" / "exclude").write_text(".env\n", encoding="utf-8")
    other = tmp_path.parent / (tmp_path.name + "-other")
    assert _git_rc(root, "worktree", "add", "--detach", str(other), base).returncode == 0
    Store(other).init(["lead", "dev"])
    moved = tmp_path.parent / (tmp_path.name + "-moved")
    real, calls, folder = cli._git_write, [], []

    def write(git_root, argv, **kwargs):
        result = real(git_root, argv, **kwargs)
        if argv[:3] != ["worktree", "add", "-b"]:
            calls.append(list(argv))
            return result
        folder.append(Path(argv[5]))  # the real add ran; before agenttalk looks, another store takes the folder
        assert _git_rc(root, "worktree", "move", "--", argv[5], str(moved)).returncode == 0
        assert _git_rc(moved, "switch", "--detach").returncode == 0
        assert _git_rc(other, "worktree", "add", "--", argv[5], "lane/race").returncode == 0
        (folder[0] / ".env").write_text("other store's secret\n", encoding="utf-8")
        return result

    monkeypatch.setattr(cli, "_git_write", write)
    _fail_verification(monkeypatch)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    error = capsys.readouterr().err
    _no_removal(calls)
    assert (folder[0] / ".env").read_text(encoding="utf-8") == "other store's secret\n" and moved.is_dir()
    assert _lane_branch_present(root, "race") and "cannot tell" in error


def test_failed_verification_keeps_replacement_checkout_from_other_store(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    other = tmp_path.parent / (tmp_path.name + "-other")
    assert _git_rc(root, "worktree", "add", "--detach", str(other), base).returncode == 0
    Store(other).init(["lead", "dev"])
    moved, target = root / "original checkout moved", []

    def verify(store, lane, **kwargs):
        checkout = Path(lane["worktree_path"])
        target.append(checkout)
        assert _git_rc(root, "worktree", "move", "--", str(checkout), str(moved)).returncode == 0
        assert _git_rc(moved, "switch", "--detach").returncode == 0
        assert _git_rc(other, "worktree", "add", "--", str(checkout), "lane/race").returncode == 0
        raise cli.lane_mod.LaneError("injected verification failure")

    monkeypatch.setattr(cli, "_verify_lane_worktree", verify)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    error = capsys.readouterr().err
    assert target and target[0].is_dir() and moved.is_dir() and _lane_branch_present(root, "race")
    assert "race" not in lanes.load_lanes(Store(root))["lanes"]
    assert "branch kept:" in error and "not recorded" in error and "may belong to another lane or store" in error
    assert "worktree remove" in error and "branch -d" in error and "a new lane id" in error


def test_failed_add_keeps_checkout_created_by_other_store(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    other = tmp_path.parent / (tmp_path.name + "-other")
    assert _git_rc(root, "worktree", "add", "--detach", str(other), base).returncode == 0
    Store(other).init(["lead", "dev"])
    real, planned = cli._git_write, []

    def write(git_root, argv, **kwargs):
        if argv[:3] == ["worktree", "add", "-b"]:
            planned.append(Path(argv[5]))
            assert _git_rc(other, *argv).returncode == 0  # the other store's add wins the folder and the branch
            return 1, "", "injected concurrent add failure"
        return real(git_root, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", write)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    error = capsys.readouterr().err
    assert planned and planned[0].is_dir() and _lane_branch_present(root, "race")
    assert str(planned[0]) in error and "lane/race" in error and "may belong to another lane or store" in error


def test_848_gap_race_keeps_the_other_stores_branch_and_the_printed_steps_clear_it(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    real, planned = cli._git_write, []

    def write(git_root, argv, **kwargs):
        if argv[:3] == ["worktree", "add", "-b"]:
            planned.append(Path(argv[5]))
            assert _git_rc(root, "branch", "lane/race", base).returncode == 0  # another store's branch, no folder
            return 128, "", "fatal: a branch named 'lane/race' already exists"
        return real(git_root, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", write)
    calls = _record_writes(monkeypatch, after_add=True)
    assert _assign(root, base) == 2
    note = _note(capsys.readouterr().err)
    assert _lane_branch_present(root, "race") and "lane/race" in note and not planned[0].exists()
    assert "lists no checkout on the branch lane/race, run" in note  # the branch step hangs on the listing alone
    _no_removal(calls)
    _run_steps(note, root, planned[0], "race", base)  # the listing shows no checkout, so no folder step is needed
    monkeypatch.undo()
    assert _assign(root, base) == 0


def _timed_out(exc_text):
    try:
        raise subprocess.TimeoutExpired("git", 1)
    except subprocess.TimeoutExpired as exc:
        raise cli.GitWriteError(exc_text) from exc


def test_848_a_timed_out_add_keeps_and_prints_the_same_steps_as_any_failure(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    real, planned = cli._git_write, []

    def write(git_root, argv, **kwargs):
        if argv[:3] == ["worktree", "add", "-b"]:
            assert real(git_root, argv, **kwargs)[0] == 0
            planned.append(Path(argv[5]))
            assert _git_rc(root, "worktree", "lock", "--reason", "initializing", "--", argv[5]).returncode == 0
            _timed_out("injected add timeout")
        return real(git_root, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", write)
    calls = _record_writes(monkeypatch)
    assert _assign(root, base) == 2
    note = _note(capsys.readouterr().err)
    _no_removal(calls)
    assert "setup timed out" in note and "cannot tell" in note and "a new lane id" in note
    assert "--ignored" in note and "removing it deletes ignored files" in note and "--force" not in note
    _run_steps(note, root, planned[0], "race", base)
    monkeypatch.undo()
    assert _assign(root, base) == 0


def test_848_a_timed_out_add_that_made_nothing_prints_no_note(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)

    def write(git_root, argv, **kwargs):
        _timed_out("injected add timeout before anything was made")

    monkeypatch.setattr(cli, "_git_write", write)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    error = capsys.readouterr().err
    assert "injected add timeout" in error and "cleanup note" not in error and "kept" not in error


def test_848_a_failed_add_that_left_nothing_does_not_talk_about_leftovers(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    monkeypatch.setattr(cli, "_git_write", lambda *a, **k: (1, "", "injected add failure"))
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    error = capsys.readouterr().err
    assert "injected add failure" in error and "cleanup note" not in error and "kept" not in error


def test_848_d3_a_failed_post_checkout_hook_is_kept_and_the_printed_steps_remove_it(tmp_path, capsys):
    root, base = _repo(tmp_path)
    hook = root / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    assert _assign(root, base) == 2
    note = _note(capsys.readouterr().err)
    (folder,) = (root / SPACED).glob("race-*")
    assert _lane_branch_present(root, "race")
    hook.unlink()
    _run_steps(note, root, folder, "race", base)


def test_848_a_plain_failure_after_the_add_is_kept_and_the_printed_steps_remove_it(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    _fail_verification(monkeypatch)
    calls = _record_writes(monkeypatch)
    assert _assign(root, base) == 2
    note = _note(capsys.readouterr().err)
    (folder,) = (root / SPACED).glob("race-*")
    _no_removal(calls)
    assert "cannot tell" in note and "look first" in note and "a new lane id" in note
    _run_steps(note, root, folder, "race", base)
    monkeypatch.undo()
    assert _assign(root, base) == 0  # once the steps ran, the same id works again


def test_848_the_kept_checkout_is_still_listed_by_lane_gc(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    _fail_verification(monkeypatch)
    assert _assign(root, base) == 2
    (folder,) = (root / SPACED).glob("race-*")
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--json"], root) == 0
    item = next(i for i in json.loads(capsys.readouterr().out)["items"] if i["lane_id"] == "race")
    assert Path(item["worktree"]) == folder and item["status"] == "orphaned"
    assert item["worktree_remove_safe"] is False and "no lane record" in item["worktree_reason"]


def _failing_save(monkeypatch, *, write_first=False, unreadable=False):
    real_save, real_load, failed = lanes.save_lanes, lanes.load_lanes, []

    def save(store, data):
        if write_first:
            real_save(store, data)
        failed.append(True)
        raise OSError("injected save failure")

    def load(store):
        if failed and unreadable:
            raise lanes.LaneError("injected unreadable lane list")
        return real_load(store)

    monkeypatch.setattr(lanes, "save_lanes", save)
    monkeypatch.setattr(lanes, "load_lanes", load)


def test_848_a_save_that_fails_before_the_rename_keeps_and_prints_the_steps(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    _failing_save(monkeypatch)
    calls = _record_writes(monkeypatch)
    assert _assign(root, base) == 2
    error = capsys.readouterr().err
    _no_removal(calls)
    monkeypatch.undo()
    assert "injected save failure" in error and "is not recorded" in error
    assert "race" not in lanes.load_lanes(Store(root))["lanes"]
    (folder,) = (root / SPACED).glob("race-*")
    _run_steps(_note(error), root, folder, "race", base)


def test_848_a_save_that_errs_after_the_rename_is_recorded_and_removes_nothing(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    _failing_save(monkeypatch, write_first=True)
    calls = _record_writes(monkeypatch)
    assert _assign(root, base) == 2
    error = capsys.readouterr().err
    _no_removal(calls)
    monkeypatch.undo()
    assert "injected save failure" in error and "is recorded" in error and "lane status" in error
    assert "cleanup note" not in error and "worktree remove" not in error
    (folder,) = (root / SPACED).glob("race-*")
    assert lanes.load_lanes(Store(root))["lanes"]["race"]["worktree_path"] == str(folder)


def test_848_a_save_failure_whose_read_back_fails_is_unknown_and_removes_nothing(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    _failing_save(monkeypatch, unreadable=True)
    calls = _record_writes(monkeypatch)
    assert _assign(root, base) == 2
    error = capsys.readouterr().err
    _no_removal(calls)
    assert "unknown" in error and "injected unreadable lane list" in error
    assert "cleanup note" not in error and "worktree remove" not in error
    assert len(list((root / SPACED).glob("race-*"))) == 1 and _lane_branch_present(root, "race")


def test_848_a_symbolic_lane_branch_name_is_refused_before_any_write(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    assert _git_rc(root, "symbolic-ref", "refs/heads/lane/race", "refs/heads/elsewhere").returncode == 0
    calls = _record_writes(monkeypatch, after_add=False)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    assert "already exists" in capsys.readouterr().err and not calls
    assert _git_rc(root, "rev-parse", "--verify", "refs/heads/elsewhere").returncode != 0


def test_848_a_dangling_link_at_the_planned_folder_is_refused_before_any_write(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    planned, gone = root / ".worktrees" / "race-planned", tmp_path / "gone"
    planned.parent.mkdir()
    (planned.parent / cli.lane_mod.WORKTREE_MARKER_FILENAME).write_text("agenttalk managed worktrees\n")
    gone.mkdir()
    if os.name == "nt":
        if subprocess.run(["cmd", "/c", "mklink", "/J", str(planned), str(gone)], capture_output=True).returncode:
            pytest.skip("this machine does not allow a junction here")
    else:
        os.symlink(gone, planned, target_is_directory=True)
    gone.rmdir()
    monkeypatch.setattr(cli, "_mint_worktree_path", lambda *a: planned)
    calls = _record_writes(monkeypatch, after_add=False)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    assert "planned worktree path already exists" in capsys.readouterr().err and not calls


# The two undo tests the maintainers named the proof of 1b (from the #842/#856 branch, 2026-12-28 01:37Z): a real
# post-checkout hook writes an ignored file, then fails; the undo keeps it. (Their last check there, that the message
# names the file, belongs to #842 and stays with that unit.)


def _failing_hook(root: Path, body: str) -> None:
    hook = root / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(parents=True, exist_ok=True)
    python = Path(sys.executable).as_posix()
    hook.write_text(f'#!/bin/sh\n"{python}" -c "{body}; import sys; sys.exit(1)"\n', encoding="utf-8", newline="\n")
    hook.chmod(0o755)


@pytest.mark.parametrize("made", ["nested/.git/.env", "nested/.git/settings.local", ".env", "settings.local"])
def test_856_the_rollback_of_a_failed_assign_keeps_files_a_hook_made_that_git_does_not_list(tmp_path, capsys, made):
    root, base = _repo(tmp_path)
    (root / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (root / ".git" / "info" / "exclude").write_text(".env\n*.local\n", encoding="utf-8")
    _failing_hook(
        root,
        f"from pathlib import Path; p = Path('{made}'); p.parent.mkdir(parents=True, "
        "exist_ok=True); p.write_text('secret')",
    )
    assert _assign(root, base, "hooked", ".worktrees") == 2
    kept = list((root / ".worktrees").glob(f"hooked-*/{made}"))
    assert kept, capsys.readouterr().err
    assert kept[0].read_text(encoding="utf-8") == "secret"


@pytest.mark.parametrize("carrier", ["home-excludes-file", "committed-gitignore"])
def test_842_addendum_the_failed_assign_undo_keeps_a_new_ignored_file(tmp_path, monkeypatch, capsys, carrier):
    root, base = _repo(tmp_path)
    if carrier == "home-excludes-file":
        home = tmp_path / "home"
        home.mkdir()
        (home / "global-excludes").write_text("*\n", encoding="utf-8")
        (home / ".gitconfig").write_text(
            f"[core]\n\texcludesFile = {(home / 'global-excludes').as_posix()}\n", encoding="utf-8"
        )
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    else:
        base = _commit(root, ".gitignore", ".agenttalk/\n.worktrees/\n*.log\n")
    _failing_hook(root, "from pathlib import Path; Path('experiment-notes.log').write_text('only copy')")
    assert _assign(root, base, "hooked", ".worktrees") == 2
    kept = list((root / ".worktrees").glob("hooked-*/experiment-notes.log"))
    assert kept, capsys.readouterr().err
    assert kept[0].read_text(encoding="utf-8") == "only copy"


# ------------------------------------------------------------------------ the maintainers' read at f9a484c4 (repairs)


def _forced_reassign_whose_save_fails(tmp_path, monkeypatch, capsys) -> tuple[Path, dict, str]:
    root, base = _repo(tmp_path)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 0
    earlier = lanes.load_lanes(Store(root))["lanes"]["race"]  # still active; its checkout and branch are cleared
    assert _git_rc(root, "worktree", "remove", "--force", "--", earlier["worktree_path"]).returncode == 0
    assert _git_rc(root, "branch", "-D", "lane/race").returncode == 0
    _failing_save(monkeypatch)
    assert _run_raw([*_786_assign_args(root, base, "race"), "--force"], root) == 2
    captured = capsys.readouterr()
    monkeypatch.undo()
    return root, earlier, captured.out + captured.err


def test_848_a_failed_save_of_a_forced_reassign_names_the_earlier_assignment(tmp_path, monkeypatch, capsys):
    """Repair 1: the earlier assignment is still recorded, so the text never says that the lane is not recorded."""
    root, earlier, error = _forced_reassign_whose_save_fails(tmp_path, monkeypatch, capsys)
    assert "the replacement was not saved. Check `lane status` for the earlier assignment" in error, error
    assert "lane race is not recorded" not in error, error
    assert lanes.load_lanes(Store(root))["lanes"]["race"] == earlier


def test_848_the_whole_output_of_a_failed_forced_reassign_fits_the_earlier_record(tmp_path, monkeypatch, capsys):
    """The maintainers' read of 1b: the earlier assignment still on disk records the lane, and so its branch
    lane/race, so the clean-up advice never says that no lane records them; it says to check earlier assignments."""
    root, earlier, output = _forced_reassign_whose_save_fails(tmp_path, monkeypatch, capsys)
    assert lanes.load_lanes(Store(root))["lanes"]["race"] == earlier and lanes.lane_branch("race") == "lane/race"
    for wrong in ("no lane records", "lane race is not recorded", "not recorded by any lane"):
        assert wrong not in output, output
    assert "This attempt did not record the checkout or branch. Check earlier assignments before deleting either." in (
        output
    ), output


def test_848_a_timed_out_add_says_when_git_cannot_say_whether_the_branch_exists(tmp_path, monkeypatch, capsys):
    """Repair 2: no folder, and Git cannot answer for the branch: the note says that this is not known."""
    root, base = _repo(tmp_path)
    real_git = cli._git

    def git(git_root, argv, **kwargs):
        if any("refs/heads/lane/race" in part for part in argv):
            return -1, ""
        return real_git(git_root, argv, **kwargs)

    def write(git_root, argv, **kwargs):
        _timed_out("injected add timeout before anything was made")

    monkeypatch.setattr(cli, "_git", git)
    monkeypatch.setattr(cli, "_git_write", write)
    assert _run_raw(_786_assign_args(root, base, "race"), root) == 2
    note = _note(capsys.readouterr().err)
    assert "setup timed out" in note and "whether the branch" in note and "is not known" in note, note


def test_848_the_note_names_powershell_and_when_a_new_lane_id_helps(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    _failing_save(monkeypatch)
    assert _assign(root, base) == 2
    note = _note(capsys.readouterr().err)
    assert "On Windows, use PowerShell." in note, note
    assert "a new lane id helps only once the cause of the failure is gone" in note, note
    assert "works at once" not in note, note
