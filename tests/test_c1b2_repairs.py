"""Regression tests for checked relay turns, group questions and settled results."""

import json
from pathlib import Path

import pytest

from agenttalk import attention, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, prompt, recv_api, run, session
from golden_stop_retries_scenarios import claude_turn
from test_1193_relay_turns import Model, _cli, _gate, _run


@pytest.mark.parametrize("provider", ["codex", "claude"])
@pytest.mark.parametrize("saved_draft", [False, True])
@pytest.mark.parametrize("mistake", ["empty", "unknown"])
def test_failed_relay_in_checked_turn_does_not_stop_or_duplicate_answer(tmp_path, provider, saved_draft, mistake):
    store = Store(tmp_path)
    store.init(["worker", "liaison", "other"])
    store.set_operator_facing("liaison")
    question = store.send(
        sender="worker", recipient="liaison", kind="question", body="Choose", meta={"request_id": "question-1"}
    )
    commands = []

    def spawn(argv, stdin):
        text = stdin or argv[-1]
        block = text.split("== OWED ACTION TRANSPORT ==", 1)[1].split("```json", 1)[1].split("```", 1)[0]
        owed = json.loads(block)
        draft = Path(owed["draft_path"])
        if not commands:
            if saved_draft:
                draft.write_text("answer", encoding="utf-8")
            args = (
                ["relay", "operator-answer", "--from", "liaison", "--to-request", "question-1", "-m", ""]
                if mistake == "empty"
                else ["relay", "operator-command", "--from", "liaison", "--to", "nobody", "-m", "go"]
            )
        else:
            draft.write_text("answer", encoding="utf-8")
            args = list(owed["argv"][3:])
        code, output = _cli(tmp_path, args)
        if not commands:
            assert code == 2 and ("empty body" if mistake == "empty" else "nobody") in output
        commands.append((args, code))
        if provider == "claude":
            return claude_turn()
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
        return [json.dumps(e) for e in events]

    state = session.SessionState(cli=provider, claude_session_id="session")
    drive = run.make_drive(store, "liaison", provider, state, [provider], spawn=spawn, clock=lambda: 0.0, render=False)
    loop.run_loop(
        store,
        "liaison",
        drive,
        commit_gate=_gate(store, "liaison"),
        clock=lambda: 0.0,
        sleep=lambda _delay: None,
        max_polls=8,
    )
    assert commands[0][1] != 0
    answers = [
        m
        for m in store.valid_messages()
        if m.recipient == "worker"
        and m.sender == "liaison"
        and m.kind in ("message", "note", "task-response", "review-result", "proposal-response")
    ]
    assert len(answers) == 1 and answers[0].body == "answer"
    assert (answers[0].meta or {}).get("in_reply_to") == question.id


@pytest.mark.parametrize("audience", ["role", "group"])
def test_broadcast_named_like_contact_is_not_an_operator_question(tmp_path, audience):
    store = Store(tmp_path)
    store.init(["worker", "lead", "other"])
    store.set_operator_facing("lead")
    if audience == "role":
        store.set_role("lead", "lead")
        target = ["--to-role", "lead"]
    else:
        store.set_group("lead", ["lead", "other"])
        target = ["--to-group", "lead"]
    code, output = _cli(
        tmp_path,
        [
            "broadcast",
            "--from",
            "worker",
            *target,
            "--kind",
            "question",
            "--meta",
            "needs_operator=true",
            "-m",
            "Choose",
            "--quiet",
        ],
    )
    assert code == 0, output
    record = next(r for r in recv_api.records(store, "lead") if r["kind"] == "question")
    messages = store.valid_messages()
    rid = record["request_id"]
    group = threads.group_messages_by_request_id(messages)[rid]
    assert not threads.resolve_operator_answer_target(store, "lead", rid, messages=messages).ok
    assert not list(threads._open_operator_questions(group, "lead"))
    assert threads.operator_question_status(group, "lead", record["id"]) is None
    assert prompt.operator_question_state(store, "lead", record) is None
    for state in (None, "relay", "answered", "withdrawn"):
        text = prompt.assemble_turn_prompt(record, rules="", seat="lead", operator_question=state)
        assert "== HOW TO ANSWER THIS OPERATOR QUESTION ==" not in text
        assert "== THIS OPERATOR QUESTION IS ALREADY SETTLED ==" not in text
        assert "agenttalk reply --from lead" in text
    assert not [r for r in attention.operator_question_rows(store, messages, "lead", None) if r["request_id"] == rid]
    model = Model(store)
    _run(store, model, agent="lead")
    answers = [
        m
        for m in store.valid_messages()
        if m.sender == "lead" and m.recipient == "worker" and (m.meta or {}).get("request_id") == rid
    ]
    assert len(answers) == 1 and answers[0].body == "answer"


SETTLED = "agenttalk relay operator-answer: question q1 was already answered; nothing was sent."


@pytest.mark.parametrize(
    "command,output",
    [
        ("agenttalk relay operator-answer --to-id q1; agenttalk reply -m bad", SETTLED + "\n"),
        ("agenttalk relay operator-answer --to-id q1 && agenttalk send -m bad", SETTLED + "\n"),
        ("agenttalk relay operator-answer --to-id q1 | agenttalk reply -m bad", SETTLED + "\n"),
        ("agenttalk relay operator-answer --to-id q1", SETTLED + "\nsecond failure\n"),
        ("agenttalk relay operator-answer --to-id q1", SETTLED + "\n\n"),
    ],
)
def test_settled_relay_with_other_commands_or_output_is_a_failure(command, output):
    assert run.classify_bus_execution(command, output, 2)["kind"] != run.BUS_KIND_OK_OR_NO_SIGNAL


def test_multi_command_settled_result_fails_the_codex_turn(tmp_path):
    store = Store(tmp_path)
    store.init(["worker", "liaison"])
    command = "agenttalk relay operator-answer --to-id q1; agenttalk reply -m bad"
    events = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": command,
                "exit_code": 2,
                "status": "failed",
                "aggregated_output": SETTLED + "\n",
            },
        },
        {"type": "turn.completed"},
    ]
    drive = run.make_drive(
        store,
        "liaison",
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=lambda _argv, _stdin: [json.dumps(e) for e in events],
        clock=lambda: 0.0,
        render=False,
    )
    result = drive({"from": "worker", "kind": "question", "body": "hi"})
    assert not result.ok
