"""A checked question survives a proven provider connection failure."""

import json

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


CLAUDE_ERROR = "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)"
CODEX_ERROR = "stream disconnected before completion: No such host is known. (os error 11001)"


@pytest.fixture(autouse=True)
def prior_wrapper_exited(monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")


def events(provider):
    assert provider == "claude"
    return [
        {
            "type": "assistant",
            "error": "server_error",
            "isApiErrorMessage": True,
            "message": {"content": [{"type": "text", "text": CLAUDE_ERROR}]},
        },
        {"type": "result", "is_error": True, "result": CLAUDE_ERROR},
    ]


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


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_unmarked_or_authentication_errors_are_not_outages(tmp_path, provider):
    if provider == "claude":
        payload = [{"type": "result", "is_error": True, "result": CLAUDE_ERROR, "api_error_status": 401}]
    else:
        payload = [{"type": "turn.failed", "error": {"message": "Please sign in (401)"}}]
    assert outcome(tmp_path, provider, payload).limit_fact != "outage"


def test_prior_server_error_followed_by_other_failure_is_not_an_outage(tmp_path):
    payload = events("claude") + [{"type": "result", "is_error": True, "api_error_status": 400}]
    assert outcome(tmp_path, "claude", payload).limit_fact != "outage"


@pytest.mark.parametrize("status", [400, 401, 429])
def test_server_error_does_not_hide_a_specific_non_outage_status(tmp_path, status):
    payload = events("claude")
    payload[-1]["api_error_status"] = status
    assert outcome(tmp_path, "claude", payload).limit_fact != "outage"


def test_unverified_codex_terminal_connection_error_stays_an_ordinary_failure(tmp_path):
    payload = [{"type": "turn.failed", "error": {"message": CODEX_ERROR}}]
    assert outcome(tmp_path, "codex", payload).limit_fact != "outage"


def test_server_error_followed_by_a_sign_in_error_is_not_an_outage(tmp_path):
    payload = events("claude")
    payload[-1]["result"] = "Please sign in; authentication failed"
    assert outcome(tmp_path, "claude", payload).limit_fact != "outage"


def test_retry_text_without_a_terminal_connection_failure_is_not_an_outage(tmp_path):
    payload = [
        {"type": "error", "message": CODEX_ERROR},
        {"type": "turn.failed", "error": {"message": "invalid settings"}},
    ]
    assert outcome(tmp_path, "codex", payload).limit_fact != "outage"


def test_alternating_server_and_connection_outages_send_only_one_notice(tmp_path):
    class AlternatingModel(Model):
        def spawn(self, argv, stdin):
            self.limit = (
                events("claude")
                if len(self.turns) == 1
                else [{"type": "result", "is_error": True, "api_error_status": 500}]
            )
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
    payload = [{"type": "result", "is_error": True, "api_error_status": 500}]
    model = Model(tmp_path, "claude", "limit", limit=payload)
    serve(store, model, clock, "wrapper", polls=40)
    assert clock.now() >= T0 + 7200
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_state") == "parked"


def test_the_assistant_error_marker_is_required(tmp_path):
    payload = events("claude")
    del payload[0]["isApiErrorMessage"]
    assert outcome(tmp_path, "claude", payload).limit_fact != "outage"


def test_unchecked_connection_error_keeps_ordinary_failure_class(tmp_path):
    result = outcome(tmp_path, "claude", events("claude"), checked=False)
    assert result.failure_class == loop.CLASS_AMBIGUOUS
    assert result.limit_fact is None


def test_deadline_starts_with_first_server_failure(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    first_error = [{"type": "result", "is_error": True, "api_error_status": 500}]
    model = Model(tmp_path, "claude", "limit", limit=first_error)
    serve(store, model, clock, "first", polls=1)
    model.limit = events("claude")
    clock.t = T0 + 7200
    serve(store, model, clock, "second", polls=1)
    assert len(model.turns) == 2
    assert (store.attempt_record(SEAT, question.id) or {}).get("park_state") != "parked"
