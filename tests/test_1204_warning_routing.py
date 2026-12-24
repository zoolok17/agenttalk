"""A stopped operator contact can still alert an unambiguous lead."""

from pathlib import Path

import pytest

from agenttalk import cli
from test_owed_action_detection import _gate, _ledger, _record_delivery_exhaustion, _store


def _configure(store, *, contact="beta", leads=("lead",)):
    cfg = store.load_config()
    cfg["operator_facing"] = contact
    cfg["roles"] = dict.fromkeys(leads, "lead")
    store._write_config(cfg)


def _trip(store):
    gate = _gate(store)
    for index in range(3):
        _record_delivery_exhaustion(store, gate, request_id=f"warning-{index}", compliance_dominant=True)
    return gate


def _alerts(store):
    return [m for m in store.valid_messages() if (m.meta or {}).get("compliance_breaker_alert_generation")]


def _pending(gate):
    breaker = _ledger(gate)["breakers"]["beta"]
    return breaker["alerts"][str(breaker["generation"])]["state"] == "pending"


@pytest.mark.parametrize("contact,leads", [("beta", ("lead",)), (None, ("beta", "lead"))])
def test_breaker_warning_reaches_other_lead_once(tmp_path: Path, contact, leads):
    store = _store(tmp_path)
    _configure(store, contact=contact, leads=leads)
    gate = _trip(store)
    gate._reconcile_compliance_breaker_alert()
    assert [m.recipient for m in _alerts(store)] == ["lead"]


@pytest.mark.parametrize("leads", [(), ("beta",), ("lead", "gamma")])
def test_ambiguous_or_absent_lead_keeps_warning_and_hold(tmp_path: Path, leads):
    store = _store(tmp_path)
    _configure(store, leads=leads)
    gate = _trip(store)
    assert _pending(gate)
    assert not _alerts(store)
    items = cli._collect_attention_items(store, for_agent=None, roster=store.load_config()["agents"])
    assert any(item["item_id"] == "config_blocked:beta" for item in items)
    if leads == ("lead", "gamma"):
        _configure(store, leads=("lead",))
        assert gate._reconcile_compliance_breaker_alert()
        assert [m.recipient for m in _alerts(store)] == ["lead"]


def test_previously_queued_warning_routes_after_lead_added(tmp_path: Path):
    store = _store(tmp_path)
    _configure(store, leads=())
    gate = _trip(store)
    assert _pending(gate)
    _configure(store, leads=("lead",))
    assert gate._reconcile_compliance_breaker_alert()
    assert [m.recipient for m in _alerts(store)] == ["lead"]


def test_other_contact_still_receives_warning(tmp_path: Path):
    store = _store(tmp_path)
    _configure(store, contact="gamma", leads=("lead",))
    _trip(store)
    assert [m.recipient for m in _alerts(store)] == ["gamma"]


@pytest.mark.parametrize("contact,leads", [("gamma", ("lead",)), (None, ("gamma",))])
def test_stopped_original_recipient_still_receives_warning(tmp_path: Path, contact, leads):
    store = _store(tmp_path)
    _configure(store, contact=contact, leads=leads)
    contact_gate = _gate(store, agent="gamma")
    with store._exclusive_lock(contact_gate.path.with_suffix(".lock"), timeout=10.0):
        ledger = contact_gate._load()
        contact_gate._breaker_state(ledger)["tripped"] = True
        contact_gate._write(ledger)
    _trip(store)
    assert [m.recipient for m in _alerts(store) if m.sender == "beta"] == ["gamma"]


@pytest.mark.parametrize("notice", ["launch", "parked"])
def test_other_lead_receives_stop_notice(tmp_path: Path, notice):
    store = _store(tmp_path)
    _configure(store)
    if notice == "launch":
        assert cli._launch_config_blocked_notifier(store, "beta")("cannot start")
        subject = "wrapper launch config-blocked"
    else:
        info = {
            "failure_class": "config_blocked",
            "agent": "beta",
            "msg_id": "m",
            "from": "alpha",
            "kind": "question",
            "attempts": 1,
        }
        assert cli._dead_letter_notifier(store, "beta")(info, disposed=False)
        subject = "wrapper config-blocked"
    assert len([m for m in store.messages_for("lead") if m.subject == subject]) == 1


def test_stopped_alternate_lead_leaves_warning_queued(tmp_path: Path):
    store = _store(tmp_path)
    _configure(store)
    lead_gate = _gate(store, agent="lead")
    with store._exclusive_lock(lead_gate.path.with_suffix(".lock"), timeout=10.0):
        ledger = lead_gate._load()
        lead_gate._breaker_state(ledger)["tripped"] = True
        lead_gate._write(ledger)
    gate = _trip(store)
    assert _pending(gate)
    assert not _alerts(store)
    assert store.read_config_blocked_hold("beta") is not None
