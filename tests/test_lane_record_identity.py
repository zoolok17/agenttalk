"""#834: a lane is known by its registry key (the name its record is stored under in lanes.json), never by the id
written inside its record. A record whose inside id differs from its key, or is missing, is damaged: every lane command
refuses it with a plain reason before it changes anything, nothing repairs it silently, `lane status` shows it under
its key, marked damaged, and the overlap check no longer skips a record by its inside id.

Real lane commands and real Git in a throwaway repository: two lanes, l1 and l2, each with its own checkout and
branch; l2 has one commit. The record stored under l1 is then damaged by hand, three ways: only its inside id says
"l2" (`inside-id`), the whole record is a copy of l2's (`copy`), or its inside id is removed (`missing`). Every test
also checks that l2's checkout, l2's branch and the stored records are exactly as they were."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import threading

import pytest

from agenttalk import lanes
from agenttalk.store import Store
from test_lanes import _branch, _branch_tips, _commit, _git, _repo, _run_raw

MISMATCH = "lane row l1 holds the lane id l2; the two must match"
MISSING = "lane row l1 holds no lane id"
# the advice for a row copied from another lane
COPIED_ROW_ADVICE = "restore this lane's own record or remove the lane and provision it again"


def _assign(root: Path, base: str, lane_id: str, path: str, *, worktree: bool = True) -> None:
    assert _run_raw(_assign_argv(root, base, lane_id, path, worktree=worktree), root) == 0


def _assign_argv(root: Path, base: str, lane_id: str, path: str, *, worktree: bool = True) -> list[str]:
    argv = [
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
        _branch(root),
        "--path",
        path,
    ]
    if worktree:
        argv += ["--worktrees-root", str(root / ".worktrees")]
    else:
        argv += ["--advisory", "--no-worktree", "--worktree-waiver-reason", "identity test"]
    return argv


@pytest.fixture
def estate(tmp_path):
    """Lanes l1 and l2, each with a checkout and branch; l2 has one commit. Returns (root, store, l1, l2 checkouts)."""
    root, base = _repo(tmp_path)
    _assign(root, base, "l1", "src/core/one")
    _assign(root, base, "l2", "src/core/two")
    store = Store(root)
    rows = lanes.load_lanes(store)["lanes"]
    l1, l2 = Path(rows["l1"]["worktree_path"]), Path(rows["l2"]["worktree_path"])
    (l2 / "src" / "core" / "two").mkdir(parents=True)
    _commit(l2, "src/core/two/x.py", "l2 work\n")
    return root, store, l1, l2


def _rows(store: Store) -> dict:
    return json.loads(lanes.lanes_path(store).read_text(encoding="utf-8"))


def _write_rows(store: Store, data: dict) -> None:
    lanes.lanes_path(store).write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def _damage(store: Store, kind: str, **fields) -> None:
    """Damage the record stored under l1 (then apply `fields` to it), written straight to lanes.json."""
    data = _rows(store)
    if kind == "copy":
        data["lanes"]["l1"] = copy.deepcopy(data["lanes"]["l2"])
    elif kind == "inside-id":
        data["lanes"]["l1"]["lane_id"] = "l2"
    else:
        del data["lanes"]["l1"]["lane_id"]
    data["lanes"]["l1"].update(fields)
    _write_rows(store, data)


def _reason(kind: str) -> str:
    return MISSING if kind == "missing" else MISMATCH


def _snapshot(root: Path, store: Store, *checkouts: Path) -> tuple:
    """What must not change: the stored records (bytes), every branch tip, each checkout and its files."""
    return (
        lanes.lanes_path(store).read_bytes(),
        _branch_tips(root),
        [
            (c.is_dir(), sorted(p.relative_to(c).as_posix() for p in c.rglob("*") if ".git" not in p.parts))
            for c in checkouts
        ],
    )


def _deliveries(store: Store) -> list[str]:
    folder = store.dir / lanes.DELIVERIES_DIRNAME
    return sorted(p.name for p in folder.rglob("*") if p.is_file()) if folder.exists() else []


DAMAGE = ["inside-id", "copy", "missing"]


# 1 -------------------------------------------------------------------------------------------------------- abandon
@pytest.mark.parametrize("kind", DAMAGE)
def test_834_abandon_refuses_a_damaged_record_and_marks_nothing(estate, capsys, kind):
    """On master the record became "abandoned" (exit 0) and only the clean-up was refused."""
    root, store, l1, l2 = estate
    _damage(store, kind)
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _run_raw(["lane", "abandon", "--id", "l1"], root)

    err = capsys.readouterr().err
    assert code == 2, err
    assert _reason(kind) in err and COPIED_ROW_ADVICE in err, err
    assert _snapshot(root, store, l1, l2) == before


# 2 --------------------------------------------------------------------------------------------------------- gc
@pytest.mark.parametrize("kind", DAMAGE)
def test_834_gc_delete_keeps_a_damaged_records_checkout_and_branch_and_says_why(estate, capsys, kind):
    """On master gc removed l1's checkout and branch for an abandoned record whose inside id was l2, without a word;
    for a copied record it printed advice about another field. Every other lane is still handled in the same run."""
    root, store, l1, l2 = estate
    _damage(store, kind, status=lanes.STATUS_ABANDONED)
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _run_raw(["lane", "gc", "--delete"], root)

    out, err = capsys.readouterr()
    assert code == 0, err
    assert _snapshot(root, store, l1, l2) == before
    assert f"agenttalk lane gc: l1: worktree kept: {_reason(kind)}" in err, err
    assert "worktree_toplevel_canonical" not in err, err
    assert "  l1: " in out and "  l2: " in out, out  # l2 is still judged, in the same run


# 3 --------------------------------------------------------------------------------- deliver with a checkout (control)
@pytest.mark.parametrize("kind", DAMAGE)
def test_834_deliver_with_a_checkout_refuses_at_the_start(estate, capsys, kind):
    root, store, l1, l2 = estate
    _damage(store, kind)
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _run_raw(["lane", "deliver", "--id", "l1", "--from", "dev"], root)

    err = capsys.readouterr().err
    assert code != 0 and _reason(kind) in err, err
    assert _snapshot(root, store, l1, l2) == before and _deliveries(store) == []


# 4 ------------------------------------------------------------------------------------- a lane without a checkout
def test_834_a_lane_without_a_checkout_is_neither_checked_nor_delivered_under_another_id(estate, capsys):
    """On master `lane check` said GO, and `lane deliver` wrote a prepared delivery named for l2, marked l3 delivered,
    and `lane status` then listed l2 as the lane needing recovery."""
    root, store, l1, l2 = estate
    base = lanes.load_lanes(store)["lanes"]["l1"]["base_sha"]
    _assign(root, base, "l3", "src/core/three", worktree=False)
    data = _rows(store)
    data["lanes"]["l3"]["lane_id"] = "l2"
    _write_rows(store, data)
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    assert _run_raw(["lane", "check", "--id", "l3"], root) == 2
    assert "lane row l3 holds the lane id l2" in capsys.readouterr().err
    assert _run_raw(["lane", "deliver", "--id", "l3", "--from", "dev"], root) == 2
    assert "lane row l3 holds the lane id l2" in capsys.readouterr().err
    assert _snapshot(root, store, l1, l2) == before and _deliveries(store) == []
    assert lanes.load_lanes(store)["lanes"]["l3"]["status"] == lanes.STATUS_ACTIVE
    assert _run_raw(["lane", "status"], root) == 0
    assert "recovery lanes" not in capsys.readouterr().out


# 5 -------------------------------------------------------------------------------------------------------- overlap
def test_834_a_damaged_record_that_names_the_checked_lane_still_counts_as_an_overlap(estate, capsys):
    """l1's record says it is l2 and claims l2's path. On master `lane check --id l2` skipped it (the inside ids match)
    and said GO; the overlap is real, so it is a HOLD naming the record by its key."""
    root, store, l1, l2 = estate
    _damage(store, "inside-id", path_subset=["src/core/two"])
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _run_raw(["lane", "check", "--id", "l2"], root)

    out = capsys.readouterr().out
    assert code == 3, out
    assert f"HOLD[{lanes.HOLD_ACTIVE_LANE_OVERLAP}]" in out and "also falls in active lane 'l1'" in out, out
    assert _snapshot(root, store, l1, l2) == before


def test_834_compute_verdict_skips_only_the_checked_lanes_own_key():
    from test_lanes import _changed, _cls, _ev, _lane

    damaged = _lane(lane_id="l2", path_subset=["src/core/sub"])  # stored under l1, says it is l2
    checked = _lane(lane_id="l2", path_subset=["src/core/sub"])
    verdict = _ev(
        checked, _changed("src/core/sub/x.py"), {"src/core/sub/x.py": _cls(["core"])}, active_lanes=[("l1", damaged)]
    )
    holds = [h for h in verdict["holds"] if h["code"] == lanes.HOLD_ACTIVE_LANE_OVERLAP]
    assert holds and "active lane 'l1'" in holds[0]["detail"]
    own = _ev(
        checked, _changed("src/core/sub/x.py"), {"src/core/sub/x.py": _cls(["core"])}, active_lanes=[("l2", checked)]
    )
    assert lanes.HOLD_ACTIVE_LANE_OVERLAP not in {h["code"] for h in own["holds"]}


# 6 ------------------------------------------------------------------------------- identity before the running check
def test_834_abandon_gives_the_identity_reason_before_looking_for_a_running_session(estate, capsys):
    root, store, l1, l2 = estate
    (store.dir / "supervisor-state.json").write_text(
        json.dumps({"agents": {"claude-dev": {"phase": "launched", "cwd": str(l1)}}}), encoding="utf-8"
    )
    _damage(store, "inside-id")
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _run_raw(["lane", "abandon", "--id", "l1"], root)

    err = capsys.readouterr().err
    assert code == 2 and MISMATCH in err and "active or pending launch" not in err, err
    assert _snapshot(root, store, l1, l2) == before


# 7 ---------------------------------------------------------------------------------------------- recover, restamp
def test_834_recover_refuses_a_damaged_record_and_changes_nothing(estate, capsys):
    """On master `lane recover` put the damaged record back to active, its inside id still wrong."""
    root, store, l1, l2 = estate
    _damage(store, "inside-id", status=lanes.STATUS_DELIVERED, publish_pending={"transaction_id": "t" * 32})
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _run_raw(["lane", "recover", "--id", "l1", "--reason", "identity test"], root)

    err = capsys.readouterr().err
    assert code == 2 and MISMATCH in err, err
    assert _snapshot(root, store, l1, l2) == before


@pytest.mark.parametrize(
    "command",
    [
        ["lane", "restamp", "--id", "l1", "--from", "lead", "--reason", "identity test"],
        ["lane", "workspace", "--id", "l1"],
    ],
    ids=["restamp", "workspace"],
)
def test_834_restamp_and_workspace_refuse_a_damaged_record(estate, capsys, command):
    root, store, l1, l2 = estate
    _damage(store, "inside-id")
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _run_raw(command, root)

    captured = capsys.readouterr()
    assert code != 0 and MISMATCH in captured.err, captured
    assert _snapshot(root, store, l1, l2) == before


# 8 ------------------------------------------------------------------------------------------------------- status
@pytest.mark.parametrize("kind", DAMAGE)
def test_834_status_shows_a_damaged_record_under_its_key_marked_damaged(estate, capsys, kind):
    """On master the inside-id record was listed as "l2", so two lines carried that name. JSON shows the stored records
    as they are; only the damaged one also names its key and the reason (#793: record_key, identity_problem)."""
    root, store, l1, l2 = estate
    _damage(store, kind)
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    assert _run_raw(["lane", "status"], root) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert sum(line.startswith("  l1: ") for line in lines) == 1, out
    assert sum(line.startswith("  l2: ") for line in lines) == 1, out
    damaged = lines[[i for i, line in enumerate(lines) if line.startswith("  l1: ")][0] + 1]
    assert damaged.startswith("    DAMAGED: ") and _reason(kind) in damaged, out

    assert _run_raw(["lane", "status", "--json"], root) == 0
    shown = json.loads(capsys.readouterr().out)
    stored = _rows(store)["lanes"]
    marked = [row for row in shown if "identity_problem" in row]  # only the damaged row may carry it
    assert len(marked) == 1 and _reason(kind) in marked[0].pop("identity_problem"), shown
    assert marked[0].pop("record_key") == "l1" and not any("record_key" in row for row in shown), shown
    assert sorted(json.dumps(row, sort_keys=True) for row in shown) == sorted(
        json.dumps(stored[key], sort_keys=True) for key in ("l1", "l2")
    )
    assert _snapshot(root, store, l1, l2) == before


# 10 ----------------------------------------------------------------------------------------------------- controls
def test_834_healthy_records_behave_as_before(estate, capsys):
    """Abandon removes l1's checkout; gc keeps its branch with advice; an advisory lane delivers; status lists each
    lane once with no DAMAGED line; l2 is untouched throughout."""
    root, store, l1, l2 = estate
    l2_before = _snapshot(root, store, l2)[2]
    l2_tip = _branch_tips(root)["refs/heads/lane/l2"]
    assert _run_raw(["lane", "status"], root) == 0
    assert "DAMAGED" not in capsys.readouterr().out

    assert _run_raw(["lane", "abandon", "--id", "l1"], root) == 0
    assert not l1.exists()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    assert "refs/heads/lane/l1" in _branch_tips(root)
    assert "branch -d -- lane/l1" in capsys.readouterr().out

    base = lanes.load_lanes(store)["lanes"]["l2"]["base_sha"]
    _assign(root, base, "l3", "src/core/three", worktree=False)
    assert _run_raw(["lane", "deliver", "--id", "l3", "--from", "dev"], root) == 0
    assert lanes.load_lanes(store)["lanes"]["l3"]["status"] == lanes.STATUS_DELIVERED
    assert _snapshot(root, store, l2)[2] == l2_before and _branch_tips(root)["refs/heads/lane/l2"] == l2_tip
    assert _git(root, "rev-parse", "--verify", "refs/heads/lane/l2")


# 11 ------------------------------------------------------------- fix round 1: damaged between publication and clean-up
@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_834_r1_a_record_damaged_between_publication_and_clean_up_is_refused_and_not_rewritten(
    estate, monkeypatch, capsys, kind
):
    """The maintainers' reader: delivery re-reads the record for its clean-up after publication. If the inside id is
    changed or removed in between (here by a step injected right after the publication is recorded), the clean-up
    used to go on, exit 0, and save `cleanup_failed` and an error into the damaged record. Now it refuses with the
    identity reason and a non-zero exit before the clean-up matches launches against it, and leaves the
    record exactly as the damage left it."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    (l1 / "src" / "core" / "one").mkdir(parents=True)
    _commit(l1, "src/core/one/y.py", "l1 work\n")
    real_checkpoint = cli._lane_checkpoint_publication
    damaged = {}

    def publish_then_damage(*args, **kwargs):
        result = real_checkpoint(*args, **kwargs)
        data = _rows(store)
        if kind == "inside-id":
            data["lanes"]["l1"]["lane_id"] = "l2"
        else:
            del data["lanes"]["l1"]["lane_id"]
        _write_rows(store, data)
        damaged["bytes"] = lanes.lanes_path(store).read_bytes()
        return result

    monkeypatch.setattr(cli, "_lane_checkpoint_publication", publish_then_damage)
    real_launch_use = cli._lane_worktree_launch_use
    matched_after_damage = []

    def launch_use(*args, **kwargs):
        if damaged:  # the clean-up matched launches against the damaged record
            matched_after_damage.append(1)
        return real_launch_use(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_worktree_launch_use", launch_use)
    l2_before = _snapshot(root, store, l2)[1:]
    capsys.readouterr()

    code = _run_raw(["lane", "deliver", "--id", "l1", "--from", "dev"], root)

    err = capsys.readouterr().err
    assert damaged, "the injected step never ran"
    assert code != 0, err
    assert _reason(kind) in err and COPIED_ROW_ADVICE in err, err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]  # no cleanup_failed, no error saved
    assert not matched_after_damage, "the damaged record reached the clean-up's launch matching"
    row = _rows(store)["lanes"]["l1"]
    assert row.get("worktree_state") != lanes.STATUS_CLEANUP_FAILED and "worktree_cleanup_error" not in row
    assert l1.is_dir() and (l1 / "src" / "core" / "one" / "y.py").exists()
    assert _snapshot(root, store, l2)[1:] == l2_before


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_834_r1_the_clean_up_checkpoint_does_not_write_into_a_record_damaged_during_the_clean_up(
    estate, monkeypatch, capsys, kind
):
    """The same gap one step later: the record is damaged after the clean-up's re-read was checked, while the clean-up
    runs (here at its checkout verification). The clean-up then stops ("lane changed before teardown"), and its
    checkpoint used to save `cleanup_failed` and that error into the damaged record. The checkpoint re-reads the
    record under the lock, so it now refuses with the identity reason and writes nothing."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    (l1 / "src" / "core" / "one").mkdir(parents=True)
    _commit(l1, "src/core/one/y.py", "l1 work\n")
    real_verify = cli._verify_lane_worktree
    damaged = {}

    def verify_then_damage(*args, **kwargs):
        result = real_verify(*args, **kwargs)
        if kwargs.get("for_removal") and not damaged:
            data = _rows(store)
            if kind == "inside-id":
                data["lanes"]["l1"]["lane_id"] = "l2"
            else:
                del data["lanes"]["l1"]["lane_id"]
            _write_rows(store, data)
            damaged["bytes"] = lanes.lanes_path(store).read_bytes()
        return result

    monkeypatch.setattr(cli, "_verify_lane_worktree", verify_then_damage)
    l2_before = _snapshot(root, store, l2)[1:]
    capsys.readouterr()

    code = _run_raw(["lane", "deliver", "--id", "l1", "--from", "dev"], root)

    err = capsys.readouterr().err
    assert damaged, "the injected step never ran"
    assert code != 0, err
    assert _reason(kind) in err and COPIED_ROW_ADVICE in err, err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]
    row = _rows(store)["lanes"]["l1"]
    assert row.get("worktree_state") != lanes.STATUS_CLEANUP_FAILED and "worktree_cleanup_error" not in row
    assert l1.is_dir() and (l1 / "src" / "core" / "one" / "y.py").exists()
    assert _snapshot(root, store, l2)[1:] == l2_before


# 12 ------------------------------------------------------------------- fix round 2: wrap --lane-id starts a session
_CHILD = """import os, sys
open(os.path.join(os.getcwd(), "child-was-here.txt"), "w").write(os.getcwd())
"""


@pytest.mark.parametrize("kind", ["copy", "inside-id"], ids=["whole-copied-row", "id-only"])
def test_834_r2_wrap_on_a_lane_refuses_a_damaged_record_and_starts_no_child(estate, tmp_path, kind):
    """The maintainers' reader (P1): B's whole saved row copied under key A, then a real `wrap --lane-id a` with a
    harmless child: the child started in B's checkout. The id-only control keeps A's paths, so it did not show it. Now
    both are refused with the identity reason before the lane token is taken: no child starts, nothing is written in
    either checkout, lanes.json is unchanged and no token is left."""
    import os
    import subprocess
    import sys

    root, store, l1, l2 = estate
    _damage(store, kind)
    before = _snapshot(root, store, l1, l2)
    child = tmp_path / "child.py"
    child.write_text(_CHILD, encoding="utf-8")
    src = Path(__file__).resolve().parents[1] / "src"
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENTTALK_")}
    env.update(PYTHONPATH=str(src), AGENTTALK_PY=sys.executable, PYTHONDONTWRITEBYTECODE="1")

    result = subprocess.run(  # noqa: S603 - test-only, fixed argv
        [
            sys.executable,
            "-m",
            "agenttalk",
            "--root",
            str(root),
            "wrap",
            "--for",
            "dev",
            "--cli",
            "claude",
            "--lane-id",
            "l1",
            "--",
            getattr(sys, "_base_executable", sys.executable),
            str(child),
        ],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(root),
        timeout=180,
    )

    assert not (l1 / "child-was-here.txt").exists() and not (l2 / "child-was-here.txt").exists(), "a child started"
    assert result.returncode != 0, result.stderr
    assert MISMATCH in result.stderr and COPIED_ROW_ADVICE in result.stderr, result.stderr
    assert _snapshot(root, store, l1, l2) == before
    assert lanes.lanes_path(store).read_bytes() == before[0]
    from agenttalk import lane_occupancy

    assert lane_occupancy.peek(store, "l1") is None, "an occupancy token was left on the lane"


def test_834_r2_wrap_refuses_a_record_damaged_after_the_lane_token_is_taken(estate, tmp_path, monkeypatch, capsys):
    """The second read: wrap reads the record again under the lane token, and that row gives the launch folder. A row
    copied from lane l2 after the first read (here right after the token is taken) must be refused too: no child
    starts in either checkout and lanes.json keeps the bytes the damage left."""
    import sys

    from agenttalk import cli, lane_occupancy

    root, store, l1, l2 = estate
    child = tmp_path / "child.py"
    child.write_text(_CHILD, encoding="utf-8")
    real_hold = lane_occupancy.hold
    damaged = {}

    def hold_then_damage(store_, lane_id):
        result = real_hold(store_, lane_id)
        _damage(store, "copy")
        damaged["bytes"] = lanes.lanes_path(store).read_bytes()
        return result

    monkeypatch.setattr(lane_occupancy, "hold", hold_then_damage)
    capsys.readouterr()
    try:
        code = cli.main(
            [
                "--root",
                str(root),
                "wrap",
                "--for",
                "dev",
                "--cli",
                "claude",
                "--lane-id",
                "l1",
                "--",
                getattr(sys, "_base_executable", sys.executable),
                str(child),
            ]
        )
    finally:
        held = lane_occupancy._HELD.pop("l1", None)
        if held is not None:
            lane_occupancy._close(held)
    err = capsys.readouterr().err

    assert damaged, "the injected step never ran"
    assert not (l1 / "child-was-here.txt").exists() and not (l2 / "child-was-here.txt").exists(), "a child started"
    assert code != 0, err
    assert MISMATCH in err and COPIED_ROW_ADVICE in err, err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]


@pytest.mark.parametrize("kind", ["copy", "inside-id"], ids=["whole-copied-row", "id-only"])
def test_834_r2_wrap_refuses_a_damaged_record_before_it_takes_the_lane_token(
    estate, tmp_path, monkeypatch, capsys, kind
):
    """The first read: a record already damaged when wrap starts is refused before the lane token is taken, so no
    claim is made on the lane in its name (the lead's ruling: the preflight row, before `lane_occupancy.hold`)."""
    import sys

    from agenttalk import cli, lane_occupancy

    root, store, l1, l2 = estate
    _damage(store, kind)
    before = lanes.lanes_path(store).read_bytes()
    child = tmp_path / "child.py"
    child.write_text(_CHILD, encoding="utf-8")
    real_hold = lane_occupancy.hold
    held = []

    def hold(store_, lane_id):
        held.append(lane_id)
        return real_hold(store_, lane_id)

    monkeypatch.setattr(lane_occupancy, "hold", hold)
    capsys.readouterr()
    try:
        code = cli.main(
            [
                "--root",
                str(root),
                "wrap",
                "--for",
                "dev",
                "--cli",
                "claude",
                "--lane-id",
                "l1",
                "--",
                getattr(sys, "_base_executable", sys.executable),
                str(child),
            ]
        )
    finally:
        token = lane_occupancy._HELD.pop("l1", None)
        if token is not None:
            lane_occupancy._close(token)
    err = capsys.readouterr().err

    assert held == [], "the lane token was taken for a damaged record"
    assert code != 0 and MISMATCH in err, err
    assert not (l1 / "child-was-here.txt").exists() and not (l2 / "child-was-here.txt").exists()
    assert lanes.lanes_path(store).read_bytes() == before


# 13 --------------------------------------------- fix round 3 (review bot): the delivery's re-bind and publication
# The record is damaged in the middle of a delivery, after its provisional save. Before this round the terminal binding
# and the publication marker were saved into the damaged record and a consumable final was published; only the later
# clean-up check refused it (exit 2). Now the re-bind and the publication step refuse it first and write nothing.
def _l1_work(l1: Path) -> None:
    (l1 / "src" / "core" / "one").mkdir(parents=True)
    _commit(l1, "src/core/one/y.py", "l1 work\n")


def _damage_now(store: Store, kind: str) -> bytes:
    _damage(store, kind)
    return lanes.lanes_path(store).read_bytes()


def _consumable_finals(store: Store, lane_id: str = "l1") -> list[str]:
    """The committed finals of `lane_id` that a reader would accept as evidence now (live marker included)."""
    folder = store.dir / lanes.DELIVERIES_DIRNAME
    accepted = []
    for path in sorted(folder.glob(f"{lane_id}-*.json")) if folder.exists() else []:
        head = json.loads(path.read_text(encoding="utf-8")).get("delivered_head")
        try:
            lanes.validate_delivery_artifact(
                path, lane_id=lane_id, head_sha=str(head), store=store, require_isolation=True, require_live_marker=True
            )
        except lanes.LaneError:
            continue
        accepted.append(path.name)
    return accepted


def _deliver_l1(root: Path) -> int:
    return _run_raw(["lane", "deliver", "--id", "l1", "--from", "dev"], root)


@pytest.mark.parametrize("kind", ["inside-id", "missing", "healthy"])
def test_996_target_advance_during_rebind_preserves_damaged_row(estate, monkeypatch, capsys, kind):
    from agenttalk import cli

    root, store, l1, _ = estate
    _l1_work(l1)
    lane_head = _git(l1, "rev-parse", "HEAD")
    lane_branch = _git(l1, "symbolic-ref", "HEAD")
    target = _branch(root)
    _git(root, "checkout", "-qb", "advance-target")
    (root / "src" / "core" / "one").mkdir(parents=True, exist_ok=True)
    advanced = _commit(root, "src/core/one/y.py", "conflicting target\n")
    _git(root, "checkout", "-q", target)
    real = cli._lane_candidate
    injected = {}

    def damage_during_terminal(*args, **kwargs):
        if kwargs.get("terminal") and not injected:
            if kind != "healthy":
                injected["bytes"] = _damage_now(store, kind)
            else:
                injected["bytes"] = lanes.lanes_path(store).read_bytes()
            _git(root, "update-ref", f"refs/heads/{target}", advanced)
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_candidate", damage_during_terminal)
    capsys.readouterr()
    code = _deliver_l1(root)
    err = capsys.readouterr().err
    assert injected
    if kind == "healthy":
        assert code == 3 and _rows(store)["lanes"]["l1"]["status"] == lanes.STATUS_ACTIVE
    else:
        assert code == 2 and _reason(kind) in err
        assert lanes.lanes_path(store).read_bytes() == injected["bytes"]
        assert l1.is_dir() and _git(l1, "rev-parse", "HEAD") == lane_head
        assert _git(l1, "symbolic-ref", "HEAD") == lane_branch
        row = _rows(store)["lanes"]["l1"]
        assert isinstance(row["publish_pending"], dict)
        assert Path(row["publish_pending"]["prepared_artifact"]).exists()
        monkeypatch.undo()
        data = _rows(store)
        data["lanes"]["l1"]["lane_id"] = "l1"
        _write_rows(store, data)
        assert _deliver_l1(root) == 3  # target is still advanced: no stale GO
        assert _rows(store)["lanes"]["l1"]["status"] == lanes.STATUS_ACTIVE


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_996_recovery_refuses_before_quarantining_damaged_row(estate, monkeypatch, capsys, kind):
    from agenttalk import cli
    from test_lanes import _leave_rebound_publish_pending

    root, store, l1, _ = estate
    _l1_work(l1)
    argv = ["lane", "deliver", "--id", "l1", "--from", "dev"]
    _, row = _leave_rebound_publish_pending(root, argv, "l1", monkeypatch)
    final = Path(row["publish_pending"]["committed_artifact"])
    final.write_text('{"damaged": true}', encoding="utf-8")
    original = final.read_bytes()
    real = cli._lane_recovery_final_candidate
    damaged = {}

    def inspect_then_damage(*args, **kwargs):
        result = real(*args, **kwargs)
        damaged["bytes"] = _damage_now(store, kind)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_lane_recovery_final_candidate", inspect_then_damage)
        capsys.readouterr()
        code = _run_raw(["lane", "recover", "--id", "l1", "--reason", "test recovery"], root)
        err = capsys.readouterr().err
    assert code == 2 and _reason(kind) in err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]
    assert final.read_bytes() == original
    quarantine = store.dir / lanes.DELIVERIES_DIRNAME / ".recovery-quarantine"
    assert not quarantine.exists() or not any(quarantine.iterdir())
    data = _rows(store)
    data["lanes"]["l1"]["lane_id"] = "l1"
    _write_rows(store, data)
    assert _run_raw(["lane", "recover", "--id", "l1", "--reason", "test recovery"], root) == 0
    assert not final.exists()


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
@pytest.mark.parametrize("case", ["overlap", "final", "finalization", "checkpoint"])
def test_996_terminal_abort_leaves_row_and_evidence_unchanged(estate, monkeypatch, capsys, kind, case):
    from agenttalk import cli

    root, store, l1, _ = estate
    _l1_work(l1)
    final = None
    if case == "final":
        with monkeypatch.context() as patch:

            def crash(*_args, **_kwargs):
                raise OSError("simulated checkpoint interruption")

            patch.setattr(cli, "_lane_checkpoint_publication", crash)
            assert _deliver_l1(root) == 2
        [final] = (store.dir / lanes.DELIVERIES_DIRNAME).glob("l1-*.json")
        final_bytes = final.read_bytes()
    real = cli._lane_candidate
    damaged = {}
    calls = []

    def damage_and_hold(*args, **kwargs):
        if kwargs.get("terminal"):
            calls.append(True)
        if (
            kwargs.get("terminal")
            and not damaged
            and (case != "finalization" or len(calls) > 2)
            and (case != "checkpoint" or list((store.dir / lanes.DELIVERIES_DIRNAME).glob("l1-*.json")))
        ):
            if case == "overlap":
                data = _rows(store)
                data["lanes"]["l2"]["path_subset"] = ["src/core/one"]
                _write_rows(store, data)
            if case == "checkpoint":
                [path] = (store.dir / lanes.DELIVERIES_DIRNAME).glob("l1-*.json")
                damaged["final"] = path
                damaged["final_bytes"] = path.read_bytes()
            damaged["bytes"] = _damage_now(store, kind)
            raise lanes.LaneError("simulated terminal failure")
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_candidate", damage_and_hold)
    capsys.readouterr()
    code = _deliver_l1(root)
    err = capsys.readouterr().err
    assert code == 2 and _reason(kind) in err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]
    row = _rows(store)["lanes"]["l1"]
    assert isinstance(row["publish_pending"], dict) and "terminal_hold" not in row
    assert Path(row["publish_pending"]["prepared_artifact"]).exists()
    if final is not None:
        assert final.read_bytes() == final_bytes
        quarantine = store.dir / lanes.DELIVERIES_DIRNAME / ".recovery-quarantine"
        assert not quarantine.exists() or not any(quarantine.iterdir())
    if "final" in damaged:
        assert damaged["final"].read_bytes() == damaged["final_bytes"]
        quarantine = store.dir / lanes.DELIVERIES_DIRNAME / ".recovery-quarantine"
        assert not quarantine.exists() or not any(quarantine.iterdir())
    if case != "overlap":
        monkeypatch.undo()
        data = _rows(store)
        data["lanes"]["l1"]["lane_id"] = "l1"
        _write_rows(store, data)
        assert _deliver_l1(root) == 0
        assert _rows(store)["lanes"]["l1"]["publish_pending"] is False


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_996_completion_changed_final_preserves_damaged_row(estate, monkeypatch, capsys, kind):
    from agenttalk import cli

    root, store, l1, _ = estate
    _l1_work(l1)
    real = cli._lane_rebind_pending_delivery
    damaged = {}

    def changed_final(*args, **kwargs):
        pending, error, final = real(*args, **kwargs)
        if kwargs.get("checkpoint") is False and final is not None and error is None:
            damaged["final"] = final
            damaged["final_bytes"] = final.read_bytes()
            damaged["bytes"] = _damage_now(store, kind)
            return pending, error, None
        return pending, error, final

    monkeypatch.setattr(cli, "_lane_rebind_pending_delivery", changed_final)
    capsys.readouterr()
    code = _deliver_l1(root)
    err = capsys.readouterr().err
    assert damaged and code == 2 and _reason(kind) in err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]
    assert damaged["final"].read_bytes() == damaged["final_bytes"]
    assert isinstance(_rows(store)["lanes"]["l1"]["publish_pending"], dict)


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_996_recovery_rechecks_identity_at_checkpoint(estate, monkeypatch, capsys, kind):
    from agenttalk import cli
    from test_lanes import _leave_rebound_publish_pending

    root, store, l1, _ = estate
    _l1_work(l1)
    _leave_rebound_publish_pending(root, ["lane", "deliver", "--id", "l1", "--from", "dev"], "l1", monkeypatch)
    real = cli._lane_recovery_active_snapshot
    damaged = {}

    def snapshot_then_damage(*args, **kwargs):
        result = real(*args, **kwargs)
        damaged["bytes"] = _damage_now(store, kind)
        return result

    monkeypatch.setattr(cli, "_lane_recovery_active_snapshot", snapshot_then_damage)
    capsys.readouterr()
    code = _run_raw(["lane", "recover", "--id", "l1", "--reason", "test recovery"], root)
    err = capsys.readouterr().err
    assert code == 2 and _reason(kind) in err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]


def _pending_final_for_guard(estate, monkeypatch):
    from agenttalk import cli

    root, store, l1, _ = estate
    _l1_work(l1)
    with monkeypatch.context() as patch:

        def crash(*_args, **_kwargs):
            raise OSError("simulated checkpoint interruption")

        patch.setattr(cli, "_lane_checkpoint_publication", crash)
        assert _deliver_l1(root) == 2
    pending = copy.deepcopy(_rows(store)["lanes"]["l1"]["publish_pending"])
    return store, pending, Path(pending["committed_artifact"])


def test_996_abort_refuses_another_transaction_before_quarantine(estate, monkeypatch):
    from agenttalk import cli

    store, pending, final = _pending_final_for_guard(estate, monkeypatch)
    data = _rows(store)
    data["lanes"]["l1"]["delivery_transaction_id"] = "another-transaction"
    data["lanes"]["l1"]["publish_pending"]["transaction_id"] = "another-transaction"
    _write_rows(store, data)
    before, final_bytes = lanes.lanes_path(store).read_bytes(), final.read_bytes()
    with pytest.raises(lanes.LaneError, match="lane transaction changed"):
        cli._lane_abort_terminal_binding(store, "l1", pending, artifact=final)
    assert lanes.lanes_path(store).read_bytes() == before
    assert final.read_bytes() == final_bytes
    quarantine = store.dir / lanes.DELIVERIES_DIRNAME / ".recovery-quarantine"
    assert not quarantine.exists() or not any(quarantine.iterdir())


def test_996_abort_refuses_invalid_snapshot_before_quarantine(estate, monkeypatch):
    from agenttalk import cli

    store, pending, final = _pending_final_for_guard(estate, monkeypatch)
    pending["lane_snapshot"]["status"] = lanes.STATUS_DELIVERED
    before, final_bytes = lanes.lanes_path(store).read_bytes(), final.read_bytes()
    with pytest.raises(lanes.LaneError, match="cannot restore its active lane snapshot"):
        cli._lane_abort_terminal_binding(store, "l1", pending, artifact=final)
    assert lanes.lanes_path(store).read_bytes() == before
    assert final.read_bytes() == final_bytes
    quarantine = store.dir / lanes.DELIVERIES_DIRNAME / ".recovery-quarantine"
    assert not quarantine.exists() or not any(quarantine.iterdir())


def test_996_abort_keeps_prepared_copy_when_reservation_conflicts(estate, monkeypatch):
    from agenttalk import cli

    store, pending, final = _pending_final_for_guard(estate, monkeypatch)
    prepared = Path(pending["prepared_artifact"])
    prepared_bytes = prepared.read_bytes()
    data = _rows(store)
    data["lanes"]["l2"]["path_subset"] = list(pending["lane_snapshot"]["path_subset"])
    _write_rows(store, data)

    with store._exclusive_lock(cli._lane_transaction_lock_path(store, "l1"), what="test transaction lock"):
        assert cli._lane_abort_terminal_binding(store, "l1", pending, artifact=final) == ["l2"]
    assert prepared.is_file(), "the prepared copy was removed despite the conflicting reservation"
    assert prepared.read_bytes() == prepared_bytes


def test_996_prepared_removal_releases_config_lock(estate, monkeypatch):
    from agenttalk import cli

    store, pending, final = _pending_final_for_guard(estate, monkeypatch)
    entered = threading.Event()
    workers = []
    real = cli._lane_remove_prepared

    def writer():
        with store._config_lock():
            entered.set()

    def remove(*args, **kwargs):
        worker = threading.Thread(target=writer)
        workers.append(worker)
        worker.start()
        assert entered.wait(3), "config lock is still held during prepared-file removal"
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_remove_prepared", remove)
    try:
        with store._exclusive_lock(cli._lane_transaction_lock_path(store, "l1"), what="test transaction lock"):
            assert cli._lane_abort_terminal_binding(store, "l1", pending, artifact=final) == []
    finally:
        for worker in workers:
            worker.join(15)
    assert workers and not workers[0].is_alive() and entered.is_set()


def test_996_abort_holds_config_lock_through_quarantine(estate, monkeypatch, capsys):
    from agenttalk import cli

    root, store, l1, _ = estate
    _l1_work(l1)
    with monkeypatch.context() as patch:

        def crash(*_args, **_kwargs):
            raise OSError("simulated checkpoint interruption")

        patch.setattr(cli, "_lane_checkpoint_publication", crash)
        assert _deliver_l1(root) == 2
    row = _rows(store)["lanes"]["l1"]
    pending = row["publish_pending"]
    final = Path(pending["committed_artifact"])
    started, entered = threading.Event(), threading.Event()
    workers, errors = [], []
    real = cli._lane_quarantine_rejected_final

    def writer():
        try:
            started.set()
            with store._config_lock():
                entered.set()
                data = _rows(store)
                data["lanes"]["l2"]["notes"] = "cooperating writer"
                lanes.save_lanes(store, data)
        except Exception as exc:
            errors.append(exc)

    def check_lock(*args, **kwargs):
        worker = threading.Thread(target=writer)
        workers.append(worker)
        worker.start()
        assert started.wait(5)
        assert not entered.wait(0.5), "cooperating writer entered before quarantine"
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_quarantine_rejected_final", check_lock)
    try:
        assert cli._lane_abort_terminal_binding(store, "l1", pending, artifact=final) == []
    finally:
        for worker in workers:
            worker.join(15)
    assert workers and not workers[0].is_alive() and entered.is_set() and not errors
    assert _rows(store)["lanes"]["l2"]["notes"] == "cooperating writer"


def _refused_and_unwritten(store: Store, kind: str, code: int, err: str, damaged: dict) -> None:
    assert damaged, "the injected step never ran"
    assert code == 2 and _reason(kind) in err and COPIED_ROW_ADVICE in err, err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]  # no binding, no marker, no rollback
    assert _consumable_finals(store) == []


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_834_r3_damage_before_the_publication_step_is_refused_before_the_binding(estate, monkeypatch, capsys, kind):
    """The review bot's timing: damaged after the provisional delivery save, before `_lane_prepare_publication`."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    _l1_work(l1)
    real = cli._lane_prepare_publication
    damaged = {}

    def damage_then_prepare(*args, **kwargs):
        damaged["files"] = _deliveries(store)
        damaged["bytes"] = _damage_now(store, kind)
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_prepare_publication", damage_then_prepare)
    capsys.readouterr()

    code = _deliver_l1(root)

    _refused_and_unwritten(store, kind, code, capsys.readouterr().err, damaged)
    assert _deliveries(store) == damaged["files"]  # only the prepared copy, no final


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_834_r3_damage_with_a_change_elsewhere_is_refused_before_any_rollback(estate, monkeypatch, capsys, kind):
    """The re-bind's first read is the only check before its early "world changed" answers. Here another lane changes
    at the same moment, so without that check the delivery is rolled back and the rollback puts the old record over
    the damaged one: the damage disappears without a word (exit 3)."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    _l1_work(l1)
    real = cli._lane_prepare_publication
    damaged = {}

    def damage_and_change_l2_then_prepare(*args, **kwargs):
        damaged["files"] = _deliveries(store)
        data = _rows(store)
        data["lanes"]["l2"]["notes"] = "changed during l1's delivery"
        _write_rows(store, data)
        damaged["bytes"] = _damage_now(store, kind)
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_prepare_publication", damage_and_change_l2_then_prepare)
    capsys.readouterr()

    code = _deliver_l1(root)

    _refused_and_unwritten(store, kind, code, capsys.readouterr().err, damaged)
    assert _deliveries(store) == damaged["files"]


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_834_r3_damage_during_the_rebinds_git_work_is_refused_at_the_binding(estate, monkeypatch, capsys, kind):
    """Damaged while the re-bind re-evaluates the lane (Git work, outside the lock), after its first read passed."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    _l1_work(l1)
    real_eval = cli._lane_eval
    damaged = {}

    def eval_then_damage(*args, **kwargs):
        result = real_eval(*args, **kwargs)
        if not damaged and isinstance(_rows(store)["lanes"]["l1"].get("publish_pending"), dict):
            damaged["files"] = _deliveries(store)
            damaged["bytes"] = _damage_now(store, kind)
        return result

    monkeypatch.setattr(cli, "_lane_eval", eval_then_damage)
    capsys.readouterr()

    code = _deliver_l1(root)

    _refused_and_unwritten(store, kind, code, capsys.readouterr().err, damaged)
    assert _deliveries(store) == damaged["files"]


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_834_r3_damage_just_before_the_final_is_written_leaves_no_consumable_final(estate, monkeypatch, capsys, kind):
    """Damaged after the binding is saved, right before the final file is written: the file is written (the damage is
    not visible to that step), but its marker never is, so it is not evidence."""
    root, store, l1, l2 = estate
    _l1_work(l1)
    real_publish = lanes.publish_delivery_artifact
    damaged = {}

    def damage_then_publish(*args, **kwargs):
        if not damaged:
            damaged["bytes"] = _damage_now(store, kind)
        return real_publish(*args, **kwargs)

    monkeypatch.setattr(lanes, "publish_delivery_artifact", damage_then_publish)
    capsys.readouterr()

    code = _deliver_l1(root)

    _refused_and_unwritten(store, kind, code, capsys.readouterr().err, damaged)


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_834_r3_damage_after_the_final_is_written_is_refused_before_the_marker(estate, monkeypatch, capsys, kind):
    """Damaged after the final file is written and the publication step's own re-bind has passed, just before the
    marker is saved."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    _l1_work(l1)
    real_rebind = cli._lane_rebind_pending_delivery
    calls = []
    damaged = {}

    def rebind_then_damage(*args, **kwargs):
        result = real_rebind(*args, **kwargs)
        calls.append(kwargs.get("checkpoint", True))
        if len(calls) == 3:  # the publication step's re-bind: after the binding and after the final is written
            damaged["files"] = _deliveries(store)
            damaged["bytes"] = _damage_now(store, kind)
        return result

    monkeypatch.setattr(cli, "_lane_rebind_pending_delivery", rebind_then_damage)
    capsys.readouterr()

    code = _deliver_l1(root)

    _refused_and_unwritten(store, kind, code, capsys.readouterr().err, damaged)
    assert calls == [True, False, False]
    assert _deliveries(store) == damaged["files"]
    assert any(name.startswith("l1-") for name in damaged["files"]), damaged["files"]  # the final was written


@pytest.mark.parametrize(
    ("moment", "kind"), [("before-the-publication-step", "inside-id"), ("after-the-final-is-written", "missing")]
)
def test_834_r3_once_the_id_is_corrected_the_same_command_finishes_the_delivery(
    estate, monkeypatch, capsys, moment, kind
):
    """The refusal leaves the delivery in the state a crash would: still pending, nothing consumable. Retried while
    damaged it is refused and nothing changes; once lane_id is corrected the same command finishes it."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    _l1_work(l1)
    damaged = {}
    if moment == "before-the-publication-step":
        real = cli._lane_prepare_publication

        def damage_then_prepare(*args, **kwargs):
            damaged["bytes"] = _damage_now(store, kind)
            return real(*args, **kwargs)

        monkeypatch.setattr(cli, "_lane_prepare_publication", damage_then_prepare)
    else:
        real_publish = lanes.publish_delivery_artifact

        def publish_then_damage(*args, **kwargs):
            result = real_publish(*args, **kwargs)
            if not damaged:
                damaged["bytes"] = _damage_now(store, kind)
            return result

        monkeypatch.setattr(lanes, "publish_delivery_artifact", publish_then_damage)
    capsys.readouterr()
    _refused_and_unwritten(store, kind, _deliver_l1(root), capsys.readouterr().err, damaged)
    monkeypatch.undo()
    assert isinstance(_rows(store)["lanes"]["l1"].get("publish_pending"), dict)

    retried = _deliver_l1(root)
    err = capsys.readouterr().err
    assert retried == 2 and "nothing was changed" in err, err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]

    data = _rows(store)
    data["lanes"]["l1"]["lane_id"] = "l1"
    _write_rows(store, data)
    finished = _deliver_l1(root)
    out, err = capsys.readouterr()
    assert finished == 0 and "delivered lane l1" in out, err
    row = _rows(store)["lanes"]["l1"]
    assert row["publish_pending"] is False and len(_consumable_finals(store)) == 1


def test_834_r3_a_pending_row_copied_from_another_lane_does_not_move_that_lanes_final(estate, monkeypatch, capsys):
    """#996's related case: l2's delivery stopped after its final was written, before its marker; then l2's whole
    pending row is copied under l1's key during l1's delivery. The re-bind used to accept l2's evidence, and its abort
    moved l2's final into the recovery quarantine. Now l1's command refuses first and touches no file of l2."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    _l1_work(l1)

    def stop_before_the_marker(*args, **kwargs):
        raise lanes.LaneError("simulated stop before the marker")

    monkeypatch.setattr(cli, "_lane_checkpoint_publication", stop_before_the_marker)
    assert _run_raw(["lane", "deliver", "--id", "l2", "--from", "dev"], root) == 2
    monkeypatch.undo()
    l2_final = lanes.existing_committed_delivery_artifact(store, _rows(store)["lanes"]["l2"]["publish_pending"])
    assert l2_final is not None
    l2_final = Path(l2_final)
    l2_final_bytes = l2_final.read_bytes()

    real = cli._lane_prepare_publication
    copied = {}

    def copy_then_prepare(*args, **kwargs):
        data = _rows(store)
        data["lanes"]["l1"] = copy.deepcopy(data["lanes"]["l2"])
        _write_rows(store, data)
        copied["bytes"] = lanes.lanes_path(store).read_bytes()
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_lane_prepare_publication", copy_then_prepare)
    capsys.readouterr()

    code = _deliver_l1(root)

    err = capsys.readouterr().err
    assert copied, "the injected step never ran"
    assert code == 2 and MISMATCH in err, err
    assert lanes.lanes_path(store).read_bytes() == copied["bytes"]
    assert l2_final.read_bytes() == l2_final_bytes
    quarantine = store.dir / lanes.DELIVERIES_DIRNAME / ".recovery-quarantine"
    assert not quarantine.exists() or not any(quarantine.iterdir())


# 14 ---------------------------------------------------- fix round 3 (review bot): lane assign --force over damage
def _base(root: Path) -> str:
    return _git(root, "rev-parse", "HEAD").strip()


def _force(root: Path, lane_id: str, path: str, *, worktree: bool) -> int:
    return _run_raw([*_assign_argv(root, _base(root), lane_id, path, worktree=worktree), "--force"], root)


def _damage_row(store: Store, key: str, kind: str) -> None:
    data = _rows(store)
    if kind == "copy":
        data["lanes"][key] = copy.deepcopy(data["lanes"]["l2"])
    elif kind == "inside-id":
        data["lanes"][key]["lane_id"] = "l2"
    else:
        del data["lanes"][key]["lane_id"]
    _write_rows(store, data)


def _row_reason(key: str, kind: str) -> str:
    return f"lane row {key} holds no lane id" if kind == "missing" else f"lane row {key} holds the lane id l2"


@pytest.mark.parametrize("kind", ["inside-id", "missing"])
def test_996_force_refusal_does_not_create_absent_checkout_root(estate, capsys, kind):
    root, store, _, _ = estate
    _damage_row(store, "l1", kind)
    before = lanes.lanes_path(store).read_bytes()
    new_root = root / "new-worktrees"
    argv = _assign_argv(root, _base(root), "l1", "src/core/one")
    argv[argv.index("--worktrees-root") + 1] = str(new_root)
    assert _run_raw([*argv, "--force"], root) == 2
    assert not new_root.exists()
    assert lanes.lanes_path(store).read_bytes() == before


@pytest.mark.parametrize("lane", ["advisory", "checkout"])
@pytest.mark.parametrize("kind", DAMAGE)
def test_834_r3_force_assign_refuses_a_damaged_record_and_changes_nothing(estate, capsys, kind, lane):
    """On 38078c48 force replaced the damaged record without a word (exit 0). A record copied from l2 also left l2's
    checkout in the new record's retained claims, after which l2 itself could no longer be checked or delivered."""
    root, store, l1, l2 = estate
    if lane == "advisory":
        _assign(root, _base(root), "l3", "src/core/three", worktree=False)
    key = "l3" if lane == "advisory" else "l1"
    _damage_row(store, key, kind)
    before = _snapshot(root, store, l1, l2)
    capsys.readouterr()

    code = _force(root, key, "src/core/four", worktree=lane == "checkout")

    err = capsys.readouterr().err
    assert code == 2 and _row_reason(key, kind) in err and "nothing was changed" in err, err
    assert _snapshot(root, store, l1, l2) == before


@pytest.mark.parametrize("kind", DAMAGE)
def test_834_r3_force_assign_refuses_a_record_damaged_after_its_first_read(estate, monkeypatch, capsys, kind):
    """Damaged between force's first read and the read under the lock, right before the record would be replaced."""
    from agenttalk import cli

    root, store, l1, l2 = estate
    _assign(root, _base(root), "l3", "src/core/three", worktree=False)
    real = cli._load_domain_registry
    damaged = {}

    def damage_then_load(*args, **kwargs):
        if not damaged:
            _damage_row(store, "l3", kind)
            damaged["bytes"] = lanes.lanes_path(store).read_bytes()
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "_load_domain_registry", damage_then_load)
    capsys.readouterr()

    code = _force(root, "l3", "src/core/four", worktree=False)

    err = capsys.readouterr().err
    assert damaged, "the injected step never ran"
    assert code == 2 and _row_reason("l3", kind) in err and "nothing was changed" in err, err
    assert lanes.lanes_path(store).read_bytes() == damaged["bytes"]


def test_834_r3_the_two_remedies_still_work_after_force_is_refused(estate, capsys):
    """Only the id wrong: correct it, then force works. A copied record: abandon and gc refuse a damaged record, so it
    is deleted from lanes.json by hand, then a plain assign works, and l2, whose checkout the copy named, checks GO."""
    root, store, l1, l2 = estate
    _assign(root, _base(root), "l3", "src/core/three", worktree=False)
    _damage_row(store, "l3", "inside-id")
    capsys.readouterr()
    assert _force(root, "l3", "src/core/three", worktree=False) == 2
    data = _rows(store)
    data["lanes"]["l3"]["lane_id"] = "l3"
    _write_rows(store, data)
    assert _force(root, "l3", "src/core/three", worktree=False) == 0
    assert _rows(store)["lanes"]["l3"]["lane_id"] == "l3"

    _damage_row(store, "l3", "copy")
    l2_record = _rows(store)["lanes"]["l2"]
    assert _force(root, "l3", "src/core/four", worktree=False) == 2
    assert _rows(store)["lanes"]["l2"] == l2_record
    data = _rows(store)
    del data["lanes"]["l3"]
    _write_rows(store, data)
    _assign(root, _base(root), "l3", "src/core/four", worktree=False)
    assert "occupancy_worktrees" not in _rows(store)["lanes"]["l3"]
    capsys.readouterr()
    code = _run_raw(["lane", "check", "--id", "l2"], root)
    assert code == 0, capsys.readouterr().err
