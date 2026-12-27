"""A busy file during a turn must not cost a finished answer."""

import sys
from contextlib import ExitStack, contextmanager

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


def serve(store, drive, *, once=False, sleep=lambda _: None, **kwargs):
    return loop.run_loop(store, "worker", drive, only_request_id="trial" if once else None,
                         max_polls=3, max_turns=1, clock=lambda: 0, sleep=sleep,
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
