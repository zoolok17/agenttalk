"""A broken notice cannot prevent other damaged proofs from being reported."""

from types import SimpleNamespace

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import draft_proof


def make_store(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    folder = draft_proof._path(store, "worker").parent
    folder.mkdir(parents=True, exist_ok=True)
    nonces = [f"{number:032x}" for number in range(3)]
    for nonce in nonces:
        (folder / f"worker.corrupt-{nonce}.pending.bad").write_text("broken", encoding="utf-8")
    return store, nonces


def test_fast_failure_does_not_hold_back_other_notices(tmp_path, monkeypatch):
    store, nonces = make_store(tmp_path)
    original = store.send_operation
    attempts = []

    def send(**kwargs):
        attempts.append(kwargs["operation_nonce"])
        if kwargs["operation_nonce"] == nonces[0]:
            raise OSError("invented failure")
        return original(**kwargs)

    monkeypatch.setattr(draft_proof, "time", SimpleNamespace(monotonic=lambda: 0.0))
    monkeypatch.setattr(store, "send_operation", send)
    draft_proof.notify_pending(store, "worker")
    assert attempts == nonces
    assert all(store.read_operation_intent("worker", nonce)["state"] == "published" for nonce in nonces[1:])
    attempts.clear()
    draft_proof.notify_pending(store, "worker")
    assert attempts == [nonces[0]]
    monkeypatch.setattr(store, "send_operation", original)
    draft_proof.notify_pending(store, "worker")
    draft_proof.notify_pending(store, "worker")
    assert len([m for m in store.messages_for("lead") if m.subject == "damaged draft proof"]) == 3


@pytest.mark.parametrize("fails", [True, False])
def test_slow_notice_gives_next_notice_a_turn(tmp_path, monkeypatch, fails):
    store, nonces = make_store(tmp_path)
    original = store.send_operation
    attempts = []
    clock = [0.0]

    def send(**kwargs):
        nonce = kwargs["operation_nonce"]
        attempts.append(nonce)
        if nonce == nonces[0]:
            clock[0] += 3.0
            if fails:
                raise OSError("invented slow failure")
        return original(**kwargs)

    monkeypatch.setattr(draft_proof, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(store, "send_operation", send)
    draft_proof.notify_pending(store, "worker")
    assert attempts == [nonces[0]]
    attempts.clear()
    draft_proof.notify_pending(store, "worker")
    assert attempts[:2] == nonces[1:]


def test_all_notices_go_out_once(tmp_path, monkeypatch):
    store, nonces = make_store(tmp_path)
    monkeypatch.setattr(draft_proof, "time", SimpleNamespace(monotonic=lambda: 0.0))
    draft_proof.notify_pending(store, "worker")
    draft_proof.notify_pending(store, "worker")
    notices = [m for m in store.messages_for("lead") if m.subject == "damaged draft proof"]
    assert {m.meta["request_id"] for m in notices} == {"proof-" + nonce for nonce in nonces}
    assert len(notices) == 3


@pytest.mark.parametrize("failure", ["odd_recipient", "intent_read"])
def test_preparation_failure_does_not_starve_later_notices(tmp_path, monkeypatch, failure):
    store, nonces = make_store(tmp_path)
    folder = draft_proof._path(store, "worker").parent
    if failure == "odd_recipient":
        first = folder / f"worker.corrupt-{nonces[0]}.pending.bad"
        first.rename(folder / f"worker.corrupt-{nonces[0]}.abc.bad")
    else:
        read = store.read_operation_intent

        def fail_first(agent, nonce):
            if nonce == nonces[0]:
                raise OSError("invented intent read failure")
            return read(agent, nonce)

        monkeypatch.setattr(store, "read_operation_intent", fail_first)
    monkeypatch.setattr(draft_proof, "time", SimpleNamespace(monotonic=lambda: 0.0))
    draft_proof.notify_pending(store, "worker")
    assert not [m for m in store.messages_for("lead") if m.subject == "damaged draft proof"]
    draft_proof.notify_pending(store, "worker")
    draft_proof.notify_pending(store, "worker")
    notices = [m for m in store.messages_for("lead") if m.subject == "damaged draft proof"]
    assert {m.meta["request_id"] for m in notices} == {"proof-" + nonce for nonce in nonces[1:]}
    assert len(notices) == 2
