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


SHAPES = {"empty": "", "null": None, "nontext": 123, "matching": WANTED}


def _one_lane(tmp_path, shape, **extra):
    """One active lane "wanted"; ``shape`` "missing" leaves the lane_id field out, as in an older record."""
    store = _store(tmp_path)
    checkout = tmp_path / "legacy-checkout"
    checkout.mkdir()
    row = {"status": lanes.STATUS_ACTIVE, "worktree_path": str(checkout), **extra}
    if shape != "missing":
        row["lane_id"] = SHAPES[shape]
    lanes.save_lanes(store, {"schema_version": 1, "lanes": {WANTED: row}})
    return store, checkout


def _launch(store, request_id="lr-1206-old"):
    store.write_launch_request(_marker(request_id, lane_id=WANTED))
    return supervisor.prepare_launch_request(store, {}, _cfg(), request_id, now_epoch=NOW)


@pytest.mark.parametrize("shape", ["missing", "matching"])
def test_an_old_or_matching_lane_record_can_be_mapped_and_launched(tmp_path, shape):
    """The maintainers' rule: a record without the field is old, not wrong, and works as in 0.108.0. A lane's branch is
    always lane/<lane>, so the old record carries it too."""
    store, checkout = _one_lane(tmp_path, shape, worktree_branch="lane/" + WANTED)
    before = lanes.lanes_path(store).read_bytes()
    assert _launch(store)["workspace_path"] == str(checkout)
    assert supervisor.active_ephemeral_lane_workspaces(store)[WANTED] == str(checkout)
    assert lanes.lanes_path(store).read_bytes() == before


@pytest.mark.parametrize("shape", ["empty", "null", "nontext"])
def test_a_present_but_damaged_lane_id_is_refused_by_the_supervisor(tmp_path, shape):
    """Only an absent field is old: an empty, null or non-text lane id is damaged (#834), as in every lane command."""
    store, _ = _one_lane(tmp_path, shape)
    with pytest.raises(ephemeral.EphemeralError, match="lane row wanted holds"):
        _launch(store)
    assert WANTED not in supervisor.active_ephemeral_lane_workspaces(store)


def _copied(tmp_path, *, same_folder=True, branch=None):
    """Lane "other" is healthy; the record filed under "wanted" is a copy of it with the lane_id field removed."""
    store, checkout = _damaged(tmp_path)
    data = lanes.load_lanes(store)
    row = data["lanes"][WANTED]
    del row["lane_id"]
    if not same_folder:
        own = tmp_path / "own-checkout"
        own.mkdir()
        row.update(worktree_path=str(own), worktree_toplevel_canonical=str(own))
    row["worktree_branch"] = branch
    lanes.save_lanes(store, data)
    return store, checkout


@pytest.mark.parametrize("variant", ["other-lane-folder", "other-lane-branch"])
def test_a_copied_record_without_lane_id_does_not_open_the_other_lane(tmp_path, capsys, variant):
    """The absent-field allowance never opens a folder or branch that belongs to another lane's key."""
    if variant == "other-lane-folder":
        store, checkout = _copied(tmp_path)
    else:
        store, checkout = _copied(tmp_path, same_folder=False, branch="lane/" + OTHER)
    before = lanes.lanes_path(store).read_bytes()
    with pytest.raises(ephemeral.EphemeralError, match="lane row wanted holds no lane id and"):
        _launch(store)
    assert supervisor.active_ephemeral_lane_workspaces(store) == {OTHER: str(checkout)}
    assert lanes.lanes_path(store).read_bytes() == before


@pytest.mark.parametrize("branch", ["missing", None, "", 123])
def test_an_old_record_whose_branch_is_not_its_own_does_not_start(tmp_path, branch):
    """A copy of another lane's record whose owner was removed from the registry: only lane/<lane> lets it start."""
    store, checkout = _copied(tmp_path, branch=branch)
    data = lanes.load_lanes(store)
    del data["lanes"][OTHER]
    if branch == "missing":
        del data["lanes"][WANTED]["worktree_branch"]
    lanes.save_lanes(store, data)
    before = lanes.lanes_path(store).read_bytes()
    with pytest.raises(ephemeral.EphemeralError, match="lane row wanted holds no lane id and its branch is"):
        _launch(store)
    assert supervisor.active_ephemeral_lane_workspaces(store) == {}
    assert lanes.lanes_path(store).read_bytes() == before


def test_an_old_record_with_its_own_folder_and_branch_still_starts(tmp_path):
    """Control for the copied-record rule: another lane exists, but this record's folder and branch are its own."""
    store, _ = _copied(tmp_path, same_folder=False, branch="lane/" + WANTED)
    assert _launch(store)["workspace_path"] == str(tmp_path / "own-checkout")


@pytest.mark.parametrize("shape", ["missing", "empty", "null", "nontext"])
def test_wrap_refuses_a_lane_record_without_a_matching_lane_id_as_in_0_108_0(tmp_path, monkeypatch, capsys, shape):
    """Standalone wrap stays strict, as in 0.108.0: it refuses before the lane occupancy token is taken."""
    store, _ = _one_lane(tmp_path, shape)
    reached = []
    monkeypatch.setattr(lane_occupancy, "hold", lambda *args: reached.append("held"))
    code = cli.main(
        ["--root", str(store.root), "wrap", "--for", "dev", "--cli", "claude", "--lane-id", WANTED, "--", "test-child"]
    )
    assert code != 0
    assert reached == []
    assert "lane row wanted holds" in capsys.readouterr().err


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
