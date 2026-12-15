import json

import pytest

from agenttalk import tagged_reask, threads
from test_1069_tagged_reask import RID, _ok, _openers, _tags, _task, _team


def _chain(store, anchor, hops):
    for index in range(hops):
        anchor = store.send(
            sender="alpha",
            recipient="lead",
            kind="note" if index % 2 == 0 else "message",
            body="clarification",
            meta={"in_reply_to": anchor.id},
        )
    return anchor


def _finish(store, anchor):
    return store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": anchor.id, "status": "done"},
    )


@pytest.mark.parametrize("hops", [2, 3])
def test_linked_untagged_clarifications_allow_reask(tmp_path, capsys, hops):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    opener = _openers(store, RID)[0]
    last = _chain(store, opener, hops)
    final = _finish(store, last)
    messages = store.valid_messages()
    assert last.id not in {m.id for m in tagged_reask.grouped_history(messages)[RID]}
    assert threads.terminal_responses(messages, "lead")[RID][1].id == final.id
    _ok(_task(capsys, store, RID, tags=[], body="again"))


def test_bridge_is_independent_of_history_order(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    opener = _openers(store, RID)[0]
    _finish(store, _chain(store, opener, 3))
    history = list(reversed(store.valid_messages()))
    tagged_reask.refuse(store, store.load_config(), "lead", {"alpha"}, {"request_id": RID}, history=history)


def test_chain_from_other_request_remains_untraceable(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    _ok(_task(capsys, store, "other-request", to="beta", tags=[]))
    other = _openers(store, "other-request")[0]
    _finish(store, _chain(store, other, 2))
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _task(capsys, store, RID, tags=[], body="again")
    assert rc == 2 and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before


def test_tagged_finished_task_still_refuses_reask(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=_tags(stage="read")))
    opener = _openers(store, RID)[0]
    _chain(store, opener, 3)
    _finish(store, opener)
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _task(capsys, store, RID, tags=_tags(stage="read"), body="again")
    assert rc == 2 and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before


def test_cyclic_clarifications_remain_untraceable(tmp_path, capsys):
    store = _team(tmp_path)
    _ok(_task(capsys, store, RID, tags=[]))
    opener = _openers(store, RID)[0]
    first = _chain(store, opener, 1)
    second = _chain(store, first, 1)
    path = store.messages_dir / f"{first.id}.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["meta"]["in_reply_to"] = second.id
    payload["meta"]["request_id"] = RID
    path.write_text(json.dumps(payload), encoding="utf-8")
    _finish(store, second)
    before = [m.id for m in store.valid_messages()]
    rc, _, err = _task(capsys, store, RID, tags=[], body="again")
    assert rc == 2 and "fresh request id" in err
    assert [m.id for m in store.valid_messages()] == before
