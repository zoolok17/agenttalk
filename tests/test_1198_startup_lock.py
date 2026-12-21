"""Startup contention is recorded without disturbing another wrapper."""

import io
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager

import pytest

from agenttalk import cli
from agenttalk.store import LockContention, Store
from agenttalk.wrapper import loop, run
from agenttalk.wrapper.health import WrapperHealthWriter
from agenttalk.wrapper_logs import WrapperLifecycleLog


HOLDER = """
import msvcrt, sys, time
from pathlib import Path
with open(sys.argv[1], 'r+b') as f:
    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    Path(sys.argv[2]).write_text('ready')
    while not Path(sys.argv[3]).exists(): time.sleep(.02)
    f.seek(0)
    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
"""


@pytest.mark.skipif(os.name != "nt", reason="real Windows lock")
@pytest.mark.parametrize("site", ["config", "lease", "waiting"])
def test_startup_contention_records_exit_and_preserves_ownership(tmp_path, monkeypatch, site):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_role("alpha", "lead")
    store.set_managed_lead_loop("beta")
    with store._config_lock():
        pass
    with store._lead_loop_lease_lock("beta"):
        pass
    with store._waiting_lock("beta"):
        pass
    if site == "lease":
        assert store.acquire_lead_loop_lease("beta", owner_pid=os.getpid(), lease_id="incumbent")
    store.write_health("beta", {"state": "idle_waiting", "reason_code": "prior-run"})
    log = io.StringIO()
    monkeypatch.setattr(
        WrapperLifecycleLog, "from_environment", classmethod(lambda cls, agent, **kw: cls(agent, stream=log))
    )
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *a, **k: run.LaunchPreflightResult(argv, None))
    monkeypatch.setattr(run, "select_runtime_mode", lambda *a, **k: "source")
    monkeypatch.setattr(loop, "run_loop", lambda *a, **k: pytest.fail("must not drive"))
    guards = {
        "config": store.dir / ".config.lock.generation",
        "lease": store.state_dir / ".beta.lead-loop-lease.lock.generation",
        "waiting": store.state_dir / ".beta.waiting.lock.generation",
    }
    ready, release = tmp_path / "ready", tmp_path / "release"
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(guards[site]), str(ready), str(release)])
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert holder.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        args = ["--root", str(tmp_path), "wrap", "--for", "beta", "--cli", "codex", "--loop"]
        if site != "config":
            args.append("--lead-loop")
        assert cli.main([*args, "--", "fake-child"]) == 2
        event = json.loads(log.getvalue().splitlines()[-1])
        assert (event["event"], event["exit_code"], event["reason"]) == ("wrapper_exited", 2, "startup_lock_busy")
        health = store.read_health_raw("beta")
        if site != "waiting":
            assert health["reason_code"] == "prior-run"
        else:
            assert health["state"] == "crashed_or_exited" and health["reason_code"] == "startup_lock_busy"
            assert store.read_lead_loop_lease("beta") is None
        if site == "lease":
            assert store.read_lead_loop_lease("beta")["lease_id"] == "incumbent"
    finally:
        release.write_text("release", encoding="utf-8")
        holder.wait(timeout=20)


def test_plain_timeout_is_not_startup_lock_contention(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    monkeypatch.setattr(Store, "clear_config_blocked_hold", lambda *a: (_ for _ in ()).throw(TimeoutError("plain")))
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *a, **k: run.LaunchPreflightResult(argv, None))
    monkeypatch.setattr(run, "select_runtime_mode", lambda *a, **k: "source")
    events = []
    monkeypatch.setattr(WrapperLifecycleLog, "wrapper_exited", lambda self, code, *, reason: events.append(reason))
    assert cli.main(["--root", str(tmp_path), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--", "fake"]) == 2
    assert "startup_lock_busy" not in events


@pytest.mark.parametrize("owned", [True, False])
def test_startup_cleanup_is_owner_fenced_and_survives_health_failure(tmp_path, monkeypatch, owned):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_managed_lead_loop("beta")
    store.write_health("beta", {"state": "idle_waiting", "reason_code": "prior-run"})
    acquire = Store.acquire_lead_loop_lease
    lease_lock = Store._lead_loop_lease_lock
    writes = []
    locked = []

    @contextmanager
    def tracked_lock(self, agent):
        with lease_lock(self, agent):
            locked.append(True)
            try:
                yield
            finally:
                locked.pop()

    def fail_after_acquire(self, agent, **kwargs):
        if not owned:
            kwargs["lease_id"] = "incumbent"
        assert acquire(self, agent, **kwargs)
        raise LockContention("busy", what="test")

    def fail_health(*args, **kwargs):
        writes.append(bool(locked))
        raise OSError("health unavailable")

    monkeypatch.setattr(Store, "acquire_lead_loop_lease", fail_after_acquire)
    monkeypatch.setattr(Store, "_lead_loop_lease_lock", tracked_lock)
    monkeypatch.setattr(WrapperHealthWriter, "crashed_or_exited", fail_health)
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *a, **k: run.LaunchPreflightResult(argv, None))
    monkeypatch.setattr(run, "select_runtime_mode", lambda *a, **k: "source")
    assert (
        cli.main(
            ["--root", str(tmp_path), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--lead-loop", "--", "fake"]
        )
        == 2
    )
    assert writes == ([True] if owned else [])
    lease = store.read_lead_loop_lease("beta")
    assert lease is None if owned else lease["lease_id"] == "incumbent"
    assert store.read_health_raw("beta")["reason_code"] == "prior-run"


@pytest.mark.skipif(os.name != "nt", reason="real Windows lock")
def test_launch_config_blocked_with_busy_config_lock_exits_as_startup_lock_busy(tmp_path, monkeypatch):
    # Our Claude reviewer's P2: a launch problem recorded under a busy config lock ended as a general error.
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    with store._config_lock():
        pass
    store.write_health("beta", {"state": "idle_waiting", "reason_code": "prior-run"})
    log = io.StringIO()
    monkeypatch.setattr(
        WrapperLifecycleLog, "from_environment", classmethod(lambda cls, agent, **kw: cls(agent, stream=log))
    )
    monkeypatch.setattr(run, "select_runtime_mode", lambda *a, **k: "source")
    monkeypatch.setattr(
        run, "preflight_launch_runtime", lambda argv, *a, **k: run.LaunchPreflightResult(argv, "runtime missing")
    )
    monkeypatch.setattr(loop, "run_loop", lambda *a, **k: pytest.fail("must not drive"))
    ready, release = tmp_path / "ready", tmp_path / "release"
    guard = store.dir / ".config.lock.generation"
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(guard), str(ready), str(release)])
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert holder.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        args = ["--root", str(tmp_path), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--", "fake-child"]
        assert cli.main(args) == 2
        event = json.loads(log.getvalue().splitlines()[-1])
        assert (event["event"], event["exit_code"], event["reason"]) == ("wrapper_exited", 2, "startup_lock_busy")
        assert store.read_health_raw("beta")["reason_code"] == "prior-run"
        assert not store.config_blocked_hold_path("beta").exists()
    finally:
        release.write_text("release", encoding="utf-8")
        holder.wait(timeout=20)
