"""#1288: Codex on Windows runs each command through PowerShell, which passes on 1 for agenttalk's status 2.

The events below are recorded ones (codex exec --json, Codex 0.177.4 on Windows): command, status, exit status and
the first line of the output.
"""
# ruff: noqa: E501 - the recorded lines stay whole

import json
import shlex

import pytest

from agenttalk.store import Store
from agenttalk.wrapper import claude_adapter, loop, run, session

WRONG_OPTION = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk send --from worker --to liaison --nope -m x\'',
    'failed', 1,
    'usage: agenttalk [-h] [--version] [--root ROOT]\r\n',
)

UNKNOWN_RECIPIENT = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk send --from worker --to nobody -m x\'',
    'failed', 1,
    "agenttalk: peer agent 'nobody' is not in the project roster ['liaison', 'other', 'worker'].\r\n",
)

NO_RECIPIENT = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk send --from worker -m x\'',
    'failed', 1,
    'agenttalk: no peer identity: pass --to or set AGENTTALK_PEER in this terminal\r\n',
)

MISSING_FILE = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk send --from worker --to liaison --file nofile.md\'',
    'failed', 1,
    "agenttalk: [Errno 2] No such file or directory: 'nofile.md'\r\n",
)

UNKNOWN_NUMBER = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk reply --from worker --to-request zz-999 -m x\'',
    'failed', 1,
    'agenttalk reply: --to-request zz-999: no validated message addressed to worker carries that request_id.\r\n',
)

ANSWERED_QUOTED_SIGNS = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk relay operator-answer --from liaison --to-request esc-1 --to-id 20261224-035502-773919-pbMF -m \'"\'yes; go | stop\'"',
    'failed', 1,
    'agenttalk relay operator-answer: question 20261224-035502-773919-pbMF was already answered; nothing was sent.\r\n',
)

ANSWERED = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk relay operator-answer --from liaison --to-request esc-2 --to-id 20261224-035504-335871-nyBE -m x\'',
    'failed', 1,
    'agenttalk relay operator-answer: question 20261224-035504-335871-nyBE was already answered; nothing was sent.\r\n',
)

BUSY_STORE = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk --root busy send --from worker --to liaison -m x\'',
    'failed', 1,
    'agenttalk: could not acquire the generation guard for retirement/message publication at D:\\work\\busy\\.agenttalk\\.retirement.generation after waiting 10.0 s; waited 20.0 seconds in 2 tries; no other sender got through; nothing moved for 20 seconds; nothing was published. Send it again.\r\n',
)

TWO_COMMANDS = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk relay operator-answer --from liaison --to-request esc-3 --to-id 20261224-035504-537070-UKiB -m x; & "$env:AGENTTALK_PY" -m agenttalk send --from worker --to liaison -m x\'',
    'completed', 0,
    'agenttalk relay operator-answer: question 20261224-035504-537070-UKiB was already answered; nothing was sent.\r\n',
)

GOOD = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk send --from worker --to liaison -m hello\'',
    'completed', 0,
    '========================================================================\r\n',
)

# Recorded with codex-cli 0.163.0 (codex exec --json on Windows, the maintainers' F2): the PowerShell form is quoted
# the Unix way, so 'a; b' is one quoted message. Its store was not initialised, hence the output.
QUOTED_SEMICOLON_REPLY = (
    '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'& "$env:AGENTTALK_PY" -m agenttalk reply --to-request rq-f2-none -m \'"\'a; b\'"',
    'failed', 1,
    'agenttalk: not initialized at D:\\work\\f2probe\r\n',
)

PWSH = ANSWERED[0].split(" -Command ")[0]


def _classify(event):
    command, status, code, output = event
    return run.classify_bus_execution(command, output, code, {"item": {"status": status, "exit_code": code}})


def _recorded_form(script):
    return f"{PWSH} -Command {shlex.quote(script)}"


def test_windows_powershell_exe_recognises_a_single_call():
    command = _recorded_form(CALL + "send --from worker --to nobody -m x").replace("pwsh.exe", "powershell.exe")
    assert run._is_one_agenttalk_call(command) is True
    assert _classify((command, "failed", 1, UNKNOWN_RECIPIENT[3]))["refusal"]["kind"] == "unknown_recipient"


def test_curly_quote_in_program_path_is_not_a_single_call():
    script = '& "C:\\x\u201d; agenttalk send --to alpha -m x #\\python.exe" -m agenttalk send --to alpha -m x'
    command = _recorded_form(script)
    assert run._is_one_agenttalk_call(command) is not True
    assert _classify((command, "failed", 1, UNKNOWN_RECIPIENT[3])).get("refusal") is None


def _drive(tmp_path, event):
    command, status, code, output = event
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    item = {"type": "command_execution", "command": command, "exit_code": code, "status": status,
            "aggregated_output": output}
    stream = [json.dumps(e) for e in ({"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
                                      {"type": "item.completed", "item": item}, {"type": "turn.completed"})]
    drive = run.make_drive(store, "beta", "codex", session.SessionState(cli="codex"),
                           ["codex"], spawn=lambda _a, _i: stream, clock=lambda: 0.0, render=False)
    return drive({"from": "alpha", "kind": "message", "body": "x",
                  "correlation_id": None, "request_id": None, "broadcast_id": None})


@pytest.mark.parametrize("event,kind", [(UNKNOWN_RECIPIENT, "unknown_recipient"), (UNKNOWN_NUMBER, "unknown_request")])
def test_recorded_refusal_reaches_the_next_turn(tmp_path, event, kind):
    result = _drive(tmp_path, event)
    assert loop._refused_write(result)["kind"] == kind


@pytest.mark.parametrize("event", [ANSWERED, ANSWERED_QUOTED_SIGNS])
def test_recorded_already_answered_ends_the_turn(tmp_path, event):
    assert _classify(event)["subtype"] == "operator_question_settled"
    assert _drive(tmp_path, event).ok is True


@pytest.mark.parametrize("event", [WRONG_OPTION, NO_RECIPIENT, MISSING_FILE, BUSY_STORE])
def test_recorded_failure_that_is_no_known_refusal(event):
    result = _classify(event)
    assert result["kind"] != run.BUS_KIND_OK_OR_NO_SIGNAL
    assert result.get("refusal") is None


@pytest.mark.parametrize("event", [TWO_COMMANDS, GOOD])
def test_recorded_successful_line_is_no_failure(event):
    assert _classify(event)["subtype"] == "no_failed_execution_signal"


def test_recorded_reply_with_a_quoted_semicolon_is_one_call(tmp_path):
    """F2: one call, so its known refusal (status 1 from PowerShell) reaches the next turn (#1257, #1288)."""
    command = QUOTED_SEMICOLON_REPLY[0]
    assert run._is_one_agenttalk_call(command) is True
    assert _classify(QUOTED_SEMICOLON_REPLY).get("refusal") is None  # not initialised: no known refusal
    refused = (command, "failed", 1, UNKNOWN_NUMBER[3].replace("zz-999", "rq-f2-none"))
    assert _classify(refused)["refusal"]["kind"] == "unknown_request"
    assert loop._refused_write(_drive(tmp_path, refused))["kind"] == "unknown_request"


@pytest.mark.parametrize("output", [
    "Traceback (most recent call last):\n  File \"x\", line 1\n",
    "agenttalk: [Errno 28] No space left on device\n",
    "agenttalk: [WinError 5] Access is denied\n",
    "C:\\Python\\python.exe: No module named agenttalk\n",
    "agenttalk: something else: peer agent 'x' is not in the project roster [\n",
    "",
])
def test_other_failures_are_never_a_refusal(output):
    assert _classify((UNKNOWN_RECIPIENT[0], "failed", 1, output)).get("refusal") is None


ANSWER = '& "$env:AGENTTALK_PY" -m agenttalk relay operator-answer --from liaison --to-request esc-1 -m '


@pytest.mark.parametrize("script", [
    ANSWER + "x; exit 1",
    ANSWER + "x | Out-Null",
    ANSWER + "'x'; exit 1",
    ANSWER + '"it\'s"; exit \'1\'',
    ANSWER + '"$(exit 1)"',
    ANSWER + "x # it's\nexit 1 # '",
    ANSWER + "'x\u2019; exit 1 #'",
    ANSWER + "'x\u2019; exit 1; \u2018'",
    ANSWER + "x\nexit 1",
])
def test_more_than_one_command_does_not_end_the_turn(script):
    result = _classify((_recorded_form(script), "failed", 1, ANSWERED[3]))
    assert result["subtype"] != "operator_question_settled"


@pytest.mark.parametrize("command", [
    "agenttalk relay operator-answer --to-request esc-1 -m x",
    "/bin/bash -lc 'agenttalk relay operator-answer --to-request esc-1 -m x'",
])
def test_status_1_outside_powershell_changes_nothing(command):
    assert _classify((command, "failed", 1, ANSWERED[3]))["subtype"] != "operator_question_settled"
    reply = command.replace("relay operator-answer", "reply")
    assert _classify((reply, "failed", 1, UNKNOWN_NUMBER[3])).get("refusal") is None


# 32 call shapes seen in our Codex seats' session logs in December 2026, with stand-in values.
SEEN_FORMS = [
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta \'k=v\' --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --meta "prefix$var" --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --meta "prefix$var" --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta "prefix$var" --meta k=v --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta "prefix$var" --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta k=v --meta \'k=v\' --meta \'k=v\' --meta \'prefix$var\' --file \'$var\'',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta "prefix$var" --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --meta k=v --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --meta \'k=v\' --meta \'k=v\' --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta k=v --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --meta \'k=v\' --meta \'k=v\' --meta \'k=v\' --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta \'k=v\' --meta \'k=v\' --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --file "$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta k=v --meta k=v --meta k=v --meta k=v --meta \'k=v\' --meta k=v --meta k=v --meta k=v --file \'$var\'',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --file \'$var\'',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind note --subject \'SAFE\' -m \'SAFE\'',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind note --subject \'SAFE\' -m \'prefix$var\'',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind question --subject \'SAFE\' -m \'SAFE\'',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind note -m "SAFE"',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind note -m "prefix$var"',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind question --meta k=v -m "SAFE"',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind question -m "SAFE" --meta k=v',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind question --subject "SAFE" --meta k=v --meta k=v -m "SAFE"',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind note --subject "SAFE" --meta k=v -m "SAFE"',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind note --subject "SAFE" --meta k=v --meta k=v -m "SAFE"',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind note --subject "SAFE" --meta k=v --meta k=v --meta k=v --meta k=v -m "SAFE"',
    '& "$env:AGENTTALK_PY" -m agenttalk send --from beta --to alpha --kind question --subject "SAFE" --file sample.md',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v -m \'SAFE\'',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v -m \'SAFE\'',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v -m \'SAFE\'',
    '& "$env:AGENTTALK_PY" -m agenttalk reply --from beta --to-request q1 --kind task-response --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta k=v --meta prefix$var -m \'prefix$var\'',
]
CALL = '& "$env:AGENTTALK_PY" -m agenttalk '
SEND = CALL + "send --from beta --to alpha -m x"
REPLY = CALL + "reply --from beta --to-request q1 -m x"


@pytest.mark.parametrize("script", SEEN_FORMS + [
    CALL + "send --from beta --to alpha -m @'\nfirst; line | two\n'@",
    CALL + 'send --from beta --to $target -m $body',
    CALL + "send --from beta --to alpha --file 'a;b.md'",
    CALL + "send --from beta --to alpha -m 'a && b || c {d}'",
    CALL + "send --from beta --to alpha -m 'see #1'",
    CALL + "send --from beta --to alpha -m @'\nit's\n'@",
])
def test_one_command(script):
    assert run._is_one_agenttalk_call(_recorded_form(script)) is True


@pytest.mark.parametrize("script", [
    REPLY + "; " + REPLY,
    REPLY + "\n" + REPLY,
    SEND + "; " + CALL + "check --for beta --epoch --gates",
    SEND + " && " + REPLY,
    SEND + " || " + REPLY,
    "foreach ($t in 'alpha','other') { " + SEND + " }",
    "foreach ($t in 'alpha','other') { agenttalk send --from beta --to $t -m x }",
    "$body=@'\nx\n'@\n" + CALL + "send --from beta --to alpha -m $body",
])
def test_not_surely_one_command(script):
    assert run._is_one_agenttalk_call(_recorded_form(script)) is False


@pytest.mark.parametrize("command,one", [
    ("agenttalk send --to alpha -m x", True),
    ("/bin/bash -lc 'agenttalk send --to alpha -m x'", True),
    ("/bin/bash -lc 'agenttalk send -m x; agenttalk send -m y'", False),
    # these two were unknown: no shell reads a plain argument list, so each is one call (a ; in it is plain text)
    (["agenttalk", "send", "--to", "alpha", "-m", "x"], True),
    (["agenttalk", "send", "--to", "alpha", "-m", "x;y"], True),
    (["pwsh", "-Command", SEND + "; " + SEND], None),
])
def test_one_command_outside_the_recorded_windows_form(command, one):
    assert run._is_one_agenttalk_call(command) is one


SIGN = CALL + "reply --from beta --to-request q1 -m "


@pytest.mark.parametrize("script,one", [
    (CALL + "reply --subject 'fix for #1282' --file a.md", True),
    ("agenttalk reply -m 'a' # don't; agenttalk reply -m 'b'", False),
    ("agenttalk reply -m 'a' # x\nagenttalk reply -m 'b'", False),
    ("agenttalk reply -m \"#1 it's; ok\" --to-id 5", True),
    ("agenttalk reply -m 'it''s #1' --to-id 5", True),
    ("agenttalk reply -m \"a `\" # b\" ; agenttalk reply -m 'c'", False),
    (SIGN + "'x' # it's", False),
    (SIGN + "'x' # ; " + SEND, False),
    (SIGN + '"a `" #1"', False),
])
def test_number_sign_inside_and_outside_quoted_text(script, one):
    assert run._is_one_agenttalk_call(_recorded_form(script)) is one


# Each of these runs two commands in PowerShell 7, checked once with a stand-in program.
@pytest.mark.parametrize("script", [
    SIGN + '"\'`n"; ' + SEND.replace("-m x", "-m 'y'"),
    SIGN + '"\'$(1)"; ' + SEND.replace("-m x", "-m 'y'"),
    SIGN + "x --% '\n" + SEND.replace("-m x", "-m 'y'"),
    SIGN + "x --% '\n" + SEND + " --% '",
])
def test_two_commands_hidden_from_the_quoted_text(script):
    assert run._is_one_agenttalk_call(_recorded_form(script)) is False


PYTHON = r"C:\Program Files\Python314\python.exe"
SHORT = r"C:\Python314\python.exe"


@pytest.mark.parametrize("script", [
    "agenttalk send --to alpha -m x",
    "agenttalk --root D:\\work send --to alpha -m x",
    '& "$env:AGENTTALK_PY" -I -m agenttalk reply --to-request q1 -m x',
    f'& "{PYTHON}" -m agenttalk send --to alpha -m x',
    f"& '{PYTHON}' -I -m agenttalk --root 'D:\\a b' send --to alpha -m x",
    f"{SHORT} -m agenttalk send --to alpha -m x",
    f"& {SHORT} -m agenttalk send --to alpha -m x",
    CALL + "send --to alpha --subject 'fix for #1282' -m 'a; b'",
    CALL + "send --to alpha -m @'\nfirst; line\n'@ --meta k=v",
])
def test_known_safe_shape(script):
    assert run._is_one_agenttalk_call(_recorded_form(script)) is True


@pytest.mark.parametrize("script", [
    SEND + " (. $env:AGENTTALK_PY y)",
    SEND + " @(agenttalk send y)",
    "iex 'agenttalk send a; agenttalk send b'",
    "pwsh -c 'agenttalk send a; agenttalk send b'",
    "cmd /c 'agenttalk send a & agenttalk send b'",
    SEND + " --% x",
    SEND + "\n" + SEND,
    CALL + "send -m @'\nx\r'@; agenttalk send y\n'@",
    CALL + "send -m @'\nx\n\u2019@; agenttalk send y\n'@",
    CALL + 'send -m @"\nx\n"@',
    "python -m agenttalk send --to alpha -m x",
    "ls",
])
def test_any_other_shape_is_not_one_call(script):
    assert run._is_one_agenttalk_call(_recorded_form(script)) is False


def test_a_line_that_is_no_agenttalk_call_outside_the_windows_form():
    assert run._is_one_agenttalk_call("ls -l") is None


R5_UNKNOWN = UNKNOWN_RECIPIENT[3]
R5_DISK_FULL = "agenttalk: [Errno 28] No space left on device\n"
R5_SEND = CALL + "send --from worker --to nobody -m x"
R5_RELAY = "agenttalk relay operator-answer --from liaison --to-request esc-2 -m x"


def classify(command, output, exit_code, raw=None):
    return run.classify_bus_execution(command, output, exit_code, raw)


@pytest.mark.parametrize("exit_code", [1, 2])
def test_two_windows_sends_do_not_create_a_known_refusal(exit_code):
    command = _recorded_form(R5_SEND + "; " + CALL + "send --from worker --to liaison -m y")
    result = classify(command, R5_UNKNOWN + R5_DISK_FULL, exit_code)
    assert result.get("refusal") is None


@pytest.mark.parametrize("exit_code,settled", [(1, False), (2, True)])
def test_unix_powershell_relay_keeps_the_base_result(exit_code, settled):
    command = "/usr/bin/pwsh -Command " + shlex.quote(R5_RELAY)
    result = classify(command, ANSWERED[3], exit_code)
    assert (result["subtype"] == "operator_question_settled") is settled


@pytest.mark.parametrize(
    "command,one",
    [
        ("agenttalk send --from worker --to nobody -m x", True),
        ("/usr/bin/pwsh -Command 'agenttalk send --from worker --to nobody -m x'", True),
        # unknown before: no shell reads a plain argument list, so it is one call (#1257 keeps its second turn)
        (["agenttalk", "send", "--from", "worker", "--to", "nobody", "-m", "x"], True),
    ],
)
def test_non_windows_forms_can_prove_one_call(command, one):
    assert run._is_one_agenttalk_call(command) is one


def test_direct_refusal_and_relay_keep_base_results():
    assert classify("agenttalk send --to nobody -m x", R5_UNKNOWN, 1).get("refusal") is None
    assert classify("agenttalk send --to nobody -m x", R5_UNKNOWN, 2)["refusal"]["kind"] == "unknown_recipient"
    assert classify(R5_RELAY, ANSWERED[3], 2)["subtype"] == "operator_question_settled"


def test_claude_tool_result_keeps_base_result():
    raw = {"type": "user", "message": {"content": [{"type": "tool_result", "content": R5_UNKNOWN, "is_error": True}]}}
    [event] = claude_adapter.map_event(raw)
    assert classify(event.tool, event.text, event.exit_code, event.raw)["subtype"] == "out_of_scope"
    # Even if another caller supplies a Windows-looking command with a Claude event, it is not a Codex event.
    assert classify(_recorded_form(R5_SEND), R5_UNKNOWN, 1, event.raw).get("refusal") is None
    assert classify(_recorded_form(R5_RELAY), ANSWERED[3], 1, event.raw)["subtype"] != "operator_question_settled"


def test_windows_helper_is_yes_or_no_only_for_recorded_form():
    assert run._is_one_agenttalk_call(_recorded_form(R5_SEND)) is True
    assert run._is_one_agenttalk_call(_recorded_form(R5_SEND + "; " + R5_SEND)) is False
