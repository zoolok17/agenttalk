"""A question sent back hands the move to the asker, between two agents (#1165)."""

from __future__ import annotations

import json
import os
import shlex
import sys

import pytest
from test_owed_action_detection import _record

from agenttalk import cli, threads, web
from agenttalk.store import Store
from agenttalk.wrapper import loop, run as wrapper_run, session
from agenttalk.wrapper.obligations import DetectionCommitGate

RID = "R"


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    store.set_role("carol", "lead")
    return store


def run(bus, *argv):
    return cli.main(["--root", str(bus.root), *argv])


def ask(bus, sender="carol", recipient="bob"):
    return bus.send(sender=sender, recipient=recipient, kind="question", body="work", meta={"request_id": RID}).id


def reply(bus, who, to, kind="message"):
    assert run(bus, "reply", "--from", who, "--to-id", to, "--kind", kind, "-m", f"{kind} of {who}", "--quiet") == 0
    return bus.valid_messages()[-1].id


def read(bus):
    for who in ("alice", "bob", "carol"):
        bus.set_cursor(who, bus.valid_messages()[-1].id)


def state(bus, who, peer):
    rows = threads.derive_threads(bus.valid_messages(), agent=who, cursor=bus.cursor(who))
    return next((row.state for row in rows if row.peer == peer), None)


def hint(bus, capsys, who, peer) -> str:
    capsys.readouterr()
    assert run(bus, "sync", "--for", who, "--json") == 0
    rows = json.loads(capsys.readouterr().out)["threads"]
    return next(row["hint"] for row in rows if row["peer"] == peer).split("   #")[0].strip()


def follow(bus, command, who):
    """Run a printed reply command as ``who``; return what the sent message answers."""
    assert f" --from {who} " in command  # the printed command says who answers (#1363)
    words = shlex.split(command.replace(" --file <answer-file>", ""))[1:]
    assert run(bus, *words, "-m", "the red one", "--quiet") == 0
    return bus.valid_messages()[-1].meta["in_reply_to"]


def dashboard(bus):
    rows = web._derive_root_thread_sets(bus, bus.valid_messages(), ["alice", "bob", "carol"], None)
    return [(row["peer"], row["state"], row.get("next_owner")) for row in [*rows.active, *rows.terminal]]


def test_each_step_names_one_agent_to_move(bus, capsys):
    question = ask(bus)
    back = reply(bus, "bob", question, "question")
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("reply-waiting", "open-outbound")
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("owed-inbound", "open-outbound")
    assert dashboard(bus) == [("bob", "owed-inbound", "carol")]
    assert hint(bus, capsys, "bob", "carol") == f"agenttalk wait --to-request {RID}"
    command = hint(bus, capsys, "carol", "bob")
    assert command == f"agenttalk reply --to-id {back} --from carol --file <answer-file>"
    assert follow(bus, command, "carol") == back
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("open-outbound", "owed-inbound")
    assert follow(bus, hint(bus, capsys, "bob", "carol"), "bob") == bus.valid_messages()[-2].id
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("closed", "closed")


@pytest.mark.parametrize("when", ["before the asker replies", "after the asker replies"])
def test_the_real_answer_finishes_the_request(bus, when):
    question = ask(bus)
    back = reply(bus, "bob", question, "question")
    if when.startswith("after"):
        reply(bus, "carol", back)
    reply(bus, "bob", question)
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("closed", "closed")


def test_a_plain_message_from_the_asked_agent_still_answers(bus):
    reply(bus, "bob", ask(bus))
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("closed", "closed")


@pytest.mark.parametrize("answered_between", [False, True], ids=["twice at once", "once, answered, again"])
def test_asking_back_twice(bus, capsys, answered_between):
    question = ask(bus)
    first = reply(bus, "bob", question, "question")
    if answered_between:
        reply(bus, "carol", first)
    second = reply(bus, "bob", question, "question")
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("owed-inbound", "open-outbound")
    assert run(bus, "reply", "--from", "carol", "--to-request", RID, "-m", "both", "--quiet") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == second
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("open-outbound", "owed-inbound")


def test_with_a_second_asker_the_number_alone_is_refused_and_both_are_named(bus, capsys):
    question = ask(bus)
    other = ask(bus, "alice", "carol")
    back = reply(bus, "bob", question, "question")
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "carol", "alice")) == ("owed-inbound", "owed-inbound")
    capsys.readouterr()
    assert run(bus, "reply", "--from", "carol", "--to-request", RID, "-m", "which?", "--quiet") == 2
    error = capsys.readouterr().err
    assert f"--to-id {back}" in error and f"--to-id {other}" in error
    reply(bus, "carol", back)
    read(bus)
    assert (state(bus, "bob", "carol"), state(bus, "carol", "alice")) == ("owed-inbound", "owed-inbound")


def test_withdrawing_after_the_question_back_leaves_nothing_open(bus):
    reply(bus, "bob", ask(bus), "question")
    assert run(bus, "rescind", "--from", "carol", "--to-request", RID, "--quiet") == 0
    read(bus)
    assert (state(bus, "carol", "bob"), state(bus, "bob", "carol")) == ("closed-superseded", "closed-superseded")


def test_a_group_question_is_unchanged(bus):
    assert run(bus, "broadcast", "--from", "carol", "--all", "--kind", "question", "-m", "ask", "--quiet") == 0
    batch = bus.valid_messages()[0].meta["broadcast_id"]
    copy = next(m for m in bus.valid_messages() if m.recipient == "bob")
    reply(bus, "bob", copy.id, "question")
    read(bus)
    rows = {who: [row.state for row in threads.derive_threads(bus.valid_messages(), agent=who, cursor=bus.cursor(who))
                  if row.request_id == batch] for who in ("carol", "bob")}
    assert rows == {"carol": ["open-outbound"], "bob": ["owed-inbound"]}


# A stand-in agent: it asks back by number, and its first turn fails after that question was stored.
STUB = """
import json, pathlib, subprocess, sys
sys.stdin.buffer.read()
subprocess.run([sys.executable, "-m", "agenttalk", "reply", "--from", "bob", "--to-request", "R", "--kind", "question",
                "-m", "Which one?"], stdin=subprocess.DEVNULL, check=True, capture_output=True)
ran = pathlib.Path(__file__).with_suffix(".ran")
failed = not ran.exists()
ran.touch()
for event in ({"type": "stream_event", "event": {"type": "message_start"}},
              {"type": "stream_event", "event": {"type": "message_stop"}},
              {"type": "result", "subtype": "error_during_execution" if failed else "success", "is_error": failed}):
    print(json.dumps(event), flush=True)
sys.exit(1 if failed else 0)
"""


@pytest.mark.subprocess
def test_a_wrapped_turn_that_asked_back_is_not_run_again(bus, monkeypatch):
    monkeypatch.setenv("AGENTTALK_ROOT", str(bus.root))
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)
    question = ask(bus)
    stub = bus.root / "stub.py"
    stub.write_text(STUB, encoding="utf-8")
    # the answer check that `agenttalk wrap` always adds, with no commit-gate policy
    bus.write_waiting("bob", {"mode": "wrapper-loop", "wrapper_generation": "w1", "wait_token": "w1",
                              "pid": os.getpid()})
    drive = wrapper_run.make_drive(bus, "bob", "claude", session.load_session(bus, "bob", "claude"),
                                   [sys.executable, str(stub)], render=False)
    turns: list[str] = []

    def counted(record: dict) -> object:
        turns.append(record["id"])
        return drive(record)

    loop.run_loop(bus, "bob", counted, clock=lambda: 0.0, sleep=lambda _delay: None, max_polls=8,
                  commit_gate=DetectionCommitGate.from_environment(bus, "bob", fence="w1"))
    assert turns == [question]
    assert [m.body for m in bus.valid_messages() if m.sender == "bob"] == ["Which one?"]


@pytest.mark.parametrize("group", [False, True], ids=["two-agents", "group-unchanged"])
def test_only_a_two_agent_question_back_counts_as_the_turns_work(bus, monkeypatch, group):
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)
    meta = {"request_id": "R", **({"broadcast_id": "R"} if group else {})}
    inbound = bus.send(sender="carol", recipient="bob", kind="question", body="Which?", meta=meta)
    bus.send(sender="bob", recipient="carol", kind="question", body="Which one?",
             meta={"request_id": "R", "in_reply_to": inbound.id})
    gate = DetectionCommitGate.from_environment(bus, "bob", fence="w1")
    result = gate.resolve_landed_response(_record(bus, "R", agent="bob"))
    assert result.unavailable_reason is None
    assert (result.proof is None) == group
