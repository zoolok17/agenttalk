import json

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop, run, session


@pytest.mark.parametrize("subcommand", ["operator-answer", "operator-command"])
@pytest.mark.parametrize("exit_code", [0, 2])
def test_relay_operator_send_is_counted(tmp_path, subcommand, exit_code):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    target = "--to-request esc-1" if subcommand == "operator-answer" else "--to alpha"
    command = f"python -m agenttalk relay {subcommand} {target}"
    event = {"type": "command_execution", "command": command, "exit_code": exit_code,
             "status": "completed", "aggregated_output": "not pending" if exit_code else "sent"}
    stream = [json.dumps({"type": "thread.started", "thread_id": "t"}),
              json.dumps({"type": "turn.started"}),
              json.dumps({"type": "item.completed", "item": event}),
              json.dumps({"type": "turn.completed"})]
    drive = run.make_drive(store, "beta", "codex", session.SessionState(cli="codex"),
                           ["codex"], spawn=lambda _a, _i: stream, clock=lambda: 0.0, render=False)
    result = drive({"from": "alpha", "kind": "message", "body": "x",
                    "correlation_id": None, "request_id": None, "broadcast_id": None})
    assert result.bus_action_attempted is True
    assert result.ok is (exit_code == 0)
    if exit_code:
        assert result.failure_class == loop.CLASS_AMBIGUOUS


@pytest.mark.parametrize("tail", ["waiting", "result", "operator-answer --help"])
def test_other_relay_actions_are_not_required_writes(tail):
    command = f"python -m agenttalk relay {tail}"
    assert run.classify_bus_execution(command, "Access is denied", 1)["kind"] == run.BUS_KIND_OK_OR_NO_SIGNAL


@pytest.mark.parametrize("command", [
    "agenttalk --root store relay operator-answer --to-request esc-1",
    "python -m agenttalk relay operator-answer --to-request esc-1",
    "pwsh -Command 'agenttalk relay operator-command --to beta'",
])
def test_operator_relay_denial_is_a_required_write_failure(command):
    assert run.classify_bus_execution(command, "Access is denied", 1)["kind"] == run.BUS_KIND_CONFIG_BLOCKED
