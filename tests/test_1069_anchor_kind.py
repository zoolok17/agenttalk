import pytest

from agenttalk import threads
from test_1069_tagged_reask import RID, _ok, _openers, _tags, _task, _team, _thread


@pytest.mark.parametrize("view", ["lead", "alpha", "terminal", "reply"])
def test_idless_task_anchor_does_not_change_finished_request(tmp_path, capsys, view):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    opener = _openers(store, RID)[0]
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": opener.id, "status": "done"},
    )
    before = {seat: _thread(capsys, store.root, seat, RID) for seat in ("lead", "alpha")}
    assert threads.terminal_responses(store.valid_messages(), "lead")[RID][1].id == answer.id
    other = store.send(
        sender="lead",
        recipient="alpha",
        kind="task",
        body="other work",
        meta={"in_reply_to": opener.id, "work_item": "other", "stage": "read"},
    )
    assert "request_id" not in other.meta
    after = {seat: _thread(capsys, store.root, seat, RID) for seat in ("lead", "alpha")}
    if view in ("lead", "alpha"):
        assert after[view]["state"] == before[view]["state"]
        assert after[view].get("warning") == before[view].get("warning")
    elif view == "terminal":
        assert threads.terminal_responses(store.valid_messages(), "lead")[RID][1].id == answer.id
    store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="follow up",
        meta={"request_id": RID, "status": "done"},
    )


def test_untagged_untraceable_anchor_answer_refuses_same_id(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    note = store.send(sender="lead", recipient="alpha", kind="note", body="note", meta={"request_id": RID})
    answer = store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"in_reply_to": note.id, "status": "done"},
    )
    assert "request_id" not in answer.meta
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _task(capsys, store, RID, tags=[], body="again")
    assert rc == 2 and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("task-response", RID),
        ("review-result", RID),
        ("task", None),
        ("review-request", None),
        ("note", None),
        ("message", None),
        ("question", None),
        ("proposal", None),
    ],
)
def test_anchor_fallback_only_groups_supported_reply_kinds(kind, expected):
    from types import SimpleNamespace
    from agenttalk import tagged_reask

    opener = SimpleNamespace(id="opener", kind="task", meta={"request_id": RID})
    message = SimpleNamespace(id="anchored", kind=kind, meta={"in_reply_to": opener.id})
    assert tagged_reask.effective_request_id(message, {opener.id: opener}) == expected
    message.meta["request_id"] = "explicit"
    assert tagged_reask.effective_request_id(message, {opener.id: opener}) == "explicit"
