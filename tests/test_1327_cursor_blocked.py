"""#1327: the answer is out, but the read position could not be saved. The next start tries once more, and until it
works a person is told. Real wrapper loop and real commands; only the model and the full disk are stand-ins."""
import errno
import json
import os
import threading
from pathlib import Path

import pytest

from agenttalk import web
from agenttalk.store import CursorUnreadable, LockContention, Store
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
        with pytest.raises(CursorUnreadable):    # #1237: stops reported, never "nothing read"
            held.start()

    assert cursor.read_bytes() == before
    assert hold(held)["reason"] == obligations.CURSOR_ACCOUNTING_UNAVAILABLE


FOREIGN = "another reason"


class Writer:
    """Another agent's wrapper writing its stop, from its own thread, at a chosen moment."""

    def __init__(self, seat, reason: str = FOREIGN) -> None:
        gate = obligations.DetectionCommitGate(Store(seat.root), "gamma", None, fence="other")
        self.thread = threading.Thread(target=lambda: gate._record_disposition_block(reason=reason))

    def arrive(self) -> None:
        if self.thread.ident is None:
            self.thread.start()
            self.thread.join(1.0)    # it waits where the file is locked; that is the point

    def done(self) -> None:
        self.thread.join(30)
        assert not self.thread.is_alive()


def lift(seat) -> None:
    gate = obligations.DetectionCommitGate(seat.store, "beta", None, fence="x")
    gate._lift_position_block(gate._load(), {"id": seat.question.id})


@pytest.mark.parametrize("moment", ["before", "during the save", "between the save and the delete"])
def test_another_stop_arriving_around_the_lift_is_kept(held, moment):
    held.full = False
    writer = Writer(held)
    real_save, real_unlink = Store.set_cursor, Path.unlink

    def save(store, agent, value):
        if moment == "during the save":
            writer.arrive()
        return real_save(store, agent, value)

    def unlink(path, *args, **kwargs):
        if moment == "between the save and the delete" and path.name == "proof-health.json":
            writer.arrive()
        return real_unlink(path, *args, **kwargs)

    if moment == "before":
        writer.arrive()
    held.patch.setattr(Store, "set_cursor", save)
    held.patch.setattr(Path, "unlink", unlink)

    lift(held)
    writer.done()

    assert hold(held)["reason"] == FOREIGN


@pytest.mark.parametrize("moment", ["before", "between the look and the write", "during the write"])
def test_another_stop_arriving_around_the_writing_of_a_position_hold_is_kept(seat, moment, monkeypatch):
    (seat.store.state_dir / "owed-action" / "proof-health.json").unlink()
    writer = Writer(seat)
    real_read, real_write = Path.read_text, obligations._atomic_write_text
    mine = threading.current_thread()

    def read(path, *args, **kwargs):
        try:
            return real_read(path, *args, **kwargs)
        finally:
            if (moment, path.name, threading.current_thread()) == (
                    "between the look and the write", "proof-health.json", mine):
                writer.arrive()

    def write(path, text, **kwargs):
        if moment == "during the write" and threading.current_thread() is mine:
            writer.arrive()
        return real_write(path, text, **kwargs)

    if moment == "before":
        writer.arrive()
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(obligations, "_atomic_write_text", write)
    gate = obligations.DetectionCommitGate(seat.store, "beta", None, fence="x")

    gate._record_disposition_block(reason=obligations.CURSOR_PROJECTION_EXHAUSTED)
    writer.done()

    assert hold(seat)["reason"] == FOREIGN


def test_a_position_hold_of_another_agent_written_during_the_lift_is_kept(held):
    held.full = False
    writer = Writer(held, obligations.CURSOR_PROJECTION_EXHAUSTED)
    real = Store.set_cursor

    def save(store, agent, value):
        writer.arrive()
        return real(store, agent, value)

    held.patch.setattr(Store, "set_cursor", save)

    lift(held)
    writer.done()

    assert hold(held)["agent"] == "gamma"


def test_a_busy_lock_leaves_the_hold_for_the_next_look(held):
    held.full = False
    real, busy = Store._exclusive_lock, [True]

    def lock(store, path, **kwargs):
        if busy and path.name == "proof-health.lock":
            raise LockContention("busy")
        return real(store, path, **kwargs)

    held.patch.setattr(Store, "_exclusive_lock", lock)
    with pytest.raises(LockContention):
        lift(held)
    assert hold(held)["reason"] == obligations.CURSOR_ACCOUNTING_UNAVAILABLE

    busy.clear()
    lift(held)

    assert hold(held) is None


@pytest.mark.parametrize("content", ["not json", "[]"], ids=["unreadable", "not a record"])
def test_a_position_fault_does_not_write_over_a_hold_it_cannot_read(seat, content):
    put_hold(seat, content)
    gate = obligations.DetectionCommitGate(seat.store, "beta", None, fence="x")

    gate._record_disposition_block(reason=obligations.CURSOR_PROJECTION_EXHAUSTED)

    assert (seat.store.state_dir / "owed-action" / "proof-health.json").read_text(encoding="utf-8") == content


def test_clearing_a_replay_failure_does_not_delete_a_stop_written_meanwhile(seat):
    put_hold(seat, '{"state": "blocked"}')    # a failed replay, no stop
    writer = Writer(seat)
    real = Path.unlink

    def unlink(path, *args, **kwargs):
        if path.name == "proof-health.json":
            writer.arrive()
        return real(path, *args, **kwargs)

    seat.patch.setattr(Path, "unlink", unlink)

    obligations.DetectionCommitGate(seat.store, "beta", None, fence="x").clear_proof_failure()
    writer.done()

    assert hold(seat)["reason"] == FOREIGN
