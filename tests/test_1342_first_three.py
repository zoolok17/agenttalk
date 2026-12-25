"""#1342, "Repair these first": each of the three points from the outside. Real commands and a real store."""
import pytest

from agenttalk.store import Store
from agenttalk.wrapper import obligations
from test_1310_blocked_answer import run_cli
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
