"""#1299: how the wrapper judges what the REAL commands print when they refuse. A changed sentence fails here."""

from __future__ import annotations

from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import run
from test_1257_refused_send_checked_seat import _cli

# What the wrapper may conclude: REFUSED (nothing was written, try again), one of the #1257 kinds (the same, and the
# next turn is told why), or UNKNOWN (something may have been written).
REFUSED, UNKNOWN = "refused", "unknown"
R, S, E = ["reply", "--from", "beta"], ["send", "--from", "beta", "--to", "alpha"], ["escalate", "--from", "beta"]


def _project(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead", "gone"])
    store.set_operator_facing("lead")
    for kind, number in (("question", "q-1"), ("task", "t-1"), ("review-request", "rv-1"), ("review-request", "rv-2")):
        store.send(sender="lead", recipient="beta", kind=kind, body="x", meta={"request_id": number})
    store.send(sender="lead", recipient="beta", kind="rescind", body="no", meta={"request_id": "rv-2"})
    store.retire_agent("gone")
    return store


def _judged(args: list[str], code: int, text: str) -> str:
    bus = run.classify_bus_execution(f"agenttalk {args[0]}", text, code)
    if bus["kind"] == run.BUS_KIND_SEMANTIC_FAILURE:
        return REFUSED
    assert bus["kind"] == run.BUS_KIND_UNKNOWN_FAILURE, bus
    return bus["refusal"]["kind"] if bus["refusal"] else UNKNOWN


CASES = {
    "wrong request number": ([*R, "--to-request", "nope", "-m", "x"], "unknown_request"),
    "wrong message id": ([*R, "--to-id", "nope", "-m", "x"], REFUSED),
    "nothing to reply to": (["reply", "--from", "alpha", "-m", "x"], REFUSED),
    "cancelled number": ([*R, "--to-request", "rv-2", "--kind", "review-result", "--meta", "status=rejected",
                          "-m", "x"], REFUSED),
    "reply of kind task": ([*R, "--to-request", "q-1", "--kind", "task", "-m", "x"], REFUSED),
    "na with a kind": ([*R, "--to-request", "q-1", "--na", "--kind", "message"], REFUSED),
    "na on a task": ([*R, "--to-request", "t-1", "--na"], REFUSED),
    "task status word": ([*R, "--to-request", "t-1", "--kind", "task-response", "--meta", "status=bogus", "-m", "x"],
                         REFUSED),
    "review status word": ([*R, "--to-request", "rv-1", "--kind", "review-result", "--meta", "status=bogus",
                            "-m", "x"], REFUSED),
    "approval without evidence": ([*R, "--to-request", "rv-1", "--kind", "review-result", "--meta",
                                   "status=approved", "-m", "x"], REFUSED),
    "empty reply": ([*R, "--to-request", "q-1", "-m", ""], "empty_body"),
    "bad meta": ([*R, "--to-request", "q-1", "--meta", "oops", "-m", "x"], "malformed_meta"),
    "bad work tag": ([*R, "--to-request", "q-1", "--meta", "work_round=abc", "-m", "x"], REFUSED),
    "wrong reply option": ([*R, "--nope"], REFUSED),
    "option without value": ([*R, "--to-request"], REFUSED),
    "unknown sender": (["reply", "--from", "zed", "--to-request", "q-1", "-m", "x"], "unknown_recipient"),
    "unknown recipient": (["send", "--from", "beta", "--to", "zed", "-m", "x"], "unknown_recipient"),
    "retired recipient": (["send", "--from", "beta", "--to", "gone", "-m", "x"], REFUSED),
    "retired sender": (["send", "--from", "gone", "--to", "alpha", "-m", "x"], REFUSED),
    "no recipient": (["send", "--from", "beta", "-m", "x"], REFUSED),
    "empty send": ([*S, "-m", ""], "empty_body"),
    "kind not allowed": ([*S, "--kind", "task", "-m", "x"], REFUSED),
    "unknown kind": ([*S, "--kind", "bogus", "-m", "x"], REFUSED),
    "bad new number": ([*S, "--kind", "question", "--meta", "request_id=a b", "-m", "x"], REFUSED),
    "wrong send option": ([*S, "--nope"], REFUSED),
    "empty escalation": ([*E, "-m", ""], "empty_body"),
    "half an origin pair": ([*E, "--origin-request", "q-1", "-m", "x"], REFUSED),
    "wrong escalate option": ([*E, "--nope"], REFUSED),
    # Left unknown on purpose: the same words can also follow a write.
    "unreadable file": ([*R, "--to-request", "q-1", "--file", "no-such-file"], UNKNOWN),
    "conflicting work tags": ([*R, "--to-request", "q-1", "--meta", "work_round=1", "--meta", "work_round=2",
                               "-m", "x"], UNKNOWN),
}


@pytest.mark.parametrize("case", CASES)
def test_a_real_refusal_writes_nothing_and_is_judged(tmp_path, monkeypatch, case):
    monkeypatch.delenv("AGENTTALK_SELF", raising=False)
    monkeypatch.delenv("AGENTTALK_PEER", raising=False)
    args, expected = CASES[case]
    store = _project(tmp_path)
    before = len(list(store.messages_dir.glob("*.json")))

    code, text = _cli(tmp_path, args)

    assert code in (2, 3) and len(list(store.messages_dir.glob("*.json"))) == before, text
    assert _judged(args, code, text) == expected, text


@pytest.mark.parametrize("words", ["signing", "hmac", "unknown request id", "retired recipient", "recipient domain"])
@pytest.mark.parametrize("args", [[*R, "--to-request", "q-1", "-m", "x"], [*S, "-m", "x"], [*E, "-m", "x"]],
                         ids=["reply", "send", "escalate"])
def test_a_failure_after_the_write_is_never_a_refusal(tmp_path, monkeypatch, args, words):
    store = _project(tmp_path)
    before = len(list(store.messages_dir.glob("*.json")))

    def fails(*_args, **_kwargs):
        raise OSError(f"cannot print ({words})")

    monkeypatch.setattr(cli, "render", fails)
    code, text = _cli(tmp_path, args)

    assert code == 2 and len(list(store.messages_dir.glob("*.json"))) == before + 1, text
    assert _judged(args, code, text) == UNKNOWN, text


def test_an_unusable_signing_key_is_left_unknown(tmp_path, monkeypatch):
    store = _project(tmp_path)
    key = tmp_path / "key"
    key.write_text("", encoding="utf-8")
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(key))
    before = len(list(store.messages_dir.glob("*.json")))

    code, text = _cli(tmp_path, [*S, "-m", "x"])

    assert code == 2 and len(list(store.messages_dir.glob("*.json"))) == before, text
    assert _judged(S, code, text) == UNKNOWN, text


@pytest.mark.parametrize("case", ["wrong message id", "retired recipient", "review status word"])
def test_exit_status_one_is_not_enough(tmp_path, case):
    """Exit status 1 counts only for the one recorded Windows call; a bare line with 1 stays unknown."""
    args, _ = CASES[case]
    _project(tmp_path)

    _, text = _cli(tmp_path, args)

    assert _judged(args, 1, text) == UNKNOWN, text


REFUSAL = "agenttalk send: --kind task is not allowed here"
USAGE = "usage: agenttalk send [-h] agenttalk send: error: unrecognized arguments: --nope"
WINDOWS = '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command '
CALL = "agenttalk send --from beta --to lead -m x"
LINES = {
    "windows one": WINDOWS + "'" + CALL + "'",
    "windows two": WINDOWS + "'" + CALL + "; " + CALL + "'",
    "windows other": WINDOWS + "'" + CALL + " 2>$null'",
    "linux one": "/bin/bash -lc '" + CALL + "'",
    "linux two": "/bin/bash -lc '" + CALL + "; " + CALL + "'",
    "linux other": "/bin/bash -lc '" + CALL + " 2>/dev/null'",
}


@pytest.mark.parametrize("output", [REFUSAL, USAGE, "agenttalk send: cannot print (signing)"],
                         ids=["refusal", "usage", "after-a-write"])
@pytest.mark.parametrize("code", [1, 2, 3])
@pytest.mark.parametrize("line", LINES)
def test_only_surely_one_command_can_say_that_nothing_was_sent(line, code, output):
    bus = run.classify_bus_execution(LINES[line], output, code)
    judged = bus["kind"] == run.BUS_KIND_SEMANTIC_FAILURE
    one = line.endswith("one")
    # The usage message is argparse's own, known by its words; the list's sentences also need the refusing status.
    status = output == USAGE or (output == REFUSAL and (code in (2, 3) or line == "windows one"))
    assert judged is (one and status), bus


JOINED = {   # (script, is one command): one trailing 2>&1 only joins the two outputs
    "joined": (CALL + " 2>&1", True),
    "no space": (CALL + "2>&1", True),
    "quoted text": ('agenttalk send --from beta --to lead -m "text 2>&1"', True),
    "first of two": (CALL + "; " + CALL + " 2>&1", False),
    "then another": (CALL + " 2>&1; " + CALL, False),
    "piped": (CALL + " 2>&1 | head", False),
    "twice": (CALL + " 2>&1 2>&1", False),
    "to a file": (CALL + " > out.txt 2>&1", False),
    "discarded": (CALL + " 2>/dev/null", False),
}


@pytest.mark.parametrize("wrapper", [WINDOWS, "/bin/bash -lc "], ids=["windows", "linux"])
@pytest.mark.parametrize("case", JOINED)
def test_one_trailing_output_join_is_still_one_command(case, wrapper):
    script, one = JOINED[case]
    bus = run.classify_bus_execution(wrapper + "'" + script + "'", REFUSAL, 1 if wrapper == WINDOWS else 2)

    assert (bus["kind"] == run.BUS_KIND_SEMANTIC_FAILURE) is one, bus
    if wrapper == WINDOWS:   # the one function the launcher uses as well
        assert run._is_one_agenttalk_call(wrapper + "'" + script + "'") is one


PLAIN = ["& $env:AGENTTALK_PY", "& ${env:AGENTTALK_PY}"]
GLUED = ["& $env:AGENTTALK_PY.exe", "& $env:AGENTTALK_PYX", "& ${env:AGENTTALK_PY}.exe", "& ${env:AGENTTALK_PYX}",
         "& ${env:AGENTTALK_PY}X", "$env:AGENTTALK_PY", "${env:AGENTTALK_PY}", "& $env:PYTHON", "& $AGENTTALK_PY",
         "& $($env:AGENTTALK_PY)"]


@pytest.mark.parametrize("program", PLAIN)
@pytest.mark.parametrize("isolated", ["", "-I "], ids=["plain", "isolated"])
@pytest.mark.parametrize("join", ["", " 2>&1"], ids=["bare", "joined"])
def test_the_plain_interpreter_variable_is_one_command(program, isolated, join):
    call = program + " " + isolated + "-m agenttalk send --from beta --to lead -m hi"
    seconds = [call + "; whoami", call + " | head", call + "\nwhoami", "$(" + call + ")", call + " -m $(whoami)",
               call + ' -m "$(whoami)"']

    assert run._is_one_agenttalk_call(WINDOWS + "'" + call + join + "'") is True
    for script in seconds:
        assert run._is_one_agenttalk_call(WINDOWS + "'" + script + join + "'") is False, script


@pytest.mark.parametrize("program", GLUED)
def test_only_the_exact_variable_with_the_call_sign_is_the_program(program):
    script = program + " -m agenttalk send --from beta --to lead -m hi"

    assert run._is_one_agenttalk_call(WINDOWS + "'" + script + "'") is False


def test_a_line_not_proven_to_be_one_command_gets_no_refusal_words():
    """The one-call rule gives no answer for these, so nothing says "nothing was sent": bash's ``${X@P}`` can run a
    command held in X, and a Claude tool result proves nothing about its line, however plain it looks."""
    claude = {"type": "user"}
    for command, event in [
        ("agenttalk send -m ${X@P}", {}),
        ("agenttalk send -m ${X@P}", claude),
        (["bash", "-lc", "agenttalk send -m ${X@P}"], {}),
        (CALL, claude),
    ]:
        result = run.classify_bus_execution(command, REFUSAL, 2, event)

        assert result["kind"] == run.BUS_KIND_UNKNOWN_FAILURE and result.get("refusal") is None, (command, result)
