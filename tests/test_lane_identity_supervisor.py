"""#1206: the supervisor applies the #834 identity rule before it uses a lane record's checkout.

A record filed under the key "wanted" whose inside lane id is "other" is damaged (it may be a copy of the healthy lane
"other"). The supervisor's workspace map leaves it out, and a queued launch for it is denied before the temporary
reviewer is added, its review request is sent or any process starts. The record itself is never rewritten.
"""

import json
import re
import subprocess

import pytest

from agenttalk import cli, ephemeral, lane_occupancy, lanes, supervisor
from test_ephemeral_reviewers import NOW, _cfg, _marker, _report, _store

WANTED, OTHER = "wanted", "other"
IDENTITY = "lane row wanted holds the lane id other; the two must match"


def _damaged(tmp_path):
    """A store whose registry holds the healthy, active lane "other" and, under "wanted", a copy of it."""
    store = _store(tmp_path)
    checkout = tmp_path / "other-checkout"
    checkout.mkdir()
    row = lanes.new_lane(
        OTHER,
        assignee="dev",
        assigned_by="lead",
        assigned_at="t",
        domain_id="core",
        path_subset=[],
        base_sha="a" * 40,
        target_ref="main",
        target_head_at_assign="a" * 40,
        epoch_at_assign=None,
        registry_hash_at_assign="hash",
    )
    row.update(worktree_path=str(checkout), worktree_toplevel_canonical=str(checkout))
    lanes.save_lanes(store, {"schema_version": 1, "lanes": {WANTED: dict(row), OTHER: dict(row)}})
    return store, checkout


@pytest.mark.parametrize("shape", ["missing", "empty", "null", "nontext", "matching"])
def test_legacy_or_matching_lane_can_be_mapped_and_launched(tmp_path, shape):
    store = _store(tmp_path)
    checkout = tmp_path / "legacy-checkout"
    checkout.mkdir()
    row = {"status": lanes.STATUS_ACTIVE, "worktree_path": str(checkout)}
    if shape != "missing":
        row["lane_id"] = {"empty": "", "null": None, "nontext": 123, "matching": WANTED}[shape]
    lanes.save_lanes(store, {"schema_version": 1, "lanes": {WANTED: row}})
    before = lanes.lanes_path(store).read_bytes()

    store.write_launch_request(_marker("lr-1206-old", lane_id=WANTED))
    spec = supervisor.prepare_launch_request(store, {}, _cfg(), "lr-1206-old", now_epoch=NOW)
    assert spec["workspace_path"] == str(checkout)
    assert supervisor.active_ephemeral_lane_workspaces(store)[WANTED] == str(checkout)
    assert lanes.lanes_path(store).read_bytes() == before


def test_wrapper_accepts_old_lane_through_both_identity_checks(tmp_path, monkeypatch):
    store = _store(tmp_path)
    checkout = tmp_path / "legacy-checkout"
    checkout.mkdir()
    lanes.save_lanes(store, {"schema_version": 1, "lanes": {WANTED: {
        "status": lanes.STATUS_ACTIVE, "worktree_path": str(checkout),
    }}})
    reached = []

    class ReachedProof(Exception):
        pass

    monkeypatch.setattr(lane_occupancy, "hold", lambda *args: reached.append("held"))
    def stop_before_starting_child(*args):
        raise ReachedProof

    monkeypatch.setattr(lane_occupancy, "require_proof", stop_before_starting_child)
    with pytest.raises(ReachedProof):
        cli.main(["--root", str(store.root), "wrap", "--for", "dev", "--cli", "claude",
                  "--lane-id", WANTED, "--", "test-child"])
    assert reached == ["held"]


def test_the_workspace_map_leaves_out_a_record_filed_under_another_key(tmp_path, capsys):
    store, checkout = _damaged(tmp_path)
    before = lanes.lanes_path(store).read_bytes()
    assert supervisor.active_ephemeral_lane_workspaces(store) == {OTHER: str(checkout)}
    assert supervisor.active_ephemeral_lane_workspaces(store) == {OTHER: str(checkout)}
    err = capsys.readouterr().err
    assert err.count(IDENTITY) == 1  # said once, not on every pass
    assert lanes.lanes_path(store).read_bytes() == before


def test_a_queued_launch_for_a_record_filed_under_another_key_is_denied_before_anything_starts(tmp_path, monkeypatch):
    store, _ = _damaged(tmp_path)
    marker = _marker("lr-1206", lane_id=WANTED)
    store.write_launch_request(marker)
    config, state = _cfg(), {}
    plan = supervisor.plan_actions(_report(marker), state, config, now_epoch=NOW)
    assert plan["launch_requests"]["lr-1206"]["action"] == ephemeral.ACTION_LAUNCH
    roster_before = store.load_config().get("agents")
    lanes_before = lanes.lanes_path(store).read_bytes()
    seen = []
    real_add, real_send = store.add_agent, store.send
    monkeypatch.setattr(store, "add_agent", lambda *a, **k: (seen.append("reviewer created"), real_add(*a, **k))[1])
    monkeypatch.setattr(store, "send", lambda *a, **k: (seen.append("review request sent"), real_send(*a, **k))[1])
    real_popen = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: (seen.append("process started"), real_popen(*a, **k))[1])

    try:
        supervisor.prepare_launch_request(store, state, config, "lr-1206", now_epoch=NOW)
    except ephemeral.EphemeralError as exc:
        refusal = str(exc)
    else:
        refusal = None

    assert seen == []
    assert refusal is not None and re.match(re.escape(f"invalid lane launch: {IDENTITY}"), refusal)
    assert store.load_config().get("agents") == roster_before
    assert not state
    # Denied with the reason, as for every other refused lane launch; the lane record is untouched.
    assert store.read_launch_request("lr-1206") is None
    archived = json.loads((store.launch_requests_archive_dir / "lr-1206.json").read_text())
    assert archived["terminal_state"] == ephemeral.STATE_DENIED
    assert archived["reason"].startswith(f"invalid lane launch: {IDENTITY}")
    assert lanes.lanes_path(store).read_bytes() == lanes_before
