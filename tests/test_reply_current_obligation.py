"""A request reply follows the message that handed over the obligation."""

import pytest

from agenttalk import cli, intents, threads, work_board
from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from agenttalk.wrapper.obligations import DetectionCommitGate


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker", "observer"])
    store.set_role("lead", "lead")
    return store


def send(bus, sender, recipient, kind, rid, **meta):
    return bus.send(sender=sender, recipient=recipient, kind=kind, body="body", meta={"request_id": rid, **meta})


def reply(bus, sender, rid, *extra):
    return cli.main(
        [
            "--root",
            str(bus.root),
            "reply",
            "--from",
            sender,
            "--to-request",
            rid,
            "--message",
            "answer",
            "--quiet",
            *extra,
        ]
    )


def assert_completion(bus, inbound, answer):
    record = recv_api.next_record(bus, "worker")
    assert record is not None and record["id"] == inbound.id
    gate = DetectionCommitGate.from_environment(bus, "worker", fence="test")
    result = gate.resolve_landed_response(record)
    assert result.proof is not None
    assert result.proof.inbound_id == inbound.id
    assert result.proof.evidence_id == answer.id


@pytest.mark.parametrize(
    "kind,metadata",
    [
        ("task", {}),
        ("question", {}),
        ("question", {"challenge": "true"}),
        ("question", {"consult": "true", "round": "1"}),
        ("review-request", {}),
        ("proposal", {}),
    ],
)
@pytest.mark.parametrize("followup_sender", ["lead", "observer"])
def test_current_opener_survives_followup(bus, kind, metadata, followup_sender):
    opener = send(bus, "lead", "worker", kind, "rq-current", **metadata)
    send(bus, followup_sender, "worker", "message", "rq-current")
    assert intents.resolve_reply_anchor(bus, "worker", "rq-current").id == opener.id
    assert reply(bus, "worker", "rq-current") == 0
    answer = bus.valid_messages()[-1]
    assert answer.recipient == "lead"
    assert answer.meta["in_reply_to"] == opener.id


def test_repeated_opener_before_answer_is_chatter(bus):
    opener = send(bus, "lead", "worker", "task", "rq-repeat")
    send(bus, "lead", "worker", "task", "rq-repeat")
    assert (
        reply(bus, "worker", "rq-repeat", "--kind", "task-response", "--meta", "status=done", "--meta", "verdict=done")
        == 0
    )
    assert bus.valid_messages()[-1].meta["in_reply_to"] == opener.id


def test_new_opener_after_answer_hands_over_again(bus):
    first = send(bus, "lead", "worker", "task", "rq-repeat")
    assert (
        reply(bus, "worker", "rq-repeat", "--kind", "task-response", "--meta", "status=done", "--meta", "verdict=done")
        == 0
    )
    second = send(bus, "lead", "worker", "task", "rq-repeat")
    send(bus, "observer", "worker", "message", "rq-repeat")
    assert (
        reply(bus, "worker", "rq-repeat", "--kind", "task-response", "--meta", "status=done", "--meta", "verdict=done")
        == 0
    )
    answer = bus.valid_messages()[-1]
    assert answer.meta["in_reply_to"] == second.id
    bus.advance_cursor("worker", first.id)
    assert_completion(bus, second, answer)


def test_review_needs_info_handback_survives_third_seat_note(bus):
    opener = send(bus, "lead", "worker", "review-request", "rq-review")
    assert reply(bus, "worker", "rq-review", "--kind", "review-result", "--meta", "status=needs-info") == 0
    needs_info = bus.valid_messages()[-1]
    send(bus, "observer", "lead", "message", "rq-review")
    assert reply(bus, "lead", "rq-review") == 0
    supplied = bus.valid_messages()[-1]
    assert supplied.meta["in_reply_to"] == needs_info.id
    send(bus, "observer", "worker", "message", "rq-review")
    assert reply(bus, "worker", "rq-review", "--kind", "review-result", "--meta", "status=rejected") == 0
    answer = bus.valid_messages()[-1]
    assert answer.meta["in_reply_to"] == supplied.id
    bus.advance_cursor("worker", opener.id)
    assert_completion(bus, supplied, answer)


def test_second_consult_round_is_the_current_delivery(bus):
    first = send(bus, "lead", "worker", "question", "rq-consult", consult="true", round="1")
    assert reply(bus, "worker", "rq-consult", "--meta", "consult=true", "--meta", "round=1") == 0
    second = send(bus, "lead", "worker", "question", "rq-consult", consult="true", round="2")
    send(bus, "observer", "worker", "message", "rq-consult")
    assert reply(bus, "worker", "rq-consult", "--meta", "consult=true", "--meta", "round=2") == 0
    answer = bus.valid_messages()[-1]
    assert answer.meta["in_reply_to"] == second.id
    bus.advance_cursor("worker", first.id)
    assert_completion(bus, second, answer)


def test_no_opener_uses_latest_received_message(bus):
    send(bus, "lead", "worker", "message", "rq-orphan")
    last = send(bus, "observer", "worker", "message", "rq-orphan")
    assert reply(bus, "worker", "rq-orphan") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == last.id


def test_no_match_is_refused(bus):
    assert reply(bus, "worker", "rq-missing") == 2


def test_reply_to_another_seats_task_is_refused(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    store.set_role("alpha", "lead")
    send(store, "alpha", "gamma", "task", "rq-gamma-only")
    before = [message.id for message in store.valid_messages()]

    result = reply(store, "beta", "rq-gamma-only")

    output = capsys.readouterr()
    assert result == 2
    assert "rq-gamma-only" in output.out + output.err
    assert [message.id for message in store.valid_messages()] == before


def test_intent_anchor_excludes_another_seats_task(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    store.set_role("alpha", "lead")
    send(store, "alpha", "gamma", "task", "rq-gamma-only")

    assert intents.resolve_reply_anchor(store, "beta", "rq-gamma-only") is None


@pytest.mark.parametrize("opener_state", ["missing", "invalid", "unreadable"])
def test_unavailable_opener_keeps_the_existing_fallback(bus, monkeypatch, opener_state):
    from pathlib import Path

    opener = send(bus, "lead", "worker", "task", "rq-unavailable")
    note = send(bus, "observer", "worker", "message", "rq-unavailable")
    path = bus.messages_dir / (opener.id + ".json")
    if opener_state == "missing":
        path.unlink()
    elif opener_state == "invalid":
        path.write_text("{ invalid", encoding="utf-8")
    else:
        original = Path.read_text
        denied = []

        def read_text(self, *args, **kwargs):
            if self == path:
                denied.append(self)
                raise PermissionError("injected unreadable message")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
    assert intents.resolve_reply_anchor(bus, "worker", "rq-unavailable").id == note.id
    if opener_state == "unreadable":
        assert denied
    assert reply(bus, "worker", "rq-unavailable") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == note.id


def test_no_opener_counterproposal_keeps_existing_fallback(bus):
    proposal = send(bus, "worker", "lead", "proposal", "rq-counter")
    counter = send(
        bus, "lead", "worker", "proposal-response", "rq-counter", status="countered", in_reply_to=proposal.id
    )
    assert reply(bus, "worker", "rq-counter") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == counter.id


def test_rescinded_thread_keeps_existing_newest_selection(bus, monkeypatch):
    send(bus, "lead", "worker", "task", "rq-cancel")
    send(bus, "lead", "worker", "rescind", "rq-cancel")
    # Since #1104 the send refuses this second task, but a store from before it can still hold one.
    monkeypatch.setattr(Store, "_refuse_rescinded_task", lambda *args: None)
    newest = send(bus, "lead", "worker", "task", "rq-cancel")
    assert intents.resolve_reply_anchor(bus, "worker", "rq-cancel").id == newest.id


def test_broadcast_uses_this_seats_copy(bus):
    send(bus, "lead", "observer", "question", "rq-broadcast", broadcast_id="bc-1")
    own = send(bus, "lead", "worker", "question", "rq-broadcast", broadcast_id="bc-1")
    assert reply(bus, "worker", "rq-broadcast", "--na") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == own.id


def test_broadcast_opener_uses_broadcasters_copy(bus):
    opener = send(bus, "lead", "worker", "question", "rq-fanout", broadcast_id="bc-fanout")
    followup = send(bus, "observer", "worker", "message", "rq-fanout")

    anchor = threads.reply_anchor(bus.valid_messages(), "worker", "rq-fanout")

    assert anchor is not None and anchor.id == opener.id
    assert anchor.id != followup.id


def test_terminal_response_does_not_hand_requester_a_move(bus):
    send(bus, "lead", "worker", "task", "rq-finished")
    terminal = send(bus, "worker", "lead", "task-response", "rq-finished", status="done")
    followup = send(bus, "observer", "lead", "message", "rq-finished")

    anchor = threads.reply_anchor(bus.valid_messages(), "lead", "rq-finished")

    assert anchor is not None and anchor.id == followup.id
    assert anchor.id != terminal.id


def test_frozen_plan_checks_recipient_again_after_opener_disappears(bus):
    opener = send(bus, "lead", "worker", "task", "rq-plan")
    send(bus, "observer", "worker", "message", "rq-plan")
    record = bus.write_intent("reply", {"to_request": "rq-plan", "body": "answer"})
    plan = intents.build_plan(bus, "worker", record)
    assert plan["deliveries"][0]["recipient"] == "lead"
    (bus.messages_dir / (opener.id + ".json")).unlink()
    with pytest.raises(intents.IntentDenied) as error:
        intents.validate_frozen_plan(bus, "worker", record, plan)
    assert error.value.code == "plan_revalidation_failed"
    assert "recipient_drift" in error.value.detail


def test_frozen_plan_does_not_freeze_anchor_id_for_same_sender(bus):
    first = send(bus, "lead", "worker", "task", "rq-plan")
    record = bus.write_intent("reply", {"to_request": "rq-plan", "body": "answer"})
    plan = intents.build_plan(bus, "worker", record)
    assert (
        reply(bus, "worker", "rq-plan", "--kind", "task-response", "--meta", "status=done", "--meta", "verdict=done")
        == 0
    )
    second = send(bus, "lead", "worker", "task", "rq-plan")
    assert second.id != first.id
    assert intents.resolve_reply_anchor(bus, "worker", "rq-plan").id == second.id
    intents.validate_frozen_plan(bus, "worker", record, plan)


def test_tagged_review_handback_keeps_board_reply_order(bus):
    opener = send(
        bus, "lead", "worker", "review-request", "rq-board", work_item="item", stage="read", work_head="a" * 40
    )
    assert (
        reply(
            bus,
            "worker",
            "rq-board",
            "--kind",
            "review-result",
            "--meta",
            "status=needs-info",
            "--meta",
            "verdict=HOLD",
        )
        == 0
    )
    assert reply(bus, "lead", "rq-board") == 0
    supplied = bus.valid_messages()[-1]
    send(bus, "observer", "worker", "message", "rq-board")
    assert (
        reply(
            bus, "worker", "rq-board", "--kind", "review-result", "--meta", "status=rejected", "--meta", "verdict=FIX"
        )
        == 0
    )
    verdict = bus.valid_messages()[-1]
    assert verdict.meta["in_reply_to"] == supplied.id
    bus.advance_cursor("worker", opener.id)
    assert_completion(bus, supplied, verdict)
    board = work_board.reduce(bus.valid_messages(), lead="lead")
    card = next(item for item in board["items"] if item["work_item"] == "item")
    assert card["work_item"] == "item"
    assert "ambiguous response order" not in str(board)


def test_replaced_request_keeps_newest_received_fallback(bus):
    send(bus, "lead", "worker", "task", "rq-original", work_item="item", stage="build")
    note = send(bus, "observer", "worker", "message", "rq-original")
    send(bus, "lead", "observer", "task", "rq-replacement", work_item="item", stage="build", supersedes="rq-original")
    assert intents.resolve_reply_anchor(bus, "worker", "rq-original").id == note.id
    # a typed answer goes to the sender of the replaced task, which is not cancelled (#1145); it went to the note
    assert (
        reply(
            bus, "worker", "rq-original", "--kind", "task-response", "--meta", "status=done", "--meta", "verdict=done"
        )
        == 0
    )
    assert bus.valid_messages()[-1].recipient == "lead"


def test_tagged_duplicate_openers_still_refuse_ambiguous_answer(bus):
    send(bus, "lead", "worker", "task", "rq-duplicate", work_item="item", stage="build")
    # Only an old store can hold the second copy: such a send is refused now (#1102).
    second = send(bus, "lead", "worker", "task", "rq-second", work_item="item", stage="build")
    path = bus.messages_dir / f"{second.id}.json"
    path.write_text(path.read_text(encoding="utf-8").replace("rq-second", "rq-duplicate"), encoding="utf-8")
    assert len([m for m in bus.valid_messages() if m.meta["request_id"] == "rq-duplicate"]) == 2
    assert (
        reply(
            bus, "worker", "rq-duplicate", "--kind", "task-response", "--meta", "status=done", "--meta", "verdict=done"
        )
        == 2
    )


def test_repeated_answer_keeps_original_obligation(bus):
    opener = send(bus, "lead", "worker", "question", "rq-replied")
    assert reply(bus, "worker", "rq-replied") == 0
    send(bus, "observer", "worker", "message", "rq-replied")
    assert reply(bus, "worker", "rq-replied") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == opener.id


def test_control_message_does_not_move_anchor(bus):
    opener = send(bus, "lead", "worker", "question", "rq-control")
    send(bus, "observer", "worker", "progress", "rq-control")
    assert reply(bus, "worker", "rq-control") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == opener.id


@pytest.mark.parametrize("kind", ["message", "question"])
def test_third_seat_broadcast_followup_does_not_move_anchor(bus, kind):
    opener = send(bus, "lead", "worker", "task", "rq-broadcast-note")
    send(bus, "observer", "worker", kind, "rq-broadcast-note", broadcast_id="bc-note")
    assert intents.resolve_reply_anchor(bus, "worker", "rq-broadcast-note").id == opener.id
    before = len(bus.valid_messages())
    if kind == "question":  # the observer waits for an answer as the lead does: by number it is refused (#1145, Rule 3)
        assert reply(bus, "worker", "rq-broadcast-note") == 2 and len(bus.valid_messages()) == before
        return
    assert reply(bus, "worker", "rq-broadcast-note") == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == opener.id
