"""The operator's open question does not trip the checked-seat breaker."""

from contextlib import contextmanager

import pytest

from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import ResolverState
from test_owed_action_detection import _gate, _ledger, _question, _record, _store as _raw_store


def _store(tmp_path):
    store = _raw_store(tmp_path)
    store.set_operator_facing("beta")
    return store


def _failed(store, gate, rid):
    record = _record(store)
    assert record["meta"]["request_id"] == rid
    admission = gate.admit_or_finalize(record)
    assert admission.key is not None
    permit = gate.reserve_dispatch(admission, purpose="initial")
    gate.dispatch_record(record, permit)
    gate.mark_dispatch_result(permit, action_attempted=False)
    current = gate.resolve(record)
    result = gate.delivery_failed(record, admission.key, reason="no answer", expected_revision=current.scoped_revision)
    return result, admission.key


def test_operator_question_is_set_aside_without_increasing_breaker(tmp_path):
    store = _store(tmp_path)
    question = _question(store, needs_operator="true")
    gate = _gate(store)
    result, _ = _failed(store, gate, "q-1")
    assert result.state == ResolverState.DELIVERY_EXHAUSTED
    assert result.reason == "waiting for the operator"
    assert _ledger(gate)["breakers"].get("beta", {}).get("owed_action_cap_exhaustions_consecutive", 0) == 0
    assert gate.delivery_status("q-1", "alpha")["state"] == "delivery_failed"
    assert store.cursor("beta") == question.id


@pytest.mark.parametrize("meta", [{}, {"dead_letter": "true"}, {"escalation_required": "true"}])
def test_non_operator_or_mandatory_escalation_still_counts(tmp_path, meta):
    store = _raw_store(tmp_path)
    _question(store, needs_operator="true", **meta) if meta else _question(store)
    gate = _gate(store)
    _failed(store, gate, "q-1")
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_damaged_closed_thread_file_counts_as_master(tmp_path):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    (store.state_dir / "beta.threadstate.json").write_text("{", encoding="utf-8")
    _failed(store, gate, "q-1")
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_no_operator_contact_counts_as_master(tmp_path):
    store = _store(tmp_path)
    store.set_operator_facing(None)
    _question(store, needs_operator="true")
    gate = _gate(store)
    result, _ = _failed(store, gate, "q-1")
    assert result.reason == "no answer"
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_operator_question_infrastructure_failure_uses_existing_accounting(tmp_path):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    record = _record(store)
    admission = gate.admit_or_finalize(record)
    permit = gate.reserve_dispatch(admission, purpose="initial")
    gate.dispatch_record(record, permit)
    gate.mark_dispatch_result(permit, action_attempted=False, action_infra=True)
    current = gate.resolve(record)
    result = gate.delivery_failed(
        record, admission.key, reason="provider failure", expected_revision=current.scoped_revision
    )
    assert result.reason == "provider failure"
    assert _ledger(gate)["breakers"]["beta"]["proof_infra_exhaustions_consecutive"] == 1


def test_closed_state_damaged_after_early_read_counts_at_commit(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    original = gate._is_pending_operator_question

    def changed(*args):
        pending = original(*args)
        assert pending
        (store.state_dir / "beta.threadstate.json").write_text("{", encoding="utf-8")
        return pending

    monkeypatch.setattr(gate, "_is_pending_operator_question", changed)
    result, _ = _failed(store, gate, "q-1")
    assert result.reason == "no answer"
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_contact_changed_after_early_read_counts_at_commit(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    original = gate._is_pending_operator_question

    def changed(*args):
        pending = original(*args)
        assert pending
        config = store.load_config()
        config["operator_facing"] = "gamma"
        store._write_config(config)
        return pending

    monkeypatch.setattr(gate, "_is_pending_operator_question", changed)
    result, _ = _failed(store, gate, "q-1")
    assert result.reason == "no answer"
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_contact_unreadable_after_early_read_counts_at_commit(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    original = gate._is_pending_operator_question

    def unreadable():
        raise RuntimeError("contact unavailable")

    def changed(*args):
        pending = original(*args)
        assert pending
        monkeypatch.setattr(store, "operator_facing", unreadable)
        return pending

    monkeypatch.setattr(gate, "_is_pending_operator_question", changed)
    result, _ = _failed(store, gate, "q-1")
    assert result.reason == "no answer"
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_contact_lock_unavailable_counts_as_on_master(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    record = _record(store)
    admission = gate.admit_or_finalize(record)
    permit = gate.reserve_dispatch(admission, purpose="initial")
    gate.dispatch_record(record, permit)
    gate.mark_dispatch_result(permit, action_attempted=False)
    current = gate.resolve(record)

    @contextmanager
    def unavailable(**_kwargs):
        raise TimeoutError("contact lock unavailable")
        yield

    monkeypatch.setattr(store, "_config_lock", unavailable)
    result = gate.delivery_failed(record, admission.key, reason="no answer", expected_revision=current.scoped_revision)
    assert result.reason == "no answer"
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"needs_operator": "yes"},
        {"needs_operator": "1"},
        {"needs_operator": "true", "dead_letter": "true"},
        {"needs_operator": "true", "escalation_required": "true"},
    ],
)
def test_ordinary_question_does_not_take_operator_config_lock(tmp_path, monkeypatch, meta):
    store = _raw_store(tmp_path)
    _question(store, **meta)
    gate = _gate(store)
    record = _record(store)
    admission = gate.admit_or_finalize(record)
    permit = gate.reserve_dispatch(admission, purpose="initial")
    gate.dispatch_record(record, permit)
    gate.mark_dispatch_result(permit, action_attempted=False)
    current = gate.resolve(record)
    calls = []
    original = store._config_lock

    def observed(**kwargs):
        calls.append(True)
        return original(**kwargs)

    monkeypatch.setattr(store, "_config_lock", observed)
    gate.delivery_failed(record, admission.key, reason="no answer", expected_revision=current.scoped_revision)
    assert not calls
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_manual_close_written_after_early_read_counts_if_not_finalized(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    original = gate._is_pending_operator_question

    def changed(*args):
        pending = original(*args)
        assert pending
        store._write_threadstate("beta", {"q-1": {"closed": True}})
        return pending

    monkeypatch.setattr(gate, "_is_pending_operator_question", changed)
    result, _ = _failed(store, gate, "q-1")
    assert result.reason == "no answer"
    assert _ledger(gate)["breakers"]["beta"]["owed_action_cap_exhaustions_consecutive"] == 1


def test_reversed_messages_still_choose_first_question(tmp_path):
    store = _store(tmp_path)
    first = _question(store, needs_operator="true")
    _question(store, needs_operator="true")
    gate = _gate(store)
    record = _record(store)
    assert record["id"] == first.id
    snapshot = gate._operator_wait_snapshot(record)
    assert gate._is_pending_operator_question(record, list(reversed(store.valid_messages())), snapshot)


def test_second_question_on_same_thread_is_not_exempt(tmp_path):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    second = _question(store, needs_operator="true")
    gate = _gate(store)
    record = dict(_record(store), id=second.id)
    assert not gate._is_pending_operator_question(record, store.valid_messages(), gate._operator_wait_snapshot(record))


def test_replay_keeps_wait_reason_and_does_not_count_twice(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    monkeypatch.setattr(gate, "_advance_record_cursor", lambda _: (_ for _ in ()).throw(OSError("crash")))
    result, key = _failed(store, gate, "q-1")
    assert result.state == ResolverState.INDETERMINATE
    ledger = _ledger(gate)
    assert ledger["obligations"][key.digest]["delivery_failure_reason"] == "waiting for the operator"
    assert sum(row["transition"] == "OPERATOR_WAIT_EXHAUSTION_NOT_COUNTED" for row in ledger["transitions"]) == 1
    restarted = _gate(store)
    record = _record(store)
    resolution = restarted.resolve(record)
    final = restarted.finalize(record, resolution)
    assert final.state == ResolverState.DELIVERY_EXHAUSTED
    assert restarted.delivery_status("q-1", "alpha")["reason"] == "waiting for the operator"
    assert store.cursor("beta") == record["id"]
    assert (
        sum(row["transition"] == "OPERATOR_WAIT_EXHAUSTION_NOT_COUNTED" for row in _ledger(restarted)["transitions"])
        == 1
    )


def test_operator_question_still_gets_two_turns_before_waiting(tmp_path):
    store = _store(tmp_path)
    _question(store, needs_operator="true")
    gate = _gate(store)
    calls = []

    def drive(_record):
        calls.append(True)
        return loop.DriveOutcome(ok=True)

    loop.run_loop(store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_polls=8)
    assert len(calls) == 2
    assert gate.delivery_status("q-1", "alpha")["reason"] == "waiting for the operator"


def test_operator_wait_does_not_reset_earlier_failure_count(tmp_path):
    store = _store(tmp_path)
    _question(store, "q-1")
    _question(store, "q-2", needs_operator="true")
    gate = _gate(store)
    _failed(store, gate, "q-1")
    _failed(store, gate, "q-2")
    breaker = _ledger(gate)["breakers"]["beta"]
    assert breaker["owed_action_cap_exhaustions_consecutive"] == 1
    assert breaker["tripped"] is False


def test_three_operator_waits_do_not_trip_and_later_answer_arrives(tmp_path):
    store = _store(tmp_path)
    for index in range(3):
        _question(store, f"q-{index}", needs_operator="true")
    gate = _gate(store)
    for index in range(3):
        result, _ = _failed(store, gate, f"q-{index}")
        assert result.reason == "waiting for the operator"
    assert _ledger(gate)["breakers"].get("beta", {}).get("tripped") is not True
    answer = store.send_operator_answer_atomic(actor="beta", request_id="q-0", body="blue")
    assert answer.ok


@pytest.mark.parametrize("contact_moved", [False, True], ids=["non-contact", "contact-moved"])
def test_operator_questions_at_non_contact_still_trip_and_warn(tmp_path, contact_moved):
    store = _raw_store(tmp_path)
    if contact_moved:
        store.set_operator_facing("beta")
    for index in range(3):
        _question(store, f"q-{index}", needs_operator="true")
    if contact_moved:
        store.set_operator_facing("lead")
    gate = _gate(store)
    for index in range(3):
        result, _ = _failed(store, gate, f"q-{index}")
        assert result.reason == "no answer"
    breaker = _ledger(gate)["breakers"]["beta"]
    assert breaker["owed_action_cap_exhaustions_consecutive"] == 3
    assert breaker["tripped"] is True
    warning = _record(store, agent="lead")
    assert warning["meta"]["compliance_breaker_agent"] == "beta"


def test_breaker_alert_waits_without_stopping_receiving_seat(tmp_path):
    store = _raw_store(tmp_path)
    for index in range(3):
        _question(store, f"q-{index}")
    beta = _gate(store)
    for index in range(3):
        _failed(store, beta, f"q-{index}")
    assert _ledger(beta)["breakers"]["beta"]["tripped"] is True
    lead = _gate(store, agent="lead")
    record = _record(store, agent="lead")
    assert record["meta"]["compliance_breaker_agent"] == "beta"
    admission = lead.admit_or_finalize(record)
    permit = lead.reserve_dispatch(admission, purpose="initial")
    lead.dispatch_record(record, permit)
    lead.mark_dispatch_result(permit, action_attempted=False)
    current = lead.resolve(record)
    result = lead.delivery_failed(record, admission.key, reason="no answer", expected_revision=current.scoped_revision)
    assert result.reason == "waiting for the operator"
    assert _ledger(lead)["breakers"].get("lead", {}).get("owed_action_cap_exhaustions_consecutive", 0) == 0
