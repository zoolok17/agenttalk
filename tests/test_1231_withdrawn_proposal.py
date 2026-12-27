"""A withdrawn proposal cannot receive a typed decision."""

import pytest

from agenttalk import cli, intents
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "carol", "bob"])
    store.set_role("carol", "lead")
    return store


def proposal(bus, rid="pp-example"):
    return bus.send(sender="alice", recipient="carol", kind="proposal", body="plan", meta={"request_id": rid})


def withdraw(bus, rid="pp-example"):
    return bus.send(sender="alice", recipient="carol", kind="rescind", body="withdrawn", meta={"request_id": rid})


@pytest.mark.parametrize("status", ["accepted", "rejected", "countered"])
@pytest.mark.parametrize("anchor", ["id", "request"])
def test_cli_refuses_withdrawn_proposal(bus, capsys, status, anchor):
    opener = proposal(bus)
    withdraw(bus)
    before = [m.id for m in bus.valid_messages()]
    target = ["--to-id", opener.id] if anchor == "id" else ["--to-request", "pp-example"]
    result = cli.main(["--root", str(bus.root), "reply", "--from", "carol", *target,
                       "--kind", "proposal-response", "--meta", f"status={status}", "-m", "answer"])
    assert result == 3
    assert "rescind" in capsys.readouterr().err.lower()
    assert [m.id for m in bus.valid_messages()] == before


def test_dashboard_refuses_withdrawn_proposal(bus):
    proposal(bus)
    withdraw(bus)
    bus.send(sender="bob", recipient="carol", kind="question", body="other", meta={"request_id": "pp-example"})
    before = [m.id for m in bus.valid_messages()]
    intent = bus.write_intent("reply", {"to_request": "pp-example", "body": "yes",
                                      "reply_kind": "proposal-response", "status": "accepted"})
    intents.drain_intents(bus, pid=123, max_per_tick=1)
    result = bus.read_intent(intent["intent_id"])
    assert result["state"] != Store.INTENT_APPLIED
    assert "rescind" in result["error"].lower()
    assert [m.id for m in bus.valid_messages()] == before


def test_open_proposal_still_accepts_decision(bus):
    opener = proposal(bus)
    answer = bus.send(sender="carol", recipient="alice", kind="proposal-response", body="yes",
                      meta={"request_id": "pp-example", "in_reply_to": opener.id, "status": "accepted"})
    assert answer.kind == "proposal-response"


def test_withdrawal_during_publication_refuses_decision(bus, monkeypatch):
    from contextlib import contextmanager

    opener = proposal(bus)
    real_lock = bus._retirement_lock
    fired = []

    @contextmanager
    def intercept():
        if not fired:
            fired.append(True)
            withdraw(bus)
        with real_lock():
            yield

    monkeypatch.setattr(bus, "_retirement_lock", intercept)
    with pytest.raises(ValueError, match="rescind"):
        bus.send(sender="carol", recipient="alice", kind="proposal-response", body="yes",
                 meta={"request_id": "pp-example", "in_reply_to": opener.id, "status": "accepted"})
    assert fired
    assert not [m for m in bus.messages_for("alice") if m.kind == "proposal-response"]
