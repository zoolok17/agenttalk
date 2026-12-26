"""#1354 and the last point of #706: `dead-letter requeue` never brings back a request that was withdrawn.

A lead withdraws (rescinds) a task while the member works on it; the member's turn fails and the task becomes a dead
letter. Sending it again must be refused, with nothing stored, and the refusal says who withdrew it, when, and how to
send new work. No refusal advises a requeue that would then be refused, and the notice about the failed message
suggests `dead-letter resolve` instead of `requeue` for a withdrawn request.
"""

from agenttalk import cli
from agenttalk.wrapper import recv_api
from test_1069_tagged_reask import ITEM, RID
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
