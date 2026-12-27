"""A single unreadable heartbeat cannot justify a stop (#1379)."""

import ctypes
import json
import os
import subprocess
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
         before_request=False, turn=1, snapshot="live"):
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
    if snapshot == "live":
        snapshot = ts._wrap_snap(cli=config["agents"][WORKER]["cli"], root=str(bus.root))[:2 if active else 1]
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


@pytest.mark.parametrize("cli", ["claude", "codex"])
@pytest.mark.parametrize("phase", ["idle", "active", "parked", "terminal"])
@pytest.mark.parametrize("protected,restart,action,state", [
    (False, False, sup.STUCK_RECOVER, "STUCK_OR_DEAD"),
    (True, False, sup.WARN_ONLY, "STUCK_OR_DEAD"),
    (True, True, sup.RELAUNCH, "MANUAL_RESTART"),
])
def test_gone_wrapper_keeps_the_first_check_decision(bus, cli, phase, protected, restart, action, state):
    config = {"agents": {WORKER: {**CONFIG["agents"][WORKER], "cli": cli}}}
    if protected:
        bus.set_role(WORKER, "lead")
    path = bus.state_dir / "worker.heartbeat"
    path.write_text(ts._iso(NOW), encoding="utf-8")
    live = poll(bus, phase, config=config)
    if restart:
        bus.write_restart_request(WORKER, ts._auth_marker(force_protected=True))
    path.write_bytes(b"2026-12-")
    plan = poll(bus, phase, config=config, previous=live, elapsed=15, snapshot=[])
    assert (plan["action"], plan["state"]) == (action, state)
    assert not plan["kill_first"] and not plan["kill_targets"]
    assert ("rr-1" in plan["next_state"]["consumed_rids"]) is restart
    assert not plan["clear_marker"]


@pytest.mark.parametrize("start,snapshot", [
    (ts.WRAP_START, None),
    (ts.WRAP_START, [ts._wrap_snap()[0]] * 2),
    (None, []),
    (ts.WRAP_START, [dict(ts._wrap_snap()[0], start_time=None, start_filetime=None)]),
    (ts.WRAP_START, [dict(ts._wrap_snap()[0], start_time=ts.WRAP_CHILD_START, start_filetime=ts._ps_filetime(600000))]),
], ids=["unavailable", "duplicate", "unknown-saved-start", "unknown-live-start", "reused-number"])
def test_uncertain_wrapper_keeps_protected_request_waiting(bus, start, snapshot):
    bus.set_role(WORKER, "lead")
    path = bus.state_dir / "worker.heartbeat"
    path.write_text(ts._iso(NOW), encoding="utf-8")
    live = poll(bus)
    live["next_state"]["launcher_start"] = start
    bus.write_restart_request(WORKER, ts._auth_marker(force_protected=True))
    path.write_bytes(b"2026-12-")
    plan = poll(bus, previous=live, elapsed=15, snapshot=snapshot)
    assert plan["action"] in (sup.NONE, sup.WARN_ONLY)
    assert not plan["kill_first"] and not plan["kill_targets"]
    assert not plan["next_state"]["consumed_rids"] and not plan["clear_marker"]


def test_unwrapped_agent_waits_even_with_an_empty_process_list(bus):
    config = {"agents": {WORKER: {"cli": "claude", "auto_restart": True, "activity_hook": True}}}
    (bus.state_dir / "worker.heartbeat").write_bytes(b"2026-12-")
    plan = poll(bus, config=config, snapshot=[])
    assert plan["state"] == "HEARTBEAT_UNREADABLE"
    check(plan, sup.NONE)


def test_gone_codex_recovers_on_first_check_despite_repeated_sleep(bus):
    config = {"agents": {WORKER: {**CONFIG["agents"][WORKER], "cli": "codex"}}}
    path = bus.state_dir / "worker.heartbeat"
    path.write_text(ts._iso(NOW), encoding="utf-8")
    previous = poll(bus, config=config)
    path.write_bytes(b"2026-12-")
    # Eight hours of 30 minutes awake, 10 asleep. Stop at the first recovery.
    for minute in range(0, 8 * 60, 5):
        if minute % 40 < 30:
            previous = poll(bus, config=config, previous=previous, elapsed=minute * 60 + 15, snapshot=[])
            if previous["action"] == sup.STUCK_RECOVER:
                assert minute == 0
                return
    pytest.fail("Codex still has no recovery after eight hours")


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
    middle = poll(bus, previous=first, elapsed=200, config=config)
    later = poll(bus, previous=middle, elapsed=399, config=config, turn=2)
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


@pytest.mark.parametrize("phase", ["idle", "parked", "terminal"])
@pytest.mark.parametrize("request_kind", ["ordinary", "protected", "force"])
def test_long_pause_restarts_the_wait(bus, phase, request_kind):
    if request_kind != "ordinary":
        bus.set_role(WORKER, "lead")
    if request_kind == "force":
        bus.write_restart_request(WORKER, ts._auth_marker(force_protected=True))
    (bus.state_dir / "worker.heartbeat").write_bytes(b"")
    first = poll(bus, phase)
    resumed = poll(bus, phase, previous=first, elapsed=301)
    check(resumed, sup.NONE)
    before = poll(bus, phase, previous=resumed, elapsed=301 + LIMIT - 1)
    check(before, sup.NONE)
    expected = {"ordinary": sup.STUCK_RECOVER, "protected": sup.WARN_ONLY, "force": sup.RELAUNCH}
    check(poll(bus, phase, previous=before, elapsed=301 + LIMIT), expected[request_kind])


@pytest.mark.parametrize("bad", [None, "old", [], True, -1, NOW - 1, NOW + 181,
                                 float("nan"), float("inf"), 10**400])
def test_untrusted_last_read_starts_a_new_wait(bus, bad):
    (bus.state_dir / "worker.heartbeat").write_bytes(b"")
    first = poll(bus)
    if bad is None:
        first["next_state"].pop("heartbeat_unreadable_last", None)  # State from the previous version.
    else:
        first["next_state"]["heartbeat_unreadable_last"] = bad
    check(poll(bus, previous=first, elapsed=LIMIT), sup.NONE)


@pytest.mark.parametrize("seconds", [15, 150])
def test_codex_wait_uses_the_gap_between_adjacent_checks(bus, seconds):
    config = {"agents": {WORKER: {"cli": "codex", "wrapped": True, "auto_restart": True}}, "poll_seconds": seconds}
    (bus.state_dir / "worker.heartbeat").write_bytes(b"")
    gap = max(300, 3 * seconds)
    first = poll(bus, config=config)
    previous = first
    for elapsed in range(gap, 2400, gap):
        previous = poll(bus, previous=previous, elapsed=elapsed, config=config)
        check(previous, sup.NONE)
    check(poll(bus, previous=previous, elapsed=2400, config=config), sup.STUCK_RECOVER)
    check(poll(bus, previous=previous, elapsed=elapsed + gap + 1, config=config), sup.NONE)


def test_console_announces_each_wait_once_and_names_a_pending_restart(bus):
    shell = ts._pick_powershell()
    if not shell:
        pytest.skip("Windows PowerShell Core is required for the generated console log")
    (bus.state_dir / "worker.heartbeat").write_bytes(b"")
    bus.set_role(WORKER, "lead")
    first = poll(bus)
    second = poll(bus, previous=first, elapsed=15)
    bus.write_restart_request(WORKER, ts._auth_marker(force_protected=True))
    pending = poll(bus, previous=second, elapsed=30)
    resumed = poll(bus, previous=pending, elapsed=3600)
    repeated = poll(bus, previous=resumed, elapsed=3615)
    # Run only the generated log block, including its memory across rounds.
    start = sup.PS_TEMPLATE.index("# Console action log: announce")
    block = sup.PS_TEMPLATE[start:sup.PS_TEMPLATE.index("switch ($p.action)", start)]
    rows = [{"action": p["action"], "state": p["state"], "reason": p["reason"]}
            for p in (first, second, pending, resumed, repeated)]
    path = bus.root / "plans.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    script = bus.root / "log.ps1"
    script.write_text("$lastLogged = @{}\n$name = 'worker'\n"
                      "foreach ($p in (Get-Content -Raw plans.json | ConvertFrom-Json)) {\n"
                      + block + "\n}\n", encoding="utf-8")
    result = subprocess.run([shell, "-NoProfile", "-File", str(script)], cwd=bus.root, capture_output=True,
                            text=True, check=True, timeout=30)
    prefix = "supervisor: Cannot read the sign of life of worker. The supervisor will wait until about "
    assert result.stdout.splitlines() == [
        f"{prefix}{ts._iso(NOW + LIMIT)}.",
        f"{prefix}{ts._iso(NOW + LIMIT)}. A restart request is waiting.",
        f"{prefix}{ts._iso(NOW + 3600 + LIMIT)}. A restart request is waiting.",
    ]
