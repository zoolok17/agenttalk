"""Codex failures retain observed bus activity on both fresh and resumed turns."""

import json

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import run, session


def _command(output, code=2):
    return {
        "type": "item.completed",
        "item": {
            "type": "command_execution",
            "command": "agenttalk send --from beta --to alpha -m hello",
            "exit_code": code,
            "status": "completed" if code == 0 else "failed",
            "aggregated_output": output,
        },
    }


def _drive(tmp_path, events, *, resumed=True):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    state = session.SessionState(cli="codex", codex_thread_id="old" if resumed else None)
    head = [] if resumed else [{"type": "thread.started", "thread_id": "new"}]
    stream = [json.dumps(e) for e in [*head, {"type": "turn.started"}, *events, {"type": "turn.completed"}]]
    drive = run.make_drive(
        store, "beta", "codex", state, ["codex"], spawn=lambda _argv, _stdin: stream, clock=lambda: 0.0, render=False
    )
    record = {
        "id": "m1",
        "from": "alpha",
        "kind": "message",
        "body": "hi",
        "correlation_id": None,
        "request_id": None,
        "broadcast_id": None,
    }
    return drive, record


REFUSAL = "agenttalk: send agent 'nobody' is not in the project roster [alpha, beta]"


@pytest.mark.parametrize("resumed", [False, True], ids=["fresh", "resume"])
@pytest.mark.parametrize(
    ("output", "code", "infra", "rejected", "refusal"),
    [
        (REFUSAL, 2, True, False, {"command": "send", "kind": "unknown_recipient"}),
        ("agenttalk reply: --to-id x-1 not found: no validated message", 2, False, True, None),
        ("store busy", 1, True, False, None),
    ],
)
def test_failed_turn_keeps_bus_facts(tmp_path, resumed, output, code, infra, rejected, refusal):
    drive, record = _drive(tmp_path, [_command(output, code)], resumed=resumed)
    result = drive(record)
    assert not result.ok
    assert result.bus_action_attempted
    assert result.bus_action_infra is infra
    assert result.bus_action_rejected is rejected
    assert result.bus_refusal == refusal


def test_resume_config_blocked_keeps_bus_attempt_without_stale_refusal(tmp_path):
    drive, record = _drive(tmp_path, [_command(REFUSAL), _command("Access is denied", 1)])
    result = drive(record)
    assert result.failure_class == "config_blocked"
    assert result.bus_action_attempted and result.bus_action_infra
    assert result.bus_refusal is None


def test_later_bus_failure_replaces_refusal(tmp_path):
    drive, record = _drive(tmp_path, [_command(REFUSAL), _command("store busy", 1)])
    result = drive(record)
    assert not result.ok and result.bus_action_attempted and result.bus_action_infra
    assert result.bus_refusal is None


def test_rewritten_resume_reasons_keep_facts_without_stale_refusal(tmp_path):
    refusal = "agenttalk: send agent 'no session' is not in the project roster [alpha, beta]"
    drive, record = _drive(tmp_path, [_command(refusal)])
    first, second = drive(record), drive(record)
    assert "retrying resume" in first.summary
    assert "resume_unavailable" in second.summary
    for result in (first, second):
        assert result.bus_action_attempted and result.bus_action_infra
        assert result.bus_refusal is None


@pytest.mark.xfail(strict=True, reason="a successful retry does not clear the earlier failed send")
def test_successful_retry_in_same_turn_is_success(tmp_path):
    drive, record = _drive(tmp_path, [_command("store busy", 1), _command("sent", 0)])
    assert drive(record).ok
