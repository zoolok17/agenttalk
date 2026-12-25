"""Checked Claude questions remain available during a proven provider outage."""

import json
from pathlib import Path

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import DispatchRefused
from test_1257_refused_send_checked_seat import _captured
from test_1258_allowance_stop_waits import (
    ANSWER,
    SEAT,
    Model,
    Steps,
    _cli,
    _question,
    _store,
    claude_limit,
    nonces,
    replies,
    serve,
)
from test_usage_park_loop import T0, Stream


@pytest.fixture(autouse=True)
def prior_wrapper_exited(monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")


class OutageModel(Model):
    def __init__(self, root, clock, status, duration, *steps):
        super().__init__(
            root,
            "claude",
            *steps,
            limit=[
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "api_error_status": status,
                }
            ],
        )
        self.clock, self.duration = clock, duration
        self.started = []
        self.paid_at_start = []

    def spawn(self, argv, stdin):
        self.started.append(self.clock.now())
        if self.current.get("owed_action"):
            ledger = json.loads(
                (Store(self.root).state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8")
            )
            row = next(row for row in ledger["obligations"].values() if row["key"]["inbound_id"] == self.current["id"])
            self.paid_at_start.append(row["paid_dispatches_total"])
        stream = super().spawn(argv, stdin)
        if self._step() == "limit":
            self.clock.t += self.duration
        return stream


class TenMinuteOutageModel(OutageModel):
    def _step(self):
        return "limit" if self.clock.now() < T0 + 10 * 60 else "answer"


class NoticeLog(list):
    def __init__(self, model):
        super().__init__()
        self.model = model
        self.at_attempt = []

    def append(self, notice):
        self.at_attempt.append(len(self.model.turns))
        super().append(notice)


@pytest.mark.parametrize("duration", [0, 125], ids=["fast", "slow"])
@pytest.mark.parametrize("restart", [False, True], ids=["same-run", "restart"])
@pytest.mark.parametrize("status", [500, 529])
def test_ten_minute_outage_ends_before_the_first_retry(tmp_path, duration, restart, status):
    store = _store(tmp_path)
    questions = [_question(store, request_id=f"q-{n}") for n in range(4)]
    clock = Steps(T0)
    model = TenMinuteOutageModel(tmp_path, clock, status, duration, "limit")
    notices = []

    if restart:
        serve(store, model, clock, "wrapper-1", polls=1, notices=notices)
    serve(store, model, clock, "wrapper-2", polls=80, notices=notices)

    assert model.started[1] >= model.started[0] + duration + 15 * 60
    assert model.started[0] < T0 + 10 * 60 <= model.started[1]
    assert [replies(store, q.id) for q in questions] == [[ANSWER]] * 4
    assert nonces(model)[0] == nonces(model)[1]
    assert model.paid_at_start[:2] == [1, 1]
    ledger = json.loads((store.state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8"))
    assert [row["paid_dispatches_total"] for row in ledger["obligations"].values()] == [1] * 4
    assert notices == []  # the provider was back before a second failure, let alone a third


@pytest.mark.parametrize("status", [500, 529])
@pytest.mark.parametrize("duration", [0, 125], ids=["fast", "slow"])
@pytest.mark.parametrize("restart", [False, True], ids=["same-run", "restart"])
def test_four_questions_wait_through_an_outage_then_receive_one_answer_each(tmp_path, status, duration, restart):
    store = _store(tmp_path)
    questions = [_question(store, request_id=f"q-{n}") for n in range(4)]
    clock = Steps(T0)
    model = OutageModel(tmp_path, clock, status, duration, "limit", "limit", "limit", "answer")
    notices = NoticeLog(model)

    if restart:
        serve(store, model, clock, "wrapper-1", polls=3, notices=notices)
    serve(store, model, clock, "wrapper-2", polls=80, notices=notices)

    assert [replies(store, q.id) for q in questions] == [[ANSWER]] * 4
    assert len(notices) == 1
    assert notices.at_attempt == [3]
    assert model.started[1] >= model.started[0] + duration + 15 * 60
    assert model.started[2] >= model.started[1] + duration + 30 * 60
    assert model.started[3] >= model.started[2] + duration + 60 * 60
    assert len(set(nonces(model)[:4])) == 1
    assert model.paid_at_start[:4] == [1, 1, 1, 1]
    ledger = json.loads((store.state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8"))
    assert [row["paid_dispatches_total"] for row in ledger["obligations"].values()] == [1] * 4


def test_answer_already_sent_before_provider_failure_is_not_asked_again(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = OutageModel(tmp_path, clock, 500, 0, "answered", "answer")

    serve(store, model, clock, "wrapper-1", polls=15)

    assert len(model.turns) == 1
    assert replies(store, question.id) == [ANSWER]
    assert store.cursor(SEAT) == question.id


def test_saved_answer_is_delivered_without_another_model_turn(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = OutageModel(tmp_path, clock, 500, 0, "limit")

    def saved_spawn(argv, stdin):
        owed = model.current["owed_action"]
        model.turns.append(owed)
        _captured(Store(tmp_path), owed, ANSWER)
        return Stream(json.dumps(event) for event in model.limit)

    model.spawn = saved_spawn
    serve(store, model, clock, "wrapper-1", polls=15)

    assert len(model.turns) == 1
    assert replies(store, question.id) == [ANSWER]
    assert store.cursor(SEAT) == question.id


@pytest.mark.parametrize("damage", ["torn", "no-draft"])
def test_uncertain_saved_answer_is_not_released_or_resent(tmp_path, damage):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = OutageModel(tmp_path, clock, 500, 0, damage, "answer")

    with pytest.raises(DispatchRefused):
        serve(store, model, clock, "wrapper-1", polls=15)

    assert len(model.turns) == 1 and replies(store, question.id) == []
    assert store.cursor(SEAT) == ""


@pytest.mark.parametrize("before", [1, 3])
def test_one_notice_for_an_outage_that_continues_on_another_question(tmp_path, before):
    store = _store(tmp_path)
    first, second = _question(store, "q-1"), _question(store, "q-2")
    clock = Steps(T0)
    model = OutageModel(tmp_path, clock, 500, 0, "limit")
    notices = []
    serve(store, model, clock, "wrapper-1", polls=1 if before == 1 else 6, notices=notices)
    assert len(model.turns) == before and len(notices) == (1 if before == 3 else 0)
    assert store.list_unrouted_usage_notices() == []

    owed = model.turns[0]
    Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
    assert _cli(tmp_path, list(owed["argv"][3:]))[0] == 0
    serve(store, model, clock, "wrapper-2", polls=12, notices=notices)

    assert replies(store, first.id) == [ANSWER] and replies(store, second.id) == []
    assert len(model.turns) >= before + 3 and len(notices) == 1
    assert store.list_unrouted_usage_notices() == []


def test_a_later_different_failure_is_not_treated_as_an_outage(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = OutageModel(tmp_path, clock, 500, 0, "limit")
    model.limit.append({"type": "result", "is_error": True, "api_error_status": 400})

    serve(store, model, clock, "wrapper-1", polls=10)  # #9999: nothing saved, so an ordinary failed turn

    assert len(model.turns) == 2 and replies(store, question.id) == []
    assert not (store.attempt_record(SEAT, question.id) or {}).get("park_state")


def test_a_non_outage_failure_does_not_start_a_provider_wait(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    model = OutageModel(tmp_path, Steps(T0), 400, 0, "limit")

    serve(store, model, model.clock, "wrapper-1", polls=10)

    assert len(model.turns) == 2 and replies(store, question.id) == []
    assert not (store.attempt_record(SEAT, question.id) or {}).get("park_state")


def test_usage_limit_proof_takes_priority_over_a_500(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    events = claude_limit(T0 + 1800)
    next(event for event in events if event.get("type") == "result")["api_error_status"] = 500
    model = Model(tmp_path, "claude", "limit", limit=events)

    serve(store, model, Steps(T0), "wrapper-1", polls=1)

    saved = store.attempt_record(SEAT, question.id)
    assert saved.get("park_kind", "usage_limit") == "usage_limit"
    assert saved.get("wake_epoch") == T0 + 1830


def test_a_later_throttle_does_not_become_a_provider_outage(tmp_path):
    store = _store(tmp_path)
    question = _question(store)
    model = OutageModel(tmp_path, Steps(T0), 500, 0, "limit")
    model.limit.append({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}})

    serve(store, model, model.clock, "wrapper-1", polls=1)

    assert (store.attempt_record(SEAT, question.id) or {}).get("park_kind") != "outage"
    assert not store.dead_letter_attempts(SEAT).get("provider_outage")


def test_unrouted_outage_notice_is_retried_after_restart(tmp_path, monkeypatch):
    store = _store(tmp_path)
    question = _question(store)
    clock = Steps(T0)
    model = OutageModel(tmp_path, clock, 500, 0, "limit", "limit", "limit", "answer")
    calls = []
    original = loop.run_loop

    def notify(info):
        calls.append(info)
        return len(calls) > 1

    def run_with_unrouted_notice(*args, **kwargs):
        kwargs["on_escalate"] = notify
        return original(*args, **kwargs)

    monkeypatch.setattr(loop, "run_loop", run_with_unrouted_notice)
    serve(store, model, clock, "wrapper-1", polls=6)
    assert len(calls) == 1
    assert len(store.list_unrouted_usage_notices()) == 1
    serve(store, model, clock, "wrapper-2", polls=30)

    assert len(calls) == 2
    assert replies(store, question.id) == [ANSWER]
    assert store.list_unrouted_usage_notices() == []


# --- the join onto #1318: a failed resumed turn reports both its send facts (#1267) and its allowance facts (#1260)


def test_a_failed_resumed_turn_of_a_checked_agent_keeps_send_and_allowance_facts(tmp_path):
    from agenttalk.wrapper import run, session

    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    said = "You've hit your usage limit. Try again at Dec 12th, 2026 10:23 AM."
    # the send went through, then Codex stopped on the allowance (a refused send would make the failure unknown)
    sent = {"type": "command_execution", "command": "agenttalk send --from beta --to alpha -m x", "exit_code": 0,
            "status": "completed", "aggregated_output": "sent\n"}  # fmt: skip
    events = [{"type": "turn.started"}, {"type": "item.completed", "item": sent},
              {"type": "error", "message": said}, {"type": "turn.failed", "error": {"message": said}}]  # fmt: skip
    drive = run.make_drive(
        store, "beta", "codex", session.SessionState(cli="codex", codex_thread_id="old"), ["codex"],
        spawn=lambda _argv, _stdin: [json.dumps(e) for e in events], clock=lambda: 0.0, render=False,
        usage_limit_park=True,
    )  # fmt: skip
    checked = {"draft_path": "x", "operation": {}}  # a checked agent's turn carries what it owes
    record = {"id": "m1", "from": "alpha", "kind": "message", "body": "hi", "correlation_id": None,
              "request_id": None, "broadcast_id": None, "owed_action": checked}  # fmt: skip
    result = drive(record)
    assert not result.ok and result.failure_class == loop.CLASS_INFRA  # the resumed turn failed, not the session
    assert result.bus_action_attempted and not result.bus_action_infra and not result.bus_action_rejected
    assert result.bus_refusal is None
    assert (result.limit_fact, result.limit_provider) == ("throttled", "codex")
