"""Outage notices survive changes in provider answers and failed saves."""

import pytest

from test_usage_park_loop import Clock, Seen, Spawner, T0, go, infra_turn, make_store
from test_1258_allowance_stop_waits import Model, Steps, _question, _store, claude_limit, serve


def failure(status):
    return [{"type": "result", "subtype": "error_during_execution", "is_error": True,
             "api_error_status": status}]


class JumpClock(Clock):
    def sleep(self, delay):
        super().sleep(max(delay, 900))


@pytest.mark.parametrize("routed,expected", [(True, 1), (False, 4)])
def test_failed_saves_keep_notice_memory(tmp_path, monkeypatch, routed, expected):
    store = make_store(tmp_path)
    original = store.record_attempt_result
    write_attempts = store._write_attempts

    def fail_wait(*args, **kwargs):
        if "cooldown" in kwargs:
            raise OSError("invented save failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "record_attempt_result", fail_wait)
    def fail_outage(agent, data):
        if "provider_outage" in data:
            raise OSError("invented outage save failure")
        return write_attempts(agent, data)

    def fail_notice(*args, **kwargs):
        raise OSError("invented notice save failure")

    monkeypatch.setattr(store, "_write_attempts", fail_outage)
    monkeypatch.setattr(store, "mark_usage_notice", fail_notice)
    clock = JumpClock(T0)
    seen = Seen()
    times = []

    class NoticeList(list):
        def append(self, notice):
            times.append(clock.now())
            super().append(notice)

    seen.notices = NoticeList()
    go(store, Spawner(failure(429)), clock, polls=30, routed=routed, seen=seen)
    assert len(seen.notices) == expected
    assert all(later - earlier >= 900 for earlier, later in zip(times, times[1:], strict=False))


def test_changing_outage_answers_only_notifies_once(tmp_path):
    store = make_store(tmp_path)
    spawner = Spawner(failure(429), failure(500), failure(429), infra_turn())
    given_up = []
    seen = go(store, spawner, JumpClock(T0), polls=30, on_dead_letter=given_up.append,
              infra_exhaust_after_seconds=1, infra_exhaust_min_attempts=2)
    assert spawner.calls >= 4
    assert [n["failure_class"] for n in seen.notices] == ["usage_limit"]
    assert len(given_up) == 1


def test_notice_stays_sent_when_wait_saves_recover(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    original = store.record_attempt_result
    attempts = []

    def intermittent(*args, **kwargs):
        if "cooldown" in kwargs:
            attempts.append(1)
            if len(attempts) <= 5:
                raise OSError("invented temporary save failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "record_attempt_result", intermittent)
    seen = go(store, Spawner(failure(429)), JumpClock(T0), polls=30)
    assert len(attempts) > 5
    assert len(seen.notices) == 1


def test_checked_question_alternating_provider_answers(tmp_path, monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "claude", "limit", "limit", "limit", "limit", "answer", limit=failure(429))
    spawn = model.spawn
    statuses = [429, 500, 429, 500]

    def alternating(argv, stdin):
        model.limit = failure(statuses[min(len(model.turns), len(statuses) - 1)])
        return spawn(argv, stdin)

    model.spawn = alternating
    notices = []
    serve(store, model, clock, "wrapper-1", polls=30, notices=notices)
    assert len(model.turns) == 5
    assert len(notices) == 1


@pytest.mark.parametrize("quota_first", [True, False])
def test_quota_has_its_own_notice_during_outage(tmp_path, monkeypatch, quota_first):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    _question(store)
    clock = Steps(T0)
    answers = [429, 500, 429, "quota", 429, 500, 429] if not quota_first else ["quota", 429, 500, 429]
    model = Model(tmp_path, "claude", *(["limit"] * len(answers)), "answer", limit=failure(429))
    spawn = model.spawn

    def scripted(argv, stdin):
        answer = answers[min(len(model.turns), len(answers) - 1)]
        model.limit = claude_limit(T0 + 12000) if answer == "quota" else failure(answer)
        return spawn(argv, stdin)

    model.spawn = scripted
    notices = []
    serve(store, model, clock, "wrapper-1", polls=100, notices=notices)
    assert len(model.turns) == len(answers) + 1
    assert len(notices) == 2
    assert sum(n["usage_limit"]["window"] == "five_hour" for n in notices) == 1


def test_new_outage_after_good_answer_notifies_again(tmp_path, monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    _question(store, "q1")
    _question(store, "q2")
    clock = Steps(T0)
    model = Model(tmp_path, "claude", "limit", "limit", "limit", "answer",
                  "limit", "limit", "limit", "answer", limit=failure(429))
    spawn = model.spawn
    statuses = [429, 500, 429, 429, 429, 500, 429, 429]

    def scripted(argv, stdin):
        model.limit = failure(statuses[min(len(model.turns), len(statuses) - 1)])
        return spawn(argv, stdin)

    model.spawn = scripted
    notices = []
    serve(store, model, clock, "wrapper-1", polls=100, notices=notices)
    assert len(model.turns) == 8
    assert len(notices) == 2


@pytest.mark.parametrize("statuses,first_notice", [([500, 500, 429, 500, 429], 3),
                                                    ([529, 500, 429, 500, 429], 3)])
def test_first_notice_is_not_delayed_by_changing_answers(tmp_path, monkeypatch, statuses, first_notice):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "claude", *("limit" for _ in statuses), "answer", limit=failure(statuses[0]))
    spawn = model.spawn

    def scripted(argv, stdin):
        model.limit = failure(statuses[min(len(model.turns), len(statuses) - 1)])
        return spawn(argv, stdin)

    class NoticeList(list):
        def append(self, notice):
            super().append(len(model.turns))

    model.spawn = scripted
    notices = NoticeList()
    serve(store, model, clock, "wrapper-1", polls=100, notices=notices)
    assert notices == [first_notice]


def test_overload_notifies_at_start_of_wait_and_not_again_on_throttle(tmp_path):
    store = make_store(tmp_path)
    spawner = Spawner(failure(529), failure(529), failure(529), failure(429), failure(529), failure(429))
    seen = Seen()

    class NoticeList(list):
        def append(self, notice):
            super().append(spawner.calls)

    seen.notices = NoticeList()
    go(store, spawner, JumpClock(T0), polls=30, seen=seen)
    assert seen.notices == [3]
