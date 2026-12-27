"""The wrapper reports a committed request for which no answer was stored."""

import json
import os
import time

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import loop


@pytest.mark.parametrize("mode", ["fresh", "old", "removed", "other-sender", "other-request", "malformed", "oversized"])
@pytest.mark.parametrize("one_shot", [False, True])
def test_pending_answer_depends_on_turn_and_both_looks(tmp_path, mode, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-pending"})
    path = store.messages_dir / ".20261227-020000-000000-aaaa.0123456789abcdef0123456789abcdef.pending"
    payload = json.dumps({"from": "beta", "to": "alpha", "meta": {"request_id": "rq-pending"}})
    if mode == "other-sender":
        payload = json.dumps({"from": "alpha", "meta": {"request_id": "rq-pending"}})
    elif mode == "other-request":
        payload = json.dumps({"from": "beta", "meta": {"request_id": "rq-other"}})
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
