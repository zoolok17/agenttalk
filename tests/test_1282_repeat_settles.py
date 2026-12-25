"""#1282: a send that fails and is then run again, letter by letter, without an error settles its own failure.

The rule (the maintainers' simpler form): when the same command line is run again later in the same turn and ends
without an error, the earlier failure of that line no longer fails the turn, whether the line holds a variable or a
file. A failed line that was not repeated still fails the turn, also when another command worked; a failure after the
success counts; the turn still records that a send was tried; a checked agent's message log still decides first; and
the command text is held only during the turn, never saved or shown. The rule covers only the sending verbs the
wrapper checks (send, reply, escalate): a failed check stays failed even when the same check later passes, and a
sending line held for setup (for example the agenttalk module missing) stays held.

Only a line that #1288's helper calls one single agenttalk command settles (#1282 point 1). PowerShell reports only
how the last command of a line ended, so a line with two commands that works on the second try can still hide a
refused first command. A line the helper cannot judge (a Claude event, a form it does not know) never settles either.
Since #1257 the helper also proves a bare line, a bash or sh -c line and a command given as a list of parts to be one
command (the maintainers' decision for the join onto #1318): the same one, letter by letter or part by part, then
settles; a line that differs in one letter does not.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, run, session
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot
from test_1288_windows_refusal import CALL, SEEN_FORMS, _recorded_form

# Lines as Codex on Windows records them: PowerShell with -Command and one script.
VARIABLE = _recorded_form(CALL + 'send --from beta --to alpha -m "hello 1282-marker $var"')
FILE = _recorded_form(CALL + "reply --from beta --to-request q-1 --file C:/scratch/1282-marker/answer.md")
OTHER = _recorded_form(CALL + "send --from beta --to alpha --file C:/scratch/1282-marker/other.md")
# Two commands in one line (#1282 point 1): PowerShell reports only how the second one ended.
TWO_REPLIES = _recorded_form(
    CALL
    + "reply --from beta --to-request q-1 -m 'to alpha'; "
    + CALL
    + "reply --from beta --to-request q-2 -m 'to gamma'"
)
NOTE_AND_CHECK = _recorded_form(
    CALL
    + "send --from beta --to alpha --kind note -m 'done'; "
    + CALL
    + "check --for beta --to-request q-1 --epoch --gates"
)
# Not the recorded Windows form, but proven one command since #1257: bash and sh lines are split as bash does.
BARE = "agenttalk send --from beta --to alpha -m 'hello 1282-marker'"
BASH = "/bin/bash -lc 'agenttalk send --from beta --to alpha -m hello'"


def _command(line, output, code):
    item = {"type": "command_execution", "command": line, "aggregated_output": output}
    if code is not None:
        item.update(exit_code=code, status="completed" if code == 0 else "failed")
    return {"type": "item.completed", "item": item}


FAIL = ("agenttalk: could not acquire the generation guard for message publication", 1)  # PowerShell passes on 1
REFUSED = ("agenttalk reply: --to-request q-1: no validated message addressed to beta carries that request_id.", 1)
OK = ("sent", 0)
CHECK = '"$AGENTTALK_PY" -m agenttalk check --for beta --to-request q-1 --epoch --gates'
HOLD = ("HOLD: a gate is closed", 3)
HOLD_IN_LINE = ("HOLD: a gate is closed", 1)  # the check's stop, as PowerShell reports it
GO = ("GO", 0)
MISSING = ("ModuleNotFoundError: No module named 'agenttalk'", 1)  # a setup hold, not a busy store
# A command recorded as a list of parts (#1282 round 3): joined with spaces, these two would read the same. A list is
# one command since #1257 (no shell reads it), so the same list settles; the parts are still never joined, so the
# other list, which only reads the same joined, does not.
PARTS = ["agenttalk", "send", "--from", "beta", "--to", "alpha", "--file", "C:/scratch/1282-marker/a.md --to other"]
OTHER_PARTS = ["agenttalk", "send", "--from", "beta", "--to", "alpha", "--file", "C:/scratch/1282-marker/a.md", "--to",
               "other"]  # fmt: skip


def _turn(tmp_path, steps, *, resumed):
    """One wrapped Codex turn whose only tool calls are ``steps``: (command line, (output, exit code))."""
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    state = session.SessionState(cli="codex", codex_thread_id="old" if resumed else None)
    head = [] if resumed else [{"type": "thread.started", "thread_id": "new"}]
    events = [_command(line, *result) for line, result in steps]
    stream = [json.dumps(e) for e in [*head, {"type": "turn.started"}, *events, {"type": "turn.completed"}]]
    drive = run.make_drive(
        store, "beta", "codex", state, ["codex"], spawn=lambda _argv, _stdin: stream, clock=lambda: 0.0, render=False
    )
    record = {"id": "m1", "from": "alpha", "kind": "message", "body": "hi", "correlation_id": None,
              "request_id": None, "broadcast_id": None}  # fmt: skip
    return store, drive(record)


RESUMED = pytest.mark.parametrize("resumed", [False, True], ids=["fresh", "resume"])


@RESUMED
@pytest.mark.parametrize("line", [VARIABLE, FILE], ids=["variable", "file"])
def test_the_same_line_run_again_without_an_error_settles_its_failure(tmp_path, resumed, line):
    _store, result = _turn(tmp_path, [(line, FAIL), (line, OK)], resumed=resumed)
    assert result.ok
    assert result.bus_action_attempted  # the turn still records that a send was tried
    assert not result.bus_action_infra and not result.bus_action_rejected and result.bus_refusal is None


@RESUMED
def test_a_failed_line_that_was_not_repeated_keeps_the_turn_failed(tmp_path, resumed):
    _store, result = _turn(tmp_path, [(VARIABLE, FAIL), (OTHER, OK)], resumed=resumed)
    assert not result.ok and result.bus_action_attempted and result.bus_action_infra


@RESUMED
def test_settling_one_line_leaves_another_failed_line_failed(tmp_path, resumed):
    _store, result = _turn(tmp_path, [(OTHER, FAIL), (VARIABLE, FAIL), (VARIABLE, OK)], resumed=resumed)
    assert not result.ok and result.bus_action_infra


@RESUMED
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param([(VARIABLE, OK), (VARIABLE, FAIL)], id="failure-after-success"),
        pytest.param([(VARIABLE, FAIL), (VARIABLE, OK), (VARIABLE, FAIL)], id="failure-after-the-settling-success"),
        pytest.param([(VARIABLE, FAIL), (VARIABLE + " ", OK)], id="not-letter-by-letter"),
        pytest.param([(VARIABLE, FAIL), (VARIABLE, ("sent", None))], id="no-exit-status"),
        pytest.param([(VARIABLE, FAIL), (VARIABLE, ("agenttalk: still busy", 1))], id="repeat-failed-too"),
    ],
)
def test_other_orders_keep_the_turn_failed(tmp_path, resumed, steps):
    _store, result = _turn(tmp_path, steps, resumed=resumed)
    assert not result.ok and result.bus_action_attempted


@RESUMED
def test_the_settled_command_text_is_never_saved_or_shown(tmp_path, resumed):
    """A failure that is not settled names its command in its summary, as before; a settled one leaves no trace."""
    store, result = _turn(tmp_path, [(VARIABLE, FAIL), (VARIABLE, OK)], resumed=resumed)
    assert "1282-marker" not in repr(result)
    for path in store.dir.rglob("*"):
        if path.is_file():
            assert b"1282-marker" not in path.read_bytes(), path


@RESUMED
def test_a_failed_check_stays_failed_when_the_same_check_later_passes(tmp_path, resumed):
    """A check is a safety answer, not a send: its HOLD keeps the turn failed, as before #1282."""
    _store, result = _turn(tmp_path, [(CHECK, HOLD), (CHECK, GO)], resumed=resumed)
    assert not result.ok and result.bus_action_rejected


@RESUMED
def test_a_sending_line_held_for_setup_stays_held_when_it_later_works(tmp_path, resumed):
    """A setup hold (the agenttalk module missing) is not a busy store: running the line again does not settle it."""
    _store, result = _turn(tmp_path, [(VARIABLE, MISSING), (VARIABLE, OK)], resumed=resumed)
    assert not result.ok and result.failure_class == loop.CLASS_CONFIG_BLOCKED


@RESUMED
@pytest.mark.parametrize(
    ("steps", "clean"),
    [
        # the same list, part by part, is one proven command since #1257: it settles (the maintainers' decision)
        pytest.param([(PARTS, FAIL), (PARTS, OK)], True, id="same-parts"),
        pytest.param([(PARTS, FAIL), (OTHER_PARTS, OK)], False, id="parts-that-only-read-the-same-joined"),
    ],
)
def test_a_command_given_as_parts_settles_only_part_by_part(tmp_path, resumed, steps, clean):
    _store, result = _turn(tmp_path, steps, resumed=resumed)
    assert result.ok is clean and result.bus_action_attempted


# --- #1282 point 1: only one single command settles ------------------------------------------------------------------


@RESUMED
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param([(TWO_REPLIES, REFUSED), (TWO_REPLIES, OK)], id="two-replies-first-refused"),
        pytest.param([(NOTE_AND_CHECK, HOLD_IN_LINE), (NOTE_AND_CHECK, OK)], id="note-and-check-that-said-stop"),
    ],
)
def test_a_line_that_is_not_surely_one_command_never_settles(tmp_path, resumed, steps):
    _store, result = _turn(tmp_path, steps, resumed=resumed)
    assert not result.ok and result.bus_action_attempted and result.bus_action_infra


# The two rows that were "cannot tell" before #1257: the helper now proves them one command (bash's own split), so the
# same line run again without an error settles, as the recorded Windows form does (the maintainers' decision).
@RESUMED
@pytest.mark.parametrize(
    "steps",
    [
        pytest.param([(BARE, FAIL), (BARE, OK)], id="cannot-tell-bare"),
        pytest.param([(BASH, FAIL), (BASH, OK)], id="cannot-tell-bash"),
    ],
)
def test_a_bare_or_bash_line_proven_one_command_settles(tmp_path, resumed, steps):
    _store, result = _turn(tmp_path, steps, resumed=resumed)
    assert result.ok and result.bus_action_attempted


# One letter changed in the later line: it is a command of its own (also proven one), so it settles nothing.
ONE_LETTER = [
    pytest.param(PARTS, [*PARTS[:-1], PARTS[-1].replace("a.md", "b.md")], id="parts"),
    pytest.param(BARE, BARE.replace("hello", "hellp"), id="bare"),
    pytest.param(BASH, BASH.replace("hello", "hellp"), id="bash"),
]


@RESUMED
@pytest.mark.parametrize(("failed", "later"), ONE_LETTER)
def test_a_proven_line_that_differs_in_one_letter_settles_nothing(tmp_path, resumed, failed, later):
    assert run._is_one_agenttalk_call(failed) is True and run._is_one_agenttalk_call(later) is True
    _store, result = _turn(tmp_path, [(failed, FAIL), (later, OK)], resumed=resumed)
    assert not result.ok and result.bus_action_attempted and result.bus_action_infra


@pytest.mark.parametrize("script", SEEN_FORMS)
def test_every_single_command_seen_in_real_logs_still_settles(tmp_path, script):
    line = _recorded_form(script)
    assert run._is_one_agenttalk_call(line) is True
    _store, result = _turn(tmp_path, [(line, FAIL), (line, OK)], resumed=False)
    assert result.ok


def test_two_replies_in_one_line_leave_the_question_open(tmp_path):
    """As on main: the failed turn is not taken as an answer, so the loop gives the same question again."""
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="19 * 21?", meta={"request_id": "q-1"})
    stream = [json.dumps(e) for e in [{"type": "turn.started"}, _command(TWO_REPLIES, *REFUSED),
                                      _command(TWO_REPLIES, *OK), {"type": "turn.completed"}]]  # fmt: skip
    real = run.make_drive(
        store, "beta", "codex", session.SessionState(cli="codex", codex_thread_id="old"), ["codex"],
        spawn=lambda _argv, _stdin: list(stream), clock=lambda: 0.0, render=False,
    )  # fmt: skip
    seen: list[str] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record["id"])
        return real(record)

    turns = loop.run_loop(store, "beta", drive, clock=lambda: 0.0, sleep=lambda _d: None, max_polls=3)
    assert turns == 0 and len(seen) >= 2 and len(set(seen)) == 1


# --- a checked agent: its message log decides first, as before ---------------------------------------------------

ANSWER = "399"


def _cli(root: Path, args: list[str]) -> int:
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        try:
            return cli.main(["--root", str(root), *args])
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 2


def _checked(tmp_path: Path, *, lands: bool):
    """A checked agent whose every turn fails its answer line once and then runs it again without an error.

    With ``lands`` the second run really publishes the answer; without it nothing reaches the message log."""
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    inbound = store.send(sender="alpha", recipient="beta", kind="question", body="19 * 21?", meta={"request_id": "q-1"})
    fence = "wrapper-1"
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence,
                                 "pid": os.getpid()})  # fmt: skip
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {"beta": {"grade": DETECTION_GRADE}}}, "beta")
    gate = DetectionCommitGate(store, "beta", policy, fence=fence)
    stream: list[str] = []
    real = run.make_drive(
        store, "beta", "codex", session.SessionState(cli="codex", codex_thread_id="old"), ["codex"],
        spawn=lambda _argv, _stdin: list(stream), clock=lambda: 0.0, render=False,
    )  # fmt: skip
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        owed = record.get("owed_action")
        draft = Path(owed["draft_path"]) if owed else tmp_path / "answer.md"
        draft.write_text(ANSWER, encoding="utf-8")
        fallback = ["reply", "--from", "beta", "--to-request", "q-1", "--file", str(draft)]
        args = list(owed["argv"][3:]) if owed else fallback
        line = _recorded_form(CALL + " ".join("'" + arg.replace("'", "''") + "'" for arg in args))
        if lands:
            assert _cli(tmp_path, args) == 0
        events = [_command(line, *FAIL), _command(line, *OK)]
        stream[:] = [json.dumps(e) for e in [{"type": "turn.started"}, *events, {"type": "turn.completed"}]]
        return real(record)

    turns = loop.run_loop(store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _d: None, max_polls=6)
    replies = [m.body for m in store.valid_messages() if (m.meta or {}).get("in_reply_to") == inbound.id]
    return turns, seen, replies


def test_a_checked_agent_whose_settled_answer_landed_is_answered_once(tmp_path):
    turns, seen, replies = _checked(tmp_path, lands=True)
    assert replies == [ANSWER] and len(seen) == 1 and turns == 1


def test_a_checked_agent_whose_settled_line_left_nothing_in_the_log_is_not_counted_as_answered(tmp_path):
    turns, seen, replies = _checked(tmp_path, lands=False)
    assert replies == [] and turns == 0
    assert len(seen) >= 2 and seen[1]["owed_action"]["purpose"] == "recovery"  # the log, not the turn, decided


# --- the cadence turn uses the same rule ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("steps", "clean"),
    [
        pytest.param([(VARIABLE, FAIL), (VARIABLE, OK)], True, id="settled"),
        pytest.param([(VARIABLE, FAIL), (OTHER, OK)], False, id="not-repeated"),
        pytest.param([(VARIABLE, OK), (VARIABLE, FAIL)], False, id="failure-after-success"),
        pytest.param([(CHECK, HOLD), (CHECK, GO)], False, id="check-stays-failed"),
        pytest.param([(VARIABLE, MISSING), (VARIABLE, OK)], False, id="setup-hold-stays"),
        pytest.param([(PARTS, FAIL), (PARTS, OK)], True, id="same-parts"),  # one proven command since #1257
        pytest.param([(PARTS, FAIL), (OTHER_PARTS, OK)], False, id="parts-that-only-read-the-same-joined"),
        pytest.param([(TWO_REPLIES, REFUSED), (TWO_REPLIES, OK)], False, id="two-replies-first-refused"),
        pytest.param([(NOTE_AND_CHECK, HOLD_IN_LINE), (NOTE_AND_CHECK, OK)], False, id="note-and-check"),
        pytest.param([(BARE, FAIL), (BARE, OK)], True, id="cannot-tell-bare"),  # one proven command since #1257
        pytest.param([(SEEN_FORMS[0], FAIL), (SEEN_FORMS[0], OK)], False, id="unwrapped-real-form"),
        pytest.param(
            [(_recorded_form(SEEN_FORMS[0]), FAIL), (_recorded_form(SEEN_FORMS[0]), OK)], True, id="real-form-recorded"
        ),
    ],
)
def test_a_cadence_turn_settles_the_same_way(tmp_path, steps, clean):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    events = [_command(line, *result) for line, result in steps]
    stream = [json.dumps(e) for e in [{"type": "turn.started"}, *events, {"type": "turn.completed"}]]
    drive = run.make_cadence_drive(
        store, "beta", "codex", session.SessionState(cli="codex"), ["codex"], clock=lambda: 0.0, render=False,
        agenttalk_preflight=lambda: None, spawn=lambda _argv, _stdin: list(stream),
    )  # fmt: skip
    assert drive({"agent": "beta"}, [{"type": "dead_letter", "key": "dl:1"}]) is clean
