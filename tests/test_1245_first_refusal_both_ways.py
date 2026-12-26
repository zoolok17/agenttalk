"""#1245: a task to an agent that never ran is refused once, and that first refusal names both ways on in full.

Each test starts from an empty project and does only what the printed words say, for one of the two ways. The task
is then delivered at once: nobody who follows the first refusal meets a second one.
"""

import re

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper.health import WrapperHealthWriter

TASK = ("task", "--from", "lead", "--to", "alpha", "-m", "work", "--quiet")


@pytest.fixture
def project(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "alpha"])
    store.set_role("lead", "lead")
    return store


def run(store, capsys, *args):
    try:
        code = cli.main(["--root", str(store.root), *args])
    except SystemExit as exc:
        code = exc.code
    said = capsys.readouterr()
    return code, said.out, said.err


def first_refusal(store, capsys):
    """The first refusal and its two ways: (agenttalk runs the agent, the agent is started by hand)."""
    code, _, err = run(store, capsys, *TASK)
    assert code == 2 and "has not started yet" in err, err
    assert store.valid_messages() == []
    wrapped, by_hand = re.findall(r"^  - if (.+)$", err, re.MULTILINE)
    return wrapped, by_hand


def test_an_agent_that_agenttalk_runs_is_started_then_the_same_task_goes_through(project, capsys):
    wrapped, _ = first_refusal(project, capsys)
    assert wrapped.startswith("agenttalk runs this agent for you (agenttalk wrap): start it")
    assert wrapped.endswith("then send the same task again;")
    # Start it: what the wrapper writes when it starts running the agent.
    WrapperHealthWriter(project, "alpha", "claude", mode="wrapper-loop").idle()
    code, _, err = run(project, capsys, *TASK)
    assert code == 0 and "refusing" not in err, err
    assert [m.kind for m in project.valid_messages()] == ["task"]


def test_an_agent_started_by_hand_shows_its_version_then_the_task_goes_with_force(project, capsys):
    _, by_hand = first_refusal(project, capsys)
    assert by_hand.startswith("you start this agent by hand: check there with `agenttalk --version`")
    assert by_hand.endswith("then send the same task again with --force (it waits until the agent reads it).")
    floor = re.search(r"it shows (\d+\.\d+) or later", by_hand).group(1)
    # Started by hand, the agent reports that it is there, as in the issue; it writes no health record.
    assert run(project, capsys, "heartbeat", "--for", "alpha")[0] == 0
    (check,) = re.findall(r"`([^`]+)`", by_hand)
    code, out, _ = run(project, capsys, *check.split()[1:])  # "there": the same installation in this test
    shown = re.fullmatch(r"agenttalk (\d+)\.(\d+)\S*\n", out)
    assert code == 0 and shown, out
    assert tuple(map(int, shown.groups())) >= tuple(map(int, floor.split(".")))
    assert project.valid_messages() == []
    code, _, err = run(project, capsys, *TASK, "--force")
    assert code == 0 and "refusing" not in err, err
    assert [m.kind for m in project.valid_messages()] == ["task"]
