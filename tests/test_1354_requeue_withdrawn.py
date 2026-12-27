"""#1354 and the last point of #706: `dead-letter requeue` never brings back a request that was withdrawn.

A lead withdraws (rescinds) a task while the member works on it; the member's turn fails and the task becomes a dead
letter. Sending it again must be refused, with nothing stored, and the refusal says who withdrew it, when, and how to
send new work. No refusal advises a requeue that would then be refused, and the notice about the failed message
suggests `dead-letter resolve` instead of `requeue` for a withdrawn request.
"""

import json
import re

import pytest

from agenttalk import cli
from agenttalk.wrapper import recv_api
from test_1069_tagged_reask import FRESH, ITEM, RID, _cli, _task, _team
from test_1104_rescinded_resend import _unreadable
from test_dead_letter import _dead_payload, _requeue, _requeue_store


def _files(store):
    return sorted(p.name for p in store.messages_dir.iterdir())


def _withdraw(store, rid=RID):
    assert cli.main(["--root", str(store.root), "rescind", "--from", "lead", "--to-request", rid, "-m", "stop"]) == 0
    return next(m for m in store.valid_messages() if m.kind == "rescind" and m.meta.get("request_id") == rid)


def _withdrawn_dead_letter(store, kind="task"):
    """The member's turn fails after the lead withdrew the request; the dead letter is made by the store directly."""
    task = store.send(sender="lead", recipient="beta", kind=kind, body="work", meta={"request_id": RID})
    rescind = _withdraw(store)
    record = next(r for r in recv_api.records(store, "beta") if r["id"] == task.id)
    store.dead_letter("beta", record, reason="failed", failure_class="poison", at="2026-12-26T00:00:00Z")
    return task, rescind


def test_requeue_of_a_withdrawn_task_is_refused_and_stores_nothing(tmp_path, monkeypatch, capsys):
    store = _requeue_store(tmp_path, monkeypatch, False)
    task, rescind = _withdrawn_dead_letter(store)
    before = _files(store)
    capsys.readouterr()
    assert _requeue(store, task) == 3
    out, err = capsys.readouterr()
    assert not out, out
    assert f'request {RID} was rescinded by lead at "{rescind.ts}"' in err, err
    assert "nothing was published" in err and "new request id" in err, err
    assert "agenttalk task --from <lead-or-liaison> --to beta" in err, err  # how to send it as new work
    assert _files(store) == before
    assert store._read_requeue_state("beta", task.id) is None
    # the request is not current again: `check` still finds no live request (the task left the store)
    rc = cli.main(["--root", str(store.root), "check", "--for", "beta", "--to-request", RID])
    out = capsys.readouterr().out
    assert rc == 4 and out.startswith("unknown") and "current" not in out, out


def test_requeue_of_a_withdrawn_review_request_is_refused(tmp_path, monkeypatch, capsys):
    store = _requeue_store(tmp_path, monkeypatch, False)
    request, rescind = _withdrawn_dead_letter(store, "review-request")
    before = _files(store)
    capsys.readouterr()
    assert _requeue(store, request) == 3
    assert f'was rescinded by lead at "{rescind.ts}"' in capsys.readouterr().err
    assert _files(store) == before


def test_control_a_requeue_of_a_task_that_was_not_withdrawn_is_sent(tmp_path, monkeypatch):
    store = _requeue_store(tmp_path, monkeypatch, False)
    task = store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": RID})
    record = next(r for r in recv_api.records(store, "beta") if r["id"] == task.id)
    store.dead_letter("beta", record, reason="failed", failure_class="poison", at="2026-12-26T00:00:00Z")
    before = len(_files(store))
    assert _requeue(store, task) == 0
    assert len(_files(store)) == before + 1


def _repeat_refusal(store, capsys, task):
    before = _files(store)
    capsys.readouterr()
    assert _requeue(store, task) == 2
    err = capsys.readouterr().err
    assert "already requeued" in err, err
    assert _files(store) == before
    return err


def test_repeat_refusal_does_not_advise_retrying_a_copy_that_was_answered_done(tmp_path, monkeypatch, capsys):
    """#706, last point: the copy was answered done, so requeueing it would be refused; advise new work instead."""
    store = _requeue_store(tmp_path, monkeypatch, False)
    task = store.send(
        sender="lead",
        recipient="beta",
        kind="task",
        body="work",
        meta={"request_id": RID, "work_item": ITEM, "stage": "build"},
    )
    _dead_payload(store, task)
    assert _requeue(store, task) == 0
    copy = next(m for m in store.messages_for("beta") if m.meta.get("requeued_from") == task.id)
    store.send(
        sender="beta",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": copy.id, "status": "done"},
    )
    _dead_payload(store, copy)
    err = _repeat_refusal(store, capsys, task)
    assert "Retry that copy" not in err and f"--id {copy.id}" not in err, err
    assert f"The copy {copy.id} cannot be retried as it is" in err and "was completed" in err, err
    assert "as new work (not a retry) under a new request id" in err, err


def test_repeat_refusal_does_not_advise_retrying_a_copy_that_was_withdrawn(tmp_path, monkeypatch, capsys):
    store = _requeue_store(tmp_path, monkeypatch, False)
    task = store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": RID})
    _dead_payload(store, task)
    assert _requeue(store, task) == 0
    copy = next(m for m in store.messages_for("beta") if m.meta.get("requeued_from") == task.id)
    _withdraw(store)
    record = next(r for r in recv_api.records(store, "beta") if r["id"] == copy.id)
    store.dead_letter("beta", record, reason="failed", failure_class="poison", at="2026-12-26T00:00:00Z")
    err = _repeat_refusal(store, capsys, task)
    assert "Retry that copy" not in err and f"--id {copy.id}" not in err, err
    assert f"The copy {copy.id} cannot be retried as it is" in err and "was rescinded by lead" in err, err
    # and the copy itself is refused too, the way the advice says
    before = _files(store)
    assert _requeue(store, copy) == 3
    assert _files(store) == before


def test_a_damaged_withdrawal_is_named_before_the_command_that_would_set_it_aside(tmp_path, monkeypatch, capsys):
    """A reset stops withdrawn work from looking current. The retry is only for a successful repair."""
    store = _requeue_store(tmp_path, monkeypatch, False)
    task, rescind = _withdrawn_dead_letter(store)
    (store.messages_dir / f"{rescind.id}.json").write_text("{bad", encoding="utf-8")
    before = _files(store)
    capsys.readouterr()
    assert _requeue(store, task) == 2
    err = capsys.readouterr().err
    assert _files(store) == before and f"{rescind.id}.json" in err, err
    steps = [
        "may be a withdrawal (rescind), of this request or of another one",
        "stop here and keep the messages",
        "try to repair",
        "agenttalk prune --invalid --dry-run",
        "agenttalk barrier bump --from <agent>",
        "If that fails, stop here.",
        "If it worked, run agenttalk prune --invalid",
        "new request id",
        "only if repair ruled out withdrawal and no reset was needed",
        "Retry the same dead letter",
    ]
    places = [err.find(step) for step in steps]
    assert -1 not in places and places == sorted(places), err
    assert "Then send it again" not in err


def test_following_the_printed_steps_keeps_the_old_request_stopped_and_allows_new_work(tmp_path, capsys):
    store = _team(tmp_path)
    code, _, err = _task(capsys, store, RID, to="beta", tags=[])
    assert code == 0, err
    rescind = _withdraw(store)
    damaged = store.messages_dir / f"{rescind.id}.json"
    damaged.write_text("{bad", encoding="utf-8")
    code, _, err = _task(capsys, store, RID, to="beta", tags=[])
    assert code != 0 and damaged.name in err, err

    # A preview changes nothing. The first command that moves files must come after the new marker.
    commands = re.findall(r"agenttalk (barrier bump --from <agent>|prune --invalid(?: --dry-run)?)", err)
    assert commands == ["prune --invalid --dry-run", "barrier bump --from <agent>", "prune --invalid"], err
    check = ["check", "--for", "beta", "--epoch", "--gates", "--to-request"]
    for command in commands:
        assert _cli(capsys, store.root, *command.replace("<agent>", "lead").split())[0] == 0
        assert _cli(capsys, store.root, *check, RID)[0] == 3
    assert not damaged.exists()
    assert _task(capsys, store, FRESH, to="beta", tags=[])[0] == 0
    assert _cli(capsys, store.root, *check, FRESH)[0] == 0


def _notice(store, task, failure_class="poison"):
    info = {
        "agent": "beta",
        "msg_id": task.id,
        "from": "lead",
        "kind": task.kind,
        "attempts": 1,
        "failure_class": failure_class,
        "summary": "failed",
        "first_at": "t",
    }
    assert cli._dead_letter_notifier(store, "beta")(info, disposed=True)
    return next(m for m in store.messages_for("lead") if m.subject == "dead-letter notice").body


def test_the_failed_message_notice_suggests_resolve_for_a_withdrawn_request(tmp_path, monkeypatch):
    store = _requeue_store(tmp_path, monkeypatch, False)
    task, _ = _withdrawn_dead_letter(store)
    body = _notice(store, task)
    assert "dead-letter requeue" not in body, body
    assert f"agenttalk dead-letter resolve --agent beta --id {task.id} --reason" in body, body
    assert "was rescinded by lead" in body, body


def test_control_the_failed_message_notice_still_suggests_requeue(tmp_path, monkeypatch):
    store = _requeue_store(tmp_path, monkeypatch, False)
    task = store.send(sender="lead", recipient="beta", kind="task", body="work", meta={"request_id": RID})
    record = next(r for r in recv_api.records(store, "beta") if r["id"] == task.id)
    store.dead_letter("beta", record, reason="failed", failure_class="poison", at="2026-12-26T00:00:00Z")
    body = _notice(store, task)
    assert f"agenttalk dead-letter requeue --agent beta --id {task.id}" in body, body
    assert "dead-letter resolve" not in body, body


def test_a_failed_withdrawal_check_keeps_the_notice_and_never_advises_requeue(tmp_path, monkeypatch):
    """The check itself fails (a passing disk error): the notice still goes out, says it could not check, and gives an
    inspection step, never the requeue command as if a retry were safe."""
    store = _requeue_store(tmp_path, monkeypatch, False)
    task, _ = _withdrawn_dead_letter(store)

    def unreadable(*_args, **_kwargs):
        raise OSError("the disk did not answer")

    monkeypatch.setattr(cli, "_retry_problem", unreadable)
    before = len(_files(store))
    body = _notice(store, task)
    assert len(_files(store)) == before + 1  # the notice, and nothing else
    assert "dead-letter requeue" not in body, body
    assert "could not be checked" in body and "the disk did not answer" in body, body
    assert f"agenttalk dead-letter show --agent beta --id {task.id}" in body, body


# Fix round 2: a requeue goes through exactly the checks of an ordinary send of its kind, with the dead letter known
# to all of them. What an ordinary send refuses, a requeue refuses too, and stores nothing.
KINDS = [("task", False), ("review-request", False), ("question", False), ("proposal", False), ("task", True)]
STATES = ["not withdrawn", "withdrawn", "withdrawal held", "withdrawal damaged"]
CANNOT_CHECK = "Cannot check cancellation history"


def _open(store, kind, copy):
    group = {"broadcast_id": RID, "audience": "all", "audience_kind": "all", "audience_resolved": "beta"}
    meta = {"request_id": RID, **(group if copy else {})}
    return store.send(sender="lead", recipient="beta", kind=kind, body="work", _broadcast_copy=copy, meta=meta)


def _set_aside(store, kind, copy, state, dead=True):
    """The request becomes a dead letter (unless ``dead`` is False); the withdrawal, if any, came after it was sent."""
    sent = _open(store, kind, copy)
    rescind = None if state == "not withdrawn" else _withdraw(store)
    if dead:
        record = next(r for r in recv_api.records(store, "beta") if r["id"] == sent.id)
        store.dead_letter("beta", record, reason="failed", failure_class="poison", at="2026-12-26T00:00:00Z")
    if state == "withdrawal damaged":
        (store.messages_dir / f"{rescind.id}.json").write_text("{", encoding="utf-8")
    held = [rescind.id] if state == "withdrawal held" else []
    return sent, rescind, held


def _ordinary_send(tmp_path, monkeypatch, kind, copy, state):
    """The checks the requeue must match: in a second store the request stays where it was (no dead letter), and the
    lead sends it again by hand under the same number. Returns the refusal, or None when it was sent."""
    (tmp_path / "control").mkdir()
    store = _requeue_store(tmp_path / "control", monkeypatch, False)
    _, _, held = _set_aside(store, kind, copy, state, dead=False)
    before = _files(store)
    try:
        with _unreadable(monkeypatch, held):
            _open(store, kind, copy)
    except ValueError as refusal:
        assert _files(store) == before
        return str(refusal)
    return None


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("kind, copy", KINDS, ids=["task", "review-request", "question", "proposal", "group-copy"])
def test_a_requeue_refuses_what_an_ordinary_send_refuses(tmp_path, monkeypatch, capsys, kind, copy, state):
    store = _requeue_store(tmp_path, monkeypatch, False)
    sent, rescind, held = _set_aside(store, kind, copy, state)
    before = _files(store)
    capsys.readouterr()
    with _unreadable(monkeypatch, held) as failed:
        rc = _requeue(store, sent)
    out, err = capsys.readouterr()
    assert failed or not held  # the held file was really asked for
    if state == "not withdrawn":
        assert rc == 0 and "requeued dead-letter" in out, err
        assert len(_files(store)) == len(before) + 1  # the fresh copy, exactly once
        return
    assert not out, out
    assert _files(store) == before  # nothing stored
    assert store._read_requeue_state("beta", sent.id) is None
    if state == "withdrawn":
        assert rc == 3 and f'was rescinded by lead at "{rescind.ts}"' in err, err
        assert "new request id" in err, err
    else:
        assert rc == 2 and CANNOT_CHECK in err and rescind.id in err, err
        assert "Retry the same dead letter" in err and f"dead-letter requeue --agent beta --id {sent.id}" in err, err
    refused = _ordinary_send(tmp_path, monkeypatch, kind, copy, state)  # an ordinary send is refused the same way
    assert refused and ("Cannot check" in refused) == (state != "withdrawn"), refused  # a group copy says "whether"


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("kind, copy", KINDS, ids=["task", "review-request", "question", "proposal", "group-copy"])
def test_the_notice_never_advises_a_requeue_that_is_refused(tmp_path, monkeypatch, kind, copy, state):
    store = _requeue_store(tmp_path, monkeypatch, False)
    sent, _, held = _set_aside(store, kind, copy, state)
    before = len(_files(store))
    with _unreadable(monkeypatch, held):
        body = _notice(store, sent)
    assert len(_files(store)) == before + 1  # the notice, and nothing else
    requeue = f"agenttalk dead-letter requeue --agent beta --id {sent.id}"
    resolve = f"agenttalk dead-letter resolve --agent beta --id {sent.id} --reason TEXT --from lead"
    if state == "not withdrawn":
        assert requeue in body and "dead-letter resolve" not in body, body
    elif state == "withdrawn":
        assert requeue not in body and resolve in body and "was rescinded by lead" in body, body
    else:
        assert requeue not in body and "could not be checked" in body and CANNOT_CHECK in body, body


def test_no_retry_is_offered_while_a_valid_withdrawal_names_no_request(tmp_path, monkeypatch, capsys):
    """Such a withdrawal is readable and stays, so the same retry would be refused again (#1287)."""
    store = _requeue_store(tmp_path, monkeypatch, False)
    task, rescind = _withdrawn_dead_letter(store)
    path = store.messages_dir / f"{rescind.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["meta"]["request_id"]
    path.write_text(json.dumps(data), encoding="utf-8")
    before = _files(store)
    capsys.readouterr()
    assert _requeue(store, task) == 2
    err = capsys.readouterr().err
    assert _files(store) == before and f"{rescind.id}.json (valid rescind)" in err, err
    assert "Retry the same dead letter" not in err and "dead-letter requeue --agent" not in err, err
    assert "new request id" in err and "agenttalk task --from <lead-or-liaison> --to beta" in err, err


@pytest.mark.parametrize("damaged", [False, True])
def test_a_known_withdrawal_without_a_number_decides_while_another_file_is_busy(tmp_path, monkeypatch, capsys, damaged):
    store = _requeue_store(tmp_path, monkeypatch, False)
    task, rescind = _withdrawn_dead_letter(store)
    path = store.messages_dir / f"{rescind.id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["meta"]["request_id"]
    path.write_text(json.dumps(data), encoding="utf-8")
    note = store.send(sender="lead", recipient="beta", kind="note", body="other")
    if damaged:
        broken = store.send(sender="lead", recipient="beta", kind="note", body="other")
        (store.messages_dir / f"{broken.id}.json").write_text("{", encoding="utf-8")
    before = _files(store)
    capsys.readouterr()
    with _unreadable(monkeypatch, {note.id}) as failed:
        assert _requeue(store, task) == 2
    err = capsys.readouterr().err
    assert failed and _files(store) == before and f"{rescind.id}.json (valid rescind)" in err, err
    assert "Retry the same dead letter" not in err and "dead-letter requeue --agent" not in err, err
    assert "the same command works" not in err and "new request id" in err, err
