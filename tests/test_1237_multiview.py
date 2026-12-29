from datetime import datetime, timezone

from agenttalk import cli, coordination_stall, deadman, lead_loop_cadence, threads, web
from agenttalk.store import CursorUnreadable, Store


def test_a_bad_position_does_not_hide_work_in_team_views(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    message = store.send(sender="alpha", recipient="beta", kind="question", body="work", meta={"request_id": "rq"})
    original = store.cursor

    def cursor(agent):
        if agent == "beta":
            raise CursorUnreadable(store.state_dir / "beta.cursor", "locked", busy=True)
        return original(agent)

    monkeypatch.setattr(store, "cursor", cursor)
    messages = store.valid_messages()
    now = datetime(2100, 1, 1, tzinfo=timezone.utc)
    agents = {a["name"]: a for a in web._agent_entries(store, store.load_config(), messages, "lead")}
    assert agents["beta"]["cursor_error"] and agents["beta"]["unread_messages"] >= 1
    assert {"alpha", "beta", "lead"} <= agents.keys()
    assert "rq" in repr(web._derive_root_thread_sets(store, messages, ["alpha", "beta", "lead"], "lead").active)
    assert "rq" in repr(coordination_stall._thread_rows(store, messages, "beta", now))
    code, report = deadman.check(store, threshold_seconds=1, now=now)
    assert report["counts"]["errors"] == 0, (code, report)
    assert "rq" in repr(report["buckets"])
    cadence = lead_loop_cadence.build_cadence_snapshot(store, "beta", now_epoch=now.timestamp())
    assert "rq" in repr(cadence["threads"])
    assert isinstance(cli._thread_warnings(store, store.load_config(), valid_msgs=messages), list)
    assert message.id in {m.id for m in messages}


def test_operator_question_is_not_hidden_when_lead_position_is_unreadable(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "lead"])
    store.set_operator_facing("lead")
    store.send(
        sender="alpha",
        recipient="lead",
        kind="question",
        body="please decide",
        meta={"request_id": "rq-operator", "needs_operator": True},
    )
    original = store.cursor

    def cursor(agent):
        if agent == "lead":
            raise CursorUnreadable(store.state_dir / "lead.cursor", "locked", busy=True)
        return original(agent)

    monkeypatch.setattr(store, "cursor", cursor)
    assert "rq-operator" in repr(threads.pending_operator_questions(store, store.valid_messages()))
