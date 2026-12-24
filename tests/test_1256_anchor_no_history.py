"""Avoid a history scan for ordinary numbered turns."""

import pytest

from agenttalk.store import Store
from agenttalk.wrapper.prompt import reply_needs_message_id


@pytest.mark.parametrize("mark", [None, False, "false"])
def test_ordinary_task_does_not_read_message_history(tmp_path, monkeypatch, mark):
    store = Store(tmp_path)
    store.init(["worker", "liaison"])
    meta = {"request_id": "task-1256"}
    if mark is not None:
        meta["needs_operator"] = mark
    message = store.send(sender="worker", recipient="liaison", kind="task", body="Work", meta=meta)
    reads = []
    original = store.valid_messages

    def count_reads():
        reads.append(1)
        return original()

    monkeypatch.setattr(store, "valid_messages", count_reads)
    record = {"id": message.id, "kind": message.kind, "meta": message.meta}
    assert reply_needs_message_id(store, "liaison", record) is False
    assert reads == []


@pytest.mark.parametrize("mark", [True, "TRUE"])
@pytest.mark.parametrize("count", [1, 2])
def test_marked_question_still_checks_history(tmp_path, monkeypatch, mark, count):
    store = Store(tmp_path)
    store.init(["worker", "liaison"])
    for _ in range(count):
        message = store.send(
            sender="worker",
            recipient="liaison",
            kind="question",
            body="Choose",
            meta={"request_id": "question-1256", "needs_operator": mark},
        )
    reads = []
    original = store.valid_messages

    def count_reads():
        reads.append(1)
        return original()

    monkeypatch.setattr(store, "valid_messages", count_reads)
    record = {"id": message.id, "kind": message.kind, "meta": message.meta}
    assert reply_needs_message_id(store, "liaison", record) is (count == 2)
    assert reads == [1]
