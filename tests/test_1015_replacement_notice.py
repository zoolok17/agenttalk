"""Replacement reminders do not close the old request."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from agenttalk import cli, threads
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker", "reviewer"])
    store.set_role("lead", "lead")
    return store


def send(bus, rid, recipient="worker", **extra):
    return bus.send(
        sender="lead",
        recipient=recipient,
        kind="task",
        body="work",
        meta={"request_id": rid, "work_item": "sample", "stage": "build", **extra},
    )


def run(bus, *args):
    try:
        return cli.main(["--root", str(bus.root), *args])
    except SystemExit as exc:
        return exc.code


def assert_json_contract(bus, capsys, *, cancelled=False):
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old", "--json") == (3 if cancelled else 0)
    check = json.loads(capsys.readouterr().out)
    assert set(check) == {"request_id", "state", "rescind"}
    assert check["request_id"] == "tk-old"
    assert check["state"] == ("superseded" if cancelled else "current")
    if cancelled:
        assert set(check["rescind"]) == {"id", "by", "at", "reason"}
    else:
        assert check["rescind"] is None
    assert run(bus, "threads", "--for", "worker", "--all", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"agent", "threads", "counts"}
    assert set(data["counts"]) == {"reply-waiting", "owed-inbound", "open-outbound", "closed", "closed-superseded"}
    for row in data["threads"]:
        keys = {"request_id", "opener_kind", "subject", "peer", "role", "state", "age_seconds", "last_msg_id", "unread"}
        if row["state"] in ("owed-inbound", "open-outbound", "reply-waiting"):
            keys |= {"next_action", "next_owner"}
        if row["state"] == "closed-superseded":
            keys.add("rescind")
        assert set(row) == keys


def test_replacement_still_owed_and_current(bus, capsys):
    old = send(bus, "tk-old")
    send(bus, "tk-new", supersedes="tk-old")
    rows = threads.derive_threads(bus.valid_messages(), agent="worker", cursor="", closed_rids=set())
    assert next(row for row in rows if row.request_id == "tk-old").state == "owed-inbound"
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 0
    output = capsys.readouterr().out
    assert "replaced by tk-new (not cancelled; ask the requester or answer the new request)" in output
    note = next(line for line in output.splitlines() if "replaced by" in line)
    assert all(word not in note.lower() for word in ("superseded", "rescinded"))
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-new") == 0
    assert "current" in capsys.readouterr().out
    assert_json_contract(bus, capsys)
    assert (
        run(
            bus,
            "reply",
            "--from",
            "worker",
            "--to-id",
            old.id,
            "--kind",
            "task-response",
            "--meta",
            "status=done",
            "-m",
            "done",
        )
        == 0
    )
    capsys.readouterr()
    replies = [m for m in bus.messages_for("lead") if m.kind == "task-response"]
    assert len(replies) == 1 and replies[0].meta["in_reply_to"] == old.id
    assert replies[0].meta["status"] == "done"
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 0
    assert "replaced by" not in capsys.readouterr().out


def test_replacement_to_other_seat_and_hidden_row(bus, capsys):
    send(bus, "tk-old")
    send(bus, "tk-new", "reviewer", supersedes="tk-old")
    assert run(bus, "threads", "--for", "worker") == 0
    out = capsys.readouterr().out
    assert "replaced by tk-new for reviewer (not cancelled; ask the requester)" in out
    assert "answer the new request" not in out
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 0
    assert "replaced by tk-new for reviewer (not cancelled; ask the requester)" in capsys.readouterr().out
    assert_json_contract(bus, capsys)


def test_requester_sees_action_for_old_work(bus, capsys):
    send(bus, "tk-old")
    send(bus, "tk-new", "reviewer", supersedes="tk-old")
    assert run(bus, "threads", "--for", "lead") == 0
    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if "tk-old" in line)
    assert "replaced by tk-new for reviewer (not cancelled; rescind it if the old work must stop)" in line
    assert "ask the requester" not in line


def test_work_board_b2a_table_keeps_skills_row_and_reminder():
    path = Path(__file__).resolve().parents[1] / "docs/STEP-WORK-BOARD.md"
    text = path.read_text(encoding="utf-8")
    table = text.split("| Contract | Implementation / evidence |", 1)[1]
    rows, reminder = table.split("\n\n", 1)
    assert len([line for line in rows.splitlines() if line.startswith("|")]) == 8
    assert rows.splitlines()[-1].startswith("| Skills |")
    assert reminder.startswith("Replacing a dispatch does not cancel its old request.")


def test_chain_reaches_open_end_even_if_replacement_acknowledged(bus, capsys):
    send(bus, "tk-old")
    send(bus, "tk-middle", supersedes="tk-old")
    send(bus, "tk-end", supersedes="tk-middle")
    bus.close_thread("worker", "tk-end", reason="handled")
    assert run(bus, "threads", "--for", "worker") == 0
    out = capsys.readouterr().out
    old_line = next(line for line in out.splitlines() if "tk-old" in line)
    assert "replaced by tk-end " in old_line
    assert "replaced by tk-middle " not in old_line
    assert not any("[OWED-INBOUND ] tk-end" in line for line in out.splitlines())
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 0
    assert "replaced by tk-end " in capsys.readouterr().out
    assert_json_contract(bus, capsys)


@pytest.mark.parametrize("ending", ["answer", "rescind"])
def test_closed_end_has_no_note(bus, capsys, ending):
    send(bus, "tk-old")
    new = send(bus, "tk-new", supersedes="tk-old")
    if ending == "answer":
        assert (
            run(
                bus,
                "reply",
                "--from",
                "worker",
                "--to-id",
                new.id,
                "--kind",
                "task-response",
                "--meta",
                "status=done",
                "-m",
                "done",
            )
            == 0
        )
    else:
        assert run(bus, "rescind", "--from", "lead", "--to-request", "tk-new", "-m", "stop") == 0
    capsys.readouterr()
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 0
    assert "replaced by" not in capsys.readouterr().out
    assert run(bus, "threads", "--for", "worker", "--all") == 0
    assert "replaced by" not in capsys.readouterr().out
    assert_json_contract(bus, capsys)


def test_split_and_missing_ancestor_never_produce_a_note(bus, capsys, monkeypatch):
    old = send(bus, "tk-old")
    new = send(bus, "tk-new", supersedes="tk-old")
    messages = bus.valid_messages()
    split = replace(new, id=new.id + "z", meta={**new.meta, "request_id": "tk-other"})
    monkeypatch.setattr(Store, "valid_messages", lambda self: messages + [split])
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 0
    assert "replaced by" not in capsys.readouterr().out
    assert run(bus, "threads", "--for", "worker", "--all") == 0
    assert "replaced by" not in capsys.readouterr().out
    assert_json_contract(bus, capsys)
    missing = replace(old, meta={**old.meta, "supersedes": "tk-missing"})
    monkeypatch.setattr(Store, "valid_messages", lambda self: [missing, new])
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 0
    assert "replaced by" not in capsys.readouterr().out
    assert run(bus, "threads", "--for", "worker", "--all") == 0
    assert "replaced by" not in capsys.readouterr().out
    assert_json_contract(bus, capsys)


def test_cancelled_request_refuses_typed_answer_but_allows_plain_message(bus, capsys):
    old = send(bus, "tk-old")
    send(bus, "tk-new", supersedes="tk-old")
    assert run(bus, "rescind", "--from", "lead", "--to-request", "tk-old", "-m", "stop") == 0
    capsys.readouterr()
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old") == 3
    assert "replaced by" not in capsys.readouterr().out
    assert_json_contract(bus, capsys, cancelled=True)
    assert (
        run(
            bus,
            "reply",
            "--from",
            "worker",
            "--to-id",
            old.id,
            "--kind",
            "task-response",
            "--meta",
            "status=done",
            "-m",
            "done",
        )
        == 3
    )
    capsys.readouterr()
    assert not [m for m in bus.messages_for("lead") if m.kind == "task-response"]
    assert run(bus, "reply", "--from", "worker", "--to-id", old.id, "--kind", "message", "-m", "noted") == 0


def test_notice_after_success_even_quiet_and_not_after_refusal(bus, capsys):
    send(bus, "tk-old")
    args = (
        "task",
        "--from",
        "lead",
        "--to",
        "worker",
        "--force",
        "--quiet",
        "--print-id",
        "-m",
        "work",
        "--work-item",
        "sample",
        "--stage",
        "build",
        "--supersedes",
        "tk-old",
    )
    assert run(bus, *args) == 0
    out = capsys.readouterr()
    published = next(m for m in bus.valid_messages() if m.meta.get("supersedes") == "tk-old")
    assert out.out == published.meta["request_id"] + "\n"
    assert "Replacing a request does not cancel it." in out.err
    assert "rescind --to-request tk-old." in out.err
    assert "Replacing a request" not in out.out
    assert run(bus, *args) != 0
    out = capsys.readouterr()
    assert out.out == ""
    assert "Replacing a request" not in out.err


def test_notice_not_printed_when_publication_fails(bus, capsys, monkeypatch):
    send(bus, "tk-old")

    def fail(*args, **kwargs):
        raise ValueError("publication refused")

    monkeypatch.setattr(Store, "send", fail)
    result = run(
        bus,
        "task",
        "--from",
        "lead",
        "--to",
        "worker",
        "--force",
        "--quiet",
        "--print-id",
        "-m",
        "work",
        "--work-item",
        "sample",
        "--stage",
        "build",
        "--supersedes",
        "tk-old",
    )
    assert result != 0
    out = capsys.readouterr()
    assert out.out == ""
    assert "Replacing a request" not in out.err


def test_normal_send_keeps_render_and_printed_id(bus, capsys):
    send(bus, "tk-old")
    assert (
        run(
            bus,
            "task",
            "--from",
            "lead",
            "--to",
            "worker",
            "--force",
            "--print-id",
            "-m",
            "work",
            "--work-item",
            "sample",
            "--stage",
            "build",
            "--supersedes",
            "tk-old",
        )
        == 0
    )
    output = capsys.readouterr()
    published = next(m for m in bus.valid_messages() if m.meta.get("supersedes") == "tk-old")
    assert "AGENTTALK :: TASK" in output.out
    assert output.out.endswith(published.meta["request_id"] + "\n")
    assert "Replacing a request does not cancel it." in output.err


@pytest.mark.parametrize("replacement", [False, True])
def test_json_thread_shape_is_unchanged_by_reminder(bus, capsys, replacement):
    send(bus, "tk-old")
    if replacement:
        send(bus, "tk-new", "reviewer", supersedes="tk-old")
    assert run(bus, "threads", "--for", "worker", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) == {"agent", "threads", "counts"}
    assert len(data["threads"]) == 1
    assert set(data["threads"][0]) == {
        "request_id",
        "opener_kind",
        "subject",
        "peer",
        "role",
        "state",
        "age_seconds",
        "last_msg_id",
        "unread",
        "next_action",
        "next_owner",
    }
    assert run(bus, "check", "--for", "worker", "--to-request", "tk-old", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"request_id": "tk-old", "state": "current", "rescind": None}


def test_skill_twins_direct_lead_to_rescind():
    root = Path(__file__).resolve().parents[1] / "src/agenttalk/skills"
    line = "When a replacement cancels the old work, rescind the old request."
    for path in (root / "claude/agenttalk.lead.md", root / "codex/agenttalk-lead/SKILL.md"):
        assert line in path.read_text(encoding="utf-8")
