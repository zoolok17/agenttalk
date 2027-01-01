"""C1 (0.40.0): gate fail-closed hardening + the dedicated gate test surface.

These exercise gates.py CORE directly (pure load/normalize/verdict + the new
mutation fail-closed guards) plus the CLI lock/refuse path. The CHECK-side
fail-closed (corrupt state -> __gate_state__ HOLD) is covered in test_cli.py; this
file covers the MUTATION side (refuse-on-load-error so a corrupt file is never
silently overwritten), the scoped-required-gate blocker (present-but-wrong-scope is
not absence=pass), and skipped=not-run (a blocker clears only on validated green or
an active waiver).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agenttalk import cli, gates
from agenttalk.store import Store


def _root(tmp_path: Path) -> Path:
    Store(tmp_path).init(["alpha", "beta"])
    return tmp_path


def _gp(root: Path) -> Path:
    return gates.gates_path(root)


def _run(argv: list[str], root: Path) -> int:
    return cli.main(["--root", str(root), *argv])


@pytest.mark.parametrize("writer", ["set", "waive", "replace", "config", "knowledge", "knowledge-locked",
                                  "cli-set", "cli-waive", "config-direct", "init", "reset"])
def test_obligation_writers_share_acceptance_lock(tmp_path, monkeypatch, writer):
    from concurrent.futures import ThreadPoolExecutor
    from agenttalk import close, knowledge

    root = _root(tmp_path)
    store = Store(root)
    original = close._acceptance_writer_lock
    monkeypatch.setattr(close, "_acceptance_writer_lock", lambda s, timeout: original(s, timeout=0.05))

    def write():
        if writer == "set":
            gates.set_gate(root, name="repair", status="red", severity="blocker", scope="global",
                           actor="alpha", evidence_source="manual_review")
        elif writer == "waive":
            gates.waive_gate(root, name="repair", operator="operator", reason="reviewed", scope="global",
                             expires="2099-01-01")
        elif writer == "replace":
            gates.write_gate_state(root, {"gates": {}, "required_gates": []})
        elif writer == "config":
            with store.config_lock(timeout=0.05):
                pass
        elif writer == "config-direct":
            store._write_config(store.load_config())
        elif writer == "init":
            store.init(["alpha", "beta"], force=True)
        elif writer == "reset":
            store.reset()
        elif writer.startswith("knowledge"):
            method = knowledge.append_event if writer == "knowledge" else knowledge.write_event_locked
            method(store, {"event": "synthetic-lock-test"})
        elif writer == "cli-set":
            return _run(["gate", "set", "--name", "repair", "--status", "red", "--from", "alpha"], root)
        else:
            return _run(["gate", "waive", "--name", "repair", "--operator", "operator", "--reason",
                         "reviewed", "--scope", "global", "--expires", "2099-01-01"], root)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with original(store, timeout=1):
            if writer.startswith("cli-"):
                assert pool.submit(write).result(timeout=5) == 3
            else:
                with pytest.raises(TimeoutError, match="acceptance store writer lock"):
                    pool.submit(write).result(timeout=5)
        assert not gates.gates_path(root).exists()
        assert not knowledge.notes_path(store).exists()
        result = pool.submit(write).result(timeout=5)
        if writer.startswith("cli-"):
            assert result == 0


def test_obligation_lock_order_and_reverse_order_refusal(tmp_path, monkeypatch):
    import contextlib
    from agenttalk import close, knowledge

    store = Store(_root(tmp_path))
    record = close.empty_close("attempt", scope="milestone", revision="a" * 40, revision_kind="sha",
                               gate_scope="milestone", opened_by="alpha", opened_at="now", epoch_at_open=None,
                               required_lenses=[], revision_clean=True, dirty_artifact=None,
                               non_lane_isolation_not_asserted=True)
    close.create_close(store, record)
    original = Store._exclusive_lock
    active, orders = [], []

    @contextlib.contextmanager
    def observe(self, path, **kwargs):
        name = path.name
        if name == "config.lock" or name == ".attempt.lock":
            assert ".acceptance-write.lock" in active
        if name == ".attempt.lock":
            assert "config.lock" not in active
        with original(self, path, **kwargs):
            active.append(name)
            orders.append(tuple(active))
            try:
                yield
            finally:
                active.pop()

    monkeypatch.setattr(Store, "_exclusive_lock", observe)
    with close.close_transaction(store, "attempt") as tx:
        with store.config_lock():
            gates.set_gate(store.root, name="repair", status="red", severity="blocker", scope="milestone",
                           actor="alpha", evidence_source="manual_review")
            knowledge.write_event_locked(store, {"event": "synthetic-lock-test"})
        tx.commit()
    assert (".acceptance-write.lock", ".attempt.lock", "config.lock") in orders
    with store.config_lock():
        with pytest.raises(close.CloseConflict, match="lock order"):
            with close.close_transaction(store, "attempt", lock_timeout=0.05):
                pytest.fail("config-before-close order admitted")


@pytest.mark.parametrize(("kind", "status"), [
    ("review-result", "approved"),
    ("review-result", "rejected"),
    ("review-result", "needs-info"),
    ("proposal-response", "accepted"),
    ("proposal-response", "rejected"),
    ("proposal-response", "countered"),
])
def test_response_status_validator_accepts_exact_enum(kind: str, status: str) -> None:
    gates.validate_response_status(kind, {"status": status})


@pytest.mark.parametrize(("kind", "status"), [
    ("review-result", "approve"),
    ("review-result", 1),
    ("proposal-response", "accept"),
    ("proposal-response", False),
])
def test_response_status_validator_rejects_outside_enum(
    kind: str, status: object,
) -> None:
    with pytest.raises(ValueError, match="status must be one of"):
        gates.validate_response_status(kind, {"status": status})


# --------------------------------------------- mutation fail-closed (the C1 core)

@pytest.mark.parametrize("automatic", [False, True])
def test_set_gate_refuses_on_corrupt_state_and_leaves_file_intact(tmp_path: Path, automatic: bool) -> None:
    root = _root(tmp_path)
    _gp(root).write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="refusing to overwrite"):
        gates.set_gate(root, name="coverage:release", status="red", severity="blocker", scope="release",
                       actor="alpha", evidence_source="local_command", automatic_coverage=automatic)
    assert _gp(root).read_text(encoding="utf-8") == "{not json"   # NOT clobbered


def test_automatic_coverage_cannot_move_a_check_for_another_profile(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="coverage:change", status="red", severity="blocker", required=True,
                   scope="change", actor="alpha", evidence_source="local_command")
    before = _gp(root).read_bytes()
    with pytest.raises(ValueError, match="Required check 'coverage:change' in 'change' is red"):
        gates.set_gate(root, name="coverage:change", status="red", severity="blocker", scope="release",
                       actor="alpha", evidence_source="local_command", automatic_coverage=True)
    assert _gp(root).read_bytes() == before


def test_waive_gate_refuses_on_corrupt_state(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _gp(root).write_text("{bad", encoding="utf-8")
    with pytest.raises(ValueError, match="refusing to overwrite"):
        gates.waive_gate(root, name="g1", operator="op", reason="r", scope="global",
                         expires="2999-01-01")
    assert _gp(root).read_text(encoding="utf-8") == "{bad"


def test_set_gate_refuses_on_malformed_shape(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _gp(root).write_text(json.dumps({"required_gates": "notalist", "gates": {}}),
                         encoding="utf-8")
    with pytest.raises(ValueError):
        gates.set_gate(root, name="g1", status="red", severity="blocker",
                       scope="global", actor="a", evidence_source="local_command")


def test_cli_gate_set_refuses_corrupt_exit_2(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _gp(root).write_text("{nope", encoding="utf-8")
    rc = _run(["gate", "set", "--from", "alpha", "--name", "g1", "--status", "red",
               "--severity", "blocker", "--scope", "global",
               "--evidence-source", "local_command"], root)
    assert rc == 2
    assert "refusing to overwrite" in capsys.readouterr().err


def test_set_then_set_preserves_prior_gate(tmp_path: Path) -> None:
    # No read-modify-write loss: a second set keeps the first gate (the CLI wraps the
    # whole load->mutate->write in a single _config_lock; the core never drops state).
    root = _root(tmp_path)
    gates.set_gate(root, name="g1", status="red", severity="blocker", scope="global",
                   actor="a", evidence_source="local_command")
    gates.set_gate(root, name="g2", status="skipped", severity="warn", scope="global",
                   actor="a", evidence_source="local_command")
    assert set(gates.load_gate_state(root)["gates"]) == {"g1", "g2"}


# --------------------------------------------- scoped required gate (present-but-wrong-scope)

def test_required_gate_absent_blocks(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _gp(root).write_text(json.dumps({"schema_version": 1,
                                     "required_gates": ["mustexist"], "gates": {}}),
                         encoding="utf-8")
    res = gates.check_gates(root, scope="release")
    assert res["verdict"] == "HOLD"
    blk = next(b for b in res["blockers"] if b["name"] == "mustexist")
    assert "missing" in blk["reason"] and blk["blocks"] is True


def test_required_gate_present_wrong_scope_still_blocks(tmp_path: Path) -> None:
    # A required gate recorded under scope "release" but checked under "lane:x" used
    # to PASS the missing-check by presence and then get scope-filtered away -> a
    # false GO. It must block explicitly (fail-closed).
    root = _root(tmp_path)
    gates.set_gate(root, name="req", status="green", severity="blocker",
                   scope="release", actor="ci", evidence_source="automation_ci",
                   evidence=["http://ci/1"], required=True)
    res = gates.check_gates(root, scope="lane:x")
    assert res["verdict"] == "HOLD"
    blk = next(b for b in res["blockers"] if b["name"] == "req")
    assert "not applicable" in blk["reason"] and blk["blocks"] is True


def test_required_gate_global_scope_satisfies_scoped_check(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="req", status="green", severity="blocker",
                   scope="global", actor="ci", evidence_source="automation_ci",
                   evidence=["ci"], required=True)
    assert gates.check_gates(root, scope="lane:x")["verdict"] == "GO"


def test_required_gate_matching_scope_satisfies(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="req", status="green", severity="blocker",
                   scope="lane:x", actor="ci", evidence_source="automation_ci",
                   evidence=["ci"], required=True)
    assert gates.check_gates(root, scope="lane:x")["verdict"] == "GO"


# --------------------------------------------- skipped = not-run (not not-applicable)

def test_skipped_blocker_holds(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="s", status="skipped", severity="blocker",
                   scope="global", actor="a", evidence_source="local_command")
    res = gates.check_gates(root)
    assert res["verdict"] == "HOLD"
    blk = next(b for b in res["blockers"] if b["name"] == "s")
    assert "skipped" in blk["reason"]


def test_skipped_warn_does_not_block(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="s", status="skipped", severity="warn",
                   scope="global", actor="a", evidence_source="local_command")
    assert gates.check_gates(root)["verdict"] == "GO"


def test_red_blocker_holds(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="r", status="red", severity="blocker",
                   scope="global", actor="a", evidence_source="local_command")
    assert gates.check_gates(root)["verdict"] == "HOLD"


def test_unknown_blocker_holds(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="u", status="unknown", severity="blocker",
                   scope="global", actor="a", evidence_source="local_command")
    assert gates.check_gates(root)["verdict"] == "HOLD"


# --------------------------------------------- waiver active / expired / parse

def test_active_waiver_clears_blocker(tmp_path: Path) -> None:
    root = _root(tmp_path)
    future = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    gates.waive_gate(root, name="w", operator="op", reason="ok", scope="global",
                     expires=future)
    assert gates.check_gates(root)["verdict"] == "GO"


def test_expired_waiver_blocks_blocker(tmp_path: Path) -> None:
    root = _root(tmp_path)
    past = (datetime.now(timezone.utc) - timedelta(days=2)).date().isoformat()
    gates.waive_gate(root, name="w", operator="op", reason="ok", scope="global",
                     expires=past)
    res = gates.check_gates(root)
    assert res["verdict"] == "HOLD"
    blk = next(b for b in res["blockers"] if b["name"] == "w")
    assert "expired" in blk["reason"]


def test_waive_gate_rejects_unparseable_expiry(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ValueError):
        gates.waive_gate(root, name="w", operator="op", reason="ok", scope="global",
                         expires="not-a-date")


@pytest.mark.parametrize("expires", ["9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00+05:00"])
def test_stored_waiver_overflow_holds(tmp_path: Path, capsys, expires):
    root = _root(tmp_path)
    gates.waive_gate(root, name="w", operator="op", reason="ok", scope="global", expires="2099-01-01")
    state = gates.load_gate_state(root)
    state["gates"]["w"]["waiver"]["expires"] = expires
    gates.write_gate_state(root, state)

    assert _run(["gate", "check", "--json"], root) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["blockers"][0]["reason"] == "waiver expired or invalid"


@pytest.mark.parametrize("expires", ["9999-12-31T23:59:59-05:00", "0001-01-01T00:00:00+05:00"])
def test_typed_waiver_overflow_returns_invalid_date_error(tmp_path: Path, capsys, expires):
    root = _root(tmp_path)
    before = _gp(root).read_bytes() if _gp(root).exists() else None

    assert _run(["gate", "waive", "--name", "w", "--operator", "op", "--reason", "exception",
                 "--scope", "global", "--expires", expires], root) == 2
    result = capsys.readouterr()
    assert "date value out of range" in result.err
    assert "Traceback" not in result.err
    assert (_gp(root).read_bytes() if _gp(root).exists() else None) == before


# --------------------------------------------- blocker-green evidence source rules

def test_blocker_green_requires_ci_or_waiver_source(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ValueError, match="automation_ci"):
        gates.set_gate(root, name="g", status="green", severity="blocker",
                       scope="global", actor="a", evidence_source="manual_review",
                       evidence=["x"])


def test_blocker_green_needs_evidence(tmp_path: Path) -> None:
    root = _root(tmp_path)
    with pytest.raises(ValueError, match="evidence"):
        gates.set_gate(root, name="g", status="green", severity="blocker",
                       scope="global", actor="a", evidence_source="automation_ci")


def test_warn_green_does_not_block_and_needs_no_ci(tmp_path: Path) -> None:
    root = _root(tmp_path)
    gates.set_gate(root, name="g", status="green", severity="warn", scope="global",
                   actor="a", evidence_source="manual_review")
    assert gates.check_gates(root)["verdict"] == "GO"


# --------------------------------------------- load / normalize branches

def test_load_error_on_mismatched_gate_name(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _gp(root).write_text(json.dumps({
        "required_gates": [],
        "gates": {"g1": {"name": "different", "status": "red", "severity": "warn",
                         "scope": "global"}}}), encoding="utf-8")
    assert gates.load_gate_state(root).get("load_error")


def test_duplicate_gate_state_member_fails_closed(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _gp(root).write_text(
        '{"schema_version":1,"required_gates":["ci"],"gates":{},'
        '"required_gates":[]}',
        encoding="utf-8",
    )
    state = gates.load_gate_state(root)
    assert state.get("load_error")
    assert gates.check_gates(root, scope="release")["verdict"] == "HOLD"


@pytest.mark.parametrize(
    "schema_version",
    [None, gates.SCHEMA_VERSION + 1, True, 1.0],
    ids=["missing", "future", "boolean", "float"],
)
def test_unsupported_gate_state_schema_fails_closed(
    tmp_path: Path, schema_version: object,
) -> None:
    root = _root(tmp_path)
    state_data = {"required_gates": [], "gates": {}}
    if schema_version is not None:
        state_data["schema_version"] = schema_version
    _gp(root).write_text(
        json.dumps(state_data),
        encoding="utf-8",
    )
    state = gates.load_gate_state(root)
    assert state.get("load_error")
    assert "schema_version" in state["load_error"]
    assert gates.check_gates(root, scope="release")["verdict"] == "HOLD"


def test_exact_integer_gate_state_schema_loads(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _gp(root).write_text(
        json.dumps({"schema_version": 1, "required_gates": [], "gates": {}}),
        encoding="utf-8",
    )
    assert gates.load_gate_state(root).get("load_error") is None


def test_load_error_on_stored_green_blocker_without_evidence(tmp_path: Path) -> None:
    root = _root(tmp_path)
    _gp(root).write_text(json.dumps({
        "required_gates": [],
        "gates": {"g": {"name": "g", "status": "green", "severity": "blocker",
                        "scope": "global", "evidence_source": "automation_ci"}}}),
        encoding="utf-8")
    assert gates.load_gate_state(root).get("load_error")


def test_missing_file_is_empty_go(tmp_path: Path) -> None:
    root = _root(tmp_path)
    res = gates.check_gates(root, scope="release")
    assert res["verdict"] == "GO" and res["required_gates"] == []


def test_check_gates_uses_provided_state_snapshot_not_a_fresh_read(tmp_path: Path) -> None:
    """PR #129 connector round-2 finding (P2, web.py:2901): web.py's
    build_gates used to call check_gates() and load_gate_state() as TWO
    separate reads - a set_gate() commit landing between them could combine
    a verdict from the first snapshot with evidence from the second (green
    beside proof that did not produce it, or green with no proof at all).
    check_gates(state=...) must derive the verdict from the EXACT snapshot
    passed in, never re-reading the file itself."""
    root = _root(tmp_path)
    gates.set_gate(root, name="ci", status="green", severity="blocker",
                   scope="release", actor="alpha", evidence_source="automation_ci",
                   evidence=["ref"], reason="ok", required=True)
    snapshot = gates.load_gate_state(root)
    # Simulate a concurrent write landing AFTER the snapshot was taken.
    gates.set_gate(root, name="ci", status="red", severity="blocker",
                   scope="release", actor="alpha", evidence_source="local_command",
                   reason="broke")
    from_snapshot = gates.check_gates(root, state=snapshot)
    assert from_snapshot["gates"][0]["status"] == "green", (
        "check_gates(state=snapshot) must reflect the SNAPSHOT, not the live file")
    # Sanity: a fresh (no state=) read still sees the newer write - the
    # default behavior is unchanged for every OTHER caller.
    fresh = gates.check_gates(root)
    assert fresh["gates"][0]["status"] == "red"


def test_waiver_expired_reason_constant_matches_gate_verdict(tmp_path: Path) -> None:
    """PR #129 connector round-2 (reviewer-3 F-4): web.py derives its
    waiver_expired signal by comparing a gate's verdict reason against
    gates.WAIVER_EXPIRED_REASON. Link the two directly so they can never
    silently drift apart - this is the exact reason _gate_verdict sets for
    an inactive waiver."""
    root = _root(tmp_path)
    gates.set_gate(root, name="ci", status="red", severity="warn",
                   scope="release", actor="alpha", evidence_source="local_command",
                   reason="stale")
    gates.waive_gate(root, name="ci", operator="alpha", reason="tracked separately",
                     scope="release", expires="2020-01-01T00:00:00Z")
    checked = gates.check_gates(root)
    (gate,) = checked["gates"]
    assert gate["reason"] == gates.WAIVER_EXPIRED_REASON, (
        "an expired waiver's verdict reason must be the shared constant, "
        f"not a separately-typed literal: {gate['reason']!r}")


# ------------------------------------------------------------- a check that checked nothing (#610)
NOTHING_CHECKED = "nothing checked (0 applicable gates)"
OLD_GATE_CHECK_KEYS = {"schema_version", "verdict", "required_gates", "blockers", "gates", "warnings"}


def _gate_check(root: Path, capsys, *argv: str) -> tuple[int, str]:
    code = _run(["gate", "check", *argv], root)
    return code, capsys.readouterr().out


def _gate_json(root: Path, capsys, *argv: str) -> tuple[int, dict]:
    code, out = _gate_check(root, capsys, *argv, "--json")
    return code, json.loads(out)


def _set(root: Path, name: str, severity: str, scope: str = "global", **kw) -> None:
    gates.set_gate(root, name=name, status="red", severity=severity, scope=scope, actor="a",
                   evidence_source="local_command", **kw)


def _files(root: Path) -> dict[Path, tuple[bytes, int]]:
    return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("argv", [(), ("--release",), ("--scope", "lane:none")], ids=["plain", "release", "scope"])
def test_610_an_empty_check_says_nothing_was_checked(tmp_path: Path, capsys, argv) -> None:
    root = _root(tmp_path)

    code, out = _gate_check(root, capsys, *argv)
    assert (code, out) == (0, NOTHING_CHECKED + "\n")

    code, data = _gate_json(root, capsys, *argv)
    assert code == 0 and data["verdict"] == "GO"
    assert data["checked_count"] == 0 and type(data["checked_count"]) is int


@pytest.mark.parametrize("argv", [(), ("--release",), ("--scope", "lane:none")], ids=["plain", "release", "scope"])
def test_610_green_ci_blocker_stays_plain_go(tmp_path: Path, capsys, argv) -> None:
    root = _root(tmp_path)
    evidence = "https://ci.example.invalid/run/610"
    gates.set_gate(
        root,
        name="ci",
        status="green",
        severity="blocker",
        scope="global",
        actor="alpha",
        evidence_source="automation_ci",
        evidence=[evidence],
        required=True,
    )

    code, data = _gate_json(root, capsys, *argv)
    assert code == 0 and data["verdict"] == "GO" and data["checked_count"] == 1 == len(data["gates"])
    (gate,) = data["gates"]
    assert (gate["name"], gate["status"], gate["severity"], gate["blocks"]) == ("ci", "green", "blocker", False)
    recorded = gates.load_gate_state(root)["gates"]["ci"]
    assert recorded["evidence_source"] == "automation_ci" and recorded["evidence"][-1]["refs"] == [evidence]

    code, out = _gate_check(root, capsys, *argv)
    assert code == 0 and out.splitlines()[0] == "GO" and "nothing checked" not in out

    _opened(root, capsys)
    code, out = _check_gates(root, capsys)
    assert code == 0 and "  gates: GO" in out.splitlines() and "nothing checked" not in out


@pytest.mark.parametrize(
    ("severities", "count", "code", "verdict"),
    [(["warn"], 1, 0, "GO"), (["blocker"], 1, 3, "HOLD"), (["warn", "blocker"], 2, 3, "HOLD")],
    ids=["warning", "blocker", "mixed"],
)
def test_610_the_count_is_assessment_rows_not_passes_or_blockers(tmp_path, capsys, severities, count, code, verdict):
    root = _root(tmp_path)
    for index, severity in enumerate(severities):
        _set(root, f"g{index}", severity)

    got, out = _gate_check(root, capsys)
    assert got == code and out.splitlines()[0] == verdict and "nothing checked" not in out

    got, data = _gate_json(root, capsys)
    assert got == code and data["verdict"] == verdict and data["checked_count"] == count == len(data["gates"])
    assert {k: data[k] for k in OLD_GATE_CHECK_KEYS} == gates.check_gates(root)


def test_610_only_out_of_scope_rows_is_nothing_checked(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _set(root, "lane-only", "warn", scope="lane:demo")

    assert _gate_check(root, capsys, "--release") == (0, NOTHING_CHECKED + "\n")
    assert _gate_json(root, capsys, "--release")[1]["checked_count"] == 0
    assert _gate_check(root, capsys, "--scope", "lane:demo")[1].splitlines()[0] == "GO"
    assert _gate_json(root, capsys, "--scope", "lane:demo")[1]["checked_count"] == 1
    assert _gate_json(root, capsys)[1]["checked_count"] == 1


def test_610_a_global_row_counts_once_under_a_scope(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _set(root, "everywhere", "warn")

    assert _gate_json(root, capsys, "--release")[1]["checked_count"] == 1


@pytest.mark.parametrize("kind", ["missing", "wrong-scope"])
def test_610_a_required_gate_diagnostic_is_a_counted_hold(tmp_path: Path, capsys, kind) -> None:
    root = _root(tmp_path)
    if kind == "missing":
        state = {"schema_version": 1, "required_gates": ["must"], "gates": {}}
        _gp(root).write_text(json.dumps(state), encoding="utf-8")
    else:
        gates.set_gate(root, name="must", status="green", severity="blocker", scope="release", actor="ci",
                       evidence_source="automation_ci", evidence=["http://ci/1"], required=True)

    code, out = _gate_check(root, capsys, "--scope", "lane:x")
    assert code == 3 and out.splitlines()[0] == "HOLD" and "nothing checked" not in out

    code, data = _gate_json(root, capsys, "--scope", "lane:x")
    assert code == 3 and data["verdict"] == "HOLD" and data["checked_count"] == 1


def test_610_unreadable_state_is_never_nothing_checked(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _gp(root).parent.mkdir(parents=True, exist_ok=True)
    _gp(root).write_text("{", encoding="utf-8")

    code, out = _gate_check(root, capsys)
    assert code == 3 and out.splitlines()[0] == "HOLD" and "nothing checked" not in out

    code, data = _gate_json(root, capsys)
    assert code == 3 and data["checked_count"] == 1 and data["gates"][0]["name"] == "__gate_state__"


def test_610_ignored_work_board_rows_do_not_count(tmp_path: Path, capsys, monkeypatch) -> None:
    root = _root(tmp_path)
    real = gates.load_gate_state

    def with_work_board_rows(path):
        state = real(path)
        return {**state, "required_gates": ["wb.a"],
                "gates": {"wb.b": {"status": "red", "severity": "blocker", "scope": "global"}}}

    monkeypatch.setattr(gates, "load_gate_state", with_work_board_rows)

    code, out = _gate_check(root, capsys)
    assert code == 0 and out.splitlines()[0] == NOTHING_CHECKED
    assert "warning: wb. names in root required_gates ignored" in out

    code, data = _gate_json(root, capsys)
    assert code == 0 and data["checked_count"] == 0


@pytest.mark.parametrize("rows", [0, 1], ids=["empty", "one-row"])
def test_610_gate_check_json_has_exactly_the_old_keys_and_the_count(tmp_path: Path, capsys, rows) -> None:
    root = _root(tmp_path)
    if rows:
        _set(root, "g", "warn")

    assert set(_gate_json(root, capsys)[1]) == OLD_GATE_CHECK_KEYS | {"checked_count"}


def test_610_gate_check_reads_without_writing(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _set(root, "g", "warn")
    before = _files(root)

    _gate_check(root, capsys)
    _gate_json(root, capsys, "--release")

    assert _files(root) == before


def _opened(root: Path, capsys) -> None:
    Store(root).send(sender="alpha", recipient="beta", kind="question", body="?", meta={"request_id": "r1"})
    capsys.readouterr()


def _check_gates(root: Path, capsys, *flags: str) -> tuple[int, str]:
    code = _run(["check", "--for", "beta", "--to-request", "r1", "--gates", *flags], root)
    return code, capsys.readouterr().out


def test_610_check_gates_says_nothing_was_checked(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _opened(root, capsys)

    code, out = _check_gates(root, capsys)

    assert code == 0 and f"  gates: {NOTHING_CHECKED}" in out.splitlines() and "gates: GO" not in out


@pytest.mark.parametrize(("severity", "code", "verdict"), [("warn", 0, "GO"), ("blocker", 3, "HOLD")])
def test_610_check_gates_keeps_its_verdict_when_a_gate_applies(tmp_path, capsys, severity, code, verdict) -> None:
    root = _root(tmp_path)
    _opened(root, capsys)
    _set(root, "g", severity)

    got, out = _check_gates(root, capsys)

    assert got == code and f"  gates: {verdict}" in out.splitlines() and "nothing checked" not in out


def test_610_check_gates_says_hold_when_state_is_unreadable(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _opened(root, capsys)
    _gp(root).parent.mkdir(parents=True, exist_ok=True)
    _gp(root).write_text("{", encoding="utf-8")

    got, out = _check_gates(root, capsys)

    assert got == 3 and "  gates: HOLD" in out.splitlines() and "nothing checked" not in out


def test_610_other_gate_json_shapes_do_not_gain_the_count(tmp_path: Path, capsys) -> None:
    root = _root(tmp_path)
    _opened(root, capsys)

    code, out = _check_gates(root, capsys, "--json")
    assert code == 0 and set(json.loads(out)["gates"]) == OLD_GATE_CHECK_KEYS
    assert _run(["gate", "list", "--json"], root) == 0
    assert "checked_count" not in capsys.readouterr().out
    assert "checked_count" not in gates.check_gates(root)


def test_610_hold_with_no_rows_still_says_hold(tmp_path: Path, capsys, monkeypatch) -> None:
    """Every real HOLD has a row. This pins the rule, so an empty row list alone can never hide a HOLD."""
    root = _root(tmp_path)
    _opened(root, capsys)
    result = {"schema_version": 1, "verdict": "HOLD", "required_gates": [], "blockers": [], "gates": [], "warnings": []}
    monkeypatch.setattr(gates, "check_gates", lambda *_a, **_k: result)

    assert _gate_check(root, capsys) == (3, "HOLD\n")
    got, out = _check_gates(root, capsys)
    assert got == 3 and "  gates: HOLD" in out.splitlines()
