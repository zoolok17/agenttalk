"""Receipts for consuming reads whose output can be truncated downstream."""

import io
import json
import subprocess
import sys

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


def run(store, args, *, output=None):
    return subprocess.run(
        [sys.executable, "-m", "agenttalk", "--root", str(store.root), *args],
        stdout=output if output is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize("sink", ["pipe", "file"])
@pytest.mark.parametrize("mode", ["drain", "drain-quiet", "recv", "recv-quiet", "recv-json", "recv-json-quiet"])
@pytest.mark.parametrize("initial", ["empty", "existing"])
def test_receipt_and_recovery(team, tmp_path, sink, mode, initial, capsys):
    messages = [team.send(sender="alpha", recipient="beta", body=f"message {i}") for i in range(4)]
    before = messages[0].id if initial == "existing" else "0"
    if initial == "existing":
        team.advance_cursor("beta", before)
    args = ["--for", "beta", "--limit", "3"]
    if "quiet" in mode:
        args.append("--quiet")
    if "json" in mode:
        args.append("--json")
    baseline = run(team, ["recv", *args])
    assert baseline.returncode == 0
    if sink == "file":
        with (tmp_path / "output.txt").open("wb") as stream:
            result = run(
                team,
                [
                    "drain" if mode.startswith("drain") else "recv",
                    *args,
                    *([] if mode.startswith("drain") else ["--ack"]),
                ],
                output=stream,
            )
        stdout = (tmp_path / "output.txt").read_bytes()
    else:
        result = run(
            team,
            ["drain" if mode.startswith("drain") else "recv", *args, *([] if mode.startswith("drain") else ["--ack"])],
        )
        stdout = result.stdout
    expected = messages[1:4] if initial == "existing" else messages[:3]
    assert result.returncode == 0 and stdout == baseline.stdout
    receipt = result.stderr.decode("utf-8").strip().splitlines()
    assert len(receipt) == 1
    assert "marked read 3" in receipt[0] and expected[0].id in receipt[0] and expected[-1].id in receipt[0]
    command = f"agenttalk recv --for beta --since {before} --include-control"
    assert command in receipt[0]
    assert (
        cli.main(["--root", str(team.root), "recv", "--for", "beta", "--since", before, "--include-control", "--json"])
        == 0
    )
    recovered = capsys.readouterr().out
    assert [json.loads(line)["id"] for line in recovered.splitlines()][:3] == [m.id for m in expected]


def test_terminal_and_empty_are_silent(team, capsys, monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    team.send(sender="alpha", recipient="beta", body="hello")
    terminal = Terminal()
    monkeypatch.setattr(sys, "stdout", terminal)
    assert cli.main(["--root", str(team.root), "drain", "--for", "beta", "--limit", "2"]) == 0
    assert "hello" in terminal.getvalue()
    assert capsys.readouterr().err == ""
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert cli.main(["--root", str(team.root), "drain", "--for", "beta", "--quiet", "--limit", "2"]) == 0
    assert capsys.readouterr().err == ""


def test_hidden_control_is_counted(team, capsys):
    message = team.send(sender="alpha", recipient="beta", kind="composing", body="typing")
    assert cli.main(["--root", str(team.root), "recv", "--ack", "--json", "--for", "beta", "--limit", "1"]) == 0
    out = capsys.readouterr()
    assert not out.out and "marked read 1" in out.err and message.id in out.err and "--include-control" in out.err


def test_partial_write_still_reports_consumed_prefix(team, capsys, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    team.send(sender="alpha", recipient="beta", body="two")
    write = cli._write_stdout_line
    calls = []

    def fail_second(line):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("closed output")
        write(line)

    monkeypatch.setattr(cli, "_write_stdout_line", fail_second)
    assert cli.main(["--root", str(team.root), "drain", "--for", "beta", "--limit", "2"]) == 2
    out = capsys.readouterr()
    assert team.cursor("beta") == first.id
    assert "marked read 1" in out.err and first.id in out.err


def test_since_ahead_of_cursor_includes_skipped_messages(team, capsys):
    messages = [team.send(sender="alpha", recipient="beta", body=str(i)) for i in range(4)]
    team.advance_cursor("beta", messages[0].id)
    assert (
        cli.main(
            ["--root", str(team.root), "recv", "--ack", "--for", "beta", "--since", messages[2].id, "--limit", "1"]
        )
        == 0
    )
    result = capsys.readouterr()
    assert "marked read 3" in result.err
    assert messages[1].id in result.err and messages[3].id in result.err
    assert f"--since {messages[0].id} " in result.err


@pytest.mark.parametrize("command", ["drain", "recv"])
def test_help_explains_consumption(command, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([command, "--help"])
    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split()).lower()
    assert "read when written" in help_text
    assert "reader did not take them" in help_text


def test_receipt_survives_message_removal_after_read(team, capsys, monkeypatch):
    message = team.send(sender="alpha", recipient="beta", body="hello")
    messages_for = Store.messages_for
    calls = []

    def disappeared(store, agent, **kwargs):
        calls.append(1)
        return messages_for(store, agent, **kwargs) if len(calls) == 1 else []

    monkeypatch.setattr(Store, "messages_for", disappeared)
    assert cli.main(["--root", str(team.root), "drain", "--for", "beta", "--limit", "1"]) == 0
    assert f"marked read 1: {message.id}..{message.id}" in capsys.readouterr().err


@pytest.mark.parametrize(
    "skill",
    [
        "claude/agenttalk.lead.md",
        "claude/agenttalk.listen.md",
        "codex/agenttalk-lead/SKILL.md",
        "codex/agenttalk-listen/SKILL.md",
    ],
)
def test_skills_read_then_ack_a_handled_prefix(skill):
    from pathlib import Path

    text = (Path(__file__).parents[1] / "src/agenttalk/skills" / skill).read_text(encoding="utf-8")
    assert "--limit 10" in text
    assert "--id <last handled id>" in text
    assert "drain --for" not in text
