"""#1194: what a seat's stop record does to each kind of message, pinned against master b69e3f10.

Gate on, three kinds of message, and the seat's entry in the ledger's ``breakers`` map in one of eight states.
The seat is really stopped first; the message is queued; only then is the entry rewritten, in the main ledger
file only, so its recovery copy (the checkpoint) still holds the real stop when the loop looks for work. Each
case records: delivered, held or the crash, and whether the message is still unread. A held message also
records whether the ledger and its recovery copy are byte-for-byte as before; a damaged entry records instead
whether the record was restored (the seat still stopped) and whether the recovery copy is still good.

This test does not run master. It pins this branch's outcomes; master's outcomes come from running these
same cases (``run_case``, in this order: stop, queue, damage) against an export of master b69e3f10 on
2026-12-23 (PR-C1 round 8): master gave the same outcome in every cell except the ones listed below.

Where this branch differs from master b69e3f10, by design:
- An entry that is present but not a dict (null, a list, text): master crashes (AttributeError) on the owed
  question and the operator question before any turn, and it delivers an ordinary message but then writes the
  damage over the good recovery copy. Here such an entry makes the whole ledger unreadable
  (#1194, one rule in ``_validate_ledger``), like any other damage to that file, so the first look for work
  restores it from the recovery copy and the next one handles the message: both questions wait for the stop
  to clear, an ordinary message is delivered once, and the recovery copy stays good. A missing entry is a
  different case and stays as on master (delivered).
- A delivered operator question is read after its turn (it is no longer owed; that is #1194), where on
  master it stayed unread until answered.
"""

import json
from pathlib import Path

import pytest

from agenttalk.wrapper import loop, recv_api
from agenttalk.wrapper.obligations import ResolverState
from test_owed_action_detection import _gate, _record_delivery_exhaustion, _store

HEADS = ("owed question", "operator question", "ordinary message")
ENTRIES = ("tripped", "config-blocked only", "empty", "null", "list", "text", "untripped", "missing")

HELD_UNTOUCHED = {"outcome": "held", "unread": True, "ledger untouched": True}
DELIVERED = {"outcome": "delivered", "unread": False}
# An owed question stays unread after its turn until it is answered; that is the same on master.
DELIVERED_OWED = {"outcome": "delivered", "unread": True}
RESTORED = {"restored, still stopped": True, "recovery copy good": True}
DAMAGED = ("null", "list", "text")
WORKING = ("empty", "untripped", "missing")

EXPECTED = {
    **{("owed question", entry): HELD_UNTOUCHED for entry in ("tripped", "config-blocked only")},
    **{("owed question", entry): DELIVERED_OWED for entry in WORKING},
    **{("operator question", entry): HELD_UNTOUCHED for entry in ("tripped", "config-blocked only")},
    **{("operator question", entry): DELIVERED for entry in WORKING},
    **{(head, entry): {"outcome": "held", "unread": True, **RESTORED} for head in HEADS[:2] for entry in DAMAGED},
    **{("ordinary message", entry): {**DELIVERED, **RESTORED} for entry in DAMAGED},
    **{("ordinary message", entry): DELIVERED for entry in ("tripped", "config-blocked only", *WORKING)},
}


def _stop_record(store):
    """A gate whose ledger (and its recovery copy) holds a real tripped breaker for beta."""
    gate = _gate(store)
    for index in range(3):
        _record_delivery_exhaustion(store, gate, request_id=f"q-trip-{index}", compliance_dominant=True)
    return gate


def _set_entry(gate, entry: str) -> None:
    """Rewrite beta's entry in the main ledger file only; the recovery copy keeps what it had."""
    if entry == "tripped":
        return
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


def _files(gate) -> tuple:
    return tuple(p.read_bytes() if p.exists() else None for p in (gate.path, gate.checkpoint_path))


def _entry(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))["breakers"].get("beta")


def _stopped(entry) -> bool:
    return isinstance(entry, dict) and entry.get("tripped") is True


def run_case(root: Path, head: str, entry: str) -> dict:
    """One kind of message and one entry state; a crash is recorded as an outcome.

    One look for work, as in the master run; a damaged entry gets four, as the first one restores the record.
    """
    store = _store(root)
    store.set_operator_facing("lead")
    gate = _stop_record(store)
    meta = {
        "owed question": {"request_id": "q-compare"},
        "operator question": {"request_id": "esc-compare", "needs_operator": "true"},
        "ordinary message": {},
    }[head]
    kind = "message" if head == "ordinary message" else "question"
    inbound = store.send(sender="alpha", recipient="beta", kind=kind, body="x", meta=meta)
    _set_entry(gate, entry)
    assert _stopped(_entry(gate.checkpoint_path))  # the recovery copy still holds the real stop
    before = _files(gate)
    calls = []

    def drive(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    try:
        polls = 4 if entry in DAMAGED else 1
        loop.run_loop(store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_polls=polls)
        outcome = "delivered" if calls == [inbound.id] else "held" if not calls else f"other:{calls}"
    except Exception as exc:  # noqa: BLE001 - master's crash is one of the outcomes being compared
        outcome = f"crash:{type(exc).__name__}"
    row = {"outcome": outcome, "unread": any(m.id == inbound.id for m in store.unread_for("beta"))}
    if entry in DAMAGED:
        row["restored, still stopped"] = _stopped(_entry(gate.path))
        row["recovery copy good"] = _stopped(_entry(gate.checkpoint_path))
    elif outcome != "delivered":
        row["ledger untouched"] = _files(gate) == before
    return row


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("head", HEADS)
def test_stop_record_outcome_matches_the_pinned_table(tmp_path, head, entry):
    assert run_case(tmp_path, head, entry) == EXPECTED[(head, entry)]


# PR-C1 round 8: other ways an operator question meets a damaged entry. The one rule in _validate_ledger covers
# them all: the damaged file is restored from its recovery copy before anything else reads or writes it.


def _operator_question(store, *, rescinded: bool):
    store.set_operator_facing("lead")
    meta = {"request_id": "esc-r8", "needs_operator": "true"}
    question = store.send(sender="alpha", recipient="beta", kind="question", body="Choose", meta=meta)
    if rescinded:
        store.send(
            sender="alpha",
            recipient="beta",
            kind="rescind",
            body="withdrawn",
            meta={"request_id": "esc-r8", "target_msg_id": question.id},
        )
    return question


def _looks(store, gate, polls: int = 4) -> list:
    calls = []

    def drive(record):
        calls.append(record["id"])
        return loop.DriveOutcome(ok=True)

    loop.run_loop(store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _: None, max_polls=polls)
    return calls


def _unread(store, message) -> bool:
    return any(m.id == message.id for m in store.unread_for("beta"))


def _good(path: Path) -> bool:
    return isinstance(_entry(path), dict)


@pytest.mark.parametrize("entry", DAMAGED)
def test_an_early_withdrawal_with_a_damaged_entry_keeps_the_recovery_copy_good(tmp_path, entry):
    # The maintainers' case: queued, withdrawn, then the main file damaged. Without the one rule (on master and
    # on 465627b6 alike) the withdrawal is settled from the damaged file and the damage replaces the good copy.
    store = _store(tmp_path)
    gate = _stop_record(store)
    question = _operator_question(store, rescinded=True)
    _set_entry(gate, entry)
    assert _stopped(_entry(gate.checkpoint_path))

    assert question.id not in _looks(store, gate)  # the later rescind record itself may be handed on

    # The recovery copy still holds the stop; the main file is restored from it; the withdrawn question is
    # settled without a turn, as on master.
    assert _stopped(_entry(gate.checkpoint_path))
    assert _stopped(_entry(gate.path))
    assert not _unread(store, question)


@pytest.mark.parametrize("entry", DAMAGED)
def test_a_claim_taken_over_after_a_restart_with_a_damaged_entry_keeps_the_recovery_copy_good(
    tmp_path, monkeypatch, entry
):
    store = _store(tmp_path)
    gate = _stop_record(store)
    question = _operator_question(store, rescinded=True)
    _set_entry(gate, "untripped")
    record = next(r for r in recv_api.records(store, "beta") if r["id"] == question.id)
    # The first wrapper records the withdrawal and stops before settling it; then the entry is damaged.
    assert gate.admit_or_finalize(record).state == ResolverState.SUPERSEDED
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    _set_entry(gate, entry)
    assert _good(gate.checkpoint_path)
    restarted = _gate(store, fence="wrapper-2")

    assert question.id not in _looks(store, restarted)

    assert _good(restarted.path) and _good(restarted.checkpoint_path)
    assert not _unread(store, question)


@pytest.mark.parametrize("recovery_copy", ["missing", "damaged too"])
@pytest.mark.parametrize("head", HEADS)
def test_a_damaged_entry_without_a_usable_recovery_copy_holds_everything(tmp_path, head, recovery_copy):
    # The one difference from master on purpose: as with any other damage to this file, an ordinary message
    # waits too.
    store = _store(tmp_path)
    store.set_operator_facing("lead")
    gate = _stop_record(store)
    meta = {
        "owed question": {"request_id": "q-none"},
        "operator question": {"request_id": "esc-none", "needs_operator": "true"},
        "ordinary message": {},
    }[head]
    kind = "message" if head == "ordinary message" else "question"
    inbound = store.send(sender="alpha", recipient="beta", kind=kind, body="x", meta=meta)
    _set_entry(gate, "null")
    if recovery_copy == "missing":
        gate.checkpoint_path.unlink()
    else:
        damaged_copy = json.loads(gate.checkpoint_path.read_text(encoding="utf-8"))
        damaged_copy["breakers"]["beta"] = None
        gate.checkpoint_path.write_text(json.dumps(damaged_copy, indent=2), encoding="utf-8")
    before = _files(gate)

    assert _looks(store, gate) == []

    assert _files(gate) == before and _unread(store, inbound)


def test_the_stop_ends_and_the_operator_question_is_then_delivered_once(tmp_path):
    store = _store(tmp_path)
    gate = _stop_record(store)
    question = _operator_question(store, rescinded=False)
    _set_entry(gate, "null")
    assert _stopped(_entry(gate.checkpoint_path))

    assert _looks(store, gate) == []
    assert _stopped(_entry(gate.path)) and _unread(store, question)

    gate.reset_compliance_breaker(actor="lead", reason="repaired")
    assert _looks(store, gate) == [question.id]
    assert not _unread(store, question)
