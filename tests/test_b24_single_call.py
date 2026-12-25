"""A no-write refusal needs evidence that exactly one command ran."""

import shlex

import pytest

from agenttalk.wrapper import run


@pytest.mark.parametrize("form", ["recorded", "other-pwsh", "other-case", "unix-pwsh",
                                  "bash", "sh", "list", "sh-list", "bare"])
@pytest.mark.parametrize("shape", ["one", "python", "quoted", "quoted-double", "semicolon", "and", "cd", "redirect",
                                   "newline", "trailing-newline", "substitution", "backtick", "variable",
                                   "wildcard", "heredoc", "eval", "env", "alias", "agenttalk-py",
                                   "agenttalk-py-isolated", "other-variable-py", "single-quoted-dollar",
                                   "here-string-quote", "escaped-double-quote"])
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
        "agenttalk-py": '"$AGENTTALK_PY" -m ' + call + "hello",  # the skills' form for Linux and macOS
        "agenttalk-py-isolated": '"$AGENTTALK_PY" -I -m ' + call + "hello",
        "other-variable-py": '"$OTHER_PY" -m ' + call + "hello",  # only that one name may be the program
        "single-quoted-dollar": call + "'costs $5 and `date`'",  # plain text inside single quotes in bash and sh
        # one call for PowerShell, two for bash and sh: @' is a plain single quote there, and \" does not end "..."
        "here-string-quote": call + "@'\nfirst'; " + call + "'\n'@",
        "escaped-double-quote": call + '"x\\" "; ' + call + '" "y\\"',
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
    posix_single = ("python", "agenttalk-py", "agenttalk-py-isolated")
    # single-quoted-dollar: $ and a backtick inside single quotes are plain text in PowerShell too
    single = shape in ("one", "quoted", "quoted-double", "single-quoted-dollar") or (
        shape in posix_single and form not in pwsh_forms) or (
        shape in ("here-string-quote", "escaped-double-quote") and form in pwsh_forms)
    # no agenttalk command found in the line: out of scope, the same as 0.108.0 (the turn is not stopped here)
    # escaped-double-quote: the verb parser reads its quotes the POSIX way in every form and finds no agenttalk verb
    no_verb = shape in ("cd", "variable", "eval", "env", "alias", "other-variable-py", "escaped-double-quote")
    expected = single and not no_verb and (exit_code == 2 or form == "recorded")
    assert (run._is_one_agenttalk_call(command) is True) == single
    assert (result.get("refusal") or {}).get("kind") == (kind if expected else None)
    assert (result["subtype"] == "out_of_scope") == no_verb
    def send(text):
        return text.replace("agenttalk reply", "agenttalk send")
    send_command = [send(part) for part in command] if isinstance(command, list) else send(command)
    send_result = run.classify_bus_execution(send_command, "agenttalk send: empty body (use -m TEXT)", exit_code)
    assert (send_result.get("refusal") or {}).get("kind") == ("empty_body" if expected else None)
    assert (send_result["subtype"] == "out_of_scope") == no_verb
    def relay(text):
        return text.replace("agenttalk reply", "agenttalk relay operator-answer")
    relay_command = [relay(part) for part in command] if isinstance(command, list) else relay(command)
    settled = run.classify_bus_execution(
        relay_command,
        "agenttalk relay operator-answer: question q was already answered; nothing was sent.\n",
        exit_code,
    )
    assert (settled["subtype"] == "operator_question_settled") == expected


PS = '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -Command '
REPLY = "agenttalk reply --to-request r -m hello"


@pytest.mark.parametrize("exit_code", [1, 2])
@pytest.mark.parametrize("command", [
    "/bin/bash -lc " + shlex.quote("cd proj; " + REPLY),
    PS + shlex.quote("Set-Location C:\\proj; & 'C:\\Python\\python.exe' -m " + REPLY),
    "/bin/bash -lc " + shlex.quote("cd /proj && " + REPLY),
    "/bin/bash -lc " + shlex.quote("export A=1; " + REPLY),
    "/bin/bash -lc " + shlex.quote("cat old-output.txt"),
    PS + shlex.quote("Get-Content old-output.txt; exit 1"),
], ids=["cd-semicolon", "set-location", "cd-and", "export", "cat-log", "get-content-log"])
def test_everyday_lines_stay_as_in_0_108_0(command, exit_code):
    """A line that is not one agenttalk call, or no write at all, printing a known refusal: out of scope, as in
    0.108.0. A refused reply behind cd still passes the turn here; that old gap has its own issue."""
    output = "agenttalk reply: --to-request r: no validated message addressed to a carries that request_id."
    result = run.classify_bus_execution(command, output, exit_code)
    assert (result["kind"], result["subtype"], result.get("refusal")) == (run.BUS_KIND_OK_OR_NO_SIGNAL, "out_of_scope",
                                                                          None)


@pytest.mark.parametrize("command", [
    ["agenttalk", "send", "--from", "worker", "--to", "nobody", "-m", "x; y"],
    ["python3", "-m", "agenttalk", "send", "--from", "worker", "--to", "nobody", "-m", "x"],
    ["/usr/bin/python3", "-I", "-m", "agenttalk", "send", "--from", "worker", "--to", "nobody", "-m", "x"],
    ["C:\\Python\\python.exe", "-m", "agenttalk", "send", "--from", "worker", "--to", "nobody", "-m", "x"],
])
def test_a_plain_argument_list_is_one_call(command):
    """No shell reads a recorded argument list, so it is one call and an honest refused send keeps its second turn."""
    assert run._is_one_agenttalk_call(command) is True
    output = "agenttalk: peer agent 'nobody' is not in the project roster ['liaison', 'worker'].\n"
    assert (run.classify_bus_execution(command, output, 2).get("refusal") or {}).get("kind") == "unknown_recipient"
    assert run.classify_bus_execution(command, output, 1).get("refusal") is None


@pytest.mark.parametrize("command", [["git", "status"], ["python3", "-c", "print(1)"], ["python3", "-m", "pip"]])
def test_a_plain_argument_list_of_another_program_stays_unknown(command):
    assert run._is_one_agenttalk_call(command) is None


PS_CALL = "agenttalk reply --to-request r -m "
HARMLESS = {  # one call in PowerShell: $( ) and backticks are plain text inside single quotes (counted on 65863767)
    "single-quoted-backtick": PS_CALL + "'use `x`'",
    "single-quoted-subexpression": PS_CALL + "'cost $(5)'",
    "single-quoted-here-string": PS_CALL + "@'\nuse `x` and $(5)\n'@",
    "meta-and-backtick-message": "agenttalk reply --to-request r --meta k=v -m 'see `a.py`; ok'",
    "file-name-with-backtick": "agenttalk reply --to-request r --file 'notes`1.md'",
}
DANGEROUS = {  # not provably one call: _ONE_PS_CALL alone refuses each of them
    "double-quoted-subexpression": PS_CALL + '"$(agenttalk send -m x)"',
    "double-quoted-backtick": PS_CALL + '"a `n b"',
    "backtick-escaped-quote": PS_CALL + '"x`""; ' + PS_CALL + "y",
    "double-quoted-here-string": PS_CALL + '@"\nhello\n"@',
    "double-quoted-here-string-with-semicolon": PS_CALL + '@"\na; ' + PS_CALL + 'b\n"@',
    "semicolon": PS_CALL + "a; " + PS_CALL + "b",
    "and": PS_CALL + "a && " + PS_CALL + "b",
    "pipe": PS_CALL + "a | " + PS_CALL + "b",
    "double-quoted-subexpression-after-semicolon": PS_CALL + 'a; "$(agenttalk send -m x)"',
    "unquoted-subexpression": PS_CALL + "$(agenttalk send -m x)",
    "backtick-newline-continuation": PS_CALL + "a `\n; " + PS_CALL + "b",
}
PS_FORMS = {
    "recorded": '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -Command ',
    "other-pwsh": '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -NoProfile -Command ',
    "other-case": '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -command ',
    "unix-pwsh": "/usr/bin/pwsh -Command ",
}


@pytest.mark.parametrize("form", list(PS_FORMS))
@pytest.mark.parametrize("shape", list(HARMLESS) + list(DANGEROUS))
def test_powershell_lines_are_judged_by_the_powershell_grammar_alone(form, shape):
    """Each shape was checked against real pwsh 7 with a marker function: a harmless one runs one agenttalk call."""
    one = shape in HARMLESS
    command = PS_FORMS[form] + shlex.quote({**HARMLESS, **DANGEROUS}[shape])
    assert (run._is_one_agenttalk_call(command) is True) == one
    output = "agenttalk reply: --to-request r: no validated message addressed to a carries that request_id."
    for exit_code in (1, 2):
        refusal = (run.classify_bus_execution(command, output, exit_code).get("refusal") or {}).get("kind")
        assert refusal == ("unknown_request" if one and (exit_code == 2 or form == "recorded") else None)
