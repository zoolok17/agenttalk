"""#778: `lane status --json` shows the checkout error of this run, never one that is saved in the lane's record.

The saved copy gets there when a person repairs a record with a row copied from `lane status --json`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agenttalk import cli, lanes
from agenttalk.store import Store
from test_lane_checkout_paths import _committed_unpublished_delivery, _repair_the_row
from test_lanes import _assign_worktree, _repo

FIELD = "checkout_path_error"


class Lanes:
    def __init__(self, store: Store, capsys):
        self.store, self.capsys, self.path = store, capsys, lanes.lanes_path(store)

    def status(self, *args: str) -> str:
        """The output of `lane status`, which must leave the saved records as they are."""
        before = self.path.read_bytes()
        self.capsys.readouterr()
        assert cli.main(["--root", str(self.store.root), "lane", "status", *args]) == 0
        assert self.path.read_bytes() == before
        return self.capsys.readouterr().out

    def json_row(self) -> dict:
        [row] = json.loads(self.status("--json"))
        return row

    def saved(self) -> dict:
        [row] = lanes.load_lanes(self.store)["lanes"].values()
        return row

    def save(self, row: dict) -> None:
        data = lanes.load_lanes(self.store)
        [key] = data["lanes"]
        data["lanes"][key] = row
        lanes.save_lanes(self.store, data)


@pytest.fixture
def lane(tmp_path, capsys):
    root, base = _repo(tmp_path)
    _assign_worktree(root, base, "one")
    return Lanes(Store(root), capsys)


def test_an_error_saved_with_the_record_is_gone_once_the_checkout_is_repaired(lane) -> None:
    healthy, plain = lane.saved(), lane.status()
    assert Path(healthy["worktree_path"]).is_dir() and lane.json_row() == healthy
    lane.save({**healthy, "worktree_path": "\t"})
    copied = lane.json_row()
    assert "worktree_path" in copied[FIELD]

    lane.save({**copied, "worktree_path": healthy["worktree_path"]})  # repaired, with the old error still in it
    assert lane.saved()[FIELD] == copied[FIELD]
    assert lane.json_row() == healthy and lane.json_row() == healthy  # nothing else differs, also on a second read
    assert lane.status() == plain


def test_new_damage_shows_the_new_error_and_not_the_saved_one(lane) -> None:
    healthy = lane.saved()
    lane.save({**healthy, "worktree_path": "\t"})
    copied = lane.json_row()
    lane.save({**copied, "worktree_path": healthy["worktree_path"], "worktree_toplevel_canonical": "\t"})
    current = lane.json_row()[FIELD]
    assert current != copied[FIELD] and "worktree_toplevel_canonical" in current
    assert current in lane.status()


def test_the_record_of_a_failed_clean_up_stays_visible(lane) -> None:
    history = {"worktree_cleanup_error": "the folder was in use", "note": "kept"}
    delivered = {"status": lanes.STATUS_DELIVERED, "publish_pending": False, "cleanup_pending": True}
    lane.save({**lane.saved(), **delivered, **history, FIELD: "an old error"})
    row = lane.json_row()
    assert FIELD not in row and {key: row[key] for key in history} == history
    assert row["recovery_state"] == "cleanup_pending"


@pytest.mark.parametrize("repaired", [False, True])
def test_a_delivery_that_cannot_be_completed_does_not_show_a_saved_error(tmp_path, monkeypatch, capsys, repaired):
    """For this record a current error is left out on purpose, because its advice cannot help; so is a saved one."""
    monkeypatch.chdir(tmp_path)
    store, lane_id, worktree, _head, _artifact = _committed_unpublished_delivery(
        tmp_path, monkeypatch, canonical="", relative_worktree=True
    )
    if repaired:
        _repair_the_row(store, lane_id, worktree)
    lane = Lanes(store, capsys)
    lane.save({**lane.saved(), FIELD: "an old error: run `lane abandon`"})
    row = lane.json_row()
    assert row["recovery_state"] == "final_pending_marker" and FIELD not in row
