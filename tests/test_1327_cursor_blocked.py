"""#1327: the answer is out, but the read position could not be saved. The next start tries once more, and until it
works a person is told. Real wrapper loop and real commands; only the model and the full disk are stand-ins."""
import errno
import os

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
        self.full, self.tries, self.asked = True, 0, 0
        real = Store.set_cursor

        def set_cursor(store, agent, *args, **kwargs):
            if agent == "beta":
                self.tries += 1
                if self.full:
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real(store, agent, *args, **kwargs)

        monkeypatch.setattr(Store, "set_cursor", set_cursor)

    def start(self) -> int:
        """One start of the wrapper; returns how often it tried to save the position."""

        def drive(record):
            owed = record.get("owed_action")
            if owed is None:
                self.later += 1
                return loop.DriveOutcome(ok=True)
            self.asked += 1
            with open(owed["draft_path"], "wb") as draft:
                draft.write(b"the report\n")
            assert run_cli(self.root, list(owed["argv"][3:])) == 0
            return loop.DriveOutcome(ok=True, bus_action_attempted=True)

        before, self.starts = self.tries, self.starts + 1
        fence = f"w{self.starts}"
        self.store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence,
                                          "pid": os.getpid()})
        policy = obligations.PolicySnapshot.from_mapping(
            {"schema_version": 1, "agents": {"beta": {"grade": obligations.DETECTION_GRADE}}}, "beta")
        gate = obligations.DetectionCommitGate(self.store, "beta", policy, fence=fence)
        loop.run_loop(self.store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _d: None,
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


def test_a_position_already_past_the_question_lifts_the_mark_without_a_try(seat):
    seat.full = False
    Store(seat.root).advance_cursor("beta", seat.question.id)
    moved = seat.tries

    seat.start()

    assert_went_on(seat)
    assert seat.tries - moved == 1    # the later message only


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
    with monkeypatch.context() as patched:
        def refuse(gate, ledger):
            raise OSError(errno.ENOSPC, "No space left on device")

        patched.setattr(obligations.DetectionCommitGate, "_write", refuse)
        seat.start()
    assert seat.admission()["cursor_projection_blocked"] is True
    assert (seat.later, len(cards(seat))) == (0, 1)

    seat.full = False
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
