"""#1386: a request sent again under its old number."""

import pytest
from _wrap_loop import run_wrapped_loop

from agenttalk import cli, threads
from agenttalk.store import Store

RID = "r-1"
FINAL = {
    "question": ("message", {}),
    "task": ("task-response", {"status": "done", "verdict": "done"}),
    "review-request": ("review-result", {"status": "approved"}),
    "proposal": ("proposal-response", {"status": "accepted"}),
}


def team(root, *members):
    store = Store(root)
    store.init(["alpha", *members])
    return store


def say(store, sender, recipient, kind, **meta):
    return store.send(sender=sender, recipient=recipient, kind=kind, body="x", meta={"request_id": RID, **meta})


def reply(store, kind, **meta):
    return say(store, "beta", "alpha", kind, **meta)


def state(store, agent):
    rows = threads.derive_threads(store.valid_messages(), agent=agent, cursor=store.cursor(agent))
    return next(t for t in rows if t.request_id == RID)


def turns(store, in_turn=lambda record: None):
    """Hand beta every waiting message the way ``wrap`` does; ``in_turn`` is what the agent does with each."""
    def drive(record):
        in_turn(record)
        return True

    run_wrapped_loop(store, "beta", drive, max_polls=8)


def notes(store):
    """The messages a missing-answer note was sent for, oldest first."""
    return [m.meta["missing_answer_message_id"] for m in store.messages_for("alpha")
            if (m.meta or {}).get("missing_answer_request_id")]


@pytest.mark.parametrize("again", ["review-request", "message"])
def test_a_review_sent_again_after_needs_info_is_the_reviewers_move(tmp_path, again):
    store = team(tmp_path, "beta")
    say(store, "alpha", "beta", "review-request")
    reply(store, "review-result", status="needs-info")
    say(store, "alpha", "beta", again)

    assert state(store, "beta").state in ("reply-waiting", "owed-inbound")
    assert state(store, "beta").next_owner == "beta"
    reply(store, "review-result", status="approved")
    assert RID in threads.terminal_responses(store.valid_messages(), "alpha")


def test_a_group_review_sent_again_is_that_reviewers_move(tmp_path, capsys):
    store = team(tmp_path, "beta", "gamma")
    store.set_role("alpha", "lead")
    assert cli.main(["--root", str(tmp_path), "broadcast", "--from", "alpha", "--all", "--kind", "review-request",
                     "--meta", f"request_id={RID}", "-m", "x", "--force", "--quiet"]) == 0
    reply(store, "review-result", status="needs-info")
    assert state(store, "alpha").waiting_on_sender == ["beta"]

    say(store, "alpha", "beta", "review-request")

    assert state(store, "alpha").waiting_on_sender == []
    assert state(store, "alpha").pending == ["beta", "gamma"]


@pytest.mark.parametrize("kind", sorted(FINAL))
def test_an_unanswered_turn_after_the_request_was_sent_again_is_reported_once(tmp_path, kind):
    store = team(tmp_path, "beta")
    say(store, "alpha", "beta", kind)
    answer_kind, answer_meta = FINAL[kind]
    turns(store, lambda record: reply(store, answer_kind, **answer_meta))
    again = say(store, "alpha", "beta", kind)

    turns(store)

    assert notes(store) == [again.id]


@pytest.mark.parametrize("again", ["review-request", "message"])
def test_an_unanswered_turn_after_needs_info_is_reported_once(tmp_path, again):
    store = team(tmp_path, "beta")
    say(store, "alpha", "beta", "review-request")
    turns(store, lambda record: reply(store, "review-result", status="needs-info"))
    sent = say(store, "alpha", "beta", again)

    turns(store)

    # a plain message is no request: the wrapper never reported a turn for one, and still does not
    assert notes(store) == ([sent.id] if again == "review-request" else [])


@pytest.mark.parametrize("kind", sorted(FINAL))
def test_an_answered_second_copy_is_not_reported(tmp_path, kind):
    store = team(tmp_path, "beta")
    say(store, "alpha", "beta", kind)
    answer_kind, answer_meta = FINAL[kind]
    turns(store, lambda record: reply(store, answer_kind, **answer_meta))
    say(store, "alpha", "beta", kind)

    turns(store, lambda record: reply(store, answer_kind, **answer_meta))

    assert notes(store) == []


def test_a_newer_copy_already_waiting_keeps_the_earlier_turn_silent(tmp_path):
    """The first turn cannot tell what the newer copy will bring, so only that copy's own turn reports."""
    store = team(tmp_path, "beta")
    say(store, "alpha", "beta", "question")
    reply(store, "message")
    say(store, "alpha", "beta", "question")
    reply(store, "message")
    last = say(store, "alpha", "beta", "question")

    turns(store)

    assert notes(store) == [last.id]


@pytest.mark.parametrize("by", ["send", "reply"])
@pytest.mark.parametrize("again", ["message", "review-request"])
def test_an_answered_question_under_a_reviews_number_is_not_reported(tmp_path, again, by):
    """The review is still open; the turn was for the question, so the note must not name it."""
    store = team(tmp_path, "beta")
    say(store, "alpha", "beta", "review-request")
    turns(store, lambda record: reply(store, "review-result", status="needs-info"))
    say(store, "alpha", "beta", again)
    turns(store)
    question = say(store, "alpha", "beta", "question")
    how = ["--meta", f"request_id={RID}"] if by == "send" else ["--to-id", question.id]
    head = [by, "--from", "beta", "--to", "alpha"] if by == "send" else [by, "--from", "beta"]

    turns(store, lambda record: cli.main(
        ["--root", str(tmp_path), *head, "--kind", "message", *how, "-m", "yes", "--quiet"]))

    assert question.id not in notes(store)


def test_a_question_sent_back_is_not_reported_when_the_askers_turn_ends(tmp_path):
    store = team(tmp_path, "beta")
    say(store, "beta", "alpha", "question")
    say(store, "alpha", "beta", "question")  # alpha asks back

    turns(store)

    assert notes(store) == []


@pytest.mark.parametrize("again", ["alpha", "gamma"])
def test_two_askers_under_one_number_are_each_told(tmp_path, again):
    store = team(tmp_path, "beta", "gamma")
    for asker in ("alpha", "gamma"):
        say(store, asker, "beta", "question")
        turns(store, lambda record: say(store, "beta", record["from"], "message"))
    question = say(store, again, "beta", "question")

    turns(store)

    assert [(m.recipient, m.meta["missing_answer_message_id"]) for m in store.valid_messages()
            if m.kind == "note"] == [(again, question.id)]
