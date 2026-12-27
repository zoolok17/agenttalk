"""A lost answer: the asker hears of it exactly once, from the first warning or from the missing-answer notice."""

import pytest

from agenttalk import reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import loop


@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("warning", ["sent", "failed"])
@pytest.mark.parametrize("liaison", [None, "worker", "third", "asker"])
@pytest.mark.parametrize("asker", ["lead", "peer"])
@pytest.mark.parametrize("lost", ["unsent", "refused"])
def test_the_asker_is_told_exactly_once(tmp_path, monkeypatch, lost, asker, liaison, warning, one_shot):
    store = Store(tmp_path)
    store.init(["lead", "worker", "peer", "third"])
    store.set_role("lead", "lead")
    liaison = asker if liaison == "asker" else liaison
    store.set_operator_facing(liaison)
    asked = store.send(sender=asker, recipient="worker", kind="question", body="q", meta={"request_id": "trial"})
    draft = reply_transport.reply_draft_path(store, "worker", asked.id)
    real_send, elapsed = store.send, []

    def send(**kwargs):
        meta = kwargs.get("meta") or {}
        first = meta.get("reply_refusal") or (kwargs["kind"] == "note" and not meta)
        if warning == "failed" and first:
            raise PermissionError("injected: the warning is not sent")
        return real_send(**kwargs)

    def busy(**kwargs):
        raise PermissionError("example.json is busy")

    def drive(_):
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_bytes(b"x" * (reply_transport.MAX_DRAFT_BYTES + 1) if lost == "refused" else b"finished")
        return True

    monkeypatch.setattr(store, "send", send)
    if lost == "unsent":
        monkeypatch.setattr(store, "send_operation", busy)
    loop.run_loop(store, "worker", drive, only_request_id="trial" if one_shot else None, max_polls=3, max_turns=1,
                  clock=lambda: sum(elapsed), sleep=lambda _: elapsed.append(300), interruption_redrive_seconds=0)

    # who the first warning is for: the liaison, else the lead; never the worker itself
    if lost == "unsent":
        warned = liaison if liaison not in (None, "worker") else "lead"
    else:
        warned = (liaison or "lead") if liaison != "worker" else None
    delivered = warned if warning == "sent" else None
    got = {name: ["missing" if "missing_answer_request_id" in (m.meta or {}) else "warning"
                  for m in store.messages_for(name)] for name in ("lead", "peer", "third")}
    expected = {name: ["warning"] if name == delivered else [] for name in got}
    if delivered != asker:
        expected[asker].append("missing")
    assert got == expected
