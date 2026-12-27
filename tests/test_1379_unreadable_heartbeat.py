"""A single unreadable heartbeat cannot justify a stop (#1379)."""

import ctypes
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest
import test_supervisor as ts

from agenttalk import store as store_mod, supervisor as sup
from agenttalk.store import Store

NOW = ts.NOW
LIMIT = 180
WORKER = "worker"
CONFIG = {"agents": {WORKER: {"auto_restart": True, "cli": "claude", "wrapped": True}}}


@pytest.fixture(params=["fixed", None], ids=["start-known", "start-unavailable"])
def bus(tmp_path, monkeypatch, request):
    monkeypatch.setattr(store_mod, "_process_start_token", lambda pid: request.param)
    store = Store(tmp_path)
    store.init(["lead", WORKER])
    store.set_operator_facing("lead")
    return store


def poll(bus, phase="idle", *, previous=None, elapsed=0, generation="wrapper-1", config=CONFIG,
         before_request=False, turn=1):
    now = NOW + elapsed
    report = sup.build_report(bus, now_epoch=now, supervisor_config=config)
    row = report["agents"][WORKER]
    if before_request:
        row["restart_request"] = None
    active = phase in ("active", "stalled")
    # Parking leaves the runtime idle with a failed last turn, as in test_usage_park_supervisor.
    row["wrapper_runtime"] = ts._wrapper_runtime_view(
        phase="active" if active else "terminal" if phase == "terminal" else "idle",
        outcome={"parked": "failed", "terminal": "success"}.get(phase),
        now=now, wrapper_generation=generation, turn_generation=turn,
        progress_age=205 + elapsed if phase == "stalled" else 1 if active or phase == "terminal" else None,
        progress_sequence=1 if phase == "stalled" else int(elapsed) + 1,
    )
    if phase == "parked":
        row["usage_limit_park"] = {"state": "parked", "fresh": True}
    snapshot = ts._wrap_snap(cli="claude", root=str(bus.root))[:2 if active else 1]
    entry = ts._wrap_ready() if previous is None else json.loads(json.dumps(previous["next_state"]))
    return sup.plan_actions(report, {"agents": {WORKER: entry}}, config,
                            now_epoch=now, snapshot=snapshot)["agents"][WORKER]


def check(plan, action):
    assert plan["action"] == action, plan["reason"]
    stops = action in (sup.RELAUNCH, sup.STUCK_RECOVER)
    assert plan["kill_first"] is stops
    assert bool(plan["kill_targets"]) is stops
    if stops:
        assert ts.WRAP_LAUNCHER_PID in {target["pid"] for target in plan["kill_targets"]}
    assert ("rr-1" in plan["next_state"]["consumed_rids"]) is (action == sup.RELAUNCH)
    assert not plan["clear_marker"]


@pytest.mark.parametrize("phase", ["idle", "active", "parked", "terminal"])
@pytest.mark.parametrize("protected,restart,fresh,unreadable,expired", [
    (False, "none", sup.NONE, sup.NONE, sup.STUCK_RECOVER),
    (False, "plain", sup.RELAUNCH, sup.RELAUNCH, sup.RELAUNCH),
    (False, "force", sup.RELAUNCH, sup.RELAUNCH, sup.RELAUNCH),
    (True, "none", sup.NONE, sup.NONE, sup.WARN_ONLY),
    (True, "plain", sup.REFUSE_PROTECTED, sup.REFUSE_PROTECTED, sup.REFUSE_PROTECTED),
    (True, "force", sup.REFUSE_PROTECTED, sup.NONE, sup.RELAUNCH),
    (True, "ack", sup.RELAUNCH, sup.RELAUNCH, sup.RELAUNCH),
])
def test_heartbeat_decisions(bus, phase, protected, restart, fresh, unreadable, expired):
    if protected:
        bus.set_role(WORKER, "lead")
    marker = ts._auth_marker(force_protected=restart != "plain", live_ack=restart == "ack")
    if restart != "none":
        bus.write_restart_request(WORKER, marker)
    if phase == "active" and restart == "none":
        expired = sup.NONE  # The child is alive and still making progress.

    path = bus.state_dir / "worker.heartbeat"
    path.write_text(ts._iso(NOW), encoding="utf-8")
    healthy = poll(bus, phase)
    check(healthy, fresh)
    if restart == "none":
        assert healthy["state"] == ("HEALTHY_WORKING" if phase in ("active", "terminal") else "HEALTHY_IDLE")
    path.write_bytes(b"2026-12-")
    # A request that would be consumed arrives only at the check being tested.
    immediate = unreadable == sup.RELAUNCH
    check(poll(bus, phase), unreadable)
    first = poll(bus, phase, before_request=immediate)
    check(poll(bus, phase, previous=first, elapsed=LIMIT - 1), unreadable)
    before = poll(bus, phase, previous=first, elapsed=LIMIT - 1, before_request=immediate)
    for elapsed in (LIMIT, LIMIT + 1):
        check(poll(bus, phase, previous=before, elapsed=elapsed), expired)

    changed = poll(bus, phase, previous=before, elapsed=LIMIT, generation="wrapper-2", before_request=immediate)
    assert changed["state"] == "PROCESS_TREE_INVALID"  # One check to adopt the new wrapper.
    check(poll(bus, phase, previous=changed, elapsed=LIMIT + 1, generation="wrapper-2"), unreadable)

    path.write_text(ts._iso(NOW + LIMIT - 1), encoding="utf-8")
    check(poll(bus, phase, previous=first, elapsed=LIMIT - 1), fresh)
    recovered = poll(bus, phase, previous=first, elapsed=LIMIT - 1, before_request=immediate)
    path.write_bytes(b"")
    check(poll(bus, phase, previous=recovered, elapsed=LIMIT + 1), unreadable)
    path.unlink()
    check(poll(bus, phase, previous=first, elapsed=1), expired)


def test_stalled_child_needs_more_than_one_failed_read(bus):
    path = bus.state_dir / "worker.heartbeat"
    path.write_text(ts._iso(NOW), encoding="utf-8")
    suspect = poll(bus, "stalled")
    assert suspect["state"] == "CLI_CHILD_STALL_SUSPECT"
    path.write_bytes(b"\xff")
    held = poll(bus, "stalled", previous=suspect, elapsed=15)
    check(held, sup.NONE)
    check(poll(bus, "stalled", previous=held, elapsed=15 + LIMIT), sup.STUCK_RECOVER)


def test_configured_limit_survives_a_turn_change_and_resets_on_launch(bus):
    config = {"agents": {WORKER: {**CONFIG["agents"][WORKER], "stuck_after_seconds": 400}}}
    (bus.state_dir / "worker.heartbeat").write_bytes(b"")
    first = poll(bus, config=config)
    check(first, sup.NONE)
    later = poll(bus, previous=first, elapsed=399, config=config, turn=2)
    check(later, sup.NONE)
    check(poll(bus, previous=later, elapsed=400, config=config, turn=2), sup.STUCK_RECOVER)
    sup.record_launch({"agents": {WORKER: later["next_state"]}}, WORKER, cli="claude",
                      pid=ts.WRAP_LAUNCHER_PID, pid_start=ts.WRAP_START, now_epoch=NOW + 400,
                      cfg_agent=config["agents"][WORKER], launcher_nonce=ts.SUPERVISOR_NONCE,
                      launcher_nonce_injected=True, launcher_nonce_source="agenttalk_global_arg")
    assert poll(bus, previous=later, elapsed=600, config=config)["state"] == "HEARTBEAT_UNREADABLE"


def test_unreadable_is_distinct_from_missing_in_the_report(bus):
    path = bus.state_dir / "worker.heartbeat"
    missing = sup.build_report(bus, now_epoch=NOW)["agents"][WORKER]
    assert missing["heartbeat_evidence"] == "missing"
    path.write_bytes(b"bad")
    unreadable = sup.build_report(bus, now_epoch=NOW)["agents"][WORKER]
    assert unreadable["heartbeat_evidence"] == "unreadable"
    result = sup.project_coordination_availability(WORKER, unreadable, None, CONFIG["agents"][WORKER])
    assert result["state"] == sup.AVAILABILITY_UNKNOWN
    assert result["evidence_code"] == "heartbeat_unreadable"


@pytest.mark.parametrize("content", [b"", b" ", b"\xff", b"broken", b"2026-01-01T00:00:00"])
def test_bad_text_is_unreadable_only_to_the_planner(bus, content):
    (bus.state_dir / "worker.heartbeat").write_bytes(content)
    assert bus.read_heartbeat(WORKER) is None
    check(poll(bus), sup.NONE)


@contextmanager
def deny_read(path, monkeypatch, exclusive):
    if not exclusive:
        original = Path.read_text

        def refused(self, *args, **kwargs):
            if self == path:
                raise PermissionError
            return original(self, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_text", refused)
            yield
        return

    from ctypes import wintypes as wt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    kernel.CreateFileW.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


@pytest.mark.parametrize("exclusive", [False, True] if os.name == "nt" else [False])
def test_protected_request_waits_through_a_denied_read(bus, monkeypatch, exclusive):
    bus.set_role(WORKER, "lead")
    bus.write_restart_request(WORKER, ts._auth_marker(force_protected=True))
    path = bus.state_dir / "worker.heartbeat"
    path.write_text(ts._iso(NOW), encoding="utf-8")
    with deny_read(path, monkeypatch, exclusive):
        assert bus.read_heartbeat(WORKER) is None
        held = poll(bus, "active")
    check(held, sup.NONE)
    check(poll(bus, "active", previous=held, elapsed=1), sup.REFUSE_PROTECTED)


def test_false_exists_during_replacement_cannot_hide_a_fresh_file(bus, monkeypatch):
    path = bus.state_dir / "worker.heartbeat"
    path.write_text(ts._iso(NOW), encoding="utf-8")
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: self != path and exists(self))
    assert poll(bus)["state"] == "HEALTHY_IDLE"
