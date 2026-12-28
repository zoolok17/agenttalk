"""#1359: a notice about a blocked agent names the restart command only where its reader may use it."""

import json
import os
import time
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import supervisor as sup
from agenttalk.store import Store
from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import DetectionCommitGate, PolicySnapshot

NOTICES = ["parked", "launch"]
COMMAND = "agenttalk request-restart --for {agent} --from {reader}"


def _team(tmp_path, monkeypatch, *, liaison, leads=("lead",), supervised=True, managed="beta") -> Store:
    monkeypatch.delenv("AGENTTALK_SELF", raising=False)
    monkeypatch.setattr(cli, "_supervisor_running", lambda _store: supervised)    # nothing is started or stopped
    store = Store(tmp_path)
    store.init(["desk", "lead", "second", "beta"])
    # two leads can only be made by hand: the role command moves the one role
    config = json.loads(store.config_path.read_text(encoding="utf-8"))
    config["roles"] = dict.fromkeys(leads, "lead")
    store.config_path.write_text(json.dumps(config), encoding="utf-8")
    if liaison:
        store.set_operator_facing(liaison)
    if supervised:
        agents = {managed: {"auto_restart": True}}
        (store.dir / "supervisor.json").write_text(json.dumps({"agents": agents}), encoding="utf-8")
    return store


def _notice(store, kind: str, agent: str) -> tuple[str, str]:
    """Send the real notice about the blocked agent; return its reader and its text."""
    if kind == "parked":
        info = {"msg_id": "20990101-000000-000000-AbCd", "agent": agent, "from": "beta", "kind": "message",
                "attempts": 3, "failure_class": "config_blocked", "summary": "python not found"}
        assert cli._dead_letter_notifier(store, agent)(info, disposed=False)
    else:
        assert cli._launch_config_blocked_notifier(store, agent)("python not found")
    [message] = store.valid_messages()
    assert message.sender == agent and message.meta["needs_operator"] == "true"
    assert message.meta["config_blocked"] == "true" and message.meta["request_id"].startswith("esc-")
    return message.recipient, message.body


def _restart(store, agent: str, reader: str) -> int:
    return cli.main(["--root", str(store.root), "request-restart", "--for", agent, "--from", reader])


def _planned_agents(store, reader):
    config = sup.load_supervisor_config(store.dir / "supervisor.json")
    report = sup.build_report(store, now_epoch=1000, supervisor_config=config)
    assert report["agents"]["beta"]["restart_request"]["requested_by"] == reader
    return sup.plan_actions(report, {}, config, now_epoch=1000, snapshot=[])["agents"]


@pytest.mark.parametrize("kind", NOTICES)
@pytest.mark.parametrize("liaison", ["desk", None], ids=["liaison", "sole-lead"])
def test_where_the_command_works_it_is_printed_and_queues_the_restart(tmp_path, monkeypatch, kind, liaison):
    store = _team(tmp_path, monkeypatch, liaison=liaison)
    reader, body = _notice(store, kind, "beta")
    repaired = "cause of the block" if kind == "parked" else "launch config"
    assert reader == (liaison or "lead")
    advice = f"After repairing the {repaired}, run: " + COMMAND.format(agent="beta", reader=reader)
    assert body.endswith(advice) if kind == "launch" else advice + "\nIf beta parks on the same message" in body, body
    assert _restart(store, "beta", reader) == 0
    assert store.read_restart_request("beta")["requested_by"] == reader
    assert _planned_agents(store, reader)["beta"]["state"] == "MANUAL_RESTART"


@pytest.mark.parametrize("kind", NOTICES)
@pytest.mark.parametrize("agents", [{}, {"beta": {"auto_restart": False}}], ids=["absent", "disabled"])
def test_accepted_request_with_empty_plan_gets_manual_steps(tmp_path, monkeypatch, kind, agents):
    store = _team(tmp_path, monkeypatch, liaison="desk")
    (store.dir / "supervisor.json").write_text(json.dumps({"agents": agents}), encoding="utf-8")
    reader, body = _notice(store, kind, "beta")
    assert _restart(store, "beta", reader) == 0
    assert _planned_agents(store, reader) == {}
    assert "This supervisor does not restart beta" in body and "request-restart" not in body, body
    assert "repair the" in body and "start beta again the way it was started" in body
    assert ("stop the parked copy" in body) is (kind == "parked")
    assert "stop a running supervisor" not in body


@pytest.mark.parametrize("kind", NOTICES)
def test_damaged_supervisor_settings_still_send_the_uncertain_advice(tmp_path, monkeypatch, kind):
    store = _team(tmp_path, monkeypatch, liaison="desk")
    (store.dir / "supervisor.json").write_text('{"agents":', encoding="utf-8")
    _, body = _notice(store, kind, "beta")
    assert "You may not be able to request this restart. Ask the person to repair" in body, body
    assert "request-restart" not in body and "start beta again by hand" in body


@pytest.mark.parametrize("kind", NOTICES)
@pytest.mark.parametrize(
    "liaison, leads, agent",
    [("desk", ("lead",), "desk"), (None, ("lead", "second"), "second")], ids=["liaison-held", "two-leads-one-held"],
)
def test_a_reader_who_would_be_refused_gets_words_about_the_person(tmp_path, monkeypatch, capsys, kind, liaison,
                                                                    leads, agent):
    store = _team(tmp_path, monkeypatch, liaison=liaison, leads=leads, managed=agent)
    reader, body = _notice(store, kind, agent)
    assert "--from" not in body and "Ask the person to repair" in body, body
    assert f"start {agent} again by hand" in body
    assert ("stop a running supervisor first" in body) is (kind == "parked")
    assert ("names an operator-facing agent" in body) is (liaison is None)
    capsys.readouterr()
    assert _restart(store, agent, reader) == 2    # the command the old notice printed
    assert "not authorized" in capsys.readouterr().err
    assert store.read_restart_request(agent) is None


@pytest.mark.parametrize("kind", NOTICES)
def test_a_protected_agent_is_the_liaisons_decision_in_words(tmp_path, monkeypatch, capsys, kind):
    store = _team(tmp_path, monkeypatch, liaison="desk", managed="lead")
    reader, body = _notice(store, kind, "lead")
    assert reader == "desk" and "--from desk" not in body and "request-restart --for" not in body, body
    for word in ("your decision", "--from", "--force-protected",
                 "request waits while the supervisor sees a recent report from lead (its heartbeat)",
                 "a blocked copy goes on reporting while it runs",
                 "Without a recent report, the supervisor may stop a copy that still runs and start lead again",
                 "To skip that wait, also add --acknowledge-live-protected-kill"):
        assert word in body, body
    assert "agenttalk request-restart --help" in body
    with pytest.raises(SystemExit) as helped:
        cli.main(["request-restart", "--help"])
    assert helped.value.code == 0
    capsys.readouterr()
    assert _restart(store, "lead", reader) == 2
    assert "nothing was queued" in capsys.readouterr().err and store.read_restart_request("lead") is None


@pytest.mark.parametrize("kind", NOTICES)
def test_without_a_supervisor_no_command_is_printed(tmp_path, monkeypatch, kind):
    store = _team(tmp_path, monkeypatch, liaison="desk", supervised=False)
    _reader, body = _notice(store, kind, "beta")
    assert "No supervisor is running, so agenttalk request-restart would do nothing" in body
    assert "--from" not in body and "start beta again the way it was started" in body
    assert ("stop the parked copy" in body) is (kind == "parked")


@pytest.mark.parametrize("kind", NOTICES)
@pytest.mark.parametrize("broken", ["authority", "protection", "supervisor"])
def test_the_notice_is_still_sent_when_the_check_fails(tmp_path, monkeypatch, kind, broken):
    store = _team(tmp_path, monkeypatch, liaison="desk")

    def fail(*_args, **_kwargs):
        raise OSError("cannot read")

    target, name = {"authority": (sup, "resolve_restart_request_authority"), "protection": (Store, "protected_agents"),
                    "supervisor": (cli, "_supervisor_running")}[broken]
    monkeypatch.setattr(target, name, fail)
    _reader, body = _notice(store, kind, "beta")
    assert "--from" not in body and "Ask the person to repair" in body, body


def test_a_parked_protected_copy_waits_on_its_report_and_after_one_look_that_fails(tmp_path, monkeypatch):
    """The advice for a parked copy, against the planner. The wrapper's own loop parks and keeps its report fresh."""
    store = _team(tmp_path, monkeypatch, liaison="desk", managed="lead")
    store.send(sender="desk", recipient="lead", kind="task", body="work")
    notify = cli._dead_letter_notifier(store, "lead")
    blocked = loop.DriveOutcome(ok=False, failure_class=loop.CLASS_CONFIG_BLOCKED, summary="python not found")

    def planned(later: float = 0) -> str:
        now = time.time() + later
        config = sup.load_supervisor_config(store.dir / "supervisor.json")
        report = sup.build_report(store, now_epoch=now, supervisor_config=config)
        return sup.plan_actions(report, {}, config, now_epoch=now, snapshot=[])["agents"]["lead"]["state"]

    beats, plans, unread = [], [], []
    read_text = Path.read_text

    def cannot_read_the_report(path, *args, **kwargs):
        if path.name == "lead.heartbeat":
            raise PermissionError(13, "held by another program")
        return read_text(path, *args, **kwargs)

    def while_parked(_seconds):
        beats.append(store.read_heartbeat("lead"))
        if len(beats) == 2:
            assert cli.main(["--root", str(store.root), "request-restart", "--for", "lead", "--from", "desk",
                             "--force-protected"]) == 0
        if len(beats) > 1:
            plans.append(planned())
            with monkeypatch.context() as held:    # the copy still runs; one look cannot read its report
                held.setattr(Path, "read_text", cannot_read_the_report)
                unread.append(planned())

    loop.run_loop(store, "lead", lambda _record: blocked, sleep=while_parked, clock=lambda: 0.0, max_polls=4,
                  k_poison=0, k_escalate=0, on_escalate=lambda info: notify(info, disposed=False))
    [notice] = [m for m in store.messages_for("desk") if m.sender == "lead"]
    assert "Without a recent report, the supervisor may stop a copy that still runs" in notice.body
    assert beats[-1] > beats[0] and plans and set(plans) == {"LIVE_PROTECTED_REFUSED"}
    assert set(unread) == {"HEARTBEAT_UNREADABLE"}    # one failed look is not a missing report (#1379)
    assert planned(later=3600) == "MANUAL_RESTART"    # the copy was stopped: no report since


@pytest.mark.parametrize("promoted, held", [(False, False), (True, False), (False, True)],
                         ids=["parked-for-good", "restart-tries-again", "held-by-a-lead-loop"])
def test_the_skip_command_of_a_parked_notice_lets_the_agent_take_the_next_message(tmp_path, monkeypatch, promoted,
                                                                                  held):
    """The real loop parks; the reader runs the printed command; the same running copy takes the next message."""
    store = _team(tmp_path, monkeypatch, liaison="desk")
    monkeypatch.delenv("AGENTTALK_LEAD_LOOP_LEASE", raising=False)
    if held:    # a running controller owns the mailbox, as this test process
        store.set_managed_lead_loop("beta")
        assert store.acquire_lead_loop_lease("beta", owner_pid=os.getpid(), now=time.time(), lease_id="controller")
    stuck = store.send(sender="desk", recipient="beta", kind="message", body="first")
    store.send(sender="desk", recipient="beta", kind="message", body="second")
    notify = cli._dead_letter_notifier(store, "beta")
    taken, printed = [], []

    def drive(record):
        taken.append(record["body"])
        if record["body"] == "first" and promoted:    # never started, twice: the loop itself parks it for one retry
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS,
                                     summary=f"{loop.NEVER_STARTED_SUMMARY_PREFIX}: python not found")
        if record["body"] == "first":
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_CONFIG_BLOCKED, summary="python not found")
        return loop.DriveOutcome(ok=True)

    def while_parked(_seconds):
        notices = [m for m in store.messages_for("desk") if m.sender == "beta"]
        if not notices or printed:
            return
        printed.append(notices[0].body)
        if not promoted:
            command = notices[0].body.split("To skip: ")[1].split()
            assert command == ["agenttalk", "ack", "--for", "beta", "--id", stuck.id]
            skip = ["--root", str(store.root), *command[1:]]
            if held:
                assert notices[0].body.count("have the work sent again") == 1
                assert "Only after it succeeds, restart what you stopped and have the work sent again. To skip: " in (
                    notices[0].body)
                assert cli.main(skip) == 7 and store.cursor("beta") < stuck.id
                assert store.release_lead_loop_lease("beta", lease_id="controller")
            else:
                assert "lead loop" not in notices[0].body
                assert "skip that message and have the work sent again. " in notices[0].body
            assert cli.main(skip) == 0

    loop.run_loop(store, "beta", drive, sleep=while_parked, clock=lambda: 0.0, max_polls=6, wrapper_generation="one",
                  commit_gate=DetectionCommitGate(store, "beta", PolicySnapshot.inactive(agent="beta"), fence="one"),
                  k_poison=0, k_escalate=2 if promoted else 0, on_escalate=lambda info: notify(info, disposed=False))
    [body] = printed
    assert ("agenttalk ack" in body) is not promoted, body
    assert taken == (["first", "first"] if promoted else ["first", "second"])


@pytest.mark.parametrize("marker", [1, "", None], ids=["number", "empty", "absent"])
def test_a_damaged_retry_marker_does_not_hide_the_skip_command(tmp_path, monkeypatch, marker):
    """The loop retries only for a non-empty text, so only that may leave the command out."""
    store = _team(tmp_path, monkeypatch, liaison="desk")
    monkeypatch.setattr(Store, "attempt_record", lambda *_args: {"promoted_by_generation": marker})
    _reader, body = _notice(store, "parked", "beta")
    assert "To skip: agenttalk ack --for beta --id " in body, body


def test_a_lead_loop_check_that_cannot_be_read_prints_the_steps(tmp_path, monkeypatch):
    store = _team(tmp_path, monkeypatch, liaison="desk")

    def fail(*_args):
        raise OSError("cannot read")

    monkeypatch.setattr(Store, "is_managed_lead_loop", fail)
    _reader, body = _notice(store, "parked", "beta")
    assert "If a managed lead loop owns the mailbox" in body and "To skip: agenttalk ack --for beta" in body, body


def test_a_managed_lead_loop_gets_the_steps_also_when_its_lease_cannot_be_read(tmp_path, monkeypatch):
    store = _team(tmp_path, monkeypatch, liaison="desk")
    store.set_managed_lead_loop("beta")
    monkeypatch.setattr(Store, "read_lead_loop_lease", lambda *_args, **_kwargs: None)  # what a busy file gives
    _reader, body = _notice(store, "parked", "beta")
    assert "If a managed lead loop owns the mailbox" in body and "To skip: agenttalk ack --for beta" in body, body
