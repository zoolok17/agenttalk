"""#1104: a direct task sent again under a request id that its requester rescinded is refused when sent.

The reply check counts a rescind from the member's first task under the id, so nobody could answer such a second copy.
The send now asks the same question under the publication lock, and names a new request id as the way out (exit 3).
A direct task is refused when its answer would be, and, like every other kind, when the member already got a request
of any kind from the same sender under that id and it was cancelled. Only copies of `agenttalk broadcast` skip this.
"""

import contextlib
import itertools
import json
from pathlib import Path

import pytest

from agenttalk import intents
from agenttalk import store as store_mod
from agenttalk.wrapper import loop
from test_1069_tagged_reask import ITEM, _cli, _ok, _tags, _team

RID = "tk-first"
RESCIND = ["rescind", "--from", "lead", "--to-request", RID, "-m", "cancelled"]


def _task(rid=RID, to="alpha", *more):
    return ["task", "--from", "lead", "--to", to, "--subject", "Check report", "--meta", f"request_id={rid}",
            *(more or ("-m", "Read report"))]  # fmt: skip


def _done(rid=RID, member="alpha"):
    return ["reply", "--from", member, "--to-request", rid, "--kind", "task-response", "--meta", "status=done",
            "-m", "done"]  # fmt: skip


def _send(store, kind="task", sender="lead", recipient="alpha", rid=RID, **meta):
    return store.send(sender=sender, recipient=recipient, kind=kind, body="work", meta={"request_id": rid, **meta})


def _ids(store):
    return [m.id for m in store.valid_messages()]


@pytest.fixture
def team(tmp_path):
    return _team(tmp_path, ("lead", "alpha", "beta"))


@pytest.fixture
def run(team, capsys):
    return lambda *argv: _cli(capsys, team.root, *argv)


# ------------------------------------------------------------------------------------------------- the refusal
@pytest.mark.parametrize("answered", [False, True], ids=["unanswered", "answered"])
def test_a_rescinded_direct_task_is_not_sent_again(team, run, answered):
    _ok(run(*_task()))
    if answered:
        _ok(run(*_done()))
    _ok(run(*RESCIND))
    before = _ids(team)
    rc, out, err = run(*_task())
    assert rc == 3 and not out
    assert f"request {RID} was rescinded by lead at " in err and "nothing was published" in err
    assert "a new request id" in err
    assert _ids(team) == before
    assert [p for p in team.messages_dir.iterdir() if p.suffix != ".json"] == []
    # the cancellation still holds for a late answer to the first copy
    rc, _, err = run(*_done())
    assert rc == 3 and "was rescinded by lead" in err and _ids(team) == before


def test_the_same_text_under_a_new_request_id_is_sent_and_answered_once(team, run):
    _ok(run(*_task()))
    _ok(run(*RESCIND))
    assert run(*_task())[0] == 3
    _ok(run(*_task("tk-second")))
    _ok(run(*_done("tk-second")))
    [answer] = [m for m in team.messages_for("lead") if m.kind == "task-response"]
    task = next(m for m in team.valid_messages() if m.meta.get("request_id") == "tk-second")
    assert answer.meta["in_reply_to"] == task.id


INVENTED = {"broadcast_id": "b-invented"}
FORGED = {**INVENTED, "audience": "all", "audience_kind": "all", "audience_resolved": "alpha,beta", "batch_total": "2"}


@pytest.mark.parametrize("how", ["cli", "store"])
@pytest.mark.parametrize("marked", [("second",), ("first",), ("first", "second")], ids="+".join)
@pytest.mark.parametrize("marker", [INVENTED, FORGED], ids=["invented", "forged"])
def test_a_callers_broadcast_id_does_not_open_a_cancelled_request(team, run, marker, marked, how):
    """The caller writes this metadata, in the new task and in the stored one: neither makes a broadcast copy."""

    def send(which):
        meta = marker if which in marked else {}
        if how == "cli":
            return run(*_task(), *(arg for k, v in meta.items() for arg in ("--meta", f"{k}={v}")))
        try:
            return 0, _send(team, **meta).id, ""
        except store_mod.RescindedResponseRefused as refused:
            return 3, "", str(refused)

    _ok(send("first"))
    _ok(run(*RESCIND))
    before = _ids(team)
    rc, _, err = send("second")
    assert rc == 3 and "was rescinded by lead" in err and "new request id" in err
    assert _ids(team) == before
    assert run(*_done())[0] == 3


def test_a_callers_broadcast_id_on_a_live_request_is_still_sent(team, run):
    _ok(run(*_task(), "--meta", "broadcast_id=b-invented"))
    _ok(run(*_done()))


@pytest.mark.parametrize("member", ["alpha", "beta"])
@pytest.mark.parametrize("to", ["alpha", "beta"])
def test_a_rescind_cancels_the_request_for_every_member_whoever_receives_it(team, run, member, to):
    """A rescind names a request, not a member: the answer check refuses both members, so the send does too."""
    for seat in ("alpha", "beta"):
        _send(team, recipient=seat)
    _send(team, "rescind", recipient=to)
    before = _ids(team)
    assert run(*_task(to=member))[0] == 3
    rc, _, err = run(*_done(member=member))
    assert rc == 3 and "was rescinded by lead" in err and _ids(team) == before


def test_a_rescind_pinned_to_a_message_also_cancels_a_later_first_task(team, run, monkeypatch):
    """`rescind --to-id` counts from that message, so even beta's first task under the id could not be answered."""
    _ok(run(*_task()))
    [first] = _ids(team)
    _ok(run(*RESCIND, "--to-id", first))
    before = _ids(team)
    assert run(*_task(to="beta"))[0] == 3 and _ids(team) == before
    monkeypatch.setattr(store_mod.Store, "_refuse_rescinded_task", lambda *a: None)
    _ok(run(*_task(to="beta")))
    assert run(*_done(member="beta"))[0] == 3


def test_a_first_task_prepared_before_the_rescind_is_refused(team, run, monkeypatch):
    """Its first message id is older than the rescind; the later id it gets under the lock (#1114) does not count."""
    _send(team)
    real_write, fired = store_mod._write_text_exclusive, []

    def write(path, payload):
        result = real_write(path, payload)
        if not fired:
            fired.append(True)
            _send(team, "rescind")
        return result

    monkeypatch.setattr(store_mod, "_write_text_exclusive", write)
    with pytest.raises(store_mod.RescindedTaskRefused):
        _send(team, recipient="beta")
    assert fired and not team.messages_for("beta")


def test_a_first_task_prepared_after_the_rescind_is_sent_when_another_message_overtakes_it(team, run, monkeypatch):
    """Only the first id is compared: a later id alone is no reason to refuse, and the answer is accepted."""
    _send(team)
    _send(team, "rescind")
    real_write, other = store_mod._write_text_exclusive, []

    def write(path, payload):
        result = real_write(path, payload)
        if not other:
            other.append(None)
            other[0] = _send(team, "note", rid="tk-other")
        return result

    monkeypatch.setattr(store_mod, "_write_text_exclusive", write)
    sent = _send(team, recipient="beta")
    assert sent.id > other[0].id and [m.id for m in team.messages_for("beta")] == [sent.id]
    _ok(run(*_done(member="beta")))


def _during_the_next_write(monkeypatch, action):
    """Run ``action`` once, after the next send has its first id and its prepared file. Returns what it gave back."""
    real_write, results = store_mod._write_text_exclusive, []

    def write(path, payload):
        result = real_write(path, payload)
        if not results:
            results.append(None)
            results[0] = action()
        return result

    monkeypatch.setattr(store_mod, "_write_text_exclusive", write)
    return results


CANCELLED = "agenttalk broadcast: this batch was cancelled; new work needs a new request.\n"
COPY = {"broadcast_id": RID, "audience": "all", "audience_kind": "all", "audience_resolved": "beta", "batch_total": "1"}
OPENERS = [
    (kind, copy) for kind in sorted(store_mod.OPENER_KINDS) for copy in (False, True) if (kind, copy) != ("task", False)
]


def _open(store, kind, copy):
    return store.send(sender="lead", recipient="beta", kind=kind, body="work", _broadcast_copy=copy,
                      meta={"request_id": RID, **(COPY if copy else {})})  # fmt: skip


@pytest.mark.parametrize("kind, copy", OPENERS, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_every_request_prepared_before_the_rescind_is_refused(team, monkeypatch, kind, copy):
    """Direct tasks have their own test above; these are all the other ways to open a request."""
    _send(team)
    fired = _during_the_next_write(monkeypatch, lambda: _send(team, "rescind"))
    with pytest.raises(store_mod.RescindedResponseRefused, match="was rescinded by lead.* a new request id"):
        _open(team, kind, copy)
    assert fired and not team.messages_for("beta")
    assert [p for p in team.messages_dir.iterdir() if p.suffix != ".json"] == []


@pytest.mark.parametrize("pinned", [False, True], ids=["plain", "pinned"])
@pytest.mark.parametrize("kind, copy", OPENERS, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_every_request_prepared_after_the_rescind_is_still_sent(team, monkeypatch, kind, copy, pinned):
    """Also when another message overtakes it, and after a rescind that names its message."""
    first = _send(team)
    _send(team, "rescind", **({"target_msg_id": first.id} if pinned else {}))
    other = _during_the_next_write(monkeypatch, lambda: _send(team, "note", rid="tk-other"))
    sent = _open(team, kind, copy)
    assert sent.id > other[0].id and [m.id for m in team.messages_for("beta")] == [sent.id]


AHEAD = "20990101-000000-000000-aaaa"
LAST = "99991231-235959-999999-aaaa"  # the last possible moment: no later message can get a number after it
EVERY = [("task", False), *OPENERS]


def _send_with_number(monkeypatch, number, send):
    """``send`` ran on a computer whose clock was wrong."""
    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "_new_id", lambda: number)
        sent = send()
    assert sent.id == number


@pytest.mark.parametrize("pinned", [False, True], ids=["plain", "pinned"])
@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_an_old_rescind_whose_number_is_ahead_of_the_clock_stops_no_first_request(
    team, run, monkeypatch, kind, copy, pinned
):
    """One message from the future moves the number of every later one, also of a rescind that was there before."""
    _send_with_number(monkeypatch, AHEAD, lambda: _send(team, "note", rid="tk-other"))
    first = _send(team)
    rescind = _send(team, "rescind", **({"target_msg_id": first.id} if pinned else {}))
    assert rescind.id > first.id > AHEAD
    if pinned and (kind, copy) == ("task", False):  # its answer would be refused, as with a correct clock
        with pytest.raises(store_mod.RescindedTaskRefused):
            _open(team, kind, copy)
        return
    sent = _open(team, kind, copy)
    assert sent.id > rescind.id and [m.id for m in team.messages_for("beta")] == [sent.id]
    if kind == "task" and not pinned:
        _ok(run(*_done(member="beta")))


@pytest.mark.parametrize("earlier", [False, True], ids=["the first rescind", "a second rescind"])
@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_a_rescind_during_the_preparation_still_counts_when_numbers_are_ahead_of_the_clock(
    team, monkeypatch, kind, copy, earlier
):
    _send_with_number(monkeypatch, AHEAD, lambda: _send(team, "note", rid="tk-other"))
    _send(team)
    if earlier:
        _send(team, "rescind")
    fired = _during_the_next_write(monkeypatch, lambda: _send(team, "rescind"))
    with pytest.raises(store_mod.RescindedResponseRefused, match="was rescinded by lead"):
        _open(team, kind, copy)
    assert fired and not team.messages_for("beta")


@pytest.mark.parametrize("earlier", [False, True], ids=["the first rescind", "a second rescind"])
@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_a_rescind_during_the_preparation_counts_when_the_clock_is_set_back_meanwhile(
    team, monkeypatch, kind, copy, earlier
):
    """The request took its number from the future and nobody published it: the rescind gets a smaller one."""
    _send(team)
    if earlier:
        _send(team, "rescind")
    real_new_id = store_mod._new_id

    def set_back():
        monkeypatch.setattr(store_mod, "_new_id", real_new_id)
        return _send(team, "rescind")

    fired = _during_the_next_write(monkeypatch, set_back)
    monkeypatch.setattr(store_mod, "_new_id", lambda: AHEAD)
    with pytest.raises(store_mod.RescindedResponseRefused, match="was rescinded by lead"):
        _open(team, kind, copy)
    assert fired[0].id < AHEAD and not team.messages_for("beta")
    assert [p for p in team.messages_dir.iterdir() if p.suffix != ".json"] == []


@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_a_rescind_before_the_request_has_its_number_stops_no_first_request(team, monkeypatch, kind, copy):
    """Also when it lands during the early look at the messages, after their names were listed."""
    _send(team)
    real, fired = team._message_file_fingerprints, []

    def early_look():
        seen = real()
        if not fired:
            fired.append(None)
            fired[0] = _send(team, "rescind")
        return seen

    monkeypatch.setattr(team, "_message_file_fingerprints", early_look)
    sent = _open(team, kind, copy)
    assert fired[0].id < sent.id and [m.id for m in team.messages_for("beta")] == [sent.id]


@pytest.mark.parametrize("ahead", [False, True], ids=["normal numbers", "numbers ahead of the clock"])
@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_a_rescind_just_before_the_number_stops_no_first_request(team, run, monkeypatch, kind, copy, ahead):
    """The last moment that still counts as before: nothing else happens between the rescind and the number."""
    if ahead:
        _send_with_number(monkeypatch, AHEAD, lambda: _send(team, "note", rid="tk-other"))
    _send(team)
    real, fired = store_mod._new_id, []

    def new_id():
        if not fired:
            fired.append(None)
            fired[0] = _send(team, "rescind")
        return real()

    monkeypatch.setattr(store_mod, "_new_id", new_id)
    sent = _open(team, kind, copy)
    assert fired[0].id < sent.id and [m.id for m in team.messages_for("beta")] == [sent.id]
    if kind == "task":
        _ok(run(*_done(member="beta")))


def test_a_busy_store_keeps_the_first_number_without_extra_retries(team, monkeypatch):
    """A new message arrives while the number is taken; the request does not allocate extra numbers."""
    _send(team)
    real, others = store_mod._new_id, []

    def new_id():
        if len(others) < 50:
            others.append(None)
            monkeypatch.setattr(store_mod, "_new_id", real)
            _send(team, "note" if len(others) < 10 else "rescind", rid="tk-other" if len(others) < 10 else RID)
            monkeypatch.setattr(store_mod, "_new_id", new_id)
        return real()

    monkeypatch.setattr(store_mod, "_new_id", new_id)
    sent = _send(team, recipient="beta")
    assert len(others) == 1 and [m.id for m in team.messages_for("beta")] == [sent.id]


@pytest.mark.parametrize("rid", [RID, "tk-other"], ids=["this request", "another request"])
def test_a_rescind_with_the_last_possible_number_hides_no_cancellation(team, monkeypatch, rid):
    """No answer could ever get a number after it, and a rescind during the preparation is still seen."""
    _send(team)
    _send_with_number(monkeypatch, LAST, lambda: _send(team, "rescind", rid=rid))
    if rid != RID:
        _during_the_next_write(monkeypatch, lambda: _send(team, "rescind"))
    with pytest.raises(store_mod.RescindedTaskRefused):
        _send(team, recipient="beta")
    assert not team.messages_for("beta")


@pytest.mark.parametrize("kind", ["task", "review-request", "question"])
def test_a_broadcast_prepared_before_the_rescind_says_it_was_cancelled(team, run, monkeypatch, kind):
    """Not "re-run the broadcast": a second run would bring the cancelled work back."""
    _send(team)
    _during_the_next_write(monkeypatch, lambda: _send(team, "rescind"))
    rc, out, err = run(*[kind if word == "task" else word for word in FAN])
    assert rc == 3 and not out and "this batch was cancelled; new work needs a new request" in err
    assert not team.messages_for("beta")


@pytest.mark.parametrize("kind", ["task", "review-request", "question"])
def test_a_broadcast_cancelled_after_its_first_copy_reaches_nobody_else(team, run, monkeypatch, kind):
    """The rescind lands while beta's copy is being prepared. The broadcast says who got a copy and does not advise
    `--resume`; a resume anyway is refused, so beta never gets the cancelled request."""
    real_write, fired = store_mod._write_text_exclusive, []

    def write(path, payload):
        result = real_write(path, payload)
        if not fired and json.loads(payload).get("to") == "beta":
            fired.append(_send(team, "rescind"))
        return result

    monkeypatch.setattr(store_mod, "_write_text_exclusive", write)
    rc, out, err = run(*[kind if word == "task" else word for word in FAN])
    assert fired and (rc, out, err) == (3, "delivered=[alpha]\nmissed=[beta]\n", CANCELLED)
    assert run("broadcast", "--from", "lead", "--resume", RID) == (3, "", CANCELLED)
    assert [m.recipient for m in team.valid_messages() if m.kind == kind] == ["alpha"]


def test_a_cancelled_proposal_batch_is_not_resumed(team, run):
    """`agenttalk broadcast` cannot start a proposal batch, but `--resume` accepts one that was written by hand."""
    _send(team, "proposal", **{**COPY, "audience_resolved": "alpha,beta", "batch_total": "2"})
    _send(team, "rescind")
    assert run("broadcast", "--from", "lead", "--resume", RID) == (3, "", CANCELLED)
    assert not team.messages_for("beta")


def _cancelled_batch_with_one_failed_look(team, monkeypatch, kind, failing):
    """Alpha has a copy, beta has none, and the batch is cancelled. The settings cannot be read in look number
    ``failing`` of the cancellation check, so that look finds no message at all. Returns the list of looks."""
    team.send(sender="lead", recipient="alpha", kind=kind, body="work", _broadcast_copy=True,
              meta={"request_id": RID, **COPY, "audience_resolved": "alpha,beta", "batch_total": "2"},
              _dispatch_vendors=dict.fromkeys(("alpha", "beta"), "unverified"))  # fmt: skip
    _send(team, "rescind")
    real_guard, real_look, real_read = store_mod.Store._refuse_cancelled_broadcast, team.valid_messages, Path.read_text
    looks = []

    def read(path, *args, **kwargs):
        if path == team.config_path:
            raise OSError("injected failed read")
        return real_read(path, *args, **kwargs)

    def look(self):
        looks.append(kind)
        if len(looks) != failing:
            return real_look()
        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_text", read)
            return real_look()

    def guard(self, *args):
        with monkeypatch.context() as patch:
            patch.setattr(store_mod.Store, "valid_messages", look)
            return real_guard(self, *args)

    monkeypatch.setattr(store_mod.Store, "_refuse_cancelled_broadcast", guard)
    return looks


@pytest.mark.parametrize("kind", sorted(store_mod.OPENER_KINDS))
def test_a_cancellation_found_in_the_first_look_is_kept_for_every_kind(team, run, monkeypatch, kind):
    """An old folder named like a message can never be read, so the check may look twice; the second look finds
    nothing (the #1112 repair, for every kind)."""
    looks = _cancelled_batch_with_one_failed_look(team, monkeypatch, kind, failing=2)
    (team.messages_dir / "20000101-000000-000000-aaaa.json").mkdir()
    assert run("broadcast", "--from", "lead", "--resume", RID) == (3, "", CANCELLED)
    assert not [m for m in team.messages_for("beta") if m.kind == kind] and len(looks) == 1


@pytest.mark.parametrize("kind", sorted(store_mod.OPENER_KINDS))
def test_a_first_look_that_cannot_read_the_settings_sends_nothing(team, run, monkeypatch, kind):
    """That look finds no message and reports no unreadable file: it must not count as "not cancelled"."""
    looks = _cancelled_batch_with_one_failed_look(team, monkeypatch, kind, failing=1)
    rc, _, err = run("broadcast", "--from", "lead", "--resume", RID)
    assert looks and rc == 5 and "Cannot check whether this broadcast was cancelled" in err
    assert not [m for m in team.messages_for("beta") if m.kind == kind]
    # the fault has passed: the same command now says why
    assert run("broadcast", "--from", "lead", "--resume", RID) == (3, "", CANCELLED)


@pytest.mark.parametrize("kind", ["task", "review-request", "question"])
@pytest.mark.parametrize("stray", [None, "unrelated.JSON"], ids=["empty store", "only a stray .JSON file"])
def test_the_first_broadcast_of_a_store_without_messages_is_sent(team, run, kind, stray):
    """The message scanner skips the stray file, so it is no message that could not be read. Windows ignores case in
    a wildcard search, which would find it."""
    if stray:
        (team.messages_dir / stray).write_text("{}", encoding="utf-8")
    assert not _ids(team)
    _ok(run(*[kind if word == "task" else word for word in FAN]))
    assert [m.recipient for m in team.valid_messages() if m.kind == kind] == ["alpha", "beta"]


@pytest.mark.parametrize("change", ["someone else's rescind", "another id"])
def test_a_rescind_that_does_not_cover_the_prepared_review_does_not_stop_it(team, monkeypatch, change):
    args = {"sender": "alpha"} if change == "someone else's rescind" else {"rid": "tk-other"}
    _during_the_next_write(monkeypatch, lambda: _send(team, "rescind", recipient="beta", **args))
    sent = _open(team, "review-request", False)
    assert sent.id in [m.id for m in team.messages_for("beta")]


@pytest.mark.parametrize("seam", ["after the early read", "at the lock"])
def test_a_rescind_that_lands_while_the_second_send_waits_is_seen(team, monkeypatch, seam):
    _send(team)
    before = len(_ids(team))
    fired = []

    def rescind_once():
        if not fired:
            fired.append(True)
            _send(team, "rescind")

    if seam == "at the lock":
        real_lock = team._retirement_lock

        def lock():
            rescind_once()
            return real_lock()

        monkeypatch.setattr(team, "_retirement_lock", lock)
    else:
        real_write = store_mod._write_text_exclusive

        def write(path, payload):
            result = real_write(path, payload)
            rescind_once()
            return result

        monkeypatch.setattr(store_mod, "_write_text_exclusive", write)
    with pytest.raises(ValueError, match="was rescinded by lead"):
        _send(team)
    assert fired and len(_ids(team)) == before + 1


@pytest.mark.parametrize("file", ["order", "order-anchor"])
def test_a_failed_publication_order_write_still_fails_as_itself(team, monkeypatch, file):
    """Such a send reached this write before #1104; an existing failure keeps its own message."""
    _send(team)
    _send(team, "rescind")
    before = _ids(team)
    broken = {
        "order": team._message_publication_order_path,
        "order-anchor": team._message_publication_order_anchor_path,
    }
    write = store_mod._atomic_write_text

    def failing(path, *args, **kwargs):
        if path == broken[file]:
            raise OSError("no space left (injected)")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(store_mod, "_atomic_write_text", failing)
    with pytest.raises(OSError, match="no space left"):
        _send(team)
    assert _ids(team) == before


def test_a_failed_publication_order_write_also_comes_first_for_a_broadcast_copy(team, monkeypatch):
    _send(team)
    write = store_mod._atomic_write_text

    def failing(path, *args, **kwargs):
        if path == team._message_publication_order_path:
            raise OSError("no space left (injected)")
        return write(path, *args, **kwargs)

    def rescind_then_break():
        _send(team, "rescind")
        monkeypatch.setattr(store_mod, "_atomic_write_text", failing)

    _during_the_next_write(monkeypatch, rescind_then_break)
    with pytest.raises(OSError, match="no space left"):
        _open(team, "review-request", True)
    assert not team.messages_for("beta")


# ------------------------------------------------------------------- questions, review requests and proposals too
OTHER_KINDS = ["question", "review-request", "proposal"]


def _direct(kind, sender="lead", to="alpha", rid=RID):
    if kind == "proposal":
        return ["propose", "--from", sender, "--to", to, "--meta", f"request_id={rid}", "-m", "work"]
    if kind == "task":
        return ["task", "--from", sender, "--to", to, "--meta", f"request_id={rid}", "-m", "work"]
    return ["send", "--from", sender, "--to", to, "--kind", kind, "--meta", f"request_id={rid}", "-m", "work"]


def _check(run, member="alpha", rid=RID):
    return run("check", "--for", member, "--to-request", rid)[0]


@pytest.mark.parametrize("kind", OTHER_KINDS)
def test_a_cancelled_request_of_any_kind_is_not_sent_again(team, run, kind):
    _ok(run(*_direct(kind)))
    _ok(run(*RESCIND))
    assert _check(run) == 3
    before = _ids(team)
    rc, out, err = run(*_direct(kind))
    assert rc == 3 and not out
    assert f"request {RID} was rescinded by lead at " in err and "nothing was published" in err
    assert f"could not answer this {kind}" in err and "a new request id" in err
    assert _ids(team) == before
    assert [p for p in team.messages_dir.iterdir() if p.suffix != ".json"] == []


@pytest.mark.parametrize("kind", OTHER_KINDS)
def test_a_cancelled_request_under_a_new_id_is_sent(team, run, kind):
    _ok(run(*_direct(kind)))
    _ok(run(*RESCIND))
    _ok(run(*_direct(kind, rid="tk-second")))
    assert _check(run, rid="tk-second") == 0


@pytest.mark.parametrize("kind", OTHER_KINDS)
def test_another_requester_may_use_the_id_of_a_cancelled_request(team, run, kind):
    _ok(run(*_direct(kind)))
    _ok(run(*RESCIND))
    _ok(run(*_direct(kind, sender="beta")))
    assert [m.sender for m in team.messages_for("alpha") if m.kind == kind] == ["lead", "beta"]


@pytest.mark.parametrize("kind", OTHER_KINDS)
def test_a_member_who_never_got_a_copy_is_still_asked(team, run, kind):
    _ok(run(*_direct(kind)))
    _ok(run(*RESCIND))
    _ok(run(*_direct(kind, to="beta")))
    assert [m.kind for m in team.messages_for("beta")] == [kind]


@pytest.mark.parametrize("kind", OTHER_KINDS)
def test_both_members_of_two_separate_sends_are_not_asked_again(team, run, kind):
    """Both recipients see the withdrawn request as superseded, including the later recipient."""
    for seat in ("beta", "alpha"):
        _ok(run(*_direct(kind, to=seat)))
    _ok(run(*RESCIND))
    assert (_check(run, "beta"), _check(run, "alpha")) == (3, 3)
    before = _ids(team)
    for seat in ("beta", "alpha"):
        assert run(*_direct(kind, to=seat))[0] == 3
    assert _ids(team) == before


@pytest.mark.parametrize("cancelled", OTHER_KINDS)
def test_a_task_under_the_id_of_a_cancelled_request_of_another_kind_is_refused(team, run, cancelled):
    """One rule for every kind: a cancelled id stays cancelled for this member, also for a task."""
    _ok(run(*_direct(cancelled)))
    _ok(run(*RESCIND))
    assert _check(run) == 3
    before = _ids(team)
    rc, out, err = run(*_task())
    assert rc == 3 and not out
    assert f"request {RID} was rescinded by lead at " in err and "nothing was published" in err
    assert "could not answer this task" in err and "a new request id" in err
    assert _ids(team) == before
    _ok(run(*_task("tk-second")))
    _ok(run(*_done("tk-second")))
    _send(team, sender="beta")  # the command lets only the lead open a task
    _ok(run(*_task(to="beta")))
    tasks = [(m.sender, m.recipient) for m in team.valid_messages() if m.kind == "task"]
    assert tasks == [("lead", "alpha"), ("beta", "alpha"), ("lead", "beta")]


@pytest.mark.parametrize("kind", ["task", *OTHER_KINDS])
def test_the_cancelled_question_of_one_sender_does_not_cancel_the_copy_of_another(tmp_path, capsys, kind):
    """Two senders broadcast a question under one id. Alpha got only gamma's copy, but `check` reads both batches as
    one and calls it cancelled by lead. Lead never asked alpha, so lead's first request to alpha is sent."""
    team = _team(tmp_path, ("lead", "alpha", "beta", "gamma"))
    _send(team, "question", recipient="beta", **COPY)
    _send(team, "question", sender="gamma", **{**COPY, "broadcast_id": "b-gamma", "audience_resolved": "alpha"})
    _send(team, "rescind", recipient="beta")
    _ok(_cli(capsys, team.root, *_direct(kind)))
    assert [(m.sender, m.kind) for m in team.messages_for("alpha")] == [("gamma", "question"), ("lead", kind)]


def test_a_question_is_not_sent_again_after_a_late_copy_of_a_cancelled_batch(team, run, monkeypatch):
    """History from an older version: alpha's copy came after the rescind. `check` counts from the first copy."""
    batch = {**COPY, "audience_resolved": "beta,alpha", "batch_total": "2"}
    _send(team, "question", recipient="beta", **batch)
    _send(team, "rescind")
    with monkeypatch.context() as older:
        older.setattr(store_mod.Store, "_refuse_cancelled_broadcast", lambda *a, **k: None)
        older.setattr(store_mod.Store, "_refuse_rescinded_task", lambda *a, **k: None)
        _send(team, "question", **batch)
    assert _check(run) == 3
    before = _ids(team)
    assert run(*_direct("question"))[0] == 3 and _ids(team) == before


# ------------------------------------------------------------------------------------------- what stays allowed
def _other_requester(team):
    _send(team, sender="beta")
    _send(team, "rescind", sender="beta")


def _rescind_by_someone_else(team):
    _send(team)
    _send(team, "rescind", sender="beta")


def _task_for_another_member(team):
    _send(team, recipient="beta")
    _send(team, "rescind", recipient="beta")


def _another_id(team):
    _send(team)
    _send(team, rid="tk-other")
    _send(team, "rescind", rid="tk-other")


def _no_rescind(team):
    _send(team)


ALLOWED = [_other_requester, _rescind_by_someone_else, _task_for_another_member, _another_id, _no_rescind]


@pytest.mark.parametrize("history", ALLOWED, ids=lambda case: case.__name__.strip("_"))
def test_a_rescind_that_does_not_cancel_this_task_does_not_block_it(team, run, history):
    history(team)
    _ok(run(*_task()))
    _ok(run(*_done()))


EVENTS = {
    "task": lambda s: _send(s),
    "marked task": lambda s: _send(s, **INVENTED),
    "task to beta": lambda s: _send(s, recipient="beta"),
    "marked task to beta": lambda s: _send(s, recipient="beta", **INVENTED),
    "beta's task": lambda s: _send(s, sender="beta"),
    "review": lambda s: _send(s, "review-request"),
    "rescind": lambda s: _send(s, "rescind"),
    "rescind to beta": lambda s: _send(s, "rescind", recipient="beta"),
    "pinned rescind": lambda s: _send(s, "rescind", target_msg_id=(_ids(s) or ["0"])[0]),
    "beta's rescind": lambda s: _send(s, "rescind", sender="beta"),
}

LEADS_RESCINDS = ("rescind", "rescind to beta", "pinned rescind")


@pytest.mark.parametrize("marker", [{}, INVENTED], ids=["plain", "marked"])
@pytest.mark.parametrize("member", ["alpha", "beta"])
def test_a_task_is_refused_when_its_answer_would_be_or_a_cancelled_review_had_its_id(
    tmp_path, monkeypatch, member, marker
):
    """Every short history, also one only an older version could write: the send check agrees with the reply check,
    which decides about the published copy. The one case it adds is alpha's cancelled review request."""

    @contextlib.contextmanager
    def old_code():
        with monkeypatch.context() as patch:
            for check in ("_refuse_rescinded_task", "_refuse_cancelled_broadcast"):
                patch.setattr(store_mod.Store, check, lambda *a, **k: None)
            yield

    seen = {True: 0, False: 0}
    for number, names in enumerate(itertools.chain(*(itertools.product(EVENTS, repeat=n) for n in (1, 2)))):
        store = _team(tmp_path / str(number))
        with old_code():
            for name in names:
                EVENTS[name](store)
        before = _ids(store)
        try:
            _send(store, recipient=member, **marker)
            refused = False
        except store_mod.RescindedResponseRefused:
            refused = True
            assert _ids(store) == before, names
            with old_code():
                _send(store, recipient=member, **marker)
        try:
            _send(store, "task-response", sender=member, recipient="lead", status="done")
            stranded = False
        except store_mod.RescindedResponseRefused:
            stranded = True
        review_cancelled = member == "alpha" and names[0] == "review" and names[-1] in LEADS_RESCINDS
        assert refused == (stranded or review_cancelled), names
        seen[refused] += 1
    assert seen[True] and seen[False]


# ------------------------------------------------------------------------------------- neighbouring rules stay
@pytest.mark.parametrize("first, second", [(True, True), (True, False), (False, True)])
def test_a_tagged_task_keeps_the_refusal_of_1102(team, run, first, second):
    _ok(run(*_task(), *(_tags(stage="read") if first else ())))
    _ok(run(*RESCIND))
    before = _ids(team)
    rc, _, err = run(*_task(), *(_tags(stage="read") if second else ()))
    assert rc == 2 and "would have ambiguous work openers" in err and _ids(team) == before


def test_a_finished_tagged_task_keeps_the_refusal_of_1069(team, run):
    _ok(run(*_task(), *_tags(stage="read")))
    _ok(run(*_done(), "--meta", "verdict=GO"))
    _ok(run(*RESCIND))
    rc, _, err = run(*_task(), *_tags(stage="read"))
    assert rc == 2 and "was completed" in err and ITEM not in err


FAN = ["broadcast", "--from", "lead", "--all", "--kind", "task", "--meta", f"request_id={RID}", "-m", "work"]


def _stop_after_first_copy(monkeypatch, run):
    """The broadcast writes alpha's copy; beta's fails."""
    real = store_mod.Store.send

    def send(self, **kwargs):
        if kwargs["recipient"] == "beta":
            raise OSError("disk full (injected)")
        return real(self, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(store_mod.Store, "send", send)
        assert run(*FAN)[0] == 5


def test_a_direct_task_after_a_cancelled_broadcast_is_sent_only_where_it_can_be_answered(team, run, monkeypatch):
    """The history of #1043's "a plain task": beta never got a copy, so beta's task is new. Alpha got one."""
    _stop_after_first_copy(monkeypatch, run)
    _ok(run(*RESCIND))
    before = _ids(team)
    assert run(*_task(to="alpha"))[0] == 3 and _ids(team) == before
    _ok(run(*_task(to="beta")))
    _ok(run(*_done(member="beta")))


def test_a_broadcast_after_a_cancelled_direct_task_is_still_sent_and_resumed(team, run, monkeypatch):
    """Copies that `agenttalk broadcast` writes keep the rules of #1043, also the ones a resume adds."""
    for seat in ("alpha", "beta"):
        _ok(run(*_task(to=seat)))
    _ok(run(*RESCIND))
    _stop_after_first_copy(monkeypatch, run)
    _ok(run("broadcast", "--from", "lead", "--resume", RID))
    assert [m.recipient for m in team.valid_messages() if m.meta.get("broadcast_id") == RID] == ["alpha", "beta"]


def test_a_cancelled_broadcast_keeps_its_own_refusal(team, run):
    _ok(run(*FAN))
    _ok(run(*RESCIND))
    before = _ids(team)
    rc, _, err = run(*FAN)
    assert rc == 3 and "this batch was cancelled" in err and _ids(team) == before


def test_a_dead_lettered_task_is_not_requeued_after_the_rescind(team, run):
    """#1354 (was: still requeued and answered): the request was withdrawn after it was sent, so its dead letter is
    not sent again and the withdrawn work does not come back."""
    from test_dead_letter import _dead_payload

    dead = _send(team)
    _send(team, rid=RID, recipient="beta")  # keeps the request visible for the rescind
    _dead_payload(team, dead, agent="alpha")
    _ok(run(*RESCIND))
    before = _ids(team)
    rc, _, err = run("dead-letter", "requeue", "--agent", "alpha", "--id", dead.id, "--force-resolved", "--reason", "x")
    assert rc == 3 and "was rescinded by lead" in err and "new request id" in err and _ids(team) == before
    assert run(*_done())[0] != 0 and _ids(team) == before  # alpha has no request left to answer


def test_a_requeue_is_refused_when_the_rescind_also_counts_against_it(team, run):
    """`rescind --to-id` counts from that message, so the requeued task could not be answered either."""
    from test_dead_letter import _dead_payload

    dead = _send(team)
    kept = _send(team, recipient="beta")
    _dead_payload(team, dead, agent="alpha")
    _ok(run(*RESCIND, "--to-id", kept.id))
    before = _ids(team)
    requeue = ["dead-letter", "requeue", "--agent", "alpha", "--id", dead.id, "--force-resolved", "--reason", "retry"]
    rc, _, err = run(*requeue)
    assert rc == 3 and "new request id" in err and _ids(team) == before


def test_a_retried_publication_returns_the_first_copy_after_a_rescind(team):
    from agenttalk import reply_transport

    meta = {"request_id": RID}
    digest = reply_transport.operation_digest_for(
        meta, operation="terminal", body="work", kind="task", recipient="alpha"
    )
    send = {"sender": "lead", "recipient": "alpha", "kind": "task", "body": "work", "meta": meta}
    send.update(operation_nonce="a" * 32, operation_digest=digest)
    first, published = team.send_operation(**send)
    assert published
    _send(team, "rescind")
    before = _ids(team)
    again, published = team.send_operation(**send)
    assert again.id == first.id and not published and _ids(team) == before


# ------------------------------------------------------------------------------------------------ wrapped turns
def _turn(store, agent, drive):
    loop.run_loop(store, agent, drive, clock=lambda: 0.0, sleep=lambda _: None, max_polls=5, max_turns=1)


def test_a_wrapped_lead_gets_the_refusal_and_keeps_the_drafted_task(team, run, tmp_path):
    _ok(run(*_task()))
    _ok(run(*RESCIND))
    team.send(sender="beta", recipient="lead", kind="question", body="Please ask again", meta={"request_id": "q-1"})
    drafted = tmp_path / "task.md"
    drafted.write_bytes(b"Read report\n")
    seen = []

    def drive(record):
        seen.append(run(*_task(RID, "alpha", "--file", str(drafted))))
        Path(record["reply_draft"]["path"]).write_text("The old id is cancelled.", encoding="utf-8")
        return True

    _turn(team, "lead", drive)
    [(rc, _, err)] = seen
    assert rc == 3 and "a new request id" in err
    assert drafted.read_bytes() == b"Read report\n"
    assert [m.kind for m in team.messages_for("alpha")] == ["task", "rescind"]
    # the lead's own answer of that turn is not affected
    assert [m.body for m in team.messages_for("beta") if m.sender == "lead"] == ["The old id is cancelled."]
    _ok(run(*_task("tk-second", "alpha", "--file", str(drafted))))


def test_a_wrapped_members_late_draft_is_still_refused_and_kept(team, run):
    from agenttalk import reply_refusals

    _ok(run(*_task()))
    kept = []

    def drive(record):
        draft = Path(record["reply_draft"]["path"])
        draft.write_bytes(b"late report\n")
        kept.append(draft.with_suffix(".refused.md"))
        _ok(run(*RESCIND))
        assert run(*_task())[0] == 3
        return True

    _turn(team, "alpha", drive)
    assert kept[0].read_bytes() == b"late report\n"
    [refusal] = reply_refusals.list_reply_refusals(team, "alpha")
    assert "rescinded" in refusal["reason"]
    assert not [m for m in team.messages_for("lead") if m.kind == "task-response"]


@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("when", ["before-the-first-try", "while-a-file-is-busy", "answered-another-way"])
def test_a_late_draft_of_a_withdrawn_task_is_reported_once(team, run, monkeypatch, when, one_shot):
    from agenttalk import reply_refusals

    team.set_role("lead", "lead")
    _ok(run(*_task()))
    kept, elapsed = [], []

    def busy(**kwargs):
        raise PermissionError("example.json is busy")

    def drive(record):
        draft = Path(record["reply_draft"]["path"])
        draft.write_bytes(b"late report\n")
        kept.append(draft)
        if when == "before-the-first-try":
            _ok(run(*RESCIND))
        else:
            monkeypatch.setattr(team, "send_operation", busy)
        return True

    def wait(_):
        if not elapsed and when != "before-the-first-try":
            if when == "answered-another-way":
                _ok(run(*_done()))
            _ok(run(*RESCIND))
        elapsed.append(1)

    loop.run_loop(team, "alpha", drive, only_request_id=RID if one_shot else None, max_polls=5, max_turns=1,
                  clock=lambda: len(elapsed), sleep=wait)
    refused = reply_refusals.list_reply_refusals(team, "alpha")
    got = [m.kind for m in team.messages_for("lead")]
    if when == "answered-another-way":
        assert refused == [] and got == ["task-response"]
    else:
        assert got == ["question"] and "rescinded" in refused[0]["reason"] and len(refused) == 1
        assert [p.name for p in kept[0].parent.glob("*.md")] == [kept[0].with_suffix(".refused.md").name]
        assert kept[0].with_suffix(".refused.md").read_bytes() == b"late report\n"


@pytest.mark.parametrize("one_shot", [False, True])
def test_a_late_answer_to_a_withdrawn_question_is_still_sent(team, run, one_shot):
    asked = _send(team, "question")

    def drive(record):
        Path(record["reply_draft"]["path"]).write_bytes(b"late answer")
        _ok(run(*RESCIND))
        return True

    loop.run_loop(team, "alpha", drive, only_request_id=RID if one_shot else None, max_polls=5, max_turns=1,
                  clock=lambda: 0.0, sleep=lambda _: None)
    assert [(m.body, m.meta.get("in_reply_to")) for m in team.messages_for("lead")
            if m.kind == "message"] == [("late answer", asked.id)]


def test_rescind_after_first_number_is_not_absorbed_by_retry(team, monkeypatch):
    _send(team)
    real_new_id = store_mod._new_id
    fired = []

    def new_id():
        ident = real_new_id()
        if not fired:
            fired.append(True)
            _send(team, "rescind")
        return ident

    monkeypatch.setattr(store_mod, "_new_id", new_id)
    with pytest.raises(store_mod.RescindedResponseRefused):
        _send(team, recipient="beta")
    assert fired and not team.messages_for("beta")


def test_unavailable_history_validation_does_not_allow_resend(team, monkeypatch):
    _send(team)
    _send(team, "rescind")
    real_snapshot, real_load = team._hook_snapshot, team.load_config
    fired = []

    def snapshot(*args, **kwargs):
        def unavailable():
            fired.append(True)
            raise OSError("injected config read failure")

        with monkeypatch.context() as patch:
            patch.setattr(team, "load_config", unavailable)
            return real_snapshot(*args, **kwargs)

    monkeypatch.setattr(team, "_hook_snapshot", snapshot)
    with pytest.raises((store_mod.RescindedResponseRefused, store_mod.PreparedMessageRefused)):
        _send(team)
    assert fired and real_load()


@contextlib.contextmanager
def _unreadable(monkeypatch, names):
    """Reading a message file whose id is in ``names`` fails. Yields the failed reads."""
    real_read, failed = Path.read_text, []

    def read(path, *args, **kwargs):
        if path.stem in names:
            failed.append(path.stem)
            raise PermissionError("injected failed read")
        return real_read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", read)
        yield failed


CANNOT_CHECK = "Cannot check cancellation history.*nothing was published.*try again: once they can be read"


@pytest.mark.parametrize("landed", ["during the preparation", "before the send"])
def test_a_rescind_that_cannot_be_read_does_not_let_the_task_be_sent_again(team, monkeypatch, landed):
    _send(team)
    hidden = []

    def rescind():
        hidden.append(_send(team, "rescind").id)

    if landed == "before the send":
        rescind()
    else:
        _during_the_next_write(monkeypatch, rescind)
    with _unreadable(monkeypatch, hidden) as failed:
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK) as refusal:
            _send(team)
    assert failed and hidden[0] in str(refusal.value)
    if landed == "during the preparation":
        assert len(failed) == 1  # one failed read is enough
    assert [m.kind for m in team.valid_messages()] == ["task", "rescind"]
    with pytest.raises(store_mod.RescindedTaskRefused):  # the file can be read again: the same send says why
        _send(team)
    assert _send(team, rid="tk-new").meta["request_id"] == "tk-new"


@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_a_rescind_during_the_preparation_that_cannot_be_read_stops_every_request(team, monkeypatch, kind, copy):
    _send(team)
    hidden = []
    _during_the_next_write(monkeypatch, lambda: hidden.append(_send(team, "rescind").id))
    with _unreadable(monkeypatch, hidden) as failed:
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            _open(team, kind, copy)
    assert failed and not team.messages_for("beta")
    assert _open(team, kind, copy).id in _ids(team)  # beta's first request, now prepared after the rescind


def test_a_pinned_rescind_that_cannot_be_read_stops_the_first_task_of_another_member(team, monkeypatch):
    first = _send(team)
    hidden = [_send(team, "rescind", target_msg_id=first.id).id]
    with _unreadable(monkeypatch, hidden) as failed:
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            _send(team, recipient="beta")
    assert failed and not team.messages_for("beta")


@pytest.mark.parametrize("kind", sorted(store_mod.OPENER_KINDS))
def test_a_repeat_is_refused_while_the_cancelled_request_cannot_be_read(team, monkeypatch, kind):
    """The mirror case: the rescind can be read, but not the request that it cancels."""
    first = _send(team, kind)
    _send(team, "rescind")
    with _unreadable(monkeypatch, [first.id]) as failed:
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            _send(team, kind)
    assert failed and [m.kind for m in team.valid_messages()] == [kind, "rescind"]
    with pytest.raises(store_mod.RescindedResponseRefused):
        _send(team, kind)


@pytest.mark.parametrize("kind", sorted(store_mod.OPENER_KINDS))
def test_a_copy_is_refused_while_the_first_copy_of_the_cancelled_batch_cannot_be_read(team, monkeypatch, kind):
    first = team.send(sender="lead", recipient="alpha", kind=kind, body="work", _broadcast_copy=True,
                      meta={"request_id": RID, **COPY, "audience_resolved": "alpha"})  # fmt: skip
    _send(team, "rescind")
    with _unreadable(monkeypatch, [first.id]) as failed:
        with pytest.raises(ValueError, match="Cannot check whether this broadcast was cancelled"):
            _open(team, kind, True)
    assert failed and not team.messages_for("beta")
    with pytest.raises(store_mod.CancelledBroadcastRefused):
        _open(team, kind, True)


@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_a_repeat_is_refused_while_neither_the_request_nor_its_rescind_can_be_read(team, monkeypatch, kind, copy):
    first = _open(team, kind, copy)
    hidden = [first.id, _send(team, "rescind").id]
    with _unreadable(monkeypatch, hidden) as failed:
        with pytest.raises(ValueError, match="Cannot check") as refusal:
            _open(team, kind, copy)
    assert all(f"{ident}.json" in str(refusal.value) for ident in hidden)
    assert failed and _ids(team) == hidden
    with pytest.raises(store_mod.RescindedResponseRefused):
        _open(team, kind, copy)


@pytest.mark.parametrize("unread", ["request", "rescind", "both"])
@pytest.mark.parametrize("opener, answer", [("task", "task-response"), ("review-request", "review-result")])
def test_an_answer_is_refused_while_the_request_or_its_rescind_cannot_be_read(
    team, monkeypatch, opener, answer, unread
):
    first = _send(team, opener)
    rescind = _send(team, "rescind")
    hidden = {"request": [first.id], "rescind": [rescind.id], "both": [first.id, rescind.id]}[unread]

    def reply():
        return _send(team, answer, sender="alpha", recipient="lead", in_reply_to=first.id)

    with _unreadable(monkeypatch, hidden) as failed:
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            reply()
    assert failed and not team.messages_for("lead")
    with pytest.raises(store_mod.RescindedResponseRefused):
        reply()


@pytest.mark.parametrize("other", ["task", "question"])
def test_a_readable_request_to_another_member_does_not_open_a_cancelled_one(team, monkeypatch, other):
    """Beta's request under the id can be read; alpha's own request and the rescind cannot."""
    _send(team, other, recipient="beta")
    own = _send(team)
    hidden = [own.id, _send(team, "rescind").id]
    with _unreadable(monkeypatch, hidden):
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            _send(team, "task-response", sender="alpha", recipient="lead", in_reply_to=own.id)
    assert not team.messages_for("lead")


def _later_copy(team, monkeypatch, opener, later, to):
    """A request, its rescind, and a later request under the same id, as a version before #1131 published it while the
    two older files could not be read. Returns the ids of those two, and of the later request."""
    hidden = [_send(team, opener).id, _send(team, "rescind").id]
    with _unreadable(monkeypatch, hidden), monkeypatch.context() as old_version:
        old_version.setattr(store_mod.Store, "_refuse_unread", staticmethod(lambda *a, **k: None))
        copy = _send(team, later, recipient=to).id
    assert hidden[0] < hidden[1] < copy
    return hidden, copy


@pytest.mark.parametrize(
    "later, to, named",
    [("question", "beta", True), ("question", "alpha", True), ("same", "alpha", True),
     ("question", "beta", False), ("question", "alpha", False), ("same", "beta", False)],
)  # fmt: skip
@pytest.mark.parametrize("opener, answer", [("task", "task-response"), ("review-request", "review-result")])
def test_a_later_readable_request_does_not_open_a_cancelled_one_for_its_answer(
    team, monkeypatch, opener, answer, later, to, named
):
    """``named``: the answer says which message it replies to; otherwise it only carries the request id."""
    hidden, _ = _later_copy(team, monkeypatch, opener, opener if later == "same" else later, to)

    def reply():
        return _send(team, answer, sender="alpha", recipient="lead", **({"in_reply_to": hidden[0]} if named else {}))

    with _unreadable(monkeypatch, hidden) as failed:
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            reply()
    assert failed and not team.messages_for("lead")
    with pytest.raises(store_mod.RescindedResponseRefused):
        reply()


@pytest.mark.parametrize("to", ["alpha", "beta"])
@pytest.mark.parametrize("kind", ["task", "question", "review-request", "proposal"])
def test_a_later_readable_request_does_not_open_a_cancelled_one_for_a_repeat(team, monkeypatch, kind, to):
    hidden, _ = _later_copy(team, monkeypatch, kind, kind, to)
    with _unreadable(monkeypatch, hidden) as failed:
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            _send(team, kind)
    assert failed
    with pytest.raises(store_mod.RescindedResponseRefused):
        _send(team, kind)


@pytest.mark.parametrize("kind, copy", EVERY, ids=lambda v: v if isinstance(v, str) else "copy" if v else "direct")
def test_a_file_that_can_never_be_read_stops_only_what_it_could_have_cancelled(team, monkeypatch, kind, copy):
    (team.messages_dir / "20000101-000000-000000-aaaa.json").mkdir()  # older than every request
    (team.messages_dir / "not-a-message-id.json").mkdir()
    first = _send(team)
    assert _open(team, kind, copy).id in _ids(team)  # the id is in use, and the old file cannot cancel it
    newer = _send(team, "note", rid="tk-other").id
    with _unreadable(monkeypatch, [newer]) as failed:  # now two files that can never be read
        sent = _send(team, kind, rid=store_mod.fresh_request_id("new-"))  # an id made just now stays open
        answer = {"task": "task-response", "review-request": "review-result"}.get(kind, "message")
        _send(team, answer, sender="alpha", recipient="lead", rid=sent.meta["request_id"], in_reply_to=sent.id)
    assert failed and first.id < newer < sent.id


def test_an_id_made_just_now_is_new_for_one_publication_only(team, monkeypatch):
    rid = store_mod.fresh_request_id("new-")
    hidden = [_send(team, rid=rid).id, _send(team, "rescind", rid=rid).id]
    with _unreadable(monkeypatch, hidden):
        with pytest.raises(store_mod.PreparedMessageRefused, match=CANNOT_CHECK):
            _send(team, rid=rid)


@pytest.mark.parametrize("broadcast", [False, True], ids=["task", "broadcast"])
def test_a_first_request_under_a_chosen_id_waits_until_one_of_two_unreadable_files_is_repaired(
    team, run, monkeypatch, broadcast
):
    """The accepted cost: the store cannot tell that an id somebody chose was never used. The refusal names the files
    and says how to recover, and the same command works when one file is repaired: one cannot be both messages."""
    hidden = [_send(team, "note", rid="tk-other").id, _send(team, "note", rid="tk-other").id]
    before = _ids(team)
    command = _task("tk-my-own")
    if broadcast:
        command = ["broadcast", "--from", "lead", "--all", "--kind", "task", "-m", "Read report",
                   "--meta", "request_id=tk-my-own"]  # fmt: skip
    with _unreadable(monkeypatch, hidden):
        rc, _, err = run(*command)
        assert rc == (5 if broadcast else 2)
        assert f"could not be read: {hidden[0]}.json, {hidden[1]}.json; " in err
        assert "Make them readable again" in err and "once they can be read, the same command works" in err
        assert "without a request id of your own" in err
        hidden.pop()  # repaired
        _ok(run(*command))
    assert {m.meta.get("request_id") for m in team.valid_messages() if m.id not in before} == {"tk-my-own"}


def test_a_refusal_names_at_most_five_files(team, monkeypatch):
    hidden = [_send(team, "note", rid="tk-other").id for _ in range(7)]
    with _unreadable(monkeypatch, hidden):
        with pytest.raises(store_mod.PreparedMessageRefused, match="and 2 older; nothing was published") as refusal:
            _send(team)
    assert [ident in str(refusal.value) for ident in hidden] == [False] * 2 + [True] * 5


def test_two_files_that_can_never_be_read_do_not_stop_a_question_to_a_group_from_the_web_console(team, monkeypatch):
    """The console sends one plain copy per member under one id: the second copy is no repeat."""
    hidden = [_send(team, "note", rid="tk-other").id, _send(team, "note", rid="tk-other").id]
    team.set_role("lead", "lead")
    team.write_intent("broadcast", {"audience": {"kind": "all"}, "body": "work", "message_kind": "question"})
    with _unreadable(monkeypatch, hidden) as failed:
        assert intents.drain_intents(team, pid=123, max_per_tick=1)["applied"] == 1
    assert failed and [m.kind for who in ("alpha", "beta") for m in team.messages_for(who)][-2:] == ["question"] * 2


@pytest.mark.parametrize("command", ["task", "send", "propose", "escalate", "broadcast"])
def test_two_files_that_can_never_be_read_do_not_stop_a_new_request(team, run, monkeypatch, command):
    hidden = [_send(team, "note", rid="tk-other").id, _send(team, "note", rid="tk-other").id]
    argv = {
        "task": ["task", "--to", "alpha", "--subject", "Check report"],
        "send": ["send", "--to", "alpha", "--kind", "question"],
        "propose": ["propose", "--to", "alpha"],
        "escalate": ["escalate", "--to", "alpha"],
        "broadcast": ["broadcast", "--all", "--kind", "question"],
    }[command]
    with _unreadable(monkeypatch, hidden) as failed:
        _ok(run(*argv, "--from", "lead", "-m", "work"))
    assert failed


def test_rescind_started_at_first_number_waits_and_cancels(team, monkeypatch):
    import threading

    _send(team)
    main_thread = threading.get_ident()
    attempted, finished = threading.Event(), threading.Event()
    errors, workers, landed_during_number = [], [], []
    real_id = store_mod._raw_new_id
    publication = store_mod.Store._message_publication_lock
    send_lock = store_mod.Store._send_lock

    @contextlib.contextmanager
    def watched_publication(self, **kwargs):
        if threading.get_ident() != main_thread:
            attempted.set()
        with publication(self, **kwargs):
            yield

    def rescind():
        try:
            _send(team, "rescind")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            finished.set()

    def number():
        if threading.get_ident() == main_thread and not workers:
            worker = threading.Thread(target=rescind)
            workers.append(worker)
            worker.start()
            assert attempted.wait(8)
            landed_during_number.append(finished.wait(0.7))
        return real_id()

    @contextlib.contextmanager
    def wait_for_rescind(self, **kwargs):
        if threading.get_ident() == main_thread and workers and not kwargs.get("publication", False):
            assert finished.wait(15)
        with send_lock(self, **kwargs):
            yield

    monkeypatch.setattr(store_mod.Store, "_message_publication_lock", watched_publication)
    monkeypatch.setattr(store_mod.Store, "_send_lock", wait_for_rescind)
    monkeypatch.setattr(store_mod, "_raw_new_id", number)
    try:
        with pytest.raises(store_mod.RescindedResponseRefused):
            _send(team, recipient="beta")
    finally:
        for worker in workers:
            worker.join(15)
    assert landed_during_number == [False] and finished.is_set() and not errors
    assert not team.messages_for("beta")


def test_reset_before_first_number_refuses_the_prepared_send(team, monkeypatch):
    real = store_mod.Store._send_lock
    reset = []

    @contextlib.contextmanager
    def first_number(self, **kwargs):
        if kwargs.get("publication") and not reset:
            reset.append(True)
            self.reset()
        with real(self, **kwargs):
            yield

    monkeypatch.setattr(store_mod.Store, "_send_lock", first_number)
    with pytest.raises(store_mod.PreparedMessageRefused, match="The store was reset"):
        _send(team)
    assert reset and not team.valid_messages()


@pytest.mark.parametrize("broadcast", [False, True], ids=["direct", "broadcast-copy"])
def test_unavailable_signing_trust_refuses_locked_history_refresh(team, tmp_path, monkeypatch, broadcast):
    from agenttalk import signing

    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "key"))
    signing.init_key(team.project_id())
    _send(team, recipient="beta")
    _send(team, "rescind", recipient="beta")
    before = _ids(team)
    real_snapshot = team._hook_snapshot
    fired = []

    def snapshot(*args, **kwargs):
        if kwargs.get("strict"):
            with monkeypatch.context() as patch:

                def unavailable(project):
                    fired.append(project)
                    raise OSError("injected signing-key read failure")

                patch.setattr(signing, "load_key", unavailable)
                return real_snapshot(*args, **kwargs)
        return real_snapshot(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(team, "_hook_snapshot", snapshot)
        with pytest.raises(store_mod.PreparedMessageRefused, match="[Cc]annot check cancellation history"):
            _open(team, "task", broadcast)
    assert fired and _ids(team) == before
    with pytest.raises(store_mod.RescindedResponseRefused):
        _send(team, recipient="beta")
    sent = _send(team, recipient="beta", rid="tk-after-recovery")
    assert sent.meta["request_id"] == "tk-after-recovery"


def test_broadcast_guard_does_not_forget_cancellation_when_signing_key_cannot_be_read(team, tmp_path, monkeypatch):
    from agenttalk import signing

    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "key"))
    signing.init_key(team.project_id())
    _open(team, "task", True)
    _send(team, "rescind", recipient="beta")
    before = _ids(team)
    guard = team._refuse_cancelled_broadcast
    fired = []

    def broken_guard(*args):
        with monkeypatch.context() as patch:

            def unavailable(project):
                fired.append(project)
                raise OSError("injected signing-key read failure")

            patch.setattr(signing, "load_key", unavailable)
            return guard(*args)

    with monkeypatch.context() as patch:
        patch.setattr(team, "_refuse_cancelled_broadcast", broken_guard)
        with pytest.raises((store_mod.PreparedMessageRefused, ValueError), match="[Cc]annot check"):
            team.send(
                sender="lead",
                recipient="alpha",
                kind="task",
                body="work",
                _broadcast_copy=True,
                meta={"request_id": RID, **COPY},
            )
    assert fired and _ids(team) == before
    with pytest.raises(store_mod.CancelledBroadcastRefused):
        team.send(
            sender="lead",
            recipient="alpha",
            kind="task",
            body="work",
            _broadcast_copy=True,
            meta={"request_id": RID, **COPY},
        )
