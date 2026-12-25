"""#1319 and #1320: an answer by the request number alone, while one agent has two questions open under it.

``relay operator-answer`` refuses it through the same check as ``reply`` and prints a complete command per question.
A single open question still takes the bare number, and so does an ordinary question sent again with the same subject
and text; two copies of an operator question stay two questions. Every command that a refusal of ``reply`` or
``relay`` prints can be copied as it stands: no full stop right after an id.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess

import pytest

from agenttalk import cli
from agenttalk.wrapper import run as run_mod
from agenttalk.store import Store

RID = "esc-1319"
# a full stop right after an id or a file name in a printed command, which a copy would take along
STOP_AFTER_VALUE = re.compile(r"(?:--to-id|--to-request|--file) \S+\.(?:\s|$)")


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "liaison"])
    store.set_role("liaison", "lead")
    store.set_operator_facing("liaison")
    return store


def run(bus, capsys, *args):
    capsys.readouterr()
    code = cli.main(["--root", str(bus.root), *args])
    return code, capsys.readouterr().err


def ask(bus, capsys, sender, text, *, operator=True):
    """``sender`` asks the liaison with the real ``send`` command; the question as stored."""
    marks = ["--meta", "needs_operator=true"] if operator else []
    code, said = run(bus, capsys, "send", "--from", sender, "--to", "liaison", "--kind", "question",
                     "--meta", f"request_id={RID}", *marks, "-m", text, "--quiet")  # fmt: skip
    assert code == 0, said
    return bus.valid_messages()[-1]


def bare(bus, capsys, command):
    """The liaison answers with the request number alone: exit code, what was said, and whether anything was sent."""
    before = len(bus.valid_messages())
    words = ["relay", "operator-answer"] if command == "relay" else ["reply"]
    code, said = run(bus, capsys, *words, "--from", "liaison", "--to-request", RID, "-m", "bare answer", "--quiet")
    return code, said, bus.valid_messages()[before:]


APPENDED = ["--from", "liaison", "-m", "the answer"]
# PowerShell's own parser, run on text only (no script file, so no execution policy): the words of each input line
POWERSHELL_WORDS = (
    '$s=[Console]::In.ReadToEnd(); foreach ($l in $s -split "`n") { $t=$null; $e=$null; '
    "$a=[System.Management.Automation.Language.Parser]::ParseInput($l,[ref]$t,[ref]$e); if ($e.Count) { exit 3 }; "
    "$c=$a.EndBlock.Statements[0].PipelineElements[0].CommandElements; "
    "[Console]::Out.Write((($c | ForEach-Object { if ($_.Value -is [string]) { $_.Value } else { $_.Extent.Text } })"
    " -join [char]31) + [char]30) }"
)


def powershell_words(lines):
    """Each line split into words by PowerShell 7's parser, or None where PowerShell 7 is not installed."""
    found = shutil.which("pwsh") or next(
        (p for p in ("C:/Program Files/PowerShell/7/pwsh.exe",) if os.path.isfile(p)), None
    )
    if found is None or not lines:
        return None if lines else []
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE") if k in os.environ}
    argv = [found, "-NoProfile", "-NonInteractive", "-Command", POWERSHELL_WORDS]
    done = subprocess.run(argv, input="\n".join(lines), capture_output=True, text=True, encoding="utf-8", env=env,
                          timeout=120)  # fmt: skip
    assert done.returncode == 0, done.stderr
    return [line.split("\x1f") for line in done.stdout.split("\x1e")[:-1]]


def printed(said, program):
    """The command lines a refusal prints, each copied as it stands with the sender and the answer added: split as
    bash splits it (a ``#`` starts a comment) and as PowerShell splits it, the same in both, the added words last."""
    lines = [f"{line} --from liaison -m 'the answer'" for line in said.splitlines()
             if line.startswith(f"  agenttalk {program} ")]  # fmt: skip
    words = [shlex.split(line, comments=True) for line in lines]
    assert all(argv[-4:] == APPENDED for argv in words), lines
    assert powershell_words(lines) in (None, words), lines
    return [argv[:-4] for argv in words]


def copied_works(bus, capsys, argv, question):
    """A printed command, copied, with only the sender and the answer added: it answers ``question``."""
    assert argv[0] == "agenttalk"
    code, said = run(bus, capsys, *argv[1:], "--from", "liaison", "-m", f"answer to {question.body}", "--quiet")
    answer = bus.valid_messages()[-1]
    assert code == 0, said
    assert (answer.recipient, answer.meta["in_reply_to"]) == (question.sender, question.id)


@pytest.mark.parametrize("command", ["relay", "reply"])
def test_row_31_two_open_operator_questions_refuse_the_bare_number_with_a_command_for_each(bus, capsys, command):
    first = ask(bus, capsys, "alice", "Question 1: choose blue")
    second = ask(bus, capsys, "alice", "Question 2: choose red")
    code, said, sent = bare(bus, capsys, command)
    assert (code, sent) == (2, [])
    assert "2 operator questions are open under this number" in said
    commands = printed(said, "relay operator-answer" if command == "relay" else "reply")
    assert [argv[argv.index("--to-id") + 1] for argv in commands] == [first.id, second.id]
    assert not STOP_AFTER_VALUE.search(said)
    for argv, question in zip(commands, (first, second), strict=True):
        copied_works(bus, capsys, argv, question)


@pytest.mark.parametrize("command", ["relay", "reply"])
def test_a_single_operator_question_still_takes_the_bare_number(bus, capsys, command):
    question = ask(bus, capsys, "alice", "Question 1: choose blue")
    code, said, sent = bare(bus, capsys, command)
    assert code == 0, said
    assert [(m.recipient, m.meta["in_reply_to"]) for m in sent] == [("alice", question.id)]


def test_after_the_first_is_answered_the_one_open_question_takes_the_bare_number(bus, capsys):
    first = ask(bus, capsys, "alice", "Question 1: choose blue")
    assert run(bus, capsys, "relay", "operator-answer", "--from", "liaison", "--to-request", RID,
               "--to-id", first.id, "-m", "blue", "--quiet")[0] == 0  # fmt: skip
    later = ask(bus, capsys, "alice", "Question 2: choose red")
    code, said, sent = bare(bus, capsys, "reply")
    assert code == 0, said
    assert [(m.recipient, m.meta["in_reply_to"]) for m in sent] == [("alice", later.id)]


def test_the_relay_refusal_for_a_question_asked_again_prints_a_command_to_copy(bus, capsys):
    """The relay answers its earliest question, and the asker asked again: its own refusal, a complete command."""
    first = ask(bus, capsys, "alice", "Question 1: choose blue")
    assert bare(bus, capsys, "relay")[0] == 0
    again = ask(bus, capsys, "alice", "Question 2: choose red")
    code, said, sent = bare(bus, capsys, "relay")
    assert (code, sent) == (2, []) and "the question changed" in said and first.id not in said
    assert not STOP_AFTER_VALUE.search(said)
    argv = shlex.split(said.rstrip("\n").rsplit(": ", 1)[1])
    copied_works(bus, capsys, argv, again)


def test_the_relay_refusal_for_several_askers_prints_a_complete_command_per_question(bus, capsys):
    first = ask(bus, capsys, "alice", "Question 1: choose blue")
    second = ask(bus, capsys, "bob", "Question 2: choose red")
    code, said, sent = bare(bus, capsys, "relay")
    assert (code, sent) == (2, []) and "agents asked the operator" in said
    assert "<" not in said and not STOP_AFTER_VALUE.search(said)
    commands = printed(said, "relay operator-answer")
    assert [argv[argv.index("--to-id") + 1] for argv in commands] == [first.id, second.id]
    lines = said.splitlines()
    assert [lines[i - 1] for i, line in enumerate(lines) if line.startswith("  agenttalk ")] == [
        "  from alice:",
        "  from bob:",
    ]  # the asker's name on its own line, above its command
    for argv, question in zip(commands, (first, second), strict=True):
        copied_works(bus, capsys, argv, question)


def test_the_typed_answer_refusal_prints_a_command_to_copy(bus, capsys):
    question = ask(bus, capsys, "alice", "Is this ready?", operator=False)
    code, said = run(bus, capsys, "reply", "--from", "liaison", "--to-request", RID, "--kind", "task-response",
                     "--meta", "status=done", "--meta", "verdict=done", "-m", "done", "--quiet")  # fmt: skip
    assert code == 2 and "leave out --kind" in said
    assert not STOP_AFTER_VALUE.search(said)
    (argv,) = printed(said, "reply")
    copied_works(bus, capsys, argv, question)


# Item b (the maintainers' choice): ordinary questions of one agent that are equal in subject and text count as one


def ask_ordinary(bus, capsys, text, subject=None):
    extra = ["--subject", subject] if subject else []
    code, said = run(bus, capsys, "send", "--from", "alice", "--to", "liaison", "--kind", "question",
                     "--meta", f"request_id={RID}", *extra, "-m", text, "--quiet")  # fmt: skip
    assert code == 0, said
    return bus.valid_messages()[-1]


def test_row_25_two_different_ordinary_questions_refuse_the_bare_number_with_a_command_for_each(bus, capsys):
    first = ask_ordinary(bus, capsys, "Question 1: choose blue")
    second = ask_ordinary(bus, capsys, "Question 2: choose red")
    code, said, sent = bare(bus, capsys, "reply")
    assert (code, sent) == (2, [])
    assert "2 questions are open under this number" in said and "operator" not in said
    assert [kind for kind, known in run_mod._CLI_REFUSALS if known.match(said)] == ["operator_question_unnamed"]
    assert not STOP_AFTER_VALUE.search(said)
    commands = printed(said, "reply")
    assert [argv[argv.index("--to-id") + 1] for argv in commands] == [first.id, second.id]
    for argv, question in zip(commands, (first, second), strict=True):
        copied_works(bus, capsys, argv, question)


def test_row_13_the_same_ordinary_question_sent_again_takes_the_bare_number_as_before(bus, capsys):
    """The answer goes where it went before this change: to the first copy, which the thread replays to."""
    first = ask_ordinary(bus, capsys, "Question 1: choose blue")
    ask_ordinary(bus, capsys, "Question 1: choose blue")
    code, said, sent = bare(bus, capsys, "reply")
    assert code == 0, said
    assert [(m.recipient, m.meta["in_reply_to"]) for m in sent] == [("alice", first.id)]


def test_a_first_and_only_ordinary_question_takes_the_bare_number(bus, capsys):
    question = ask_ordinary(bus, capsys, "Question 1: choose blue")
    code, said, sent = bare(bus, capsys, "reply")
    assert code == 0, said
    assert [(m.recipient, m.meta["in_reply_to"]) for m in sent] == [("alice", question.id)]


def test_a_repeat_that_differs_only_in_its_subject_is_a_second_question(bus, capsys):
    first = ask_ordinary(bus, capsys, "Choose a colour", subject="Front door")
    second = ask_ordinary(bus, capsys, "Choose a colour", subject="Back door")
    code, said, sent = bare(bus, capsys, "reply")
    assert (code, sent) == (2, []) and "2 questions are open" in said
    assert [argv[argv.index("--to-id") + 1] for argv in printed(said, "reply")] == [first.id, second.id]


def test_a_repeat_and_a_different_question_name_one_command_each(bus, capsys):
    ask_ordinary(bus, capsys, "Question 1: choose blue")
    again = ask_ordinary(bus, capsys, "Question 1: choose blue")
    other = ask_ordinary(bus, capsys, "Question 2: choose red")
    code, said, sent = bare(bus, capsys, "reply")
    assert (code, sent) == (2, []) and "2 questions are open" in said
    commands = printed(said, "reply")
    assert [argv[argv.index("--to-id") + 1] for argv in commands] == [again.id, other.id]
    for argv, question in zip(commands, (again, other), strict=True):
        copied_works(bus, capsys, argv, question)


def test_an_answered_copy_is_not_offered_as_open_beside_a_new_question(bus, capsys):
    """The first copy of a question sent twice is answered by number; a new question then is the one open question."""
    first = ask_ordinary(bus, capsys, "Question 1: choose blue")
    ask_ordinary(bus, capsys, "Question 1: choose blue")
    code, said, sent = bare(bus, capsys, "reply")
    assert (code, [m.meta["in_reply_to"] for m in sent]) == (0, [first.id]), said
    later = ask_ordinary(bus, capsys, "Question 2: choose red")
    code, said, sent = bare(bus, capsys, "reply")
    assert code == 0, said
    assert [(m.recipient, m.meta["in_reply_to"]) for m in sent] == [("alice", later.id)]


def test_a_group_question_beside_a_direct_one_is_not_a_second_question_here(bus, capsys):
    """Group questions are left for later in #1319: the bare number still reaches the asker, as before."""
    first = ask_ordinary(bus, capsys, "Question 1: choose blue")
    code, said = run(bus, capsys, "broadcast", "--from", "alice", "--all", "--kind", "question",
                     "--meta", f"request_id={RID}", "-m", "Question 2: choose red", "--quiet")  # fmt: skip
    assert code == 0, said
    code, said, sent = bare(bus, capsys, "reply")
    assert code == 0, said
    assert [(m.recipient, m.meta["in_reply_to"]) for m in sent] == [("alice", first.id)]


@pytest.mark.parametrize("command", ["relay", "reply"])
def test_row_19_the_same_operator_question_sent_again_stays_refused(bus, capsys, command):
    """Each copy has its own card on the dashboard: a bare answer would leave one of them behind."""
    first = ask(bus, capsys, "alice", "Question 1: choose blue")
    again = ask(bus, capsys, "alice", "Question 1: choose blue")
    code, said, sent = bare(bus, capsys, command)
    assert (code, sent) == (2, []) and "2 operator questions are open" in said
    commands = printed(said, "relay operator-answer" if command == "relay" else "reply")
    assert [argv[argv.index("--to-id") + 1] for argv in commands] == [first.id, again.id]


# #1335: answers by the number alone, with what master 6421310f does. Steps: "ask x" (Alice asks an ordinary question;
# x' is the same question sent again), "op x" (Alice asks the operator), "back x y" (the liaison answers x with question
# y), "again x y" (Alice answers the liaison's x with question y; "again+op" marks it for the operator), "id x" (the
# liaison answers x by its message id), "reply"/"relay" (the number alone; the last one is checked). Each row: the
# steps, the question the answer is linked to here (None: refused, nothing sent), and the same on master. They differ
# in one row only: two operator questions are open there, which #1319 refuses on purpose (row 31).
MASTER_ROWS = {
    "a copy answered by number, then a new question": ("ask q1|ask q1'|reply|ask q2|reply", "q2", "q2"),
    "a copy sent after the answer, then a new question": ("ask q1|reply|ask q1'|ask q2|reply", "q1'", "q1'"),
    "a question that answers the liaison's question": ("ask q1|back q1 l1|again l1 a1|reply", "a1", "a1"),
    "the same with operator questions, by reply": ("op q1|back q1 l1|again+op l1 a1|reply", None, None),
    "the same with operator questions, by relay": ("op q1|back q1 l1|again+op l1 a1|relay", None, "q1"),
    "the first of two answered by its id": ("ask q1|ask q2|id q1|reply", "q1", "q1"),
    "the second of two operator questions answered first": ("op q1|op q2|id q2|relay", None, None),
}


@pytest.mark.parametrize("steps,receiver,on_master", MASTER_ROWS.values(), ids=MASTER_ROWS.keys())
def test_the_number_alone_answers_as_on_master(bus, capsys, steps, receiver, on_master):
    sent = {}
    for step in steps.split("|"):
        word, *names = step.split()
        if word in ("ask", "op"):
            sent[names[0]] = ask(bus, capsys, "alice", f"Question {names[0].rstrip(chr(39))}", operator=word == "op")
            continue
        if word in ("reply", "relay"):
            code, said, out = bare(bus, capsys, word)
            continue
        who, target = ("liaison" if word in ("back", "id") else "alice"), sent[names[0]]
        words = ["relay", "operator-answer", "--to-request", RID] if word == "id" and target.meta.get(
            "needs_operator") else ["reply"]  # fmt: skip
        kind = (
            [] if word == "id" else ["--kind", "question", *(["--meta", "needs_operator=true"] if "op" in word else [])]
        )
        code, said = run(bus, capsys, *words, "--from", who, "--to-id", target.id, *kind, "-m", f"Question {names[-1]}",
                         "--quiet")  # fmt: skip
        assert code == 0, said
        sent.setdefault(names[-1], bus.valid_messages()[-1])
    label = {m.id: name for name, m in sent.items()}
    expected = (0, [receiver]) if receiver else (2, [])
    assert (code, [label.get(m.meta.get("in_reply_to")) for m in out]) == expected, said


def test_after_the_second_operator_question_is_answered_first_the_number_alone_is_refused(bus, capsys):
    """As on master: only the first question is open, but the relay refuses the number alone ("the question changed")
    and prints the command with the first question's id (the operator relay sentence of docs/AGENT-MANUAL.md)."""
    first = ask(bus, capsys, "alice", "Question 1: choose blue")
    second = ask(bus, capsys, "alice", "Question 2: choose red")
    assert run(bus, capsys, "relay", "operator-answer", "--from", "liaison", "--to-request", RID,
               "--to-id", second.id, "-m", "red", "--quiet")[0] == 0  # fmt: skip
    code, said, sent = bare(bus, capsys, "relay")
    assert (code, sent) == (2, []) and "the question changed" in said
    argv = shlex.split(said.rstrip("\n").rsplit(": ", 1)[1])
    assert argv[argv.index("--to-id") + 1] == first.id
    copied_works(bus, capsys, argv, first)


@pytest.mark.parametrize("nonce", [None, "0123456789abcdef0123456789abcdef"], ids=["without", "with-operation-nonce"])
def test_the_printed_commands_keep_the_attempt_number_of_the_refused_reply(bus, capsys, nonce):
    """#1335: a copied command keeps the wrapper's --operation-nonce, so its answer counts as this attempt."""
    first = ask_ordinary(bus, capsys, "Question 1: choose blue")
    second = ask_ordinary(bus, capsys, "Question 2: choose red")
    attempt = ["--operation-nonce", nonce] if nonce else []
    code, said = run(bus, capsys, "reply", "--from", "liaison", "--to-request", RID, *attempt, "-m", "bare", "--quiet")
    commands = printed(said, "reply")
    assert code == 2 and [argv[2:] for argv in commands] == [["--to-id", q.id, *attempt] for q in (first, second)]
    copied_works(bus, capsys, commands[1], second)
    assert bus.valid_messages()[-1].meta.get("operation_nonce") == nonce
