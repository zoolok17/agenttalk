import pytest

from agenttalk import tagged_reask, threads
from test_1069_tagged_reask import RID, _item, _ok, _openers, _seed_reask, _tags, _task, _team, _thread
from test_1069_terminal_reask import answer


@pytest.mark.parametrize("meta", [{"status": "done"}, {"verdict": "GO"}])
@pytest.mark.parametrize("indirect", [False, True, "message"])
def test_anchor_only_completion_refuses_reask(tmp_path, capsys, meta, indirect):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    opener = _openers(store, RID)[0]
    anchor = opener
    if indirect == "message":
        anchor = store.send(
            sender="alpha",
            recipient="lead",
            kind="message",
            body="clarification",
            meta={"request_id": RID, "in_reply_to": opener.id},
        )
    elif indirect:
        anchor = store.send(
            sender="alpha",
            recipient="lead",
            kind="task-response",
            body="accepted",
            meta={"request_id": RID, "in_reply_to": opener.id, "status": "accepted"},
        )
    reply = store.send(
        sender="alpha", recipient="lead", kind="task-response", body="finished", meta={"in_reply_to": anchor.id, **meta}
    )
    assert "request_id" not in reply.meta
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _task(capsys, store, RID, tags=_tags(stage="read"), body="again")
    assert rc == 2 and "completed" in err and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before


@pytest.mark.parametrize("meta", [{"status": "done"}, {"verdict": "GO"}])
@pytest.mark.parametrize("indirect", [False, True, "message"])
def test_legacy_anchor_only_completion_warns_readers_and_next_reply(tmp_path, capsys, meta, indirect):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    opener = _openers(store, RID)[0]
    anchor = opener
    if indirect == "message":
        anchor = store.send(
            sender="alpha",
            recipient="lead",
            kind="message",
            body="clarification",
            meta={"request_id": RID, "in_reply_to": opener.id},
        )
    elif indirect:
        anchor = store.send(
            sender="alpha",
            recipient="lead",
            kind="task-response",
            body="accepted",
            meta={"request_id": RID, "in_reply_to": opener.id, "status": "accepted"},
        )
    reply = store.send(
        sender="alpha", recipient="lead", kind="task-response", body="finished", meta={"in_reply_to": anchor.id, **meta}
    )
    reask = _seed_reask(store, opener)
    messages = store.valid_messages()
    assert {opener.id, reply.id, reask.id} <= set(tagged_reask.ambiguous(messages))
    assert "ambiguous tagged re-ask" in _thread(capsys, store.root, "alpha", RID)["warning"]
    assert RID not in threads.terminal_responses(messages, "lead")
    item = _item(store)
    assert item["workflow_column"] == "unknown"
    assert {opener.id, reply.id, reask.id} <= set(item["evidence"])
    rc, _, err = answer(capsys, store, "verdict=GO")
    assert rc == 2 and "ambiguous tagged re-ask" in err


def test_untagged_reask_still_follows_anchor_only_intermediate(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    opener = _openers(store, RID)[0]
    intermediate = store.send(
        sender="alpha", recipient="lead", kind="message", body="clarification", meta={"in_reply_to": opener.id}
    )
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": intermediate.id, "status": "done"},
    )
    _ok(_task(capsys, store, RID, tags=[], body="again"))


def test_anchor_only_answer_without_reask_keeps_board_and_thread_views(tmp_path, capsys):
    from test_1069_tagged_reask import _obligations, _state

    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    opener = _openers(store, RID)[0]
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="finished",
        meta={"in_reply_to": opener.id, "verdict": "GO"},
    )
    assert _obligations(store, RID)[0]["state"] == "done"
    assert _state(store, "lead", RID) == "open-outbound"
    assert _state(store, "alpha", RID) == "owed-inbound"
    assert not _thread(capsys, store.root, "alpha", RID).get("warning")


def test_locked_reply_guard_finds_anchor_only_answer(tmp_path, capsys, monkeypatch):
    from agenttalk import work_tags

    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    opener = _openers(store, RID)[0]
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"in_reply_to": opener.id, "status": "done"},
    )
    _seed_reask(store, opener)
    before = [m.id for m in store.valid_messages()]
    monkeypatch.setattr(work_tags, "normalize", lambda store, sender, recipient, kind, meta, **_: meta)
    with pytest.raises(tagged_reask.TaggedReaskRefused, match="ambiguous tagged re-ask"):
        store.send(
            sender="alpha",
            recipient="lead",
            kind="task-response",
            body="again",
            meta={"request_id": RID, "status": "done"},
        )
    assert [m.id for m in store.valid_messages()] == before


def test_reply_through_an_idless_anchor_remains_unresolved(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    opener = _openers(store, RID)[0]
    intermediate = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="accepted",
        meta={"in_reply_to": opener.id, "status": "accepted"},
    )
    reply = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"in_reply_to": intermediate.id, "status": "done"},
    )
    assert "request_id" not in intermediate.meta and "request_id" not in reply.meta
    item = _item(store)
    assert item["workflow_column"] == "unknown" and reply.id in item["evidence"]
