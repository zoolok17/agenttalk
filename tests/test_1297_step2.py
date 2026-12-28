import json
from pathlib import Path

import pytest

from agenttalk.wrapper import loop, run, session
from agenttalk import reply_transport
from test_1258_allowance_stop_waits import SEAT, Steps, _gate, _store
from test_1297_provider_connection import events
from test_usage_park_loop import T0


@pytest.fixture(autouse=True)
def no_process_query(monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")


@pytest.mark.parametrize("kind", ["task", "review-request"])
def test_claude_connection_result_parks_task_or_review(tmp_path, kind):
    store = _store(tmp_path)
    drive = run.make_drive(
        store,
        SEAT,
        "claude",
        session.SessionState(cli="claude", claude_session_id="sid"),
        ["claude"],
        spawn=lambda *_: [json.dumps(e) for e in events("claude")],
        clock=lambda: 0,
        render=False,
        usage_limit_park=True,
    )
    result = drive({"id": "m1", "from": "alpha", "kind": kind, "body": "work"})
    assert result.limit_fact == "outage"
    assert result.limit_detail == "connection"


@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("kind", ["task", "review-request"])
def test_connection_outage_has_three_starts_across_wrapper_restarts(tmp_path, kind, gate):
    store = _store(tmp_path)
    message = store.send(sender="alpha", recipient=SEAT, kind=kind, body="work", meta={"request_id": "rq-step2"})
    clock = Steps(T0, step=60)
    starts, notices = [], []

    def drive(record):
        starts.append(clock.now() - T0)
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            limit_fact="outage",
            limit_detail="connection",
            limit_provider="claude",
        )

    for index, elapsed in enumerate((0, 899, 900, 4499, 4500, 7200)):
        clock.t = T0 + elapsed
        generation = f"g{index}"
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, generation) if gate else None,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation=generation,
            usage_limit_park=True,
            on_escalate=lambda info: notices.append(info) or True,
        )
    assert starts == [0, 900, 4500]
    assert store.cursor(SEAT) >= message.id
    assert len(notices) == 1


@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("kind", ["task", "review-request"])
def test_withdrawal_during_connection_wait_does_not_start_again(tmp_path, kind, gate):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind=kind, body="work", meta={"request_id": "rq-stop"})
    clock = Steps(T0, step=60)
    calls = []

    def drive(record):
        calls.append(record["id"])
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            limit_fact="outage",
            limit_detail="connection",
            limit_provider="claude",
        )

    def tick():
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, "gen") if gate else None,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation="gen",
            usage_limit_park=True,
        )

    tick()
    store.send(sender="alpha", recipient=SEAT, kind="rescind", body="stop", meta={"request_id": "rq-stop"})
    clock.t = T0 + 900
    tick()
    assert calls == [msg.id]
    assert store.cursor(SEAT) >= msg.id


@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("kind", ["task", "review-request"])
def test_response_sent_before_connection_failure_is_not_sent_twice(tmp_path, kind, gate):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind=kind, body="work", meta={"request_id": "rq-sent"})
    clock = Steps(T0, step=60)
    calls = []

    def drive(record):
        calls.append(record["id"])
        store.send(
            sender=SEAT,
            recipient="alpha",
            kind="task-response" if kind == "task" else "review-result",
            body="answer",
            meta={"request_id": "rq-sent", "in_reply_to": msg.id, "status": "done" if kind == "task" else "rejected"},
        )
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            limit_fact="outage",
            limit_detail="connection",
            limit_provider="claude",
        )

    for elapsed in (0, 900, 4500):
        clock.t = T0 + elapsed
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, "gen") if gate else None,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation="gen",
            usage_limit_park=True,
        )
    answers = [m for m in store.valid_messages() if m.kind in ("task-response", "review-result")]
    assert calls == [msg.id]
    assert len(answers) == 1


@pytest.mark.parametrize("gate", [False, True])
@pytest.mark.parametrize("kind", ["task", "review-request"])
def test_connection_wait_keeps_draft_and_saved_work_without_duplicate_answer(tmp_path, kind, gate):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind=kind, body="original work", meta={"request_id": "rq-draft"})
    clock = Steps(T0, step=60)
    paths, bodies = [], []
    artifact = tmp_path / "saved-work.txt"
    connection = run.make_drive(
        store,
        SEAT,
        "claude",
        session.SessionState(cli="claude", claude_session_id="sid"),
        ["claude"],
        spawn=lambda *_: [json.dumps(e) for e in events("claude")],
        clock=lambda: 0,
        render=False,
        usage_limit_park=True,
    )

    def drive(record):
        bodies.append(record["body"])
        draft = Path(record["reply_draft"]["path"]) if kind == "task" else tmp_path / "review-draft.md"
        paths.append(draft)
        if len(bodies) == 1:
            artifact.write_text("kept work", encoding="utf-8")
            draft.write_text("saved draft", encoding="utf-8")
            return connection(record)
        assert artifact.read_text(encoding="utf-8") == "kept work"
        kept = list(draft.parent.glob(f"{msg.id}.earlier*.md")) if kind == "task" else [draft]
        assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "saved draft"
        if kind == "task":
            draft.write_text("final answer", encoding="utf-8")
        else:
            store.send(
                sender=SEAT,
                recipient="alpha",
                kind="review-result",
                body="final answer",
                meta={"request_id": "rq-draft", "status": "needs-info"},
            )
        return True

    for elapsed in (0, 900):
        clock.t = T0 + elapsed
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, "gen") if gate else None,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation="gen",
            usage_limit_park=True,
        )
        if elapsed == 0:
            assert (store.attempt_record(SEAT, msg.id) or {}).get("park_detail") == "connection"
    answers = [m for m in store.valid_messages() if m.kind in ("task-response", "review-result")]
    assert len(paths) == 2 and bodies == ["original work", "original work"]
    assert len(answers) == 1 and answers[0].body == "final answer"
    assert store.cursor(SEAT) >= msg.id


@pytest.mark.parametrize("gate", [False, True])
def test_one_shot_connection_failure_returns_without_outage_record(tmp_path, gate):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "rq-once"})
    real = run.make_drive(
        store,
        SEAT,
        "claude",
        session.SessionState(cli="claude", claude_session_id="sid"),
        ["claude"],
        spawn=lambda *_: [json.dumps(e) for e in events("claude")],
        clock=lambda: 0,
        render=False,
        usage_limit_park=True,
    )
    facts = []

    def drive(record):
        result = real(record)
        facts.append(result.limit_detail)
        return result

    assert (
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, "gen") if gate else None,
            clock=lambda: 0,
            sleep=lambda _: None,
            only_request_id="rq-once",
            max_polls=1,
            usage_limit_park=True,
        )
        == 0
    )
    assert facts == ["connection"]
    assert store.attempt_record(SEAT, msg.id) is None
    assert not store.dead_letter_attempts(SEAT).get("provider_outage")


@pytest.mark.parametrize("gate", [False, True])
def test_usage_wait_does_not_lose_connection_deadline_or_wake_early(tmp_path, gate):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "rq-mixed"})
    clock = Steps(T0, step=60)
    starts = []
    real = run.make_drive(
        store,
        SEAT,
        "claude",
        session.SessionState(cli="claude", claude_session_id="sid"),
        ["claude"],
        spawn=lambda *_: [json.dumps(e) for e in events("claude")],
        clock=lambda: 0,
        render=False,
        usage_limit_park=True,
    )

    def drive(record):
        starts.append(clock.now() - T0)
        if len(starts) == 2:
            return loop.DriveOutcome(
                ok=False,
                failure_class=loop.CLASS_INFRA,
                limit_fact="usage_limit",
                limit_provider="claude",
                limit_window="five_hour",
                limit_reset_epoch=int(T0 + 10800),
            )
        return real(record)

    for elapsed in (0, 900, 7200, 10831):
        clock.t = T0 + elapsed
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, "gen") if gate else None,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation="gen",
            usage_limit_park=True,
        )
        if elapsed == 0:
            assert (store.attempt_record(SEAT, msg.id) or {}).get("park_detail") == "connection"
    assert starts == [0, 900, 10831]
    assert store.cursor(SEAT) >= msg.id


@pytest.mark.parametrize("gate", [False, True])
def test_sleep_does_not_restart_task_connection_deadline(tmp_path, gate):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "rq-sleep"})
    clock = Steps(T0, step=60)
    real = run.make_drive(
        store,
        SEAT,
        "claude",
        session.SessionState(cli="claude", claude_session_id="sid"),
        ["claude"],
        spawn=lambda *_: [json.dumps(e) for e in events("claude")],
        clock=lambda: 0,
        render=False,
        usage_limit_park=True,
    )
    for elapsed in (0, 8 * 3600):
        clock.t = T0 + elapsed
        loop.run_loop(
            store,
            SEAT,
            real,
            commit_gate=_gate(store, "gen") if gate else None,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation="gen",
            usage_limit_park=True,
        )
        if elapsed == 0:
            assert (store.attempt_record(SEAT, msg.id) or {}).get("park_detail") == "connection"
    assert store.cursor(SEAT) >= msg.id


@pytest.mark.parametrize("gate", [False, True])
def test_retry_does_not_delete_draft_if_preserving_it_fails(tmp_path, monkeypatch, gate):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "rq-keep"})
    clock = Steps(T0, step=60)
    calls = []
    draft = reply_transport.reply_draft_path(store, SEAT, msg.id)

    def drive(record):
        calls.append(record["id"])
        draft.write_text("unfinished", encoding="utf-8")
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            limit_fact="outage",
            limit_detail="connection",
            limit_provider="claude",
        )

    def tick():
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, "gen") if gate else None,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation="gen",
            usage_limit_park=True,
        )

    tick()
    monkeypatch.setattr(reply_transport, "keep_earlier_draft", lambda _: False)
    clock.t = T0 + 900
    with pytest.raises(RuntimeError, match="could not keep"):
        tick()
    assert calls == [msg.id]
    assert draft.read_text(encoding="utf-8") == "unfinished"


def test_unreadable_reply_history_can_retry_but_connection_stays_bounded(tmp_path, monkeypatch):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "rq-history"})
    clock = Steps(T0, step=60)
    calls = []

    def drive(record):
        calls.append(clock.now() - T0)
        if len(calls) == 1:
            store.send(
                sender=SEAT,
                recipient="alpha",
                kind="task-response",
                body="answer",
                meta={"request_id": "rq-history", "in_reply_to": msg.id, "status": "done"},
            )
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            limit_fact="outage",
            limit_detail="connection",
            limit_provider="claude",
        )

    original = store.messages_for
    for elapsed in (0, 900, 4500, 7200):
        if elapsed == 900:

            def unreadable(agent, *args, **kwargs):
                if agent == "alpha":
                    raise OSError("reply history unavailable")
                return original(agent, *args, **kwargs)

            monkeypatch.setattr(store, "messages_for", unreadable)
        clock.t = T0 + elapsed
        loop.run_loop(
            store,
            SEAT,
            drive,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation="gen",
            usage_limit_park=True,
        )
    assert calls == [0, 900, 4500]
    assert store.cursor(SEAT) >= msg.id
    assert len([m for m in store.valid_messages() if m.kind == "task-response"]) == 1


def test_unsaved_connection_count_restarts_with_the_wrapper(tmp_path, monkeypatch):
    store = _store(tmp_path)
    msg = store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "rq-save"})
    clock = Steps(T0, step=60)
    calls = []
    original = store.record_attempt_result

    def fail_first_save(*args, **kwargs):
        if kwargs.get("cooldown") and len(calls) == 1:
            raise OSError("wait record unavailable")
        return original(*args, **kwargs)

    def drive(record):
        calls.append((record["id"], clock.now() - T0))
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            limit_fact="outage",
            limit_detail="connection",
            limit_provider="claude",
        )

    monkeypatch.setattr(store, "record_attempt_result", fail_first_save)
    for elapsed, generation in (
        (0, "first"),
        (1, "after-restart"),
        (901, "after-restart"),
        (4501, "after-restart"),
        (7201, "after-restart"),
    ):
        clock.t = T0 + elapsed
        loop.run_loop(
            store,
            SEAT,
            drive,
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=1,
            wrapper_generation=generation,
            usage_limit_park=True,
            interruption_redrive_seconds=0,
        )
    assert calls == [(msg.id, 0), (msg.id, 1), (msg.id, 901), (msg.id, 4501)]
    assert store.cursor(SEAT) >= msg.id
    assert store.dead_lettered_count(SEAT) == 1
