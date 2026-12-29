"""#1238: the commands that consuming reads print name the project they were given with --root.

Before, `drain` and `recv --ack` printed a re-read command, and a peeking `recv` an acknowledge command, without
``--root``. Run from another folder, that command acted on whatever project that folder belongs to. Now the command
carries ``--root`` (quoted when the path has a space), or the placeholder and note of #1036 when the path cannot be
written safely in a command.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def two_projects(tmp_path, monkeypatch):
    """The chosen project (in a folder named by the test) and another one, whose folder is the working folder."""
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    other = Store(tmp_path / "other")
    other.init(["alpha", "beta"])
    monkeypatch.chdir(other.root)

    def chosen(name: str) -> Store:
        store = Store(tmp_path / name)
        store.init(["alpha", "beta"])
        return store

    return chosen, other


def _run_printed(command: str) -> int:
    """Run a printed command the way a shell reads it (one quoted word per argument), from the working folder."""
    words = shlex.split(command)
    assert words[0] == "agenttalk"
    return cli.main(words[1:])


def _printed(err: str, after: str) -> str:
    """The command that follows ``after`` on the printed line, up to the end of the line."""
    match = re.search(re.escape(after) + r"(agenttalk [^\n]*)", err)
    assert match, err
    return match.group(1)


@pytest.mark.parametrize("folder", ["chosen", "chosen project"], ids=["plain", "space"])
@pytest.mark.parametrize("verb", [["drain"], ["recv", "--ack"], ["recv", "--ack", "--json"]])
def test_reread_command_names_the_chosen_project(two_projects, capsys, folder, verb):
    chosen_of, other = two_projects
    store = chosen_of(folder)
    sent = [store.send(sender="alpha", recipient="beta", body=f"chosen {i}") for i in range(2)]
    other.send(sender="alpha", recipient="beta", body="other project")
    assert cli.main(["--root", str(store.root), *verb, "--for", "beta", "--limit", "2"]) == 0
    command = _printed(capsys.readouterr().err, "re-read: ")
    assert command.startswith("agenttalk --root ")
    assert _run_printed(command) == 0
    out = capsys.readouterr().out
    assert all(m.body in out for m in sent) and "other project" not in out
    assert store.cursor("beta") == sent[-1].id and other.cursor("beta") == ""


@pytest.mark.parametrize("folder", ["chosen", "chosen project"], ids=["plain", "space"])
def test_peek_ack_command_names_the_chosen_project(two_projects, capsys, folder):
    chosen_of, other = two_projects
    store = chosen_of(folder)
    sent = store.send(sender="alpha", recipient="beta", body="chosen")
    other.send(sender="alpha", recipient="beta", body="other project")
    assert cli.main(["--root", str(store.root), "recv", "--for", "beta", "--limit", "1"]) == 0
    command = _printed(capsys.readouterr().err, "use `").split("`")[0]
    assert command.startswith("agenttalk --root ") and command.endswith(" --id <last handled message id>")
    assert _run_printed(command.replace("<last handled message id>", sent.id)) == 0
    assert store.cursor("beta") == sent.id and other.cursor("beta") == ""


def test_a_path_that_cannot_be_written_safely_keeps_the_placeholder(two_projects, capsys):
    chosen_of, other = two_projects
    store = chosen_of("odd&name")
    store.send(sender="alpha", recipient="beta", body="chosen")
    assert cli.main(["--root", str(store.root), "drain", "--for", "beta", "--limit", "1"]) == 0
    err = capsys.readouterr().err
    assert "re-read: agenttalk --root <root> recv --for beta --since 0 --include-control" in err
    assert "(not a ready command: <root> is " in err and "odd\\u0026name" in err
    assert other.cursor("beta") == ""


def test_the_ack_command_ends_before_the_note_when_the_path_cannot_be_written_safely(two_projects, capsys):
    """The maintainers' read: a person who copies the command up to the note must still copy --id with it."""
    chosen_of, other = two_projects
    store = chosen_of("odd&name")
    store.send(sender="alpha", recipient="beta", body="chosen")
    assert cli.main(["--root", str(store.root), "recv", "--for", "beta", "--limit", "1"]) == 0
    printed = _printed(capsys.readouterr().err, "use `").split("`")[0]
    command, note = printed.split("  (not a ready command: ")
    assert command == "agenttalk --root <root> ack --for beta --id <last handled message id>"
    assert note.endswith(")") and "--id" not in note and "odd\\u0026name" in note  # nothing of the command after it
    assert store.cursor("beta") == "" and other.cursor("beta") == ""


def test_without_root_the_printed_commands_are_unchanged(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    monkeypatch.chdir(tmp_path)
    store.send(sender="alpha", recipient="beta", body="hello")
    assert cli.main(["recv", "--for", "beta", "--limit", "1"]) == 0
    assert "use `agenttalk ack --for beta --id <last handled message id>` to advance" in capsys.readouterr().err
    assert cli.main(["drain", "--for", "beta", "--limit", "1"]) == 0
    assert "re-read: agenttalk recv --for beta --since 0 --include-control\n" in capsys.readouterr().err


def test_recv_limit_help_says_a_floor_ahead_also_marks_earlier_messages(capsys):
    with pytest.raises(SystemExit):
        cli.main(["recv", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert (
        "With --ack and a --since ahead of the read position, earlier unread messages are marked read together with "
        "a later one; when no message comes after --since, nothing is marked." in help_text
    )


def test_readme_says_wait_exits_7_for_an_operator_question_already_resolved():
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    row = next(line for line in readme.splitlines() if line.startswith("| `7` |"))
    assert "`wait --to-request`" in row and "operator question" in row and "already resolved" in row
