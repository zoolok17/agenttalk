"""Reply diagnostics should show the accepted form for the work being answered."""

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def task(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    return store


def _opener(store, stage):
    return store.send(
        sender="lead",
        recipient="worker",
        kind="task",
        body="review",
        meta={"request_id": "tk-test", "work_item": "sample", "stage": stage},
    )


def _reply(store, opener, *metadata):
    args = [
        "--root",
        str(store.root),
        "reply",
        "--from",
        "worker",
        "--to-id",
        opener.id,
        "--kind",
        "task-response",
        "-m",
        "review complete",
    ]
    for item in metadata:
        args.extend(["--meta", item])
    return cli.main(args)


def test_design_task_unrecognized_verdict_names_accepted_verdict(task, capsys):
    opener = _opener(task, "design")
    result = _reply(task, opener, "status=done", "verdict=FIX")
    output = capsys.readouterr()
    assert result == 0
    reply = task.messages_for("lead")[-1]
    assert reply.meta["stage"] == "design"
    guidance = str(reply.meta.get("verdict_issue", "")) + " " + output.err
    assert "done" in guidance.lower()


def test_task_reply_with_review_status_shows_accepted_review_form(task, capsys):
    opener = _opener(task, "read")
    result = _reply(task, opener, "status=rejected")
    error = capsys.readouterr().err
    assert result == 2
    assert "status=done" in error and "verdict=FIX" in error
