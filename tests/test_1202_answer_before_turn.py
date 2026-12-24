"""Operator answers delivered before a liaison's turn are not sent twice."""

import os

from agenttalk import cli, health, web
from agenttalk.store import Store
from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot


def gate_for(store, agent):
    store.write_waiting(agent, {
        "mode": "wrapper-loop", "wrapper_generation": "test", "wait_token": "test", "pid": os.getpid(),
    })
    policy = PolicySnapshot.from_mapping({
        "schema_version": 1, "agents": {agent: {"grade": DETECTION_GRADE}},
    }, agent)
    return DetectionCommitGate(store, agent, policy, fence="test")


def test_liaison_answer_before_turn_skips_drive(tmp_path):
    store = Store(tmp_path)
    store.init(["asker", "liaison"])
    store.set_operator_facing("liaison")
    inbound = store.send(sender="asker", recipient="liaison", kind="question", body="Choose",
                         meta={"request_id": "esc-1202", "needs_operator": "true"})
    args = ["--root", str(tmp_path), "relay", "operator-answer", "--from", "liaison",
            "--to-request", "esc-1202", "-m", "Proceed", "--quiet"]
    assert cli.main(args) == 0
    answers = [m for m in store.messages_for("asker") if (m.meta or {}).get("operator_answer") == "true"]
    assert len(answers) == 1 and answers[0].meta["operator_origin"] == "liaison"
    assert answers[0].meta.get("in_reply_to") == inbound.id
    assert cli.main(args) == 2
    calls = []
    loop.run_loop(store, "liaison", lambda rec: calls.append(rec) or True,
                  commit_gate=gate_for(store, "liaison"), clock=lambda: 0.0, sleep=lambda _: None, max_polls=3)
    assert calls == []
    assert store.cursor("liaison") == inbound.id
    assert len([m for m in store.messages_for("asker") if (m.meta or {}).get("operator_answer") == "true"]) == 1


def test_dashboard_answer_is_delivered_to_asking_lead(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    store.write_heartbeat("lead")
    now = health.now_iso()
    store.write_health("lead", health.build_snapshot(
        agent="lead", cli="codex", mode="wrapper-loop", state=health.STATE_IDLE_WAITING,
        updated_at=now, since=now, last_progress_at=now, reason_code="idle_waiting",
    ))
    inbound = store.send(sender="lead", recipient="operator", kind="question", body="Choose",
                         meta={"request_id": "esc-dashboard", "needs_operator": "true"})
    answer, _, error = web._send_authenticated_lead_chat_answer(store, request_id="esc-dashboard", body="Proceed")
    assert error is None and answer is not None
    assert answer.sender == "operator" and answer.recipient == "lead"
    assert answer.meta["operator_answer"] == "true" and answer.meta["operator_origin"] == "operator"
    assert answer.meta.get("in_reply_to") == inbound.id
    _, _, again = web._send_authenticated_lead_chat_answer(store, request_id="esc-dashboard", body="Again")
    assert again is not None
    calls = []
    loop.run_loop(store, "lead", lambda rec: calls.append(rec["id"]) or True,
                  commit_gate=gate_for(store, "lead"), clock=lambda: 0.0, sleep=lambda _: None, max_polls=3)
    assert calls == [answer.id]
    assert len([m for m in store.messages_for("lead") if (m.meta or {}).get("operator_answer") == "true"]) == 1
