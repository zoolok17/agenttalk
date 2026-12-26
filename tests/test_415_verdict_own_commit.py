"""#415: on the work board every review verdict stands under the commit its own reviewer named.

A verdict that names no commit stands under "no commit named" (the board's ``None`` key, ``null`` in the
``/api/work-board`` data), also when another reviewer of the same request named one. The request's candidate commit
still comes from the finished answers, and an open HOLD still blocks exactly as before.
"""

import json

from test_work_board_reducer import BUILDER, HEAD, HEAD2, LEAD, POLICY, REVIEWER, REVIEWER2, Bus, card

NO_COMMIT_NAMED = None
BLOCKED_0 = ("independent_review", "independent review")  # measured on d4eec444, before #415


def _built(bus):
    bus.reply(bus.task("tk-build", BUILDER, "build", **POLICY), verdict="done")


def _answer(bus, opener, head, status, verdict, after=None, raw=False):
    meta = {
        "request_id": opener.meta["request_id"],
        "in_reply_to": (after or opener).id,
        "status": status,
        "verdict": verdict,
    }
    if head is not None:
        meta["work_head"] = head
    return bus.add(opener.recipient, LEAD, "review-result", meta, raw=raw)


def _filed(item):
    return {
        head: [(v["reviewer"], v["verdict"], v["reply"]) for v in entries] for head, entries in item["verdicts"].items()
    }


def test_a_hold_naming_no_commit_stands_under_no_commit_named_next_to_a_go_on_a_commit():
    # claude-rev's case: one request to two reviewers, naming no commit; rev1 HOLDs without one, rev2 GOes on HEAD2
    bus = Bus()
    _built(bus)
    first, second = (bus.task("tk-read", who, "read", kind="review-request") for who in (REVIEWER, REVIEWER2))
    hold = _answer(bus, first, None, "needs-info", "HOLD")
    go = _answer(bus, second, HEAD2, "approved", "GO")
    item = card(bus)
    assert _filed(item) == {
        HEAD2: [(REVIEWER2, "GO", go.id)],
        NO_COMMIT_NAMED: [(REVIEWER, "HOLD", hold.id)],
    }
    assert json.loads(json.dumps(item))["verdicts"].keys() == {HEAD2, "null"}  # the /api/work-board form
    # unchanged: the candidate comes from the finished answer, and the open HOLD blocks as before
    assert item["candidate"] == HEAD2
    assert (item["workflow_column"], item["reason"], item["evidence"]) == (*BLOCKED_0, [first.id])
    assert [(o["recipient"], o["state"], o["verdict"]) for o in item["obligations"][-2:]] == [
        (REVIEWER, "outstanding", None),
        (REVIEWER2, "done", "GO"),
    ]


def test_a_hold_naming_no_commit_stays_apart_from_the_commit_its_reviewer_names_later():
    bus = Bus()
    _built(bus)
    read = bus.task("tk-read", REVIEWER, "read", kind="review-request")
    hold = _answer(bus, read, None, "needs-info", "HOLD")
    go = _answer(bus, read, HEAD, "approved", "GO", after=hold)
    item = card(bus)
    assert _filed(item) == {HEAD: [(REVIEWER, "GO", go.id)], NO_COMMIT_NAMED: [(REVIEWER, "HOLD", hold.id)]}
    assert item["candidate"] == HEAD


def test_a_hold_naming_no_commit_on_a_request_that_named_one_stays_under_the_request_commit():
    # Every agenttalk version with a work board (0.94.0 on; work tags came in 0.93.0) copies the request's commit
    # onto each reply. A HOLD file without it (raw here: written by hand or by another program) is read like that
    # same reply and stands under the request's commit, as before #415, and as a GO answered the same way does.
    bus = Bus()
    _built(bus)
    first, second = (
        bus.task("tk-read", who, "read", kind="review-request", work_head=HEAD) for who in (REVIEWER, REVIEWER2)
    )
    hold = _answer(bus, first, None, "needs-info", "HOLD", raw=True)
    go = _answer(bus, second, None, "approved", "GO", raw=True)
    item = card(bus)
    assert _filed(item) == {HEAD: [(REVIEWER, "HOLD", hold.id), (REVIEWER2, "GO", go.id)]}
    assert item["candidate"] == HEAD and item["workflow_column"] != "ready"
