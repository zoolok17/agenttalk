"""Receipts for consuming reads whose output can be truncated downstream."""

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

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
    # #1238: the command names the project this read was given with --root.
    root = shlex.quote(str(team.root.resolve()))
    command = f"agenttalk --root {root} recv --for beta --since {before} --include-control"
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
    text = (Path(__file__).parents[1] / "src/agenttalk/skills" / skill).read_text(encoding="utf-8")
    assert "--limit 10" in text
    assert "--id <last handled message id>" in text
    assert "drain --for" not in text
    assert "marks that message and every older one read" in text
    assert "the id of the last message before the first one you have not handled" in text
    assert "the id line of the message, not its request id" in text
    if "lead" in skill:
        assert "Never acknowledge the signal's id while older messages are unhandled" in text


def test_peek_hint_recommends_ack(team):
    team.send(sender="alpha", recipient="beta", body="hello")
    result = run(team, ["recv", "--for", "beta", "--limit", "1"])
    assert result.returncode == 0
    assert b"ack --for beta --id <last handled message id>" in result.stderr


def test_closed_stderr_does_not_break_consuming_read(team):
    message = team.send(sender="alpha", recipient="beta", body="hello")
    windows_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    bash = (str(windows_bash) if windows_bash.is_file() else None) if sys.platform == "win32" else shutil.which("bash")
    if bash is None:
        pytest.skip("bash is required to close stderr before Python starts")
    result = subprocess.run(
        [
            bash,
            "-c",
            '"$1" -m agenttalk --root "$2" drain --for beta --limit 1 2>&-',
            "receipt-test",
            sys.executable,
            str(team.root),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0
    assert b"hello" in result.stdout and b"Traceback" not in result.stdout
    assert team.cursor("beta") == message.id


@pytest.mark.parametrize("command,json_quiet", [("drain", False), ("recv", False), ("recv", True)])
@pytest.mark.parametrize("unbuffered", [False, True])
def test_disconnected_stderr_keeps_successful_read(team, command, json_quiet, unbuffered):
    first = team.send(sender="alpha", recipient="beta", body="first message")
    second = team.send(sender="alpha", recipient="beta", body="second message")
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    args = [
        sys.executable,
        *(["-u"] if unbuffered else []),
        "-m",
        "agenttalk",
        "--root",
        str(team.root),
        command,
        "--for",
        "beta",
        "--limit",
        "1",
    ]
    if command == "recv":
        args.append("--ack")
    if json_quiet:
        args.extend(["--json", "--quiet"])
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=write_fd, check=False, timeout=60)
    finally:
        os.close(write_fd)
    assert result.returncode == 0
    assert first.id.encode() in result.stdout and b"first message" in result.stdout
    assert team.cursor("beta") == first.id
    remaining = run(team, ["recv", "--for", "beta", "--limit", "1", "--json"])
    assert remaining.returncode == 0
    assert json.loads(remaining.stdout)["id"] == second.id


def test_failed_receipt_does_not_close_stderr_for_later_command(team, monkeypatch, capsys):
    class FailOnce(io.StringIO):
        def write(self, text):
            if not getattr(self, "failed", False):
                self.failed = True
                raise OSError("disconnected")
            return super().write(text)

    stream = FailOnce()
    monkeypatch.setattr(sys, "stderr", stream)
    team.send(sender="alpha", recipient="beta", body="first")
    assert cli.main(["--root", str(team.root), "drain", "--for", "beta", "--limit", "1"]) == 0
    team.send(sender="alpha", recipient="beta", body="second")
    assert cli.console_main(["--root", str(team.root), "drain", "--for", "beta", "--limit", "1"]) == 0
    assert not stream.closed and "marked read 1" in stream.getvalue()


def test_closed_stderr_does_not_break_peek(team):
    # Our Claude reviewer's P3: a plain look (recv without --ack) printed its hint unguarded.
    team.send(sender="alpha", recipient="beta", body="hello")
    windows_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    bash = (str(windows_bash) if windows_bash.is_file() else None) if sys.platform == "win32" else shutil.which("bash")
    if bash is None:
        pytest.skip("bash is required to close stderr before Python starts")
    before = team.cursor("beta")
    result = subprocess.run(
        [
            bash,
            "-c",
            '"$1" -m agenttalk --root "$2" recv --for beta --limit 1 2>&-',
            "peek-test",
            sys.executable,
            str(team.root),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0
    assert b"hello" in result.stdout and b"Traceback" not in result.stdout
    assert team.cursor("beta") == before


@pytest.mark.parametrize("verb", ["recv", "drain"])
def test_closed_stderr_keeps_lead_loop_refusal(team, verb):
    # Our Codex architect's P2: the managed lead-loop refusal wrote to stderr unguarded.
    import os

    message = team.send(sender="alpha", recipient="beta", body="hello")
    team.set_managed_lead_loop("beta")
    assert team.acquire_lead_loop_lease("beta", owner_pid=os.getpid())
    before = team.cursor("beta")
    windows_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    bash = (str(windows_bash) if windows_bash.is_file() else None) if sys.platform == "win32" else shutil.which("bash")
    if bash is None:
        pytest.skip("bash is required to close stderr before Python starts")
    result = subprocess.run(
        [
            bash,
            "-c",
            f'"$1" -m agenttalk --root "$2" {verb} --for beta --limit 1 2>&-',
            "guard-test",
            sys.executable,
            str(team.root),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        timeout=60,
        env={k: v for k, v in os.environ.items() if k != "AGENTTALK_LEAD_LOOP_LEASE"},
    )
    assert result.returncode == 7
    assert b"Traceback" not in result.stdout and b"hello" not in result.stdout
    assert team.cursor("beta") == before
    assert message.id != before
