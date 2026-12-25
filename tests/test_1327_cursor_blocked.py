"""#1327: the answer is out, but the read position could not be saved. The next start tries once more, and until it
works a person is told. Real wrapper loop and real commands; only the model and the full disk are stand-ins."""
import errno
import json
import os
from pathlib import Path

import pytest

from agenttalk import web
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations
from test_1310_blocked_answer import Seat, run_cli
from test_1314_stopped_agent_visible import cards, gate_status, output

REASON = "could not save its reading position"


class FullDisk(Seat):
    """A checked seat whose read position cannot be saved while ``full``."""

    def __init__(self, root, monkeypatch) -> None:
        super().__init__(root, monkeypatch)
        self.full, self.tries, self.asked, self.handled = True, 0, 0, []
        real = Store.set_cursor

        def set_cursor(store, agent, *args, **kwargs):
            if agent == "beta":
                self.tries += 1
                if self.full:
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real(store, agent, *args, **kwargs)

        monkeypatch.setattr(Store, "set_cursor", set_cursor)

    def start(self, agent: str = "beta") -> int:
        """One start of the wrapper; returns how often it tried to save beta's position."""

        def drive(record):
            owed = record.get("owed_action")
            if owed is None:
                self.later += 1
                self.handled.append((agent, record["body"]))
                return loop.DriveOutcome(ok=True)
            self.asked += 1
            with open(owed["draft_path"], "wb") as draft:
                draft.write(b"the report\n")
            assert run_cli(self.root, list(owed["argv"][3:])) == 0
            return loop.DriveOutcome(ok=True, bus_action_attempted=True)

        before, self.starts = self.tries, self.starts + 1
        fence = f"w{self.starts}"
        self.store.write_waiting(agent, {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence,
                                          "pid": os.getpid()})
        policy = obligations.PolicySnapshot.from_mapping(
            {"schema_version": 1, "agents": {agent: {"grade": obligations.DETECTION_GRADE}}}, agent)
        gate = obligations.DetectionCommitGate(self.store, agent, policy, fence=fence)
        loop.run_loop(self.store, agent, drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _d: None,
                      max_polls=20)
        return self.tries - before


@pytest.fixture
def seat(tmp_path, monkeypatch) -> FullDisk:
    policy = tmp_path / "policy.json"
    policy.write_text('{"schema_version":1,"agents":{"beta":{"grade":"detection"}}}', encoding="utf-8")
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(policy))
    seat = FullDisk(tmp_path, monkeypatch)
    assert seat.start() == obligations.MAX_FINALIZATION_MISSES
    assert seat.admission()["cursor_projection_blocked"] is True
    return seat


def assert_went_on(seat) -> None:
    assert (seat.later, seat.asked, len(seat.answers())) == (1, 1, 1)
    assert "cursor_projection_blocked" not in seat.admission()
    assert cards(seat) == []


def test_the_next_start_saves_the_position_and_goes_on(seat):
    seat.full = False

    seat.start()

    assert_went_on(seat)
    assert seat.store.cursor("beta") > seat.question.id


def test_a_disk_that_is_still_full_leaves_it_blocked_after_one_try(seat):
    for _ in range(2):
        assert seat.start() == 1
        assert seat.admission()["cursor_projection_blocked"] is True

    assert (seat.later, seat.asked, len(seat.answers())) == (0, 1, 1)
    assert len(cards(seat)) == 1
    seat.full = False
    seat.start()
    assert_went_on(seat)


def test_a_position_that_can_be_rewritten_but_not_moved_on_gets_one_try(seat):
    real, moves = Store.set_cursor, []

    def set_cursor(store, agent, value):
        if agent == "beta" and value != store.cursor(agent):
            moves.append(value)
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(store, agent, value)

    seat.full = False
    seat.patch.setattr(Store, "set_cursor", set_cursor)

    seat.start()

    assert moves == [seat.question.id]
    assert seat.admission()["cursor_projection_blocked"] is True


def test_a_position_already_past_the_question_lifts_the_mark_without_a_try(seat):
    seat.full = False
    Store(seat.root).advance_cursor("beta", seat.question.id)
    real, written = Store.set_cursor, []

    def set_cursor(store, agent, value):
        written.append(value)
        return real(store, agent, value)

    seat.patch.setattr(Store, "set_cursor", set_cursor)

    seat.start()

    assert_went_on(seat)
    assert seat.question.id not in written[1:]    # first the position as it stands, then on from there


def test_while_it_is_blocked_a_person_is_told_what_to_do(seat, capsys):
    assert REASON in cards(seat)[0]["why_it_matters"]
    text = " ".join(output(seat, capsys, "attention").split())
    assert "beta is stopped at question q-1 from alpha" in text
    assert "free the disk or close the program that holds the file, then start the agent again" in text
    assert "withdraws" not in text    # withdrawing would not help here
    (row,) = gate_status(seat, capsys)["stuck_questions"]
    assert row["request_id"] == "q-1" and REASON in row["reason"]
    assert REASON in " ".join(output(seat, capsys, "commit-gate", "--for", "beta", "status").split())
    assert REASON in " ".join(output(seat, capsys, "doctor").split())
    wire = web.build_attention(web.RootDescriptor(seat.store, "team"))["items"]
    card = next(item for item in wire if item["source_label"] == "STOPPED")
    assert card["agent"] == "beta" and REASON in card["detail"]
    assert "beta is stopped at question q-1" in " ".join(output(seat, capsys, "overview").split())


def test_a_restart_that_cannot_write_its_own_record_does_not_stop_the_program(seat, monkeypatch):
    seat.full = False
    with monkeypatch.context() as patched:
        def refuse(gate, ledger):
            raise OSError(errno.ENOSPC, "No space left on device")

        patched.setattr(obligations.DetectionCommitGate, "_write", refuse)
        seat.start()
    assert seat.admission()["cursor_projection_blocked"] is True
    assert (seat.later, len(cards(seat))) == (0, 1)

    seat.start()

    assert_went_on(seat)


def test_a_plain_message_whose_position_was_given_up_is_also_tried_again(tmp_path, monkeypatch):
    monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    seat = FullDisk(tmp_path, monkeypatch)
    seat.full = False
    Store(tmp_path).advance_cursor("beta", seat.question.id)    # only the plain message is left
    seat.full, before = True, seat.tries
    seat.start()
    assert seat.tries - before == obligations.MAX_FINALIZATION_MISSES

    seat.full = False
    Store(tmp_path).send(sender="lead", recipient="beta", kind="message", body="the next one")
    seat.start()

    assert seat.later == 2    # the first one is not handled again


def hold(seat) -> dict | None:
    path = seat.store.state_dir / "owed-action" / "proof-health.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def put_hold(seat, content: str) -> None:
    (seat.store.state_dir / "owed-action" / "proof-health.json").write_text(content, encoding="utf-8")


def full_disk_that_refuses_the_record_too(tmp_path, monkeypatch) -> FullDisk:
    """The position cannot be saved, and neither can the note of that failure: only the hold is left."""
    policy = tmp_path / "policy.json"
    policy.write_text('{"schema_version":1,"agents":{"beta":{"grade":"detection"},"gamma":{"grade":"detection"}}}',
                      encoding="utf-8")
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(policy))
    real_init = Store.init
    monkeypatch.setattr(Store, "init", lambda store, agents: real_init(store, [*agents, "gamma"]))
    seat = FullDisk(tmp_path, monkeypatch)
    real = obligations.DetectionCommitGate._write

    def write(gate, ledger):
        if seat.tries:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(gate, ledger)

    with monkeypatch.context() as patched:
        patched.setattr(obligations.DetectionCommitGate, "_write", write)
        assert seat.start() == 1
    assert hold(seat)["reason"] == obligations.CURSOR_ACCOUNTING_UNAVAILABLE
    assert "cursor_projection_blocked" not in seat.admission()
    return seat


@pytest.fixture
def held(tmp_path, monkeypatch) -> FullDisk:
    return full_disk_that_refuses_the_record_too(tmp_path, monkeypatch)


@pytest.mark.parametrize("unowned", [False, True], ids=["new", "written by 0.108.0"])
def test_a_hold_with_no_mark_is_lifted_at_the_next_start(held, unowned):
    if unowned:
        put_hold(held, json.dumps({key: value for key, value in hold(held).items() if key != "agent"}))
    held.full = False

    held.start()

    assert_went_on(held)
    assert hold(held) is None


def test_the_hold_of_a_marked_question_written_by_0_108_0_is_lifted(seat):
    put_hold(seat, json.dumps({key: value for key, value in hold(seat).items() if key != "agent"}))
    seat.full = False

    seat.start()

    assert_went_on(seat)
    assert hold(seat) is None


def test_while_the_disk_is_full_the_hold_stays_and_a_person_is_told(held, capsys):
    for _ in range(2):
        assert held.start() == 1
        assert hold(held)["reason"] == obligations.CURSOR_ACCOUNTING_UNAVAILABLE
    assert (held.later, held.asked, len(held.answers())) == (0, 1, 1)
    (card,) = cards(held)
    assert REASON in card["why_it_matters"] and "withdraws" not in card["recommendation"]
    (row,) = gate_status(held, capsys)["stuck_questions"]
    assert REASON in row["reason"]
    status = " ".join(output(held, capsys, "commit-gate", "--for", "beta", "status").split())
    assert f"reason: {obligations.POSITION_UNSAVED}" in status
    assert REASON in " ".join(output(held, capsys, "doctor").split())


@pytest.mark.parametrize("starts", [["gamma"], ["beta", "gamma"]], ids=["only gamma", "beta first"])
def test_another_agent_is_not_stopped_by_it(held, capsys, starts):
    held.store.send(sender="lead", recipient="gamma", kind="message", body="for gamma")

    for agent in starts:
        held.start(agent)

    assert held.handled == [("gamma", "for gamma")]
    assert hold(held)["agent"] == "beta"
    assert "BLOCKED" not in output(held, capsys, "commit-gate", "--for", "gamma", "status")


def test_another_agent_lifts_a_hold_that_names_nobody(held):
    held.store.send(sender="lead", recipient="gamma", kind="message", body="for gamma")
    put_hold(held, json.dumps({key: value for key, value in hold(held).items() if key != "agent"}))
    held.full = False

    held.start("gamma")

    assert held.handled == [("gamma", "for gamma")]
    assert hold(held) is None


@pytest.mark.parametrize("content", [
    '{"state": "blocked", "disposition_block": true, "reason": "another reason"}', "not json", "[]",
], ids=["another reason", "unreadable", "not a record"])
def test_the_repair_leaves_every_other_hold_alone(seat, content):
    put_hold(seat, content)
    seat.full = False
    gate = obligations.DetectionCommitGate(seat.store, "beta", None, fence="x")

    gate._lift_position_block(gate._load(), {"id": seat.question.id})

    path = seat.store.state_dir / "owed-action" / "proof-health.json"
    assert path.read_text(encoding="utf-8") == content


def test_an_agent_stays_stopped_by_another_reasons_hold(seat):
    put_hold(seat, '{"state": "blocked", "disposition_block": true, "reason": "another reason"}')
    seat.full = False

    seat.start()

    assert seat.later == 0
    assert hold(seat)["reason"] == "another reason"


def test_a_position_fault_does_not_overwrite_another_reasons_hold(seat):
    content = '{"state": "blocked", "disposition_block": true, "reason": "another reason"}'
    put_hold(seat, content)
    gate = obligations.DetectionCommitGate(seat.store, "beta", None, fence="x")

    gate._record_disposition_block(reason=obligations.CURSOR_PROJECTION_EXHAUSTED)

    assert hold(seat) == json.loads(content)


def test_an_unreadable_position_is_not_overwritten_to_try_it(held, monkeypatch):
    cursor = held.store.state_dir / "beta.cursor"
    held.full = False
    Store(held.root).set_cursor("beta", "20000101-000000-000000-aaaa")    # something that could be lost
    before, real = cursor.read_bytes(), Path.read_text

    def read_text(path, *args, **kwargs):
        if path == cursor:
            raise PermissionError(13, "denied", str(path))
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", read_text)
        held.start()

    assert cursor.read_bytes() == before
    assert hold(held)["reason"] == obligations.CURSOR_ACCOUNTING_UNAVAILABLE
