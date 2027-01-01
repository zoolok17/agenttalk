"""A withdrawn head still gets a turn, without an answer instruction."""

import contextlib
import io
import json

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, prompt, recv_api, run, session
from agenttalk.wrapper.obligations import DetectionCommitGate


@pytest.fixture(autouse=True)
def no_process_queries(monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _: "dead")


def team(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker", "other"])
    store.set_role("lead", "lead")
    return store


def request(store, *, kind="task", recipient="worker", request_id="rq-one", meta=None):
    return store.send(
        sender="lead", recipient=recipient, kind=kind, body="work", meta={"request_id": request_id, **(meta or {})}
    )


def cancel(store, *, sender="lead", request_id="rq-one"):
    return store.send(
        sender=sender, recipient="worker", kind="rescind", body="withdrawn", meta={"request_id": request_id}
    )


def record(message):
    return recv_api.to_record(message, mode=recv_api.GLOBAL, cursor_before="", cursor_after=message.id)


def call(root, args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(["--root", str(root), *args])
        except SystemExit as error:
            code = int(error.code)
    return code, out.getvalue() + err.getvalue()


def drive(store, spawn):
    return run.make_drive(
        store,
        "worker",
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=spawn,
        clock=lambda: 0,
        render=False,
    )


def stream(*items):
    events = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "turn.started"},
        *items,
        {"type": "turn.completed"},
    ]
    return [json.dumps(item) for item in events]


def gate(store):
    return DetectionCommitGate.from_environment(store, "worker", fence="g1")


def test_withdrawn_question_oracle_conflict(tmp_path):
    store = team(tmp_path)
    head = request(store, kind="question")
    cancel(store)
    history = [head, *store.messages_for("worker", since_id=head.id)]
    assert threads.cancelled_request(history, "question", "lead", "worker", "rq-one") is not None
    seen = []
    assert drive(store, lambda argv, text: seen.append(text) or stream())(record(head)).ok
    assert "THIS REQUEST WAS WITHDRAWN" not in seen[0]
    code, output = call(tmp_path, ["reply", "--from", "worker", "--to-request", "rq-one", "-m", "done"])
    assert code == 0, output


@pytest.mark.parametrize("kind", ["task", "review-request", "proposal"])
@pytest.mark.parametrize("withdrawn", [False, True])
def test_notice_matches_real_reply_refusal(tmp_path, kind, withdrawn):
    store = team(tmp_path)
    head = request(store, kind=kind)
    if withdrawn:
        cancel(store)
    seen = []
    assert drive(store, lambda argv, text: seen.append(text) or stream())(record(head)).ok
    kinds = {
        "task": ("task-response", "done"),
        "review-request": ("review-result", "needs-info"),
        "proposal": ("proposal-response", "accepted"),
    }
    answer, status = kinds[kind]
    args = ["reply", "--from", "worker", "--to-request", "rq-one", "--kind", answer, "-m", "done"]
    if status:
        args += ["--meta", f"status={status}"]
    code, output = call(tmp_path, args)
    refused = code == 3 and "rescind" in output.lower()
    assert refused == withdrawn, (code, output)
    assert ("THIS REQUEST WAS WITHDRAWN" in seen[0]) == refused
    if refused:
        assert "withdrawn by lead" in seen[0] and "do not run a check" in seen[0]
        assert "== HOW TO REPLY" not in seen[0]


@pytest.mark.parametrize("case", ["none", "other-sender", "other-request", "broadcast", "other-seat", "unreadable"])
def test_no_withdrawal_part_on_uncertain_or_unrelated_history(tmp_path, monkeypatch, case):
    store = team(tmp_path)
    head = request(
        store,
        recipient="other" if case == "other-seat" else "worker",
        meta={"broadcast_id": "b1"} if case == "broadcast" else None,
    )
    if case == "other-sender":
        cancel(store, sender="other")
    elif case == "other-request":
        cancel(store, request_id="rq-other")
    elif case == "unreadable":
        cancel(store)
        monkeypatch.setattr(store, "messages_for", lambda *a, **k: (_ for _ in ()).throw(OSError("unreadable")))
    seen = []
    outcome = drive(store, lambda argv, text: seen.append(text) or stream())(record(head))
    assert outcome.ok and "THIS REQUEST WAS WITHDRAWN" not in seen[0]


@pytest.mark.parametrize("gated", [False, True])
def test_withdrawn_turn_commits_without_retry_or_notice(tmp_path, gated):
    store = team(tmp_path)
    head = request(store)
    cancel(store)
    calls = []

    def spawn(argv, text):
        calls.append(text)
        return stream()

    real = drive(store, spawn)
    outcomes = []

    def track(record):
        result = real(record)
        outcomes.append(result)
        return result

    turns = loop.run_loop(
        store,
        "worker",
        track,
        commit_gate=gate(store) if gated else None,
        clock=lambda: 0,
        sleep=lambda _: None,
        max_turns=1,
        max_polls=2,
        k_poison=0,
        k_escalate=0,
    )
    assert len(calls) == 1, f"turns={turns}, outcomes={outcomes}"
    assert outcomes[0].ok, outcomes[0]
    assert turns == 1 and store.cursor("worker") == head.id
    assert "THIS REQUEST WAS WITHDRAWN" in calls[0]
    assert store.attempt_record("worker", head.id) is None
    assert not store.messages_for("lead")


def test_checked_question_keeps_owed_instructions_first(tmp_path):
    head = record(request(team(tmp_path), kind="question"))
    head["owed_action"] = {"draft_path": "answer.md"}
    text = prompt.assemble_turn_prompt(head, seat="worker", withdrawn_by="lead")
    assert "== OWED ACTION TRANSPORT ==" in text
    assert "THIS REQUEST WAS WITHDRAWN" not in text
