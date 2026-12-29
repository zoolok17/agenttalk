from pathlib import Path

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot, ResolverState
from test_1258_allowance_stop_waits import Steps
from test_owed_action_detection import _answer_reserved, _ledger, _record
from test_usage_park_loop import T0

run_subject = loop.run_loop


@pytest.fixture(params=[False, True], ids=["without-check", "with-check"])
def run_on_path(request, monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _: "dead")
    monkeypatch.setattr(DetectionCommitGate, "_live_dispatch_fence_owned", lambda _: True)

    def run(store, agent, drive, **kwargs):
        if request.param:
            store.write_waiting(agent, {"mode": "wrapper-loop", "wrapper_generation": "test", "pid": 7})
            policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {}}, agent)
            kwargs["commit_gate"] = DetectionCommitGate(store, agent, policy, fence="test")
            run.last_gate = kwargs["commit_gate"]
        return run_subject(store, agent, drive, **kwargs)

    run.checked = request.param
    return run


def test_unreadable_position_is_not_treated_as_empty(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    path = store.state_dir / "beta.cursor"
    original = Path.read_text

    def read(p, *args, **kwargs):
        if p == path:
            raise PermissionError("locked")
        return original(p, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(ValueError, match="Check the read position"):
        store.cursor("beta")


@pytest.mark.parametrize("scoped", [False, True])
def test_completed_turn_is_not_redriven_after_position_error(tmp_path, monkeypatch, scoped, run_on_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    msg = store.send(sender="alpha", recipient="beta", body="work", kind="task", meta={"request_id": "rq-1237"})
    locked = [False]
    original = Path.read_text

    def read(path, *args, **kwargs):
        if locked[0] and path == store.state_dir / "beta.cursor":
            raise PermissionError("locked")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    calls, delays = [], []

    def drive(record):
        calls.append(record["id"])
        store.send(
            sender="beta",
            recipient="alpha",
            kind="task-response",
            body="done",
            meta={"request_id": "rq-1237", "in_reply_to": msg.id, "status": "done"},
        )
        locked[0] = True
        return True

    with pytest.raises(ValueError) as error:
        run_on_path(store, "beta", drive, max_turns=1, max_polls=1, sleep=delays.append)
    assert "beta.cursor" in str(error.value) and "Check the read position" in str(error.value)
    if run_on_path.checked:
        status = run_on_path.last_gate.status()
        assert status["agent"] == "beta" and status["status"] == "BLOCKED"
        assert "reading position" in status["reason"] and "start the agent again" in status["reason"]
    assert bool(delays) == run_on_path.checked
    locked[0] = False
    args = {"only_request_id": msg.meta.get("request_id")} if scoped else {}
    recovered = run_on_path(
        store,
        "beta",
        lambda record: calls.append(record["id"]) or True,
        max_turns=1,
        max_polls=12,
        sleep=lambda _: None,
        **args,
    )
    assert calls == [msg.id]
    if scoped:
        assert store.thread_seen("beta", "rq-1237") == msg.id, (recovered, run_on_path.checked)
        assert recovered == int(run_on_path.checked)
        assert store.cursor("beta") == ""


def test_finished_at_attempt_ceiling_is_not_set_aside(tmp_path, run_on_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="work", kind="task")
    store.record_attempt_start("beta", message.to_dict(), attempt_id="012345abcdef", at="2026-01-01T00:00:00Z")
    attempts = store.dead_letter_attempts("beta")
    attempts["messages"][message.id].update(turn_finished_at="2026-01-01T00:01:00Z", in_progress=False)
    store._write_attempts("beta", attempts)
    turns = []
    run_on_path(store, "beta", lambda r: turns.append(r["id"]), k_escalate=1, max_polls=1, sleep=lambda _: None)
    assert turns == []
    assert store.cursor("beta") >= message.id
    assert store.dead_lettered_count("beta") == 0


def test_busy_position_is_rechecked_before_starting_a_turn(tmp_path, monkeypatch, run_on_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="work", kind="task")
    original_fetch, original_read = loop.recv_api.next_record, Path.read_text
    locked, delays, turns = [False], [], []

    def fetch(*args, **kwargs):
        record = original_fetch(*args, **kwargs)
        if record:
            locked[0] = True
        return record

    def read(path, *args, **kwargs):
        if locked[0] and path == store.state_dir / "beta.cursor":
            raise PermissionError("locked")
        return original_read(path, *args, **kwargs)

    def sleep(delay):
        assert not turns
        delays.append(delay)
        if len(delays) == 2:
            locked[0] = False

    monkeypatch.setattr(loop.recv_api, "next_record", fetch)
    monkeypatch.setattr(Path, "read_text", read)
    run_on_path(
        store,
        "beta",
        lambda record: turns.append(record["id"]) or True,
        sleep=sleep,
        clock=lambda: 0,
        max_polls=1,
        max_turns=1,
    )
    assert delays == [1, 1]
    assert len(turns) == 1


def test_one_time_answer_does_not_read_position_after_drive(tmp_path, monkeypatch, run_on_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="work", kind="task", meta={"request_id": "rq-one"})
    original = store.cursor
    finished, reads = [False], []

    def checked(agent):
        if finished[0]:
            reads.append(agent)
        return original(agent)

    monkeypatch.setattr(store, "cursor", checked)

    def drive(_record):
        finished[0] = True
        return True

    run_on_path(store, "beta", drive, only_request_id="rq-one", max_turns=1, max_polls=1, sleep=lambda _: None)
    assert len(reads) == (2 if run_on_path.checked else 0)


def test_one_time_waits_for_busy_position_before_polling(tmp_path, monkeypatch, run_on_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="work", kind="task", meta={"request_id": "rq-poll"})
    original = Path.read_text
    locked, waits, turns = [True], [], []

    def read(path, *args, **kwargs):
        if locked[0] and path == store.state_dir / "beta.cursor":
            raise PermissionError("locked")
        return original(path, *args, **kwargs)

    def sleep(delay):
        assert not turns
        waits.append(delay)
        if len(waits) == 2:
            locked[0] = False

    monkeypatch.setattr(Path, "read_text", read)
    run_on_path(
        store,
        "beta",
        lambda record: turns.append(record["id"]) or True,
        only_request_id="rq-poll",
        clock=lambda: 0,
        sleep=sleep,
        max_polls=1,
        max_turns=1,
    )
    assert waits == [1, 1]
    assert turns == [message.id]


@pytest.mark.parametrize("scoped", [False, True])
def test_gate_recovers_finished_ledger_before_drive(tmp_path, monkeypatch, scoped):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _: "dead")
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {}}, "beta")
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "g1", "wait_token": "g1", "pid": 7})
    gate = DetectionCommitGate(store, "beta", policy, fence="g1")
    message = store.send(sender="alpha", recipient="beta", body="work", kind="question", meta={"request_id": "rq-gate"})
    record = _record(store, "rq-gate" if scoped else None)
    authorized = gate.authorize_no_admission_drive(record, gate.admit_or_finalize(record))
    answer = store.send(
        sender="beta", recipient="alpha", body="answer", meta={"request_id": "rq-gate", "in_reply_to": message.id}
    )
    retained = gate.record_no_admission_success(record, authorized)

    def fail_projection(_record):
        raise OSError("position unavailable")

    monkeypatch.setattr(gate, "_advance_record_cursor", fail_projection)
    result = gate.finalize(record, retained, expected_revision=retained.ledger_revision)
    assert result.state == ResolverState.INDETERMINATE
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "g2", "wait_token": "g2", "pid": 7})
    restarted = DetectionCommitGate(store, "beta", policy, fence="g2")
    calls = []
    run_subject(
        store,
        "beta",
        lambda record: calls.append(record),
        commit_gate=restarted,
        only_request_id="rq-gate" if scoped else None,
        clock=lambda: 0,
        sleep=lambda _: None,
        max_polls=2,
    )
    assert calls == []
    assert _ledger(restarted)["no_admission_claims"][message.id]["terminal_evidence_id"] == answer.id
    assert (store.thread_seen("beta", "rq-gate") if scoped else store.cursor("beta")) == message.id


@pytest.mark.parametrize(("initial_scoped", "scoped"), [(False, False), (True, True), (False, True)])
def test_admitted_gate_recovers_its_terminal_ledger(tmp_path, monkeypatch, initial_scoped, scoped):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _: "dead")
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {"beta": {"grade": DETECTION_GRADE}}}, "beta")
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "g1", "wait_token": "g1", "pid": 7})
    gate = DetectionCommitGate(store, "beta", policy, fence="g1")
    monkeypatch.setattr(gate, "_live_dispatch_fence_owned", lambda: True)
    message = store.send(
        sender="alpha", recipient="beta", body="work", kind="question", meta={"request_id": "rq-admitted"}
    )
    record = _record(store, "rq-admitted" if initial_scoped else None)
    _answer_reserved(tmp_path, gate, record)
    terminal = gate.resolve(record)

    def fail_projection(_record):
        raise OSError("position unavailable")

    monkeypatch.setattr(gate, "_advance_record_cursor", fail_projection)
    assert gate.finalize(record, terminal).state == ResolverState.INDETERMINATE
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "g2", "wait_token": "g2", "pid": 7})
    restarted = DetectionCommitGate(store, "beta", policy, fence="g2")
    calls = []
    run_subject(
        store,
        "beta",
        lambda record: calls.append(record),
        commit_gate=restarted,
        only_request_id="rq-admitted" if scoped else None,
        clock=lambda: 0,
        sleep=lambda _: None,
        max_polls=2,
    )
    assert calls == []
    assert (store.thread_seen("beta", "rq-admitted") if scoped else store.cursor("beta")) == message.id


def test_exhausted_projection_identifies_the_agent_and_explains_restart(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _: "dead")
    monkeypatch.setattr(DetectionCommitGate, "_live_dispatch_fence_owned", lambda _: True)
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {"beta": {"grade": DETECTION_GRADE}}}, "beta")
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "g1", "wait_token": "g1", "pid": 7})
    gate = DetectionCommitGate(store, "beta", policy, fence="g1")
    store.send(sender="alpha", recipient="beta", body="work", kind="question", meta={"request_id": "rq-block"})
    record = _record(store)
    _answer_reserved(tmp_path, gate, record)
    original = gate._advance_record_cursor

    def unavailable(_record):
        raise OSError("position unavailable")

    monkeypatch.setattr(gate, "_advance_record_cursor", unavailable)
    for _ in range(12):
        gate.finalize(record, gate.resolve(record))
    status = gate.status()
    assert status["agent"] == "beta" and status["status"] == "BLOCKED"
    assert "could not save its reading position" in status["reason"]
    monkeypatch.setattr(gate, "_advance_record_cursor", original)
    assert gate.resolve(record).state == ResolverState.BLOCKED
    assert "start the agent again" in status["reason"]


@pytest.mark.parametrize("resolution", [None, "withdrawn", "answered"])
def test_third_connection_failure_does_not_start_a_fourth_turn(tmp_path, monkeypatch, resolution, run_on_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    message = store.send(
        sender="alpha", recipient="beta", body="work", kind="task", meta={"request_id": "rq-connection"}
    )
    clock = Steps(T0, step=60)
    calls = []
    original = store.dead_letter
    locked = [False]

    def dispose(*args, **kwargs):
        if locked[0]:
            raise PermissionError("locked")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "dead_letter", dispose)

    def drive(record):
        calls.append(record["id"])
        if len(calls) == 3:
            locked[0] = True
        return loop.DriveOutcome(
            ok=False,
            failure_class=loop.CLASS_INFRA,
            limit_fact="outage",
            limit_detail="connection",
            limit_provider="claude",
        )

    for elapsed in (0, 900, 4500):
        clock.t = T0 + elapsed
        try:
            run_on_path(
                store,
                "beta",
                drive,
                clock=clock.now,
                sleep=clock.sleep,
                now_iso=clock.iso,
                max_polls=1,
                wrapper_generation="generation",
                usage_limit_park=True,
            )
        except ValueError:
            assert locked[0]
    locked[0] = False
    if resolution == "withdrawn":
        store.send(sender="alpha", recipient="beta", kind="rescind", body="stop", meta={"request_id": "rq-connection"})
    elif resolution == "answered":
        store.send(
            sender="beta",
            recipient="alpha",
            kind="task-response",
            body="answer",
            meta={"request_id": "rq-connection", "in_reply_to": message.id, "status": "done"},
        )
    clock.t = T0 + 7200
    run_on_path(
        store,
        "beta",
        drive,
        clock=clock.now,
        sleep=clock.sleep,
        now_iso=clock.iso,
        max_polls=1,
        wrapper_generation="generation",
        usage_limit_park=True,
    )
    assert calls == [message.id] * 3
    assert store.cursor("beta") >= message.id
    assert store.dead_lettered_count("beta") == (0 if resolution else 1)


@pytest.mark.parametrize(
    ("saved_mode", "current_mode", "matches"),
    [
        ("global", "global", True),
        ("scoped", "scoped", True),
        ("global", "scoped", True),
        ("scoped", "global", False),
        ("invalid", "scoped", False),
    ],
)
def test_finalized_disposition_accepts_only_safe_mode_transition(saved_mode, current_mode, matches):
    from agenttalk.wrapper.obligations import Resolution

    claim = {"state": "finalized", "resolution": "not_owed", "terminal_evidence_id": None}
    disposition = {"inbound_id": "message", "mode": saved_mode, "state": "not_owed"}
    record = {"id": "message", "mode": current_mode}
    resolution = Resolution(ResolverState.NOT_OWED, "")
    assert (
        DetectionCommitGate._exact_no_admission_disposition_matches(claim, disposition, record, resolution) is matches
    )
    disposition["inbound_id"] = "other"
    assert not DetectionCommitGate._exact_no_admission_disposition_matches(claim, disposition, record, resolution)
