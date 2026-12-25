"""#1295: a command an earlier turn left behind sends after the question was given to a new turn.

The first answer closes the question; a later answer under another turn's number is refused. Real wrapper loop, real
commit gate, real CLI (in process) and wrap's own reading of a command's result; only the assistant's turn is a
stand-in that takes the command agenttalk dictated and keeps it for later.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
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
        self.beside: threading.Thread | None = None    # a late command that runs beside the loop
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
        if self.beside is not None:    # one command at a time: capturing its output is process-wide
            self.beside.join(120)
        if not self.second_verbs:
            return loop.DriveOutcome(**ENDINGS["ordinary"])
        for verb in self.second_verbs:
            args, code, text = self.command(action["argv"], verb, f"{verb} from the second turn")
            self.second.append((code, text))
        return _outcome(args, code, text)

    def start(self, number, hook=None):
        if number > 1:    # as after a real restart: the old program is gone
            self.monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
        gate = _gate(self.store, f"wrapper-{number}")
        mark = gate.mark_dispatch_result

        def marked(permit, **kwargs):
            result = mark(permit, **kwargs)
            self.send_late("between turns" if len(self.commands) == 1 else "as the second turn is judged")
            return result

        gate.mark_dispatch_result = marked
        if hook is not None:
            hook(gate)
        one = {"max_turns": 1, "only_request_id": "q-1"} if self.single else {}
        try:
            loop.run_loop(self.store, "beta", self.drive, commit_gate=gate, max_polls=20, sleep=lambda _: None,
                          **one)
        except (Stopped, obligations.DispatchRefused):    # the program ends; the next start goes on
            return False
        return True

    def serve(self, hook=None):
        ran = self.start(1, hook)
        for number in (2, 3):
            if not self.sent() and (self.single or not ran):
                ran = self.start(number, hook)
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


def _in_the_row(change):
    def damage(folder):
        path = folder / "ledger.json"
        ledger = json.loads(path.read_text(encoding="utf-8"))
        ((number, row),) = ledger["obligations"].items()
        ledger["obligations"][number] = change(row)
        path.write_text(json.dumps(ledger), encoding="utf-8")
    return damage


def _in_the_anchor(**values):
    def damage(folder):
        path = folder / "epoch-anchor.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **values}), encoding="utf-8")
    return damage


def _as_text(name, text):
    return lambda folder: (folder / name).write_text(text, encoding="utf-8")


DAMAGED = {
    "record cut off": _as_text("ledger.json", "{"),
    "record not text": lambda folder: (folder / "ledger.json").write_bytes(b"\xff\xfe\x00"),
    "record nested too deeply": _as_text("ledger.json", "[" * 200_000),
    "record gone": lambda folder: (folder / "ledger.json").unlink(),
    "question is a text": _in_the_row(lambda row: "x"),
    "question without its key": _in_the_row(lambda row: {k: v for k, v in row.items() if k != "key"}),
    "question without its class": _in_the_row(lambda row: {k: v for k, v in row.items() if k != "obligation_class"}),
    "turns are a number": _in_the_row(lambda row: {**row, "reservations": 7}),
    "anchor cut off": _as_text("epoch-anchor.json", "{"),
    "anchor nested too deeply": _as_text("epoch-anchor.json", "[" * 200_000),
    "anchor revision is a text": _in_the_anchor(revision="x"),
    "anchor sequence is a text": _in_the_anchor(append_sequence="x"),    # a list ends the command after the send (old)
    "anchor of another project": _in_the_anchor(store_epoch="x"),
}


@pytest.mark.parametrize("damage", list(DAMAGED))
def test_a_damaged_record_never_refuses_the_only_answer(tmp_path, monkeypatch, damage):
    seat = Seat(tmp_path, monkeypatch, late_at="never", second=()).serve()
    assert seat.sent() == []
    DAMAGED[damage](seat.store.dir / "state" / "owed-action")
    _args, code, text = seat.command(seat.commands[0], "reply", "from the first turn")
    assert code == 0, text
    assert seat.sent() == ["from the first turn"]


def test_an_answer_whose_own_turn_is_damaged_refuses_nothing(tmp_path, monkeypatch):
    """agenttalk itself does not count that answer any more, so the next one must go out."""
    seat = Seat(tmp_path, monkeypatch, late_at="never").serve()
    answered = seat.commands[1][seat.commands[1].index("--operation-nonce") + 1]
    _in_the_row(lambda row: {**row, "reservations": {**row["reservations"], answered: "x"}})(
        seat.store.dir / "state" / "owed-action")
    _args, code, text = seat.command(seat.commands[0], "reply", "from the first turn")
    assert code == 0, text


@pytest.mark.parametrize("verb", ["question back", "escalate"])
def test_an_old_question_does_not_take_the_place_of_an_escalation(tmp_path, monkeypatch, verb):
    """Where the answer is an escalation, a question asked back to the asker is not one: the escalation still goes."""
    seat = Seat(tmp_path, monkeypatch, escalation=True, late=(verb,), second=("escalate",))
    if verb == "question back":    # typed as a reply under the old turn's number
        seat.command = _as_a_reply(seat, seat.command)
    seat.serve()
    assert seat.late[0][0] == 0, seat.late[0][1]
    if verb == "question back":
        assert seat.second[0][0] == 0, seat.second[0][1]
    else:
        _assert_refused(seat, seat.second[0])


def _as_a_reply(seat, command):
    """The first turn asks the asker back with ``reply``, under the number agenttalk gave it for its escalation."""
    def run(argv, verb, body):
        if verb != "question back":
            return command(argv, verb, body)
        number = argv[argv.index("--operation-nonce") + 1]
        args = ["reply", "--from", "beta", "--to-id", seat.question.id, "--operation-nonce", number,
                "--kind", "question", "-m", body]
        return args, *_cli(seat.store.root, args)
    return run


@pytest.mark.parametrize("first", ["old command", "new turn"])
def test_two_answers_at_the_same_moment_give_one(tmp_path, monkeypatch, capsys, first):
    """The first one is held where it has the lock and has not yet published; the other one starts then."""
    seat = Seat(tmp_path, monkeypatch, late_at="never", second=())
    record = Store._record_operation_intent_locked
    codes: dict[str, int] = {}
    held, other_started = threading.Event(), threading.Event()

    def both(gate):
        check = gate.mark_dispatch_result

        def marked(permit, **kwargs):
            if len(seat.commands) == 2 and not codes:    # both turns' commands exist and the second one is running
                argvs = {"old command": seat.commands[0], "new turn": seat.commands[1]}
                order = [first, *(name for name in argvs if name != first)]

                def send(name):
                    draft = Path(argvs[name][argvs[name].index("--file") + 1])
                    draft.write_text(f"from the {name}", encoding="utf-8")
                    codes[name] = cli.main(["--root", str(seat.store.root), *argvs[name][3:]])

                threads = [threading.Thread(target=send, args=(name,)) for name in order]

                def slow(store, **kwargs):
                    if threading.current_thread() is threads[0]:
                        held.set()
                        assert other_started.wait(60)
                        threads[1].join(3)    # it cannot finish while this one holds the lock
                        assert threads[1].is_alive()
                    return record(store, **kwargs)

                monkeypatch.setattr(Store, "_record_operation_intent_locked", slow)
                threads[0].start()
                assert held.wait(60)
                threads[1].start()
                other_started.set()
                for thread in threads:
                    thread.join(120)
            return check(permit, **kwargs)

        gate.mark_dispatch_result = marked

    seat.serve(both)
    other = "new turn" if first == "old command" else "old command"
    assert codes == {first: 0, other: 2}
    assert REFUSED.search(capsys.readouterr().err)
    assert seat.sent() == [f"from the {first}"] and seat.question_state() == "finalized"


def test_an_answer_that_lands_while_the_next_turn_is_handed_out_stays_the_only_one(tmp_path, monkeypatch):
    seat = Seat(tmp_path, monkeypatch, late_at="never")

    def hook(gate):
        check = gate._validate_dispatch_authority

        def checked(*args, **kwargs):
            # the next turn is being reserved: the messages are read and the reservation is not written yet
            if "messages" in kwargs and len(seat.commands) == 1 and seat.beside is None:
                seat.late_at = "during the reservation"
                seat.beside = threading.Thread(target=seat.send_late, args=("during the reservation",))
                seat.beside.start()
                seat.beside.join(3)
            return check(*args, **kwargs)

        gate._validate_dispatch_authority = checked

    seat.serve(hook)
    seat.beside.join(120)
    assert seat.late[0][0] == 0, seat.late[0][1]
    assert seat.sent() == ["reply from the first turn"] and seat.question_state() == "finalized"
    assert len(seat.commands) <= 2 and not seat.store.list_dead_letters()


def test_a_refused_turn_is_done_and_a_restart_starts_nothing(tmp_path, monkeypatch):
    seat = Seat(tmp_path, monkeypatch).serve()
    _assert_refused(seat, seat.second[0])
    seat.start(2)
    seat.start(3)
    assert len(seat.commands) == 2 and seat.question_state() == "finalized"
    assert seat.sent() == ["reply from the first turn"]
    assert not [m for m in seat.store.valid_messages() if m.recipient == "lead"]
    assert not seat.store.list_dead_letters()
    assert not (seat.store.dir / "reply-refusals").exists()


@pytest.mark.parametrize("late_at", ["second turn", "afterwards"])
def test_only_answers_to_this_question_count_and_are_refused(tmp_path, monkeypatch, late_at):
    """A command that reuses a turn's number to reply to another message neither closes nor is closed."""
    seat = Seat(tmp_path, monkeypatch, late_at=late_at)
    other = seat.store.send(sender="alpha", recipient="beta", kind="message", body="by the way",
                            meta={"request_id": "other-1"})
    command = seat.command

    def elsewhere(argv, verb, body):
        if body.endswith("first turn"):
            argv = [*argv]
            argv[argv.index("--to-id") + 1] = other.id
        return command(argv, verb, body)

    seat.command = elsewhere
    seat.serve()
    assert [code for code, _ in [*seat.late, *seat.second]] == [0, 0], (seat.late, seat.second)
    assert seat.question_state() == "finalized"


def test_the_messages_are_read_only_for_the_question_that_owns_the_number(tmp_path, monkeypatch):
    """The look runs inside the send's lock, so other questions must not each cost a pass through every message."""
    seat = Seat(tmp_path, monkeypatch, late_at="never")
    seat.store.send(sender="alpha", recipient="beta", kind="question", body=QUESTION, meta={"request_id": "q-2"})
    seat.serve()
    path = seat.store.dir / "state" / "owed-action" / "ledger.json"
    assert len(json.loads(path.read_text(encoding="utf-8"))["obligations"]) == 2
    reads: list[int] = []

    class Counted(list):
        def __iter__(self):
            reads.append(1)
            return super().__iter__()

    messages = Counted(seat.store.valid_messages())
    command = seat.commands[0]    # the first turn of q-1, which the second turn answered
    number = command[command.index("--operation-nonce") + 1]
    meta = {"operation_nonce": number, "in_reply_to": seat.question.id}
    reads.clear()
    with pytest.raises(ValueError, match="already answered"):
        obligations.refuse_second_answer(seat.store, "beta", "message", meta, messages)
    assert len(reads) == 1
    reads.clear()
    obligations.refuse_second_answer(seat.store, "beta", "message", {**meta, "operation_nonce": "0" * 32}, messages)
    assert not reads


def _with(args, flag, value):
    return [*args[:args.index(flag) + 1], value, *args[args.index(flag) + 2:]]


def _by_send(args, seat, *, to, kind, meta):
    """The same thing typed with ``send``, under the first turn's number: agenttalk computes no checksum for it."""
    typed = {"operation_nonce": args[args.index("--operation-nonce") + 1], "request_id": "q-1",
             "in_reply_to": seat.question.id, **meta}
    body = args[args.index("--file") + 1]
    return ["send", "--from", "beta", "--to", to, "--kind", kind, "--file", body,
            *(part for name, value in typed.items() for part in ("--meta", f"{name}={value}"))]


# one row per thing agenttalk asks of a message before it counts it as the answer: the first turn's command is right
# in everything but that one. ``None``: right in everything.
# Also left out: an answer sent to somebody else than the asker, with everything else right. ``reply`` takes both the
# receiver and "in reply to" from the message it answers, so no command can make the one wrong and keep the other.
ANSWERS = {
    "all right": None,
    "request number": lambda args, seat: [*args, "--meta", "request_id=other-1"],
    "not finished": lambda args, seat: [*args, "--kind", "task-response", "--meta", "status=accepted"],
    "checksum": lambda args, seat: _by_send(args, seat, to="alpha", kind="message", meta={}),
}
ESCALATIONS = {
    "all right": None,
    "sender": lambda args, seat: _with(args, "--from", "alpha"),    # another agent used the number of beta's attempt
    "question's request number": lambda args, seat: _with(args, "--origin-request", "other-1"),
    # Left out, no command can produce them: a note that names the question and lacks "roster_revision" (the list of
    # who is in charge, stamped at publication), or goes to somebody not on that list. Both are refused before sending.
    "checksum": lambda args, seat: _by_send(
        args, seat, to="lead", kind="question",
        meta={"origin_inbound_id": seat.question.id, "origin_request_id": "q-1",
              **dict(part.split("=", 1) for part in args if part.startswith("expected_roster_revision="))}),
}


@pytest.mark.parametrize("escalation,wrong", [(False, name) for name in ANSWERS] + [(True, n) for n in ESCALATIONS])
def test_only_what_agenttalk_counts_as_the_answer_refuses_a_later_one(tmp_path, monkeypatch, escalation, wrong):
    verb = "escalate" if escalation else "reply"
    seat = Seat(tmp_path, monkeypatch, escalation=escalation, late=(verb,), second=(verb,))
    change = (ESCALATIONS if escalation else ANSWERS)[wrong]
    command = seat.command

    def altered(argv, verb, body):
        if change is not None and body.endswith("first turn"):
            args = list(argv[3:])
            Path(args[args.index("--file") + 1]).write_text(body, encoding="utf-8")
            args = change(args, seat)
            return args, *_cli(seat.store.root, args)
        return command(argv, verb, body)

    seat.command = altered
    seat.serve()
    assert seat.late[0][0] == 0, seat.late[0][1]    # the old command really sent something
    if change is None:
        _assert_refused(seat, seat.second[0])
    else:
        assert seat.second[0][0] == 0, seat.second[0][1]
    assert seat.question_state() == "finalized" and not seat.store.list_dead_letters()
