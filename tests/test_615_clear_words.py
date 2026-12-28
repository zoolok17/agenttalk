"""Check the human messages against the command contracts in #615."""

import re

import pytest

from agenttalk import cli, onboarding


@pytest.mark.parametrize("command,label", [
    ("attention", "Priority [unknown]"),
    ("overview", "Default severity [high]"),
])
def test_escalation_without_priority(tmp_path, capsys, command, label):
    def run(*args):
        assert cli.main(["--root", str(tmp_path), *args]) == 0
        return capsys.readouterr().out

    run("init", "--agents", "worker,first,second", "--no-packs")
    run("roster", "set-operator-facing", "second")
    run("escalate", "--from", "worker", "--to", "first", "-m", "Choose", "--meta", "request_id=esc")
    row = next(line for line in run(command).splitlines() if "operator input needed" in line)
    assert label in row


@pytest.mark.parametrize("columns", [43, 100])
@pytest.mark.parametrize("command,words", [
    ("close open", "Without an acceptance plan, a full 40-character commit ID can be recorded even if Git cannot"),
    ("close reopen", "--reason is required only with --successor"),
    ("onboarding state", "The state is advisory. You can still add or update records after closing the run."),
    ("onboarding record", "Mark any kind of record as blocking. `onboarding show` displays the mark. "
     "The dashboard's Onboarding page counts it under Human needed. `attention` does not list it."),
    ("knowledge pull", "Includes retracted records, still marked as retracted"),
    ("doctor", "home folder for installed skills and Codex settings"),
    ("doctor", "temporary folder for leftover files"),
    ("doctor", "creates and removes test files"),
    ("status", "without advancing cursors"),
    ("status", "may write lock files"),
    ("status", "lead_chat shows the operator, lead, chat request ID and lead availability"),
    ("attention answered-elsewhere", "This changes the attention item only. It does not answer the conversation."),
])
def test_command_help(monkeypatch, capsys, columns, command, words):
    assert words in _help(monkeypatch, capsys, columns, command)


def _help(monkeypatch, capsys, columns, command):
    monkeypatch.setenv("COLUMNS", str(columns))
    with pytest.raises(SystemExit) as exit_code:
        cli.main([*command.split(), "--help"])
    assert exit_code.value.code == 0
    return re.sub(r"-\s+", "-", " ".join(capsys.readouterr().out.split()))


@pytest.mark.parametrize("kind", ["segment", "claim", "drift", "unknown"])
def test_record_lists_the_statuses_for_each_kind(monkeypatch, capsys, kind):
    text = _help(monkeypatch, capsys, 43, "onboarding record")
    assert f"{kind} ({', '.join(sorted(onboarding.STATUS_BY_KIND[kind]))})" in text
