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
    assert ("Run `lane status`, then `lane recover --id <lane> --reason <why>`, then `lane deliver --id pending-894 "
            "--from <you>` or `lane abandon --id <lane>`. If `recover` refuses, run "
            "`lane deliver --id pending-894 --from <you>`."
            ) in output.err
    assert _git_rc(root, "show-ref", "--verify", "refs/heads/lane/pending-894").returncode == 0


@pytest.mark.parametrize("marker", ["absent", "complete"])
def test_a_finished_checkout_is_removed_and_one_without_the_publication_entry_is_kept(tmp_path, marker):
    """A record without the publication entry is kept, as `lane status` (recover) and abandon read it (case D)."""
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
    assert worktree.exists() is (marker == "absent")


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
    assert "`lane status`" in reason
    assert "unfinished" in reason and "damaged" in reason


@pytest.mark.parametrize("marker", [{}, None, 0, True, "broken"])
def test_branch_gate_independently_holds_all_unfinished_markers(marker):
    allowed, reason = cli._lane_branch_gc_allowed(
        {"lane_id": "gate894", "status": lanes.STATUS_DELIVERED, "publish_pending": marker}
    )
    assert not allowed
    assert "`lane status`" in reason


def test_active_lane_keeps_its_existing_reason():
    allowed, reason = cli._lane_branch_gc_allowed(
        {"lane_id": "gate894", "status": "active", "publish_pending": {}}
    )
    assert not allowed
    assert "still active" in reason


def test_kept_reason_preserves_other_wording_and_completed_sentences():
    assert cli._lane_kept_text("an active lane names this worktree") == (
        "an active lane names this worktree; the worktree was not removed"
    )
    assert cli._lane_kept_text("Delivery needs attention.") == "Delivery needs attention. The worktree was not removed"
    assert cli._lane_kept_text("The worktree was not removed.") == "The worktree was not removed"
    reason = cli._lane_publication_hold({"publish_pending": {}})
    assert "damaged. Run `lane status`" in reason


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


def test_printed_pending_delivery_command_works(tmp_path, monkeypatch, capsys):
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
    match = re.search(r"`(lane status)`", reason)
    assert match is not None
    command = shlex.split(match.group(1))
    assert _run_raw(command, root) == 0
    row = lanes.load_lanes(store)["lanes"]["command894"]
    assert row["status"] == "delivered" and checkout.exists()


@pytest.mark.parametrize("final_written", [False, True])
def test_janitor_and_gc_keep_a_real_interrupted_delivery(tmp_path, monkeypatch, capsys, final_written):
    root, base = _repo(tmp_path)
    lane = _assign_worktree(root, base, "interrupted428")
    checkout = Path(lane["worktree_path"])
    head = _commit(checkout, "src/core/a.py", "base\nreviewed work\n")
    store, pending = _leave_rebound_publish_pending(
        root, ["lane", "deliver", "--id", "interrupted428", "--from", "dev", "--head", head],
        "interrupted428", monkeypatch,
    )
    scratch, temp = root / "scratch", root / "temp"
    scratch.mkdir()
    temp.mkdir()
    config = json.loads(store.config_path.read_text())
    config["scratch"] = {"root": str(scratch), "tmp_root": str(temp)}
    store.config_path.write_text(json.dumps(config))
    remote = root / "remote.git"
    assert _git_rc(root, "clone", "--bare", str(root), str(remote)).returncode == 0
    assert _git_rc(root, "remote", "add", "origin", str(remote)).returncode == 0
    branch = _git_rc(root, "symbolic-ref", "--short", "HEAD").stdout.strip()
    assert _git_rc(root, "--git-dir", str(remote), "update-ref", f"refs/heads/{branch}", head).returncode == 0
    if final_written:
        lanes.publish_delivery_artifact(store, pending["publish_pending"])
    capsys.readouterr()
    assert _run_raw(["janitor", "--release", str(checkout)], root) == 1
    release_output = capsys.readouterr().out
    assert checkout.exists() and "lane" in release_output.lower()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    reason = capsys.readouterr().err
    assert "`lane deliver --id interrupted428 --from <you>`" in reason  # the whole step (maintainers' read, C)
    assert "then run `lane gc` again" not in reason
    assert "`lane status`" in reason
    assert _run_raw(shlex.split("lane status"), root) == 0
