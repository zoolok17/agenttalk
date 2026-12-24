"""A no-write refusal needs evidence that exactly one command ran."""

import shlex

import pytest

from agenttalk.wrapper import run


@pytest.mark.parametrize("form", ["recorded", "other-pwsh", "other-case", "unix-pwsh",
                                  "bash", "sh", "list", "sh-list", "bare"])
@pytest.mark.parametrize("shape", ["one", "python", "quoted", "quoted-double", "semicolon", "and", "cd", "redirect",
                                   "newline", "trailing-newline", "substitution", "backtick", "variable",
                                   "wildcard", "heredoc", "eval", "env", "alias"])
@pytest.mark.parametrize("exit_code", [1, 2])
@pytest.mark.parametrize("kind,output", [
    ("unknown_request",
     "agenttalk reply: --to-request r: no validated message addressed to a carries that request_id."),
    ("several_askers", "agenttalk reply: --to-request r: 2 agents asked the operator under this number."),
])
def test_refusal_requires_one_proven_call(form, shape, exit_code, kind, output):
    call = "agenttalk reply --to-request r -m "
    scripts = {
        "one": call + "hello",
        "python": "python3 -m " + call + "hello",
        "quoted": call + "'a ; & | > b'",
        "quoted-double": call + '"a ; & | > b"',
        "semicolon": call + "hello; " + call + "again",
        "and": call + "hello && " + call + "again",
        "cd": "cd /tmp; " + call + "hello",
        "redirect": call + "hello > output.txt",
        "newline": call + "hello\n" + call + "again",
        "trailing-newline": call + "hello\n",
        "substitution": call + '"$(echo hello)"',
        "backtick": call + '"`echo hello`"',
        "variable": "$command reply --to-request r -m hello",
        "wildcard": call + "*",
        "heredoc": call + "hello << END\nanswer\nEND",
        "eval": "eval '" + call + "hello'",
        "env": "env X=y " + call + "hello",
        "alias": "at reply --to-request r -m hello",
    }
    script = scripts[shape]
    if form == "recorded":
        command = '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -Command ' + shlex.quote(script)
    elif form == "other-pwsh":
        command = '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -NoProfile -Command ' + shlex.quote(script)
    elif form == "other-case":
        command = '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -command ' + shlex.quote(script)
    elif form == "unix-pwsh":
        command = "/usr/bin/pwsh -Command " + shlex.quote(script)
    elif form == "bash":
        command = "/bin/bash -lc " + shlex.quote(script)
    elif form == "sh":
        command = "sh -c " + shlex.quote(script)
    elif form == "list":
        command = ["bash", "-lc", script]
    elif form == "sh-list":
        command = ["sh", "-c", script]
    else:
        command = script
    result = run.classify_bus_execution(command, output, exit_code)
    pwsh_forms = ("recorded", "other-pwsh", "other-case", "unix-pwsh")
    single = shape in ("one", "quoted", "quoted-double") or (shape == "python" and form not in pwsh_forms)
    expected = single and (exit_code == 2 or form == "recorded")
    assert (run._is_one_agenttalk_call(command) is True) == single
    assert (result.get("refusal") or {}).get("kind") == (kind if expected else None)
    assert result["kind"] != run.BUS_KIND_OK_OR_NO_SIGNAL
    def send(text):
        return text.replace("agenttalk reply", "agenttalk send")
    send_command = [send(part) for part in command] if isinstance(command, list) else send(command)
    send_result = run.classify_bus_execution(send_command, "agenttalk send: empty body (use -m TEXT)", exit_code)
    assert (send_result.get("refusal") or {}).get("kind") == ("empty_body" if expected else None)
    assert send_result["kind"] != run.BUS_KIND_OK_OR_NO_SIGNAL
    def relay(text):
        return text.replace("agenttalk reply", "agenttalk relay operator-answer")
    relay_command = [relay(part) for part in command] if isinstance(command, list) else relay(command)
    settled = run.classify_bus_execution(
        relay_command,
        "agenttalk relay operator-answer: question q was already answered; nothing was sent.\n",
        exit_code,
    )
    assert (settled["subtype"] == "operator_question_settled") == expected
