"""Shared request IDs must not redirect review handovers or scoped waits."""

import json

import pytest

from agenttalk import cli, work_board
from agenttalk.store import Store
from agenttalk.wrapper import recv_api


RID = "rq-1216"


def run(bus, *args):
    return cli.main(["--root", str(bus.root), *args])


def review_history(tmp_path, *, second_asker=False):
    bus = Store(tmp_path)
    bus.init(["alice", "bob", "carol"])
    bus.set_role("alice", "lead")
    opener = bus.send(
        sender="alice",
        recipient="carol",
        kind="review-request",
        body="review",
        meta={
            "request_id": RID,
            "work_item": "issue-1",
            "stage": "read",
            "work_cycle": "2",
            "work_round": "3",
            "work_head": "a" * 40,
        },
    )
    bus.send(sender="alice", recipient="carol", kind="question", body="question", meta={"request_id": RID})
    if second_asker:
        bus.send(sender="bob", recipient="carol", kind="question", body="other", meta={"request_id": RID})
    needs = bus.send(
        sender="carol",
        recipient="alice",
        kind="review-result",
        body="details?",
        meta={"request_id": RID, "status": "needs-info", "in_reply_to": opener.id},
    )
    details = bus.send(
        sender="alice",
        recipient="carol",
        kind="message",
        body="details",
        meta={"request_id": RID, "in_reply_to": needs.id},
    )
    bus.advance_cursor("carol", details.id)
    return bus, details


def reply_review(bus):
    assert (
        run(
            bus,
            "reply",
            "--from",
            "carol",
            "--to-request",
            RID,
            "--kind",
            "review-result",
            "--meta",
            "status=rejected",
            "--meta",
            "verdict=FIX",
            "-m",
            "fix",
            "--quiet",
        )
        == 0
    )
    return bus.valid_messages()[-1]


def assert_review_result(bus, result, details):
    assert (result.recipient, result.meta["in_reply_to"]) == ("alice", details.id)
    [item] = work_board.reduce(bus.valid_messages(), lead="alice")["items"]
    assert item["column"] == "fix_round"


def test_sync_review_hint_keeps_the_handover(tmp_path, capsys):
    bus, details = review_history(tmp_path)
    assert run(bus, "sync", "--for", "carol", "--json") == 0
    rows = json.loads(capsys.readouterr().out)["threads"]
    hint = next(row["hint"] for row in rows if row["request_id"] == RID and row["opener_kind"] == "review-request")
    assert f"--to-request {RID}" in hint
    result = reply_review(bus)
    assert_review_result(bus, result, details)


def test_typed_review_replays_handover_with_several_askers(tmp_path):
    bus, details = review_history(tmp_path, second_asker=True)
    result = reply_review(bus)
    assert_review_result(bus, result, details)


@pytest.mark.parametrize("canceller,expected", [("alice", True), ("bob", False)])
def test_scoped_wait_follows_its_own_asker(tmp_path, canceller, expected):
    bus = Store(tmp_path)
    bus.init(["alice", "bob", "carol"])
    for sender in ("alice", "bob"):
        assert (
            run(
                bus,
                "broadcast",
                "--from",
                sender,
                "--all",
                "--kind",
                "question",
                "--meta",
                f"request_id={RID}",
                "-m",
                "question",
                "--quiet",
            )
            == 0
        )
    assert run(bus, "rescind", "--from", canceller, "--to-request", RID, "-m", "cancel") == 0
    bus.advance_cursor("alice", bus.valid_messages()[-1].id)
    scope = recv_api.poll(bus, "alice", scoped_request_id=RID)["scoped"]
    assert (scope["closed"], scope["superseded"]) == (expected, expected)
