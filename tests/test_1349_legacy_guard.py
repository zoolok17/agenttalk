"""Unmarked review histories retain their original reading."""

from agenttalk import cli, lead_relay, threads
from agenttalk.store import Store


def test_old_group_review_retains_rows_result_and_compaction(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol", "dave"])
    store.set_role("alice", "lead")
    declaration = store.send(sender="dave", recipient="alice", body="waiting", meta={"waiting_on": "rev-old"})
    metadata = {"request_id": "rev-old", "broadcast_id": "rev-old", "audience_kind": "group",
                "audience_resolved": "bob,carol", "batch_total": "2"}
    for recipient in ("bob", "carol"):
        store.send(sender="alice", recipient=recipient, kind="review-request", body="review", meta=metadata)
    answer = store.send(sender="bob", recipient="alice", kind="review-result", body="approved",
                        meta={"request_id": "rev-old", "status": "approved"})
    last = store.send(sender="alice", recipient="dave", body="marker")
    for person in ("alice", "bob", "carol", "dave"):
        store.set_cursor(person, last.id)
    messages = store.valid_messages()
    assert not [r for r in threads.derive_threads(messages, agent="carol", cursor=last.id) if r.request_id == "rev-old"]
    (row,) = [r for r in threads.derive_threads(messages, agent="alice", cursor=last.id) if r.request_id == "rev-old"]
    assert row.state == "closed" and row.peer == "bob"
    assert threads.terminal_responses(messages, "alice")["rev-old"][1].id == answer.id
    assert lead_relay.protected_floor(messages) == declaration.id
    assert cli._compute_keep_floor(store, store.load_config(), keep_count=0, keep_age_days=0)[0] == declaration.id


def test_manual_send_fanout_remains_unmarked_and_first_recipient_owes(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    for recipient in ("bob", "carol"):
        assert cli.main(["--root", str(tmp_path), "send", "--from", "alice", "--to", recipient,
                         "--kind", "review-request", "--meta", "request_id=manual-1349",
                         "--meta", "broadcast_id=manual-1349", "--meta", "audience_kind=group",
                         "--meta", "audience_resolved=bob,carol", "--meta", "batch_total=2",
                         "-m", "review", "--quiet"]) == 0
    messages = store.valid_messages()
    assert len(messages) == 2 and all("owed_by" not in m.meta for m in messages)
    bob = threads.derive_threads(messages, agent="bob", cursor="")
    carol = threads.derive_threads(messages, agent="carol", cursor="")
    assert [(r.request_id, r.state) for r in bob] == [("manual-1349", "owed-inbound")]
    assert carol == []
