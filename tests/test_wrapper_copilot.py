"""The GitHub Copilot CLI adapter, replayed through the real drives without starting the CLI.

The files in fixtures/copilot are shortened and cleaned recordings (CLI 1.0.129). Every other event here is made up
in the recorded shape, because that case was not recorded; those tests say so.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import run, session
from agenttalk.wrapper.copilot_adapter import CopilotMapper
from agenttalk.wrapper.events import EventType

SAMPLES = Path(__file__).parent / "fixtures" / "copilot"
RECORD = {"id": "m1", "from": "alpha", "kind": "message", "body": "hi", "correlation_id": None,
          "request_id": None, "broadcast_id": None}  # fmt: skip
REPLY = "agenttalk reply --from beta --to-request q-1 -m done"
TURN = {"type": "assistant.turn_start", "data": {"turnId": "0"}}
END = {"type": "result", "exitCode": 0}


class _Exited(list):
    """A finished child's output together with its exit code, as the real stream reports it."""

    def __init__(self, lines, returncode):
        super().__init__(lines)
        self.returncode = returncode


def _sample(name):
    return (SAMPLES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()


def _start(call_id, command=REPLY):
    return {"type": "tool.execution_start",
            "data": {"toolCallId": call_id, "toolName": "powershell", "arguments": {"command": command}}}  # fmt: skip


def _done(call_id, exit_code=0, text="sent"):
    return {"type": "tool.execution_complete",
            "data": {"toolCallId": call_id, "success": True, "result": {"content": text},
                     "shellExecution": {"exitCode": exit_code}}}  # fmt: skip


def _refused(call_id):
    text = "Permission denied because no interactive user response was available."
    return {"type": "tool.execution_complete",
            "data": {"toolCallId": call_id, "success": False, "result": {"content": text},
                     "error": {"message": text, "code": "denied"}}}  # fmt: skip


@pytest.fixture
def drive(tmp_path, monkeypatch):
    """Replay one stream per message through one make_drive. The launch arguments are not part of this adapter."""
    monkeypatch.setattr(session, "build_turn", lambda _state, prompt: session.TurnSpec([], stdin=prompt))
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    streams = []
    inner = run.make_drive(store, "beta", "copilot", session.SessionState(cli="copilot"), ["copilot"],
                           spawn=lambda _argv, _stdin: streams.pop(0), clock=lambda: 0.0, render=False)  # fmt: skip

    def replay(events, returncode=None):
        lines = [e if isinstance(e, str) else json.dumps(e) for e in events]
        streams.append(_Exited(lines, returncode))
        return inner(RECORD)

    return replay


def test_a_refused_edit_and_a_refused_command_do_not_fail_the_turn(drive):
    assert drive(_sample("q4-deny-write"), 0).ok


def test_a_failed_reply_that_another_line_repaired_still_fails_the_turn(drive):
    """Recorded: the first reply had no --from and ended with 2 (with success true), the corrected one worked."""
    result = drive(_sample("q1-builder"), 0)
    assert not result.ok and result.bus_action_attempted and result.bus_action_infra
    assert "exit_status=2" in result.summary and "reply --to-id" in result.summary


def test_a_killed_turn_is_not_finished_and_the_next_start_is_not_blamed_for_it(drive):
    killed = drive(_sample("r2-killed"))
    assert not killed.ok and "never completed" in killed.summary
    # The resumed session first reports the killed command as interrupted, under the same call ID.
    assert drive(_sample("r2-after-kill"), 0).ok


def test_without_a_login_the_exit_code_is_the_reason(drive):
    result = drive(_sample("r2-login-none"), 1)
    assert not result.ok and "exit code 1" in result.summary


def test_an_unknown_model_keeps_the_reason_the_cli_gave(drive):
    result = drive(_sample("q5-badmodel"), 1)
    assert not result.ok and 'Model "no-such-model" is not available' in result.summary


def test_made_up_a_refused_reply_fails_the_turn_without_parking_it(drive):
    result = drive([TURN, _start("c1"), _refused("c1"), END])
    assert not result.ok and result.bus_action_infra and result.failure_class == "ambiguous_or_unknown"
    assert "refused by the Copilot CLI" in result.summary


@pytest.mark.parametrize("first", [_refused("c1"), _done("c1", 2, "agenttalk: busy")], ids=["refused", "exit-2"])
def test_made_up_the_same_reply_run_again_settles_its_failure(drive, first):
    assert drive([TURN, _start("c1"), first, _start("c2"), _done("c2"), END]).ok


def test_made_up_a_finished_model_turn_without_a_result_is_not_a_finished_run(drive):
    result = drive([TURN, {"type": "assistant.turn_end", "data": {"turnId": "0"}}])
    assert not result.ok and "never completed" in result.summary


def test_made_up_a_result_without_an_exit_code_is_a_failure(drive):
    assert not drive([TURN, {"type": "result"}]).ok


def test_made_up_a_reply_left_open_by_a_killed_start_is_not_a_failure_of_the_next(drive):
    """The recorded kill hit a `wait`, whose failure never counts; for a reply it would."""
    assert not drive([TURN, _start("c1")]).ok
    assert drive([_refused("c1"), TURN, END]).ok


def test_made_up_a_cadence_turn_also_forgets_the_calls_of_the_start_before(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "build_turn", lambda _state, prompt: session.TurnSpec([], stdin=prompt))
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    streams = [[TURN, _start("c1")], [TURN, _refused("c1"), END]]
    seen = []
    monkeypatch.setattr(run, "classify_bus_execution", lambda *args: seen.append(args) or {"kind": "none"})
    drive = run.make_cadence_drive(
        store, "beta", "copilot", session.SessionState(cli="copilot"), ["copilot"],
        spawn=lambda _argv, _stdin: [json.dumps(e) for e in streams.pop(0)], clock=lambda: 0.0, render=False,
    )  # fmt: skip
    assert drive({}, []) is False
    assert drive({}, []) is True
    assert seen == []


def test_tools_text_and_reasoning_become_events():
    mapper = CopilotMapper()
    events = [ev for line in _sample("q1-builder") for ev in mapper(json.loads(line))]
    started = [ev.tool for ev in events if ev.type == EventType.TOOL_STARTED]
    finished = [(ev.tool, ev.exit_code) for ev in events if ev.type == EventType.TOOL_FINISHED]
    assert started == [tool for tool, _ in finished]
    assert finished[1:4] == [("agenttalk recv --help", 0), ("agenttalk recv --for copilot-dev", 0),
                             ("apply_patch", None)]  # fmt: skip
    texts = [ev.text for ev in events if ev.type == EventType.MODEL_OUTPUT]
    assert len(texts) == 1 and texts[0].startswith("Created `add.py`")
    thinking = [ev for ev in events if ev.channel == "thinking"]
    assert thinking and all(ev.is_progress for ev in thinking)
    assert [ev.type for ev in events].count(EventType.TURN_FINISHED) == 1


@pytest.mark.parametrize(
    "event",
    [
        {"type": "assistant.idle", "data": {}},
        {"type": "some.future_event", "data": {"text": "x"}},
        {"type": "tool.execution_complete", "data": {"toolCallId": "never-started", "success": True}},
        {"type": "tool.execution_complete", "data": {"toolCallId": ["c1"]}},
        {"type": "tool.execution_start", "data": {"toolName": "powershell"}},
        {"type": "tool.shell_output", "data": None},
        {"type": ["result"]},
        ["result"],
        None,
    ],
)
def test_made_up_unknown_and_malformed_events_are_ignored(event):
    assert CopilotMapper()(event) == []


def test_made_up_two_open_calls_that_end_in_reverse_order_keep_their_own_results(drive):
    """Matched by order instead of by call ID, the other command's failure would land on the reply."""
    events = [_start("c1"), _start("c2", "git status"), _done("c2", 1, "not a repository"), _done("c1")]
    mapper = CopilotMapper()
    finished = [ev for e in events for ev in mapper(e) if ev.type == EventType.TOOL_FINISHED]
    assert [(ev.tool, ev.exit_code) for ev in finished] == [("git status", 1), (REPLY, 0)]
    assert drive([TURN, *events, END]).ok


def test_made_up_a_second_completion_of_one_call_is_ignored():
    mapper = CopilotMapper()
    mapper(_start("c1"))
    assert len(mapper(_done("c1"))) == 1 and mapper(_done("c1")) == []


def test_only_the_result_starts_the_exit_grace():
    ends = [json.loads(line)["type"] for line in _sample("q4-deny-write")
            if run._ends_invocation("copilot", json.loads(line))]  # fmt: skip
    assert ends == ["result"]


@pytest.mark.parametrize("words", ["Permission denied because no interactive user response was available.",
                                   "Permission to run this tool was denied due to the following rules: `shell`"])
def test_made_up_a_refusal_without_its_code_and_with_an_exit_code_is_still_a_refusal(drive, words):
    """The words are recorded; the missing code and the contradicting exit code are not."""
    refusal = {"type": "tool.execution_complete", "data": {"toolCallId": "c1", "success": False,
               "error": {"message": words}, "shellExecution": {"exitCode": 0}}}  # fmt: skip
    result = drive([TURN, _start("c1"), refusal, END])
    assert not result.ok and result.bus_action_infra and "refused by the Copilot CLI" in result.summary


@pytest.mark.parametrize("change", [{"error": {"code": "denied", "message": "no"}}, {"success": False}],
                         ids=["refused", "failed"])  # fmt: skip
def test_made_up_an_exit_code_of_zero_does_not_turn_a_failed_reply_into_a_success(drive, change):
    done = _done("c1")
    done["data"].update(change)
    assert not drive([TURN, _start("c1"), done, END]).ok


@pytest.mark.parametrize("late", [[TURN], [END], [{"type": "result", "exitCode": 1}], [_start("c2"), _done("c2")]],
                         ids=["turn", "result", "failed-result", "repeat"])  # fmt: skip
def test_made_up_events_after_the_final_result_fail_the_turn_once(drive, late):
    events = [TURN, _start("c1"), _done("c1"), END, *late, TURN]
    result = drive(events)
    assert not result.ok and "after its final result" in result.summary
    mapper = CopilotMapper()
    assert [len(mapper(e)) for e in events] == [1] * 5 + [0] * len(late)


def test_made_up_events_after_a_failed_result_keep_the_first_reason(drive):
    result = drive([TURN, {"type": "result", "exitCode": 7}, END])
    assert not result.ok and "exit code 7" in result.summary


@pytest.mark.parametrize("calls", [[_start("c1", "git status")],
                                   [_start("c1", "git status"), _start("c1", "git log"), _done("c1")]],
                         ids=["no-end", "one-end-for-two-starts"])  # fmt: skip
def test_made_up_a_result_with_a_tool_that_never_ended_is_a_failure(drive, calls):
    result = drive([TURN, *calls, END])
    assert not result.ok and "never reported its end" in result.summary


def test_made_up_the_text_of_a_helper_is_not_the_answer():
    """No recording has an "agentId"; its place beside "type" is from the CLI's documents."""
    said = [{"type": "assistant.message_delta", "data": {"deltaContent": "a"}},
            {"type": "assistant.message", "data": {"content": "a"}}]  # fmt: skip
    mapper = CopilotMapper()
    assert [ev.channel for e in said for ev in mapper(e)] == ["text", "text"]
    assert [ev.channel for e in said for ev in mapper({**e, "agentId": "helper-1"})] == ["thinking", "thinking"]


def test_streamed_text_and_shell_output_become_events_of_their_own():
    kinds = [(ev.type, ev.channel) for line in _sample("q1-builder") for ev in CopilotMapper()(json.loads(line))]
    assert (EventType.MODEL_OUTPUT_DELTA, "text") in kinds
    assert (EventType.TOOL_OUTPUT_DELTA, None) in kinds


ONE = ["--loop", "--one-shot", "--to-request", "q-1"]


@pytest.mark.parametrize(("mode", "tail"), [
    ([], []), (["--loop"], []), ([*ONE, "--model", "m"], []), ([*ONE, "--effort", "low"], []),
    ([*ONE, "--lane-id", "l"], []), (ONE, ["--allow-all"]), (ONE, ["--yolo"]), (ONE, ["--model", "--yolo"]),
    (ONE, ["--model"]), (ONE, ["--resume=x"]), (ONE, ["-p", "x"]),
    # These could copy the conversation to GitHub, or open it to somebody else.
    *((ONE, tail) for tail in (["--sync-session"], ["--sync-session=on"], ["--sync-session", "on"],
                               ["--sync-session=off"], ["--SYNC-SESSION=on"], ["--sync"], ["--share"], ["--share=x"],
                               ["--share-gist"], ["--remote"], ["--remote=on"], ["--connect=x"],
                               ["--model", "m", "--sync-session=on"], ["--model", "--sync-session=on"])),
])  # fmt: skip
def test_wrap_refuses_every_other_way_to_start_copilot(tmp_path, monkeypatch, capsys, mode, tail):
    Store(tmp_path).init(["alpha", "beta"])

    def _spawned(*_args, **_kwargs):
        raise AssertionError("a child process was started")

    monkeypatch.setattr(run, "_ProcStream", _spawned)
    monkeypatch.setattr(run.subprocess, "Popen", _spawned)
    try:
        code = cli.main(["--root", str(tmp_path), "wrap", "--for", "beta", "--cli", "copilot", *mode, "--", "copilot",
                         *tail])
    except SystemExit as stop:
        code = stop.code
    assert code == 2
    assert "GitHub Copilot CLI" in capsys.readouterr().err
