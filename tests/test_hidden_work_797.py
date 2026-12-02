"""#797 round 2: the checks that remained open on master. Real Git in throwaway repositories.

- Acceptance reads a live project checkout with `git status`, which a file-system monitor named in the project's own
  Git settings (`core.fsmonitor`) can answer for: a monitor that says "nothing changed" hides a real edit, and Git
  runs that program while it reads. The status read now turns the monitor and the untracked cache off.
- A lane's checkout check (`lane deliver`, `lane check`, the candidate search, gc) used a plain `git status`: an edit
  hidden behind assume-unchanged or skip-worktree, or behind a lying monitor, passed it. It now uses the same fixed
  status settings and the hidden-index check acceptance and close use.
- `lane assign` refuses a repository with `core.ignoreStat` on (or a value Git cannot read): Git would mark every file
  of the new checkout assume-unchanged, so edits there are hidden from the start.
- A legal POSIX file name that looks like a Windows drive (`C:x`) or starts with a backslash is no longer read as an
  unsafe index path on Linux and macOS; Windows still refuses both. This file runs on Windows here: the POSIX rule is
  checked with a POSIX stand-in for the path decision, and with real files on Linux and macOS (skipped on Windows,
  whose file system cannot hold such names)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import acceptance, git_index_safety, lanes
from agenttalk.store import Store
from test_lanes import _assign_worktree, _commit, _git, _repo, _run_raw, _786_assign_args


def _fresh_repo(folder: Path):
    """test_lanes._repo in a folder of its own, so files beside it (the monitor hook) stay outside the repository."""
    folder.mkdir(parents=True)
    return _repo(folder)


def _lying_monitor(root: Path, tmp_path: Path) -> Path:
    """A `core.fsmonitor` hook that always says "nothing changed", and leaves a mark each time Git runs it."""
    marks = tmp_path / "monitor-ran"
    hook = tmp_path / "fsmonitor-hook.sh"
    hook.write_bytes(f"#!/bin/sh\necho ran >> '{marks.as_posix()}'\nprintf 'tok\\000'\n".encode())
    hook.chmod(0o755)
    _git(root, "config", "core.fsmonitor", hook.as_posix())
    _git(root, "status", "--porcelain")  # Git takes the monitor's first answer here
    _git(root, "status", "--porcelain")
    return marks


def _edit_hidden_by_the_monitor(root: Path, tmp_path: Path, relative: str = "src/core/a.py") -> Path:
    marks = _lying_monitor(root, tmp_path)
    (root / relative).write_text("edited, and the monitor says nothing changed\n", encoding="utf-8")
    if _git(root, "status", "--porcelain").strip():
        pytest.skip("this Git does not use the stand-in file-system monitor")
    # The edit is really there. --no-optional-locks: this read must not rewrite the index, which would end the trap.
    assert _git(root, "--no-optional-locks", "-c", "core.fsmonitor=false", "status", "--porcelain").strip()
    return marks


# ------------------------------------------------------------------------------------------------- acceptance


def test_797_acceptance_sees_an_edit_a_lying_file_system_monitor_hides(tmp_path):
    root, revision = _fresh_repo(tmp_path / "project")
    _edit_hidden_by_the_monitor(root, tmp_path)
    with pytest.raises(acceptance.AcceptanceError, match="dirty"):
        acceptance.verify_project(root, revision)


def test_797_acceptance_never_runs_the_projects_file_system_monitor(tmp_path):
    """The monitor is a program named by the project's own settings: the acceptance read does not start it."""
    root, revision = _fresh_repo(tmp_path / "project")
    marks = _lying_monitor(root, tmp_path)
    marks.unlink()
    assert acceptance.verify_project(root, revision)["revision"] == revision
    assert not marks.exists()


def test_797_acceptance_refuses_tracked_edits_core_ignorestat_hides(tmp_path):
    """With core.ignoreStat on, Git marks the files it writes assume-unchanged and its status no longer sees edits."""
    root, revision = _fresh_repo(tmp_path / "project")
    _git(root, "config", "core.ignoreStat", "true")
    (root / "src/core/a.py").write_text("changed\n", encoding="utf-8")
    _git(root, "checkout", "--", "src/core/a.py")  # rewritten by Git with the setting on: now marked
    assert "h src/core/a.py\0" in _git(root, "ls-files", "-v", "-z")
    (root / "src/core/a.py").write_text("hidden by ignoreStat\n", encoding="utf-8")
    assert _git(root, "status", "--porcelain").strip() == ""
    with pytest.raises(acceptance.AcceptanceError, match="not verifiably clean"):
        acceptance.verify_project(root, revision)


def test_797_acceptance_fails_safely_on_a_setting_git_cannot_read(tmp_path):
    root, revision = _fresh_repo(tmp_path / "project")
    _git(root, "config", "core.ignoreStat", "maybe")
    with pytest.raises(acceptance.AcceptanceError):
        acceptance.verify_project(root, revision)


def test_797_acceptance_controls_a_clean_checkout_and_a_historical_read(tmp_path):
    """Clean passes; a historical read (live=False) never looks at the checkout, so a hidden edit does not matter."""
    root, revision = _fresh_repo(tmp_path / "project")
    assert acceptance.verify_project(root, revision)["revision"] == revision
    _edit_hidden_by_the_monitor(root, tmp_path)
    assert acceptance.verify_project(root, revision, live=False)["revision"] == revision


# ------------------------------------------------------------------------------------------------- lanes


def _delivery_ready_lane(root: Path, base: str, lane_id: str) -> Path:
    wt = Path(_assign_worktree(root, base, lane_id)["worktree_path"])
    _commit(wt, "src/core/a.py", "base\ndelivered\n")
    return wt


@pytest.mark.parametrize("hidden", ["assume-unchanged", "skip-worktree", "lying-monitor"])
def test_797_lane_deliver_refuses_a_checkout_with_hidden_tracked_edits(tmp_path, capsys, hidden):
    root, base = _fresh_repo(tmp_path / "store")
    wt = _delivery_ready_lane(root, base, "hidden")
    file = wt / "src/core/a.py"
    if hidden == "lying-monitor":
        _edit_hidden_by_the_monitor(wt, tmp_path)
    else:
        _git(wt, "update-index", f"--{hidden}", "--", "src/core/a.py")
        file.write_text("precious hidden work\n", encoding="utf-8")
        assert _git(wt, "status", "--porcelain").strip() == ""
    kept = file.read_bytes()
    capsys.readouterr()

    code = _run_raw(["lane", "deliver", "--id", "hidden", "--from", "dev"], root)

    said = capsys.readouterr()
    assert code != 0, said.out + said.err
    record = lanes.load_lanes(Store(root))["lanes"]["hidden"]
    assert record["status"] == lanes.STATUS_ACTIVE
    assert file.read_bytes() == kept and wt.is_dir()


def test_797_lane_deliver_still_delivers_a_clean_lane(tmp_path, capsys):
    """The control for the refusals above: the same lane, nothing hidden."""
    root, base = _fresh_repo(tmp_path / "store")
    _delivery_ready_lane(root, base, "clean")
    assert _run_raw(["lane", "deliver", "--id", "clean", "--from", "dev"], root) == 0
    assert lanes.load_lanes(Store(root))["lanes"]["clean"]["status"] == lanes.STATUS_DELIVERED


@pytest.mark.parametrize("value", ["true", "maybe"], ids=["on", "unreadable"])
def test_797_lane_assign_refuses_a_repository_with_core_ignorestat_on_or_unreadable(tmp_path, capsys, value):
    root, base = _fresh_repo(tmp_path / "store")
    _git(root, "config", "core.ignoreStat", value)
    capsys.readouterr()

    code = _run_raw(_786_assign_args(root, base, "stat"), root)

    err = capsys.readouterr().err
    assert code == 2, err
    assert "core.ignoreStat" in err
    assert "stat" not in (lanes.load_lanes(Store(root)).get("lanes") or {})
    assert not (root / ".worktrees").exists() or not any((root / ".worktrees").glob("stat-*"))
    assert (
        subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "refs/heads/lane/stat"], capture_output=True
        ).returncode
        != 0
    )


def test_797_lane_assign_works_with_core_ignorestat_off(tmp_path):
    root, base = _fresh_repo(tmp_path / "store")
    _git(root, "config", "core.ignoreStat", "false")
    assert _run_raw(_786_assign_args(root, base, "stat"), root) == 0


# ------------------------------------------------------------------------------------------------- POSIX names


def _posix(monkeypatch):
    """The path decision as Linux and macOS make it (this module reads `os.name`)."""
    stand_in = SimpleNamespace(name="posix", fsdecode=os.fsdecode, fsencode=os.fsencode)
    monkeypatch.setattr(git_index_safety, "os", stand_in)


@pytest.mark.parametrize("raw", [b"C:x", b"C:/x/y", b"\\leading-backslash", b"dir/\\name"])
def test_797_a_legal_posix_name_that_looks_like_a_windows_path_is_accepted_on_posix(monkeypatch, raw):
    _posix(monkeypatch)
    assert isinstance(git_index_safety._path(raw), Path)  # accepted (on Windows, Path itself splits a backslash)


@pytest.mark.parametrize("raw", [b"/absolute", b"../escape", b"a/../b", b"a//b", b"./a"])
def test_797_posix_still_refuses_absolute_and_escaping_paths(monkeypatch, raw):
    _posix(monkeypatch)
    with pytest.raises(ValueError):
        git_index_safety._path(raw)


@pytest.mark.skipif(os.name != "nt", reason="the Windows rule")
@pytest.mark.parametrize("raw", [b"C:x", b"C:/x", b"\\x", b"a:b"])
def test_797_windows_still_refuses_drive_and_rooted_names(raw):
    with pytest.raises(ValueError):
        git_index_safety._path(raw)


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot hold these file names")
def test_797_real_posix_files_named_like_windows_paths_are_safe(tmp_path):
    root, _base = _fresh_repo(tmp_path / "project")
    for name in ("C:x", "\\leading"):
        (root / name).write_text("legal on POSIX\n", encoding="utf-8")
    _git(root, "add", "--", "C:x", "\\leading")
    _git(root, "commit", "-q", "-m", "names")
    assert git_index_safety.check_hidden_index(root).state == "safe"
    _git(root, "update-index", "--skip-worktree", "--", "C:x")
    assert git_index_safety.check_hidden_index(root).state == "hidden"


# ------------------------------------------------------------------------- fix round 1: what `worktree add` reads


def _lane_traces(root: Path, lane_id: str) -> tuple[bool, str, list[str]]:
    """What a lane assignment leaves in Git and on disk: the lane branch, the registered checkouts, the folders."""
    branch = (
        subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"refs/heads/lane/{lane_id}"],
            capture_output=True,
        ).returncode
        == 0
    )
    registered = subprocess.run(
        ["git", "-C", str(root), "worktree", "list", "--porcelain"], capture_output=True, text=True
    ).stdout
    folders = sorted(p.name for p in (root / ".worktrees").iterdir()) if (root / ".worktrees").exists() else []
    return branch, registered, folders


def _assign_leaves_nothing(root: Path, base: str, capsys) -> str:
    """Runs the real `lane assign` and checks it refused and left nothing behind: no lane row, no lane branch, no new
    registered checkout, no new folder."""
    before = _lane_traces(root, "stat")
    assert before[0] is False
    capsys.readouterr()
    code = _run_raw(_786_assign_args(root, base, "stat"), root)
    err = capsys.readouterr().err
    assert code == 2, err
    assert _lane_traces(root, "stat") == before
    assert "stat" not in (lanes.load_lanes(Store(root)).get("lanes") or {})
    return err


def test_797r1_lane_assign_reads_core_ignorestat_as_worktree_add_does_when_git_config_points_elsewhere(
    tmp_path, capsys, monkeypatch
):
    """Witness (a): the repository has core.ignoreStat on, and GIT_CONFIG names a file that turns it off. GIT_CONFIG
    redirects `git config` alone; `git worktree add` still reads the repository's setting. The check now asks Git
    without GIT_CONFIG, so it sees what the checkout will get, and refuses before anything is created."""
    root, base = _fresh_repo(tmp_path / "store")
    _git(root, "config", "core.ignoreStat", "true")
    elsewhere = tmp_path / "ignorestat-off.gitconfig"
    elsewhere.write_text("[core]\n\tignoreStat = false\n", encoding="utf-8")
    with monkeypatch.context() as env:
        env.setenv("GIT_CONFIG", str(elsewhere))
        err = _assign_leaves_nothing(root, base, capsys)

    assert "core.ignoreStat is on" in err


@pytest.mark.parametrize("pattern", ["lane/**", "release/**"], ids=["lane-branches", "another-branch"])
def test_797r1_lane_assign_refuses_an_onbranch_include_before_creating_anything(tmp_path, capsys, pattern):
    """Witness (b), with no environment at all: an includeIf "onbranch:" section includes a file with core.ignoreStat
    on. The primary branch reads it unset, but the new lane branch would turn it on. What a branch that does not exist
    yet will read cannot be known, so any onbranch section is refused before anything is created."""
    root, base = _fresh_repo(tmp_path / "store")
    included = tmp_path / "ignorestat-on.gitconfig"
    included.write_text("[core]\n\tignoreStat = true\n", encoding="utf-8")
    _git(root, "config", f"includeIf.onbranch:{pattern}.path", included.as_posix())
    assert (
        subprocess.run(["git", "-C", str(root), "config", "--get", "core.ignoreStat"], capture_output=True).returncode
        == 1
    )  # the primary branch reads it unset

    err = _assign_leaves_nothing(root, base, capsys)

    assert 'includeIf "onbranch:"' in err and f"onbranch:{pattern}" in err
    assert "cannot be known before" in err and "nothing was created" in err


def test_797r1_lane_assign_refuses_when_git_cannot_say_whether_an_onbranch_include_exists(
    tmp_path, capsys, monkeypatch
):
    """Fail closed: a configuration Git cannot read (here a global file the command is pointed at) gives no answer to
    the onbranch question, and the assignment is refused for that reason, before anything is created."""
    root, base = _fresh_repo(tmp_path / "store")
    broken = tmp_path / "broken.gitconfig"
    broken.write_text("[core\n\tignoreStat = false\n", encoding="utf-8")

    with monkeypatch.context() as env:
        env.setenv("GIT_CONFIG_GLOBAL", str(broken))
        err = _assign_leaves_nothing(root, base, capsys)

    assert 'includeIf "onbranch:"' in err and "could not be checked" in err


def test_797r1_a_git_config_file_that_worktree_add_never_reads_does_not_refuse_the_assignment(tmp_path, monkeypatch):
    """The other side of witness (a): GIT_CONFIG names a file with core.ignoreStat on, the repository has it unset.
    `git worktree add` does not read that file, so the checkout gets no assume-unchanged marks: assigned."""
    root, base = _fresh_repo(tmp_path / "store")
    elsewhere = tmp_path / "ignorestat-on.gitconfig"
    elsewhere.write_text("[core]\n\tignoreStat = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG", str(elsewhere))

    assert _run_raw(_786_assign_args(root, base, "stat"), root) == 0
    assert _lane_traces(root, "stat")[0] is True
