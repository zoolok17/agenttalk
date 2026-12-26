"""#1256 reply anchor, whole loop: a seat that owes two operator questions under one request number.

The seat here is NOT the operator's contact, so its turns keep the ordinary reply instruction. The stand-in model reads
the real turn text that wrap's drive builds, runs the command it shows (or the wrapper's fixed argv for a checked seat)
through the real CLI in process, and hands the exit status and output back as a Codex command item.

A reply by request number would be refused while two questions are open, and would be linked to the wrong question
when the first one was already answered, so the turn names this message's own id. A plain reply sent anyway is a
known refusal with a fixed reason: a checked seat gets its second turn, not a stop.
"""

from __future__ import annotations

import ast
import contextlib
import inspect
import io
import json
import os
import shlex
from pathlib import Path

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, run, session
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot

RID = "esc-1256"
ANSWERS = {"Which colour?": "blue", "Delete the folder?": "yes"}
CHECKED = [pytest.param(False, id="unchecked"), pytest.param(True, id="checked")]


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
    store.init(["worker", "liaison", "lead"])
    store.set_operator_facing("lead")  # the seat answering is not the operator's contact
    return store


def _ask(store: Store, body: str):
    return store.send(
        sender="worker",
        recipient="liaison",
        kind="question",
        body=body,
        meta={"request_id": RID, "needs_operator": "true"},
    )


def _gate(store: Store) -> DetectionCommitGate:
    store.write_waiting(
        "liaison", {"mode": "wrapper-loop", "wrapper_generation": "g", "wait_token": "g", "pid": os.getpid()}
    )
    policy = PolicySnapshot.from_mapping(
        {"schema_version": 1, "agents": {"liaison": {"grade": DETECTION_GRADE}}}, "liaison"
    )
    return DetectionCommitGate(store, "liaison", policy, fence="g")


class Model:
    """Does what the turn shows, through the real CLI; the first `plain` turns send a plain reply anyway."""

    def __init__(self, store: Store, *, plain: int = 0):
        self.store, self.plain = store, plain
        self.prompts: list[str] = []
        self.commands: list[tuple[list[str], int, str]] = []

    def _args(self, text: str) -> list[str] | None:
        answer = next(a for q, a in ANSWERS.items() if json.dumps(q) in text)
        draft = self.store.root / f"answer-{len(self.prompts)}.txt"
        draft.write_text(answer, encoding="utf-8")
        if len(self.prompts) <= self.plain:
            return ["reply", "--from", "liaison", "--to-request", RID, "--file", str(draft)]
        if "== OWED ACTION TRANSPORT ==" in text:
            owed = json.loads(text.split("== OWED ACTION TRANSPORT ==", 1)[1].split("```json", 1)[1].split("```")[0])
            Path(owed["draft_path"]).write_text(answer, encoding="utf-8")
            return list(owed["argv"][3:])
        line = next(
            x
            for x in text.splitlines()
            if x.startswith("  & ") and "-m agenttalk reply" in x and "your answer here" in x
        )
        args = shlex.split(line.split("-m agenttalk ", 1)[1])
        args[args.index("-m") + 1] = answer
        return args

    def spawn(self, argv, stdin):
        text = stdin or argv[-1]
        self.prompts.append(text)
        args = self._args(text)
        code, output = _cli(self.store.root, args)
        self.commands.append((args, code, output))
        item = {
            "type": "command_execution",
            "command": "agenttalk " + " ".join(args),
            "exit_code": code,
            "status": "failed" if code else "completed",
            "aggregated_output": output,
        }
        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": item},
            {"type": "turn.completed"},
        ]
        return [json.dumps(e) for e in events]


def _run(store: Store, model: Model, *, checked: bool) -> None:
    drive = run.make_drive(
        store,
        "liaison",
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=model.spawn,
        clock=lambda: 0.0,
        render=False,
    )
    loop.run_loop(
        store,
        "liaison",
        drive,
        commit_gate=_gate(store) if checked else None,
        clock=lambda: 0.0,
        sleep=lambda _delay: None,
        max_polls=8,
    )


def _open(store: Store) -> list[str]:
    group = [m for m in store.valid_messages() if (m.meta or {}).get("request_id") == RID]
    return [q.id for q in threads._open_operator_questions(group, "liaison")]


def _answers(store: Store) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for m in store.valid_messages():
        if m.sender == "liaison" and (m.meta or {}).get("in_reply_to"):
            out.setdefault(m.meta["in_reply_to"], []).append(m.body)
    return out


def _shown(text: str) -> str:
    """The reply command the turn shows: the ordinary instruction, or a checked seat's fixed argv."""
    if "== OWED ACTION TRANSPORT ==" in text:
        owed = json.loads(text.split("== OWED ACTION TRANSPORT ==", 1)[1].split("```json", 1)[1].split("```")[0])
        return " ".join(owed["argv"][3:])
    return next(x for x in text.splitlines() if x.startswith("  & ") and "your answer here" in x)


@pytest.mark.parametrize("checked", CHECKED)
def test_the_turn_names_its_question_and_answering_q2_leaves_q1_for_blue(tmp_path: Path, checked: bool) -> None:
    store = _store(tmp_path)
    q1 = _ask(store, "Which colour?")
    q2 = _ask(store, "Delete the folder?")
    store.set_cursor("liaison", q1.id)  # the seat saw Q1 earlier and waits for the operator's answer to it
    model = Model(store)

    _run(store, model, checked=checked)

    assert len(model.prompts) == 1  # one turn, no repeat
    assert f"--to-id {q2.id}" in _shown(model.prompts[0]) and "--to-request" not in _shown(model.prompts[0])
    assert [code for _args, code, _out in model.commands] == [0]
    assert _answers(store) == {q2.id: ["yes"]}
    assert _open(store) == [q1.id]  # Q1 is still on the list
    code, out = _cli(
        tmp_path, ["relay", "operator-answer", "--from", "liaison", "--to-request", RID, "--to-id", q1.id, "-m", "blue"]
    )
    assert code == 0, out
    assert _answers(store)[q1.id] == ["blue"] and _open(store) == []


@pytest.mark.parametrize("checked", CHECKED)
def test_each_turn_answers_its_own_question_when_both_arrive(tmp_path: Path, checked: bool) -> None:
    store = _store(tmp_path)
    q1 = _ask(store, "Which colour?")
    q2 = _ask(store, "Delete the folder?")
    model = Model(store)

    _run(store, model, checked=checked)

    assert len(model.prompts) == 2  # one turn per question, no repeat
    assert f"--to-id {q1.id}" in _shown(model.prompts[0])
    assert f"--to-id {q2.id}" in _shown(model.prompts[1])  # Q1 is answered by now; a plain reply would land on it
    assert [code for _args, code, _out in model.commands] == [0, 0]
    assert _answers(store) == {q1.id: ["blue"], q2.id: ["yes"]}
    assert _open(store) == []


def test_one_question_uses_its_message_id(tmp_path: Path) -> None:
    store = _store(tmp_path)
    q1 = _ask(store, "Which colour?")
    model = Model(store)

    _run(store, model, checked=False)

    assert f"--to-id {q1.id}" in _shown(model.prompts[0])
    assert _answers(store) == {q1.id: ["blue"]} and _open(store) == []


@pytest.mark.parametrize("checked", CHECKED)
def test_a_plain_reply_sent_anyway_is_a_known_refusal_and_the_seat_is_not_stopped(
    tmp_path: Path, checked: bool
) -> None:
    store = _store(tmp_path)
    q1 = _ask(store, "Which colour?")
    q2 = _ask(store, "Delete the folder?")
    store.set_cursor("liaison", q1.id)
    model = Model(store, plain=1)

    _run(store, model, checked=checked)

    args, code, out = model.commands[0]
    assert code == 2 and f"--to-id {q1.id}" in out and f"--to-id {q2.id}" in out
    bus = run.classify_bus_execution("agenttalk " + " ".join(args), out, code)
    assert bus["refusal"] == {"command": "reply", "kind": "operator_question_unnamed"}
    assert len(model.prompts) == 2  # the second turn came; the wrapper did not stop
    if checked:
        told = json.loads(
            model.prompts[1].split("== OWED ACTION TRANSPORT ==", 1)[1].split("```json", 1)[1].split("```")[0]
        )["previous_attempt_refused"]
        assert told == {
            "command": "reply",
            "kind": "operator_question_unnamed",
            "reason": obligations.REFUSED_WRITE_REASONS["operator_question_unnamed"],
        }
        assert "--to-id" in told["reason"]
    assert _answers(store) == {q2.id: ["yes"]}
    assert _open(store) == [q1.id]


class SendsOnce(Model):
    """The first turn sends `extra` with a reply by request number; later turns do what the turn shows."""

    def __init__(self, store: Store, *extra: str):
        super().__init__(store, plain=1)
        self.extra = list(extra)

    def _args(self, text: str) -> list[str] | None:
        args = super()._args(text)
        return args + self.extra if len(self.prompts) == 1 else args


def _two_waiting(store: Store) -> None:
    for sender, body in (("worker", "Which colour?"), ("lead", "Delete the folder?")):
        store.send(sender=sender, recipient="liaison", kind="question", body=body, meta={"request_id": RID})


def _two_operator_askers(store: Store) -> None:
    for sender, body in (("worker", "Which colour?"), ("lead", "Delete the folder?")):
        store.send(sender=sender, recipient="liaison", kind="question", body=body,
                   meta={"request_id": RID, "needs_operator": "true"})


def _one_question(store: Store) -> None:
    store.send(sender="worker", recipient="liaison", kind="question", body="Which colour?", meta={"request_id": RID})


@pytest.mark.parametrize("ask,extra,kind", [
    pytest.param(_two_waiting, (), "several_waiting", id="several-waiting"),
    pytest.param(_two_operator_askers, (), "several_askers", id="several-askers"),
    pytest.param(_one_question, ("--kind", "task-response", "--meta", "status=done"), "no_typed_work", id="no-work"),
])
def test_a_checked_seat_is_not_stopped_by_a_refused_reply_by_number(tmp_path: Path, ask, extra, kind) -> None:
    store = _store(tmp_path)
    ask(store)
    asked = len(store.valid_messages())
    model = SendsOnce(store, *extra)

    _run(store, model, checked=True)

    args, code, out = model.commands[0]
    assert code == 2 and "--to-request" in args, out
    assert run.classify_bus_execution("agenttalk " + " ".join(args), out, code)["refusal"]["kind"] == kind
    assert [c for _args, c, _out in model.commands[1:]] == [0] * asked  # every question was answered after all
    assert len(_answers(store)) == asked


def test_the_wrapper_knows_every_refusal_of_a_reply_by_number() -> None:
    """A new `--to-request` refusal without a `_CLI_REFUSALS` entry would stop a checked seat."""

    def text(node: ast.expr) -> str:
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.JoinedStr):  # a choice of words reads as its first choice (#1319)
            return "".join(text(part) if isinstance(part, ast.Constant) else text(part.value.body)
                           if isinstance(part.value, ast.IfExp) else "2" for part in node.values)
        if isinstance(node, ast.BinOp):
            return text(node.left) + text(node.right)
        return "2"

    function = ast.parse(inspect.getsource(cli._resolve_reply_anchor))
    reasons = [text(node.value.elts[1]) for node in ast.walk(function)
               if isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple)]
    shared = ast.parse(inspect.getsource(cli._unnamed_question))  # reply's check, shared with the relay (#1319)
    reasons += [text(node.value) for node in ast.walk(shared)
                if isinstance(node, ast.Return) and not isinstance(node.value, ast.Constant)]
    refusals = [r for r in reasons if r.startswith("--to-request")]
    assert len(refusals) >= 5  # the walk still finds them
    unknown = [r for r in refusals
               if not any(known.match(f"agenttalk reply: {r}") for _kind, known in run._CLI_REFUSALS)]
    assert not unknown
