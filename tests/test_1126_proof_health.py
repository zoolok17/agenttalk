"""A proof warning remains visible across every health transition until recovery."""

import json

import pytest

from agenttalk.wrapper import draft_proof, loop, usage_park
from agenttalk.wrapper.health import WrapperHealthWriter
from test_1076_snapshot_proof import AGENT, Journey

WARNING = "draft_proof_marker_unavailable"
OTHER = "journal_unavailable"


def _health(journey):
    health = WrapperHealthWriter(journey.store, AGENT, "test", mode="wrapper-loop", min_interval=0)
    health.standing_warnings = (OTHER,)
    return health


def _callback(health):
    # On the old head the optional hook does not exist; the behavioral assertions below must fail.
    return {"on_proof_warning": health.proof_warning} if hasattr(health, "proof_warning") else {}


@pytest.mark.parametrize("park", ["config", "usage"])
def test_warning_survives_every_health_snapshot_while_parked(tmp_path, monkeypatch, park):
    journey = Journey(tmp_path)
    journey.send("message", "tk-park")
    health = _health(journey)
    snapshots = []
    write_health = journey.store.write_health

    def capture(agent, snapshot):
        snapshots.append(snapshot)
        return write_health(agent, snapshot)

    original_write = draft_proof._atomic_write_text

    def fail_marker(path, *args, **kwargs):
        if path.parent.name.endswith(".turns"):
            raise OSError("marker unavailable")
        return original_write(path, *args, **kwargs)

    def drive(record):
        health.turn_start(record)
        failure = loop.CLASS_CONFIG_BLOCKED if park == "config" else loop.CLASS_INFRA
        health.failure({}, failure)
        if park == "config":
            return loop.DriveOutcome(ok=False, failure_class=failure, summary="test")
        return loop.DriveOutcome(
            ok=False,
            failure_class=failure,
            summary="test",
            limit_fact=usage_park.FACT_USAGE_LIMIT,
            limit_window="five_hour",
            limit_provider="claude",
        )

    monkeypatch.setattr(journey.store, "write_health", capture)
    monkeypatch.setattr(draft_proof, "_atomic_write_text", fail_marker)
    loop.run_loop(
        journey.store,
        AGENT,
        drive,
        clock=journey.clock.now,
        now_iso=journey.clock.iso,
        sleep=journey.clock.sleep,
        max_polls=5,
        usage_limit_park=park == "usage",
        on_health_idle=health.idle,
        on_health_parked=health.parked,
        **_callback(health),
    )
    first = next(i for i, s in enumerate(snapshots) if WARNING in s["warnings"])
    assert len(snapshots[first:]) >= 4
    assert all(s["warnings"].count(WARNING) == 1 and s["warnings"].count(OTHER) == 1 for s in snapshots[first:])
    assert snapshots[-1]["reason_code"] == ("config_blocked" if park == "config" else "usage_limit_parked")
    health.idle(warnings=["another_warning"])
    current = json.loads(journey.store.health_path(AGENT).read_text(encoding="utf-8"))
    assert all(current["warnings"].count(w) == 1 for w in (WARNING, OTHER, "another_warning"))
    restarted = _health(journey)
    restarted.idle()
    current = json.loads(journey.store.health_path(AGENT).read_text(encoding="utf-8"))
    assert WARNING not in current["warnings"] and current["warnings"].count(OTHER) == 1


def test_warning_clears_after_later_turn_proves_draft(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.send("message", "tk-first")
    journey.send("message", "tk-second")
    health = _health(journey)
    original_write = draft_proof._atomic_write_text
    failed = []
    observed = []

    def fail_once(path, *args, **kwargs):
        if path.parent.name.endswith(".turns") and not failed:
            failed.append(True)
            raise OSError("marker unavailable")
        return original_write(path, *args, **kwargs)

    def drive(_record):
        data = json.loads(journey.store.health_path(AGENT).read_text(encoding="utf-8"))
        observed.append(data["warnings"])
        journey.write(f"answer {len(observed)}")
        return True

    monkeypatch.setattr(draft_proof, "_atomic_write_text", fail_once)
    loop.run_loop(
        journey.store,
        AGENT,
        drive,
        clock=journey.clock.now,
        now_iso=journey.clock.iso,
        sleep=journey.clock.sleep,
        max_polls=5,
        max_turns=2,
        usage_limit_park=False,
        on_health_idle=health.idle,
        **_callback(health),
    )
    assert WARNING in observed[0] and WARNING in observed[1]
    health.idle()
    data = json.loads(journey.store.health_path(AGENT).read_text(encoding="utf-8"))
    assert WARNING not in data["warnings"] and data["warnings"].count(OTHER) == 1


def test_unmovable_damaged_proof_warning_survives_a_later_park(tmp_path):
    journey = Journey(tmp_path)
    journey.send("message", "tk-damaged")
    journey.send("message", "tk-park")
    journey.proof.parent.mkdir(parents=True, exist_ok=True)
    journey.proof.mkdir()
    health = _health(journey)
    turns = []

    def drive(record):
        turns.append(True)
        health.turn_start(record)
        if len(turns) == 1:
            journey.write("answer")
            return True
        health.failure({}, loop.CLASS_CONFIG_BLOCKED)
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_CONFIG_BLOCKED, summary="test")

    loop.run_loop(
        journey.store,
        AGENT,
        drive,
        clock=journey.clock.now,
        now_iso=journey.clock.iso,
        sleep=journey.clock.sleep,
        max_polls=5,
        usage_limit_park=False,
        on_health_idle=health.idle,
        on_health_parked=health.parked,
        **_callback(health),
    )
    data = json.loads(journey.store.health_path(AGENT).read_text(encoding="utf-8"))
    assert len(turns) == 2 and data["reason_code"] == "config_blocked"
    assert data["warnings"].count(WARNING) == 1 and data["warnings"].count(OTHER) == 1


def test_failed_proof_write_warns_while_next_turn_is_parked(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    journey.send("message", "tk-damaged")
    journey.send("message", "tk-park")
    health = _health(journey)
    write = draft_proof._atomic_write_text
    turns = []

    def fail_proof(path, *args, **kwargs):
        if path == journey.proof:
            raise OSError("proof write failed")
        return write(path, *args, **kwargs)

    def drive(record):
        turns.append(True)
        health.turn_start(record)
        if len(turns) == 1:
            journey.write("answer")
            return True
        health.failure({}, loop.CLASS_CONFIG_BLOCKED)
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_CONFIG_BLOCKED, summary="test")

    monkeypatch.setattr(draft_proof, "_atomic_write_text", fail_proof)
    loop.run_loop(
        journey.store,
        AGENT,
        drive,
        clock=journey.clock.now,
        now_iso=journey.clock.iso,
        sleep=journey.clock.sleep,
        max_polls=5,
        usage_limit_park=False,
        on_health_idle=health.idle,
        on_health_parked=health.parked,
        **_callback(health),
    )
    data = json.loads(journey.store.health_path(AGENT).read_text(encoding="utf-8"))
    assert len(turns) == 2 and data["reason_code"] == "config_blocked"
    assert WARNING in data["warnings"]
