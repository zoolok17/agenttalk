"""The Windows one-call rule must not change other command forms."""

import shlex

import pytest

from agenttalk.wrapper import claude_adapter, run
from test_1288_windows_refusal import ANSWERED, CALL, UNKNOWN_RECIPIENT, _recorded_form


UNKNOWN = UNKNOWN_RECIPIENT[3]
DISK_FULL = "agenttalk: [Errno 28] No space left on device\n"
SEND = CALL + "send --from worker --to nobody -m x"
RELAY = "agenttalk relay operator-answer --from liaison --to-request esc-2 -m x"


def classify(command, output, exit_code, raw=None):
    return run.classify_bus_execution(command, output, exit_code, raw)


@pytest.mark.parametrize("exit_code", [1, 2])
def test_two_windows_sends_do_not_create_a_known_refusal(exit_code):
    command = _recorded_form(SEND + "; " + CALL + "send --from worker --to liaison -m y")
    result = classify(command, UNKNOWN + DISK_FULL, exit_code)
    assert result.get("refusal") is None


@pytest.mark.parametrize("exit_code,settled", [(1, False), (2, True)])
def test_unix_powershell_relay_keeps_the_base_result(exit_code, settled):
    command = "/usr/bin/pwsh -Command " + shlex.quote(RELAY)
    result = classify(command, ANSWERED[3], exit_code)
    assert (result["subtype"] == "operator_question_settled") is settled


@pytest.mark.parametrize(
    "command",
    [
        "agenttalk send --from worker --to nobody -m x",
        "/usr/bin/pwsh -Command 'agenttalk send --from worker --to nobody -m x'",
        ["agenttalk", "send", "--from", "worker", "--to", "nobody", "-m", "x"],
    ],
)
def test_non_windows_forms_have_unknown_one_call_answer(command):
    assert run._is_one_agenttalk_call(command) is None


def test_direct_refusal_and_relay_keep_base_results():
    assert classify("agenttalk send --to nobody -m x", UNKNOWN, 1).get("refusal") is None
    assert classify("agenttalk send --to nobody -m x", UNKNOWN, 2)["refusal"]["kind"] == "unknown_recipient"
    assert classify(RELAY, ANSWERED[3], 2)["subtype"] == "operator_question_settled"


def test_claude_tool_result_keeps_base_result():
    raw = {"type": "user", "message": {"content": [{"type": "tool_result", "content": UNKNOWN, "is_error": True}]}}
    [event] = claude_adapter.map_event(raw)
    assert classify(event.tool, event.text, event.exit_code, event.raw)["subtype"] == "out_of_scope"
    # Even if another caller supplies a Windows-looking command with a Claude event, it is not a Codex event.
    assert classify(_recorded_form(SEND), UNKNOWN, 1, event.raw).get("refusal") is None
    assert classify(_recorded_form(RELAY), ANSWERED[3], 1, event.raw)["subtype"] != "operator_question_settled"


def test_windows_helper_is_yes_or_no_only_for_recorded_form():
    assert run._is_one_agenttalk_call(_recorded_form(SEND)) is True
    assert run._is_one_agenttalk_call(_recorded_form(SEND + "; " + SEND)) is False
