"""#1151: when `lane deliver` is aborted and its committed final is set aside, the lane's record and the message say
where the file went, also after a crash, a failed save or a restore that had to wait for another lane.

Real lane commands and real Git in a throwaway repository, with lanes that have no checkout of their own."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import sys

import pytest

from agenttalk import cli, lanes
from agenttalk.store import Store
from test_lanes import _branch, _commit, _committed_artifacts, _git, _repo, _run, _run_raw

EARLIER = {"at": "2026-01-01T00:00:00Z", "reason": "earlier", "transaction_id": "0" * 32, "quarantined_final": "old"}


class _Lanes:
    """Lanes with one commit each; `leave_final` stops a delivery between publishing its final and completing it."""

    def __init__(self, root: Path, *lane_ids: str) -> None:
        self.root, base = _repo(root)
        self.store, target, self.heads = Store(self.root), _branch(self.root), {}
        for lane_id in lane_ids:
            assert (
                _run(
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
                        target,
                        "--path",
                        f"src/core/{lane_id}",
                    ],
                    self.root,
                )
                == 0
            )
            _git(self.root, "checkout", "-q", "-b", f"work-{lane_id}", base)
            (self.root / "src" / "core" / lane_id).mkdir(parents=True)
            self.heads[lane_id] = _commit(self.root, f"src/core/{lane_id}/a.py", f"{lane_id}\n")
            _git(self.root, "checkout", "-q", target)

    def deliver(self, lane_id: str = "l1") -> int:
        return _run_raw(["lane", "deliver", "--id", lane_id, "--from", "dev", "--head", self.heads[lane_id]], self.root)

    def leave_final(self, monkeypatch: pytest.MonkeyPatch, lane_id: str = "l1") -> Path:
        def crash(*_args, **_kwargs):  # noqa: ANN002, ANN003
            raise OSError("simulated interruption")

        with monkeypatch.context() as patch:
            patch.setattr(cli, "_lane_checkpoint_publication", crash)
            assert self.deliver(lane_id) == 2
        [final] = _committed_artifacts(self.store, lane_id)
        return final

    def abort(self, monkeypatch: pytest.MonkeyPatch, code: int = 3) -> None:
        """Deliver l1 again while its last check before publication refuses it."""

        def refuse(*args, **kwargs):  # noqa: ANN002, ANN003
            if kwargs.get("terminal"):
                raise lanes.LaneError("simulated terminal refusal")
            return real(*args, **kwargs)

        real = cli._lane_candidate
        with monkeypatch.context() as patch:
            patch.setattr(cli, "_lane_candidate", refuse)
            assert self.deliver() == code

    def row(self, lane_id: str = "l1") -> dict:
        return lanes.load_lanes(self.store)["lanes"][lane_id]

    def change(self, edit) -> None:  # noqa: ANN001
        data = lanes.load_lanes(self.store)
        edit(data["lanes"])
        lanes.save_lanes(self.store, data)

    def overlap(self) -> None:
        """A lane on the same path as l1, so l1 cannot be restored yet."""
        self.change(lambda rows: rows.update(l2={**rows["l1"]["publish_pending"]["lane_snapshot"], "lane_id": "l2"}))

    def set_aside(self) -> list[Path]:
        return sorted((self.store.dir / "lane-deliveries" / ".recovery-quarantine").glob("*"))

    def listed(self, capsys: pytest.CaptureFixture[str]) -> dict:
        """l1 as `lane status --json` shows it."""
        capsys.readouterr()
        assert _run_raw(["lane", "status", "--json"], self.root) == 0
        [row] = [row for row in json.loads(capsys.readouterr().out) if row["lane_id"] == "l1"]
        return row


def _fail_the_move(monkeypatch: pytest.MonkeyPatch, lane: _Lanes, final: Path) -> str:
    """One abort that saves the planned place and then cannot move the file; returns the planned place."""
    real_replace = os.replace

    def replace(src, dst, **kwargs):  # noqa: ANN001, ANN003
        if Path(src) == final:
            raise PermissionError(errno.EACCES, "the file is in use", str(src))
        return real_replace(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        lane.abort(monkeypatch, code=2)
    assert final.is_file() and lane.set_aside() == []
    return lane.row()["recovery_quarantined_final"]


@pytest.mark.parametrize("earlier", [False, True], ids=["first-record", "replaces-an-earlier-record"])
def test_an_aborted_delivery_records_and_names_the_place_of_its_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], earlier: bool
) -> None:
    lane = _Lanes(tmp_path, "l1")
    if earlier:
        lane.change(lambda rows: rows["l1"].update(delivery_recovery=EARLIER))
    before = lane.row()
    final = lane.leave_final(monkeypatch)
    content, transaction = final.read_bytes(), lane.row()["delivery_transaction_id"]
    capsys.readouterr()
    lane.abort(monkeypatch)
    err = capsys.readouterr().err
    [place] = lane.set_aside()
    assert not final.exists() and place.read_bytes() == content
    assert str(place) in err and "lane status --json" in err and "restored active" in err
    row = lane.row()
    record = row.pop("delivery_recovery")
    before.pop("delivery_recovery", None)
    assert row == before  # apart from the record, the lane is exactly as it was
    assert (record["quarantined_final"], record["transaction_id"]) == (str(place), transaction)
    assert record["at"] and record["reason"]
    assert lane.listed(capsys)["delivery_recovery"] == record


def test_an_abort_without_a_final_restores_the_lane_exactly_and_names_no_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lane = _Lanes(tmp_path, "l1")
    lane.change(lambda rows: rows["l1"].update(delivery_recovery=EARLIER))
    before = lane.row()
    lane.abort(monkeypatch)
    assert "set aside" not in capsys.readouterr().err
    assert lane.row() == before and lane.set_aside() == []


def test_the_place_survives_a_restore_that_waits_for_an_overlapping_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The file moves in the first try; the later one finds no final and takes the place from the row."""
    lane = _Lanes(tmp_path, "l1")
    lane.leave_final(monkeypatch)
    lane.overlap()
    capsys.readouterr()
    assert lane.deliver() == 3
    err = capsys.readouterr().err
    [place] = lane.set_aside()
    assert "terminal HOLD" in err and str(place) in err and "lane status --json" in err
    assert lane.listed(capsys)["recovery_quarantined_final"] == str(place)

    lane.change(lambda rows: rows.pop("l2"))
    lane.abort(monkeypatch)
    err = capsys.readouterr().err
    assert "restored active" in err and str(place) in err
    row = lane.row()
    assert row["status"] == lanes.STATUS_ACTIVE and "recovery_quarantined_final" not in row
    assert row["delivery_recovery"]["quarantined_final"] == str(place) and lane.set_aside() == [place]


def test_a_delivery_that_completes_after_the_wait_keeps_the_place_of_the_file_set_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lane = _Lanes(tmp_path, "l1")
    lane.leave_final(monkeypatch)
    lane.overlap()
    assert lane.deliver() == 3
    [place] = lane.set_aside()
    lane.change(lambda rows: rows.pop("l2"))
    assert lane.deliver() == 0
    row = lane.row()
    assert row["publish_pending"] is False and row["recovery_quarantined_final"] == str(place)
    assert len(_committed_artifacts(lane.store, "l1")) == 1


@pytest.mark.parametrize("readable", [True, False], ids=["place-is-empty", "place-cannot-be-checked"])
def test_a_retry_that_publishes_clears_the_planned_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    """The abort stops between saving the plan and moving the file; then the delivery goes through."""
    lane = _Lanes(tmp_path, "l1")
    final = lane.leave_final(monkeypatch)
    planned = _fail_the_move(monkeypatch, lane, final)
    real_lstat, denied = os.lstat, []

    def lstat(path, **kwargs):  # noqa: ANN001, ANN003
        if not readable and str(path) == planned:
            denied.append(path)
            raise PermissionError(errno.EACCES, "access denied", str(path))
        return real_lstat(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", lstat)
        assert lane.deliver() == 0
    row = lane.row()
    assert row["publish_pending"] is False and final.is_file()
    assert ("recovery_quarantined_final" in row) is bool(denied) is (not readable)


def test_an_abort_after_a_failed_move_records_the_new_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lane = _Lanes(tmp_path, "l1")
    final = lane.leave_final(monkeypatch)
    planned = _fail_the_move(monkeypatch, lane, final)
    lane.abort(monkeypatch)
    [place] = lane.set_aside()
    assert lane.row()["delivery_recovery"]["quarantined_final"] == str(place) != planned


@pytest.mark.parametrize("held", [False, True], ids=["restored", "held"])
def test_an_empty_planned_place_is_never_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], held: bool
) -> None:
    """The move failed, and then somebody moved the file elsewhere by hand."""
    lane = _Lanes(tmp_path, "l1")
    final = lane.leave_final(monkeypatch)
    planned = _fail_the_move(monkeypatch, lane, final)
    final.replace(tmp_path / "moved-by-hand.json")
    if held:
        lane.overlap()
    capsys.readouterr()
    lane.abort(monkeypatch)
    err = capsys.readouterr().err
    assert planned not in err and "set aside" not in err
    row = lane.row()
    assert row["status"] == (lanes.STATUS_DELIVERED if held else lanes.STATUS_ACTIVE)
    assert "recovery_quarantined_final" not in row and "delivery_recovery" not in row


@pytest.mark.parametrize("disk_fills", ["before-the-move", "after-the-move"])
def test_a_failed_save_in_the_abort_never_loses_the_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disk_fills: str
) -> None:
    lane = _Lanes(tmp_path, "l1")
    final = lane.leave_final(monkeypatch)
    content, real_save, refused = final.read_bytes(), lanes.save_lanes, []

    def save(store: Store, data: dict) -> None:
        if disk_fills == "before-the-move" or not final.exists():
            refused.append(True)
            raise OSError(errno.ENOSPC, "No space left on device")
        real_save(store, data)

    with monkeypatch.context() as patch:
        patch.setattr(lanes, "save_lanes", save)
        lane.abort(monkeypatch, code=2)
    assert refused and lane.row()["status"] == lanes.STATUS_DELIVERED
    if disk_fills == "before-the-move":
        assert final.read_bytes() == content and lane.set_aside() == []
    else:
        assert [str(path) for path in lane.set_aside()] == [lane.row()["recovery_quarantined_final"]]
    lane.abort(monkeypatch)
    [place] = lane.set_aside()
    assert lane.row()["delivery_recovery"]["quarantined_final"] == str(place) and place.read_bytes() == content


@pytest.mark.parametrize("looker", [lanes, cli], ids=["lookup-before-the-abort", "abort"])
def test_a_final_that_cannot_be_checked_stops_the_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], looker
) -> None:  # noqa: ANN001
    """Before, "access denied" could read as "not there" (Python 3.14), and the lane was restored over its final."""
    lane = _Lanes(tmp_path, "l1")
    final = lane.leave_final(monkeypatch)
    before, content = lane.row(), final.read_bytes()
    real_lstat, real_exists, denied = os.lstat, Path.exists, []

    def lstat(path, **kwargs):  # noqa: ANN001, ANN003
        if str(path) == str(final) and sys._getframe(1).f_globals["__name__"] == looker.__name__:
            denied.append(path)
            raise PermissionError(errno.EACCES, "access denied", str(path))
        return real_lstat(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", lstat)
        patch.setattr(Path, "exists", lambda path, **kw: str(path) != str(final) and real_exists(path, **kw))
        capsys.readouterr()
        lane.abort(monkeypatch, code=2)
    err = capsys.readouterr().err
    assert denied and "access denied" in err and final.name in err
    assert lane.row() == before and final.read_bytes() == content and lane.set_aside() == []
    lane.abort(monkeypatch)
    assert len(lane.set_aside()) == 1


def test_a_delivery_that_waited_across_the_abort_is_refused_once_and_then_goes_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The accepted effect: the restored lane carries a new record, so it counts as changed for the waiting lane."""
    lane = _Lanes(tmp_path, "l1", "l2")
    lane.leave_final(monkeypatch, "l2")
    lane.leave_final(monkeypatch)
    lane.abort(monkeypatch)
    capsys.readouterr()
    assert lane.deliver("l2") == 3
    err = capsys.readouterr().err
    assert "active-lane set changed" in err and "restored active" in err
    assert lane.row("l2")["status"] == lanes.STATUS_ACTIVE
    assert lane.deliver("l2") == 0
    assert lane.row("l2")["publish_pending"] is False
