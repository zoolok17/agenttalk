"""#1193 / #1202 fix round: which wrapped turns get the operator-relay block, and when a relay ends the turn.

The stand-in model reads the real turn text that wrap's drive builds, runs the command the text shows through the real
CLI in process, and hands the command's exit status and output back as a Codex command item. So each case goes through
the whole loop: the prompt, the command, the bus result check after the turn and the loop's decision to give the message
again or not.

The relay block (with its relay operator-answer command) is shown only to the operator's contact, and only while the
relay would accept that exact question. Every other turn keeps the ordinary reply instruction. A relay that finds the
question already answered or withdrawn sends nothing and ends the turn as finished, not failed.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shlex
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, prompt, recv_api, run, session
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot

BLOCK = "== HOW TO ANSWER THIS OPERATOR QUESTION =="
SETTLED = "== THIS OPERATOR QUESTION IS ALREADY SETTLED =="


def _cli(root: Path, args: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
        try:
            code = cli.main(["--root", str(root), *args])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, out.getvalue()


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.init(["worker", "liaison", "other"])
    store.set_operator_facing("liaison")
    return store


def _operator_question(store: Store, *, sender: str = "worker", rid: str = "esc-1", to: str = "liaison"):
    return store.send(
        sender=sender, recipient=to, kind="question", body="Choose", meta={"request_id": rid, "needs_operator": "true"}
    )


def _page_answer(store: Store, question) -> None:
    """The operator answers on the dashboard: the same final send the dashboard drain uses."""
    result = store.send_operator_answer_atomic(
        actor=question.recipient, request_id=question.meta["request_id"], body="from the page", question_id=question.id
    )
    assert result.ok, result


def _gate(store: Store, agent: str) -> DetectionCommitGate:
    store.write_waiting(
        agent, {"mode": "wrapper-loop", "wrapper_generation": "g", "wait_token": "g", "pid": os.getpid()}
    )
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {agent: {"grade": DETECTION_GRADE}}}, agent)
    return DetectionCommitGate(store, agent, policy, fence="g")


class Model:
    """A stand-in model that does what its turn text shows, through the real CLI."""

    def __init__(self, store: Store, *, during=None, relay_anyway=None):
        self.store = store
        self.during = during  # runs after the turn starts, before the model's command
        self.relay_anyway = relay_anyway  # a question the model relays an answer for whatever the turn says
        self.prompts: list[str] = []
        self.commands: list[tuple[list[str], int, str]] = []

    def _args(self, text: str) -> list[str] | None:
        if "== OWED ACTION TRANSPORT ==" in text:
            block = text.split("== OWED ACTION TRANSPORT ==", 1)[1].split("```json", 1)[1].split("```", 1)[0]
            owed = json.loads(block)
            Path(owed["draft_path"]).write_text("answer", encoding="utf-8")
            return list(owed["argv"][3:])
        if self.relay_anyway is not None:
            q = self.relay_anyway
            return [
                "relay",
                "operator-answer",
                "--from",
                q.recipient,
                "--to-request",
                q.meta["request_id"],
                "--to-id",
                q.id,
                "-m",
                "answer",
            ]
        shown = [line for line in text.splitlines() if line.startswith("  & ")]
        line = next((x for x in shown if "-m agenttalk relay operator-answer" in x), None) or next(
            (x for x in shown if "-m agenttalk reply" in x and "your answer here" in x), None
        )
        if line is None:
            return None
        args = shlex.split(line.split("-m agenttalk ", 1)[1])
        args[args.index("-m") + 1] = "answer"
        return args

    def spawn(self, argv, stdin):
        text = stdin or argv[-1]
        self.prompts.append(text)
        if self.during is not None:
            self.during()
        items = []
        args = self._args(text)
        if args is not None:
            code, output = _cli(self.store.root, args)
            self.commands.append((args, code, output))
            items.append(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "command": "agenttalk " + " ".join(args),
                        "exit_code": code,
                        "status": "failed" if code else "completed",
                        "aggregated_output": output,
                    },
                }
            )
        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "turn.started"},
            *items,
            {"type": "turn.completed"},
        ]
        return [json.dumps(e) for e in events]


def _run(store: Store, model: Model, *, agent: str = "liaison", checked: bool = False, polls: int = 8) -> None:
    drive = run.make_drive(
        store,
        agent,
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=model.spawn,
        clock=lambda: 0.0,
        render=False,
    )
    loop.run_loop(
        store,
        agent,
        drive,
        commit_gate=_gate(store, agent) if checked else None,
        clock=lambda: 0.0,
        sleep=lambda _delay: None,
        max_polls=polls,
    )


def _turns_for(model: Model, message) -> list[str]:
    """The turns about this message (a withdrawal reaches the contact too, as a message of its own)."""
    return [text for text in model.prompts if f'"id": "{message.id}"' in text]


def _sent_by(store: Store, agent: str) -> list:
    return [m for m in store.valid_messages() if m.sender == agent]


def _operator_answers(store: Store) -> list:
    return [m for m in store.valid_messages() if (m.meta or {}).get("operator_answer") == "true"]


# --- 1 + 3: who gets the block --------------------------------------------------------------------------------------


def test_the_contacts_open_operator_question_gets_the_relay_block_and_is_answered_once(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = _operator_question(store)
    model = Model(store)
    _run(store, model)
    assert len(model.prompts) == 1 and BLOCK in model.prompts[0]
    assert "operator channel" not in model.prompts[0]
    answers = _operator_answers(store)
    assert len(answers) == 1 and answers[0].meta["in_reply_to"] == question.id


def _group_question(store: Store):
    store.set_group("pair", ["liaison", "other"])
    code, output = _cli(
        store.root,
        [
            "broadcast",
            "--from",
            "worker",
            "--to-group",
            "pair",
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


def _later_under_ordinary(store: Store):
    store.send(sender="worker", recipient="liaison", kind="question", body="ordinary", meta={"request_id": "q-1"})
    _operator_question(store, rid="q-1")


def _second_agent(store: Store):
    _operator_question(store)
    _operator_question(store, sender="other")


SHAPES = {"group": _group_question, "later-under-ordinary": _later_under_ordinary}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_question_the_relay_refuses_keeps_the_ordinary_reply_and_is_handled_once(tmp_path: Path, shape) -> None:
    """Keep ordinary replies when a group or an ordinary opener cannot be relayed."""
    store = _store(tmp_path)
    SHAPES[shape](store)
    messages = len(recv_api.records(store, "liaison"))
    model = Model(store)
    _run(store, model)
    assert len(model.prompts) == messages  # every message once, none repeated
    assert all(code == 0 for _args, code, _output in model.commands)
    last = model.prompts[-1]
    assert BLOCK not in last and "relay operator-answer --from" not in last
    assert "Answer on THIS thread with ONE command." in last


def test_two_askers_get_relay_blocks_and_answers_in_their_wrapped_turns(tmp_path):
    store = _store(tmp_path)
    _second_agent(store)
    questions = [m for m in store.valid_messages() if m.kind == "question"]
    model = Model(store)
    _run(store, model)
    assert len(model.prompts) == 2
    assert all(BLOCK in text for text in model.prompts)
    assert [code for _, code, _ in model.commands] == [0, 0]
    assert {m.meta["in_reply_to"] for m in _operator_answers(store)} == {q.id for q in questions}


@pytest.mark.parametrize("first", ["worker", "other"])
@pytest.mark.parametrize("prior", ["none", "ordinary", "group"])
def test_each_asker_gets_a_relay_turn_even_with_other_questions(tmp_path, first, prior):
    store = _store(tmp_path)
    store.add_agent("third")
    if prior == "ordinary":
        store.send(sender="third", recipient="liaison", kind="question", body="ordinary",
                   meta={"request_id": "esc-1"})
    elif prior == "group":
        store.set_group("pair", ["liaison", "worker"])
        code, out = _cli(tmp_path, ["broadcast", "--from", "third", "--to-group", "pair", "--kind", "question",
                                    "--meta", "request_id=esc-1", "-m", "ordinary", "--quiet"])
        assert code == 0, out
    second = "other" if first == "worker" else "worker"
    questions = [_operator_question(store, sender=who) for who in (first, second)]
    for question in questions:
        record = next(r for r in recv_api.records(store, "liaison") if r["id"] == question.id)
        state = prompt.operator_question_state(store, "liaison", record)
        text = prompt.assemble_turn_prompt(record, rules="", seat="liaison", operator_question=state)
        assert BLOCK in text and f"--to-id {question.id}" in text
        args = shlex.split(next(line for line in text.splitlines() if "-m agenttalk relay operator-answer" in line)
                           .split("-m agenttalk ", 1)[1])
        code, out = _cli(tmp_path, args)
        assert code == 0, out
        assert _operator_answers(store)[-1].meta["in_reply_to"] == question.id


def test_an_operator_question_to_a_seat_that_is_not_the_contact_keeps_the_ordinary_reply(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = _operator_question(store, to="other")
    model = Model(store)
    _run(store, model, agent="other")
    assert len(model.prompts) == 1
    assert BLOCK not in model.prompts[0] and SETTLED not in model.prompts[0]
    assert f"agenttalk reply --from other --to-id {question.id} -m 'your answer here'" in model.prompts[0]


def test_the_turn_text_outside_the_relay_block_is_the_ordinary_one(tmp_path: Path) -> None:
    """A turn without the block tells the seat what the same message without the operator mark would tell it."""
    store = _store(tmp_path)
    _operator_question(store, to="other")
    record = recv_api.records(store, "other")[0]
    state = prompt.operator_question_state(store, "other", record)
    assert state is None
    plain = json.loads(json.dumps(record))
    del plain["meta"]["needs_operator"]

    def after_record(text: str) -> str:  # the record's own JSON differs by the mark; everything after it must not
        return text.split("== STRUCTURED RECORD (classify by kind + meta) ==", 1)[1].split("\n```\n", 1)[1]

    with_mark = prompt.assemble_turn_prompt(record, rules="", seat="other", operator_question=state)
    without = prompt.assemble_turn_prompt(plain, rules="", seat="other")
    assert after_record(with_mark) == after_record(without)


def test_the_default_rules_name_the_relay_command_among_the_allowed_sends() -> None:
    allowed = next(line for line in prompt._DEFAULT_RULES.splitlines() if line.startswith("You MAY SEND"))
    assert '`& "$env:AGENTTALK_PY" -m agenttalk relay operator-answer`' in allowed


# --- 2: an answer already given or withdrawn ends the turn ---------------------------------------------------------


def test_an_answer_given_on_the_page_before_the_turn_is_said_in_the_turn_and_ends_it(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = _operator_question(store)
    _page_answer(store, question)
    model = Model(store)
    _run(store, model)
    assert len(model.prompts) == 1
    assert SETTLED in model.prompts[0] and "already answered" in model.prompts[0]
    assert BLOCK not in model.prompts[0] and "relay operator-answer --from" not in model.prompts[0]
    assert model.commands == [] and len(_operator_answers(store)) == 1


def test_a_relay_for_an_answer_given_before_the_turn_ends_the_turn_as_finished(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = _operator_question(store)
    _page_answer(store, question)
    model = Model(store, relay_anyway=question)
    _run(store, model)
    assert len(model.prompts) == 1
    ((_args, code, output),) = model.commands
    assert code == 2 and output.startswith(
        f"agenttalk relay operator-answer: question {question.id} was already answered; nothing was sent."
    )
    assert len(_operator_answers(store)) == 1


def test_an_answer_given_on_the_page_during_the_turn_ends_the_turn_as_finished(tmp_path: Path) -> None:
    """On e02e511a the printed relay was told nothing was waiting, the turn failed and the message came again."""
    store = _store(tmp_path)
    question = _operator_question(store)
    model = Model(store, during=lambda: _operator_answers(store) or _page_answer(store, question))
    _run(store, model)
    assert len(model.prompts) == 1 and BLOCK in model.prompts[0]
    ((_args, code, output),) = model.commands
    assert code == 2 and "was already answered; nothing was sent." in output
    assert len(_operator_answers(store)) == 1


def _withdraw(store: Store) -> None:
    code, output = _cli(store.root, ["rescind", "--from", "worker", "--to-request", "esc-1", "--quiet"])
    assert code == 0, output


def test_a_withdrawn_question_is_said_in_the_turn_and_ends_it(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = _operator_question(store)
    _withdraw(store)
    model = Model(store)
    _run(store, model)
    turns = _turns_for(model, question)
    assert len(turns) == 1
    assert SETTLED in turns[0] and "withdrawn" in turns[0]
    assert all(code == 0 for _args, code, _output in model.commands)
    assert not any((m.meta or {}).get("operator_answer") for m in _sent_by(store, "liaison"))


def test_a_question_withdrawn_during_the_turn_ends_the_turn_as_finished(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = _operator_question(store)
    model = Model(store, during=lambda: any(m.kind == "rescind" for m in store.valid_messages()) or _withdraw(store))
    _run(store, model)
    turns = _turns_for(model, question)
    assert len(turns) == 1 and BLOCK in turns[0]
    args, code, output = model.commands[0]
    assert (
        "relay" in args
        and code == 2
        and output.startswith(
            f"agenttalk relay operator-answer: question {question.id} was withdrawn; nothing was sent."
        )
    )
    assert not any((m.meta or {}).get("operator_answer") for m in _sent_by(store, "liaison"))


@pytest.mark.parametrize("when", ["before", "during"])
def test_a_checked_contact_is_not_given_the_answered_question_again(tmp_path: Path, when: str) -> None:
    store = _store(tmp_path)
    question = _operator_question(store)
    if when == "before":
        _page_answer(store, question)
    model = Model(
        store, during=(lambda: _operator_answers(store) or _page_answer(store, question)) if when == "during" else None
    )
    _run(store, model, checked=True)
    assert len(model.prompts) == (0 if when == "before" else 1)
    assert all(BLOCK not in text for text in model.prompts)


def test_a_checked_contact_is_given_a_withdrawn_question_at_most_once(tmp_path: Path) -> None:
    store = _store(tmp_path)
    question = _operator_question(store)
    _withdraw(store)
    model = Model(store)
    _run(store, model, checked=True)
    assert len(_turns_for(model, question)) <= 1
    assert all(BLOCK not in text for text in model.prompts)
    assert not any((m.meta or {}).get("operator_answer") for m in _sent_by(store, "liaison"))


# --- the check after the turn, alone --------------------------------------------------------------------------------


@pytest.mark.parametrize("end", ["\n", "\r\n", ""])
@pytest.mark.parametrize("how", ["already answered", "withdrawn"])
def test_a_relay_that_found_the_question_settled_is_a_finished_command(how: str, end: str) -> None:
    output = f"agenttalk relay operator-answer: question 20261223-000000-000000-abcd was {how}; nothing was sent.{end}"
    command = "agenttalk relay operator-answer --from liaison --to-request esc-1 --to-id 20261223-000000-000000-abcd"
    result = run.classify_bus_execution(command, output, 2)
    assert result["kind"] == run.BUS_KIND_OK_OR_NO_SIGNAL and result["subtype"] == "operator_question_settled"


@pytest.mark.parametrize(
    ("command", "output", "code"),
    [
        pytest.param(
            "agenttalk relay operator-answer --to-request esc-1",
            "agenttalk relay operator-answer: escalation 'esc-1' is not pending ('answered') - nothing pending "
            "to answer.\n",
            2,
            id="request-only-not-pending",
        ),
        pytest.param(
            "agenttalk relay operator-answer --to-request esc-1",
            "warning\nagenttalk relay operator-answer: question 1 was already answered; nothing was sent.\n",
            2,
            id="not-at-the-start",
        ),
        pytest.param(
            "agenttalk relay operator-answer --to-request esc-1",
            "agenttalk relay operator-answer: question 1 was already answered; nothing was sent. EXTRA\n",
            2,
            id="more-on-the-same-line",
        ),
        pytest.param(
            "agenttalk relay operator-answer --to-request esc-1",
            "  agenttalk relay operator-answer: question 1 was withdrawn; nothing was sent.\n",
            2,
            id="leading-spaces",
        ),
        pytest.param(
            "agenttalk relay operator-answer --to-request esc-1",
            "\nagenttalk relay operator-answer: question 1 was withdrawn; nothing was sent.\n",
            2,
            id="leading-empty-line",
        ),
        pytest.param(
            "agenttalk relay operator-answer --to-request esc-1",
            "agenttalk relay operator-answer: question 1 was already answered; nothing was sent.\n",
            1,
            id="other-exit-status",
        ),
        pytest.param(
            "agenttalk reply --to-request esc-1",
            "agenttalk relay operator-answer: question 1 was already answered; nothing was sent.\n",
            2,
            id="another-command",
        ),
    ],
)
def test_other_failures_keep_failing_the_turn(command: str, output: str, code: int) -> None:
    assert run.classify_bus_execution(command, output, code)["kind"] == run.BUS_KIND_UNKNOWN_FAILURE
