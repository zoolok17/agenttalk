"""Regressions for the wrapped-name safeguard's recovery and supervisor hooks."""

import os
import subprocess
from pathlib import Path

import pytest

from agenttalk import cli, supervisor
from agenttalk.store import Store
from agenttalk.wrapper import obligations
from test_384_turn_identity import parser  # noqa: F401 - shared parser fixture
from test_1257_refused_send_checked_seat import _cli, _gate, _outcome, _question, _replies, _run, _store


@pytest.mark.parametrize("checked", [True, False])
def test_wrong_name_then_correct_name_in_real_loop(tmp_path, monkeypatch, checked):
    store = _store(tmp_path)
    question = _question(store)
    monkeypatch.setenv("AGENTTALK_SELF", "beta")
    monkeypatch.setenv("AGENTTALK_TURN_STORE", str(store.dir))
    turns = []

    def drive(record):
        turns.append(record)
        owed = record.get("owed_action")
        if len(turns) == 1:
            args = ["send", "--from", "alpha", "--to", "lead", "-m", "wrong identity"]
        elif owed:
            Path(owed["draft_path"]).write_text("corrected", encoding="utf-8")
            args = list(owed["argv"][3:])
        else:
            args = ["reply", "--from", "beta", "--to-id", question.id, "-m", "corrected"]
        code, output = _cli(tmp_path, args)
        return _outcome(args, code, output)

    _run(store, drive, _gate(store) if checked else None, one_shot=False)
    assert len(turns) == 2
    assert [m.body for m in _replies(store, question.id)] == ["corrected"]
    if checked:
        refusal = turns[1]["owed_action"]["previous_attempt_refused"]
        assert refusal["kind"] == "wrong_acting_name"
        assert refusal["reason"] == obligations.REFUSED_WRITE_REASONS["wrong_acting_name"]


@pytest.mark.parametrize("command", [["heartbeat"], ["checkpoint", "save"]])
def test_hooks_do_not_refuse_another_agent(tmp_path, monkeypatch, capsys, command):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.setenv("AGENTTALK_TURN_STORE", str(store.dir))
    calls = []
    if command[0] == "checkpoint":
        monkeypatch.setattr(cli, "_do_checkpoint_save", lambda args: calls.append(args.agent))
    code = cli.main(["--root", str(tmp_path), *command, "--for", "beta", "--hook"])
    assert code == 0
    output = capsys.readouterr()
    assert output.out == output.err == ""
    if command[0] == "checkpoint":
        assert calls == ["beta"]
    else:
        assert store.read_heartbeat("beta") is not None


_PWSH = Path(r"C:\Program Files\PowerShell\7\pwsh.exe")


@pytest.mark.skipif(os.name != "nt" or not _PWSH.exists(), reason="the supervisor startup runs in PowerShell 7")
def test_supervisor_startup_can_notify_as_configured_sender(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    prefix = supervisor.PS_TEMPLATE.split("__AGENTTALK_RUNTIME_GUARD__", 1)[1].split("# -Quiet", 1)[0]
    script = prefix + (
        "\nif ($env:AGENTTALK_TURN_STORE) { 'retained' }"
        " elseif ($env:AGENTTALK_SELF -ne 'alpha') { 'self changed' } else { 'cleared' }\n"
    )
    env = {"SYSTEMROOT": r"C:\Windows", "WINDIR": r"C:\Windows", "PATH": r"C:\Windows\System32;C:\Windows",
           "TEMP": str(tmp_path), "TMP": str(tmp_path), "AGENTTALK_SELF": "alpha",
           "AGENTTALK_TURN_STORE": str(store.dir)}
    result = subprocess.run([str(_PWSH), "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, env=env, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "cleared"
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.delenv("AGENTTALK_TURN_STORE", raising=False)
    argv = ["--root", str(tmp_path), "send", "--from", "beta", "--to", "alpha", "-m", "notice", "--quiet"]
    assert cli.main(argv) == 0
    assert [m.body for m in store.valid_messages()] == ["notice"]


@pytest.mark.parametrize("command", ["wrap", "supervise"])
def test_starting_another_agent_remains_allowed(parser, monkeypatch, tmp_path, command):  # noqa: F811 - the fixture
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.setenv("AGENTTALK_TURN_STORE", str(tmp_path / ".agenttalk"))
    assert cli.main(["--root", str(tmp_path), command, "--for", "beta"]) == 47
