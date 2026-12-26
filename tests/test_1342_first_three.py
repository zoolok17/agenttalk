"""#1342, "Repair these first": each of the three points from the outside. Real commands and a real store."""
import os
import re

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import obligations
from test_1314_stopped_agent_visible import gate_status, output
from test_1327_cursor_blocked import REASON, FullDisk


@pytest.fixture
def at_a_plain_message(tmp_path, monkeypatch) -> tuple:
    """A checked agent whose read position cannot be saved, at a message that asks nothing."""
    monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    policy = tmp_path / "policy.json"
    policy.write_text('{"schema_version":1,"agents":{"beta":{"grade":"detection"}}}', encoding="utf-8")
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(policy))
    seat = FullDisk(tmp_path, monkeypatch)
    seat.full = False
    Store(tmp_path).advance_cursor("beta", seat.question.id)    # only the plain message is left
    message = Store(tmp_path).messages_for("beta", since_id=seat.question.id)[0]
    seat.full = True
    seat.start()
    return seat, message


def commit_gate_line(seat, capsys) -> str:
    text = output(seat, capsys, "doctor")
    return next(line for line in text.splitlines() if "wrapped_commit_gate" in line)


def test_doctor_names_the_message_an_agent_is_stopped_at(at_a_plain_message, capsys):
    seat, message = at_a_plain_message
    assert gate_status(seat, capsys)["status"] == "BLOCKED"
    line = commit_gate_line(seat, capsys)
    assert "[warn]" in line
    assert f"beta=BLOCKED stopped at message {message.id} from lead ({obligations.POSITION_UNSAVED})" in line


def test_doctor_stays_quiet_once_the_position_is_saved(at_a_plain_message, capsys):
    seat, _message = at_a_plain_message
    seat.full = False
    seat.start()
    line = commit_gate_line(seat, capsys)
    assert "[ok  ]" in line and "stopped" not in line


def test_doctor_names_a_stopped_question_once(tmp_path, monkeypatch, capsys):
    policy = tmp_path / "policy.json"
    policy.write_text('{"schema_version":1,"agents":{"beta":{"grade":"detection"}}}', encoding="utf-8")
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(policy))
    seat = FullDisk(tmp_path, monkeypatch)
    seat.start()
    line = commit_gate_line(seat, capsys)
    assert "[warn]" in line and "stopped at question q-1" in line and REASON in line
    assert "stopped at message" not in line


def failing_notice(tmp_path, *, disposed: bool) -> tuple:
    """The notice the wrapper sends about a message the agent keeps failing at, and that message."""
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    store.set_operator_facing("lead")
    message = store.send(sender="lead", recipient="beta", body="line one\nthe work to do")
    store.send(sender="lead", recipient="beta", body="the one after")
    info = {"msg_id": message.id, "agent": "beta", "from": "lead", "kind": "message", "attempts": 20,
            "failure_class": "known_global_infra", "summary": "the service did not answer"}
    assert cli._dead_letter_notifier(store, "beta")(info, disposed=disposed)
    (notice,) = [m for m in store.messages_for("lead") if m.subject == "dead-letter notice"]
    return store, message, notice.body



def test_the_failing_notice_shows_the_message_now_and_says_what_to_do(tmp_path, capsys):
    store, message, body = failing_notice(tmp_path, disposed=False)
    assert "dead-letter show" not in body
    command = re.search(r"agenttalk (recv --for beta --limit 1)", body)[1].split()
    assert cli.main(["--root", str(tmp_path), *command]) == 0
    shown = capsys.readouterr().out
    assert message.id in shown and "the work to do" in shown and "the one after" not in shown
    assert store.cursor("beta") == ""    # reading it did not mark it read
    assert "do not run the ack command" in body and "Do not send it again" in body


def test_the_failing_notice_for_a_managed_lead_gives_a_command_that_is_not_refused(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(Store, "is_managed_lead_loop", lambda store, agent: agent == "beta")
    monkeypatch.setattr(Store, "lead_loop_active_owner", lambda store, agent: {"owner_pid": 1, "lease_id": "x"})
    store, message, body = failing_notice(tmp_path, disposed=False)
    command = re.search(r"agenttalk (sync --for beta)", body)[1].split()
    assert cli.main(["--root", str(tmp_path), *command]) == 0
    assert message.id in capsys.readouterr().out
    assert store.cursor("beta") == ""


def test_the_set_aside_notice_still_points_at_the_dead_letter(tmp_path):
    _store, message, body = failing_notice(tmp_path, disposed=True)
    assert f"agenttalk dead-letter show --agent beta --id {message.id}" in body
    assert "recv --for" not in body


@pytest.mark.parametrize("ending", ["unlink", "prepare"])
def test_a_lock_with_two_names_names_the_leftover_and_says_when_to_delete_it(tmp_path, ending):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    lock = store.state_dir / "x.lock"
    lock.write_text("x", encoding="utf-8")
    leftover = lock.with_name(f".{'a' * 32}.{ending}")
    os.link(lock, leftover)

    with pytest.raises(OSError, match="hardlink count is 2") as refused, store._exclusive_lock(lock, timeout=0.1):
        pass

    assert str(leftover) in str(refused.value)
    assert "stop all agenttalk programs of this project" in str(refused.value)
    assert lock.exists() and leftover.exists()    # nothing is deleted for the person
    leftover.unlink()                             # doing what it says is enough
    lock.unlink()
    with store._exclusive_lock(lock, timeout=1.0):
        pass


def test_a_second_name_that_is_not_a_helper_copy_gets_no_advice_to_delete_it(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    lock = store.state_dir / "x.lock"
    lock.write_text("x", encoding="utf-8")
    os.link(lock, store.state_dir / "kept-by-somebody")
    (store.state_dir / f".{'b' * 32}.unlink").write_text("another file", encoding="utf-8")

    with pytest.raises(OSError, match="hardlink count is 2") as refused, store._exclusive_lock(lock, timeout=0.1):
        pass

    assert "delete" not in str(refused.value)
