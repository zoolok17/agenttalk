"""Provider responses must not consume a later connection's waiting time."""

import pytest

from agenttalk.wrapper import loop
from test_1258_allowance_stop_waits import Model, SEAT, Steps, _gate, _question, _store, serve
from test_1399_notice_memory import failure
from test_usage_park_loop import T0


@pytest.mark.parametrize("fact,gate,prior_connection", [
    ("throttled", False, False), ("overloaded", False, False), ("throttled", True, False),
    ("throttled", False, True), ("overloaded", False, True),
])
def test_connection_after_long_reachable_outage_waits_and_retries(tmp_path, monkeypatch, fact, gate, prior_connection):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    message = store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "clock"})
    clock = Steps(T0, step=900)
    connection_starts = []
    saved_deadlines = []

    def drive(_record):
        if prior_connection and not connection_starts:
            connection_starts.append(clock.now())
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, limit_fact="outage",
                                     limit_detail="connection", limit_provider="claude")
        if clock.now() < T0 + 12000:
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA,
                                     limit_fact=fact, limit_provider="claude")
        connection_starts.append(clock.now())
        if len(connection_starts) > 1 + int(prior_connection):
            saved_deadlines.append(store.dead_letter_attempts(SEAT)["provider_outage"]["connection_at"])
            return True
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, limit_fact="outage",
                                 limit_detail="connection", limit_provider="claude")

    loop.run_loop(store, SEAT, drive, commit_gate=_gate(store, "gen") if gate else None,
                  clock=clock.now, sleep=clock.sleep, now_iso=clock.iso, max_polls=40,
                  wrapper_generation="gen", usage_limit_park=True)
    assert len(connection_starts) == 2 + int(prior_connection)
    assert connection_starts[-1] >= connection_starts[-2] + 900
    assert saved_deadlines == [connection_starts[-2]]
    assert store.dead_lettered_count(SEAT) == 0
    assert store.cursor(SEAT) >= message.id


def test_server_errors_keep_their_existing_connection_deadline(tmp_path):
    store = _store(tmp_path)
    store.send(sender="alpha", recipient=SEAT, kind="task", body="work", meta={"request_id": "server"})
    clock = Steps(T0, step=900)
    connection_starts = []

    def drive(_record):
        if clock.now() < T0 + 12000:
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA,
                                     limit_fact="outage", limit_provider="claude")
        connection_starts.append(clock.now())
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, limit_fact="outage",
                                 limit_detail="connection", limit_provider="claude")

    loop.run_loop(store, SEAT, drive, clock=clock.now, sleep=clock.sleep, now_iso=clock.iso,
                  max_polls=40, wrapper_generation="gen", usage_limit_park=True)
    assert len(connection_starts) == 1
    assert store.dead_lettered_count(SEAT) == 1


def test_two_server_errors_then_throttle_notifies_on_third_answer_only(tmp_path, monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = _store(tmp_path)
    _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "claude", "limit", "limit", "limit", "answer", limit=failure(500))
    spawn = model.spawn
    statuses = [500, 500, 429, 429]

    def scripted(argv, stdin):
        model.limit = failure(statuses[min(len(model.turns), 3)])
        return spawn(argv, stdin)

    class Notices(list):
        def append(self, notice):
            super().append(len(model.turns))

    model.spawn = scripted
    notices = Notices()
    serve(store, model, clock, "gen", polls=50, notices=notices)
    assert notices == [3]
