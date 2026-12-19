"""#1043: the store refuses a new copy of a broadcast once its requester rescinded the request after the broadcast's
first valid copy (resume: exit 3 and a fixed line; hand re-send; requeue), and a late copy's answer is refused."""

import json

import pytest

from agenttalk import cli
from agenttalk import store as store_mod
from agenttalk.store import Store

RID = "rq-1043"
BROADCAST = ["broadcast", "--from", "lead", "--to-role", "builder", "--meta", f"request_id={RID}", "--quiet"]
CANCELLED = "agenttalk broadcast: this batch was cancelled; new work needs a new request.\n"


def run(store, *args):
    try:
        return cli.main(["--root", str(store.root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


@pytest.fixture
def store(tmp_path):
    team = Store(tmp_path)
    team.init(["lead", "alpha", "beta", "gamma"])
    team.set_role("lead", "lead")
    for seat in ("alpha", "beta", "gamma"):
        team.set_role(seat, "builder")
        team.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    return team


def fan_out(store, monkeypatch, kind="task", fail_at=2):
    """The lead's broadcast to the three builders; the fail_at-th copy is not written, nor any after it."""
    real, calls = Store.send, []

    def send(self, **kwargs):
        calls.append(kwargs["recipient"])
        if len(calls) == fail_at:
            raise OSError("disk full (injected)")
        return real(self, **kwargs)

    with monkeypatch.context() as partial:
        partial.setattr(Store, "send", send)
        code = run(store, *BROADCAST, "--kind", kind, "-m", "work")
    assert code == (0 if fail_at is None else 5)
    return copies(store)[0].meta["broadcast_id"]


def copies(store):
    return [
        m
        for m in store.valid_messages()
        if m.kind in ("task", "review-request", "question") and m.meta.get("request_id") == RID
    ]


def rescind(store):
    assert run(store, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop", "--quiet") == 0


def resume(store, bid, *flags):
    return run(store, "broadcast", "--from", "lead", "--resume", bid, *flags)


# ------------------------------------------------------------------------------------------- broadcast --resume
@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--json"]], ids=["plain", "quiet", "json"])
@pytest.mark.parametrize("kind", ["task", "review-request", "question"])  # question: #1104
def test_a_cancelled_batch_is_not_resumed(store, monkeypatch, capsys, kind, flags):
    bid = fan_out(store, monkeypatch, kind)
    rescind(store)
    before = copies(store)
    capsys.readouterr()
    assert resume(store, bid, *flags) == 3
    assert capsys.readouterr() == ("", CANCELLED)  # no copy sent by this call: stdout stays empty
    assert copies(store) == before


NOT_CANCELLED = {  # kind, and the rescind's sender and meta: none of these cancels the batch
    "no rescind": ("task", None, None),
    "another request's rescind": ("task", "lead", {"request_id": "rq-other"}),
    "a rescind by another seat": ("task", "alpha", {"request_id": RID}),
    "a rescind pinned to a later message": ("task", "lead", {"request_id": RID, "target_msg_id": "99991231-zzzz"}),
}


@pytest.mark.parametrize("case", list(NOT_CANCELLED))
def test_a_batch_that_was_not_cancelled_is_still_resumed(store, monkeypatch, case):
    kind, sender, meta = NOT_CANCELLED[case]
    bid = fan_out(store, monkeypatch, kind)
    if sender:
        store.send(
            sender=sender, recipient="alpha" if sender == "lead" else "lead", kind="rescind", body="x", meta=meta
        )
    assert resume(store, bid, "--quiet") == 0
    assert sorted(m.recipient for m in copies(store)) == ["alpha", "beta", "gamma"]


def test_a_complete_batch_that_was_rescinded_still_has_nothing_to_resume(store, monkeypatch, capsys):
    bid = fan_out(store, monkeypatch, fail_at=None)
    rescind(store)
    capsys.readouterr()
    assert resume(store, bid) == 0
    assert capsys.readouterr().out == f"(batch {bid} complete - nothing to resume)\n"


def rescind_when_prepared(store, monkeypatch, seat):
    """The race seam: the rescind lands after ``seat``'s task copy is prepared, before its send takes the locks."""
    real = store_mod._write_text_exclusive

    def prepared(path, payload, *args, **kwargs):
        identity = real(path, payload, *args, **kwargs)
        record = json.loads(payload)
        if record.get("kind") == "task" and record.get("to") == seat:
            rescind(store)
        return identity

    monkeypatch.setattr(store_mod, "_write_text_exclusive", prepared)


@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--json"]], ids=["plain", "quiet", "json"])
def test_a_rescind_between_two_resumed_copies_stops_the_second(store, monkeypatch, capsys, flags):
    """The race seam: beta's copy is published; gamma's is prepared, then the rescind lands before gamma's send takes
    the publication lock. The lock orders them: gamma's copy is refused, and the output says what was delivered."""
    bid = fan_out(store, monkeypatch)
    rescind_when_prepared(store, monkeypatch, "gamma")
    capsys.readouterr()
    assert resume(store, bid, *flags) == 3
    out, err = capsys.readouterr()
    assert err == CANCELLED
    assert sorted(m.recipient for m in copies(store)) == ["alpha", "beta"]  # exactly one copy added
    manifest = {"batch_id": bid, "delivered": ["alpha", "beta"], "missed": ["gamma"]}
    shown = {"plain": "delivered=[alpha, beta]\nmissed=[gamma]\n", "quiet": "", "json": json.dumps(manifest, indent=2)}
    assert out.strip() == shown[(flags or ["--plain"])[0].lstrip("-")].strip()


# ------------------------------------------------------------------------------------------- a fresh broadcast
@pytest.mark.parametrize("flags", [[], ["--quiet"], ["--json"]], ids=["plain", "quiet", "json"])
def test_a_fresh_broadcast_of_a_cancelled_request_id_is_refused_before_any_copy(store, monkeypatch, capsys, flags):
    """A broadcast reuses its request id as its batch id, so the same fresh broadcast after the rescind is the
    cancelled batch: exit 3 and the fixed line, as for the resume, and never advice to run it again."""
    fan_out(store, monkeypatch)
    rescind(store)
    before = copies(store)
    capsys.readouterr()
    assert run(store, *[a for a in BROADCAST if a != "--quiet"], "--kind", "task", "-m", "work", *flags) == 3
    assert capsys.readouterr() == ("", CANCELLED)
    assert copies(store) == before


def test_a_rescind_during_a_fresh_broadcast_after_a_copy_landed_is_cancelled(store, monkeypatch, capsys):
    """Exit 3 since #1104, not the partial exit 5: that one advises a resume, which would be refused."""
    rescind_when_prepared(store, monkeypatch, "beta")  # alpha's copy landed; the rescind comes before beta's
    assert run(store, *BROADCAST, "--kind", "task", "-m", "work") == 3
    assert capsys.readouterr().err == CANCELLED
    assert [m.recipient for m in copies(store)] == ["alpha"]


# ------------------------------------------------------------------------------------------- every other way in
def again(store, copy, seat="beta", drop=(), **meta):
    """A hand re-send of ``copy`` to ``seat``, without the ``drop`` keys (the store writes the vendor map itself)."""
    given = {k: v for k, v in copy.meta.items() if k not in ("assignee_model_vendors", "signature", *drop)}
    return store.send(sender="lead", recipient=seat, kind=copy.kind, body=copy.body, meta={**given, **meta})


def test_a_hand_re_send_of_a_cancelled_copy_is_refused(store, monkeypatch):
    fan_out(store, monkeypatch)
    rescind(store)
    before = copies(store)
    with pytest.raises(store_mod.CancelledBroadcastRefused) as refused:
        again(store, before[0])
    assert isinstance(refused.value, store_mod.RescindedResponseRefused) and "response" not in str(refused.value)
    assert copies(store) == before


ASKS = ["a plain task", "a new broadcast id", "another kind", "another requester", "a new request id"]


@pytest.mark.parametrize("ask", ASKS)
def test_a_new_ask_on_the_same_request_is_not_refused(store, monkeypatch, ask):
    """Only a broadcast of the same kind from the same requester under the cancelled id is refused."""
    fan_out(store, monkeypatch)
    rescind(store)
    first = copies(store)[0]
    if ask == "a plain task":
        again(store, first, drop=("broadcast_id", "audience", "audience_resolved"))
    elif ask == "a new broadcast id":
        again(store, first, broadcast_id="bc-new")
    elif ask == "another kind":  # a review request under the same id is another request
        assert run(store, *BROADCAST, "--kind", "review-request", "-m", "read it") == 0
    elif ask == "another requester":
        given = {k: v for k, v in first.meta.items() if k != "assignee_model_vendors"}
        store.send(sender="gamma", recipient="beta", kind="task", body="work", meta=given)
    else:
        new = [a.replace(RID, "rq-new") for a in BROADCAST]
        assert run(store, *new, "--kind", "task", "-m", "work") == 0
        assert len([m for m in store.valid_messages() if m.meta.get("request_id") == "rq-new"]) == 3
        return
    assert len(copies(store)) > 1


@pytest.mark.parametrize("seat", ["beta", "alpha"], ids=["a later copy", "the first copy sent"])
def test_a_requeued_copy_of_a_cancelled_batch_is_refused_and_not_claimed(store, monkeypatch, capsys, seat):
    """A dead-lettered copy requeued after the rescind is refused by the store alone (exit 3), and the dead letter
    is not left half-claimed. Requeuing alpha's copy, the first one sent, anchors on the first VALID copy left."""
    from test_dead_letter import _dead_payload

    fan_out(store, monkeypatch, fail_at=None)
    dead = next(m for m in copies(store) if m.recipient == seat)
    _dead_payload(store, dead, agent=seat)
    rescind(store)
    before = copies(store)
    for _ in range(2):  # refused again the same way: nothing was claimed by the first refusal
        assert run(store, "dead-letter", "requeue", "--agent", seat, "--id", dead.id) == 3
        assert "was rescinded" in capsys.readouterr().err
    assert copies(store) == before and store._read_requeue_state(seat, dead.id) is None


# ------------------------------------------------------------------------------------------- answers
LATE_ANSWERS = {  # the opener kind, and its typed answer with a status that needs no further evidence
    "task": ("task-response", "status=done"),
    "review-request": ("review-result", "status=rejected"),  # the legacy review answer (cross-vendor read of 7a60a3fa)
}


@pytest.mark.parametrize("kind", list(LATE_ANSWERS))
def test_a_late_copy_stored_before_this_fix_cannot_be_answered(store, monkeypatch, capsys, kind):
    """History from before this fix: the resume after the rescind was not refused, so beta and gamma hold copies
    newer than the rescind. Every member's typed answer is refused, from the broadcast's first copy."""
    answer_kind, status = LATE_ANSWERS[kind]
    bid = fan_out(store, monkeypatch, kind)
    rescind(store)
    with monkeypatch.context() as before_the_fix:
        before_the_fix.setattr(Store, "_refuse_cancelled_broadcast", lambda *args, **kwargs: None, raising=False)
        assert resume(store, bid, "--quiet") == 0
    assert sorted((m.kind, m.recipient) for m in copies(store)) == [(kind, s) for s in ("alpha", "beta", "gamma")]
    answer = ["reply", "--to-request", RID, "--kind", answer_kind, "--meta", status, "-m", "x", "--quiet"]
    for seat in ("alpha", "beta", "gamma"):
        assert run(store, *answer, "--from", seat) == 3, seat
    assert not [m for m in store.valid_messages() if m.kind == answer_kind]
