"""#1261: with message signing on, the note that a dead letter is resolved is recognised like an unsigned one."""

import pytest

from agenttalk import attention, signing
from agenttalk.store import Store
from test_879_safety import (SEAT, Spawner, broken_turn, dead_letters, forged, notices, resolved_store, serve)


@pytest.fixture(autouse=True)
def signed(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "test.key"))
    signing.init_key(Store(tmp_path).project_id())


def record_of(message, meta=None):
    return {"kind": message.kind, "from": message.sender, "subject": message.subject, "body": message.body,
            "meta": dict(message.meta) if meta is None else meta}


def test_a_signed_resolve_note_never_makes_a_new_dead_letter(tmp_path):
    store, clock, first, notes = resolved_store(tmp_path)
    assert store.signing_enforced() and all("signature" in note.meta for note in notes)
    asked = len(notices(store))
    serve(store, Spawner(broken_turn()), clock, polls=120)          # the seat is still broken
    assert dead_letters(store) == [first]
    assert len(notices(store)) == asked
    assert store.cursor(SEAT) == notes[-1].id


@pytest.mark.parametrize("case", ["no-such-letter", "extra-field", "other-subject", "other-thread"])
def test_a_signed_message_that_only_carries_the_marks_is_not_recognised(tmp_path, case):
    store, _, _, notes = resolved_store(tmp_path)
    message = forged(store, notes, case)
    assert "signature" in message.meta
    assert not attention.is_recorded_resolve_note(store, SEAT, record_of(message))


@pytest.mark.parametrize("change", [
    lambda meta: meta.pop("operator_origin"),
    lambda meta: meta.update(operator_origin=SEAT),
    lambda meta: meta.update(signature_extra="x"),
    lambda meta: meta.update(requeued_from="x"),
])
def test_only_the_five_signature_fields_are_left_out(tmp_path, change):
    store, _, _, notes = resolved_store(tmp_path)
    meta = dict(notes[0].meta)
    assert attention.is_recorded_resolve_note(store, SEAT, record_of(notes[0]))
    change(meta)
    assert not attention.is_recorded_resolve_note(store, SEAT, record_of(notes[0], meta))
