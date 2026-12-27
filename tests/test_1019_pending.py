"""The wrapper reports a committed request for which no answer was stored."""

import json
import os
import time

import pytest

from agenttalk.store import Message, Store
from agenttalk.wrapper import loop


def _waiting(sender="beta", recipient="alpha", kind="message", meta=None):
    """The text of an unfinished file that holds this message."""
    return json.dumps(Message(id="20261227-020000-000000-aaaa", ts="2026-12-27T02:00:00.000000Z", sender=sender,
                              recipient=recipient, kind=kind, meta=meta or {"request_id": "rq-pending"}).to_dict())


@pytest.mark.parametrize("mode", ["fresh", "old", "removed", "other-sender", "other-request", "malformed", "oversized"])
@pytest.mark.parametrize("one_shot", [False, True])
def test_pending_answer_depends_on_turn_and_both_looks(tmp_path, mode, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-pending"})
    path = store.messages_dir / ".20261227-020000-000000-aaaa.0123456789abcdef0123456789abcdef.pending"
    payload = _waiting()
    if mode == "other-sender":
        payload = _waiting(sender="alpha")
    elif mode == "other-request":
        payload = _waiting(meta={"request_id": "rq-other"})
    elif mode == "malformed":
        payload = "{"
    elif mode == "oversized":
        payload += " " * (1024 * 1024)
    if mode == "old":
        path.write_text(payload, encoding="utf-8")
        os.utime(path, (time.time() - 60, time.time() - 60))

    def drive(_):
        if mode != "old":
            path.write_text(payload, encoding="utf-8")
        return True

    def second_look(_):
        if mode == "removed":
            path.unlink()

    options = {"only_request_id": "rq-pending"} if one_shot else {}
    loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=second_look, max_turns=1, **options)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1
    text = notices[0].body
    if mode == "fresh":
        assert "An answer was started, but it is not stored. It may still arrive; look before you ask again." in text
    else:
        assert "no answer was stored" in text and "An answer was started" not in text


@pytest.mark.parametrize("asked,recipient,kind,status,started", [
    ("question", "alpha", "note", None, True),
    ("question", "gamma", "note", None, False),
    ("question", "alpha", "question", None, False),
    ("task", "alpha", "task-response", "done", True),
    ("task", "alpha", "task-response", "accepted", False),
    ("task", "alpha", "message", None, False),
    ("review-request", "alpha", "review-result", "approved", True),
    ("review-request", "alpha", "note", None, False),
    ("question", "alpha", "rescind", None, False),  # a withdrawal is no answer
])
def test_only_a_waiting_message_that_would_answer_counts(tmp_path, asked, recipient, kind, status, started):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    store.send(sender="alpha", recipient="beta", kind=asked, body="q", meta={"request_id": "rq-pending"})
    path = store.messages_dir / ".20261227-020000-000000-aaaa.0123456789abcdef0123456789abcdef.pending"
    meta = {"request_id": "rq-pending", **({"status": status} if status else {})}

    def drive(_):
        path.write_text(_waiting(recipient=recipient, kind=kind, meta=meta), encoding="utf-8")
        return True

    loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1
    assert ("An answer was started" in notices[0].body) is started


@pytest.mark.skipif(os.name != "nt", reason="needs a Windows file that no other handle may open")
@pytest.mark.parametrize("one_shot", [False, True])
def test_an_original_request_that_cannot_be_read_still_gets_a_notice(tmp_path, one_shot):
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    sent = store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-held"})
    held = []

    def drive(_):
        path = str(store.messages_dir / f"{sent.id}.json")
        held.append(ctypes.c_void_p(kernel.CreateFileW(path, 0x80000000, 0, None, 3, 0, None)))
        assert held[0].value != ctypes.c_void_p(-1).value
        return True

    options = {"only_request_id": "rq-held"} if one_shot else {}
    try:
        loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    finally:
        for handle in held:
            kernel.CloseHandle(handle)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1 and notices[0].meta["missing_answer_checked"] == "no"
    assert notices[0].meta["missing_answer_request_id"] == "rq-held"
