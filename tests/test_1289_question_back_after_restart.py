"""#1289: after a restart, a proposal sent back is not the finished answer; the agent gets its turn. A question sent
back hands the move to the asker (#1165), so the turn that asked it is not run again: it would ask twice."""

import json

import pytest
from test_owed_action_detection import DetectionCommitGate, _question, _record, _store

from agenttalk.wrapper import loop

KINDS = [("question", True),  # the asker moves next; its answer brings the agent its next turn
          ("proposal", False), ("message", True)]
POLICIES = pytest.mark.parametrize("policy", [False, True], ids=["no-policy", "checked-project-agent-not-listed"])


def _gate(tmp_path, monkeypatch, store, policy: bool) -> DetectionCommitGate:
    if policy:  # a project that checks answers, for an agent that is not on its list
        path = tmp_path / "operator-policy.json"
        path.write_text(json.dumps({"schema_version": 1, "agents": {}}), encoding="utf-8")
        monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(path))
    else:
        monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)
    return DetectionCommitGate.from_environment(store, "beta", fence="wrapper-1")


def _sent_back(store, inbound, kind: str) -> None:
    store.send(
        sender="beta",
        recipient="alpha",
        kind=kind,
        body="back",
        meta={"request_id": "q-1289", "in_reply_to": inbound.id},
    )


@POLICIES
@pytest.mark.parametrize(("kind", "answers"), KINDS)
def test_the_restart_look_up_takes_only_an_answer_as_finished(tmp_path, monkeypatch, policy, kind, answers):
    store = _store(tmp_path)
    gate = _gate(tmp_path, monkeypatch, store, policy)
    inbound = _question(store, "q-1289")
    _sent_back(store, inbound, kind)

    result = gate.resolve_landed_response(_record(store, "q-1289"))

    assert result.unavailable_reason is None
    assert (result.proof is not None) == answers


@pytest.mark.parametrize(("kind", "answers"), KINDS)
def test_after_a_restart_a_question_back_leaves_the_agent_its_turn(tmp_path, monkeypatch, kind, answers):
    """The program stopped after the reply and before the report: started again, it drives the question again."""
    store = _store(tmp_path)
    gate = _gate(tmp_path, monkeypatch, store, policy=True)
    inbound = _question(store, "q-1289")
    _sent_back(store, inbound, kind)
    turns = []

    def drive(record: dict) -> loop.DriveOutcome:
        turns.append(record["id"])
        store.send(
            sender="beta",
            recipient="alpha",
            kind="message",
            body="the report",
            meta={"request_id": "q-1289", "in_reply_to": record["id"]},
        )
        return loop.DriveOutcome(ok=True)

    loop.run_loop(
        store,
        "beta",
        drive,
        commit_gate=gate,
        clock=lambda: 0.0,
        sleep=lambda _delay: None,
        max_polls=1,
        on_escalate=lambda _info: True,
    )

    assert turns == ([] if answers else [inbound.id])
    assert store.cursor("beta") == inbound.id
