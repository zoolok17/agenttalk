"""The commands printed after `sync` and after a partly sent `release` or `rescind` run as printed (#1358)."""

import json
import shlex

import pytest

from agenttalk import cli
from agenttalk.store import Store
from test_1255_partial_fanout import busy_for


@pytest.fixture(params=["plain", "with space"])
def team(tmp_path, request, monkeypatch):
    monkeypatch.delenv("AGENTTALK_SELF", raising=False)
    store = Store(tmp_path / request.param)
    store.root.mkdir()
    store.init(["lead", "alpha", "beta", "gamma"])
    store.set_operator_facing("lead")
    return store


def printed(line: str) -> list[str]:
    """The arguments a shell hands to agenttalk for a printed command, without the trailing comment."""
    words = shlex.split(line.split("   #")[0], posix=True)
    assert words[0] == "agenttalk"
    return words[1:]


def operator_line(team, capsys, *root):
    assert cli.main(["--root", str(team.root), "escalate", "--from", "alpha", "-m", "Choose", "--quiet"]) == 0
    capsys.readouterr()
    assert cli.main([*root, "sync", "--for", "lead", "--json"]) == 0
    return json.loads(capsys.readouterr().out)["escalations"][0]["hint"]


def test_the_operator_line_of_sync_runs_as_printed(team, capsys, monkeypatch, tmp_path):
    args = printed(operator_line(team, capsys, "--root", str(team.root)))
    assert args[:2] == ["--root", str(team.root.resolve())]
    assert args[args.index("--from") + 1] == "lead"
    answer = tmp_path / "answer.txt"
    answer.write_text("yes", encoding="utf-8")
    args[-1] = str(answer)
    assert cli.main([*args, "--quiet"]) == 0


def test_the_operator_line_has_no_root_when_none_was_given(team, capsys, monkeypatch):
    monkeypatch.chdir(team.root)
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    args = printed(operator_line(team, capsys))
    assert "--root" not in args and args[args.index("--from") + 1] == "lead"


def release(team, capsys, monkeypatch, reason):
    with monkeypatch.context() as patch:
        busy_for(patch, "beta")
        assert cli.main(["--root", str(team.root), "release", "--from", "lead", "--all", "--relay-human",
                         "-m", reason]) == 5
    err = capsys.readouterr().err
    return err, [line.strip() for line in err.splitlines() if line.startswith("  agenttalk")]


def test_the_release_follow_up_runs_as_printed(team, capsys, monkeypatch):
    err, lines = release(team, capsys, monkeypatch, "stop for today")
    assert "type the reason again" not in err and len(lines) == 2
    for line in lines:
        assert printed(line)[:2] == ["--root", str(team.root.resolve())]
        assert cli.main(printed(line)) == 0
    assert [(m.recipient, m.body) for m in team.valid_messages()] == [
        (r, "stop for today") for r in ("alpha", "beta", "gamma")]


@pytest.mark.parametrize("reason", ["the operator's call", "stop; then whoami"])
def test_an_odd_reason_is_asked_for_again(team, capsys, monkeypatch, reason):
    err, lines = release(team, capsys, monkeypatch, reason)
    assert "type the reason again in place of REASON" in err
    assert all(line.endswith("-m REASON") and reason not in line for line in lines) and len(lines) == 2


def test_a_reason_that_reads_as_an_option_is_not_printed():
    assert cli._shell_word("-x") is None


def test_an_odd_root_is_a_placeholder_with_a_note(tmp_path, capsys, monkeypatch):
    store = Store(tmp_path / "it's here")
    store.root.mkdir()
    store.init(["lead", "alpha", "beta"])
    store.set_operator_facing("lead")
    line = operator_line(store, capsys, "--root", str(store.root))
    assert line.startswith("agenttalk --root <root> relay operator-answer")
    assert "not a ready command: <root> is" in line


def test_a_repeated_rescind_says_what_it_delivered(team, capsys, monkeypatch):
    run = ["--root", str(team.root)]
    assert cli.main([*run, "broadcast", "--from", "lead", "--all", "--kind", "question", "-m", "ask", "--quiet"]) == 0
    again = [*run, "rescind", "--from", "lead", "--to-request", team.valid_messages()[0].meta["broadcast_id"],
             "--quiet"]
    with monkeypatch.context() as patch:
        busy_for(patch, "beta")
        assert cli.main(again) == 2
    capsys.readouterr()
    assert cli.main(again) == 0
    err = capsys.readouterr().err
    assert "delivered the missing copies to [beta, gamma]" in err and "state unchanged" not in err
    assert cli.main(again) == 0
    assert "was already superseded; state unchanged" in capsys.readouterr().err
