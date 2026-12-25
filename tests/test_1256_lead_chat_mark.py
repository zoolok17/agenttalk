"""#1256: the lead's chat on the dashboard reads the operator mark as the list of open decisions does, whatever form it
has. The chat shows a marked question under a request number that starts with "esc-" or under the chat's own number; a
question under any other number is still only in the list (left for later in #1256), and the chat shows only its latest
100 messages."""

import pytest

from agenttalk import web
from agenttalk.store import Store


@pytest.mark.parametrize("mark", [True, "TRUE", "True", "true"], ids=["boolean", "upper", "title", "lower"])
def test_the_lead_chat_shows_the_operator_question_it_lists(tmp_path, mark):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_operator_facing("beta")
    question = store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="Need a decision",
        meta={"request_id": "esc-check", "needs_operator": mark},
    )
    pending = web._lead_chat_pending_decisions(store, operator="beta", lead="alpha")
    assert [item["request_id"] for item in pending] == ["esc-check"]
    chat = web._lead_chat_messages(store, request_id="chat-other", operator="beta", lead="alpha", limit=100)
    assert [item["id"] for item in chat] == [question.id]


@pytest.mark.parametrize("mark", [False, "false", "yes", None], ids=["boolean", "text", "other-word", "absent"])
def test_a_question_without_the_mark_is_neither_listed_nor_in_the_chat(tmp_path, mark):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_operator_facing("beta")
    meta = {"request_id": "esc-check"} if mark is None else {"request_id": "esc-check", "needs_operator": mark}
    store.send(sender="alpha", recipient="beta", kind="question", body="Ordinary", meta=meta)
    assert web._lead_chat_pending_decisions(store, operator="beta", lead="alpha") == []
    assert web._lead_chat_messages(store, request_id="chat-other", operator="beta", lead="alpha", limit=100) == []
