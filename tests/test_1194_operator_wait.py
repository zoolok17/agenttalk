"""Operator questions stay open while a gated liaison waits for an answer."""

import json
import os
from pathlib import Path

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, recv_api
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot, ResolverState


def setup_team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_operator_facing("beta")
    store.write_waiting("beta", {
        "mode": "wrapper-loop", "wrapper_generation": "test", "wait_token": "test", "pid": os.getpid(),
    })
    policy = PolicySnapshot.from_mapping({
        "schema_version": 1, "agents": {"beta": {"grade": DETECTION_GRADE}},
    }, "beta")
    return store, DetectionCommitGate(store, "beta", policy, fence="test")


def question(store, rid, **meta):
    return store.send(
        sender="alpha", recipient="beta", kind="question", body="Choose",
        meta={"request_id": rid, "needs_operator": "true", **meta},
    )


def run_turns(store, gate, drive, *, max_turns):
    return loop.run_loop(
        store, "beta", drive, commit_gate=gate, clock=lambda: 0.0,
        sleep=lambda _: None, max_turns=max_turns, max_polls=20,
    )


def ledger(gate):
    return json.loads(gate.path.read_text(encoding="utf-8"))


def test_wait_then_relay_answer_to_asker(tmp_path):
    store, gate = setup_team(tmp_path)
    inbound = question(store, "esc-1194")
    calls = []

    def wait(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    assert run_turns(store, gate, wait, max_turns=1) == 1
    assert calls == [inbound.id] and store.cursor("beta") == inbound.id
    assert not [row for row in ledger(gate)["transitions"] if row["transition"] == "DELIVERY_FAILED"]
    assert not [m for m in store.messages_for("alpha") if (m.meta or {}).get("operator_answer")]
    thread = next(t for t in threads.derive_threads(store.valid_messages(), agent="beta", cursor="")
                  if t.request_id == "esc-1194")
    assert thread.operator_state == "pending"

    operator_message = store.send(sender="alpha", recipient="beta", kind="message", body="Proceed")

    def answer(record):
        calls.append(record["id"])
        assert cli.main([
            "--root", str(tmp_path), "relay", "operator-answer", "--from", "beta",
            "--to-request", "esc-1194", "-m", "Proceed", "--quiet",
        ]) == 0
        return loop.DriveOutcome(ok=True)

    assert run_turns(store, gate, answer, max_turns=1) == 1
    assert calls == [inbound.id, operator_message.id]
    answers = [m for m in store.messages_for("alpha") if (m.meta or {}).get("operator_answer") == "true"]
    assert len(answers) == 1 and answers[0].body == "Proceed"
    assert answers[0].meta["operator_origin"] == "beta"
    assert cli.main([
        "--root", str(tmp_path), "relay", "operator-answer", "--from", "beta",
        "--to-request", "esc-1194", "-m", "Again", "--quiet",
    ]) == 2


def test_four_waits_do_not_trip_breaker(tmp_path):
    store, gate = setup_team(tmp_path)
    messages = [question(store, f"esc-{i}") for i in range(4)]
    calls = []

    def wait(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    assert run_turns(store, gate, wait, max_turns=4) == 4
    assert calls == [m.id for m in messages]
    assert gate.status()["breaker"].get("tripped") is not True
    assert not [row for row in ledger(gate)["transitions"] if row["transition"] == "DELIVERY_FAILED"]


@pytest.mark.parametrize("exception", ["dead_letter", "escalation_required"])
def test_special_operator_question_remains_owed(tmp_path, exception):
    store, gate = setup_team(tmp_path)
    inbound = question(store, "esc-special", **{exception: "true"})
    record = recv_api.next_record(store, "beta")
    resolution = gate.admit_or_finalize(record)
    assert resolution.state == ResolverState.OWED_UNSATISFIED
    assert resolution.key is not None and resolution.key.inbound_id == inbound.id


@pytest.mark.parametrize(
    ("value", "is_operator"),
    [("true", True), ("TRUE", True), (True, True), ("yes", False), ("1", False), ("false", False)],
)
def test_gate_and_threads_agree_on_operator_questions(tmp_path, value, is_operator):
    # The maintainers' P3: the gate counted "yes" and "1" as operator questions while
    # threads and attention did not, so such a question dropped out of both lists.
    store, gate = setup_team(tmp_path)
    store.send(sender="alpha", recipient="beta", kind="question", body="Choose",
               meta={"request_id": "q-mark", "needs_operator": value})
    record = recv_api.next_record(store, "beta")
    resolution = gate.admit_or_finalize(record)
    assert threads.is_operator_question(record["meta"]) is is_operator
    expected = ResolverState.NOT_OWED if is_operator else ResolverState.OWED_UNSATISFIED
    assert resolution.state == expected


def test_ordinary_question_remains_owed(tmp_path):
    store, gate = setup_team(tmp_path)
    inbound = store.send(sender="alpha", recipient="beta", kind="question", body="Choose",
                         meta={"request_id": "q-ordinary"})
    resolution = gate.admit_or_finalize(recv_api.next_record(store, "beta"))
    assert resolution.state == ResolverState.OWED_UNSATISFIED
    assert resolution.key is not None and resolution.key.inbound_id == inbound.id


def test_previously_admitted_operator_question_finishes_under_old_rule(tmp_path, monkeypatch):
    store, gate = setup_team(tmp_path)
    inbound = question(store, "esc-upgrade")
    record = recv_api.next_record(store, "beta")
    original = gate._eligibility

    def old_eligibility(rec, **kwargs):
        old_record = {**rec, "meta": {**rec["meta"], "needs_operator": "false"}}
        return original(old_record, **kwargs)

    with monkeypatch.context() as old:
        old.setattr(gate, "_eligibility", old_eligibility)
        admitted = gate.admit_or_finalize(record)
    assert admitted.state == ResolverState.OWED_UNSATISFIED
    assert inbound.id in ledger(gate)["inbound_index"]
    resumed = gate.admit_or_finalize(record)
    assert resumed.state == ResolverState.OWED_UNSATISFIED and resumed.key == admitted.key
    permit = gate.reserve_dispatch(resumed, purpose="initial")
    dispatched = gate.dispatch_record(record, permit)
    Path(dispatched["owed_action"]["draft_path"]).write_text("Proceed", encoding="utf-8")
    assert cli.main(["--root", str(tmp_path), *dispatched["owed_action"]["argv"][3:], "--quiet"]) == 0
    resolved = gate.resolve(record)
    assert resolved.state == ResolverState.SATISFIED
    gate.finalize(record, resolved, expected_revision=resolved.ledger_revision)
    assert store.cursor("beta") == inbound.id


@pytest.mark.parametrize("value", [True, "TRUE", "true"])
def test_dashboard_chat_shows_the_operator_question_it_lists(tmp_path, value):
    # Our Codex reviewer's delta finding: the pending list used the shared reading,
    # but the lead-chat transcript compared with the exact text "true" and left
    # the question itself out.
    from agenttalk import web

    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_operator_facing("beta")
    msg = store.send(sender="alpha", recipient="beta", kind="question", body="Need a decision",
                     meta={"request_id": "esc-check", "needs_operator": value})
    pending = web._lead_chat_pending_decisions(store, operator="beta", lead="alpha")
    assert any(item["request_id"] == "esc-check" for item in pending)
    chat = web._lead_chat_messages(store, request_id="chat-other", operator="beta", lead="alpha", limit=100)
    assert any(item["id"] == msg.id for item in chat)


@pytest.mark.parametrize("damaged", [["esc-list"], {"id": "esc-map"}, 7, ""])
def test_a_damaged_request_id_does_not_hide_other_operator_decisions(tmp_path, damaged):
    # The maintainers' third read of PR-C1: one stored question whose number is not a
    # non-empty text must not hide every other open decision, in the lead's chat,
    # on the dashboard or in the CLI attention list.
    from agenttalk import store as store_mod
    from agenttalk import web

    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_operator_facing("beta")
    bad = store_mod.Message(
        id=store_mod._new_id(),
        ts=store_mod._now_iso(),
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Damaged",
        meta={"request_id": damaged, "needs_operator": "true"},
    )
    store._reserve_message_publication_sequence(bad.id, store.valid_messages())
    (store.messages_dir / (bad.id + ".json")).write_text(json.dumps(bad.to_dict()), encoding="utf-8")
    store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Need a decision",
        meta={"request_id": "esc-good", "needs_operator": "true"},
    )

    chat = web._lead_chat_pending_decisions(store, operator="beta", lead="alpha")
    assert [item["request_id"] for item in chat] == ["esc-good"]
    assert [item["request_id"] for item in web._web_needs_operator(store, "beta")] == ["esc-good"]
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    items = cli._needs_operator_items(store, "beta", now)
    assert [ref["request_id"] for item in items for ref in item["source_refs"]] == ["esc-good"]
