"""A busy file during a turn must not cost a finished answer."""

import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest

from agenttalk import _atomic, reply_transport, wrapper_runtime
from agenttalk.store import Store
from agenttalk.wrapper import draft_proof, loop, run, session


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
    if during == "withdrawn":
        assert not store.messages_for("lead")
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
        saved = draft
    else:
        assert turns == 1 and store.cursor("worker") == msg.id
        saved, = draft.parent.glob("*.md")
    assert saved.read_bytes() == b"finished"
    notice, = store.messages_for("lead")
    assert "finished" in notice.body and "example.json" in notice.body and "refused" not in notice.body
    assert str(saved) in notice.body and msg.id in notice.body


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
