"""An answer to work stays with the agent that sent the work, also after a question back under the number (#1165)."""

from __future__ import annotations

import os
import sys

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, run, session
from agenttalk.wrapper.obligations import DetectionCommitGate

ANSWERS = {
    "task": ["--kind", "task-response", "--meta", "status=done"],
    "review-request": ["--kind", "review-result", "--meta", "status=rejected"],
    "proposal": ["--kind", "proposal-response", "--meta", "status=accepted"],
    "question": [],
}


def asked_back(tmp_path, opener: str, asked: str) -> Store:
    """001: Alice sends Bob the work. 002: Bob asks ``asked`` under the same number. 003: that agent asks back."""
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    store.send(sender="alice", recipient="bob", kind=opener, body="one", meta={"request_id": "R"})
    root = ["--root", str(tmp_path)]
    assert cli.main([*root, "send", "--from", "bob", "--to", asked, "--kind", "question", "--meta", "request_id=R",
                     "-m", "two", "--quiet"]) == 0
    assert cli.main([*root, "reply", "--from", asked, "--to-id", store.valid_messages()[-1].id, "--kind", "question",
                     "-m", "three", "--quiet"]) == 0
    return store


# who gets Bob's answer and which message it names; None: refused, because Alice and Carol both wait
@pytest.mark.parametrize(("opener", "asked", "expected"), [
    ("task", "carol", ("alice", 1)),
    ("task", "alice", ("alice", 3)),
    ("review-request", "carol", ("alice", 1)),
    ("review-request", "alice", ("alice", 3)),
    ("proposal", "carol", ("alice", 1)),
    ("proposal", "alice", ("alice", 3)),
    ("question", "carol", None),
    ("question", "alice", ("alice", 3)),
])
def test_who_gets_the_answer_by_number(tmp_path, capsys, opener, asked, expected):
    store = asked_back(tmp_path, opener, asked)
    ids = [message.id for message in store.valid_messages()]
    code = cli.main(["--root", str(tmp_path), "reply", "--from", "bob", "--to-request", "R", *ANSWERS[opener],
                     "-m", "answer", "--quiet"])
    if expected is None:
        assert code != 0
        assert "2 agents wait for your answer" in capsys.readouterr().err
        assert len(store.valid_messages()) == len(ids)
        return
    sent = store.valid_messages()[-1]
    assert (code, sent.recipient, ids.index(sent.meta["in_reply_to"]) + 1) == (0, *expected)


# A stand-in agent program: it sends the review result by number, and its first turn fails after that.
STUB = '''
import json, pathlib, subprocess, sys
sys.stdin.buffer.read()
subprocess.run([sys.executable, "-m", "agenttalk", "reply", "--from", "bob", "--to-request", "R",
                "--kind", "review-result", "--meta", "status=rejected", "-m", "No."],
               stdin=subprocess.DEVNULL, check=True, capture_output=True)
ran = pathlib.Path(__file__).with_suffix(".ran")
failed = not ran.exists()
ran.touch()
for event in ({"type": "stream_event", "event": {"type": "message_start"}},
              {"type": "stream_event", "event": {"type": "message_stop"}},
              {"type": "result", "subtype": "error_during_execution" if failed else "success", "is_error": failed}):
    print(json.dumps(event), flush=True)
sys.exit(1 if failed else 0)
'''


@pytest.mark.subprocess
def test_a_wrapped_turn_on_the_new_question_with_a_typed_answer_runs_once(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTALK_ROOT", str(tmp_path))
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)
    store = asked_back(tmp_path, "review-request", "alice")
    latest = store.valid_messages()[-1].id
    store.set_cursor("bob", store.valid_messages()[0].id)  # the review request was the turn that asked
    stub = tmp_path / "stub.py"
    stub.write_text(STUB, encoding="utf-8")
    # the answer check that `agenttalk wrap` always adds, with no commit-gate policy
    store.write_waiting("bob", {"mode": "wrapper-loop", "wrapper_generation": "w1", "wait_token": "w1",
                                "pid": os.getpid()})
    drive = run.make_drive(store, "bob", "claude", session.load_session(store, "bob", "claude"),
                           [sys.executable, str(stub)], render=False)
    turns: list[str] = []

    def counted(record: dict) -> object:
        turns.append(record["id"])
        return drive(record)

    loop.run_loop(store, "bob", counted, clock=lambda: 0.0, sleep=lambda _delay: None, max_polls=8,
                  commit_gate=DetectionCommitGate.from_environment(store, "bob", fence="w1"))
    assert turns == [latest]
    assert [m.meta["in_reply_to"] for m in store.valid_messages() if m.body == "No."] == [latest]
