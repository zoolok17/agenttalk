"""#790: a link or junction where a lane folder is expected is never followed.

The removal guard every checkout removal in `_git_write` ends in refuses a target that is itself a link or junction, and
looks again just before Git runs that the folder is still the one it checked. Other Windows reparse points (a
cloud-storage placeholder, for example) are ordinary folders there.

Every test uses real Git in throwaway folders; a link is a junction on Windows and a symbolic link elsewhere.
Taken over from the other team's commit cd9e4431, without its #893 tests.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli
from agenttalk import lanes as lane_mod
from agenttalk.store import Store
from test_lanes import _assign_worktree, _commit, _repo as _lane_repo, _run_raw

LINK_REFUSED = "is a link or junction, so it was not followed and nothing was removed"
CHANGED_REFUSED = "changed while it was being checked"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def _repo(tmp_path, name="repo"):
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(".agenttalk/\n.worktrees/\n", encoding="utf-8")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    (repo / ".worktrees").mkdir()
    return repo


def _checkout(repo, name):
    path = repo / ".worktrees" / name
    _git(repo, "worktree", "add", "-q", "-b", f"lane/{name}", str(path))
    return path


def _registered(repo):
    lines = _git(repo, "worktree", "list", "--porcelain").splitlines()
    paths = [line[len("worktree ") :] for line in lines if line.startswith("worktree ")]
    return [os.path.normcase(os.path.realpath(path)) for path in paths]


def _is_registered(repo, path):
    return os.path.normcase(os.path.realpath(path)) in _registered(repo)


def _link(link, target):
    """A folder link at `link` pointing at `target`: a junction on Windows (no special right needed), else a symlink."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)
    assert os.path.lexists(link) and lane_mod._is_link(str(link))


def _remove(root, target):
    return cli._git_write(str(root), ["worktree", "remove", "--", str(target)])


# --- #790: the removal guard ------------------------------------------------------------------------------------------


def test_the_removal_guard_refuses_a_link_at_the_target_and_keeps_the_other_checkout(tmp_path):
    repo = _repo(tmp_path)
    other = _checkout(repo, "other-lane")
    planned = repo / ".worktrees" / "planned"
    _link(planned, other)
    rc, _out, err = _remove(repo, planned)
    assert rc == 1 and LINK_REFUSED in err
    assert other.is_dir() and (other / "a.txt").is_file() and _is_registered(repo, other)
    assert os.path.lexists(planned)  # the link itself is left for the person to look at


def test_a_link_made_after_the_use_check_does_not_let_the_removal_delete_a_used_checkout(tmp_path):
    repo = _repo(tmp_path)
    store = Store(repo)
    store.init(["lead", "dev"])
    busy = _checkout(repo, "busy-lane")
    requests = store.dir / "state" / "launch-requests"
    requests.mkdir(parents=True, exist_ok=True)
    (requests / "r1.json").write_text(
        json.dumps({"request_id": "r1", "state": "launched", "lane_id": "busy-lane", "workspace_path": str(busy)}),
        encoding="utf-8",
    )
    gone = repo / ".worktrees" / "gone-lane"
    assert cli._lane_worktree_launch_use(store, {"lane_id": "gone-lane", "worktree_path": str(gone)}) is None
    _link(gone, busy)  # the window between the use check ("not in use": the folder is absent) and the removal
    rc, _out, err = _remove(repo, gone)
    assert rc == 1 and LINK_REFUSED in err
    assert busy.is_dir() and _is_registered(repo, busy)


def test_a_folder_replaced_between_the_checks_and_git_is_not_removed(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    checked = _checkout(repo, "checked-lane")
    original = checked.with_name("checked-lane.original")
    real_hazard = cli._lane_checkout_hazard

    def hazard_then_swap(path):  # after the first checks, a different real folder (not a link) takes the place
        result = real_hazard(path)
        copy = checked.with_name("checked-lane.copy")
        shutil.copytree(checked, copy)
        os.rename(checked, original)
        os.rename(copy, checked)
        return result

    monkeypatch.setattr(cli, "_lane_checkout_hazard", hazard_then_swap)
    rc, _out, err = _remove(repo, checked)
    assert rc == 1 and CHANGED_REFUSED in err
    assert checked.is_dir() and (checked / "a.txt").is_file()  # the folder moved in is not removed
    assert original.is_dir() and (original / "a.txt").is_file()


def test_a_checkout_reached_through_a_junction_higher_up_is_still_removed(tmp_path):
    # Only the target entry itself is tested: a link above it (for example a user profile reached through a
    # junction) is not a reason to refuse.
    repo = _repo(tmp_path)
    lane = _checkout(repo, "plain-lane")
    via = tmp_path / "via"
    _link(via, repo)
    rc, out, err = _remove(via, via / ".worktrees" / "plain-lane")
    assert rc == 0, (out, err)
    assert not lane.exists() and not _is_registered(repo, lane)


def _with_reparse_tag(tag):
    """A seam on the removal target's `lstat` result: the real entry, marked as a Windows reparse point with `tag`."""
    real = os.lstat

    def entry(path):
        info = real(path)
        return SimpleNamespace(
            st_mode=info.st_mode,
            st_dev=info.st_dev,
            st_ino=info.st_ino,
            st_file_attributes=getattr(info, "st_file_attributes", 0) | 0x400,  # FILE_ATTRIBUTE_REPARSE_POINT
            st_reparse_tag=tag,
        )

    return entry


@pytest.mark.parametrize(
    "tag,removed",
    [
        (0x9000601A, True),  # IO_REPARSE_TAG_CLOUD_6 (OneDrive): no name-surrogate bit, an ordinary folder here
        (0x9000001A, True),  # IO_REPARSE_TAG_CLOUD
        (0xA0000003, False),  # IO_REPARSE_TAG_MOUNT_POINT, a junction: name surrogate, refused
        (0xA000000C, False),  # IO_REPARSE_TAG_SYMLINK: name surrogate, refused
    ],
    ids=["cloud-6", "cloud", "junction", "symlink"],
)
def test_only_a_name_surrogate_reparse_point_at_the_target_counts_as_a_link(tmp_path, monkeypatch, tag, removed):
    repo = _repo(tmp_path)
    lane = _checkout(repo, "synced-lane")
    monkeypatch.setattr(cli, "_removal_target_entry", _with_reparse_tag(tag))
    rc, out, err = _remove(repo, lane)
    if removed:
        assert rc == 0, (out, err)
        assert not lane.exists() and not _is_registered(repo, lane)
    else:
        assert rc == 1 and LINK_REFUSED in err
        assert lane.is_dir() and _is_registered(repo, lane)


def test_lane_deliver_says_why_when_a_link_stands_where_the_checkout_was(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root, base = _lane_repo(tmp_path)
    lane = Path(_assign_worktree(root, base, "moved")["worktree_path"])
    _commit(lane, "src/core/a.py", "base\nwork\n")
    moved = lane.with_name("moved-by-hand")
    real = cli._git_write

    def the_folder_moves_first(repo, argv, **kwargs):  # after deliver's own checks, only the guard is left
        if argv[:2] == ["worktree", "remove"]:
            os.rename(lane, moved)
            _link(lane, moved)
        return real(repo, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", the_folder_moves_first)
    assert _run_raw(["lane", "deliver", "--id", "moved", "--from", "dev"], root) == 0
    assert LINK_REFUSED in capsys.readouterr().err
    row = lane_mod.load_lanes(Store(root))["lanes"]["moved"]
    assert row["cleanup_pending"] is True and LINK_REFUSED in row["worktree_cleanup_error"]
    assert (moved / "src" / "core" / "a.py").is_file() and os.path.lexists(lane)


# ---- round 2: after a refusal nothing advises a removal of that folder ---------------------------------------------

REMOVAL_ADVICE = ("save or move any work", "only after removal succeeds", "remove it yourself (`git worktree remove")


def _link_before_removal(monkeypatch, moved: list):
    """After the caller's own checks, move the checkout away and leave a link to it: only the guard is left."""
    real = cli._git_write

    def git_write(repo, argv, **kwargs):
        if argv[:2] == ["worktree", "remove"]:
            lane = Path(argv[-1])
            moved.append(lane.with_name(lane.name[:8] + "-moved"))
            os.rename(lane, moved[-1])
            _link(lane, moved[-1])
        return real(repo, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", git_write)


def test_a_failed_assign_with_a_link_in_the_folders_place_says_not_to_remove_it_by_hand(tmp_path, monkeypatch, capsys):
    """#848: a failed assign removes nothing. When a link stands where its checkout was, the person reads that the
    folder must not be removed by hand, and no step to remove it."""
    monkeypatch.chdir(tmp_path)
    root, base = _lane_repo(tmp_path)
    moved: list = []

    def failing_save(store, data):
        lane = Path(data["lanes"]["linked"]["worktree_path"])
        moved.append(lane.with_name(lane.name[:8] + "-moved"))
        os.rename(lane, moved[-1])
        _link(lane, moved[-1])
        raise lane_mod.LaneError("injected save failure")

    monkeypatch.setattr(lane_mod, "save_lanes", failing_save)
    with pytest.raises(AssertionError):
        _assign_worktree(root, base, "linked")
    err = capsys.readouterr().err
    assert "branch kept:" in err and "nothing was removed; do not remove" in err, err
    assert "by hand: it is, or holds, a link" in err, err
    assert "git -C" not in err and not any(advice in err for advice in REMOVAL_ADVICE), err
    assert moved[0].is_dir() and any(lane_mod._is_link(str(p)) for p in moved[0].parent.iterdir()), err


def test_lane_gc_delete_shows_the_guards_words_and_no_removal_advice(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root, base = _lane_repo(tmp_path)
    lane = Path(_assign_worktree(root, base, "swept")["worktree_path"])
    _commit(lane, "src/core/a.py", "base\nwork\n")
    real = cli._git_write
    with monkeypatch.context() as held:
        held.setattr(cli, "_git_write", lambda r, a, **kw: (1, "", "held") if a[0] == "worktree" else real(r, a))
        assert _run_raw(["lane", "deliver", "--id", "swept", "--from", "dev"], root) == 0
    _git(root, "merge", "-q", "--no-edit", "lane/swept")
    moved: list = []
    _link_before_removal(monkeypatch, moved)
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete", "--target", _git(root, "branch", "--show-current").strip()], root) == 0
    shown = capsys.readouterr()
    text = shown.out + shown.err
    assert "worktree kept: the worktree was not removed: the worktree folder" in shown.err, text
    assert LINK_REFUSED in shown.err and not any(advice in text for advice in REMOVAL_ADVICE), text
    assert moved[0].is_dir()


def test_lane_deliver_says_why_when_its_cleanup_is_stopped_by_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root, base = _lane_repo(tmp_path)
    lane = Path(_assign_worktree(root, base, "stopped")["worktree_path"])
    _commit(lane, "src/core/a.py", "base\nwork\n")
    real = cli._git_write

    def git_cannot_start(repo, argv, **kwargs):
        if argv[:2] == ["worktree", "remove"]:
            raise cli.GitWriteError("mutating git failed to start: injected")
        return real(repo, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", git_cannot_start)
    capsys.readouterr()
    assert _run_raw(["lane", "deliver", "--id", "stopped", "--from", "dev"], root) == 0
    assert "cleanup is pending: mutating git failed to start: injected." in capsys.readouterr().err
    assert lane.is_dir()
