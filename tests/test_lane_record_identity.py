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

import pytest

from agenttalk import lanes
from agenttalk.store import Store
from test_lanes import _branch, _branch_tips, _commit, _git, _repo, _run_raw

MISMATCH = "lane row l1 holds the lane id l2; the two must match"
MISSING = "lane row l1 holds no lane id"
# the advice for a row copied from another lane
COPIED_ROW_ADVICE = "restore this lane's own record or remove the lane and provision it again"


def _assign(root: Path, base: str, lane_id: str, path: str, *, worktree: bool = True) -> None:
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
    assert _run_raw(argv, root) == 0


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
    """On master the inside-id record was listed as "l2", so two lines carried that name. JSON is unchanged: the stored
    records, as they are."""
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
    assert sorted(json.dumps(row, sort_keys=True) for row in shown) == sorted(
        json.dumps(stored[key], sort_keys=True) for key in ("l1", "l2")
    )
    assert _snapshot(root, store, l1, l2) == before


# 10 ----------------------------------------------------------------------------------------------------- controls
def test_834_healthy_records_behave_as_before(estate, capsys):
    """Abandon removes l1's checkout; gc --delete then deletes its branch; an advisory lane delivers; status lists each
    lane once with no DAMAGED line; l2 is untouched throughout."""
    root, store, l1, l2 = estate
    l2_before = _snapshot(root, store, l2)[2]
    l2_tip = _branch_tips(root)["refs/heads/lane/l2"]
    assert _run_raw(["lane", "status"], root) == 0
    assert "DAMAGED" not in capsys.readouterr().out

    assert _run_raw(["lane", "abandon", "--id", "l1"], root) == 0
    assert not l1.exists()
    assert _run_raw(["lane", "gc", "--delete"], root) == 0
    assert "refs/heads/lane/l1" not in _branch_tips(root)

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
