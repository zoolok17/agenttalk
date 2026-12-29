from datetime import datetime, timedelta, timezone
import json

from agenttalk import cli, coordination_stall, deadman, doctor, lead_loop_cadence, threads, web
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


def _unreadable_cursor(monkeypatch, store, target):
    original = store.cursor

    def cursor(agent):
        if agent == target:
            raise CursorUnreadable(store.state_dir / f"{agent}.cursor", "locked", busy=True)
        return original(agent)

    monkeypatch.setattr(store, "cursor", cursor)


def test_unreadable_cursor_does_not_hide_usage_park(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="work")
    attempts = store.dead_letter_attempts("beta")
    attempts["messages"][message.id] = {"park_state": "parked", "limit_window": "five_hour"}
    store._write_attempts("beta", attempts)
    assert store.usage_limit_park_view("beta") is not None
    _unreadable_cursor(monkeypatch, store, "beta")
    assert store.usage_limit_park_view("beta") is not None


def test_unreadable_lead_cursor_does_not_hide_open_work_from_doctor(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "lead"])
    store.set_role("lead", "lead")
    store.send(sender="alpha", recipient="lead", kind="question", body="work", meta={"request_id": "rq"})
    _unreadable_cursor(monkeypatch, store, "lead")
    result = doctor._check_lead_unarmed(store)
    assert result is not None and result.data["legacy"][0]["open_work"] >= 1


def test_unreadable_cursor_does_not_hide_stale_lead_task_from_doctor(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.set_role("alpha", "lead")
    message = store.send(sender="alpha", recipient="beta", kind="task", body="work", meta={"request_id": "rq"})
    path = store.messages_dir / f"{message.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["ts"] = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    path.write_text(json.dumps(data), encoding="utf-8")
    _unreadable_cursor(monkeypatch, store, "alpha")
    result = doctor._check_declined_lead_tasks(store)
    assert result is not None and result.data["stale"][0]["request_id"] == "rq"
