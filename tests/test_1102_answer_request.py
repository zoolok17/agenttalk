"""#1102: one rule says which request an answer belongs to, and the board, the re-ask guard and reply acceptance use it.

The rule (``work_tags.answer_request``): the answer's own request id, else the request id of the message it replies to.
One step only: a message without a request id, between the answer and the task, leaves the answer unresolved.
"""

from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

from agenttalk import store as store_mod
from agenttalk import tagged_reask, work_board, work_tags
from test_1069_tagged_reask import _team

ABSENT = object()


def _message(mid, kind, sender="lead", recipient="alpha", **meta):
    return SimpleNamespace(
        id=mid, ts="2026-12-15T00:00:00Z", kind=kind, sender=sender, recipient=recipient, subject="", body="", meta=meta
    )


def _history(answer_kind, tagged):
    """Two requests, and messages that an answer can reply to: with a request id, without one, and one step away."""
    opener = work_tags.REPLIES[answer_kind]
    tags = {name: {"work_item": f"item-{name}", "stage": "read"} if tagged else {} for name in "ab"}
    return [
        _message("a", opener, request_id="tk-a", **tags["a"]),
        _message("b", opener, request_id="tk-b", **tags["b"]),
        _message("note-a", "note", request_id="tk-a", in_reply_to="a"),
        _message("note-plain", "note", in_reply_to="a"),
        _message("answer-anchored", answer_kind, "alpha", "lead", in_reply_to="a"),
    ]


def _answer(kind, own=ABSENT, anchor=ABSENT):
    meta = {"status": "approved" if kind == "review-result" else "done", "verdict": "GO"}
    meta.update({key: value for key, value in (("request_id", own), ("in_reply_to", anchor)) if value is not ABSENT})
    return _message("answer", kind, "alpha", "lead", **meta)


def _accept(history, answer):
    """Reply acceptance; the tags an accepted work reply inherits show which request it was matched to."""
    store = SimpleNamespace(valid_messages=lambda: history, sole_lead=lambda: "lead", operator_facing=lambda: "lead")
    return work_tags.normalize(store, answer.sender, answer.recipient, answer.kind, dict(answer.meta))


def _guard(history, answer):
    return [rid for rid, group in tagged_reask.grouped_history([*history, answer]).items() if answer in group]


def _board(history, answer):
    """The request the board counts the answer for, and the requests it reports a problem with the answer to."""
    openers = {m.meta["request_id"]: [m] for m in history if m.kind in work_tags.OPENERS}
    responses, flags, _, _ = work_board._audit([*history, answer], openers)
    return (
        [rid for rid, group in responses.items() if answer in group],
        [rid for rid, issues in flags.items() if any(answer.id in ids for _, ids in issues)],
    )


@pytest.mark.parametrize("tagged", [False, True], ids=["untagged", "tagged"])
@pytest.mark.parametrize("kind", sorted(work_tags.REPLIES))
def test_the_board_the_guard_and_reply_acceptance_name_the_same_request(kind, tagged):
    owns = (ABSENT, None, "", "tk-a", "tk-b", "tk-unknown")
    anchors = (ABSENT, None, "", "a", "b", "note-a", "note-plain", "answer-anchored", "gone", "answer")
    history = _history(kind, tagged)
    anchored_to = {"a": "tk-a", "b": "tk-b", "note-a": "tk-a"}
    seen = {"counted": 0, "reported": 0, "unresolved": 0, "accepted": 0}
    for own, anchor in itertools.product(owns, anchors):
        answer = _answer(kind, own, anchor)
        expected = own if own not in (ABSENT, None, "") else anchored_to.get(anchor)
        case = (own, anchor, expected)
        assert _guard(history, answer) == ([expected] if expected else []), case
        counted, reported = _board(history, answer)
        if expected not in ("tk-a", "tk-b"):  # no live task has this id
            assert not counted, case
            seen["unresolved"] += 1
        elif counted:
            assert counted == [expected] and not reported, case
            seen["counted"] += 1
        else:  # the board sets an answer aside when its correlation is broken, and says so on the same request
            assert expected in reported, case
            seen["reported"] += 1
        try:
            result = _accept(history, answer)
        except ValueError:
            assert not (tagged and counted), case
            continue
        if tagged and expected in ("tk-a", "tk-b"):
            assert result["work_item"] == expected.replace("tk", "item"), case
            seen["accepted"] += 1
        else:
            assert "work_item" not in result, case
    assert seen["counted"] and seen["reported"] and seen["unresolved"] and bool(seen["accepted"]) == tagged, seen


@pytest.mark.parametrize("caller", ["guard", "board", "acceptance", "publication"])
def test_every_caller_uses_the_one_rule(tmp_path, monkeypatch, caller):
    """The rule is replaced by one that always says tk-b; whoever keeps a private copy would still say tk-a."""
    history = _history("review-result", tagged=caller == "acceptance")
    # acceptance refuses an anchor that disagrees with the request, so its answer names neither
    answer = _answer("review-result", anchor=ABSENT if caller == "acceptance" else "a")
    if caller == "publication":
        store = _team(tmp_path)
        for rid in ("tk-a", "tk-b"):
            store.send(sender="lead", recipient="alpha", kind="review-request", body="read", meta={"request_id": rid})
        store.send(sender="lead", recipient="alpha", kind="rescind", body="stop", meta={"request_id": "tk-b"})
        opener = store.valid_messages()[0]
        monkeypatch.setattr(work_tags, "normalize", lambda _store, _sender, _recipient, _kind, meta, **_: meta)
    monkeypatch.setattr(work_tags, "answer_request", lambda meta, anchor: "tk-b")
    if caller == "guard":
        assert _guard(history, answer) == ["tk-b"]
    elif caller == "board":
        assert _board(history, answer) == (["tk-b"], [])
    elif caller == "acceptance":
        assert _accept(history, answer)["work_item"] == "item-b"
        assert work_tags.reply_request(answer.meta, None) == "tk-b"
    else:
        with pytest.raises(store_mod.RescindedResponseRefused, match="tk-b"):
            store.send(
                sender="alpha", recipient="lead", kind="review-result", body="read",
                meta={"in_reply_to": opener.id, "status": "rejected"},
            )  # fmt: skip


@pytest.mark.parametrize("named", [False, True], ids=["anchor-only", "own-id"])
def test_the_board_still_counts_a_rescind_that_names_its_request_only_by_anchor(named):
    """The guard groups answers only; the board also follows a rescind's anchor. Both stay as they were."""
    history = _history("task-response", tagged=True)
    rescind = _message("stop", "rescind", in_reply_to="a", **({"request_id": "tk-a"} if named else {}))
    assert _board(history, rescind) == (["tk-a"], [])
    assert _guard(history, rescind) == (["tk-a"] if named else [])
