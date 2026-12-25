"""#1295: a command an earlier turn left behind sends after the question was given to a new turn.

The first answer closes the question; a later answer under another turn's number is refused. Real wrapper loop, real
commit gate, real CLI (in process) and wrap's own reading of a command's result; only the assistant's turn is a
stand-in that takes the command agenttalk dictated and keeps it for later.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agenttalk.wrapper import loop, obligations
from test_1257_refused_send_checked_seat import QUESTION, _cli, _gate, _outcome, _question, _store

ENDINGS = {
    "ordinary": {"ok": False, "summary": "it failed"},
    "silent": {"ok": True},
    "provider": {"ok": False, "failure_class": loop.CLASS_INFRA, "summary": "server error"},
    "time limit": {"ok": False, "interrupted": True, "interruption_kind": "turn_watchdog", "summary": "time limit"},
    "stopped": None,
}
REFUSED = re.compile(r"this question was already answered at (\S+) by message (\S+); nothing more to send")


class Stopped(BaseException):
    pass


class Seat:
    """One question, served until it is answered or given up. ``late_at`` says when the first turn's command runs."""

    def __init__(self, tmp_path, monkeypatch, *, ending="ordinary", late_at="second turn", single=False,
                 late=("reply",), second=("reply",), escalation=False):
        self.ending, self.late_at, self.single = ending, late_at, single
        self.late_verbs, self.second_verbs, self.escalation = late, second, escalation
        self.monkeypatch = monkeypatch
        self.store = _store(tmp_path)
        if escalation:    # a question whose answer is a question to the person in charge
            self.question = self.store.send(sender="alpha", recipient="beta", kind="question", body=QUESTION,
                                            meta={"request_id": "q-1", "escalation_required": "true"})
        else:
            self.question = _question(self.store)
        self.commands: list[list[str]] = []
        self.late: list[tuple[int, str]] = []
        self.second: list[tuple[int, str]] = []

    def command(self, argv, verb, body):
        args = list(argv[3:])    # without the program: <python> -m agenttalk
        draft = Path(args[args.index("--file") + 1])
        draft.write_text(body, encoding="utf-8")
        if verb == "task-response":
            args += ["--kind", "task-response", "--meta", "status=done"]
        if verb == "accepted":
            args += ["--kind", "task-response", "--meta", "status=accepted"]
        if verb == "by hand":
            del args[args.index("--operation-nonce"):args.index("--operation-nonce") + 2]
        if verb == "question back":
            args += ["--kind", "question"]
        if verb == "escalate" and args[0] != "escalate":
            number = args[args.index("--operation-nonce"):args.index("--operation-nonce") + 2]
            args = ["escalate", "--from", "beta", "--file", str(draft), *number]
        return args, *_cli(self.store.root, args)

    def send_late(self, at):
        if at == self.late_at and self.commands and not self.late:
            for verb in self.late_verbs:
                self.late.append(self.command(self.commands[0], verb, f"{verb} from the first turn")[1:])

    def drive(self, record):
        action = record.get("owed_action")
        if action is None:
            return loop.DriveOutcome(ok=True)
        self.commands.append(action["argv"])
        if len(self.commands) == 1:
            if self.ending == "stopped":
                raise Stopped
            return loop.DriveOutcome(**ENDINGS[self.ending])
        self.send_late("second turn")
        if not self.second_verbs:
            return loop.DriveOutcome(**ENDINGS["ordinary"])
        for verb in self.second_verbs:
            args, code, text = self.command(action["argv"], verb, f"{verb} from the second turn")
            self.second.append((code, text))
        return _outcome(args, code, text)

    def start(self, number):
        if number > 1:    # as after a real restart: the old program is gone
            self.monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
        gate = _gate(self.store, f"wrapper-{number}")
        mark = gate.mark_dispatch_result

        def marked(permit, **kwargs):
            result = mark(permit, **kwargs)
            self.send_late("between turns" if len(self.commands) == 1 else "as the second turn is judged")
            return result

        gate.mark_dispatch_result = marked
        one = {"max_turns": 1, "only_request_id": "q-1"} if self.single else {}
        try:
            loop.run_loop(self.store, "beta", self.drive, commit_gate=gate, max_polls=20, sleep=lambda _: None,
                          **one)
        except (Stopped, obligations.DispatchRefused):    # the program ends; the next start goes on
            return False
        return True

    def serve(self):
        ran = self.start(1)
        for number in (2, 3):
            if not self.sent() and (self.single or not ran):
                ran = self.start(number)
        self.send_late("afterwards")
        return self

    def sent(self):
        return [m.body.strip() for m in self.store.valid_messages() if m.sender == "beta"]

    def question_state(self):
        path = self.store.dir / "state" / "owed-action" / "ledger.json"
        (row,) = json.loads(path.read_text(encoding="utf-8"))["obligations"].values()
        return row["state"]


def _assert_refused(seat, result):
    code, text = result
    said = REFUSED.search(text)
    assert code == 2 and said, text
    (first,) = [m for m in seat.store.valid_messages() if m.id == said[2]]
    assert first.sender == "beta" and first.ts == said[1]


@pytest.mark.parametrize("single", [False, True], ids=["continuous", "single request"])
@pytest.mark.parametrize("ending", list(ENDINGS))
def test_the_old_command_is_first_so_the_new_turn_is_refused_and_counts_as_done(tmp_path, monkeypatch, ending,
                                                                                single):
    seat = Seat(tmp_path, monkeypatch, ending=ending, single=single).serve()
    assert seat.late[0][0] == 0, seat.late[0][1]
    _assert_refused(seat, seat.second[0])
    assert seat.sent() == ["reply from the first turn"]
    assert len(seat.commands) == 2 and seat.question_state() == "finalized"    # no third turn, not "not delivered"
    assert not seat.store.list_dead_letters()


@pytest.mark.parametrize("single", [False, True], ids=["continuous", "single request"])
@pytest.mark.parametrize("ending", list(ENDINGS))
def test_the_new_turn_is_first_so_the_old_command_is_refused(tmp_path, monkeypatch, ending, single):
    seat = Seat(tmp_path, monkeypatch, ending=ending, single=single, late_at="afterwards").serve()
    _assert_refused(seat, seat.late[0])
    assert seat.sent() == ["reply from the second turn"]


@pytest.mark.parametrize("late_at", ["second turn", "afterwards"])
def test_a_task_response_is_an_answer_too(tmp_path, monkeypatch, late_at):
    seat = Seat(tmp_path, monkeypatch, late_at=late_at, late=("task-response",), second=("task-response",)).serve()
    _assert_refused(seat, seat.second[0] if late_at == "second turn" else seat.late[0])
    assert len(seat.sent()) == 1


@pytest.mark.parametrize("late_at", ["second turn", "afterwards"])
def test_a_question_that_wants_an_escalation_is_escalated_once(tmp_path, monkeypatch, late_at):
    seat = Seat(tmp_path, monkeypatch, late_at=late_at, escalation=True, late=("escalate",),
                second=("escalate",)).serve()
    _assert_refused(seat, seat.second[0] if late_at == "second turn" else seat.late[0])
    assert len(seat.sent()) == 1


@pytest.mark.parametrize("single", [False, True], ids=["continuous", "single request"])
def test_a_reply_before_the_next_turn_is_accepted_and_no_second_turn_runs(tmp_path, monkeypatch, single):
    seat = Seat(tmp_path, monkeypatch, late_at="between turns", single=single).serve()
    assert seat.late[0][0] == 0, seat.late[0][1]
    assert seat.sent() == ["reply from the first turn"] and len(seat.commands) == 1


@pytest.mark.parametrize("late_at", ["second turn", "as the second turn is judged", "afterwards"])
def test_the_old_answer_is_never_lost_when_the_new_turn_fails(tmp_path, monkeypatch, late_at):
    seat = Seat(tmp_path, monkeypatch, late_at=late_at, second=()).serve()
    assert len(seat.commands) == 2
    assert seat.late[0][0] == 0, seat.late[0][1]
    assert seat.sent() == ["reply from the first turn"]


@pytest.mark.parametrize("verb", ["by hand", "accepted"])
def test_an_earlier_message_that_did_not_close_the_question_refuses_nothing(tmp_path, monkeypatch, verb):
    """A reply typed without the turn's number, and "accepted, not done yet", leave the question to the next turn."""
    seat = Seat(tmp_path, monkeypatch, late=(verb,)).serve()
    assert [code for code, _ in [*seat.late, *seat.second]] == [0, 0], seat.second
    assert seat.question_state() == "finalized"


def test_a_send_under_a_number_that_no_turn_has_is_left_alone(tmp_path, monkeypatch):
    seat = Seat(tmp_path, monkeypatch).serve()
    argv = list(seat.commands[0])
    argv[argv.index("--operation-nonce") + 1] = "0" * 32
    _args, code, text = seat.command(argv, "reply", "under another number")
    assert code == 0, text


@pytest.mark.parametrize("verb", ["question back", "escalate"])
def test_a_question_back_or_an_escalation_is_not_an_answer(tmp_path, monkeypatch, verb):
    """It is not refused after an answer, and an answer is not refused after it."""
    after = Seat(tmp_path / "after", monkeypatch, second=(verb,)).serve()
    assert [code for code, _ in [*after.late, *after.second]] == [0, 0], after.second
    before = Seat(tmp_path / "before", monkeypatch, late=(verb,)).serve()
    assert [code for code, _ in [*before.late, *before.second]] == [0, 0], before.second


def test_a_ledger_that_cannot_be_read_refuses_nothing(tmp_path, monkeypatch):
    seat = Seat(tmp_path, monkeypatch, late_at="never").serve()
    (seat.store.dir / "state" / "owed-action" / "ledger.json").write_text("{", encoding="utf-8")
    _args, code, text = seat.command(seat.commands[0], "reply", "from the first turn")
    assert code == 0, text
