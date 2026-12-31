"""Quota waits and shared provider notices preserve their separate bookkeeping."""

import pytest

from test_1258_allowance_stop_waits import ANSWER, Model, Steps, _question, _store, claude_limit, replies, serve
from test_1297_provider_connection import sample
from test_1399_notice_memory import JumpClock, failure
from test_usage_park_loop import Spawner, T0, go, make_store


def test_quota_breaks_connection_deadline_for_checked_question(tmp_path, monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0, step=900)
    model = Model(tmp_path, "claude", "limit", "limit", "limit", "limit", "answer", limit=sample("dns"))
    spawn = model.spawn

    def scripted(argv, stdin):
        model.limit = claude_limit(T0 + 10800) if len(model.turns) == 1 else sample("dns")
        return spawn(argv, stdin)

    model.spawn = scripted
    serve(store, model, clock, "gen", polls=50)
    assert len(model.turns) == 5
    assert replies(store, question.id) == [ANSWER]


@pytest.mark.parametrize("recover_save", [False, True])
def test_repeated_outage_marks_current_notice_routed(tmp_path, monkeypatch, recover_save):
    store = make_store(tmp_path)
    original = store.mark_usage_notice
    calls = []

    def flaky(*args, **kwargs):
        calls.append(1)
        if recover_save and len(calls) == 1:
            raise OSError("invented failed save")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "mark_usage_notice", flaky)
    seen = go(store, Spawner(failure(429), failure(529)), JumpClock(T0), polls=8)
    assert len(seen.notices) == 1
    assert store.list_unrouted_usage_notices() == []


def test_checked_question_server_then_throttle_does_not_warn(tmp_path, monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    _question(store)
    clock = Steps(T0, step=900)
    model = Model(tmp_path, "claude", "limit", limit=failure(500))
    spawn = model.spawn

    def scripted(argv, stdin):
        model.limit = failure(500 if len(model.turns) < 3 else 429)
        return spawn(argv, stdin)

    model.spawn = scripted
    notices = []
    serve(store, model, clock, "gen", polls=8, notices=notices)
    assert len(notices) == 1
    assert store.list_unrouted_usage_notices() == []
