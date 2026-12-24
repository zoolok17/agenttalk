"""A deliberate stand-down survives a busy lease-release lock."""

import os
import subprocess
import sys
import time

import pytest

from agenttalk import cli, supervisor
from agenttalk.store import Store
from agenttalk.wrapper import run


HOLDER = r"""
import msvcrt, sys
from pathlib import Path
with open(sys.argv[1], "r+b") as guard:
    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    Path(sys.argv[2]).write_text("ready")
    sys.stdin.read(1)
    guard.seek(0)
    msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
"""


def team(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_operator_facing("alpha")
    store.set_managed_lead_loop("beta")
    store.send(
        sender="alpha", recipient="beta", kind="release", body="stop",
        meta={"release_authority": "human", "operator_decision": "true", "authority_reason": "stop"},
    )
    monkeypatch.setattr(run, "make_drive", lambda *a, **k: lambda _: pytest.fail("release must not be driven"))
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *a, **k: run.LaunchPreflightResult(argv, None))
    return store


def wrap(store):
    return cli._wrap_loop_mode(
        store, "beta", cli="codex", base_argv=["codex"], sender="beta",
        min_interval=0.0, render=False, lead_loop=True,
    )


def supervisor_decision(marker):
    report = {"agents": {"beta": {
        "protected": False, "heartbeat_stale": True, "heartbeat_age_seconds": 9999.0,
        "waiting_pid_alive": False, "restart_request": None, "lead_loop_exit": marker,
    }}}
    state = {"agents": {"beta": {"brain_pid": 99, "brain_start": "2026-07-04T07:20:31.2000000+00:00",
                                  "readiness_seen": True,
                                  "resume_available": True, "launching": False}}}
    config = {
        "root": "test-root", "agents": {"beta": {"auto_restart": True, "cli": "codex", "activity_hook": True}},
        "backoff": {"base_seconds": 30, "cap_seconds": 900, "reset_after_seconds": 180},
        "suspect_warn_interval_seconds": 300, "launch_grace_seconds": 120,
    }
    return supervisor.plan_actions(report, state, config, now_epoch=1_000_000, snapshot=[])["agents"]["beta"]


@pytest.mark.skipif(os.name != "nt", reason="uses a real Windows byte-range lock")
def test_busy_final_release_preserves_stand_down(tmp_path, monkeypatch):
    store = team(tmp_path, monkeypatch)
    original = store.release_lead_loop_lease
    holder = []
    markers_at_release = []
    ready = tmp_path / "holder-ready"

    def hold_then_release(*args, **kwargs):
        markers_at_release.append(store.read_lead_loop_exit("beta"))
        guard = store.state_dir / ".beta.lead-loop-lease.lock.generation"
        process = subprocess.Popen([sys.executable, "-c", HOLDER, str(guard), str(ready)], stdin=subprocess.PIPE)
        holder.append(process)
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "release_lead_loop_lease", hold_then_release)
    try:
        rc = wrap(store)
    finally:
        if holder:
            holder[0].communicate(input=b"x", timeout=15)
    assert holder and rc == cli._LEAD_LOOP_STOOD_DOWN_EXIT
    assert markers_at_release[0] and markers_at_release[0]["state"] == "stood_down"
    marker = store.read_lead_loop_exit("beta")
    assert marker and marker["state"] == "stood_down"
    assert store.read_lead_loop_lease("beta") is not None
    health = store.read_health("beta")
    assert health["state"] == "crashed_or_exited"
    assert health["reason_code"] == "lead_loop_lease_release_contended"
    plan = supervisor_decision(marker)
    assert (plan["action"], plan["state"]) == (supervisor.NONE, "LEAD_LOOP_STOOD_DOWN")


def test_failed_release_result_records_stopped_health(tmp_path, monkeypatch):
    store = team(tmp_path, monkeypatch)
    monkeypatch.setattr(store, "release_lead_loop_lease", lambda *a, **k: False)
    assert wrap(store) == cli._LEAD_LOOP_STOOD_DOWN_EXIT
    assert store.read_lead_loop_exit("beta")["state"] == "stood_down"
    health = store.read_health("beta")
    assert health["state"] == "crashed_or_exited"
    assert health["reason_code"] == "lead_loop_lease_release_failed"


def test_normal_stand_down_releases_lease(tmp_path, monkeypatch):
    store = team(tmp_path, monkeypatch)
    assert wrap(store) == cli._LEAD_LOOP_STOOD_DOWN_EXIT
    assert store.read_lead_loop_exit("beta")["state"] == "stood_down"
    assert store.read_lead_loop_lease("beta") is None
    health = store.read_health("beta")
    assert health["state"] == "crashed_or_exited"
    assert health["reason_code"] == "managed_lead_loop_stood_down"
