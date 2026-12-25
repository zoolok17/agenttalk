"""The reply values agents get wrong most: ``release_blocker=false`` and ``status=blocked`` (#1319 follow-up).

The refusal names the allowed values and prints the same command with each of them, ready to copy in bash and in
PowerShell. No new spelling is accepted: the public command stays as it is.
"""

from __future__ import annotations

import shlex

import pytest

from agenttalk import cli
from agenttalk.store import Store
from test_1319_bare_number import powershell_words

EVIDENCE = ["--meta", "risk_class=none", "--meta", "tests_referenced=n/a", "--meta", "tests_executed=n/a",
            "--meta", "residual_risk=none", "--meta", "evidence=read", "--meta", "na_reason=docs only"]  # fmt: skip


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path / "store")
    store.init(["lead", "dev"])
    store.send(sender="lead", recipient="dev", kind="task", body="do it", meta={"request_id": "tk-1"})
    store.send(sender="lead", recipient="dev", kind="review-request", body="read it", meta={"request_id": "rq-1"})
    return store


def run(bus, capsys, argv):
    capsys.readouterr()
    code = cli.main(["--root", str(bus.root), *argv])
    return code, capsys.readouterr().err


def commands(said):
    """The printed command lines, each split as bash and as PowerShell split it when copied as it stands."""
    lines = [line.strip() for line in said.splitlines() if line.startswith("  agenttalk reply ")]
    words = [shlex.split(line, comments=True) for line in lines]
    assert powershell_words(lines) in (None, words), lines
    return words


@pytest.mark.parametrize(
    "argv,key,allowed",
    [
        (
            [
                "--to-request",
                "tk-1",
                "--kind",
                "task-response",
                "--meta",
                "status=blocked",
                "--meta",
                "verdict=done",
                "-m",
                "stopped at step 2",
            ],
            "status",
            ["accepted", "declined", "done"],
        ),
        (
            [
                "--to-request",
                "rq-1",
                "--kind",
                "review-result",
                "--meta",
                "status=approved",
                "--meta",
                "release_blocker=false",
                *EVIDENCE,
                "--file",
                "{file}",
            ],
            "release_blocker",
            ["no", "unknown", "yes"],
        ),
    ],
    ids=["status-blocked", "release-blocker-false"],
)
def test_a_value_that_is_not_allowed_names_the_allowed_ones_and_prints_the_corrected_command(
    bus, capsys, tmp_path, argv, key, allowed
):
    answer = tmp_path / "my answer.md"
    answer.write_text("looked at it\n", encoding="utf-8")
    argv = [str(answer) if word == "{file}" else word for word in ["reply", "--from", "dev", *argv]]
    before = len(bus.valid_messages())
    code, said = run(bus, capsys, argv)
    assert (code, len(bus.valid_messages())) == (2, before), said
    assert f"{key} takes {', '.join(allowed[:-1])} or {allowed[-1]}" in said
    printed = commands(said)
    wrong = next(word for word in argv if word.startswith(f"{key}="))
    assert printed == [["agenttalk", *[f"{key}={value}" if w == wrong else w for w in argv]] for value in allowed]
    fixed = next(c for c in printed if f"{key}={'done' if key == 'status' else 'no'}" in c)
    code, said = run(bus, capsys, fixed[1:])
    assert code == 0, said
    assert bus.valid_messages()[-1].meta[key] == ("done" if key == "status" else "no")


def test_no_new_spelling_is_accepted(bus, capsys):
    argv = ["reply", "--from", "dev", "--to-request", "tk-1", "--kind", "task-response", "--meta", "status=finished",
            "--meta", "verdict=done", "-m", "done"]  # fmt: skip
    code, said = run(bus, capsys, argv)
    assert code == 2 and "status takes accepted, declined or done" in said
    assert len(commands(said)) == 3


def test_an_answer_that_cannot_be_copied_safely_gets_the_corrected_value_only(bus, capsys):
    """A body with a quote or a line break is never printed inside a command; the refusal names the fix instead."""
    argv = ["reply", "--from", "dev", "--to-request", "tk-1", "--kind", "task-response", "--meta", "status=blocked",
            "-m", "it's\nstopped"]  # fmt: skip
    code, said = run(bus, capsys, argv)
    assert code == 2 and commands(said) == []
    assert "status takes accepted, declined or done" in said and "it's" not in said
