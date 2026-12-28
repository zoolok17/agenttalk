"""Clean-up after a question was asked back (#1165): a finished conversation is released, an unfinished one is kept.

Every case is one row of the table: a kind of request from ``lead`` to ``alpha`` (the group question goes to
``alpha`` and ``beta``), and what was said after it. ``alpha`` always asks back first."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from agenttalk import cli, threads
from agenttalk import store as store_module
from agenttalk.store import Store

RID = "R"
AGENTS = ("lead", "alpha", "beta")
# kind of request -> the arguments of alpha's last answer to it
KINDS = {
    "question": ("--kind", "message"),
    "task": ("--kind", "task-response", "--meta", "status=done"),
    "review-request": ("--kind", "review-result", "--meta", "status=rejected"),
    "proposal": ("--kind", "proposal-response", "--meta", "status=accepted"),
    "group question": ("--kind", "message"),
}
# what happened -> whether clean-up must still keep the conversation
STORIES = {
    "answered by the number": False,
    "answered by the message id": False,
    "asked back twice": False,
    "asked back with send, no reply link": False,
    "asked back, the asker is silent": True,
    "the asker answered, no last answer": True,
    "the last answer is unread": True,
    "a second request is not answered": True,
}


def _run(store: Store, *argv: str) -> None:
    assert cli.main(["--root", str(store.root), *argv]) == 0


def _reply(store: Store, who: str, *argv: str) -> str:
    _run(store, "reply", "--from", who, *argv, "-m", f"from {who}", "--quiet")
    return store.valid_messages()[-1].id


def _read(store: Store, *agents: str) -> None:
    for who in agents or AGENTS:
        store.set_cursor(who, store.valid_messages()[-1].id)


def _open(store: Store, kind: str) -> str:
    if kind == "group question":
        _run(store, "broadcast", "--from", "lead", "--to-group", "pair", "--kind", "question",
             "--meta", f"request_id={RID}", "-m", "Which size?", "--quiet")
        _read(store)
        _reply(store, "beta", "--to-request", RID)
    else:
        store.send(sender="lead", recipient="alpha", kind=kind, body="Which size?", meta={"request_id": RID})
    _read(store)
    return store.valid_messages()[0].id


def _ask_back(store: Store, *, linked: bool = True) -> str:
    """alpha asks back and lead answers; the id of that answer."""
    if linked:
        _reply(store, "alpha", "--to-request", RID, "--kind", "question")
    else:
        store.send(sender="alpha", recipient="lead", kind="question", body="Of what?", meta={"request_id": RID})
    _read(store)
    answer = _reply(store, "lead", "--to-request", RID)
    _read(store)
    return answer


def _ask_again(store: Store, kind: str, *, group: bool) -> None:
    """lead asks alpha a second thing under the same number."""
    def send() -> None:
        store.send(sender="lead", recipient="alpha", kind=kind, body="And the colour?", meta={"request_id": RID})

    if not group:
        send()
        return
    # #1132 refuses this send now. A record written by an older version can still hold such a question.
    with pytest.raises(store_module.AnsweredGroupQuestionRefused):
        send()
    with pytest.MonkeyPatch.context() as older:
        older.setattr(store_module, "_fresh_request_ids", {RID})
        send()


def play(store: Store, kind: str, story: str) -> str:
    """Make the conversation of one row and return the id of its first message."""
    store.init(list(AGENTS))
    store.set_role("lead", "lead")
    store.set_group("pair", ["alpha", "beta"])
    first = _open(store, kind)
    linked = story != "asked back with send, no reply link"
    if story == "asked back, the asker is silent":
        _reply(store, "alpha", "--to-request", RID, "--kind", "question")
        _read(store)
        return first
    answer = _ask_back(store, linked=linked)
    if story == "asked back twice":
        answer = _ask_back(store)
    if story == "the asker answered, no last answer":
        return first
    target = ("--to-id", answer) if story == "answered by the message id" else ("--to-request", RID)
    _reply(store, "alpha", *target, *KINDS[kind])
    if story == "the last answer is unread":
        _read(store, "alpha", "beta")
        return first
    _read(store)
    if story == "a second request is not answered":
        again = "question" if kind == "group question" else kind
        _ask_again(store, again, group=kind == "group question")
        _read(store)
    return first


def what_is_shown_and_kept(store: Store) -> tuple[dict[str, str], str | None, str | None]:
    """Each agent's `threads` state, the message clean-up's thread line starts at, and the reason it prints."""
    messages = store.valid_messages()
    states = {who: "/".join(row.state for row in threads.derive_threads(messages, agent=who, cursor=store.cursor(who))
                            if row.request_id == RID) for who in AGENTS}
    details: dict = {}
    _, _, parts = cli._compute_keep_floor(store, store.load_config(), keep_count=0, keep_age_days=0,
                                          now=datetime.now(timezone.utc) + timedelta(hours=1), details=details)
    floor = parts["thread"]
    return states, floor, cli._held_request(floor, details)["text"] if floor else None


@pytest.mark.parametrize("story", STORIES)
@pytest.mark.parametrize("kind", KINDS)
def test_clean_up_after_a_question_asked_back(tmp_path, kind, story):
    store = Store(tmp_path)
    first = play(store, kind, story)
    states, floor, why = what_is_shown_and_kept(store)

    if STORIES[story]:
        assert floor == first, (states, why)  # the whole conversation, from its first message
    else:
        assert floor is None, (states, why)
        assert set(states.values()) <= {"closed", ""}, states
