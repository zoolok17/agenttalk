"""A busy file during a turn must not cost a finished answer."""

import errno
import io
import json
import os
import sys
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

import pytest

from agenttalk import _atomic, cli, doctor, reply_refusals, reply_transport, threads, wrapper_runtime
from agenttalk.store import LockContention, Store
from agenttalk.wrapper import draft_proof, loop, run, session
from agenttalk.wrapper_logs import WrapperLifecycleLog


@pytest.fixture(params=["fixed", None])
def task(tmp_path, monkeypatch, request):
    monkeypatch.setattr("agenttalk.store._process_start_token", lambda pid: request.param)
    monkeypatch.setattr(draft_proof, "_process_start_token", lambda pid: request.param)
    monkeypatch.setattr(_atomic, "_sandbox_direct_write", False)
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    msg = store.send(sender="lead", recipient="worker", kind="task", body="work", meta={"request_id": "trial"})
    return store, msg, reply_transport.reply_draft_path(store, "worker", msg.id)


@contextmanager
def held(store, path, share=0):
    if sys.platform != "win32":
        pytest.skip("Windows file sharing modes require CreateFileW")
    import ctypes
    from ctypes import wintypes

    assert path.resolve(strict=True).is_relative_to(store.dir.resolve()) and path.stat().st_nlink == 1
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, share, None, 3, 128, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        assert kernel.CloseHandle(handle)


def serve(store, drive, *, once=False, clock=lambda: 0, sleep=lambda _: None, **kwargs):
    return loop.run_loop(store, "worker", drive, only_request_id="trial" if once else None,
                         max_polls=3, max_turns=1, clock=clock, sleep=sleep,
                         interruption_redrive_seconds=0, **kwargs)


def delivered(task):
    store, msg, draft = task
    assert [(m.kind, m.body, m.meta.get("in_reply_to")) for m in store.messages_for("lead")] == [
        ("task-response", "finished", msg.id)]
    assert not list(draft.parent.glob("*.refused*"))
    assert not list(draft.parent.glob("*.earlier*"))


@pytest.mark.parametrize("file", ["heartbeat", "wrapper-runtime.json", "wrapper-session.json"])
@pytest.mark.parametrize("real", [False, True], ids=["denied", "held"])
def test_monitor_write_failure_allows_answer(task, monkeypatch, capsys, file, real):
    store, msg, draft = task
    path = store.state_dir / f"worker.{file}"
    state = session.SessionState(cli="codex")
    writer = wrapper_runtime.WrapperRuntimeWriter(store.state_dir, "worker", "generation")
    session.save_session(store, "worker", state)
    store.write_heartbeat("worker")
    calls = []

    class Stream(list):
        returncode = 0

    def spawn(argv, stdin):
        calls.append(argv)
        writer.active(456, "start")
        draft.write_text("finished", encoding="utf-8")
        if real:
            stack.enter_context(held(store, path))
        else:
            def denied(*args, **kwargs):
                raise PermissionError(str(path))

            if file == "wrapper-runtime.json":
                monkeypatch.setattr(wrapper_runtime, "_atomic_write", denied)
            else:
                module, attr = (_atomic, "write_text") if file == "wrapper-session.json" else (
                    sys.modules["agenttalk.store"], "_atomic_write_text")
                original = getattr(module, attr)
                monkeypatch.setattr(module, attr, lambda p, *a, **kw: denied() if p == path else original(p, *a, **kw))
        return Stream(['{"type":"turn.started"}', '{"type":"turn.completed","usage":{}}'])

    drive = run.make_drive(store, "worker", "codex", state, ["codex"], spawn=spawn, runtime_writer=writer,
                           persist=lambda st: session.save_session(store, "worker", st), render=False)
    with ExitStack() as stack:
        assert serve(store, drive) == 1
    assert file in capsys.readouterr().err
    assert len(calls) == 1 and store.cursor("worker") == msg.id
    delivered(task)


def finish(record):
    Path(record["reply_draft"]["path"]).write_text("finished", encoding="utf-8")
    return True


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("file", ["config.json", "state/message-publication-order.json",
                                  "state/message-publication-order.anchor.json", "draft",
                                  ".message-publication.generation"])
def test_busy_during_send(task, monkeypatch, file, once):
    store, msg, draft = task
    calls = []
    lock = store._message_publication_lock
    monkeypatch.setattr(store, "_message_publication_lock", lambda **kw: lock(timeout=0.05))

    def drive(record):
        calls.append(record["id"])
        finish(record)
        path = draft if file == "draft" else store.dir / file
        stack.enter_context(held(store, path, share=4 if once else 0))
        return True

    with ExitStack() as stack:
        assert serve(store, drive, once=once, sleep=lambda _: stack.close()) == 1
    assert calls == [msg.id]
    assert (store.thread_seen("worker", "trial") if once else store.cursor("worker")) == msg.id
    delivered(task)


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("during", ["retry", "stored", "withdrawn", "stored-before-error"])
def test_busy_store_retries_send_only(task, monkeypatch, once, during):
    store, msg, draft = task
    send = store.send_operation
    attempts, calls = [], []

    def busy(**kwargs):
        attempts.append(kwargs["operation_nonce"])
        if len(attempts) == 1:
            if during == "stored-before-error":
                send(**kwargs)
            raise PermissionError("temporarily denied")
        return send(**kwargs)

    def drive(record):
        calls.append(record["id"])
        return finish(record)

    def pause(delay):
        if during == "withdrawn":
            store.send(sender="lead", recipient="worker", kind="rescind", body="stop", meta={"request_id": "trial"})
        if during == "stored":
            store.send(sender="worker", recipient="lead", kind="task-response", body="finished",
                       meta={"request_id": "trial", "status": "done", "in_reply_to": msg.id})

    monkeypatch.setattr(store, "send_operation", busy)
    assert serve(store, drive, once=once, sleep=pause) == 1
    assert calls == [msg.id]
    assert len(set(attempts)) == 1 and len(attempts) == (2 if during == "retry" else 1)
    if during == "withdrawn":  # not sent: the lead is told of the refusal, once (#1104)
        assert [m.subject for m in store.messages_for("lead")] == ["reply-refusal notice"]
        assert draft.with_suffix(".refused.md").read_bytes() == b"finished"
    else:
        delivered(task)


@pytest.mark.parametrize("once", [False, True])
def test_timeout_keeps_answer_and_tells_lead_once(task, monkeypatch, capsys, once):
    store, msg, draft = task
    attempts, stamps, pauses, calls = [], [], [], []

    def busy(**kwargs):
        attempts.append(kwargs["operation_nonce"])
        if len(attempts) > 100:
            pytest.fail("send never yielded")
        raise PermissionError("example.json is busy")

    def drive(record):
        calls.append(record["id"])
        return finish(record)

    def pause(seconds):
        assert seconds <= loop.HEARTBEAT_INTERVAL_SECONDS
        pauses.append(seconds)

    monkeypatch.setattr(store, "send_operation", busy)
    turns = serve(store, drive, once=once, clock=lambda: sum(pauses), sleep=pause,
                  heartbeat=lambda: stamps.append(sum(pauses)))
    assert calls == [msg.id] and len(set(attempts)) == 1
    assert sum(pauses) == pytest.approx(300) and len(stamps) >= len(pauses)
    assert "example.json" in capsys.readouterr().err
    if once:
        assert not turns and not store.thread_seen("worker", "trial")
    else:
        assert turns == 1 and store.cursor("worker") == msg.id
    saved, = draft.parent.glob("*.md")
    assert not draft.exists()
    assert saved.read_bytes() == b"finished"
    notice, = store.messages_for("lead")
    assert "finished" in notice.body and "example.json" in notice.body and "refused" not in notice.body
    assert str(saved) in notice.body and msg.id in notice.body


@pytest.mark.parametrize("fault", ["state/message-publication-order.json", "config.json", "disk full"])
def test_doctor_can_find_answer_when_notice_also_fails(task, monkeypatch, fault):
    store, msg, draft = task
    elapsed, records_at_notice = [], []
    recipient = store.stopped_agent_notice_recipient

    def check_record(agent):
        records_at_notice.append(reply_refusals.read_reply_refusal(store, agent, msg.id))
        return recipient(agent)

    def full(**kwargs):
        raise OSError(errno.ENOSPC, "disk full")

    def drive(record):
        finish(record)
        if fault == "disk full":
            monkeypatch.setattr(store, "send_operation", full)
            monkeypatch.setattr(store, "send", full)
        else:
            stack.enter_context(held(store, store.dir / fault))
        return True

    monkeypatch.setattr(store, "stopped_agent_notice_recipient", check_record)
    with ExitStack() as stack:
        assert serve(store, drive, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300)) == 1
    during = list(records_at_notice)  # before doctor, which looks up the recipient too
    assert store.cursor("worker") == msg.id and not store.messages_for("lead")
    warning = doctor._check_reply_refused(store)
    assert warning and warning.status == "warn"
    item, = warning.data["messages"]
    saved, = draft.parent.glob("*.md")
    assert during and all(seen == reply_refusals.read_reply_refusal(store, "worker", msg.id) for seen in during)
    assert item["original_message_id"] == msg.id and item["intended_kind"] == "task-response"
    assert item["correlation"] == {"request_id": "trial"} and Path(fault).name in item["reason"]
    assert Path(item["draft_path"]) == saved and saved.read_bytes() == b"finished"


def test_unwritable_record_still_allows_notice_and_progress(task, monkeypatch, capsys):
    store, msg, draft = task
    elapsed = []

    def busy(**kwargs):
        raise PermissionError("example.json is busy")

    def unwritable(*args, **kwargs):
        raise PermissionError("cannot write record")

    monkeypatch.setattr(store, "send_operation", busy)
    monkeypatch.setattr(reply_refusals, "_atomic_write_text", unwritable)
    assert serve(store, finish, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300)) == 1
    assert "cannot write record" in capsys.readouterr().err
    notice, = store.messages_for("lead")
    saved, = draft.parent.glob("*.md")
    assert str(saved) in notice.body and store.cursor("worker") == msg.id


def test_one_shot_reports_finished_answer_not_sent(task, monkeypatch, capsys):
    store, msg, draft = task
    elapsed = []
    run_loop = loop.run_loop
    events = io.StringIO()

    def busy(**kwargs):
        raise PermissionError("example.json is busy")

    def timed(*args, **kwargs):
        return run_loop(*args, **kwargs, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))

    with monkeypatch.context() as patch:
        patch.setattr(store, "send_operation", busy)
        patch.setattr(run, "make_drive", lambda *a, **kw: finish)
        patch.setattr(loop, "run_loop", timed)
        assert cli._wrap_loop_mode(store, "worker", cli="codex", base_argv=["codex"], sender="worker",
                                   min_interval=0, render=False, one_shot_request_id="trial",
                                   lifecycle_log=WrapperLifecycleLog("worker", stream=events)) == 1
    error = capsys.readouterr().err.lower()
    assert "no turn driven" not in error and "no message on request" not in error
    assert "finished answer" in error and "could not" in error
    assert json.loads(events.getvalue().splitlines()[-1])["reason"] == "reply_unsent"
    saved = Path(reply_refusals.read_reply_refusal(store, "worker", msg.id)["draft_path"])
    assert not store.thread_seen("worker", "trial") and saved.read_bytes() == b"finished"
    notice, = store.messages_for("lead")
    assert notice.kind == "question" and str(saved) in notice.body

    def retry(record):
        draft.write_bytes(b"new answer")
        return True

    assert serve(store, retry, once=True) == 1
    original, answer = store.messages_for("lead")
    assert original.id == notice.id and answer.kind == "task-response" and answer.body == "new answer"
    assert answer.meta["status"] == "done" and answer.meta["in_reply_to"] == msg.id
    assert reply_refusals.read_reply_refusal(store, "worker", msg.id)["draft_path"] == str(saved)
    assert saved.read_bytes() == b"finished"


@pytest.mark.parametrize("once", [False, True])
def test_wait_logged_once_before_first_pause(task, monkeypatch, capsys, once):
    store, _, _ = task
    send = store.send_operation
    pauses = []

    def busy(**kwargs):
        if len(pauses) < 2:
            raise PermissionError("example.json\nis busy")
        return send(**kwargs)

    def pause(seconds):
        pauses.append(capsys.readouterr().err)

    monkeypatch.setattr(store, "send_operation", busy)
    assert serve(store, finish, once=once, sleep=pause) == 1
    first, second = pauses
    assert len(first.splitlines()) == 1
    line = first.strip()
    assert "example.json" in line and "up to five minutes" in line
    assert not second and "example.json" not in capsys.readouterr().err
    delivered(task)


@pytest.mark.parametrize("once", [False, True])
def test_stopped_wait_never_authorizes_send_on_restart(task, monkeypatch, once):
    store, msg, draft = task

    def busy(**kwargs):
        raise PermissionError("busy")

    def stop(delay):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(store, "send_operation", busy)
        with pytest.raises(KeyboardInterrupt):
            serve(store, finish, once=once, sleep=stop)
    assert draft.read_bytes() == b"finished" and not store.messages_for("lead")
    calls = []

    def new_turn(record):
        calls.append(record["id"])
        draft.write_bytes(b"new answer")
        return True

    assert serve(store, new_turn, once=once) == 1
    assert calls == [msg.id] and [m.body for m in store.messages_for("lead")] == ["new answer"]
    assert draft.with_suffix(".earlier.md").read_bytes() == b"finished"


@pytest.mark.parametrize("once", [False, True])
def test_answer_arriving_at_the_deadline_needs_no_warning(task, monkeypatch, once):
    store, msg, draft = task
    elapsed = []

    def busy(**kwargs):
        raise PermissionError("busy")

    def final_pause(delay):
        elapsed.append(300)
        store.send(sender="worker", recipient="lead", kind="task-response", body="finished",
                   meta={"request_id": "trial", "status": "done", "in_reply_to": msg.id})

    monkeypatch.setattr(store, "send_operation", busy)
    assert serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=final_pause) == 1
    delivered(task)


@pytest.mark.parametrize("bad", [b"\xff", b"x" * (reply_transport.MAX_DRAFT_BYTES + 1), b"validator"],
                         ids=["utf8", "large", "check"])
def test_bad_answer_is_refused(task, monkeypatch, bad):
    store, msg, draft = task

    def drive(record):
        draft.write_bytes(bad)
        return True

    def refuse(**kwargs):
        raise ValueError("refused by validation")

    monkeypatch.setattr(store, "send_operation", refuse)
    assert serve(store, drive) == 1
    assert draft.with_suffix(".refused.md").read_bytes() == bad and store.cursor("worker") == msg.id
    notice, = store.messages_for("lead")
    assert notice.meta["reply_refusal"] == "true"


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("error", [TimeoutError(), PermissionError("example.json is busy"), ValueError("not valid")],
                         ids=["timeout", "denied", "refused"])
@pytest.mark.parametrize("liaison", [None, "worker"])
def test_unsent_and_refused_answers_leave_the_same_traces(task, monkeypatch, once, error, liaison):
    """What the lead gets for a refused answer, an answer that could not be sent gets too."""
    store, msg, draft = task
    store.set_operator_facing(liaison)  # the worker cannot be told about itself: the lead is
    elapsed, name = [], type(error).__name__

    def fail(**kwargs):
        raise error

    monkeypatch.setattr(store, "send_operation", fail)
    serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    notice, = store.messages_for("lead")
    meta = notice.meta
    assert notice.kind == "question" and meta["needs_operator"] == meta["reply_refusal"] == "true"
    assert meta["rr_original_message_id"] == msg.id and meta["rr_correlation_request_id"] == "trial"
    assert Path(meta["rr_record_path"]).is_file() and Path(meta["rr_draft_path"]).read_bytes() == b"finished"
    record = reply_refusals.read_reply_refusal(store, "worker", msg.id)
    assert record["intended_kind"] == "task-response" and record["draft_path"] == meta["rr_draft_path"]
    assert record["reason"].startswith(name) and name in notice.body
    assert name in reply_transport.refused_reason_path(draft).read_text(encoding="utf-8")
    assert doctor._check_reply_refused(store).status == "warn"


@pytest.mark.parametrize("once", [False, True])
def test_the_reason_stays_when_the_record_and_the_notice_both_fail(task, monkeypatch, once):
    store, msg, draft = task
    elapsed = []

    def fail(**kwargs):
        raise TimeoutError()

    def broken(*args, **kwargs):
        raise PermissionError("cannot write")

    monkeypatch.setattr(store, "send_operation", fail)
    monkeypatch.setattr(store, "send", broken)
    monkeypatch.setattr(reply_refusals, "_atomic_write_text", broken)
    serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    assert "TimeoutError" in reply_transport.refused_reason_path(draft).read_text(encoding="utf-8")


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("error", [TimeoutError(), ValueError("not valid")], ids=["unsent", "refused"])
def test_the_record_names_the_file_that_holds_the_answer(task, monkeypatch, once, error):
    store, msg, draft = task
    elapsed = []

    def fail(**kwargs):
        raise error

    monkeypatch.setattr(store, "send_operation", fail)
    monkeypatch.setattr(reply_transport, "keep_earlier_draft", lambda path: None)  # the file cannot be renamed
    monkeypatch.setattr(reply_transport, "preserve_refused_draft", lambda path: None)
    serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    assert Path(reply_refusals.read_reply_refusal(store, "worker", msg.id)["draft_path"]) == draft
    assert draft.read_bytes() == b"finished"


@pytest.mark.parametrize("once", [False, True])
def test_a_lock_error_after_delivery_writes_no_superseded_note(task, monkeypatch, once):
    store, msg, draft = task
    real, sends = store.send_operation, []

    def stored_then_busy(**kwargs):
        sends.append(1)
        result = real(**kwargs)
        if len(sends) == 1:
            raise LockContention("busy", what="wrapper operation publication")
        return result

    monkeypatch.setattr(store, "send_operation", stored_then_busy)
    assert serve(store, finish, once=once) == 1
    delivered(task)
    assert not draft.exists() and not list(draft.parent.glob("*.superseded*"))


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("stale", [b"old error", b"\xff"], ids=["old-text", "unreadable-bytes"])
@pytest.mark.parametrize("error", [TimeoutError("new"), ValueError("new")], ids=["unsent", "refused"])
def test_a_held_reason_file_stops_neither_the_record_nor_the_message(task, monkeypatch, once, stale, error):
    store, msg, draft = task
    elapsed, reason = [], reply_transport.refused_reason_path(draft)
    reason.parent.mkdir(parents=True, exist_ok=True)
    reason.write_bytes(stale)

    def fail(**kwargs):
        raise error

    monkeypatch.setattr(store, "send_operation", fail)
    with held(store, reason, share=1):  # others may read it, nobody may write it
        serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    notice, = store.messages_for("lead")
    now = f"{type(error).__name__}: new"
    assert now in notice.body and "old error" not in notice.body
    assert reply_refusals.read_reply_refusal(store, "worker", msg.id)["reason"] == now
    assert reason.read_bytes() == stale


def test_the_command_is_offered_only_when_it_opens_this_attempt(task, monkeypatch):
    store, msg, draft = task
    elapsed = []

    def fail(**kwargs):
        raise TimeoutError("busy")

    monkeypatch.setattr(store, "send_operation", fail)
    for _ in range(2):  # a one-request run leaves the request open, so it can be run again
        serve(store, finish, once=True, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    first, second = store.messages_for("lead")
    assert "reply-refusal show" in first.body
    assert "reply-refusal show" not in second.body and ".earlier-2.md" in second.body


@pytest.mark.parametrize("once", [False, True])
def test_no_command_is_offered_without_a_record(task, monkeypatch, once):
    store, msg, draft = task
    elapsed = []

    def fail(**kwargs):
        raise TimeoutError("busy")

    def broken(*args, **kwargs):
        raise PermissionError("cannot write record")

    monkeypatch.setattr(store, "send_operation", fail)
    monkeypatch.setattr(reply_refusals, "_atomic_write_text", broken)
    serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    notice, = store.messages_for("lead")
    assert "reply-refusal show" not in notice.body and ".earlier.md" in notice.body


@pytest.mark.parametrize("once", [False, True])
def test_a_stored_answer_that_turns_busy_is_not_called_superseded(task, monkeypatch, once):
    store, msg, draft = task
    real, inbox, sends, looks = store.send_operation, store.messages_for, [], []

    def stored_then_busy(**kwargs):
        sends.append(1)
        result = real(**kwargs)
        if len(sends) == 1:
            raise LockContention("busy", what="wrapper operation publication")
        return result

    def busy_after_one_look(recipient, since_id=None):
        found = inbox(recipient, since_id=since_id)
        if sends and since_id == msg.id:
            looks.append(1)
        # the second read after the retry; a one-request run has one more read before it
        return found if len(looks) < 2 + once else []

    with monkeypatch.context() as patch:
        patch.setattr(store, "send_operation", stored_then_busy)
        patch.setattr(store, "messages_for", busy_after_one_look)
        assert serve(store, finish, once=once) == 1
    assert looks and not list(draft.parent.glob("*.superseded*"))
    delivered(task)


ALWAYS_TRUE = "this task has an answer. This draft was kept; it may or may not be the text sent."


def _answer(store, msg, body="finished", **meta):
    return store.send(sender="worker", recipient="lead", kind="task-response", body=body,
                      meta={"in_reply_to": msg.id, "request_id": "trial", "status": "done", **meta})


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("order", ["other-then-own", "own-then-other", "own-held"])
def test_the_note_stays_true_on_a_later_turn(task, monkeypatch, once, order):
    store, msg, draft = task
    real, look, mine, locks = store.send_operation, reply_transport.landed_reply_exists, [], []

    def stored_then_busy(**kwargs):
        if mine:
            return real(**kwargs)
        if order == "other-then-own":
            _answer(store, msg, "other")
        mine.append(real(**kwargs)[0])
        if order != "other-then-own":
            _answer(store, msg, "other")
        raise LockContention("busy", what="wrapper operation publication")

    def own_file_held(*args, **kwargs):
        if order != "own-held" or not mine:
            return look(*args, **kwargs)
        path, = store.messages_dir.glob(f"*{mine[0].id}*")
        with held(store, path):
            locks.append(1)
            return look(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(store, "send_operation", stored_then_busy)
        patch.setattr(reply_transport, "landed_reply_exists", own_file_held)
        serve(store, finish, once=once)
    store.send(sender="lead", recipient="worker", kind="task", body="more", meta={"request_id": "later"})
    loop.run_loop(store, "worker", finish, only_request_id="later" if once else None, max_polls=3, max_turns=1,
                  clock=lambda: 0, sleep=lambda _: None, interruption_redrive_seconds=0)
    notes = [p.read_text(encoding="utf-8") for p in draft.parent.glob(f"{msg.id}.superseded.md")]
    assert bool(locks) == (order == "own-held")
    assert bool(notes) == (order != "own-then-other")
    assert all(ALWAYS_TRUE in note and "unpublished" not in note for note in notes)


def order_file_held(store, patch, when):
    real = reply_transport.landed_reply_exists

    def look(*args, **kwargs):
        if not when():
            return real(*args, **kwargs)
        with held(store, store.state_dir / "message-publication-order.json"):
            return real(*args, **kwargs)

    patch.setattr(reply_transport, "landed_reply_exists", look)


@pytest.mark.parametrize("once", [False, True])
def test_a_busy_order_file_hides_no_answer_at_the_first_check(task, monkeypatch, once):
    store, msg, draft = task
    looks = []

    def answered_both_ways(record):
        _answer(store, msg, "direct")
        return finish(record)

    order_file_held(store, monkeypatch, lambda: not looks and not looks.append(1))
    serve(store, answered_both_ways, once=once)
    assert looks and [m.body for m in store.messages_for("lead")] == ["direct"]


@pytest.mark.parametrize("once", [False, True])
def test_a_busy_order_file_hides_no_answer_at_the_limit(task, monkeypatch, once):
    store, msg, draft = task
    real, elapsed, sends = store.send_operation, [], []

    def stored_then_denied(**kwargs):
        sends.append(1)
        real(**kwargs)
        raise PermissionError("busy")

    monkeypatch.setattr(store, "send_operation", stored_then_denied)
    with monkeypatch.context() as patch:
        order_file_held(store, patch, lambda: bool(sends))
        serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    delivered(task)


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("stored", [True, False], ids=["answer-there", "nothing"])
def test_one_look_decides_at_the_limit(task, monkeypatch, once, stored):
    store, msg, draft = task
    real, look, elapsed, looks = store.send_operation, reply_transport.landed_reply_exists, [], []

    def fail(**kwargs):
        if stored:
            real(**kwargs)
        raise PermissionError("busy")

    def counted(*args, **kwargs):
        looks.extend(elapsed[:1])
        return look(*args, **kwargs)

    monkeypatch.setattr(store, "send_operation", fail)
    monkeypatch.setattr(reply_transport, "landed_reply_exists", counted)
    serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    assert len(looks) == 1


@pytest.mark.parametrize("once", [False, True])
def test_the_limit_warning_claims_only_what_is_known(task, monkeypatch, once):
    store, msg, draft = task
    real, look, elapsed, mine, locks = store.send_operation, reply_transport.landed_reply_exists, [], [], []

    def stored_then_denied(**kwargs):
        mine.append(real(**kwargs)[0])
        raise PermissionError("busy")

    def answer_file_held_once(*args, **kwargs):
        if not elapsed or locks:
            return look(*args, **kwargs)
        path, = store.messages_dir.glob(f"*{mine[0].id}*")
        with held(store, path):
            locks.append(1)
            return look(*args, **kwargs)

    monkeypatch.setattr(store, "send_operation", stored_then_denied)
    monkeypatch.setattr(reply_transport, "landed_reply_exists", answer_file_held_once)
    serve(store, finish, once=once, clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300))
    answer, notice = store.messages_for("lead")
    assert locks and answer.body == "finished"
    assert (f"could not confirm delivery of its finished answer to message {msg.id} from lead within five minutes. "
            "It may already be there: look at the request before you send it again.") in notice.body
    assert notice.meta["rr_draft_path"] in notice.body and "could not send" not in notice.body


@contextmanager
def log_that_can_go(monkeypatch):
    """Yield a function that turns standard error into a real pipe whose reader is closed."""
    read, write = os.pipe()
    stream = io.TextIOWrapper(os.fdopen(write, "wb"), line_buffering=True)

    def go():
        monkeypatch.setattr(sys, "stderr", stream)
        os.close(read)

    try:
        yield go
    finally:
        with suppress(OSError):  # what never reached the reader is still buffered
            stream.close()


def run_without_a_log(store, monkeypatch, drive, *, once):
    """(exit result, wrapper exit reason) of one run; the clock is simulated."""
    elapsed = []
    waits = {"clock": lambda: sum(elapsed), "sleep": lambda _: elapsed.append(300)}
    if not once:
        return serve(store, drive, **waits), None
    run_loop, events = loop.run_loop, io.StringIO()
    with monkeypatch.context() as patch:
        patch.setattr(run, "make_drive", lambda *a, **kw: drive)
        patch.setattr(loop, "run_loop", lambda *a, **kw: run_loop(*a, **kw, **waits))
        code = cli._wrap_loop_mode(store, "worker", cli="codex", base_argv=["codex"], sender="worker",
                                   min_interval=0, render=False, one_shot_request_id="trial",
                                   lifecycle_log=WrapperLifecycleLog("worker", stream=events))
    return code, json.loads(events.getvalue().splitlines()[-1])["reason"]


def still_open(store):
    rows = threads.derive_threads(store.valid_messages(), agent="worker", cursor="", closed_rids={})
    return any(row.request_id == "trial" and row.state == "owed-inbound" for row in rows)


@pytest.mark.parametrize("record_fails", [False, True], ids=["recorded", "record-fails"])
@pytest.mark.parametrize("once", [False, True])
def test_the_lead_hears_of_a_refusal_when_the_log_is_gone(task, monkeypatch, once, record_fails):
    store, msg, draft = task
    big = b"x" * (reply_transport.MAX_DRAFT_BYTES + 1)

    def broken(*args, **kwargs):
        raise PermissionError("cannot write record")

    if record_fails:
        monkeypatch.setattr(reply_refusals, "_atomic_write_text", broken)
    with log_that_can_go(monkeypatch) as go:
        def drive(record):
            draft.write_bytes(big)
            go()
            return True

        outcome = run_without_a_log(store, monkeypatch, drive, once=once)
    assert outcome == ((0, "loop_returned") if once else (1, None))  # as with a log that is read
    notice, = store.messages_for("lead")
    assert notice.subject == "reply-refusal notice" and notice.meta["reply_refusal"] == "true"
    assert draft.with_suffix(".refused.md").read_bytes() == big and not draft.exists()
    assert still_open(store)


@pytest.mark.parametrize("once", [False, True])
def test_the_lead_hears_of_an_unsent_answer_when_the_log_goes_during_the_wait(task, monkeypatch, once):
    store, msg, draft = task
    with log_that_can_go(monkeypatch) as go:
        attempts = []

        def busy(**kwargs):
            if not attempts:
                go()
            attempts.append(1)
            raise TimeoutError("busy")

        monkeypatch.setattr(store, "send_operation", busy)
        outcome = run_without_a_log(store, monkeypatch, finish, once=once)
    assert outcome == ((1, "reply_unsent") if once else (1, None))
    notice, = store.messages_for("lead")
    saved, = draft.parent.glob("*.md")
    assert notice.meta["reply_refusal"] == "true" and str(saved) in notice.body
    assert saved.read_bytes() == b"finished"
    assert bool(store.thread_seen("worker", "trial")) is False and still_open(store)
