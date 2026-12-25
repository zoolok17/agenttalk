"""Finished work must not indefinitely hold back a large store."""

import json
from datetime import datetime, timezone

import pytest

from agenttalk import cli
from agenttalk.store import Message, Store


@pytest.mark.parametrize("scenario", ["repeated_tasks", "unlinked_reviews"])
def test_finished_large_store_is_compacted(tmp_path, scenario):
    store = Store(tmp_path)
    store.init(["alice", "carol"])
    index = 0

    def write(kind="note", sender="alice", recipient="carol", meta=None):
        nonlocal index
        ident = f"20200101-000000-{index:06d}-aaaa"
        index += 1
        msg = Message(id=ident, ts="2020-01-01T00:00:00+00:00", sender=sender,
                      recipient=recipient, kind=kind, body="work", meta=meta or {})
        (store.messages_dir / f"{ident}.json").write_text(json.dumps(msg.to_dict()), encoding="utf-8")
        return msg

    for _ in range(250):
        write()
    for number in range(100):
        rid = f"work-{number}"
        if scenario == "repeated_tasks":
            first = write("task", meta={"request_id": rid})
            last = write("task", meta={"request_id": rid}) if number < 2 else first
            write("task-response", "carol", "alice", {"request_id": rid, "in_reply_to": last.id, "status": "done"})
        else:
            for _ in range(2):
                write("review-request", meta={"request_id": rid})
                write("review-result", "carol", "alice", {"request_id": rid, "status": "rejected"})
    while index < 4000:
        tail = write()
    for agent in ("alice", "carol"):
        store.set_cursor(agent, tail.id)
    assert len(store.valid_messages()) == 4000
    result = cli._run_compaction(store, store.load_config(), keep_count=0, keep_age_days=0,
                                 dry_run=False, now=datetime(2100, 1, 1, tzinfo=timezone.utc))
    assert len(result["archived"]) == 3999
    assert len(store.valid_messages()) == 1
