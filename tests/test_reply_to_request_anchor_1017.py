"""#1017: `reply --to-request <task id> --kind task-response` after a follow-up on the task thread.

`--to-request` anchors to the newest message in the replier's inbox that carries the request id. When the lead sent
that message, the reply still goes to the lead and is accepted (the issue's own shape, kept here as documentation).
When another seat sent it, the reply is addressed to that seat and refused: that is the reproduction."""

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker", "reviewer"])
    store.set_role("lead", "lead")
    return store


def command(bus, *args):
    try:
        return cli.main(["--root", str(bus.root), *args])
    except SystemExit as exc:
        return exc.code


def _task(bus):
    return bus.send(
        sender="lead",
        recipient="worker",
        kind="task",
        body="work",
        meta={"work_item": "widget", "stage": "build", "request_id": "tk-original"},
    )


def _note_from_another_seat(bus):
    return command(
        bus,
        "send",
        "--from",
        "reviewer",
        "--to",
        "worker",
        "--meta",
        "request_id=tk-original",
        "-m",
        "a note on your task",
    )


def _finish(bus, *anchor):
    return command(
        bus,
        "reply",
        "--from",
        "worker",
        *anchor,
        "--kind",
        "task-response",
        "--meta",
        "status=done",
        "--meta",
        "verdict=done",
        "-m",
        "finished",
    )


@pytest.mark.parametrize(
    "follow_up",
    [
        ("send", "--from", "lead", "--to", "worker", "--meta", "request_id=tk-original", "-m", "one more thing"),
        (
            "send",
            "--from",
            "lead",
            "--to",
            "worker",
            "--kind",
            "question",
            "--meta",
            "request_id=tk-original",
            "-m",
            "which file?",
        ),
    ],
)
def test_the_lead_s_follow_up_does_not_stop_the_task_response(bus, follow_up, capsys) -> None:
    """Documentation: the issue's shape passes on master, because the follow-up's sender is the task's sender."""
    _task(bus)
    assert command(bus, *follow_up) == 0
    assert _finish(bus, "--to-request", "tk-original") == 0, capsys.readouterr().err
    answer = bus.messages_for("lead")[-1]
    assert answer.kind == "task-response" and answer.meta["request_id"] == "tk-original"


def test_another_seat_s_follow_up_does_not_stop_the_task_response(bus, capsys) -> None:
    """The reproduction (fails on master 9799bb74). Cause: `cli._resolve_reply_anchor` returns the newest message
    with the request id (`matches[-1]`), here the reviewer's note; `cmd_reply` addresses the reply to that note's
    sender; `work_tags.reply_opener` then finds the task's sender (lead) is not the reply's recipient (reviewer) and
    refuses with "work reply participant, kind or correlation contradicts opener"."""
    task = _task(bus)
    assert _note_from_another_seat(bus) == 0
    capsys.readouterr()
    code = _finish(bus, "--to-request", "tk-original")
    assert code == 0, capsys.readouterr().err
    answer = bus.messages_for("lead")[-1]
    assert answer.kind == "task-response" and answer.meta["in_reply_to"] == task.id


def test_another_seat_s_follow_up_with_to_id_on_the_task_is_accepted(bus, capsys) -> None:
    """Documentation: the issue's workaround, anchoring to the task message itself, passes on master."""
    task = _task(bus)
    assert _note_from_another_seat(bus) == 0
    assert _finish(bus, "--to-id", task.id) == 0, capsys.readouterr().err
    assert bus.messages_for("lead")[-1].meta["in_reply_to"] == task.id
