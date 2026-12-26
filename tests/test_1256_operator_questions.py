"""Per-question operator answer behavior for #1256 part 1a."""

import json
import pytest

from agenttalk import cli, intents, lead_loop_cadence, threads, web
from agenttalk.store import Store

RID = "esc-1256"


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["worker", "liaison", "other"])
    store.set_role("liaison", "lead")
    return store


def question(bus, text):
    return bus.send(
        sender="worker",
        recipient="liaison",
        kind="question",
        body=text,
        meta={"request_id": RID, "needs_operator": "true"},
    )


def answer(bus, message, *, sender="liaison", recipient="worker", kind="message", linked=True):
    meta = {"request_id": RID}
    if linked:
        meta["in_reply_to"] = message.id
    return bus.send(sender=sender, recipient=recipient, kind=kind, body="done", meta=meta)


def pending(bus, messages=None):
    return threads.pending_operator_questions(bus, bus.valid_messages() if messages is None else messages)


def test_answering_second_keeps_first_owed_and_relay_can_answer_it(bus):
    first = question(bus, "Which colour?")
    second = question(bus, "Delete file?")
    answer(bus, second)
    assert len(pending(bus)) == 1
    result = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="blue", question_id=first.id)
    assert result.ok and result.message.meta["in_reply_to"] == first.id
    assert not pending(bus)


def test_unnumbered_operator_answer_names_its_exact_question(bus):
    first = question(bus, "Which colour?")
    question(bus, "Delete file?")
    result = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="blue")
    assert result.ok and result.message.meta["in_reply_to"] == first.id
    assert len(pending(bus)) == 1


@pytest.mark.parametrize(
    "sender,recipient,kind",
    [("liaison", "worker", "progress"), ("other", "worker", "message"), ("liaison", "other", "message")],
)
def test_unlinked_nonfinal_or_wrong_direction_does_not_close(bus, sender, recipient, kind):
    first = question(bus, "Choose")
    second = question(bus, "Another choice")
    answer(bus, second)
    answer(bus, first, sender=sender, recipient=recipient, kind=kind, linked=False)
    assert len(pending(bus)) == 1


def test_reversed_input_still_chooses_oldest_open_question(bus):
    question(bus, "First")
    second = question(bus, "Second")
    answer(bus, second)
    assert len(pending(bus, list(reversed(bus.valid_messages())))) == 1


def test_old_and_new_unnumbered_rules_disagree_refuses(bus):
    first = question(bus, "Which colour?")
    question(bus, "Delete file?")
    answer(bus, first)
    result = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="blue")
    assert not result.ok
    assert not any((m.meta or {}).get("operator_answer") for m in bus.valid_messages())


def test_operator_answer_fails_closed_if_message_list_unreadable(bus, monkeypatch):
    question(bus, "Choose")

    def fail():
        raise OSError("unreadable")

    monkeypatch.setattr(bus, "valid_messages", fail)
    result = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="blue")
    assert not result.ok and result.denial_code == "operator_answer_state_unreadable"


def test_sync_still_shows_operator_hint_when_later_answered(bus, capsys):
    question(bus, "First")
    second = question(bus, "Second")
    answer(bus, second)
    assert cli.main(["--root", str(bus.root), "sync", "--for", "liaison", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert any("OPERATOR INPUT NEEDED" in row["hint"] for row in result["threads"])


def test_sync_hint_names_the_earliest_open_question(bus, capsys):
    first = question(bus, "First")
    answer(bus, first)
    second = question(bus, "Second")
    assert cli.main(["--root", str(bus.root), "sync", "--for", "liaison", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    hint = next(row["hint"] for row in result["threads"] if row["request_id"] == RID)
    assert f"--to-id {second.id}" in hint


def test_numbered_relay_accepts_any_open_question(bus, capsys):
    first = question(bus, "First")
    second = question(bus, "Second")

    def relay(mid):
        return cli.main(
            [
                "--root",
                str(bus.root),
                "relay",
                "operator-answer",
                "--from",
                "liaison",
                "--to-request",
                RID,
                "--to-id",
                mid,
                "-m",
                "answer",
                "--quiet",
            ]
        )

    assert relay(second.id) == 0
    sent = bus.valid_messages()[-1]
    assert sent.meta["in_reply_to"] == second.id
    assert relay(second.id) == 2
    assert relay(first.id) == 0
    assert bus.valid_messages()[-1].meta["in_reply_to"] == first.id


def test_unlinked_final_answer_closes_all_earlier_questions(bus):
    first = question(bus, "First")
    question(bus, "Second")
    answer(bus, first, linked=False)
    assert not pending(bus)


def test_answer_under_other_request_does_not_close_question(bus):
    first = question(bus, "First")
    bus.send(
        sender="liaison",
        recipient="worker",
        kind="message",
        body="other",
        meta={"request_id": "other", "in_reply_to": first.id},
    )
    assert len(pending(bus)) == 1


def test_new_question_after_answer_is_pending_but_old_unnumbered_card_refused(bus):
    first = question(bus, "First")
    answer(bus, first)
    second = question(bus, "Second")
    assert len(pending(bus)) == 1
    assert not bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="old card").ok
    result = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="new card", question_id=second.id)
    assert result.ok and result.message.meta["in_reply_to"] == second.id


def test_damaged_answered_first_question_refuses_old_unnumbered_card(bus):
    first = question(bus, "Which colour?")
    question(bus, "Delete file?")
    answer(bus, first)
    (bus.messages_dir / (first.id + ".json")).write_text("{", encoding="utf-8")
    result = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="blue")
    assert not result.ok


def test_queued_old_answer_is_refused_after_answered_question_is_damaged(bus):
    bus.set_operator_facing("liaison")
    first = question(bus, "Which colour?")
    queued = bus.write_intent("answer_escalation", {"to_request": RID, "body": "blue"})
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    question(bus, "Delete file?")
    answer(bus, first)
    (bus.messages_dir / (first.id + ".json")).write_text("{", encoding="utf-8")
    summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
    assert summary["denied"] == 1
    assert not any((m.meta or {}).get("operator_answer") for m in bus.valid_messages())


def test_compact_protects_pending_first_question_after_second_answer(bus):
    first = question(bus, "First")
    second = question(bus, "Second")
    last = answer(bus, second)
    for agent in ("worker", "liaison", "other"):
        bus.advance_cursor(agent, last.id)
    _, _, components = cli._compute_keep_floor(bus, bus.load_config(), keep_count=0, keep_age_days=0)
    assert components["thread"] == first.id


def test_cadence_keeps_pending_question_after_second_answer(bus):
    question(bus, "First")
    second = question(bus, "Second")
    last = answer(bus, second)
    bus.advance_cursor("liaison", last.id)
    snapshot = lead_loop_cadence.build_cadence_snapshot(bus, "liaison", now_epoch=4102444800)
    assert any(row["request_id"] == RID for row in snapshot["operator_pending"])


def test_ordinary_question_followed_by_marked_question_stays_out(bus):
    bus.send(sender="worker", recipient="liaison", kind="question", body="Ordinary", meta={"request_id": RID})
    question(bus, "Marked later")
    assert not pending(bus)


def test_contact_change_keeps_card_and_old_owner_but_refuses_queued_answer(bus):
    bus.set_operator_facing("liaison")
    first = question(bus, "Choose")
    queued = bus.write_intent("answer_escalation", {"to_request": RID, "body": "queued"})
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    bus.set_operator_facing("other")
    page = web.build_attention(web.RootDescriptor(store=bus, label="trial"), [], actions_enabled=True)
    card = next(row for row in page["items"] if row["id"] == f"needs_operator:{RID}")
    assert not card.get("answerable")
    assert "answer_escalation" not in card.get("actions", {})
    result = intents.drain_intents(bus, pid=123, max_per_tick=1)
    assert result["denied"] == 1
    assert bus.read_intent(queued["intent_id"])["code"] == "actor_changed"
    sent = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="answer")
    assert sent.ok and sent.message.meta["in_reply_to"] == first.id


def _relay_answer(bus, request_id, actor, question_id=None):
    args = [
        "--root",
        str(bus.root),
        "relay",
        "operator-answer",
        "--from",
        actor,
        "--to-request",
        request_id,
        "-m",
        "answer",
        "--quiet",
    ]
    if question_id is not None:
        args.extend(["--to-id", question_id])
    return cli.main(args)


def test_unnumbered_refusal_points_to_current_question(bus, capsys):
    first = question(bus, "First")
    answer(bus, first)
    second = question(bus, "Second")
    assert _relay_answer(bus, RID, "liaison") == 2
    error = capsys.readouterr().err
    command = f"agenttalk relay operator-answer --to-request {RID} --to-id {second.id}"
    assert error.endswith(f"answer it by its message id: {command}\n")  # complete, and no full stop (#1319)
    assert "nothing pending" not in error


@pytest.mark.parametrize("case", ["not_found", "not_operator", "not_owed", "self_answer"])
def test_numbered_relay_preserves_original_refusal(bus, capsys, case):
    if case == "not_operator":
        message = bus.send(
            sender="worker", recipient="liaison", kind="question", body="ordinary", meta={"request_id": RID}
        )
    elif case == "self_answer":
        message = bus.send(
            sender="worker",
            recipient="worker",
            kind="question",
            body="self",
            meta={"request_id": RID, "needs_operator": "true"},
        )
    else:
        message = question(bus, "Choose")
    request = "esc-typo" if case == "not_found" else RID
    actor = "worker" if case in {"not_owed", "self_answer"} else "liaison"
    expected = {
        "not_found": "no thread",
        "not_operator": "not an operator escalation",
        "not_owed": "only the addressed liaison",
        "self_answer": "cannot be answered by its opener",
    }
    assert _relay_answer(bus, request, actor, message.id) == 2
    error = capsys.readouterr().err
    assert expected[case] in error
    assert "the question changed" not in error


def _attention(bus, capsys) -> dict:
    assert cli.main(["--root", str(bus.root), "attention", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("kind", ["proposal", "review-request"])
@pytest.mark.parametrize("numbered", [False, True], ids=["by-request", "by-message-id"])
def test_a_marked_opener_of_another_kind_has_a_card_and_takes_its_answer(bus, capsys, kind, numbered):
    """A proposal or review request marked needs_operator (typed by hand; agenttalk writes questions) is an operator
    question as on master: it has a card, and a plain relay answer leaves it open until its typed answer arrives."""
    root = str(bus.root)
    send = ["send", "--from", "worker", "--to", "liaison", "--kind", kind, "--meta", "needs_operator=true", "-m", "Go?"]
    assert cli.main(["--root", root, *send, "--quiet"]) == 0
    capsys.readouterr()
    [opener] = [m for m in bus.valid_messages() if m.kind == kind]
    rid = opener.meta["request_id"]

    queue = _attention(bus, capsys)
    assert queue["operator_questions_pending"] == 1
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [opener.id]
    [row] = [t for t in pending(bus) if t.request_id == rid]
    assert row.operator_state == "pending"

    relay = ["relay", "operator-answer", "--from", "liaison", "--to-request", rid]
    if numbered:
        relay += ["--to-id", opener.id]
    assert cli.main(["--root", root, *relay, "-m", "yes", "--quiet"]) == 0, capsys.readouterr().err
    capsys.readouterr()
    answer = bus.valid_messages()[-1]
    assert answer.meta["operator_answer"] == "true" and answer.meta["in_reply_to"] == opener.id

    assert _attention(bus, capsys)["operator_questions_pending"] == 1
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [opener.id]
    response_kind = "proposal-response" if kind == "proposal" else "review-result"
    response_status = "accepted" if kind == "proposal" else "approved"
    bus.send(
        sender="liaison",
        recipient="worker",
        kind=response_kind,
        body="yes",
        meta={"request_id": rid, "in_reply_to": opener.id, "status": response_status},
    )
    assert "operator_questions_pending" not in _attention(bus, capsys)
    assert not pending(bus) and not web._web_needs_operator(bus, "liaison")
    rows = threads.derive_threads(bus.valid_messages(), agent="liaison", cursor="", closed_rids=set())
    assert next(t for t in rows if t.request_id == rid).operator_state == "answered"
    assert cli.main(["--root", root, *relay, "-m", "again", "--quiet"]) == 2  # nothing is left to answer
    capsys.readouterr()


def test_a_later_marked_question_under_a_marked_proposal_is_its_own_card(bus):
    proposal = bus.send(
        sender="worker",
        recipient="liaison",
        kind="proposal",
        body="Plan",
        meta={"request_id": RID, "needs_operator": "true"},
    )
    later = question(bus, "And the date?")
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [proposal.id, later.id]
    result = bus.send_operator_answer_atomic(actor="liaison", request_id=RID, body="monday", question_id=later.id)
    assert result.ok and result.message.meta["in_reply_to"] == later.id
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [proposal.id]


def _reply(bus, *anchor_and_body):
    return cli.main(["--root", str(bus.root), "reply", "--from", "liaison", *anchor_and_body])


def test_a_plain_reply_never_settles_the_wrong_one_of_two_open_questions(bus, capsys):
    first = question(bus, "Which colour?")
    second = question(bus, "Delete the folder?")
    sent = len(bus.valid_messages())
    assert _reply(bus, "--to-request", RID, "-m", "yes, delete it") == 2  # which question this answers is not known
    error = capsys.readouterr().err
    assert f"--to-id {first.id}" in error and f"--to-id {second.id}" in error
    assert len(bus.valid_messages()) == sent
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [first.id, second.id]

    assert _reply(bus, "--to-id", second.id, "-m", "yes, delete it") == 0, capsys.readouterr().err
    assert bus.valid_messages()[-1].meta["in_reply_to"] == second.id
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [first.id]
    # The thread-wide state moved, so the existing guard sends an unnumbered answer to the open question's id.
    assert _relay_answer(bus, RID, "liaison") == 2
    assert f"--to-id {first.id}" in capsys.readouterr().err
    assert _relay_answer(bus, RID, "liaison", first.id) == 0, capsys.readouterr().err
    assert bus.valid_messages()[-1].meta["in_reply_to"] == first.id
    assert not pending(bus)


def test_a_plain_reply_to_one_open_question_works_as_before(bus, capsys):
    first = question(bus, "Which colour?")
    assert _reply(bus, "--to-request", RID, "-m", "blue") == 0, capsys.readouterr().err
    assert bus.valid_messages()[-1].meta["in_reply_to"] == first.id
    assert not pending(bus)


def test_a_reply_by_number_to_an_ordinary_question_goes_out_while_two_operator_questions_wait(bus, capsys):
    """The number picks an ordinary question that came after an answered operator question; the two operator questions
    that followed it are open, but the reply does not answer either of them, so it is not refused."""
    first = question(bus, "Which colour?")
    answer(bus, first)
    ordinary = bus.send(
        sender="worker", recipient="liaison", kind="question", body="Lunch at noon?", meta={"request_id": RID}
    )
    later = [question(bus, "Delete the folder?"), question(bus, "Which day?")]
    assert _reply(bus, "--to-request", RID, "-m", "yes, noon") == 0, capsys.readouterr().err
    assert bus.valid_messages()[-1].meta["in_reply_to"] == ordinary.id
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [q.id for q in later]


def test_a_review_result_by_number_after_the_needs_info_reply_goes_out(bus, capsys):
    """A marked review request: the reviewer asked for more information and got the reply. The number picks that
    reply, which is not an operator question, so the review result goes out although two operator questions wait."""
    review = bus.send(
        sender="worker",
        recipient="liaison",
        kind="review-request",
        body="Please review",
        meta={"request_id": RID, "needs_operator": "true"},
    )
    question(bus, "And the date?")
    needs_info = bus.send(
        sender="liaison",
        recipient="worker",
        kind="review-result",
        body="I need more information",
        meta={"request_id": RID, "status": "needs-info", "in_reply_to": review.id},
    )
    more = bus.send(
        sender="worker",
        recipient="liaison",
        kind="message",
        body="Here it is",
        meta={"request_id": RID, "in_reply_to": needs_info.id},
    )
    sent = _reply(bus, "--to-request", RID, "--kind", "review-result", "--meta", "status=rejected", "-m", "Not yet")
    assert sent == 0, capsys.readouterr().err
    assert bus.valid_messages()[-1].kind == "review-result"
    assert bus.valid_messages()[-1].meta["in_reply_to"] == more.id


def _op_state(store, agent, rid):
    rows = threads.derive_threads(store.valid_messages(), agent=agent, cursor="", closed_rids=set())
    return next(t for t in rows if t.request_id == rid).operator_state


@pytest.mark.parametrize("first_answered", [False, True], ids=["nobody-answered", "first-answered"])
def test_a_marked_task_to_two_people_is_answered_only_for_the_one_who_answered_their_own_copy(tmp_path, first_answered):
    store = Store(tmp_path)
    store.init(["lead", "a", "b"])
    copies = {
        who: store.send(
            sender="lead",
            recipient=who,
            kind="task",
            body="Decide",
            meta={"request_id": "t-1", "broadcast_id": "bc-1", "needs_operator": "true"},
        )
        for who in ("a", "b")
    }
    if first_answered:
        store.send(
            sender="a",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": "t-1", "status": "done", "in_reply_to": copies["a"].id},
        )
    assert _op_state(store, "a", "t-1") == ("answered" if first_answered else "pending")
    assert _op_state(store, "b", "t-1") == "pending"  # as on main: nobody answered b's own copy


@pytest.mark.parametrize(
    ("link", "expected"),
    [("later-question", "pending"), ("own-copy", "answered"), ("no-link", "answered")],
)
def test_a_final_answer_linked_to_a_later_question_does_not_answer_this_persons_task_copy(tmp_path, link, expected):
    """The final task answer closes the task, but it answers the operator question it names: an answer linked to a
    later marked question leaves this person's own marked task copy waiting, as for a single recipient on main."""
    store = Store(tmp_path)
    store.init(["lead", "a", "b"])
    copies = {
        who: store.send(
            sender="lead",
            recipient=who,
            kind="task",
            body="Decide",
            meta={"request_id": "t-1", "broadcast_id": "bc-1", "needs_operator": "true"},
        )
        for who in ("a", "b")
    }
    later = store.send(
        sender="lead",
        recipient="b",
        kind="question",
        body="And this?",
        meta={"request_id": "t-1", "needs_operator": "true"},
    )
    meta = {"request_id": "t-1", "status": "done"}
    if link != "no-link":
        meta["in_reply_to"] = later.id if link == "later-question" else copies["b"].id
    store.send(sender="b", recipient="lead", kind="task-response", body="done", meta=meta)
    assert _op_state(store, "b", "t-1") == expected
    assert _op_state(store, "a", "t-1") == "pending"  # nobody answered a's own copy


def test_a_marked_proposal_sent_to_oneself_waits_as_on_main(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "a"])
    store.send(
        sender="a", recipient="a", kind="proposal", body="Plan", meta={"request_id": "p-1", "needs_operator": "true"}
    )
    assert _op_state(store, "a", "p-1") == "pending"


TYPED_ANSWERS = [
    pytest.param("task", "task-response", "done", id="task"),
    pytest.param("proposal", "proposal-response", "accepted", id="proposal"),
    pytest.param("review-request", "review-result", "rejected", id="review-request"),
]


PLAIN_REPLY_FIRST = pytest.mark.parametrize("plain_reply_first", [False, True], ids=["at-once", "after-a-plain-reply"])


def _marked_request_and_a_later_question(bus, opener_kind, plain_reply_first=False):
    opener = bus.send(
        sender="worker",
        recipient="liaison",
        kind=opener_kind,
        body="Decide",
        meta={"request_id": RID, "needs_operator": "true"},
    )
    if plain_reply_first:
        answer(bus, opener)  # "still working": a plain reply leaves the marked request waiting
    return opener, question(bus, "And the date?")


@PLAIN_REPLY_FIRST
@pytest.mark.parametrize(("opener_kind", "response_kind", "status"), TYPED_ANSWERS)
def test_a_typed_answer_by_number_to_a_marked_request_goes_out_while_a_later_question_waits(
    bus, capsys, opener_kind, response_kind, status, plain_reply_first
):
    """The number picks the marked request, and its own kind's answer answers that request, not the later question:
    it is not refused as an ambiguous answer. The later question still waits for its own answer."""
    opener, later = _marked_request_and_a_later_question(bus, opener_kind, plain_reply_first)
    sent = _reply(bus, "--to-request", RID, "--kind", response_kind, "--meta", f"status={status}", "-m", "Decided")
    assert sent == 0, capsys.readouterr().err
    reply = bus.valid_messages()[-1]
    assert reply.kind == response_kind and reply.meta["in_reply_to"] == opener.id
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [later.id]


@PLAIN_REPLY_FIRST
@pytest.mark.parametrize(("opener_kind", "response_kind", "status"), TYPED_ANSWERS)
def test_a_plain_answer_by_number_between_a_marked_request_and_a_later_question_is_still_refused(
    bus, capsys, opener_kind, response_kind, status, plain_reply_first
):
    """The same two open items, but a plain answer: which of them it answers is not known, so it is refused."""
    opener, later = _marked_request_and_a_later_question(bus, opener_kind, plain_reply_first)
    sent = len(bus.valid_messages())
    assert _reply(bus, "--to-request", RID, "-m", "yes") == 2
    error = capsys.readouterr().err
    assert f"--to-id {opener.id}" in error and f"--to-id {later.id}" in error
    assert len(bus.valid_messages()) == sent
