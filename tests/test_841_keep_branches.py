"""#841: lane clean-up keeps lane branches and prints a `git branch -d` command; the rest of #894: gc's advice for an
unfinished delivery offers only a step that is accepted. Carried from origin/fix/841-keep-lane-branches (5fc14b80)
and the old #894 branch, rewritten for today's gc loop."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from agenttalk import cli, lanes
from agenttalk.store import Store
from test_lanes import (
    _abandon_with_the_worktree_kept,
    _assign_worktree,
    _branch,
    _commit,
    _gc_item,
    _git_rc,
    _lane,
    _lane_branch_present,
    _leave_rebound_publish_pending,
    _repo,
    _run_raw,
)

_REPO = Path(__file__).resolve().parents[1]
_GC_KEYS = {
    "lane_id",
    "branch",
    "status",
    "worktree",
    "worktree_remove_safe",
    "worktree_reason",
    "branch_delete_safe",
    "branch_delete_checks_passed",
    "reason",
}


def _no_branch_delete(monkeypatch: pytest.MonkeyPatch) -> list:
    real = cli._git_write
    writes: list = []

    def record(root_arg, argv, **kwargs):  # noqa: ANN001,ANN003
        writes.append(argv)
        assert argv[:2] not in (["branch", "-D"], ["branch", "-d"], ["update-ref", "-d"])
        return real(root_arg, argv, **kwargs)

    monkeypatch.setattr(cli, "_git_write", record)
    return writes


# ------------------------------------------------------------------ #841: no branch is deleted by gc or abandon


def test_gc_delete_never_writes_a_branch_delete(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    _assign_worktree(root, base, "gclate")
    _abandon_with_the_worktree_kept(root, "gclate")
    writes = _no_branch_delete(monkeypatch)
    item = _gc_item(capsys, root, "gclate")
    assert item["worktree_removed"] is True and item["branch_deleted"] is False
    assert ["worktree", "remove", "--", item["worktree"]] in writes
    assert _lane_branch_present(root, "gclate")


@pytest.mark.parametrize("output", ["json", "text"])
def test_gc_reports_the_retained_branch_in_text_and_json(tmp_path, monkeypatch, capsys, output):
    root, base = _repo(tmp_path)
    _assign_worktree(root, base, "gcrace")
    _abandon_with_the_worktree_kept(root, "gcrace")
    _no_branch_delete(monkeypatch)
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete"] + (["--json"] if output == "json" else []), root) == 0
    captured = capsys.readouterr()
    if output == "json":
        item = next(i for i in json.loads(captured.out)["items"] if i["lane_id"] == "gcrace")
        assert item["branch_deleted"] is False and item["branch_delete_command"]
    else:
        assert "branch -d -- lane/gcrace" in captured.out
        assert "branch-delete=" not in captured.out
    assert _lane_branch_present(root, "gcrace")


def test_gc_delete_removes_the_worktree_but_keeps_the_branch_of_a_single_checkout(tmp_path, capsys):
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "gcsingle")["worktree_path"])
    _abandon_with_the_worktree_kept(root, "gcsingle")
    item = _gc_item(capsys, root, "gcsingle")
    assert item["worktree_removed"] is True and item["branch_deleted"] is False
    assert not wt.exists() and _lane_branch_present(root, "gcsingle")


def test_abandon_never_writes_a_branch_delete(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "ablate")
    _no_branch_delete(monkeypatch)
    capsys.readouterr()
    assert _run_raw(["lane", "abandon", "--id", "ablate", "--delete-branch"], root) == 0
    out = capsys.readouterr().out
    assert not Path(lane["worktree_path"]).exists()
    assert _lane_branch_present(root, "ablate")
    assert "branch -d -- lane/ablate" in out and "branch deleted" not in out


@pytest.mark.parametrize("merged", [True, False])
def test_abandon_keeps_the_branch_for_merged_and_unmerged_work(tmp_path, capsys, merged):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "absingle")
    if not merged:
        _commit(Path(lane["worktree_path"]), "src/core/a.py", "unmerged work\n")
    capsys.readouterr()
    assert _run_raw(["lane", "abandon", "--id", "absingle", "--delete-branch", "--target", _branch(root)], root) == 0
    captured = capsys.readouterr()
    assert not Path(lane["worktree_path"]).exists()
    assert _lane_branch_present(root, "absingle")
    assert "branch deleted" not in captured.out
    if merged:
        assert "branch -d -- lane/absingle" in captured.out and not captured.err
    else:
        assert "branch kept: branch is not proven ancestor of target" in captured.err
        assert "branch -d" not in captured.out


def test_gc_keeps_eligible_branch_and_prints_manual_command(tmp_path, capsys):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "manualgc")
    assert _run_raw(["lane", "abandon", "--id", "manualgc"], root) == 0
    item = _gc_item(capsys, root, "manualgc")
    assert item["branch_deleted"] is False and item["branch_delete_safe"] is False
    assert item["branch_delete_checks_passed"] is True
    assert "branch -d -- lane/manualgc" in item["branch_delete_command"]
    assert item.get("branch_delete_command_reason") is None
    assert set(item) == _GC_KEYS | {"branch_deleted", "branch_delete_command", "branch_delete_guidance"}
    assert "upstream if set" in item["branch_delete_guidance"] and "not --target" in item["branch_delete_guidance"]
    assert "may refuse" in item["branch_delete_guidance"]
    assert _lane_branch_present(root, "manualgc")
    assert not Path(lane["worktree_path"]).exists()


def test_abandon_keeps_eligible_branch_and_prints_manual_command(tmp_path, capsys):
    root, base = _repo(tmp_path)
    _assign_worktree(root, base, "manualabandon")
    assert _run_raw(["lane", "abandon", "--id", "manualabandon", "--delete-branch"], root) == 0
    out = capsys.readouterr().out
    assert _lane_branch_present(root, "manualabandon")
    assert "branch kept; after checking who uses the name, you may run: " in out
    assert "branch -d -- lane/manualabandon" in out and "may refuse" in out


def test_gc_text_suggests_manual_command_for_eligible_branch(tmp_path, capsys):
    root, base = _repo(tmp_path)
    _assign_worktree(root, base, "manualtext")
    assert _run_raw(["lane", "abandon", "--id", "manualtext"], root) == 0
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    captured = capsys.readouterr()
    assert "branch -d -- lane/manualtext" in captured.out
    assert "branch-delete=yes" not in captured.out
    assert _lane_branch_present(root, "manualtext")


def test_gc_dry_run_names_no_command_for_an_eligible_branch(tmp_path, capsys):
    root, base = _repo(tmp_path)
    _assign_worktree(root, base, "manualdry")
    assert _run_raw(["lane", "abandon", "--id", "manualdry"], root) == 0
    capsys.readouterr()
    assert _run_raw(["lane", "gc"], root) == 0
    captured = capsys.readouterr()
    assert "branch kept: dry run; use lane gc --delete to recheck cleanup" in captured.out
    assert "branch -d" not in captured.out


def test_gc_no_manual_command_for_held_branch(tmp_path, capsys):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "manualheld")
    (Path(lane["worktree_path"]) / "src" / "core" / "a.py").write_text("changed\n", encoding="utf-8")
    assert _run_raw(["lane", "abandon", "--id", "manualheld"], root) == 0
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    captured = capsys.readouterr()
    # #790: when the checkout is kept, its reason is the one line printed; the branch is kept with it
    assert "manualheld: worktree kept:" in captured.err and "branch kept:" not in captured.err
    assert "branch -d" not in captured.out
    assert _lane_branch_present(root, "manualheld")


@pytest.mark.parametrize("command", ["gc", "abandon"])
def test_cleanup_help_explains_manual_branch_deletion(command, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["lane", command, "--help"])
    assert caught.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "upstream if set" in text and "current checkout" in text
    assert "not --target" in text or "does not check --target" in text
    assert "nobody else uses the name" in text


# The change note lives in changelog.d until a release moves it into CHANGELOG.md, so the note is looked for in both.
@pytest.mark.parametrize(
    "name", ["README.md", "docs/AGENTTALK-NEW-USER-MANUAL.md", "changelog.d/841-keep-lane-branches.fixed.md"]
)
def test_cleanup_documentation_warns_about_retained_branches(name):
    path = _REPO / name
    if not path.exists() and name.startswith("changelog.d/"):  # released: the note is in CHANGELOG.md now
        path = _REPO / "CHANGELOG.md"
    text = " ".join(path.read_text(encoding="utf-8").split())
    assert "Older clients still delete branches" in text
    assert "upstream if" in text and "current checkout" in text and "--target" in text


def test_manual_branch_delete_checks_upstream_before_current_checkout(tmp_path):
    root, _base = _repo(tmp_path)
    assert _git_rc(root, "branch", "upstream-check").returncode == 0
    _commit(root, "src/core/a.py", "on current checkout\n")
    assert _git_rc(root, "branch", "lane/manualgit").returncode == 0
    assert _git_rc(root, "branch", "--set-upstream-to", "upstream-check", "lane/manualgit").returncode == 0
    assert _git_rc(root, "branch", "-d", "--", "lane/manualgit").returncode != 0
    assert _git_rc(root, "branch", "--unset-upstream", "lane/manualgit").returncode == 0
    assert _git_rc(root, "branch", "-d", "--", "lane/manualgit").returncode == 0


def _printed_command(root: Path, capsys, lane_id: str, *extra: str) -> tuple[list[str], dict]:
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete", "--json", *extra], root) == 0
    item = next(i for i in json.loads(capsys.readouterr().out)["items"] if i["lane_id"] == lane_id)
    return shlex.split(item["branch_delete_command"]), item


def test_suggested_branch_command_runs_for_a_normal_lane(tmp_path, capsys):
    folder = tmp_path / "repository with spaces"
    folder.mkdir()
    root, base = _repo(folder)
    _assign_worktree(root, base, "copyable")
    assert _run_raw(["lane", "abandon", "--id", "copyable"], root) == 0
    args, _item = _printed_command(root, capsys, "copyable")
    assert args == ["git", "-C", str(root), "branch", "-d", "--", "lane/copyable"]
    subprocess.run(args, check=True, capture_output=True)  # noqa: S603 - the printed command, run as printed
    assert not _lane_branch_present(root, "copyable")


def test_printed_command_is_refused_by_git_when_the_upstream_lacks_the_lane_work(tmp_path, capsys):
    folder = tmp_path / "repository with spaces"
    folder.mkdir()
    root, base = _repo(folder)
    lane = _assign_worktree(root, base, "upstream")
    _commit(Path(lane["worktree_path"]), "src/core/a.py", "lane work\n")
    assert _git_rc(root, "branch", "merged-target", "lane/upstream").returncode == 0
    assert _git_rc(root, "branch", "--set-upstream-to", _branch(root), "lane/upstream").returncode == 0
    assert _run_raw(["lane", "abandon", "--id", "upstream"], root) == 0
    args, item = _printed_command(root, capsys, "upstream", "--target", "merged-target")
    assert item["branch_delete_checks_passed"] is True
    assert "may refuse" in item["branch_delete_guidance"] and "upstream if set" in item["branch_delete_guidance"]
    result = subprocess.run(args, capture_output=True, text=True)  # noqa: S603 - the printed command, as printed
    assert result.returncode != 0 and "not fully merged" in result.stderr
    assert _lane_branch_present(root, "upstream")


@pytest.mark.parametrize(
    ("repo", "branch"),
    [
        ("repo & other", "lane/normal"),
        ("repo", "lane/bad;command"),
        ("repo", "lane/bad..ref"),
    ],
)
def test_manual_branch_command_marks_unsafe_values_as_placeholders(repo, branch):
    command, reason = cli._lane_manual_branch_command(Path(repo), branch)
    assert command is None
    assert reason and "manual quoting" in reason


def test_gc_delete_keeps_registered_checkout_without_lane_record(tmp_path, capsys):
    root, base = _repo(tmp_path)
    checkout = Path(_assign_worktree(root, base, "missingrecord")["worktree_path"])
    store = Store(root)
    data = lanes.load_lanes(store)
    del data["lanes"]["missingrecord"]
    lanes.save_lanes(store, data)
    item = _gc_item(capsys, root, "missingrecord")
    assert item["worktree_remove_safe"] is False
    assert item["worktree_reason"] == "no lane record; checkout ownership is not verified"
    assert checkout.exists() and _lane_branch_present(root, "missingrecord")


@pytest.mark.parametrize("action", ["abandon", "gc"])
def test_cleanup_text_explains_unready_command(tmp_path, capsys, action):
    folder = tmp_path / "unsafe & repository"
    folder.mkdir()
    root, base = _repo(folder)
    _assign_worktree(root, base, "text-name")
    capsys.readouterr()
    if action == "gc":
        assert _run_raw(["lane", "abandon", "--id", "text-name"], root) == 0
        capsys.readouterr()
        assert _run_raw(["lane", "gc", "--delete"], root) == 0
    else:
        assert _run_raw(["lane", "abandon", "--id", "text-name", "--delete-branch"], root) == 0
    output = capsys.readouterr().out
    assert "branch kept; no ready command" in output
    assert "repository path needs manual quoting" in output
    assert "dry run" not in output


def test_unready_command_reason_names_source_of_truncated_path():
    command, reason = cli._lane_manual_branch_command(Path("a" * 270 + "&"), "lane/normal")
    assert command is None
    assert "the whole value is the store project folder" in reason


def test_lane_abandon_does_not_accept_json(capsys):
    with pytest.raises(SystemExit) as error:
        cli.build_parser().parse_args(["lane", "abandon", "--id", "example", "--json"])
    assert error.value.code == 2
    assert "unrecognized arguments: --json" in capsys.readouterr().err


def test_gc_json_adds_fields_without_losing_existing_fields(tmp_path, capsys):
    root, base = _repo(tmp_path)
    _assign_worktree(root, base, "additive")
    assert _run_raw(["lane", "abandon", "--id", "additive"], root) == 0
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--json"], root) == 0
    before = next(i for i in json.loads(capsys.readouterr().out)["items"] if i["lane_id"] == "additive")
    after = _gc_item(capsys, root, "additive")
    assert set(before) == _GC_KEYS and set(before) <= set(after)
    assert after["branch_delete_checks_passed"] is True and after["branch_deleted"] is False


def test_gc_json_has_strict_shape_for_unready_manual_command(tmp_path, capsys):
    folder = tmp_path / "unsafe & repository"
    folder.mkdir()
    root, base = _repo(folder)
    _assign_worktree(root, base, "unsafe-command")
    assert _run_raw(["lane", "abandon", "--id", "unsafe-command"], root) == 0
    item = _gc_item(capsys, root, "unsafe-command")
    assert item["branch_delete_command"] is None
    assert "repository path needs manual quoting" in item["branch_delete_command_reason"]
    assert set(item) == _GC_KEYS | {
        "branch_deleted",
        "branch_delete_command",
        "branch_delete_command_reason",
        "branch_delete_guidance",
    }


# ------------------------------------------------- zteam's two 2026-11-19 #841 cases, as guards on today's code


def _add_row(root: Path, lane_id: str, **fields) -> None:
    store = Store(root)
    data = lanes.load_lanes(store)
    data["lanes"][lane_id] = _lane(lane_id=lane_id, status=lanes.STATUS_ACTIVE, **fields)
    lanes.save_lanes(store, data)


@pytest.mark.parametrize("claim", ["relative canonical", "unplaced path"])
def test_another_lanes_claim_it_cannot_rule_out_keeps_the_checkout(tmp_path, capsys, claim):
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "done1")["worktree_path"])
    _abandon_with_the_worktree_kept(root, "done1")
    if claim == "relative canonical":  # another lane names this folder with a relative full-checkout spelling
        _add_row(
            root,
            "other",
            worktree_path=str(tmp_path / "elsewhere"),
            worktree_toplevel_canonical=os.path.relpath(wt, root),
        )
        expected = ("other", True)
    else:  # a relative path that names nothing here, with no full path to settle it: never skipped
        _add_row(root, "other", worktree_path="not-here/checkout", worktree_toplevel_canonical=None)
        expected = ("other", False)
    assert cli._lane_checkout_owned_by_another(Store(root), "done1", str(wt)) == expected
    item = _gc_item(capsys, root, "done1")
    assert wt.exists() and _lane_branch_present(root, "done1")
    assert item["worktree_remove_safe"] is False and "lane other" in item["worktree_reason"]
    assert item["branch_delete_checks_passed"] is False and "branch_delete_command" not in item


def _pending(root: Path, base: str, monkeypatch, lane_id: str = "pending894") -> tuple[Path, Store]:
    wt = Path(_assign_worktree(root, base, lane_id)["worktree_path"])
    head = _commit(wt, "src/core/a.py", "base\nreviewed work\n")
    store, _row = _leave_rebound_publish_pending(
        root, ["lane", "deliver", "--id", lane_id, "--from", "dev", "--head", head], lane_id, monkeypatch
    )
    return wt, store


def test_a_pending_deliverys_snapshot_checkout_is_kept(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    wt, store = _pending(root, base, monkeypatch)
    snapshot = lanes.load_lanes(store)["lanes"]["pending894"]["publish_pending"]["lane_snapshot"]
    assert Path(snapshot["worktree_path"]) == wt
    item = _gc_item(capsys, root, "pending894")
    assert wt.exists() and _lane_branch_present(root, "pending894")
    assert item["worktree_remove_safe"] is False and "delivery is unfinished" in item["worktree_reason"]
    assert item["branch_delete_checks_passed"] is False and "branch_delete_command" not in item


# ------------------------------------- the rest of #894: carried JSON and helper tests, rewritten advice tests


def _set_marker(root: Path, lane_id: str, marker, *, cleanup=None) -> None:
    store = Store(root)
    data = lanes.load_lanes(store)
    row = data["lanes"][lane_id]
    row["status"] = lanes.STATUS_DELIVERED
    row["worktree_state"] = lanes.STATUS_CLEANUP_PENDING  # delivered, its checkout not yet removed (case A)
    row["publish_pending"] = marker
    if cleanup is None:
        row.pop("cleanup_pending", None)
    else:
        row["cleanup_pending"] = cleanup
    lanes.save_lanes(store, data)


def _held_line(root: Path, capsys) -> str:
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    return next(line for line in capsys.readouterr().err.splitlines() if "worktree kept:" in line)


def _run_printed(root: Path, step: str, lane_id: str) -> int:
    """The printed step as it stands; only its stand-ins (<lane>, <why>, <you>) are filled in (maintainers' read C)."""
    argv = step.strip("`").replace("<lane>", lane_id).replace("<why>", "repair").replace("<you>", "dev").split()
    return _run_raw(argv, root)


@pytest.mark.parametrize("delete", [False, True])
def test_gc894_real_pending_json(tmp_path, monkeypatch, capsys, delete):
    root, base = _repo(tmp_path)
    wt, _store = _pending(root, base, monkeypatch)
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--json"] + (["--delete"] if delete else []), root) == 0
    item = next(i for i in json.loads(capsys.readouterr().out)["items"] if i["lane_id"] == "pending894")
    assert wt.exists()
    assert item["worktree_remove_safe"] is False and "delivery is unfinished" in item["worktree_reason"]
    assert item["branch_delete_checks_passed"] is False
    assert set(item) == _GC_KEYS


@pytest.mark.parametrize("row_id", [None, "other"])
def test_gc894_uses_checked_key_for_both_hold_messages(tmp_path, capsys, row_id):
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "keyed")["worktree_path"])
    _set_marker(root, "keyed", {})
    store = Store(root)
    data = lanes.load_lanes(store)
    if row_id is None:
        data["lanes"]["keyed"].pop("lane_id")
    else:
        data["lanes"]["keyed"]["lane_id"] = row_id
    lanes.save_lanes(store, data)
    item = _gc_item(capsys, root, "keyed")
    assert wt.exists()
    assert item["worktree_remove_safe"] is False and item["branch_delete_checks_passed"] is False
    assert item["reason"] == item["worktree_reason"] == lanes.row_identity_reason("keyed", data["lanes"]["keyed"])
    assert "lane recover" not in item["reason"] and "branch_delete_command" not in item


@pytest.mark.parametrize("marker", [{}, True, "corrupt", None, 0])
def test_gc894_branch_and_checkout_hold_match(tmp_path, capsys, marker):
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "held894")["worktree_path"])
    _set_marker(root, "held894", marker)
    store = Store(root)
    row = lanes.load_lanes(store)["lanes"]["held894"]
    allowed, reason = cli._lane_branch_gc_allowed(row, store=store)
    assert allowed is False
    assert cli._lane_worktree_remove_safe(store, "held894", row, str(wt)) == (False, reason)
    item = _gc_item(capsys, root, "held894")
    assert wt.exists()
    assert item["reason"] == item["worktree_reason"] == reason
    assert "branch_delete_command" not in item
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    err = " ".join(capsys.readouterr().err.split())
    assert f"worktree kept: {reason.rstrip('.')}" in err  # #790: the kept checkout's reason, and no other line
    assert "branch kept:" not in err


def test_gc894_existing_state_reasons_take_precedence(tmp_path):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "precedence894")
    lane["publish_pending"] = {}
    store = Store(root)
    assert cli._lane_branch_gc_allowed(lane, store=store) == (False, "lane is still active or not in a cleanup state")
    assert cli._lane_worktree_remove_safe(store, "precedence894", lane, lane["worktree_path"]) == (
        False,
        "lane is not delivered, abandoned, or cleanup-pending",
    )
    lane["worktree_state"] = lanes.STATUS_CLEANUP_ACKNOWLEDGED
    assert "acknowledged" in cli._lane_branch_gc_allowed(lane, store=store)[1]
    assert "acknowledged" in cli._lane_worktree_remove_safe(store, "precedence894", lane, lane["worktree_path"])[1]


@pytest.mark.parametrize("cleanup", [True, False])
def test_gc894_finished_rows_removable(tmp_path, capsys, cleanup):
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "finished894")["worktree_path"])
    _set_marker(root, "finished894", False, cleanup=cleanup)
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    assert not wt.exists()
    assert "branch -d -- lane/finished894" in capsys.readouterr().out


@pytest.mark.parametrize("marker", [{}, True, "corrupt", None, 0])
def test_gc894_damaged_marker_offers_recover_and_no_deliver(tmp_path, capsys, marker):
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "damage894")["worktree_path"])
    _set_marker(root, "damage894", marker)
    line = _held_line(root, capsys)
    assert wt.exists() and "marker is damaged" in line
    assert "`lane recover --id <lane> --reason <why>`" in line
    assert "lane deliver" not in line and "lane gc` again" not in line


@pytest.mark.parametrize("marker", [{}, "corrupt", None])
@pytest.mark.parametrize("cleanup", [None, True])
def test_gc894_damaged_marker_printed_steps_are_accepted(tmp_path, capsys, marker, cleanup):
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "damage894")["worktree_path"])
    _set_marker(root, "damage894", marker, cleanup=cleanup)
    line = _held_line(root, capsys)
    steps = [step for step in line.split("`")[1::2] if step.startswith("lane ")]
    assert steps == ["lane status", "lane recover --id <lane> --reason <why>"]
    for step in steps:
        assert _run_printed(root, step, "damage894") == 0, step
    assert lanes.load_lanes(Store(root))["lanes"]["damage894"]["status"] == lanes.STATUS_ACTIVE
    assert wt.exists()


@pytest.mark.parametrize("action", ["deliver", "recover"])
def test_gc894_printed_pending_steps_are_accepted(tmp_path, monkeypatch, capsys, action):
    root, base = _repo(tmp_path)
    wt, store = _pending(root, base, monkeypatch)
    line = _held_line(root, capsys)
    assert "delivery is unfinished" in line and "lane gc` again" not in line
    steps = [step for step in line.split("`")[1::2] if step.startswith("lane ")]
    assert steps[:2] == ["lane status", "lane recover --id <lane> --reason <why>"]
    assert _run_printed(root, "lane status", "pending894") == 0
    assert _run_printed(root, next(s for s in steps if s.startswith(f"lane {action}")), "pending894") == 0
    row = lanes.load_lanes(store)["lanes"]["pending894"]
    if action == "deliver":
        assert row["publish_pending"] is False
    else:
        assert row["status"] == lanes.STATUS_ACTIVE
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    assert wt.exists() is (action == "recover")


def test_gc894_printed_damaged_recover_works_after_a_real_delivery(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    wt, store = _pending(root, base, monkeypatch)
    _set_marker(root, "pending894", "corrupt")
    line = _held_line(root, capsys)
    assert _run_printed(root, "lane recover --id <lane> --reason <why>", "pending894") == 0
    assert "`lane recover --id <lane> --reason <why>`" in line
    assert lanes.load_lanes(store)["lanes"]["pending894"]["status"] == lanes.STATUS_ACTIVE
    assert wt.exists()


def test_gc894_final_record_written_offers_deliver_and_no_recover(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    wt, store = _pending(root, base, monkeypatch)
    lanes.publish_delivery_artifact(store, lanes.load_lanes(store)["lanes"]["pending894"]["publish_pending"])
    line = _held_line(root, capsys)
    assert wt.exists() and "lane recover" not in line
    steps = [step for step in line.split("`")[1::2] if step.startswith("lane ")]
    assert steps == ["lane status", "lane deliver --id pending894 --from <you>"]
    for step in steps:
        assert _run_printed(root, step, "pending894") == 0, step
    assert lanes.load_lanes(store)["lanes"]["pending894"]["publish_pending"] is False


# ------------------------------------------------------------- review round 1 (carried from the reviewer's probes)


def test_checkout_without_any_recorded_path_is_kept(tmp_path, capsys):
    """Review P1: a lane row that records no checkout folder never vouches for the folder Git shows."""
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "missingpath")
    wt = Path(lane["worktree_path"])
    store = Store(root)
    data = lanes.load_lanes(store)
    row = data["lanes"]["missingpath"]
    row["status"] = "abandoned"
    row["worktree_state"] = "abandoned"
    row.pop("worktree_path", None)
    row.pop("worktree_toplevel_canonical", None)
    row.pop("worktree_common_git_dir_canonical", None)
    lanes.save_lanes(store, data)
    (root / ".git" / "info" / "exclude").write_text(".env\n", encoding="utf-8")
    secret = wt / ".env"
    secret.write_text("example test data", encoding="utf-8")
    item = _gc_item(capsys, root, "missingpath")
    assert wt.exists() and secret.exists(), item
    assert item["worktree_remove_safe"] is False and "names no checkout folder" in item["worktree_reason"]
    assert "save any ignored files" in item["worktree_reason"] and "branch_delete_command" not in item


def test_gc_does_not_promise_delivery_can_finish_unlocatable_final(tmp_path, monkeypatch, capsys):
    """Review P2: a committed final whose signed copy names no locatable checkout cannot be finished by any step."""
    from test_lane_checkout_paths import _committed_unpublished_delivery, _repair_the_row

    monkeypatch.chdir(tmp_path)
    store, lane_id, worktree, _, artifact = _committed_unpublished_delivery(
        tmp_path, monkeypatch, canonical="", relative_worktree=True
    )
    _repair_the_row(store, lane_id, worktree)
    capsys.readouterr()
    assert cli.main(["--root", str(store.root), "lane", "gc", "--json"]) == 0
    out = capsys.readouterr()
    item = next(i for i in json.loads(out.out)["items"] if i["lane_id"] == lane_id)
    assert cli.main(["--root", str(store.root), "lane", "deliver", "--id", lane_id, "--from", "dev"]) == 2
    why = capsys.readouterr().err
    assert "cannot complete this delivery" in why and artifact.exists()
    assert "lane deliver" not in item["worktree_reason"], item
    assert "cannot complete this delivery; the evidence is kept; report it" in item["worktree_reason"]


# ------------------------------------------------------------- review round 2 (carried from the reviewer's probe)


def test_discovered_checkout_is_not_the_recorded_folder(tmp_path, capsys):
    """Review P1: a row that names another folder never vouches for the folder Git shows under the lane's name."""
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "differentpath")
    checkout = Path(lane["worktree_path"])
    store = Store(root)
    data = lanes.load_lanes(store)
    row = data["lanes"]["differentpath"]
    row["status"] = row["worktree_state"] = "abandoned"
    row["worktree_path"] = str(root / ".worktrees" / "a-different-folder")
    row.pop("worktree_toplevel_canonical", None)
    row.pop("worktree_common_git_dir_canonical", None)
    lanes.save_lanes(store, data)
    (root / ".git" / "info" / "exclude").write_text(".env\n", encoding="utf-8")
    (checkout / ".env").write_text("example test data", encoding="utf-8")
    item = _gc_item(capsys, root, "differentpath")
    assert checkout.exists() and (checkout / ".env").exists(), item
    assert item["worktree_remove_safe"] is False and "names another checkout folder" in item["worktree_reason"]
    assert "save any ignored files" in item["worktree_reason"] and "branch_delete_command" not in item


def _relative_row(tmp_path, lane_id):
    """A lane whose row names its checkout relative to the project and has no canonical field, with an ignored file."""
    root, base = _repo(tmp_path)
    checkout = Path(_assign_worktree(root, base, lane_id)["worktree_path"])
    store = Store(root)
    data = lanes.load_lanes(store)
    row = data["lanes"][lane_id]
    row["status"] = row["worktree_state"] = "abandoned"
    row["worktree_path"] = str(checkout.relative_to(root))
    row.pop("worktree_toplevel_canonical", None)
    row.pop("worktree_common_git_dir_canonical", None)
    lanes.save_lanes(store, data)
    (root / ".git" / "info" / "exclude").write_text(".env\n", encoding="utf-8")
    (checkout / ".env").write_text("example test data", encoding="utf-8")
    return root, checkout


def test_a_relative_recorded_folder_is_read_as_the_removal_reads_it(tmp_path, capsys, monkeypatch):
    """Review round 3, P1 (codex-rev test_relative_cwd.py): the lane rule reads a relative saved folder from the
    folder the command runs in. Run from another folder it names another place, so gc must not take Git's folder
    for it and remove that checkout with its ignored files."""
    root, checkout = _relative_row(tmp_path, "relativepath")
    other = root / "another-working-directory"
    other.mkdir()
    monkeypatch.chdir(other)
    item = _gc_item(capsys, root, "relativepath")
    assert checkout.exists() and (checkout / ".env").exists(), item
    assert item["worktree_remove_safe"] is False and "is not proven to be the lane's" in item["worktree_reason"]
    assert "save any ignored files" in item["worktree_reason"] and "branch_delete_command" not in item


def test_a_relative_recorded_folder_that_names_this_checkout_is_not_refused_as_another(tmp_path, capsys, monkeypatch):
    """The control: run from the project folder, the same relative name is this checkout, so it is not refused as
    another folder (the removal's own checks then decide)."""
    root, _checkout = _relative_row(tmp_path, "relativehere")
    monkeypatch.chdir(root)
    item = _gc_item(capsys, root, "relativehere")
    assert "names another checkout folder" not in item.get("worktree_reason", ""), item


# ------------------------------------------------------------- the maintainers' read (cases A, B, C, D)


def _ignored(root: Path, checkout: Path) -> Path:
    (root / ".git" / "info" / "exclude").write_text(".env\n", encoding="utf-8")
    (checkout / ".env").write_text("example test data", encoding="utf-8")
    return checkout / ".env"


def _removed_then_made_again(tmp_path, lane_id):
    """Case A: the lane's checkout was removed and recorded as done; then somebody made a new one at that folder."""
    root, base = _repo(tmp_path)
    checkout = Path(_assign_worktree(root, base, lane_id)["worktree_path"])
    assert _run_raw(["lane", "abandon", "--id", lane_id], root) == 0
    assert not checkout.exists()
    assert lanes.load_lanes(Store(root))["lanes"][lane_id]["worktree_state"] == lanes.STATUS_ABANDONED
    assert _git_rc(root, "worktree", "add", "--", str(checkout), lanes.lane_branch(lane_id)).returncode == 0
    return root, checkout, _ignored(root, checkout)


def test_gc_never_removes_again_what_is_recorded_as_removed(tmp_path, capsys):
    root, checkout, ignored = _removed_then_made_again(tmp_path, "removedonce")
    item = _gc_item(capsys, root, "removedonce")
    assert checkout.exists() and ignored.exists(), item
    assert item["worktree_remove_safe"] is False and "already recorded (as done" in item["worktree_reason"]
    assert "worktree_removed" not in item and "branch_delete_command" not in item


def test_abandon_again_never_removes_again_what_is_recorded_as_removed(tmp_path, monkeypatch, capsys):
    root, checkout, ignored = _removed_then_made_again(tmp_path, "abandonedonce")
    writes = _no_branch_delete(monkeypatch)
    _run_raw(["lane", "abandon", "--id", "abandonedonce", "--delete-branch"], root)
    assert checkout.exists() and ignored.exists()
    assert not [argv for argv in writes if argv[:2] == ["worktree", "remove"]], writes
    assert _lane_branch_present(root, "abandonedonce")


@pytest.mark.parametrize("output", ["json", "text"])
def test_gc_says_git_refused_and_never_calls_the_checkout_safe(tmp_path, capsys, output):
    """Case B: Git refuses a checkout with an untracked file; the answer says so and does not call it safe."""
    root, base = _repo(tmp_path)
    checkout = Path(_assign_worktree(root, base, "refused841")["worktree_path"])
    _abandon_with_the_worktree_kept(root, "refused841")
    (checkout / "untracked.txt").write_text("work", encoding="utf-8")
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete"] + (["--json"] if output == "json" else []), root) == 0
    captured = capsys.readouterr()
    assert checkout.exists() and (checkout / "untracked.txt").exists()
    if output == "json":
        item = next(i for i in json.loads(captured.out)["items"] if i["lane_id"] == "refused841")
        assert item["worktree_removed"] is False and item["worktree_remove_safe"] is False
        assert item["worktree_reason"].startswith("Git refused to remove it: ") and item["remove_error"]
    else:
        line = next(text for text in captured.err.splitlines() if "refused841" in text)
        assert "worktree kept: Git refused to remove it: " in line and "untracked" in line


def test_gc_keeps_a_delivery_whose_pending_entry_was_lost(tmp_path, monkeypatch, capsys):
    """Case D: `lane status` says recover and abandon refuses; gc keeps the checkout too."""
    root, base = _repo(tmp_path)
    wt, store = _pending(root, base, monkeypatch)
    data = lanes.load_lanes(store)
    data["lanes"]["pending894"].pop("publish_pending")
    lanes.save_lanes(store, data)
    item = _gc_item(capsys, root, "pending894")
    assert wt.exists() and item["worktree_remove_safe"] is False and "delivery is unfinished" in item["worktree_reason"]


# ------------------------------------------------------------------- the maintainers' second read (repairs 1 and 2)


def _delivered_while_held(tmp_path, lane_id):
    """A delivery whose cleanup failed because a launch held the checkout; then the launch ended."""
    root, base = _repo(tmp_path)
    checkout = Path(_assign_worktree(root, base, lane_id)["worktree_path"])
    _commit(checkout, "src/core/a.py", "base\nwork\n")
    store = Store(root)
    store.write_launch_request({"request_id": f"lr-{lane_id}", "state": "queued", "lane_id": lane_id})
    assert _run_raw(["lane", "deliver", "--id", lane_id, "--from", "dev"], root) == 0
    assert lanes.load_lanes(store)["lanes"][lane_id]["cleanup_pending"] is True and checkout.exists()
    assert store.archive_launch_request(f"lr-{lane_id}", {"request_id": f"lr-{lane_id}", "terminal_state": "completed"})
    return root, checkout, store


def _edit_row(store: Store, lane_id: str, **fields) -> dict:
    data = lanes.load_lanes(store)
    row = data["lanes"][lane_id]
    for key, value in fields.items():
        row.pop(key) if value is None else row.__setitem__(key, value)
    lanes.save_lanes(store, data)
    return row


def test_a_lost_short_path_keeps_the_cleanup_open_while_the_full_path_names_a_folder(tmp_path, capsys):
    """Repair 1: with only `worktree_path` lost, delivery never writes the cleanup down as finished; once the path is
    put back, delivery removes the folder."""
    root, checkout, store = _delivered_while_held(tmp_path, "lostpath")
    path = lanes.load_lanes(store)["lanes"]["lostpath"]["worktree_path"]
    assert lanes.load_lanes(store)["lanes"]["lostpath"].get("worktree_toplevel_canonical")
    _edit_row(store, "lostpath", worktree_path=None)
    capsys.readouterr()
    assert _run_raw(["lane", "deliver", "--id", "lostpath", "--from", "dev"], root) == 0
    row = lanes.load_lanes(store)["lanes"]["lostpath"]
    assert checkout.exists() and row["cleanup_pending"] is True, row
    assert row["worktree_state"] == lanes.STATUS_CLEANUP_FAILED and "worktree_path" in row["worktree_cleanup_error"]
    assert "cleanup is pending" in capsys.readouterr().err

    _edit_row(store, "lostpath", worktree_path=path)
    assert _run_raw(["lane", "deliver", "--id", "lostpath", "--from", "dev"], root) == 0
    row = lanes.load_lanes(store)["lanes"]["lostpath"]
    assert not checkout.exists() and row["cleanup_pending"] is False and row["worktree_state"] == lanes.STATUS_DELIVERED


@pytest.mark.parametrize("then", ["gc", "abandon", "deliver"])
def test_a_gc_removal_at_the_second_attempt_is_written_down_at_once(tmp_path, monkeypatch, capsys, then):
    """Repair 2: gc removes the checkout the delivery could not; the row says so at once, so a new checkout made later
    at the same folder and branch (with an ignored `.env`) is left alone by the next gc and by abandon."""
    root, checkout, store = _delivered_while_held(tmp_path, "second")
    item = _gc_item(capsys, root, "second")
    assert item.get("worktree_removed") is True and not checkout.exists(), item
    row = lanes.load_lanes(store)["lanes"]["second"]
    assert row["cleanup_pending"] is False and row["worktree_state"] == lanes.STATUS_DELIVERED, row
    assert "worktree_cleanup_error" not in row

    assert _git_rc(root, "worktree", "add", "--", str(checkout), lanes.lane_branch("second")).returncode == 0
    ignored = _ignored(root, checkout)
    writes = _no_branch_delete(monkeypatch)
    _run_raw(_LATER[then]("second"), root)
    assert checkout.exists() and ignored.exists()
    assert not [argv for argv in writes if argv[:2] == ["worktree", "remove"]], writes


_LATER = {
    "gc": lambda lane_id: ["lane", "gc", "--delete"],
    "abandon": lambda lane_id: ["lane", "abandon", "--id", lane_id],
    "deliver": lambda lane_id: ["lane", "deliver", "--id", lane_id, "--from", "dev"],
}


class _Interrupted(BaseException):
    """Stands for the command being stopped (a closed window, Ctrl+C) in the middle of a save."""


@pytest.mark.parametrize("then", ["gc", "abandon", "deliver"])
@pytest.mark.parametrize("how", ["failed", "interrupted"])
def test_a_gc_removal_whose_record_was_not_saved_never_lets_a_later_step_remove_a_new_checkout(
    tmp_path, monkeypatch, capsys, how, then
):
    """The maintainers' repair 2, when the save after the removal fails or is cut short: what gc wrote down before it
    removed the checkout says the removal was started, so a new checkout made later at the same folder and branch
    (with an ignored `.env`) is left alone by the next gc, by abandon and by a deliver retry."""
    root, checkout, store = _delivered_while_held(tmp_path, "unsaved")
    real_save = lanes.save_lanes

    def save_until_removed(store_arg, data):  # every save before the removal works; the one after it does not
        if not checkout.exists():
            raise OSError("injected lane save failure") if how == "failed" else _Interrupted()
        return real_save(store_arg, data)

    with monkeypatch.context() as patch:
        patch.setattr(lanes, "save_lanes", save_until_removed)
        try:
            code = _run_raw(["lane", "gc", "--delete"], root)
        except _Interrupted:
            code = None
    assert (code is None) == (how == "interrupted") and code != 0
    row = lanes.load_lanes(store)["lanes"]["unsaved"]
    assert not checkout.exists() and row["cleanup_pending"] is True, row

    assert _git_rc(root, "worktree", "add", "--", str(checkout), lanes.lane_branch("unsaved")).returncode == 0
    ignored = _ignored(root, checkout)
    writes = _no_branch_delete(monkeypatch)
    capsys.readouterr()
    _run_raw(_LATER[then]("unsaved"), root)
    assert checkout.exists() and ignored.exists(), capsys.readouterr()
    assert not [argv for argv in writes if argv[:2] == ["worktree", "remove"]], writes
    assert row["worktree_state"] == lanes.STATUS_DELIVERED, row  # written before the removal: started, maybe done


@pytest.mark.parametrize("then", ["deliver", "gc", "abandon"])
@pytest.mark.parametrize("listing", ["unavailable", "stale"])
def test_a_missing_folder_retry_that_cannot_confirm_keeps_the_removal_started_mark(
    tmp_path, monkeypatch, capsys, listing, then
):
    """After gc removed the checkout and could not save its end, a deliver retry finds the folder gone, but Git's list
    of checkouts cannot be read or still names it: the clean-up is not confirmed, so the "removal started" mark stays,
    and a new checkout made later at the same folder and branch (with an ignored `.env`) is left alone by a deliver
    retry, by gc and by `lane abandon`."""
    root, checkout, store = _delivered_while_held(tmp_path, "missing")
    real_save = lanes.save_lanes

    def save_until_removed(store_arg, data):
        if not checkout.exists():
            raise OSError("injected lane save failure")
        return real_save(store_arg, data)

    with monkeypatch.context() as patch:
        patch.setattr(lanes, "save_lanes", save_until_removed)
        _run_raw(["lane", "gc", "--delete"], root)
    assert not checkout.exists()

    real_records, real_checkpoint = cli._worktree_records, cli._lane_checkpoint_cleanup
    stale = {"worktree": str(checkout), "branch": "refs/heads/" + lanes.lane_branch("missing")}

    def unsure(root_arg):
        return None if listing == "unavailable" else [*(real_records(root_arg) or []), stale]

    def checkpoint(*args, **kwargs):  # only the look that confirms the clean-up reads the unsure list
        with monkeypatch.context() as patch:
            patch.setattr(cli, "_worktree_records", unsure)
            return real_checkpoint(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_lane_checkpoint_cleanup", checkpoint)
        capsys.readouterr()
        _run_raw(_LATER["deliver"]("missing"), root)
    assert "could not confirm" in capsys.readouterr().err
    row = lanes.load_lanes(store)["lanes"]["missing"]

    assert _git_rc(root, "worktree", "add", "--", str(checkout), lanes.lane_branch("missing")).returncode == 0
    ignored = _ignored(root, checkout)
    writes = _no_branch_delete(monkeypatch)
    _run_raw(_LATER[then]("missing"), root)
    assert checkout.exists() and ignored.exists(), capsys.readouterr()
    assert not [argv for argv in writes if argv[:2] == ["worktree", "remove"]], writes
    assert row["cleanup_pending"] is True and row["worktree_state"] == lanes.STATUS_DELIVERED, row
    assert "could not confirm" in row["worktree_cleanup_error"], row


def test_a_gc_removal_git_refused_leaves_the_record_as_it_was(tmp_path, monkeypatch, capsys):
    """When Git refuses the removal, what gc wrote down before it is put back, so a later gc may try again."""
    root, checkout, store = _delivered_while_held(tmp_path, "gitsaidno")
    before = lanes.load_lanes(store)["lanes"]["gitsaidno"]
    (checkout / "untracked.txt").write_text("work", encoding="utf-8")
    item = _gc_item(capsys, root, "gitsaidno")
    assert item["worktree_removed"] is False and checkout.exists(), item
    assert lanes.load_lanes(store)["lanes"]["gitsaidno"] == before


@pytest.mark.parametrize("ended", [lanes.STATUS_ABANDONED, lanes.STATUS_DELIVERED])
def test_a_gc_removal_where_git_could_not_start_leaves_the_record_as_it_was(tmp_path, monkeypatch, capsys, ended):
    """The maintainers' read of #841: when only the start of Git fails, nothing was removed, so what gc wrote down
    before it is put back, as when Git refuses, and the next `lane gc --delete` removes the folder."""
    if ended == lanes.STATUS_DELIVERED:
        root, checkout, store = _delivered_while_held(tmp_path, "nostart")
    else:
        root, base = _repo(tmp_path)
        checkout = Path(_assign_worktree(root, base, "nostart")["worktree_path"])
        _abandon_with_the_worktree_kept(root, "nostart")
        store = Store(root)
    before = lanes.load_lanes(store)["lanes"]["nostart"]
    assert before["status"] == ended and before["worktree_state"] == lanes.STATUS_CLEANUP_PENDING, before
    assert checkout.exists()
    real_popen = subprocess.Popen

    def cannot_start(cmd, *args, **kwargs):  # only Git's removal cannot start; every look still runs
        if "remove" in cmd:
            raise FileNotFoundError("injected: git could not be started")
        return real_popen(cmd, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", cannot_start)
        item = _gc_item(capsys, root, "nostart")
    assert item["worktree_removed"] is False and "failed to start" in item["remove_error"], item
    assert checkout.exists() and lanes.load_lanes(store)["lanes"]["nostart"] == before
    item = _gc_item(capsys, root, "nostart")
    assert item["worktree_removed"] is True and not checkout.exists(), item


def test_a_gc_removal_that_ran_out_of_time_keeps_the_removal_started_mark(tmp_path, monkeypatch, capsys):
    """The other half: Git was started and then ran out of time, so it may still be working; the mark stays, and the
    next gc leaves the folder alone."""
    root, checkout, store = _delivered_while_held(tmp_path, "slowgit")
    real_write = cli._git_write

    def too_slow(root_arg, argv, **kwargs):
        if argv[:2] != ["worktree", "remove"]:
            return real_write(root_arg, argv, **kwargs)
        try:
            raise subprocess.TimeoutExpired("git worktree remove", 1)
        except subprocess.TimeoutExpired as timed_out:
            raise cli.GitWriteError("mutating git timed out") from timed_out

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_git_write", too_slow)
        assert _gc_item(capsys, root, "slowgit")["worktree_removed"] is False
    assert lanes.load_lanes(store)["lanes"]["slowgit"]["worktree_state"] == lanes.STATUS_DELIVERED
    item = _gc_item(capsys, root, "slowgit")
    assert "removal is already recorded" in item["worktree_reason"] and checkout.exists(), item


def test_a_missing_delivery_mark_names_only_the_recovery(tmp_path, capsys):
    """With no publication mark, `lane deliver` always stops with an error: the advice names `lane recover` alone."""
    root, base = _repo(tmp_path)
    wt = Path(_assign_worktree(root, base, "nomark")["worktree_path"])
    _set_marker(root, "nomark", None)
    _edit_row(Store(root), "nomark", publish_pending=None)
    line = _held_line(root, capsys)
    steps = [step for step in line.split("`")[1::2] if step.startswith("lane ")]
    assert steps == ["lane status", "lane recover --id <lane> --reason <why>"], line
    assert _run_printed(root, steps[1], "nomark") == 0
    assert wt.exists()
