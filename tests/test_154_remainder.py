"""Regression tests for the remaining #154 contention and crash paths."""

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from agenttalk import cli
from agenttalk.store import LockContention, Store
from agenttalk.wrapper import loop, obligations, run
from agenttalk.wrapper_logs import WrapperLifecycleLog


def _busy():
    return LockContention("busy", what="test")


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_role("alpha", "lead")
    message = store.send(sender="alpha", recipient="beta", kind="question", body="please", meta={"request_id": "q-154"})
    return store, message


def _fake_driver(monkeypatch, calls):
    def make_drive(*args, **kwargs):
        def drive(record):
            calls.append(record["id"])
            Path(record["reply_draft"]["path"]).write_text("answer", encoding="utf-8")
            return True

        return drive

    monkeypatch.setattr(run, "make_drive", make_drive)
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *a, **k: run.LaunchPreflightResult(argv, None))


_HOLDER = r"""
import msvcrt, sys, time
from pathlib import Path
with open(sys.argv[1], "r+b") as guard:
    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    Path(sys.argv[2]).write_text("ready")
    time.sleep(14.0)
    guard.seek(0)
    msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
"""


@pytest.mark.skipif(os.name != "nt", reason="uses a real Windows byte-range lock")
@pytest.mark.parametrize("mode", ["one-shot", "lead-loop", "lead-turn", "lead-cadence"])
def test_real_guard_is_retried_without_duplicate_drive(team, tmp_path, monkeypatch, mode):
    store, message = team
    calls = []
    _fake_driver(monkeypatch, calls)
    holder = []
    ready = tmp_path / "ready"

    def hold(guard):
        if holder:
            return
        guard.parent.mkdir(parents=True, exist_ok=True)
        if not guard.exists() or not guard.stat().st_size:
            guard.write_bytes(b"0")
        process = subprocess.Popen([sys.executable, "-c", _HOLDER, str(guard), str(ready)])
        holder.append(process)
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)

    if mode == "one-shot":
        original = obligations.DetectionCommitGate.authorize_no_admission_drive

        def authorize(self, *args, **kwargs):
            hold(store.dir / ".message-publication.generation")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(obligations.DetectionCommitGate, "authorize_no_admission_drive", authorize)
    else:
        store.set_managed_lead_loop("beta")
        original_loop = loop.run_loop

        def run_one(*args, **kwargs):
            if mode == "lead-cadence":
                assert not kwargs["cadence"]().ran
            return original_loop(*args, **{**kwargs, "max_turns": 1})

        monkeypatch.setattr(loop, "run_loop", run_one)
        original = Store.renew_lead_loop_lease

        def renew(self, *args, **kwargs):
            caller = sys._getframe(2).f_code.co_name
            blocked_at = (
                (
                    mode == "lead-loop"
                    and calls
                    and caller == "heartbeat"
                    and sys._getframe(3).f_code.co_name == "_run_continuous"
                )
                or (mode == "lead-turn" and caller == "_lead_loop_drive")
                or (mode == "lead-cadence" and caller == "_cadence")
            )
            if blocked_at and not holder:
                hold(store.state_dir / ".beta.lead-loop-lease.lock.generation")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Store, "renew_lead_loop_lease", renew)
    args = ["--root", str(store.root), "wrap", "--for", "beta", "--cli", "codex", "--loop"]
    args += ["--one-shot", "--to-request", "q-154"] if mode == "one-shot" else ["--lead-loop"]
    try:
        rc = cli.main([*args, "--", "codex"])
    finally:
        for process in holder:
            process.wait(timeout=20)
    assert holder and rc == (0 if mode == "one-shot" else cli._LEAD_LOOP_STOOD_DOWN_EXIT)
    assert calls == [message.id]
    assert len([m for m in store.messages_for("alpha") if m.sender == "beta"]) == 1
    if mode != "one-shot":
        assert store.cursor("beta") == message.id
    else:
        assert store.thread_seen("beta", "q-154") == message.id
        assert store.cursor("beta") == ""


def _gate(store):
    return obligations.DetectionCommitGate(
        store, "beta", obligations.PolicySnapshot.inactive(agent="beta"), fence="test"
    )


def _one_shot(store, gate, drive, **kwargs):
    return loop.run_loop(store, "beta", drive, only_request_id="q-154", commit_gate=gate, **kwargs)


def test_one_shot_authorization_retries_only_contention(team, monkeypatch):
    store, message = team
    gate = _gate(store)
    original = gate.authorize_no_admission_drive
    tries = []

    def authorize(*args, **kwargs):
        tries.append(1)
        if len(tries) < 3:
            raise _busy()
        return original(*args, **kwargs)

    monkeypatch.setattr(gate, "authorize_no_admission_drive", authorize)
    calls = []

    def drive(record):
        calls.append(record["id"])
        Path(record["reply_draft"]["path"]).write_text("answer", encoding="utf-8")
        return True

    contention = []
    assert (
        _one_shot(
            store,
            gate,
            drive,
            sleep=lambda _: None,
            clock=lambda: 0,
            max_polls=4,
            on_one_shot_contention=contention.append,
        )
        == 1
    )
    assert len(tries) == 3 and calls == [message.id]
    assert len([value for value in contention if value is not None]) == 2
    assert contention[-1] is None


def test_one_shot_plain_timeout_is_not_retried(team, monkeypatch):
    store, _ = team
    gate = _gate(store)

    def fail(*args, **kwargs):
        raise TimeoutError("unsafe timeout")

    monkeypatch.setattr(gate, "authorize_no_admission_drive", fail)
    with pytest.raises(TimeoutError, match="unsafe timeout"):
        _one_shot(store, gate, lambda _: True, sleep=lambda _: None, clock=lambda: 0, max_polls=3)


def _invoke_wrapper(store, monkeypatch, fn, *, lead=False):
    _fake_driver(monkeypatch, [])
    if lead:
        store.set_managed_lead_loop("beta")
    monkeypatch.setattr(loop, "run_loop", fn)
    return cli._wrap_loop_mode(
        store, "beta", cli="codex", base_argv=["codex"], sender="beta", min_interval=0.0, render=False, lead_loop=lead
    )


def test_heartbeat_skips_busy_renewal_and_precommit_stays_strict(team, monkeypatch):
    store, _ = team
    original = store.renew_lead_loop_lease
    checks = []

    def exercise(*args, **kwargs):
        monkeypatch.setattr(store, "renew_lead_loop_lease", lambda *a, **k: (_ for _ in ()).throw(_busy()))
        kwargs["heartbeat"]()
        assert store.read_heartbeat("beta") is not None
        with pytest.raises(LockContention):
            kwargs["pre_commit"]()
        checks.append(store.cursor("beta"))
        monkeypatch.setattr(store, "renew_lead_loop_lease", original)
        return 0

    _invoke_wrapper(store, monkeypatch, exercise, lead=True)
    assert checks == [""]


@pytest.mark.parametrize("exc", [RuntimeError("broken"), KeyboardInterrupt()])
def test_unexpected_exit_marks_health_and_keeps_original(team, monkeypatch, exc):
    store, _ = team

    def crash(*args, **kwargs):
        raise exc

    with pytest.raises(type(exc)) as caught:
        _invoke_wrapper(store, monkeypatch, crash)
    assert caught.value is exc
    health = store.read_health("beta")
    assert health["state"] == "crashed_or_exited" and health["reason_code"] == "wrapper_exited"


def test_one_shot_busy_stops_at_wall_without_driving(team, monkeypatch):
    store, _ = team
    gate = _gate(store)
    elapsed = [0.0]
    sleeps = []

    def blocked(*args, **kwargs):
        elapsed[0] += 0.8
        raise _busy()

    def sleep(seconds):
        sleeps.append(seconds)
        elapsed[0] += seconds

    monkeypatch.setattr(gate, "authorize_no_admission_drive", blocked)
    turns = _one_shot(
        store,
        gate,
        lambda _: pytest.fail("must not drive"),
        sleep=sleep,
        clock=lambda: elapsed[0],
        max_wall=1.0,
        idle_interval=0.5,
        max_idle_interval=1.0,
    )
    assert turns == 0 and elapsed[0] == pytest.approx(1.0)
    assert sleeps == pytest.approx([0.2]) and store.cursor("beta") == ""


def test_one_shot_exhausted_busy_lock_is_named(team, monkeypatch, capsys):
    store, _ = team
    _fake_driver(monkeypatch, [])
    original = loop.run_loop
    monkeypatch.setattr(
        loop, "run_loop", lambda *a, **k: original(*a, **{**k, "max_polls": 1, "sleep": lambda _: None})
    )
    monkeypatch.setattr(
        obligations.DetectionCommitGate,
        "authorize_no_admission_drive",
        lambda *a, **k: (_ for _ in ()).throw(_busy()),
    )
    assert (
        cli._wrap_loop_mode(
            store,
            "beta",
            cli="codex",
            base_argv=["codex"],
            sender="beta",
            min_interval=0.0,
            render=False,
            one_shot_request_id="q-154",
        )
        == 1
    )
    error = capsys.readouterr().err
    assert "busy" in error.lower() and "lock" in error.lower()
    assert "test" in error
    assert "no message on request" not in error
    assert store.cursor("beta") == ""


@pytest.mark.skipif(os.name != "nt", reason="uses a real Windows byte-range lock")
@pytest.mark.parametrize("start_at", ["replay", "authorization"])
def test_one_shot_names_real_publication_lock_across_polls(team, tmp_path, monkeypatch, capsys, start_at):
    store, _ = team
    calls = []
    _fake_driver(monkeypatch, calls)
    guard = store.dir / ".message-publication.generation"
    ready = tmp_path / "ready"
    holder = []
    polls = []
    original_poll = loop.recv_api.poll
    original_run = loop.run_loop

    def poll(*args, **kwargs):
        polls.append(1)
        return original_poll(*args, **kwargs)

    def start_holder():
        if holder:
            return
        process = subprocess.Popen(
            [sys.executable, "-c", _HOLDER.replace("time.sleep(14.0)", "sys.stdin.read(1)"), str(guard), str(ready)],
            stdin=subprocess.PIPE,
        )
        holder.append(process)
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.01)

    method = "resolve_landed_response" if start_at == "replay" else "authorize_no_admission_drive"
    original_method = getattr(obligations.DetectionCommitGate, method)

    def blocked(self, *args, **kwargs):
        start_holder()
        return original_method(self, *args, **kwargs)

    monkeypatch.setattr(loop.recv_api, "poll", poll)
    monkeypatch.setattr(obligations.DetectionCommitGate, method, blocked)
    monkeypatch.setattr(
        loop, "run_loop", lambda *a, **k: original_run(*a, **{**k, "max_wall": 12, "idle_interval": 0.01})
    )
    try:
        rc = cli._wrap_loop_mode(
            store, "beta", cli="codex", base_argv=["codex"], sender="beta", min_interval=0.0,
            render=False, one_shot_request_id="q-154",
        )
    finally:
        if holder:
            holder[0].communicate(input=b"x", timeout=15)
    assert rc == 1 and len(polls) >= 2 and not calls
    last_line = capsys.readouterr().err.strip().splitlines()[-1].lower()
    assert "message publication" in last_line and "lock" in last_line
    assert "no message on request" not in last_line
    assert store.cursor("beta") == ""


def test_lost_lease_stops_at_heartbeat(team, monkeypatch):
    store, _ = team

    def lose(*args, **kwargs):
        monkeypatch.setattr(store, "renew_lead_loop_lease", lambda *a, **k: None)
        kwargs["heartbeat"]()
        pytest.fail("lost lease must stop the loop")

    assert _invoke_wrapper(store, monkeypatch, lose, lead=True) == cli._LEAD_LOOP_LEASE_LOST_EXIT
    assert store.cursor("beta") == ""


@pytest.mark.parametrize("phase", ["turn", "cadence"])
def test_lost_lease_stops_before_a_turn_or_cadence(team, monkeypatch, phase):
    store, message = team
    calls = []
    _fake_driver(monkeypatch, calls)
    store.set_managed_lead_loop("beta")

    def exercise(*args, **kwargs):
        monkeypatch.setattr(store, "renew_lead_loop_lease", lambda *a, **k: None)
        if phase == "turn":
            args[2]({"id": message.id})
        else:
            kwargs["cadence"]()
        pytest.fail("lost lease must stop the loop")

    monkeypatch.setattr(loop, "run_loop", exercise)
    assert (
        cli._wrap_loop_mode(
            store,
            "beta",
            cli="codex",
            base_argv=["codex"],
            sender="beta",
            min_interval=0.0,
            render=False,
            lead_loop=True,
        )
        == cli._LEAD_LOOP_LEASE_LOST_EXIT
    )
    assert calls == [] and store.cursor("beta") == ""


def test_precommit_retries_a_busy_lease_before_returning(team, monkeypatch):
    store, _ = team
    original = store.renew_lead_loop_lease
    calls = []

    def exercise(*args, **kwargs):
        def renew(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise _busy()
            return original(*a, **k)

        monkeypatch.setattr(store, "renew_lead_loop_lease", renew)
        kwargs["pre_commit"]()
        return 0

    _invoke_wrapper(store, monkeypatch, exercise, lead=True)
    assert len(calls) == 2 and store.cursor("beta") == ""


def test_heartbeat_does_not_retry_plain_timeout(team, monkeypatch):
    store, _ = team

    def exercise(*args, **kwargs):
        def fail(*a, **k):
            raise TimeoutError("unsafe timeout")

        monkeypatch.setattr(store, "renew_lead_loop_lease", fail)
        kwargs["heartbeat"]()

    with pytest.raises(TimeoutError, match="unsafe timeout"):
        _invoke_wrapper(store, monkeypatch, exercise, lead=True)
    assert store.cursor("beta") == ""


@pytest.mark.parametrize("owner,write_fails", [(False, False), (True, True)])
def test_crash_health_is_fenced_and_never_masks_original(team, monkeypatch, owner, write_fails):
    from agenttalk.wrapper.health import WrapperHealthWriter

    store, _ = team
    writes = []
    failure = RuntimeError("original failure")

    def crash(*args, **kwargs):
        monkeypatch.setattr(run, "is_active_wrapper", lambda *a: owner)
        raise failure

    def health(*args, **kwargs):
        writes.append(1)
        if write_fails:
            raise OSError("health unavailable")

    monkeypatch.setattr(WrapperHealthWriter, "crashed_or_exited", health)
    with pytest.raises(RuntimeError) as caught:
        _invoke_wrapper(store, monkeypatch, crash)
    assert caught.value is failure and len(writes) == int(owner)


def test_new_wrapper_clears_crash_health(team, monkeypatch):
    store, _ = team

    def crash(*args, **kwargs):
        raise RuntimeError("broken")

    with pytest.raises(RuntimeError):
        _invoke_wrapper(store, monkeypatch, crash)
    assert store.read_health("beta")["state"] == "crashed_or_exited"

    def restart(*args, **kwargs):
        kwargs["on_health_idle"]()
        return 0

    assert _invoke_wrapper(store, monkeypatch, restart) == 0
    assert store.read_health("beta")["state"] == "idle_waiting"


def test_readme_launchers_keep_output():
    text = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    section = text[
        text.index("   For example, on Windows (PowerShell, no window):") : text.index("2. **The lead's timers.**")
    ]
    assert "-RedirectStandardOutput" in section and "-RedirectStandardError" in section
    assert ">> codex-rev.log 2>&1" in section and "rotate" in section
    assert "copy them before you start the seat again" in section
    assert "> /dev/null" not in section


def test_release_failure_does_not_replace_original_crash(team, monkeypatch):
    store, _ = team
    original = RuntimeError("original")

    def crash(*args, **kwargs):
        def fail(*a, **k):
            raise OSError("release failed")

        monkeypatch.setattr(store, "release_lead_loop_lease", fail)
        raise original

    with pytest.raises(RuntimeError) as caught:
        _invoke_wrapper(store, monkeypatch, crash, lead=True)
    assert caught.value is original
    assert store.read_health("beta")["state"] == "crashed_or_exited"


@pytest.mark.parametrize("busy_attempts", [5, 6, 7])
def test_a_lead_waiting_for_its_busy_lease_lock_shows_contention_then_idle(team, monkeypatch, busy_attempts, capsys):
    """#154 (second read of PR-B): while a lead waits for its busy lease lock before a turn, its health says so."""
    store, message = team
    store.set_managed_lead_loop("beta")

    def health():
        view = store.read_health("beta", ttl_seconds=999999)
        return view["state"], view["reason_code"]

    calls, at_turn, while_busy = [], [], []
    rows = io.StringIO()
    log = WrapperLifecycleLog("beta", stream=rows)
    monkeypatch.setattr(WrapperLifecycleLog, "from_environment", lambda *a, **k: log)
    pauses = []
    monkeypatch.setattr(cli, "time", Mock(wraps=time, sleep=pauses.append))

    def make_drive(*args, **kwargs):
        def drive(record):
            at_turn.append(health())
            calls.append(record["id"])
            Path(record["reply_draft"]["path"]).write_text("answer", encoding="utf-8")
            return True

        return drive

    monkeypatch.setattr(run, "make_drive", make_drive)
    monkeypatch.setattr(run, "preflight_launch_runtime", lambda argv, *a, **k: run.LaunchPreflightResult(argv, None))
    original_loop = loop.run_loop
    monkeypatch.setattr(loop, "run_loop", lambda *args, **kwargs: original_loop(*args, **{**kwargs, "max_turns": 1}))
    original = Store.renew_lead_loop_lease

    def renew(self, *args, **kwargs):
        if sys._getframe(2).f_code.co_name == "_lead_loop_drive" and len(while_busy) < busy_attempts:
            while_busy.append(health())
            raise LockContention("busy", what="lead lease", lock_file="lease.lock")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "renew_lead_loop_lease", renew)
    rc = cli.main(
        ["--root", str(store.root), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--lead-loop", "--", "codex"]
    )
    assert rc == cli._LEAD_LOOP_STOOD_DOWN_EXIT and calls == [message.id]
    assert while_busy[1:] == [("rate_limited_or_outage", loop.LOCK_CONTENTION_REASON)] * (busy_attempts - 1)
    assert at_turn == [("idle_waiting", "idle_waiting")]
    assert len(pauses) == busy_attempts and all(delay > 0 for delay in pauses)
    events = [json.loads(line) for line in rows.getvalue().splitlines()]
    notices = [e for e in events if e["event"] == "wrapper_lock_contention_persisting"]
    expected = [("admission", "lead lease", "lease.lock", 6)] if busy_attempts >= 6 else []
    assert [(e["phase"], e["lock"], e["lock_file"], e["attempts"]) for e in notices] == expected
    assert capsys.readouterr().err.count("store lock contention persists") == len(expected)


def test_a_lead_that_loses_its_lease_after_a_busy_wait_does_not_keep_saying_busy(team, monkeypatch):
    """#154 (third read of PR-B): the lease-loss exit replaces the lock-contention health."""
    store, _ = team
    store.set_managed_lead_loop("beta")
    _fake_driver(monkeypatch, [])
    original_loop = loop.run_loop
    monkeypatch.setattr(loop, "run_loop", lambda *args, **kwargs: original_loop(*args, **{**kwargs, "max_turns": 1}))
    original = Store.renew_lead_loop_lease
    attempts = []

    def renew(self, *args, **kwargs):
        if sys._getframe(2).f_code.co_name == "_lead_loop_drive":
            attempts.append(1)
            if len(attempts) == 1:
                raise _busy()  # first the lease lock is busy ...
            return None  # ... then the lease is gone
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "renew_lead_loop_lease", renew)
    rc = cli.main(
        ["--root", str(store.root), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--lead-loop", "--", "codex"]
    )
    health = store.read_health("beta", ttl_seconds=999999)
    assert rc == cli._LEAD_LOOP_LEASE_LOST_EXIT and len(attempts) == 2
    assert (health["state"], health["reason_code"]) == ("crashed_or_exited", "managed_lead_loop_lease_lost")


def test_a_lead_whose_stand_down_marker_fails_does_not_keep_saying_idle(team, monkeypatch, capsys):
    """#154 (fourth read of PR-B): a failed stand-down marker write still records the exit and frees the lease."""
    store, _ = team
    store.set_managed_lead_loop("beta")
    _fake_driver(monkeypatch, [])
    original_loop = loop.run_loop
    monkeypatch.setattr(loop, "run_loop", lambda *args, **kwargs: original_loop(*args, **{**kwargs, "max_turns": 1}))
    original = Store.renew_lead_loop_lease
    attempts = []

    def renew(self, *args, **kwargs):
        if sys._getframe(2).f_code.co_name == "_lead_loop_drive":
            attempts.append(1)
            if len(attempts) == 1:
                raise _busy()  # a busy wait first, so health has been rewritten to idle before the return
        return original(self, *args, **kwargs)

    def fail_marker(*args, **kwargs):
        raise OSError("injected exit marker failure")

    monkeypatch.setattr(Store, "renew_lead_loop_lease", renew)
    monkeypatch.setattr(Store, "write_lead_loop_exit", fail_marker)
    rc = cli.main(
        ["--root", str(store.root), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--lead-loop", "--", "codex"]
    )
    health = store.read_health("beta", ttl_seconds=999999)
    assert rc != 0 and len(attempts) == 2
    assert "injected exit marker failure" in capsys.readouterr().err  # the error stays visible
    assert (health["state"], health["reason_code"]) == ("crashed_or_exited", "wrapper_exited")
    assert store.read_lead_loop_lease("beta") is None


def test_stand_down_does_not_overwrite_replacement_health(team, monkeypatch):
    from agenttalk.wrapper.health import WrapperHealthWriter

    store, _ = team
    release = store.release_lead_loop_lease
    replaced = []

    def handoff(agent, **kwargs):
        released = release(agent, **kwargs)
        assert released
        new = store.acquire_lead_loop_lease(agent, owner_pid=os.getpid(), wrapper_generation="replacement")
        assert new is not None
        run.claim_wrapper_ownership(store, agent, "replacement")
        WrapperHealthWriter(store, agent, "codex", mode="lead-loop", min_interval=0).idle()
        replaced.append(new["lease_id"])
        return released

    monkeypatch.setattr(store, "release_lead_loop_lease", handoff)
    assert _invoke_wrapper(store, monkeypatch, lambda *a, **k: 0, lead=True) == cli._LEAD_LOOP_STOOD_DOWN_EXIT
    assert replaced and store.read_lead_loop_lease("beta")["lease_id"] == replaced[0]
    assert store.read_health("beta")["state"] == "idle_waiting"


@pytest.mark.parametrize("failure", ["busy", "error"])
def test_failed_release_does_not_overwrite_replacement_health(team, monkeypatch, failure):
    from agenttalk.wrapper.health import WrapperHealthWriter

    store, _ = team

    def failed_release(agent, **kwargs):
        run.claim_wrapper_ownership(store, agent, "replacement")
        WrapperHealthWriter(store, agent, "codex", mode="lead-loop", min_interval=0).idle()
        if failure == "busy":
            raise _busy()
        raise OSError("release failed")

    monkeypatch.setattr(store, "release_lead_loop_lease", failed_release)
    if failure == "busy":
        assert _invoke_wrapper(store, monkeypatch, lambda *a, **k: 0, lead=True) == cli._LEAD_LOOP_STOOD_DOWN_EXIT
    else:
        with pytest.raises(OSError, match="release failed"):
            _invoke_wrapper(store, monkeypatch, lambda *a, **k: 0, lead=True)
    assert store.read_health("beta")["state"] == "idle_waiting"


def test_busy_renewal_does_not_overwrite_replacement_health(team, monkeypatch):
    from agenttalk.wrapper.health import WrapperHealthWriter

    store, _ = team
    store.set_managed_lead_loop("beta")
    _fake_driver(monkeypatch, [])
    original_loop = loop.run_loop
    monkeypatch.setattr(loop, "run_loop", lambda *a, **k: original_loop(*a, **{**k, "max_turns": 1}))
    original = Store.renew_lead_loop_lease
    attempts = []

    def renew(self, *args, **kwargs):
        if sys._getframe(2).f_code.co_name == "_lead_loop_drive":
            attempts.append(1)
            if len(attempts) == 1:
                run.claim_wrapper_ownership(store, "beta", "replacement")
                WrapperHealthWriter(store, "beta", "codex", mode="lead-loop", min_interval=0).idle()
                raise _busy()
            return None
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "renew_lead_loop_lease", renew)
    rc = cli.main(
        ["--root", str(store.root), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--lead-loop", "--", "codex"]
    )
    assert rc == cli._LEAD_LOOP_LEASE_LOST_EXIT and len(attempts) == 2
    assert store.read_health("beta")["state"] == "idle_waiting"


def test_damaged_owner_file_does_not_prevent_lead_stand_down(team, monkeypatch):
    store, _ = team
    store.set_managed_lead_loop("beta")
    _fake_driver(monkeypatch, [])

    def stop(*args, **kwargs):
        kwargs["on_health_idle"]()
        assert store.read_lead_loop_lease("beta") is not None
        assert store.read_waiting("beta") is not None
        run._owner_path(store, "beta").write_bytes(b"\xff")
        return 0

    monkeypatch.setattr(loop, "run_loop", stop)
    rc = cli.main(
        ["--root", str(store.root), "wrap", "--for", "beta", "--cli", "codex", "--loop", "--lead-loop", "--", "codex"]
    )
    assert rc == cli._LEAD_LOOP_STOOD_DOWN_EXIT
    assert store.read_lead_loop_lease("beta") is None
    assert store.read_waiting("beta") is None


@pytest.mark.parametrize("outcome", ["busy", "error", "not-owned"])
def test_damaged_owner_file_does_not_mask_release_result(team, monkeypatch, outcome):
    store, _ = team

    def release(agent, **kwargs):
        run._owner_path(store, agent).write_bytes(b"\xff")
        if outcome == "busy":
            raise _busy()
        if outcome == "error":
            raise OSError("original release error")
        return False

    monkeypatch.setattr(store, "release_lead_loop_lease", release)
    if outcome == "error":
        with pytest.raises(OSError, match="original release error"):
            _invoke_wrapper(store, monkeypatch, lambda *a, **k: 0, lead=True)
    else:
        assert _invoke_wrapper(store, monkeypatch, lambda *a, **k: 0, lead=True) == cli._LEAD_LOOP_STOOD_DOWN_EXIT
