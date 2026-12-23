"""#1194: what a seat's stop record does to each kind of message, pinned against master b69e3f10.

Gate on, one turn, three kinds of message, and the seat's entry in the ledger's ``breakers`` map in one of
eight states. Each case records: delivered, held or the crash; whether the message is still unread; and
whether the ledger and its recovery copy are byte-for-byte as before the turn.

Where this branch differs from master b69e3f10, by design:
- An entry that is present but not a dict (null, a list, text): master crashes (AttributeError) on the owed
  question and the operator question before any turn, leaving both unread and both files untouched. This
  branch still crashes on the owed question, as master does. The operator question skips admission here,
  so this branch reads the entry itself, before anything is written: a present but unreadable entry counts
  as stopped, the question stays unread, and neither file changes. A missing entry is a different case and
  stays as on master (delivered).
- A delivered operator question is read after its turn (it is no longer owed; that is #1194), where on
  master it stayed unread until answered.
"""

import json
from pathlib import Path

import pytest

from agenttalk.wrapper import loop
from test_owed_action_detection import _gate, _record_delivery_exhaustion, _store

HEADS = ("owed question", "operator question", "ordinary message")
ENTRIES = ("tripped", "config-blocked only", "empty", "null", "list", "text", "untripped", "missing")

HELD_UNTOUCHED = {"outcome": "held", "unread": True, "ledger untouched": True}
DELIVERED = {"outcome": "delivered", "unread": False}
# An owed question stays unread after its turn until it is answered; that is the same on master.
DELIVERED_OWED = {"outcome": "delivered", "unread": True}
MASTER_CRASH = {"outcome": "crash:AttributeError", "unread": True, "ledger untouched": True}
DAMAGED = ("null", "list", "text")
WORKING = ("empty", "untripped", "missing")

EXPECTED = {
    **{("owed question", entry): HELD_UNTOUCHED for entry in ("tripped", "config-blocked only")},
    **{("owed question", entry): DELIVERED_OWED for entry in WORKING},
    **{("owed question", entry): MASTER_CRASH for entry in DAMAGED},
    **{("operator question", entry): HELD_UNTOUCHED for entry in ("tripped", "config-blocked only", *DAMAGED)},
    **{("operator question", entry): DELIVERED for entry in WORKING},
    **{("ordinary message", entry): DELIVERED for entry in ENTRIES},
}


def _stop_record(store, entry: str):
    """A gate whose ledger holds a real tripped breaker, then the seat's entry rewritten in the main file only."""
    gate = _gate(store)
    for index in range(3):
        _record_delivery_exhaustion(store, gate, request_id=f"q-trip-{index}", compliance_dominant=True)
    if entry != "tripped":
        ledger = json.loads(gate.path.read_text(encoding="utf-8"))
        breakers = ledger["breakers"]
        if entry == "missing":
            del breakers["beta"]
        else:
            breakers["beta"] = {
                "config-blocked only": {**breakers["beta"], "tripped": False, "config_blocked": True},
                "untripped": {**breakers["beta"], "tripped": False, "config_blocked": False},
                "empty": {},
                "null": None,
                "list": [],
                "text": "tripped",
            }[entry]
        gate.path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    return gate


def _files(gate) -> tuple:
    return tuple(p.read_bytes() if p.exists() else None for p in (gate.path, gate.checkpoint_path))


def run_case(root: Path, head: str, entry: str) -> dict:
    """One turn for one kind of message and one entry state; a crash is recorded as an outcome."""
    store = _store(root)
    store.set_operator_facing("lead")
    gate = _stop_record(store, entry)
    meta = {
        "owed question": {"request_id": "q-compare"},
        "operator question": {"request_id": "esc-compare", "needs_operator": "true"},
        "ordinary message": {},
    }[head]
    kind = "message" if head == "ordinary message" else "question"
    inbound = store.send(sender="alpha", recipient="beta", kind=kind, body="x", meta=meta)
    before = _files(gate)
    calls = []

    def drive(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    try:
        loop.run_loop(store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_polls=1)
        outcome = "delivered" if calls == [inbound.id] else "held" if not calls else f"other:{calls}"
    except Exception as exc:  # noqa: BLE001 - master's crash is one of the outcomes being compared
        outcome = f"crash:{type(exc).__name__}"
    row = {"outcome": outcome, "unread": any(m.id == inbound.id for m in store.unread_for("beta"))}
    if outcome != "delivered":
        row["ledger untouched"] = _files(gate) == before
    return row


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("head", HEADS)
def test_stop_record_outcome_matches_the_pinned_table(tmp_path, head, entry):
    assert run_case(tmp_path, head, entry) == EXPECTED[(head, entry)]
