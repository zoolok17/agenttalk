"""#790: a person is told to remove a lane folder by hand only when a look finds nothing that would go with it.

One table: every place that can give that advice (a row, driven by the command that reaches it) against what is in
the folder (a column). Real Git in throwaway folders.
"""

import contextlib
import io
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import lanes as lane_mod
from agenttalk.store import Store
from test_lanes import _assign_worktree, _branch, _commit, _repo, _run_raw

# A command or a sentence that has a person remove the lane folder. "Remove the store folder yourself" is not one.
ADVICE = re.compile(r"worktree remove|worktree prune|remove it yourself|remove that worktree|before you remove it",
                    re.IGNORECASE)
STATES = ("unsaved", "unsaved+store", "unsaved+link-out", "link-in-place", "unlookable", "status", "status+store",
          "git-folder", "git-folder+store", "git-link", "git-junction", "git-unreadable")  # what `.git` is (#790)
NOTHING_DANGEROUS = ("unsaved", "status")
# The rows that keep giving today's advice for a folder with nothing dangerous in it, and for which of the two.
ADVISED = {
    "assign-timeout": ("unsaved", "status"),
    "assign-fails": ("unsaved", "status"),
    "not-this-store": ("unsaved", "status"),
    "gc-delete": ("unsaved",),  # with an unreadable status gc --delete prints why the checkout is kept, and no more
    "gc-json": ("status",),  # the dry run does not see an untracked file
    "branch-elsewhere": ("unsaved", "status"),
    "unlisted": ("unsaved", "status"),
    "damaged-path": ("unsaved", "status"),
    "leftover-deliver": ("unsaved", "status"),  # #849: Git said removed, the folder is still there
    "leftover-abandon": ("unsaved", "status"),
    "leftover-status": ("unsaved", "status"),
    "deliver": (),
    "abandon": (),
    "janitor": (),
}


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


def _link(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _put(folder: Path, state: str, tmp_path: Path, monkeypatch) -> None:
    """Make the lane folder look as the column says."""
    if state == "link-in-place":
        moved = folder.with_name(folder.name + "-moved")
        os.rename(folder, moved)
        _link(folder, moved)
        return
    if state.startswith("git-"):
        _replace_git(folder, state, tmp_path, monkeypatch)
    if state.startswith(("unsaved", "git-")):
        (folder / "unsaved.txt").write_text("work\n", encoding="utf-8")
    if state.endswith("+store") and not state.startswith("git-"):  # the `.git` store column has its store in `.git`
        (folder / "nested" / ".agenttalk").mkdir(parents=True)
    if state.endswith("link-out"):
        _link(folder / "out", tmp_path / "outside")
    if state.startswith("status"):
        record = (folder / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip()
        (Path(record) / "index").write_bytes(b"not an index")
    if state == "unlookable":
        real = os.scandir
        closed = os.path.normcase(str(folder.resolve()))

        def scandir(path="."):
            if os.path.normcase(os.path.realpath(path)) == closed:
                raise PermissionError(13, "access is denied", str(path))
            return real(path)

        monkeypatch.setattr(os, "scandir", scandir)


def _replace_git(folder: Path, state: str, tmp_path: Path, monkeypatch) -> None:
    """Make `.git` something other than the ordinary file that a linked checkout has (or one nobody can look at)."""
    dot_git = folder / ".git"
    if state == "git-unreadable":
        real = os.scandir
        closed = os.path.normcase(os.path.realpath(folder))

        class Closed:
            def __init__(self, entry):
                self.name, self.path = entry.name, entry.path

            def is_file(self, **kwargs):
                raise PermissionError(13, "access is denied", self.path)

            stat = is_dir = is_symlink = is_file

        class Listing(list):  # read like the real one: iterated, and used in a `with`
            def __enter__(self):
                return iter(self)

            def __exit__(self, *error):
                return None

        def scandir(path="."):
            if not isinstance(path, (str, os.PathLike)) or os.path.normcase(os.path.realpath(path)) != closed:
                return real(path)
            with real(path) as entries:
                return Listing(Closed(e) if e.name == ".git" else e for e in entries)

        monkeypatch.setattr(os, "scandir", scandir)
        return
    dot_git.unlink()
    if state.startswith("git-folder"):
        dot_git.mkdir()
        if state.endswith("+store"):
            (dot_git / ".agenttalk").mkdir()
    elif state == "git-junction":
        if os.name != "nt":
            pytest.skip("a junction is a Windows thing")
        _link(dot_git, tmp_path / "other-git")
    else:
        (tmp_path / "other-git").mkdir()
        try:
            os.symlink(tmp_path / "other-git", dot_git, target_is_directory=True)
        except OSError:
            pytest.skip("this account may not make symbolic links")


def _lane(root: Path, base: str) -> Path:
    folder = Path(_assign_worktree(root, base, "one")["worktree_path"])
    _commit(folder, "src/core/a.py", "base\nwork\n")
    return folder


def _finished_lane(root: Path, base: str, monkeypatch) -> Path:
    """Delivered and merged, with its checkout still there because the removal failed once."""
    folder = _lane(root, base)
    real = cli._git_write
    with monkeypatch.context() as held:
        held.setattr(cli, "_git_write",
                     lambda r, a, **kw: (1, "", "held") if a[:2] == ["worktree", "remove"] else real(r, a, **kw))
        assert _run_raw(["lane", "deliver", "--id", "one", "--from", "dev"], root) == 0
    _git(root, "merge", "-q", "--no-edit", "lane/one")
    return folder


def _edit_record(root: Path, **fields) -> None:
    data = lane_mod.load_lanes(Store(root))
    row = data["lanes"]["one"]
    for key, value in fields.items():
        if value is None:
            row.pop(key, None)
        else:
            row[key] = value
    lane_mod.save_lanes(Store(root), data)


def _assign(root: Path, base: str) -> None:
    with contextlib.suppress(AssertionError):  # the assignment is made to fail
        _assign_worktree(root, base, "one")


def _drive(row: str, state: str, tmp_path: Path, monkeypatch, capsys) -> str:
    """Everything the command of this row prints for a lane folder in this state."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    root, base = _repo(project)
    target = _branch(root)
    put = lambda folder: _put(folder, state, tmp_path, monkeypatch)  # noqa: E731
    command = ["lane", "abandon", "--id", "one"]
    if row == "janitor":  # it also sweeps the machine's temporary folder: give it this test's own
        (tmp_path / "temp").mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    if row == "assign-fails":
        def failing_save(store, data):
            put(Path(data["lanes"]["one"]["worktree_path"]))
            raise lane_mod.LaneError("injected save failure")

        monkeypatch.setattr(lane_mod, "save_lanes", failing_save)
        capsys.readouterr()
        _assign(root, base)
        return "".join(capsys.readouterr())
    if row == "assign-timeout":
        real = cli._git_write

        def add_then_time_out(repo, argv, **kwargs):
            result = real(repo, argv, **kwargs)
            if argv[:2] == ["worktree", "add"]:
                put(next(Path(part) for part in argv[2:] if os.path.isabs(part) and os.path.isdir(part)))
                raise cli.GitWriteError("timed out") from subprocess.TimeoutExpired("git", 1)
            return result

        monkeypatch.setattr(cli, "_git_write", add_then_time_out)
        capsys.readouterr()
        _assign(root, base)
        return "".join(capsys.readouterr())
    if row in ("gc-delete", "gc-json"):
        put(_finished_lane(root, base, monkeypatch))
        command = ["lane", "gc", "--delete" if row == "gc-delete" else "--json", "--target", target]
    elif row == "branch-elsewhere":
        folder = _finished_lane(root, base, monkeypatch)
        _git(root, "worktree", "remove", "--force", str(folder))
        other = root / ".worktrees" / "also"
        _git(root, "worktree", "add", "-q", str(other), "lane/one")
        put(other)
        command = ["lane", "gc", "--target", target, "--json"]
    elif row == "unlisted":
        folder = _finished_lane(root, base, monkeypatch)
        record = Path((folder / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip())
        put(folder)
        for part in sorted(record.rglob("*"), reverse=True):  # Git no longer lists the folder
            part.rmdir() if part.is_dir() else part.unlink()
        record.rmdir()
        command = ["lane", "gc", "--target", target, "--json"]
    elif row.startswith("leftover-"):
        folder = _lane(root, base)
        real = cli._git_write
        with monkeypatch.context() as held:  # Git reports the removal done and leaves the folder (and its record)
            held.setattr(cli, "_git_write",
                         lambda r, a, **kw: (0, "", "") if a[:2] == ["worktree", "remove"] else real(r, a, **kw))
            _run_raw(["lane", "deliver", "--id", "one", "--from", "dev"], root)
        assert lane_mod.load_lanes(Store(root))["lanes"]["one"]["worktree_cleanup_error"].startswith(lane_mod.LEFTOVER)
        put(folder)
        command = {"leftover-deliver": ["lane", "deliver", "--id", "one", "--from", "dev"],
                   "leftover-status": ["lane", "status"]}.get(row, command)
    elif row == "not-this-store":
        folder = _lane(root, base)
        outside = tmp_path / "elsewhere"
        _git(root, "worktree", "move", str(folder), str(outside))
        _edit_record(root, worktree_path=str(outside), worktree_toplevel_canonical=None)
        put(outside)
        command = ["lane", "deliver", "--id", "one", "--from", "dev"]  # abandon cuts a long refusal short
    elif row == "damaged-path":
        folder = _lane(root, base)
        put(folder)
        _edit_record(root, worktree_path=5, worktree_toplevel_canonical=None)
        command = [*command, "--acknowledge-missing-worktree"]
    else:
        put(_lane(root, base))
        if row == "deliver":
            command = ["lane", "deliver", "--id", "one", "--from", "dev"]
        elif row == "janitor":
            command = ["janitor", "--apply"]
    capsys.readouterr()
    errors = io.StringIO()
    with contextlib.redirect_stderr(errors), contextlib.suppress(SystemExit):
        _run_raw(command, root)
    return capsys.readouterr().out + errors.getvalue()


@pytest.mark.real_git_job
@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("row", ADVISED)
def test_advice_to_remove_by_hand(row, state, tmp_path, monkeypatch, capsys):
    text = _drive(row, state, tmp_path, monkeypatch, capsys)
    advised = bool(ADVICE.search(text))
    if os.environ.get("TABLE_OUT"):  # record a cell (used to compare an older commit) instead of judging it
        with open(os.environ["TABLE_OUT"], "a", encoding="utf-8") as out:
            out.write(json.dumps([row, state, advised, text[-1500:]]) + "\n")
        return
    if os.name != "nt" and state == "unsaved+link-out":
        state = "unsaved"  # Git removes a symbolic link without following it, so only Windows counts it (the guard too)
    assert advised == (state in ADVISED[row]), text
    if state not in NOTHING_DANGEROUS:
        assert not advised, text


@pytest.mark.parametrize("count", [1, 2])
def test_the_text_about_other_checkouts_reads_in_both_forms(tmp_path, count):
    folders = [tmp_path / f"f{number}" for number in range(count)]
    for folder in folders:
        folder.mkdir()
    safe = cli._other_checkouts_text([str(folder) for folder in folders])
    assert "without a branch. For each folder named here, remove the worktree (`git worktree remove`) or " in safe
    assert safe.endswith("run `lane gc --delete` again")
    (folders[-1] / ".agenttalk").mkdir()
    blocked = cli._other_checkouts_text([str(folder) for folder in folders])
    assert "without a branch. Check out another branch in each folder named here, then run" in blocked
    assert "; do not remove " in blocked and not ADVICE.search(blocked)


def test_abandon_names_the_command_for_a_folder_removed_by_hand(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    root, base = _repo(tmp_path)
    folder = _lane(root, base)
    (folder / "nested" / ".agenttalk").mkdir(parents=True)
    assert _run_raw(["lane", "abandon", "--id", "one"], root) == 0
    assert "--acknowledge-missing-worktree" not in capsys.readouterr().err  # the folder is there
    import shutil

    shutil.rmtree(folder, onerror=lambda call, path, _: (os.chmod(path, 0o700), call(path)))
    assert _run_raw(["lane", "abandon", "--id", "one"], root) == 0
    assert "`lane abandon --id one --acknowledge-missing-worktree`" in capsys.readouterr().err
    assert _run_raw(["lane", "abandon", "--id", "one", "--acknowledge-missing-worktree"], root) == 0


NO_PATH = "Do not remove the folder by hand. Check the saved path first"
YOU = "<you> is your agent name, typed without < and >"


def _left_lane(tmp_path, monkeypatch):
    """A delivered lane whose folder stayed although Git reported it removed, and a second folder to stand in."""
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(project)
    root, base = _repo(project)
    folder = _lane(root, base)
    real = cli._git_write
    with monkeypatch.context() as held:
        held.setattr(cli, "_git_write",
                     lambda r, a, **kw: (0, "", "") if a[:2] == ["worktree", "remove"] else real(r, a, **kw))
        assert _run_raw(["lane", "deliver", "--id", "one", "--from", "dev"], root) == 0
    monkeypatch.chdir(elsewhere)
    return root, folder


def _said(command, root, capsys) -> str:
    capsys.readouterr()
    errors = io.StringIO()
    with contextlib.redirect_stderr(errors):
        _run_raw(["lane", *command], root)
    return capsys.readouterr().out + errors.getvalue()


@pytest.mark.real_git_job
@pytest.mark.parametrize("command", [["status"], ["abandon", "--id", "one"]], ids=["status", "abandon"])
@pytest.mark.parametrize("state", ["unsaved", "unsaved+store", "unsaved+link-out", "unlookable"])
@pytest.mark.parametrize("short", ["relative", "missing"])
def test_advice_looks_at_the_saved_folder_from_another_folder(short, state, command, tmp_path, monkeypatch, capsys):
    root, folder = _left_lane(tmp_path, monkeypatch)
    _edit_record(root, worktree_path=os.path.relpath(folder, root) if short == "relative" else None)
    _put(folder, state, tmp_path, monkeypatch)
    text = _said(command, root, capsys)
    if os.name != "nt" and state == "unsaved+link-out":
        state = "unsaved"
    if state == "unsaved":
        assert ADVICE.search(text) and "o not remove" not in text, text
    else:
        named = os.path.normcase(f"o not remove {folder} by hand")  # the saved path has its own spelling
        assert not ADVICE.search(text) and named in os.path.normcase(text), text


@pytest.mark.real_git_job
@pytest.mark.parametrize("command", [["status"], ["abandon", "--id", "one"]], ids=["status", "abandon"])
@pytest.mark.parametrize("short", ["relative", None], ids=["relative", "missing"])
def test_no_advice_to_remove_without_a_full_path(short, command, tmp_path, monkeypatch, capsys):
    root, folder = _left_lane(tmp_path, monkeypatch)
    short = os.path.relpath(folder, root) if short else None
    _edit_record(root, worktree_path=short, worktree_toplevel_canonical=None)
    text = _said(command, root, capsys)
    assert not ADVICE.search(text), text
    assert NO_PATH in text, text


@pytest.mark.real_git_job
@pytest.mark.parametrize("command", [["deliver", "--id", "one", "--from", "dev"], ["abandon", "--id", "one"]],
                         ids=["deliver", "abandon"])
def test_a_printed_deliver_step_says_what_you_is(command, tmp_path, monkeypatch, capsys):
    root, _folder = _left_lane(tmp_path, monkeypatch)
    text = _said(command, root, capsys)
    assert "--from <you>" in text and YOU in text, text


@pytest.mark.real_git_job
@pytest.mark.parametrize("stand_in", ["project", "elsewhere"])
def test_deliver_does_not_look_at_a_guessed_folder(stand_in, tmp_path, monkeypatch, capsys):
    root, folder = _left_lane(tmp_path, monkeypatch)
    (folder / "nested" / ".agenttalk").mkdir(parents=True)
    (root / folder.name).mkdir()  # the empty folder that a guess from the short name would look at
    _edit_record(root, worktree_path=folder.name, worktree_toplevel_canonical=None)
    if stand_in == "project":
        monkeypatch.chdir(root)
    text = _said(["deliver", "--id", "one", "--from", "dev"], root, capsys)
    assert NO_PATH in text and not ADVICE.search(text), text


@pytest.mark.real_git_job
@pytest.mark.parametrize("saved", ["absent", "null"])
def test_deliver_without_a_short_path_says_what_you_is(saved, tmp_path, monkeypatch, capsys):
    root, _folder = _left_lane(tmp_path, monkeypatch)
    data = lane_mod.load_lanes(Store(root))
    if saved == "absent":
        del data["lanes"]["one"]["worktree_path"]
    else:
        data["lanes"]["one"]["worktree_path"] = None
    lane_mod.save_lanes(Store(root), data)
    text = _said(["deliver", "--id", "one", "--from", "dev"], root, capsys)
    assert "put that path back" in text and "--from <you>" in text and YOU in text, text
