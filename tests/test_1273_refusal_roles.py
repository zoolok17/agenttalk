import json
from pathlib import Path

import pytest

from agenttalk.wrapper import obligations, run
from agenttalk.wrapper import loop, session
from agenttalk.store import Store
from test_1193_relay_turns import _cli, _gate

CAPTURED = json.loads((Path(__file__).parent / "fixtures/1273/refusals.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "case,kind",
    [
        ("sender", "unknown_sender"),
        ("peer", "unknown_receiver"),
        ("escalation", "unknown_escalation_target"),
        ("multi", "relay_several_askers"),
        ("single", "relay_operator_question_unnamed"),
    ],
)
def test_real_refusal_is_classified_and_has_safe_explanation(case, kind):
    captured = CAPTURED[case]
    command = "agenttalk " + " ".join(captured["args"])
    bus = run.classify_bus_execution(command, captured["stderr"], captured["exit"])
    facts = bus["refusal"]
    assert facts == {
        "command": "relay operator-answer" if case in ("multi", "single") else captured["args"][0],
        "kind": kind,
    }
    assert obligations._refused_write_facts(facts) == facts
    reason = obligations.REFUSED_WRITE_REASONS[kind]
    assert "ghost" not in reason and "multi" not in reason and "single" not in reason
    if case in ("sender", "peer", "escalation"):
        assert {"sender": "sender", "peer": "receiver", "escalation": "escalation target"}[case] in reason
    if case in ("multi", "single"):
        assert "relay operator-answer --to-request with the same number and --to-id with the question id" in reason


def test_legacy_unknown_recipient_is_role_neutral():
    facts = {"command": "send", "kind": "unknown_recipient"}
    assert obligations._refused_write_facts(facts) == facts
    assert obligations.REFUSED_WRITE_REASONS[facts["kind"]] == "that agent is not in the project roster"


def test_unknown_role_stays_unrecognized():
    text = CAPTURED["sender"]["stderr"].replace("self agent", "observer agent")
    assert run._cli_refusal("send", True, text) is None


@pytest.mark.parametrize("case", ["multi", "single"])
def test_relay_refusal_text_does_not_prove_another_command_was_refused(case):
    assert run._cli_refusal("send", True, CAPTURED[case]["stderr"]) is None


@pytest.mark.parametrize("case", ["sender", "peer", "escalation", "multi", "single"])
def test_refusal_requires_one_failed_command_with_exit_two(case):
    captured = CAPTURED[case]
    command = "agenttalk " + " ".join(captured["args"])
    for candidate, code in [(command, 0), (command, 1), (command + "; agenttalk send -m x", 2)]:
        bus = run.classify_bus_execution(candidate, captured["stderr"], code)
        assert bus.get("refusal") is None


def test_checked_turn_explains_real_ambiguous_relay(tmp_path):
    store = Store(tmp_path)
    store.init(["worker", "liaison", "other"])
    store.set_operator_facing("liaison")
    store.send(sender="worker", recipient="liaison", kind="question", body="Choose", meta={"request_id": "inbound"})
    for sender in ("worker", "other"):
        store.send(
            sender=sender,
            recipient="liaison",
            kind="question",
            body="Decision",
            meta={"request_id": "ambiguous", "needs_operator": "true"},
        )
    seen = []

    def spawn(argv, stdin):
        text = stdin or argv[-1]
        block = text.split("== OWED ACTION TRANSPORT ==", 1)[1].split("```json", 1)[1].split("```", 1)[0]
        owed = json.loads(block)
        seen.append(owed)
        if len(seen) == 1:
            args = ["relay", "operator-answer", "--from", "liaison", "--to-request", "ambiguous", "-m", "answer"]
        else:
            Path(owed["draft_path"]).write_text("answer", encoding="utf-8")
            args = list(owed["argv"][3:])
        code, output = _cli(tmp_path, args)
        if len(seen) == 1:
            assert code == 2 and "agents asked the operator" in output
        events = [
            {"type": "thread.started", "thread_id": "thread"},
            {"type": "turn.started"},
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "agenttalk " + " ".join(args),
                    "exit_code": code,
                    "status": "completed" if code == 0 else "failed",
                    "aggregated_output": output,
                },
            },
            {"type": "turn.completed"},
        ]
        return [json.dumps(event) for event in events]

    state = session.SessionState(cli="codex", claude_session_id="session")
    drive = run.make_drive(store, "liaison", "codex", state, ["codex"], spawn=spawn, clock=lambda: 0.0, render=False)
    loop.run_loop(
        store,
        "liaison",
        drive,
        commit_gate=_gate(store, "liaison"),
        clock=lambda: 0.0,
        sleep=lambda _: None,
        max_polls=2,
        only_request_id="inbound",
    )
    assert len(seen) >= 2
    assert seen[1]["previous_attempt_refused"]["kind"] == "relay_several_askers"


def test_reply_refused_for_an_unreadable_read_position_is_named(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq"})
    (store.state_dir / "beta.cursor").write_bytes(b"\xff")
    args = ["reply", "--from", "beta", "--to-request", "rq", "-m", "yes"]
    code, output = _cli(tmp_path, args)
    facts = run.classify_bus_execution("agenttalk " + " ".join(args), output, code)["refusal"]
    assert facts == {"command": "reply", "kind": "unreadable_position"}
    assert obligations._refused_write_facts(facts) == facts
    assert "sending again does not help" in obligations.REFUSED_WRITE_REASONS[facts["kind"]]
