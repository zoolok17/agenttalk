"""#1044: the dashboard keeps a task broadcast's progress after one member's answer has been read.

The /api/state payload (``web.build_state``, in-process) collapses the views of one request into one row. For a
broadcast it must keep the sender's combined row, with its audience, responded and pending members, and list it in
``broadcasts``. A question broadcast already does (the control); a task broadcast, which since #1037 also gives each
member its own row, must too.
"""

import pytest

from agenttalk import cli, web
from agenttalk.store import Store

RID = "bc-1044"


def run(root, *args):
    try:
        return cli.main(["--root", str(root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


@pytest.mark.parametrize("kind", ["question", "task"])
def test_api_state_keeps_the_broadcast_row_after_one_answer_is_read(tmp_path, capsys, kind):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", kind, "--meta", f"request_id={RID}",
               "-m", "work", "--quiet") == 0
    answer = store.send(sender="alpha", recipient="lead", kind="task-response" if kind == "task" else "message",
                        body="done", meta={"request_id": RID, **({"status": "done"} if kind == "task" else {})})
    store.advance_cursor("lead", answer.id)  # the sender has read alpha's answer; beta still owes

    (root,) = web.build_state([web.RootDescriptor(store=store, label="root")])["roots"]
    progress = [(b["request_id"], b["opener_kind"], b["requester"], b["audience"], b["responded"], b["pending"])
                for b in root["broadcasts"]]
    assert progress == [(RID, kind, "lead", ["alpha", "beta"], ["alpha"], ["beta"])], root["broadcasts"]
    (row,) = [r for r in root["threads"] if r["request_id"] == RID]
    assert row.get("is_broadcast") is True, row
    if kind == "question":
        assert (row["state"], row["next_owner"]) == ("owed-inbound", "beta")


def test_one_seat_task_broadcast_keeps_aggregate_row(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "alpha"])
    store.set_role("lead", "lead")
    store.write_health("alpha", {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "task", "--meta", f"request_id={RID}",
               "-m", "work", "--quiet") == 0
    (root,) = web.build_state([web.RootDescriptor(store=store, label="root")])["roots"]
    (row,) = [r for r in root["threads"] if r["request_id"] == RID]
    assert (row["state"], row["next_owner"], row["is_broadcast"]) == ("open-outbound", ["alpha"], True)
    (broadcast,) = root["broadcasts"]
    assert (broadcast["audience"], broadcast["responded"], broadcast["pending"]) == (["alpha"], [], ["alpha"])


def test_plain_task_keeps_the_ball_holder_view(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "alpha"])
    store.send(sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID})
    (root,) = web.build_state([web.RootDescriptor(store=store, label="root")])["roots"]
    (row,) = [r for r in root["threads"] if r["request_id"] == RID]
    assert (row["state"], row["next_owner"]) == ("owed-inbound", "alpha")
    assert not row.get("is_broadcast") and root["broadcasts"] == []
