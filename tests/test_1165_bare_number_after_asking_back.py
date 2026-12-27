"""An answer by number reaches the latest question after an agent asked back, so a wrapped turn runs once (#1165)."""

from __future__ import annotations

import os
import sys

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, run, session
from agenttalk.wrapper.obligations import DetectionCommitGate

pytestmark = pytest.mark.subprocess

# A stand-in agent program: it answers by number. With STUB_FAIL its first turn fails after the answer was stored.
STUB = '''
import json, os, pathlib, subprocess, sys
sys.stdin.buffer.read()
subprocess.run([sys.executable, "-m", "agenttalk", "reply", "--from", "beta", "--to-request", "R1", "-m", "Blue."],
               stdin=subprocess.DEVNULL, check=True, capture_output=True)
ran = pathlib.Path(__file__).with_suffix(".ran")
failed = os.environ["STUB_FAIL"] == "1" and not ran.exists()
ran.touch()
for event in ({"type": "stream_event", "event": {"type": "message_start"}},
              {"type": "stream_event", "event": {"type": "message_stop"}},
              {"type": "result", "subtype": "error_during_execution" if failed else "success", "is_error": failed}):
    print(json.dumps(event), flush=True)
sys.exit(1 if failed else 0)
'''


def asked_back(tmp_path) -> tuple[Store, str]:
    """Alice asks, Beta asks back, Alice answers with a new question: the question Beta now works on."""
    store = Store(tmp_path)
    store.init(["alice", "beta"])
    root = ["--root", str(tmp_path)]
    assert cli.main([*root, "send", "--from", "alice", "--to", "beta", "--kind", "question",
                     "--meta", "request_id=R1", "-m", "Which colour?", "--quiet"]) == 0
    for who, text in (("beta", "Which room?"), ("alice", "The kitchen. Which colour?")):
        assert cli.main([*root, "reply", "--from", who, "--to-id", store.valid_messages()[-1].id,
                         "--kind", "question", "-m", text, "--quiet"]) == 0
    return store, store.valid_messages()[-1].id


def test_the_number_alone_is_linked_to_the_new_question(tmp_path):
    store, latest = asked_back(tmp_path)
    history = store.valid_messages()
    assert threads.reply_anchor(history, "beta", "R1").id == latest
    assert {who: message.id for who, message in threads.waiting_answers(history, "beta", "R1").items()} == {
        "alice": latest}


@pytest.mark.parametrize("fails", ["0", "1"], ids=["ends normally", "fails after the answer"])
def test_a_wrapped_turn_is_answered_once(tmp_path, monkeypatch, fails):
    monkeypatch.setenv("STUB_FAIL", fails)
    monkeypatch.setenv("AGENTTALK_ROOT", str(tmp_path))
    store, latest = asked_back(tmp_path)
    stub = tmp_path / "stub.py"
    stub.write_text(STUB, encoding="utf-8")
    store.set_cursor("beta", store.valid_messages()[0].id)  # the first question was the turn that asked back
    drive = run.make_drive(store, "beta", "claude", session.load_session(store, "beta", "claude"),
                           [sys.executable, str(stub)], render=False)
    # the answer check that `agenttalk wrap` always adds, with no commit-gate policy
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "w1", "wait_token": "w1",
                                 "pid": os.getpid()})
    gate = DetectionCommitGate.from_environment(store, "beta", fence="w1")
    turns: list[str] = []

    def counted(record: dict) -> object:
        turns.append(record["id"])
        return drive(record)

    loop.run_loop(store, "beta", counted, clock=lambda: 0.0, sleep=lambda _delay: None, max_polls=8,
                  commit_gate=gate)
    answers = [m.meta["in_reply_to"] for m in store.valid_messages() if m.body == "Blue."]
    assert (turns, answers) == ([latest], [latest])
