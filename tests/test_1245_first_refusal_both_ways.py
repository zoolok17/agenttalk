"""#1245: the first refusal of a task to an agent that never ran names both ways on in full, each with its check.

Each test starts from an empty project and does only what the printed words say, for one of the two ways, the checks
included. The same task is sent again only once the check the words name has passed, and it is then delivered.
"""

import json
import re

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import health as wrapper_health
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


def advertised(store, capsys, check):
    """Run the printed check and read alpha's version from its health record: (major, minor), or None for no record."""
    code, out, _ = run(store, capsys, *check.split()[1:])
    assert code == 0, out
    agent = next(a for a in json.loads(out)["agents"] if a["name"] == "alpha")
    version = (agent.get("health") or {}).get("agenttalk_version")
    return tuple(int(part) for part in version.split(".")[:2]) if version else None


def unsaved(self, agent, snapshot):
    raise OSError("made-up full disk")


@pytest.mark.parametrize("start", ["current", "older", "unsaved"])
def test_an_agent_that_agenttalk_runs_is_checked_then_the_same_task_goes_through(project, capsys, monkeypatch, start):
    wrapped, _ = first_refusal(project, capsys)
    assert wrapped.startswith("agenttalk runs this agent for you (agenttalk wrap): start it, then check with ")
    (check,) = re.findall(r"`([^`]+)`", wrapped)
    floor = tuple(int(part) for part in re.search(r"agenttalk_version (\d+)\.(\d+) or later", wrapped).groups())
    assert "and send the same task again. No health record: look at the wrapper's log" in wrapped
    assert wrapped.endswith(
        "An older version: upgrade agenttalk there and restart the agent. Do not use --force for it;"
    )
    # Start it, as the wrapper does. An older agenttalk advertises its own version; a failed write saves no record
    # (the wrapper's health write is best effort and does not stop the wrapper).
    if start == "older":
        monkeypatch.setattr(wrapper_health, "__version__", "0.87.0")
    if start == "unsaved":
        monkeypatch.setattr(Store, "write_health", unsaved)
    WrapperHealthWriter(project, "alpha", "claude", mode="wrapper-loop").idle()
    seen = advertised(project, capsys, check)
    if start != "current":
        assert (seen is None) if start == "unsaved" else (seen < floor)
        assert project.valid_messages() == []  # the check failed, so the words do not send the task again yet
        monkeypatch.undo()  # upgraded, or the cause in the wrapper's log fixed; then the agent is restarted
        WrapperHealthWriter(project, "alpha", "claude", mode="wrapper-loop").idle()
        seen = advertised(project, capsys, check)
    assert seen >= floor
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
