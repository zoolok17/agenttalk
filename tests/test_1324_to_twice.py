"""#1324: --to names one receiver. Given twice, the command is refused before anything is sent."""

import re
import shlex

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


def _advice(argv: list[str], capsys) -> str:
    with pytest.raises(SystemExit) as stop:
        cli.build_parser().parse_args([*argv, "--to", "bob", "--to", "carol"])
    assert stop.value.code == 2
    return " ".join(capsys.readouterr().err.split())  # argparse wraps nothing here, but be safe


def test_forward_says_to_choose_one_receiver(capsys):
    """A request can be forwarded only once (second hop forbidden), and a broadcast does not forward it."""
    err = _advice(["roster", "forward"], capsys)
    assert "--to was given twice (bob and carol); nothing was sent." in err
    assert "A request can be forwarded only once: choose one receiver." in err
    assert "group" not in err and "one command for each receiver" not in err


@pytest.mark.parametrize(
    ("argv", "says", "group"),
    [
        (["send"], "with the same --kind", True),
        (["task"], "agenttalk broadcast --to-group NAME --kind task", True),
        (["release"], "use a group (--to-group NAME) or run one command for each receiver", True),
        (["propose"], "A proposal goes to one agent: run one command for each receiver.", False),
        (["composing"], "Composing is shown to the one agent you are answering: name that agent.", False),
        (["escalate"], "An escalation goes to one target: choose one, or leave --to out to reach the liaison.", False),
        (["relay", "result"], "A result goes to the one seat that waits for it: choose that seat.", False),
        (["relay", "operator-command"], "run one command for each receiver.", False),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, list) else None,
)
def test_each_command_names_the_way_that_works_for_it(argv, says, group, capsys):
    err = _advice(argv, capsys)
    assert says in err
    assert ("group" in err) is group  # broadcast has no proposal kind, and the others go to one place


@pytest.mark.parametrize("command,kind", [("task", "task"), ("send", "question")])
def test_follow_group_advice_preserves_kind_and_obligations(tmp_path, capsys, command, kind):
    store = _team(tmp_path)
    store.set_role("alice", "lead")
    store.set_group("crew", ["bob", "carol"])
    for seat in ("bob", "carol"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    extra = ["--kind", kind] if command == "send" else []
    err = _refused(tmp_path, capsys, command, "--from", "alice", *extra, "--to", "bob", "--to", "carol", "-m", "work")
    assert "with the same --kind" in err if command == "send" else "--kind task" in err
    match = re.search(r"agenttalk broadcast --to-group NAME(?: --kind task)?", err)
    assert match
    advice = shlex.split(match.group().replace("NAME", "crew"))[1:]
    if command == "send":
        advice += ["--kind", kind]
    assert cli.main(["--root", str(tmp_path), *advice, "--from", "alice", "-m", "work"]) == 0
    messages = store.valid_messages()
    assert sorted((m.recipient, m.kind) for m in messages) == [("bob", kind), ("carol", kind)]
    from agenttalk import threads

    for seat in ("bob", "carol"):
        rows = threads.derive_threads(messages, agent=seat, cursor="", retired=set())
        assert any(row.state == "owed-inbound" for row in rows)


@pytest.mark.parametrize(
    "kind", ["proposal", "review-result", "task-response", "wake", "end", "review-request", "task"]
)
@pytest.mark.parametrize("position", ["before", "after"])
def test_other_send_kinds_are_directed_to_individual_sends(kind, position, capsys):
    args = ["send", "--kind", kind] if position == "before" else ["send"]
    suffix = [] if position == "before" else ["--kind", kind]
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args([*args, "--to", "bob", "--to", "carol", *suffix])
    err = " ".join(capsys.readouterr().err.split())
    assert "one command for each receiver" in err
    assert "For message, note or question, use a group" in err


@pytest.mark.parametrize("position", ["before", "after"])
def test_review_request_follows_individual_send_advice(tmp_path, capsys, position):
    from agenttalk import threads

    store = _team(tmp_path)
    prefix = ["--kind", "review-request"] if position == "before" else []
    suffix = [] if position == "before" else ["--kind", "review-request"]
    err = _refused(
        tmp_path, capsys, "send", "--from", "alice", *prefix, "--to", "bob", "--to", "carol", *suffix, "-m", "review"
    )
    assert "For message, note or question, use a group" in err
    assert "otherwise run one command for each receiver" in err
    assert store.valid_messages() == []
    for seat in ("bob", "carol"):
        argv = ["--root", str(tmp_path), "send", "--from", "alice", "--to", seat, "--kind", "review-request"]
        assert cli.main([*argv, "-m", "review"]) == 0
    messages = store.valid_messages()
    assert sorted((m.recipient, m.kind) for m in messages) == [("bob", "review-request"), ("carol", "review-request")]
    assert len({m.meta["request_id"] for m in messages}) == 2
    for seat in ("bob", "carol"):
        rows = threads.derive_threads(messages, agent=seat, cursor="", retired=set())
        assert sum(row.state == "owed-inbound" for row in rows) == 1
