"""A withdrawn request should not consume a second paid turn."""

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop, usage_park


@pytest.mark.parametrize("fact", ["usage_limit", "throttled", "overloaded", "gateway_held"])
def test_withdrawn_failure_preserves_provider_wait(tmp_path, fact):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    request = store.send(sender="lead", recipient="worker", kind="task", body="first", meta={"request_id": "rq-park"})
    second = store.send(sender="lead", recipient="worker", kind="task", body="second", meta={"request_id": "rq-next"})
    driven = []

    def drive(record):
        driven.append(record["id"])
        if len(driven) == 1:
            store.send(sender="lead", recipient="worker", kind="rescind", body="stop", meta={"request_id": "rq-park"})
        return loop.DriveOutcome(
            ok=False,
            failure_class=(loop.CLASS_GATEWAY_HELD if fact == "gateway_held" else loop.CLASS_INFRA),
            summary="provider wait",
            limit_fact=None if fact == "gateway_held" else fact,
            limit_window="five_hour",
            limit_reset_epoch=1788903600,
        )

    loop.run_loop(
        store,
        "worker",
        drive,
        clock=lambda: 0,
        sleep=lambda _: None,
        now_iso=lambda: usage_park.epoch_iso(1788900000),
        max_polls=5,
        usage_limit_park=True,
        wrapper_generation="g1",
        k_poison=0,
        k_escalate=0,
    )
    assert second.id not in driven
    assert store.cursor("worker") == ""
    if fact != "gateway_held":
        attempt = store.attempt_record("worker", request.id)
        assert attempt is not None and attempt["park_state"] == "parked"
        if fact == "usage_limit":
            assert attempt["reset_epoch"] == 1788903600


def test_withdrawn_failure_disposal_reports_reason(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.send(sender="lead", recipient="worker", kind="task", body="work", meta={"request_id": "rq-fault"})
    reports = []

    def drive(_):
        store.send(sender="lead", recipient="worker", kind="rescind", body="stop", meta={"request_id": "rq-fault"})
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, summary="store fault: disk full")

    loop.run_loop(
        store,
        "worker",
        drive,
        clock=lambda: 0,
        sleep=lambda _: None,
        max_turns=1,
        on_message_disposed=lambda record, disposition, facts: reports.append((disposition, facts)),
    )
    assert len(reports) == 1
    assert reports[0][1]["failure_class"] == loop.CLASS_INFRA
    assert reports[0][1]["failure_summary"] == "store fault: disk full"


def test_one_shot_limit_failure_keeps_withdrawn_request_uncommitted(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    request = store.send(sender="lead", recipient="worker", kind="task", body="work", meta={"request_id": "rq-limit"})

    def drive(_):
        store.send(sender="lead", recipient="worker", kind="rescind", body="stop", meta={"request_id": "rq-limit"})
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, summary="limit", limit_fact="usage_limit")

    assert (
        loop.run_loop(
            store, "worker", drive, clock=lambda: 0, sleep=lambda _: None, only_request_id="rq-limit", max_polls=1
        )
        == 0
    )
    assert store.thread_seen("worker", "rq-limit") == ""
    assert store.attempt_record("worker", request.id) is None


@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("kind", ["task", "review-request"])
def test_withdrawn_failed_turn_is_committed(tmp_path, monkeypatch, one_shot, kind):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    request = store.send(sender="lead", recipient="worker", kind=kind, body="work", meta={"request_id": "rq-withdrawn"})
    driven = []
    failures = []
    original_record = store.record_attempt_result

    def record_failure(*args, **kwargs):
        failures.append(kwargs.get("failure_class"))
        return original_record(*args, **kwargs)

    monkeypatch.setattr(store, "record_attempt_result", record_failure)

    def drive(record):
        driven.append(record["id"])
        if record["id"] == request.id and len(driven) == 1:
            if not one_shot:
                assert store.attempt_record("worker", request.id) is not None
            store.send(
                sender="lead", recipient="worker", kind="rescind", body="stop", meta={"request_id": "rq-withdrawn"}
            )
            return False
        return True

    options = {"only_request_id": "rq-withdrawn"} if one_shot else {}
    turns = loop.run_loop(
        store,
        "worker",
        drive,
        clock=lambda: 0,
        sleep=lambda _: None,
        max_turns=1,
        max_polls=3,
        k_poison=1,
        k_escalate=0,
        **options,
    )
    assert turns == 1 and driven == [request.id]
    assert failures == []
    assert store.attempt_record("worker", request.id) is None
    assert store.dead_lettered_count("worker") == 0
    if one_shot:
        assert store.thread_seen("worker", "rq-withdrawn") == request.id
    else:
        assert store.cursor("worker") == request.id
        assert store.attempt_record("worker", request.id) is None


def test_withdrawal_message_still_gets_its_own_turn(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    request = store.send(
        sender="lead", recipient="worker", kind="task", body="work", meta={"request_id": "rq-rescind-turn"}
    )
    driven = []
    rescinds = []

    def drive(record):
        driven.append(record["id"])
        if record["id"] == request.id:
            rescinds.append(
                store.send(
                    sender="lead",
                    recipient="worker",
                    kind="rescind",
                    body="stop",
                    meta={"request_id": "rq-rescind-turn"},
                ).id
            )
            return False
        return True

    assert (
        loop.run_loop(
            store,
            "worker",
            drive,
            clock=lambda: 0,
            sleep=lambda _: None,
            max_turns=2,
            max_polls=3,
            k_poison=1,
            k_escalate=0,
        )
        == 2
    )
    assert driven == [request.id, rescinds[0]]


@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("case", ["unwithdrawn", "other-sender", "uncertain"])
def test_unproven_withdrawal_keeps_failed_request_uncommitted(tmp_path, monkeypatch, one_shot, case):
    store = Store(tmp_path)
    store.init(["lead", "worker", "other"])
    request = store.send(sender="lead", recipient="worker", kind="task", body="work", meta={"request_id": "rq-retry"})
    driven = []

    def drive(record):
        driven.append(record["id"])
        if case != "unwithdrawn":
            sender = "other" if case == "other-sender" else "lead"
            store.send(sender=sender, recipient="worker", kind="rescind", body="stop", meta={"request_id": "rq-retry"})
        if case == "uncertain":
            monkeypatch.setattr(
                store, "validated_messages_with_problems", lambda **kwargs: (_ for _ in ()).throw(OSError("unreadable"))
            )
        return False

    options = {"only_request_id": "rq-retry"} if one_shot else {}
    assert (
        loop.run_loop(
            store,
            "worker",
            drive,
            clock=lambda: 0,
            sleep=lambda _: None,
            max_turns=1,
            max_polls=1,
            k_poison=0,
            k_escalate=0,
            **options,
        )
        == 0
    )
    assert driven == [request.id]
    assert store.thread_seen("worker", "rq-retry") == "" if one_shot else store.cursor("worker") == ""
