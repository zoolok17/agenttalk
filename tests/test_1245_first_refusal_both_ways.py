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


@pytest.mark.parametrize("start", ["current", "older", "unsaved-once", "never-saved"])
def test_an_agent_that_agenttalk_runs_is_checked_then_the_same_task_goes_through(project, capsys, monkeypatch, start):
    wrapped, _ = first_refusal(project, capsys)
    assert wrapped.startswith("agenttalk runs this agent for you (agenttalk wrap): if its wrapper is not running, "
                              "start it; then check with ")
    check, version_check = re.findall(r"`([^`]+)`", wrapped)
    floor = tuple(int(part) for part in re.search(r"agenttalk_version (\d+)\.(\d+) or later", wrapped).groups())
    assert "and send the same task again. An older version: upgrade agenttalk there and restart the agent. " in wrapped
    assert "Do not use --force for it. No health record: restart the agent, so that its wrapper writes" in wrapped
    assert "log" not in wrapped  # the wrapper's health write fails silently, so no log can say why (round 3)
    assert wrapped.endswith("or later, then send the same task again with --force;")

    def restart():  # start (or restart) it, as the wrapper does
        WrapperHealthWriter(project, "alpha", "claude", mode="wrapper-loop").idle()

    # An older agenttalk advertises its own version; a failed write saves no record (best effort, and silent).
    if start == "older":
        monkeypatch.setattr(wrapper_health, "__version__", "0.87.0")
    if start in ("unsaved-once", "never-saved"):
        monkeypatch.setattr(Store, "write_health", unsaved)
    restart()
    seen = advertised(project, capsys, check)
    force = ()
    if start != "current":
        assert (seen < floor) if start == "older" else (seen is None)
        assert project.valid_messages() == []  # the check failed, so the words do not send the task again yet
        if start != "never-saved":
            monkeypatch.undo()  # upgraded; or this time the wrapper's write goes through
        restart()
        seen = advertised(project, capsys, check)
    if start == "never-saved":  # still none: the version check the words name, then --force
        assert seen is None and project.valid_messages() == []
        code, out, _ = run(project, capsys, *version_check.split()[1:])  # "where the wrapper runs": this installation
        shown = re.fullmatch(r"agenttalk (\d+)\.(\d+)\S*\n", out)
        assert code == 0 and shown, out
        seen, force = tuple(map(int, shown.groups())), ("--force",)
    assert seen >= floor
    code, _, err = run(project, capsys, *TASK, *force)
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


ALL = ("broadcast", "--from", "lead", "--all", "--kind", "task", "-m", "work")


@pytest.mark.parametrize("command", [TASK, ALL], ids=["task", "broadcast"])
def test_after_a_heartbeat_the_refusal_still_names_both_ways(project, capsys, command):
    ways = first_refusal(project, capsys)
    assert run(project, capsys, "heartbeat", "--for", "alpha")[0] == 0
    code, _, err = run(project, capsys, *command)
    assert code == 2 and "has not started" not in err, err
    assert tuple(re.findall(r"^  - if (.+)$", err, re.MULTILINE)) == ways
    if command is TASK:
        assert "alpha has a heartbeat but no health record, so it is not known whether it runs" in err
    else:
        assert "alpha (no health record). --force sends to every recipient, unchecked: use it once" in err
        assert "--resume" not in err
    assert project.valid_messages() == []


@pytest.mark.parametrize("command", [TASK, ALL], ids=["task", "broadcast"])
def test_a_damaged_health_record_keeps_its_own_words(project, capsys, command):
    project.health_path("alpha").parent.mkdir(parents=True, exist_ok=True)
    project.health_path("alpha").write_text("{", encoding="utf-8")
    code, _, err = run(project, capsys, *command)
    assert code == 2 and "could not read its health record" in err, err
    assert "use --force to send without that check" in err and "  - if " not in err
    assert project.valid_messages() == []


def test_a_group_with_an_older_agent_says_to_upgrade_it_before_forcing(project, capsys):
    project.add_agent("beta")
    WrapperHealthWriter(project, "beta", "claude", mode="wrapper-loop").idle()
    record = json.loads(project.health_path("beta").read_text(encoding="utf-8"))
    project.health_path("beta").write_text(json.dumps({**record, "agenttalk_version": "0.87.0"}), encoding="utf-8")
    code, _, err = run(project, capsys, *ALL)
    assert code == 2 and "beta (0.87.0)" in err, err
    assert "only after every agent named here is known to run 0.88 or later (upgrade an older one first)" in err
    assert project.valid_messages() == []


def test_a_refused_resume_says_to_resume_and_that_sends_only_the_missing_copy(project, capsys, monkeypatch):
    project.add_agent("beta")
    for name in ("alpha", "beta"):
        WrapperHealthWriter(project, name, "claude", mode="wrapper-loop").idle()
    send = Store.send

    def only_alpha(self, *args, **kwargs):    # made up: the second copy cannot be written
        if kwargs.get("recipient") == "beta":
            raise OSError("made-up full disk")
        return send(self, *args, **kwargs)

    monkeypatch.setattr(Store, "send", only_alpha)
    assert run(project, capsys, *ALL)[0] != 0
    monkeypatch.undo()
    [first] = project.valid_messages()
    batch = first.meta["broadcast_id"]
    project.health_path("beta").unlink()
    code, _, err = run(project, capsys, "broadcast", "--from", "lead", "--resume", batch)
    assert code == 2 and "alpha" not in err.split("two ways on")[0], err
    (command,) = re.findall(r"`(agenttalk broadcast [^`]+)`", err)
    assert command == f"agenttalk broadcast --from lead --resume {batch}"
    assert run(project, capsys, *command.split()[1:], "--force")[0] == 0
    assert sorted(m.recipient for m in project.valid_messages()) == ["alpha", "beta"]


def test_a_first_heartbeat_during_the_look_cannot_split_the_words(project, capsys, monkeypatch):
    look = cli._never_started

    def then_it_reports(store, agent):
        seen = look(store, agent)
        store.write_heartbeat(agent)
        return seen

    monkeypatch.setattr(cli, "_never_started", then_it_reports)
    code, _, err = run(project, capsys, *TASK)
    assert code == 2 and "alpha has not started yet" in err and "  - if agenttalk runs" in err, err
