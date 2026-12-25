"""Captured replies and escalations retry as the agent served by the wrapper."""

import pytest

from agenttalk.store import Store
from test_1257_refused_send_checked_seat import _cli
from test_owed_action_detection import _gate, _question, _record, _store


@pytest.mark.parametrize("escalation", [False, True], ids=["reply", "escalation"])
@pytest.mark.parametrize("foreign", ["normal", "none", "root", "all"])
def test_captured_send_retries_as_served_agent(tmp_path, monkeypatch, escalation, foreign):
    if foreign == "normal":
        for name in ("AGENTTALK_SELF", "AGENTTALK_TURN_STORE", "AGENTTALK_ROOT"):
            monkeypatch.delenv(name, raising=False)
    store = _store(tmp_path)
    other = _store(tmp_path / "other")
    _question(store, escalation_required=True) if escalation else _question(store)
    gate = _gate(store)
    record = _record(store)
    admitted = gate.admit_or_finalize(record)
    permit = gate.reserve_dispatch(admitted, purpose="initial")
    dispatched = gate.dispatch_record(record, permit)
    permit.draft_path.write_text("saved answer", encoding="utf-8")

    def fail_publish(*_args, **_kwargs):
        raise OSError(28, "simulated full disk")

    if foreign != "normal":
        monkeypatch.setenv("AGENTTALK_SELF", "lead")
        monkeypatch.setenv("AGENTTALK_TURN_STORE", str(store.dir))
    with monkeypatch.context() as child:
        child.setenv("AGENTTALK_SELF", "beta")
        child.setattr(Store, "send", fail_publish)
        code, error = _cli(tmp_path, dispatched["owed_action"]["argv"][3:])
    assert code != 0 and "simulated full disk" in error
    assert store.read_operation_intent("beta", permit.nonce)["state"] != "published"
    assert not [message for message in store.valid_messages() if message.sender == "beta"]
    gate.mark_dispatch_result(permit, action_attempted=True, action_infra=True)
    assert gate.record_retry_barrier(
        admitted.key, category="operation_infra", expected_revision=gate.resolve(record).scoped_revision
    )
    if foreign in ("root", "all"):
        monkeypatch.setenv("AGENTTALK_ROOT", str(other.root))
    if foreign == "all":
        monkeypatch.setenv("AGENTTALK_TURN_STORE", str(other.dir))
    elif foreign == "root":
        monkeypatch.setenv("AGENTTALK_SELF", "beta")
    assert gate.retry_captured_operation(permit, record)
    sent = [message for message in store.valid_messages() if message.sender == "beta"]
    assert len(sent) == 1
    assert sent[0].body == "saved answer"
    assert sent[0].recipient == ("lead" if escalation else "alpha")
    assert other.valid_messages() == []
