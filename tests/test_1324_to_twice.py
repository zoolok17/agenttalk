"""#1324: --to names one receiver. Given twice, the command is refused before anything is sent."""

import pytest

from agenttalk import cli
from agenttalk.store import Store

RIGHT_WAY = "use a group"
EACH = "run one command for each receiver"


def _team(tmp_path) -> Store:
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    return store


def _refused(tmp_path, capsys, *argv: str) -> str:
    with pytest.raises(SystemExit) as stop:
        cli.main(["--root", str(tmp_path), *argv])
    assert stop.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("command", ["send", "task"])
@pytest.mark.parametrize("second", ["carol", "bob"], ids=["other-name", "same-name"])
def test_send_and_task_refuse_a_second_to_and_send_nothing(tmp_path, capsys, command, second):
    store = _team(tmp_path)
    before = store.valid_messages()

    err = _refused(tmp_path, capsys, command, "--from", "alice", "--to", "bob", "--to", second, "-m", "hello")

    assert "--to was given twice" in err and f"bob and {second}" in err
    assert RIGHT_WAY in err and EACH in err and "nothing was sent" in err
    assert store.valid_messages() == before


def test_release_offers_its_own_group_option(tmp_path, capsys):
    store = _team(tmp_path)
    err = _refused(tmp_path, capsys, "release", "--from", "alice", "--to", "bob", "--to", "carol")
    assert "--to was given twice" in err and "--to-group NAME" in err and "broadcast" not in err
    assert store.valid_messages() == []


@pytest.mark.parametrize(
    "argv",
    [
        ["send"],
        ["composing"],
        ["propose"],
        ["task"],
        ["release"],
        ["roster", "forward"],
        ["relay", "operator-command"],
        ["relay", "result"],
        ["escalate"],
    ],
    ids=lambda argv: " ".join(argv),
)
def test_every_command_with_one_receiver_refuses_a_second_one(argv, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.build_parser().parse_args([*argv, "--to", "bob", "--to", "carol"])
    assert stop.value.code == 2
    assert "--to was given twice" in capsys.readouterr().err


def test_one_to_still_sends(tmp_path):
    store = _team(tmp_path)
    assert cli.main(["--root", str(tmp_path), "send", "--from", "alice", "--to", "bob", "-m", "hello"]) == 0
    assert [m.recipient for m in store.valid_messages()] == ["bob"]
