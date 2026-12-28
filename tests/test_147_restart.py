"""#147: restart a worker whose first unread message stopped on a setup failure."""

import pytest
from _wrap_loop import run_wrapped_loop
from test_dead_letter import _requeue
from test_parked_release import _release, _store

from agenttalk import cli
from agenttalk.wrapper import loop, missing_answer, recv_api

BLOCKED = loop.DriveOutcome(ok=False, failure_class=loop.CLASS_CONFIG_BLOCKED, summary="missing executable")


@pytest.fixture
def team(tmp_path):
    store = _store(tmp_path)
    store.set_role("lead", "lead")
    return store


def start(store, outcome=True, **options):
    calls = []

    def drive(record):
        calls.append(record["id"])
        return outcome

    assert run_wrapped_loop(store, "beta", drive, **options) == 0
    return calls


def park(store, kind="task"):
    head = store.send(sender="lead", recipient="beta", kind=kind, body="work", meta={"request_id": "r1"})
    assert start(store, BLOCKED) == [head.id]
    assert store.attempt_record("beta", head.id)["last_failure_class"] == loop.CLASS_CONFIG_BLOCKED
    return head


def withdraw(store):
    assert cli.main(["--root", str(store.root), "rescind", "--from", "lead", "--to-request", "r1"]) == 0


def test_repaired_setup_runs_the_head_then_the_next_message(team):
    head = park(team)
    later = team.send(sender="lead", recipient="beta", kind="message", body="later")
    assert start(team) == [head.id, later.id]
    assert team.cursor("beta") == later.id
    assert team.attempt_record("beta", head.id) is None


def test_still_broken_stops_once_per_start_and_notifies(team):
    head = park(team)
    assert start(team, BLOCKED) == [head.id]
    assert recv_api.next_record(team, "beta")["id"] == head.id
    notices = [m for m in team.messages_for("lead") if m.meta.get("config_blocked") == "true"]
    assert len(notices) == 2
    assert all(f"agenttalk ack --for beta --id {head.id}" in m.body for m in notices)


@pytest.mark.parametrize("kind", ["task", "review-request", "question"])
def test_already_withdrawn_head_never_runs(team, kind):
    head = park(team, kind)
    saved = team.attempt_record("beta", head.id)
    withdraw(team)
    assert missing_answer.withdrawn(team, "beta", recv_api.next_record(team, "beta"))
    assert head.id not in start(team)
    if kind == "question":  # The existing question check closes it and delivers the withdrawal itself.
        assert team.cursor("beta") >= head.id
    else:
        assert team.cursor("beta") < head.id
        assert team.attempt_record("beta", head.id) == saved


def test_release_behind_withdrawn_head_still_works(team):
    head = park(team)
    withdraw(team)
    release = _release(team.root)
    assert start(team) == []
    assert team.stand_down_honoured("beta", release)
    assert recv_api.next_record(team, "beta")["id"] == head.id


def test_one_shot_leaves_continuous_stop_alone(team):
    head = park(team)
    saved = team.attempt_record("beta", head.id)
    assert start(team, request_id="r1", max_polls=1) == [head.id]
    assert team.attempt_record("beta", head.id) == saved


def test_ordinary_failures_keep_a_copy_tell_the_lead_and_allow_requeue(team):
    head = park(team)
    poison = loop.DriveOutcome(ok=False, failure_class=loop.CLASS_POISON, summary="bad input")
    assert start(team, poison) == [head.id] * 3
    assert team.read_dead_letter_payload("beta", head.id)
    assert any(m.meta.get("dl_disposed") == "true" and m.meta["dl_msg_id"] == head.id
               for m in team.messages_for("lead"))
    assert _requeue(team, head) == 0
    fresh = recv_api.next_record(team, "beta")
    assert fresh["id"] != head.id and fresh["body"] == head.body
    assert start(team) == [fresh["id"]]


class Crash(Exception):
    pass


def crash_on_restart(team, head):
    def die(record):
        assert record["id"] == head.id
        raise Crash

    with pytest.raises(Crash):
        run_wrapped_loop(team, "beta", die)


def answer(team):
    team.send(sender="beta", recipient="lead", kind="task-response", body="done",
              meta={"request_id": "r1", "status": "done"})


@pytest.mark.parametrize("change, outcome", [(answer, True), (withdraw, True), (withdraw, BLOCKED)])
def test_request_ends_during_the_wait_after_a_crash(team, monkeypatch, change, outcome):
    head = park(team)
    crash_on_restart(team, head)
    changes = []
    original = loop.run_loop

    def during_wait(seconds):
        if not changes and seconds > 1:
            change(team)
            changes.append(head.id)

    def configure(*args, **kwargs):
        kwargs["sleep"] = during_wait
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "run_loop", configure)
    calls = start(team, outcome)
    assert changes == [head.id]
    assert calls.count(head.id) <= 1


def test_withdrawal_after_a_crash_then_release(team):
    head = park(team)
    crash_on_restart(team, head)
    withdraw(team)
    assert start(team).count(head.id) <= 1
    release = _release(team.root)
    assert head.id not in start(team)
    assert team.stand_down_honoured("beta", release) or team.cursor("beta") >= release


@pytest.mark.parametrize("cap", [2, 20])
def test_crash_counts_against_the_fresh_limit(team, monkeypatch, cap):
    head = park(team)
    crash_on_restart(team, head)
    original = loop.run_loop

    def configure(*args, **kwargs):
        kwargs["k_escalate"] = cap
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "run_loop", configure)
    seen = []

    def drive(record):
        seen.append(cli._interruption_rejoin_for(team, "beta", 3)(record))
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS)

    assert run_wrapped_loop(team, "beta", drive, max_polls=1) == 0
    assert len(seen) == 1 and "crash_mid_turn" in seen[0]
    if cap == 2:
        assert team.read_dead_letter_payload("beta", head.id)
        assert any(m.meta.get("dl_disposed") == "true" for m in team.messages_for("lead"))
        assert _requeue(team, head) == 0
    else:
        assert team.attempt_record("beta", head.id)["attempts_started"] == 2


def test_nineteen_setup_stops_then_a_crash_still_leave_a_try(team):
    head = park(team)
    for _ in range(18):
        assert start(team, BLOCKED, max_polls=1) == [head.id]
    crash_on_restart(team, head)
    assert start(team) == [head.id]


@pytest.mark.parametrize("kind", ["task", "review-request"])
def test_replacement_can_cost_one_turn_but_is_delivered(team, kind):
    meta = {"request_id": "r1", "work_item": "w", "stage": "read"}
    old = team.send(sender="lead", recipient="beta", kind=kind, body="old", meta=meta)
    assert start(team, BLOCKED) == [old.id]
    new = team.send(sender="lead", recipient="beta", kind=kind, body="new",
                    meta={**meta, "request_id": "r2", "supersedes": "r1"})
    assert start(team) in ([old.id, new.id], [new.id])


def test_parked_review_result_runs_after_repair(team):
    team.send(sender="beta", recipient="lead", kind="review-request", body="read", meta={"request_id": "r1"})
    result = team.send(sender="lead", recipient="beta", kind="review-result", body="FIX",
                       meta={"request_id": "r1", "status": "rejected"})
    assert start(team, BLOCKED) == [result.id]
    assert start(team) == [result.id]


def test_interrupted_setup_failure_keeps_the_normal_warning(team):
    head = team.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "r1"})
    interrupted = loop.DriveOutcome(ok=False, failure_class=loop.CLASS_CONFIG_BLOCKED,
                                    interrupted=True, interruption_kind="turn_watchdog")
    assert start(team, interrupted) == [head.id]
    warnings = []

    def drive(record):
        warnings.append(cli._interruption_rejoin_for(team, "beta", 3)(record))
        return True

    assert run_wrapped_loop(team, "beta", drive) == 0
    assert len(warnings) == 1 and "turn_watchdog" in warnings[0]
    assert "Verify state before repeating" in warnings[0]


@pytest.mark.parametrize("fault", ["none", "entry", "start", "after"])
def test_one_failed_attempt_read_does_not_lose_the_head(team, monkeypatch, fault):
    """#1227 still treats an unreadable attempt file as empty. Exercise the real fallback once."""
    from pathlib import Path

    head = park(team)
    if fault == "entry":
        answer(team)
    missed = []
    calls = []
    target = team._attempts_path("beta")
    read = Path.read_text

    def unreadable(path, *args, **kwargs):
        if path == target and not missed:
            missed.append(path)
            raise PermissionError("busy")
        return read(path, *args, **kwargs)

    def during(method):
        def step(*args, **kwargs):
            with monkeypatch.context() as patch:
                patch.setattr(Path, "read_text", unreadable)
                return method(*args, **kwargs)
        return step

    if fault == "entry":
        monkeypatch.setattr(team, "attempt_record", during(team.attempt_record))
    if fault == "start":
        monkeypatch.setattr(team, "record_attempt_start", during(team.record_attempt_start))

    def drive(record):
        calls.append(record["id"])
        if fault == "after":
            monkeypatch.setattr(Path, "read_text", unreadable)
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_GATEWAY_HELD)
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS)

    assert run_wrapped_loop(team, "beta", drive, max_polls=2) == 0
    assert bool(missed) == (fault != "none")
    assert calls == ([] if fault == "entry" else [head.id, head.id])
    assert recv_api.next_record(team, "beta")["id"] == head.id
    assert start(team) == [head.id]


@pytest.mark.parametrize("fault", ["read", "missing", "later", "write"])
def test_uncertain_history_or_failed_reset_leaves_the_stop_in_place(team, monkeypatch, fault):
    head = park(team)
    before = team.attempt_record("beta", head.id)
    snapshot = team.validated_messages_with_problems
    failures = []

    def fail(*args, **kwargs):
        failures.append(fault)
        raise PermissionError("busy")

    def check(*args, **kwargs):
        messages, problems = snapshot(*args, **kwargs)
        if not kwargs.get("locked", True) and not failures:
            if fault == "read":
                fail()
            failures.append(fault)
            if fault == "missing":
                return [], []
            return messages, [{"id": None, "reason": "cannot read"}]
        return messages, problems

    with monkeypatch.context() as patch:
        if fault == "write":
            patch.setattr(team, "_write_attempts", fail)
        else:
            patch.setattr(team, "validated_messages_with_problems", check)
        assert start(team) == []
    assert failures == [fault]
    assert team.attempt_record("beta", head.id) == before
    assert start(team) == [head.id]


def test_manually_closed_head_can_cost_one_turn(team):
    head = park(team)
    team.close_thread("beta", "r1")
    assert start(team).count(head.id) <= 1
    assert team.cursor("beta") >= head.id


@pytest.mark.parametrize("history", ["open", "withdrawn", "damaged"])
def test_repeated_launch_failures_keep_their_existing_restart_limit(team, monkeypatch, history):
    head = team.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": "r1"})
    never_started = loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS,
                                      summary=f"{loop.NEVER_STARTED_SUMMARY_PREFIX}: missing executable")
    monkeypatch.setattr(loop, "NEVER_STARTED_PROMOTION_MIN_ELAPSED_SECONDS", 0)
    assert start(team, never_started) == [head.id, head.id]
    saved = team.attempt_record("beta", head.id)
    assert saved["promoted_by_generation"]
    if history == "withdrawn":
        withdraw(team)
        assert start(team) == []
        assert team.attempt_record("beta", head.id) == saved
    elif history == "damaged":
        later = team.send(sender="beta", recipient="lead", kind="message", body="unrelated")
        (team.messages_dir / f"{later.id}.json").write_bytes(b"{")
        assert missing_answer.withdrawn(team, "beta", recv_api.next_record(team, "beta")) is None
        assert start(team) == [head.id]
    else:
        assert start(team, never_started) == [head.id]
        assert start(team) == [head.id]
