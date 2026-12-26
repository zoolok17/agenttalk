"""Pending deliveries must keep their checkout and branch during lane gc."""

import json
import re
import shlex
from pathlib import Path

import pytest

from agenttalk import cli, lanes
from agenttalk.store import Store
from test_lanes import _assign_worktree, _commit, _git_rc, _leave_rebound_publish_pending, _repo, _run_raw


def test_interrupted_delivery_checkout_survives_gc(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "pending-894")
    worktree = Path(lane["worktree_path"])
    head = _commit(worktree, "src/core/a.py", "base\nreviewed work\n")
    store, pending = _leave_rebound_publish_pending(
        root, ["lane", "deliver", "--id", "pending-894", "--from", "dev", "--head", head],
        "pending-894", monkeypatch,
    )
    assert pending["status"] == "delivered" and isinstance(pending["publish_pending"], dict)
    capsys.readouterr()
    code = _run_raw(["lane", "gc", "--delete"], root)
    output = capsys.readouterr()
    present = worktree.exists()
    if not present:
        recover_code = _run_raw(["lane", "recover", "--id", "pending-894", "--reason", "probe"], root)
        row = lanes.load_lanes(store)["lanes"]["pending-894"]
        print(f"recover_exit={recover_code}; status={row['status']}; checkout_exists={worktree.exists()}")
    assert code == 0 and present, "gc removed a checkout while its delivery was unfinished"
    assert "lane deliver --id pending-894" in output.err
    assert "lane recover --id pending-894" in output.err
    assert _git_rc(root, "show-ref", "--verify", "refs/heads/lane/pending-894").returncode == 0


@pytest.mark.parametrize("marker", ["absent", "complete"])
def test_finished_legacy_and_complete_checkouts_can_still_be_removed(tmp_path, marker):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "finished-894")
    worktree = Path(lane["worktree_path"])
    store = Store(root)
    data = lanes.load_lanes(store)
    row = data["lanes"]["finished-894"]
    row["status"] = "delivered"
    if marker == "complete":
        row["publish_pending"] = False
        row["cleanup_pending"] = True
    else:
        row.pop("publish_pending", None)
    lanes.save_lanes(store, data)
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    assert not worktree.exists()


@pytest.mark.parametrize("marker", [{"pending": True}, {}, None, 0, True, "broken"])
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("delete", [False, True])
def test_pending_or_damaged_marker_keeps_checkout_and_branch(tmp_path, capsys, marker, as_json, delete):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "hold894")
    checkout = Path(lane["worktree_path"])
    store = Store(root)
    data = lanes.load_lanes(store)
    data["lanes"]["hold894"].update(status="delivered", publish_pending=marker)
    lanes.save_lanes(store, data)
    capsys.readouterr()
    args = ["lane", "gc"] + (["--delete"] if delete else []) + (["--json"] if as_json else [])
    assert _run_raw(args, root) == 0
    output = capsys.readouterr()
    assert checkout.exists()
    assert _git_rc(root, "show-ref", "--verify", "refs/heads/lane/hold894").returncode == 0
    if as_json:
        item = next(item for item in json.loads(output.out)["items"] if item["lane_id"] == "hold894")
        assert item["worktree_remove_safe"] is False
        assert item["branch_delete_safe"] is False
        reason = item["worktree_reason"]
        assert item["reason"] == reason
        assert "branch_deleted" not in item
    else:
        reason = output.err
        assert "worktree kept" in reason
    assert "lane recover --id hold894" in reason
    if isinstance(marker, dict):
        assert "lane deliver --id hold894" in reason
    else:
        assert "damaged" in reason
        assert "lane deliver" not in reason


@pytest.mark.parametrize("marker", [{}, None, 0, True, "broken"])
def test_branch_gate_independently_holds_all_unfinished_markers(marker):
    allowed, reason = cli._lane_branch_gc_allowed(
        {"lane_id": "gate894", "status": lanes.STATUS_DELIVERED, "publish_pending": marker}
    )
    assert not allowed
    assert "lane recover --id gate894" in reason


def test_active_lane_keeps_its_existing_reason():
    allowed, reason = cli._lane_branch_gc_allowed(
        {"lane_id": "gate894", "status": "active", "publish_pending": {}}
    )
    assert not allowed
    assert "still active" in reason


def test_gc_removes_finished_lane_but_keeps_pending_lane(tmp_path):
    root, base = _repo(tmp_path)
    held = _assign_worktree(root, base, "held894")
    store = Store(root)
    data = lanes.load_lanes(store)
    data["lanes"]["held894"].update(status="delivered", publish_pending=False)
    lanes.save_lanes(store, data)
    finished = _assign_worktree(root, base, "done894")
    data = lanes.load_lanes(store)
    data["lanes"]["held894"].update(status="delivered", publish_pending={})
    data["lanes"]["done894"].update(status="delivered", publish_pending=False)
    lanes.save_lanes(store, data)
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    assert Path(held["worktree_path"]).exists()
    assert not Path(finished["worktree_path"]).exists()


@pytest.mark.parametrize("action", ["deliver", "recover"])
def test_printed_pending_delivery_command_works(tmp_path, monkeypatch, capsys, action):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "command894")
    checkout = Path(lane["worktree_path"])
    head = _commit(checkout, "src/core/a.py", "base\nreviewed work\n")
    store, _ = _leave_rebound_publish_pending(
        root, ["lane", "deliver", "--id", "command894", "--from", "dev", "--head", head],
        "command894", monkeypatch,
    )
    capsys.readouterr()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    reason = capsys.readouterr().err
    match = re.search(r"`(lane " + action + r" --id command894[^`]*)`", reason)
    assert match is not None
    command = shlex.split(match.group(1).replace("<why>", "repair").replace("<agent>", "dev"))
    assert _run_raw(command, root) == 0
    row = lanes.load_lanes(store)["lanes"]["command894"]
    if action == "recover":
        assert row["status"] == "active" and checkout.exists()
        assert _run_raw(["lane", "gc", "--delete"], root) == 0
        assert checkout.exists()
    else:
        assert row["publish_pending"] is False
