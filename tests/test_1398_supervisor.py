"""Planner tests for an unopenable config hold; run only where supervisor tests are permitted."""

from pathlib import Path

import pytest

from agenttalk import supervisor as sup
from agenttalk.store import Store
from test_supervisor import NOW, _HOOK_CODEX_CONFIG, _auth_marker, _plan, _ready, _report


@pytest.mark.parametrize("locked", [False, True])
def test_stale_agent_waits_for_a_hold_that_cannot_be_opened(tmp_path, monkeypatch, locked):
    store = Store(tmp_path)
    store.init(["worker"])
    store.write_config_blocked_hold("worker", summary="repair")
    target, read = store.config_blocked_hold_path("worker"), Path.read_text

    def opening(path, *args, **kwargs):
        if locked and path == target:
            raise PermissionError("hold locked")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", opening)
    report = _report(
        heartbeat_stale=True, heartbeat_age_seconds=100000, config_blocked_hold=store.read_config_blocked_hold("worker")
    )
    plan = _plan(report, {"agents": {"worker": _ready()}}, snapshot=[], config=_HOOK_CODEX_CONFIG)
    assert plan["action"] == sup.NONE and not plan["kill_first"]
    assert plan["state"] == ("CONFIG_HOLD_UNREADABLE" if locked else "CONFIG_BLOCKED")
    if locked:
        row = report["agents"]["worker"]
        for projection in (sup._redacted_report_agent(row), sup.supervisor_agent_assessment("worker", row, plan)):
            assert projection["config_blocked_hold"] == {"present": None, "summary_code": "unreadable"}
        assert "hold" in plan["reason"] and "read" in plan["reason"]
        limit = sup.resolve_stuck_after(_HOOK_CODEX_CONFIG, _HOOK_CODEX_CONFIG["agents"]["worker"])
        # Poll often enough that the same bounded waiting window remains continuous.
        for elapsed in range(60, int(limit) + 60, 60):
            plan = _plan(
                report,
                {"agents": {"worker": plan["next_state"]}},
                now=NOW + elapsed,
                snapshot=[],
                config=_HOOK_CODEX_CONFIG,
            )
            if elapsed < limit:
                assert plan["action"] == sup.NONE and plan["state"] == "CONFIG_HOLD_UNREADABLE"
        assert plan["action"] == sup.STUCK_RECOVER


def test_manual_restart_still_wins_over_unopenable_hold():
    report = _report(
        heartbeat_stale=True,
        config_blocked_hold={"agent": "worker", "state": "unreadable"},
        restart_request=_auth_marker("rr-1398"),
    )
    plan = _plan(report, {"agents": {"worker": _ready()}}, snapshot=[], config=_HOOK_CODEX_CONFIG)
    assert plan["action"] == sup.RELAUNCH and plan["state"] == "MANUAL_RESTART"
