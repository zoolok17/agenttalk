"""A checked question survives a proven provider connection failure."""

import json
from pathlib import Path

import pytest

from agenttalk.wrapper import loop, run, session
from test_1258_allowance_stop_waits import (
    ANSWER,
    SEAT,
    Model,
    Steps,
    _question,
    _store,
    admission,
    nonces,
    replies,
    serve,
)
from test_usage_park_loop import T0


CODEX_ERROR = "stream disconnected before completion: No such host is known. (os error 11001)"
SAMPLES = Path(__file__).parent / "data" / "claude_lost_connection"


@pytest.fixture(autouse=True)
def prior_wrapper_exited(monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")


def events(provider):
    assert provider == "claude"
    return sample("dns")


def sample(name):
    return [json.loads(line) for line in (SAMPLES / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]


class TimedModel(Model):
    def __init__(self, root, provider, clock):
        super().__init__(root, provider, "limit", limit=events(provider))
        self.clock = clock

    def _step(self):
        return "limit" if self.clock.now() < T0 + 600 else "answer"


def test_connection_outage_preserves_and_answers_the_checked_question(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = TimedModel(tmp_path, "claude", clock)
    serve(store, model, clock, "first", polls=1)
    assert replies(store, question.id) == []
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_kind") == "outage"
    serve(store, model, clock, "second", polls=30)
    assert replies(store, question.id) == [ANSWER]
    assert nonces(model)[0] == nonces(model)[1]
    ledger = json.loads((store.state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8"))
    assert next(iter(ledger["obligations"].values()))["paid_dispatches_total"] == 1


def test_connection_recovers_after_23_minutes(tmp_path):
    class OutageModel(TimedModel):
        def _step(self):
            return "limit" if self.clock.now() < T0 + 23 * 60 else "answer"

    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = OutageModel(tmp_path, "claude", clock)
    notices = []
    serve(store, model, clock, "first", polls=1, notices=notices)
    assert replies(store, question.id) == []
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_kind") == "outage"
    serve(store, model, clock, "second", polls=30, notices=notices)
    assert clock.now() >= T0 + 23 * 60
    assert replies(store, question.id) == [ANSWER]
    assert len(notices) <= 1
    assert len(set(nonces(model))) == 1


def outcome(tmp_path, provider, payload, *, checked=True):
    store = _store(tmp_path)
    drive = run.make_drive(
        store,
        SEAT,
        provider,
        session.SessionState(cli=provider, claude_session_id="sid-1"),
        [provider],
        spawn=lambda *_: [json.dumps(event) for event in payload],
        clock=lambda: 0,
        render=False,
        usage_limit_park=True,
    )
    record = {"id": "m1", "from": "alpha", "kind": "message", "body": "hi"}
    if checked:
        record["owed_action"] = {"draft_path": "x"}
    return drive(record)


@pytest.mark.parametrize("name", ["dns", "refused", "hangup", "cut", "default"])
def test_real_connection_failure_samples_are_outages(tmp_path, name):
    assert outcome(tmp_path, "claude", sample(name)).limit_fact == "outage"


@pytest.mark.parametrize("name", ["headers", "idle", "401"])
def test_other_real_failure_samples_are_not_connection_outages(tmp_path, name):
    assert outcome(tmp_path, "claude", sample(name)).limit_fact != "outage"


def test_real_500_sample_keeps_existing_outage_handling(tmp_path):
    result = outcome(tmp_path, "claude", sample("500"))
    assert result.limit_fact == "outage"
    assert result.limit_detail != "connection"


def test_connection_field_does_not_depend_on_assistant_or_words(tmp_path):
    payload = [event for event in sample("dns") if event.get("type") == "result"]
    payload[0]["result"] = "different wording"
    assert outcome(tmp_path, "claude", payload).limit_fact == "outage"


def test_connection_field_requires_marked_error_result(tmp_path):
    payload = sample("dns")
    payload[-1]["is_error"] = False
    assert outcome(tmp_path, "claude", payload).limit_fact != "outage"


def test_older_claude_without_connection_field_keeps_ordinary_failure(tmp_path):
    payload = sample("dns")
    del payload[-1]["api_error"]
    assert outcome(tmp_path, "claude", payload).limit_fact != "outage"


def test_prior_connection_result_does_not_override_later_failure(tmp_path):
    assert outcome(tmp_path, "claude", sample("dns") + sample("401")).limit_fact != "outage"


def test_unverified_codex_terminal_connection_error_stays_an_ordinary_failure(tmp_path):
    payload = [{"type": "turn.failed", "error": {"message": CODEX_ERROR}}]
    assert outcome(tmp_path, "codex", payload).limit_fact != "outage"


def test_retry_text_without_a_terminal_connection_failure_is_not_an_outage(tmp_path):
    payload = [
        {"type": "error", "message": CODEX_ERROR},
        {"type": "turn.failed", "error": {"message": "invalid settings"}},
    ]
    assert outcome(tmp_path, "codex", payload).limit_fact != "outage"


def test_alternating_server_and_connection_outages_send_only_one_notice(tmp_path):
    class AlternatingModel(Model):
        def spawn(self, argv, stdin):
            self.limit = events("claude") if len(self.turns) == 1 else sample("500")
            return super().spawn(argv, stdin)

    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = AlternatingModel(tmp_path, "claude", "limit", "limit", "limit", "answer")
    notices = []
    serve(store, model, clock, "wrapper", polls=50, notices=notices)
    assert replies(store, question.id) == [ANSWER]
    assert len(notices) == 1
    assert len(set(nonces(model))) == 1


@pytest.mark.parametrize("restart", [False, True])
def test_a_persistent_connection_error_stops_waiting_after_two_hours(tmp_path, restart):
    class RecordingModel(Model):
        def __init__(self, root, clock):
            super().__init__(root, "claude", "limit", limit=events("claude"))
            self.clock = clock
            self.starts = []

        def spawn(self, argv, stdin):
            self.starts.append(self.clock.now())
            return super().spawn(argv, stdin)

    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = RecordingModel(tmp_path, clock)
    notices = []
    if restart:
        serve(store, model, clock, "first", polls=3, notices=notices)
    serve(store, model, clock, "second", polls=40, notices=notices)
    assert clock.now() >= T0 + 7200
    assert min(start for start in model.starts if start >= T0 + 7200) == T0 + 7200
    assert len(model.turns) < 10
    assert replies(store, question.id) == []
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_state") != "parked"
    assert admission(store)["state"] == "delivery_failed"
    assert len(notices) == 1


def test_server_500_keeps_its_existing_wait_after_two_hours(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    payload = sample("500")
    model = Model(tmp_path, "claude", "limit", limit=payload)
    serve(store, model, clock, "wrapper", polls=40)
    assert clock.now() >= T0 + 7200
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_state") == "parked"


def test_sleeping_through_connection_deadline_ends_the_wait(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "claude", "limit", limit=events("claude"))
    notices = []
    serve(store, model, clock, "first", polls=1, notices=notices)
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_state") == "parked"
    clock.t = T0 + 8 * 60 * 60
    serve(store, model, clock, "second", polls=40, notices=notices)
    assert replies(store, question.id) == []
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_state") != "parked"
    assert admission(store)["state"] == "delivery_failed"
    assert len(notices) <= 1


def test_unchecked_connection_error_keeps_ordinary_failure_class(tmp_path):
    result = outcome(tmp_path, "claude", events("claude"), checked=False)
    assert result.failure_class == loop.CLASS_AMBIGUOUS
    assert result.limit_fact is None


def test_deadline_starts_with_first_server_failure(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    first_error = sample("500")
    model = Model(tmp_path, "claude", "limit", limit=first_error)
    serve(store, model, clock, "first", polls=1)
    model.limit = events("claude")
    clock.t = T0 + 7200
    serve(store, model, clock, "second", polls=1)
    assert len(model.turns) == 2
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_state") != "parked"
