"""#1342, "Cards and notices for a person": the commands that a card or a notice gives work when copied."""

import json
import re
from datetime import datetime, timezone

import pytest

from agenttalk import cli
from agenttalk import supervisor as sup
from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from agenttalk.wrapper.loop import CLASS_POISON, DriveOutcome
from test_1342_first_three import failing_notice
from test_dead_letter import _always, _runloop
from test_supervisor import _plan, _ready, _report, _snap


def _team(tmp_path) -> Store:
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    store.set_operator_facing("lead")
    return store


def _run(tmp_path, *argv: str) -> int:
    try:
        return cli.main(["--root", str(tmp_path), *argv])
    except SystemExit as refused:  # a command refused before it starts
        return refused.code


def _rec_line(tmp_path, capsys) -> str:
    """The advice printed under the hold's card, before the next card."""
    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", "lead") == 0
    lines = capsys.readouterr().out.splitlines()
    card = next(i for i, line in enumerate(lines) if "config-blocked hold: beta" in line)
    under = []
    for line in lines[card + 1 :]:
        if line.startswith("  [") or not line.startswith("     "):
            break
        under.append(line)
    return next((line for line in under if line.strip().startswith("rec:")), "")


# part 2: a hold with no question left still says what frees the agent


def test_a_compliance_breaker_hold_names_the_reset_and_following_it_clears_the_card(tmp_path, capsys):
    store = _team(tmp_path)
    store.write_config_blocked_hold("beta", summary="owed_action_compliance_breaker")

    rec = _rec_line(tmp_path, capsys)

    found = re.search(r"agenttalk (commit-gate --for beta reset --from <lead> --reason <why>)", rec)
    assert found, rec
    command = found[1]
    argv = command.replace("<lead>", "lead").replace("<why>", "repaired").split()
    assert _run(tmp_path, *argv) == 0
    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", "lead") == 0
    assert "config-blocked hold: beta" not in capsys.readouterr().out


def test_another_hold_says_to_repair_it_and_start_the_agent_again(tmp_path, capsys):
    store = _team(tmp_path)
    store.write_config_blocked_hold("beta", summary="python not found")

    rec = _rec_line(tmp_path, capsys)

    found = re.search(r"agenttalk (request-restart --for beta --from lead)", rec)
    assert found and "commit-gate" not in rec and "Repair what it names" in rec, rec
    assert "--force-protected" not in rec and "needs a running supervisor" in " ".join(rec.split())
    command = found[1]
    assert _run(tmp_path, *command.split()) == 0
    assert store.read_config_blocked_hold("beta")  # restarting is what clears it; nothing is deleted here


# part 6: a lead or the operator-facing agent is protected: its restart needs --force-protected (P1)


def _protected_team(tmp_path) -> Store:
    store = Store(tmp_path)
    store.init(["lead", "beta", "chief"])
    store.set_operator_facing("lead")
    store.set_role("chief", "lead")
    return store


@pytest.mark.parametrize("held", ["lead", "chief"], ids=["operator-facing", "role-lead"])
def test_a_protected_agent_held_back_gets_a_restart_that_the_supervisor_accepts(tmp_path, capsys, held):
    store = _protected_team(tmp_path)
    store.write_config_blocked_hold(held, summary="python not found")

    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", "lead") == 0
    out = " ".join(capsys.readouterr().out.split())
    found = re.search(rf"agenttalk (request-restart --for {held} --from lead --force-protected)", out)
    assert found and "needs a running supervisor" in out, out
    assert _run(tmp_path, *found[1].split()) == 0
    marker = store.read_restart_request(held)
    assert marker["force_protected_authorized"] is True and marker["force_protected_authorized_by"] == "lead"


@pytest.mark.parametrize("target", ["lead", "chief"], ids=["operator-facing", "role-lead"])
def test_a_restart_of_a_protected_agent_without_the_flag_is_refused_at_once(tmp_path, capsys, target):
    """The supervisor can only refuse such a request, so nothing is stored; the refusal gives the whole command."""
    store = _protected_team(tmp_path)
    capsys.readouterr()
    assert _run(tmp_path, "request-restart", "--for", target, "--from", "lead") == 2
    err = " ".join(capsys.readouterr().err.split())
    assert err.endswith(f"Run: agenttalk request-restart --for {target} --from lead --force-protected"), err
    assert "nothing was queued" in err
    assert store.read_restart_request(target) is None
    # re-arming only the restart budget kills nothing, so it needs no flag
    assert _run(tmp_path, "request-restart", "--for", target, "--from", "lead", "--clear-restart-budget") == 0


def test_a_restart_of_a_plain_agent_is_queued_as_before(tmp_path, capsys):
    store = _protected_team(tmp_path)
    assert _run(tmp_path, "request-restart", "--for", "beta", "--from", "lead") == 0
    assert store.read_restart_request("beta")["force_protected"] is False


# part 8: the card names the agent that may ask for the restart: the liaison, else the only lead


@pytest.mark.parametrize(
    "liaison, held",
    [("desk", "lead"), ("desk", "beta"), (None, "lead"), (None, "beta")],
    ids=["liaison-lead-held", "liaison-plain-held", "sole-lead-held", "sole-lead-plain-held"],
)
def test_the_card_names_who_may_ask_for_the_restart(tmp_path, capsys, liaison, held):
    from agenttalk import web

    store = Store(tmp_path)
    store.init(["lead", "beta", "desk"])
    store.set_role("lead", "lead")
    if liaison:
        store.set_operator_facing(liaison)
    requester = liaison or "lead"
    store.write_config_blocked_hold(held, summary="python not found")
    flag = " --force-protected" if held == "lead" else ""
    wanted = rf"agenttalk (request-restart --for {held} --from {requester}{flag})(?! --force)"

    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", requester) == 0
    command = re.search(wanted, " ".join(capsys.readouterr().out.split()))
    items = web._collect_web_attention_items(store, ["lead", "beta", "desk"], requester)  # noqa: SLF001
    [card] = [item for item in items if item.get("title") == f"config-blocked hold: {held}"]
    assert command and re.search(wanted, json.dumps(card)), json.dumps(card)

    assert _run(tmp_path, *command[1].split()) == 0
    [stored] = list(store.state_dir.glob("*.restart-request"))
    marker = store.read_restart_request(held)
    assert stored.name == f"{held}.restart-request" and marker["authority_result"] == "authorized"
    assert marker["requested_by"] == requester and marker["force_protected_authorized"] is bool(flag)


def test_with_no_liaison_and_no_lead_the_card_says_to_name_a_liaison_first(tmp_path, capsys):
    """Nobody may ask for a restart then (set_role keeps at most one lead, so this is the case without a requester)."""
    store = Store(tmp_path)
    store.init(["lead", "beta", "desk"])
    store.write_config_blocked_hold("beta", summary="python not found")
    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", "desk") == 0
    out = " ".join(capsys.readouterr().out.split())
    first = re.search(r"agenttalk (roster set-operator-facing <agent>)", out)
    then = re.search(r"agenttalk (request-restart --for beta --from <agent>)(?! --force)", out)
    assert first and then, out
    assert _run(tmp_path, *first[1].replace("<agent>", "desk").split()) == 0
    assert _run(tmp_path, *then[1].replace("<agent>", "desk").split()) == 0
    assert store.read_restart_request("beta")["requested_by"] == "desk"


# round 13: the web page gets the card's advice too, and the older notices' restart command works when copied


@pytest.mark.parametrize("actions", [False, True], ids=["read-only", "actions-on"])
def test_the_web_page_shows_what_to_do_for_a_held_back_agent(tmp_path, capsys, actions):
    from agenttalk import web

    store = _team(tmp_path)
    store.write_config_blocked_hold("beta", summary="python not found")

    wire = web.build_attention(web.RootDescriptor(store, "team"), actions_enabled=actions)["items"]
    [card] = [item for item in wire if item["title"] == "config-blocked hold: beta"]
    advice = " ".join(str(card.get("recommendation", "")).split())
    command = re.search(r"agenttalk (request-restart --for beta --from lead)(?! --force)", advice)
    assert command and "without one, start beta again the way it was started" in advice, card
    stored = len(store.valid_messages())
    assert _run(tmp_path, *command[1].split()) == 0
    assert store.read_restart_request("beta")["authority_result"] == "authorized"
    assert len(store.valid_messages()) == stored


def _restart_command(body: str) -> list[str]:
    """The request-restart command a notice prints, as typed in a plain terminal (no agent identity set)."""
    found = re.search(r"agenttalk (request-restart(?: --[a-z-]+(?: [A-Za-z0-9_.-]+)?)+)", body)
    assert found, body
    return found[1].split()


def test_the_older_notices_give_a_restart_command_that_works_when_copied(tmp_path, capsys, monkeypatch):
    store = _team(tmp_path)
    monkeypatch.setattr(cli, "_supervisor_running", lambda store: True)
    (store.dir / "supervisor.json").write_text('{"agents": {"beta": {"auto_restart": true}}}', encoding="utf-8")
    info = {"msg_id": "20990101-000000-000000-AbCd", "agent": "beta", "from": "lead", "kind": "message"}
    assert cli._dead_letter_notifier(store, "beta")(
        {**info, "attempts": 3, "failure_class": "config_blocked", "summary": "python not found"}, disposed=False
    )
    assert cli._launch_config_blocked_notifier(store, "beta")("python not found")
    bodies = {m.subject: m.body for m in store.messages_for("lead")}
    for subject in ("wrapper config-blocked", "wrapper launch config-blocked"):
        if earlier := store.read_restart_request("beta"):
            assert store.clear_restart_request("beta", earlier["request_id"])
        stored = len(store.valid_messages())
        capsys.readouterr()
        assert _run(tmp_path, *_restart_command(bodies[subject])) == 0, (subject, capsys.readouterr().err)
        assert store.read_restart_request("beta")["requested_by"] == "lead", subject
        assert len(store.valid_messages()) == stored


# part 3: with two copies in the dead letters, the notice points at the one it just set aside


def test_the_set_aside_notice_brings_back_the_copy_it_set_aside(tmp_path, capsys):
    store = _team(tmp_path)
    message = store.send(sender="lead", recipient="beta", body="the newer copy")
    older = store.dead_letter_dir / "beta" / f"{message.id}.json"
    older.parent.mkdir(parents=True)
    older.write_text(json.dumps({**message.to_dict(), "body": "the older copy"}), encoding="utf-8")
    notifier = cli._dead_letter_notifier(store, "beta")

    _runloop(
        store,
        drive=_always(DriveOutcome(ok=False, failure_class=CLASS_POISON, summary="bad")),
        on_dead_letter=lambda info: notifier(info, disposed=True),
    )

    (notice,) = [m for m in store.messages_for("lead") if m.subject == "dead-letter notice"]
    kept = re.search(r"agenttalk dead-letter show --agent beta --id (\S+)", notice.body)[1]
    assert kept != message.id and kept.startswith(message.id)
    assert f"dead-letter requeue --agent beta --id {kept}" in notice.body
    assert notice.meta["dl_msg_id"] == kept
    capsys.readouterr()
    assert _run(tmp_path, "dead-letter", "show", "--agent", "beta", "--id", kept) == 0
    shown = capsys.readouterr().out
    assert "the newer copy" in shown and "the older copy" not in shown


# part 4: the tip under `dead-letter list` names who may resolve


@pytest.mark.parametrize("liaison", [True, False], ids=["liaison", "sole-lead"])
def test_the_list_tip_can_be_copied(tmp_path, capsys, monkeypatch, liaison):
    monkeypatch.delenv("AGENTTALK_SELF", raising=False)
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    if liaison:
        store.set_operator_facing("lead")
    else:
        store.set_role("lead", "lead")
    message = store.send(sender="lead", recipient="beta", body="poison")
    store.dead_letter(
        "beta",
        recv_api.next_record(store, "beta"),
        reason="failed",
        failure_class="poison_eligible",
        at="2026-12-25T00:00:00Z",
    )
    capsys.readouterr()
    assert _run(tmp_path, "dead-letter", "list") == 0
    tip = next(line for line in capsys.readouterr().out.splitlines() if "tip:" in line)

    command = re.search(r"`agenttalk (dead-letter resolve [^`]*)`", tip)[1]
    argv = command.replace("--agent A", "--agent beta").replace("--id ID", f"--id {message.id}")
    argv = argv.replace("--reason ...", "--reason handled").split()
    assert _run(tmp_path, *argv) == 0
    assert store.list_dead_letters("beta")  # resolving keeps the message


# part 5: the "repeatedly FAILING" notice names the message's own file, the sure way to read exactly that message


def _named_file(tmp_path, body: str, message) -> str:
    path = re.search(r"open its file (\S+) in the project folder", body)
    assert path, body
    assert path[1] == f".agenttalk/messages/{message.id}.json"
    assert "the first unread message, which can be another one by now" in body
    return (tmp_path / path[1]).read_text(encoding="utf-8")


def test_a_managed_lead_with_a_backlog_can_still_read_the_failing_message(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(Store, "is_managed_lead_loop", lambda store, agent: agent == "beta")
    monkeypatch.setattr(Store, "lead_loop_active_owner", lambda store, agent: {"owner_pid": 1, "lease_id": "x"})
    store, message, body = failing_notice(tmp_path, disposed=False)
    for n in range(10):  # sync lists only the ten newest unread messages, so the failing one drops out
        store.send(sender="lead", recipient="beta", body=f"later {n}")
    assert _run(tmp_path, *re.search(r"agenttalk (sync --for beta)", body)[1].split()) == 0
    assert message.id not in capsys.readouterr().out

    assert "the work to do" in _named_file(tmp_path, body, message)
    assert store.cursor("beta") == ""  # reading the file moved nothing


def test_after_the_read_position_moved_the_file_still_holds_this_message(tmp_path, capsys):
    store, message, body = failing_notice(tmp_path, disposed=False)
    store.advance_cursor("beta", message.id)  # by the time the person reads the notice
    assert _run(tmp_path, *re.search(r"agenttalk (recv --for beta --limit 1)", body)[1].split()) == 0
    assert "the one after" in capsys.readouterr().out

    assert "the work to do" in _named_file(tmp_path, body, message)


# part 7: resolving the copy set aside a second time also closes the "repeatedly FAILING" question before it


def _open_notices(store) -> list[str]:
    from agenttalk import threads as th

    messages = store.valid_messages()
    rows = th.derive_threads(
        messages, agent="lead", cursor=messages[-1].id, closed_rids=cli._closed_rids(store, "lead")
    )
    notices = {m.meta["request_id"]: m for m in messages if m.subject == "dead-letter notice"}
    return sorted(
        notices[t.request_id].meta["dl_disposed"]
        for t in rows
        if t.request_id in notices and t.operator_state == "pending"
    )


def test_resolving_the_second_copy_closes_the_failing_question_before_it(tmp_path, capsys):
    store = _team(tmp_path)
    message = store.send(sender="lead", recipient="beta", body="the newer copy")
    older = store.dead_letter_dir / "beta" / f"{message.id}.json"  # set aside once before, then sent again
    older.parent.mkdir(parents=True)
    older.write_text(json.dumps({**message.to_dict(), "body": "the older copy"}), encoding="utf-8")
    notifier = cli._dead_letter_notifier(store, "beta")
    info = {
        "msg_id": message.id,
        "agent": "beta",
        "from": "lead",
        "kind": "message",
        "attempts": 20,
        "failure_class": "known_global_infra",
        "summary": "the service did not answer",
    }
    assert notifier(info, disposed=False)  # "repeatedly FAILING", not set aside yet
    _runloop(
        store,
        drive=_always(DriveOutcome(ok=False, failure_class=CLASS_POISON, summary="bad")),
        on_dead_letter=lambda info: notifier(info, disposed=True),
        now_iso=_utc_now,
    )
    assert _open_notices(store) == ["false", "true"]
    (kept,) = [d["message_id"] for d in store.list_dead_letters("beta") if d["message_id"] != message.id]

    assert (
        _run(
            tmp_path, "dead-letter", "resolve", "--agent", "beta", "--id", kept, "--from", "lead", "--reason", "handled"
        )
        == 0
    )
    assert _open_notices(store) == []


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# round 13: a question sent after that copy was set aside is about a later failure and stays open


def test_a_failing_question_sent_after_the_second_copy_was_set_aside_stays_open(tmp_path, capsys):
    from agenttalk import threads as th

    store = _team(tmp_path)
    message = store.send(sender="lead", recipient="beta", body="the newer copy")
    older = store.dead_letter_dir / "beta" / f"{message.id}.json"  # set aside once before, then sent again
    older.parent.mkdir(parents=True)
    older.write_text(json.dumps({**message.to_dict(), "body": "the older copy"}), encoding="utf-8")
    notifier = cli._dead_letter_notifier(store, "beta")
    info = {
        "msg_id": message.id,
        "agent": "beta",
        "from": "lead",
        "kind": "message",
        "attempts": 20,
        "failure_class": "known_global_infra",
        "summary": "the service did not answer",
    }
    assert notifier(info, disposed=False)  # the second time: "repeatedly FAILING"
    _runloop(
        store,
        drive=_always(DriveOutcome(ok=False, failure_class=CLASS_POISON, summary="bad")),
        on_dead_letter=lambda info: notifier(info, disposed=True),
        now_iso=_utc_now,
    )
    (kept,) = [d["message_id"] for d in store.list_dead_letters("beta") if d["message_id"] != message.id]
    assert notifier({**info, "requeue_generation": "third"}, disposed=False)  # it came back and fails again
    (third,) = [m for m in store.valid_messages() if m.subject == "dead-letter notice"][-1:]
    assert _open_notices(store) == ["false", "false", "true"]
    stored = len(store.valid_messages())

    assert (
        _run(
            tmp_path, "dead-letter", "resolve", "--agent", "beta", "--id", kept, "--from", "lead", "--reason", "handled"
        )
        == 0
    )
    assert _open_notices(store) == ["false"]
    messages = store.valid_messages()
    rows = th.derive_threads(
        messages, agent="lead", cursor=messages[-1].id, closed_rids=cli._closed_rids(store, "lead")
    )
    assert {t.request_id: t.operator_state for t in rows}[third.meta["request_id"]] == "pending"
    assert len(store.valid_messages()) == stored + 2  # one answer each to the two questions it closed


# part 9: that closes only the "repeatedly FAILING" notice, never a config-blocked question with the same flags;
# part 11 and 12: whichever copy is resolved, with or without a hold marker


@pytest.mark.parametrize("copy", ["newer", "older"])
@pytest.mark.parametrize("hold", [True, False])
def test_resolving_either_copy_leaves_a_config_blocked_question_open(tmp_path, capsys, copy, hold):
    from agenttalk import threads as th

    store = _team(tmp_path)
    message = store.send(sender="lead", recipient="beta", body="the newer copy")
    older = store.dead_letter_dir / "beta" / f"{message.id}.json"
    older.parent.mkdir(parents=True)
    older.write_text(json.dumps({**message.to_dict(), "body": "the older copy"}), encoding="utf-8")
    notifier = cli._dead_letter_notifier(store, "beta")
    info = {"msg_id": message.id, "agent": "beta", "from": "lead", "kind": "message", "attempts": 3}
    assert notifier({**info, "failure_class": "known_global_infra", "summary": "no answer"}, disposed=False)
    store.write_config_blocked_hold("beta", summary="python not found")
    assert notifier({**info, "failure_class": "config_blocked", "summary": "python not found"}, disposed=False)
    _runloop(
        store,
        drive=_always(DriveOutcome(ok=False, failure_class=CLASS_POISON, summary="bad")),
        on_dead_letter=lambda info: notifier(info, disposed=True),
        now_iso=_utc_now,
    )
    (newer,) = [d["message_id"] for d in store.list_dead_letters("beta") if d["message_id"] != message.id]
    kept = newer if copy == "newer" else message.id
    if not hold:
        store.clear_config_blocked_hold("beta")

    assert (
        _run(
            tmp_path, "dead-letter", "resolve", "--agent", "beta", "--id", kept, "--from", "lead", "--reason", "handled"
        )
        == 0
    )
    messages = store.valid_messages()
    rows = {
        t.request_id: t
        for t in th.derive_threads(
            messages, agent="lead", cursor=messages[-1].id, closed_rids=cli._closed_rids(store, "lead")
        )
    }
    states = {
        m.subject: rows[m.meta["request_id"]].operator_state
        for m in messages
        if m.meta.get("dead_letter") == "true" and m.meta.get("dl_disposed") == "false"
    }
    assert states == {"dead-letter notice": "answered", "wrapper config-blocked": "pending"}, states


def test_a_wrapper_parked_on_its_setup_keeps_its_question_when_the_older_copy_is_resolved(tmp_path, capsys):
    """A running wrapper parks on a config denial without writing a hold marker (#1342 part 12)."""
    from agenttalk import threads as th
    from agenttalk.wrapper.loop import CLASS_CONFIG_BLOCKED

    store = _team(tmp_path)
    message = store.send(sender="lead", recipient="beta", body="the message")
    older = store.dead_letter_dir / "beta" / f"{message.id}.json"
    older.parent.mkdir(parents=True)
    older.write_text(json.dumps({**message.to_dict(), "body": "the older copy"}), encoding="utf-8")
    notifier = cli._dead_letter_notifier(store, "beta")
    _runloop(
        store,
        drive=_always(DriveOutcome(ok=False, failure_class=CLASS_CONFIG_BLOCKED, summary="exec denied")),
        on_escalate=lambda info: notifier(info, disposed=False),
        max_polls=3,
    )
    (question,) = [m for m in store.valid_messages() if m.meta.get("config_blocked") == "true"]
    assert question.meta["dl_msg_id"] == message.id and store.read_config_blocked_hold("beta") is None

    assert (
        _run(
            tmp_path,
            "dead-letter",
            "resolve",
            "--agent",
            "beta",
            "--id",
            message.id,
            "--from",
            "lead",
            "--reason",
            "handled",
        )
        == 0
    )
    messages = store.valid_messages()
    rows = th.derive_threads(
        messages, agent="lead", cursor=messages[-1].id, closed_rids=cli._closed_rids(store, "lead")
    )
    assert {t.request_id: t.operator_state for t in rows}[question.meta["request_id"]] == "pending"


# part 10: the refusal's command keeps the options the person gave


def test_the_refusal_keeps_the_acknowledgement_and_the_reason(tmp_path, capsys):
    store = _protected_team(tmp_path)
    capsys.readouterr()
    given = ["request-restart", "--for", "chief", "--from", "lead", "--acknowledge-live-protected-kill"]
    assert _run(tmp_path, *given, "--reason", "repaired") == 2
    err = " ".join(capsys.readouterr().err.split())
    command = re.search(r"agenttalk (request-restart --for chief --from lead --force-protected\S*(?: \S+)*?)$", err)
    assert command, err
    argv = command[1].split()
    assert "--acknowledge-live-protected-kill" in argv and argv[argv.index("--reason") + 1] == "repaired", err
    assert _run(tmp_path, *argv) == 0
    [stored] = list(store.state_dir.glob("*.restart-request"))
    marker = store.read_restart_request("chief")
    assert marker["acknowledge_live_protected_kill_authorized"] is True and marker["reason"] == "repaired"


# While a protected agent has reported in lately, the supervisor also wants the live-kill acknowledgement (#1342).

KILL = "--acknowledge-live-protected-kill"


def _card_command(tmp_path, capsys, held, asker):
    capsys.readouterr()
    assert _run(tmp_path, "attention", "--for", asker) == 0
    out = " ".join(capsys.readouterr().out.split())
    found = re.search(rf"agenttalk (request-restart --for {held} --from {asker}(?: --force-protected)?)", out)
    assert found, out
    return found[1].split(), out


def _decides(store, held, *, stale, running=True):
    """The supervisor's own decision on the request now stored for ``held``: (action, state, kill first).
    ``stale`` is the heartbeat, the only thing it looks at; ``running`` keeps the program in the process list."""
    marker = sup._restart_request_with_live_authority(store, store.read_restart_request(held))
    report = _report(protected=held in store.protected_agents(), heartbeat_stale=stale, restart_request=marker)
    state = {"agents": {"worker": _ready(backoff_next_epoch=0)}}
    plan = _plan(report, state, snapshot=_snap() if running else [])
    return plan["action"], plan["state"], plan.get("kill_first", False)


REFUSED = (sup.REFUSE_PROTECTED, "LIVE_PROTECTED_REFUSED", False)


def _advice(card):
    """The card's advice from its first word: nothing unconditional may come before the restart command."""
    return card.split(" rec: ", 1)[1]


@pytest.mark.parametrize("held", ["chief", "lead"], ids=["lead", "liaison"])
def test_the_card_names_the_acknowledgement_that_a_running_protected_agent_needs(tmp_path, capsys, held):
    store = _protected_team(tmp_path)
    store.write_config_blocked_hold(held, summary="python not found")

    command, card = _card_command(tmp_path, capsys, held, "lead")

    choice = f"Repair what it names. Only if you want {held} to restart, run agenttalk request-restart --for {held} "
    assert _advice(card).startswith(choice), card
    assert f"As long as {held} has reported in lately (a fresh heartbeat), only a liaison can" in card, card
    assert f"stays waiting: once {held}'s last report gets old, it may stop {held}'s program, if one" in card, card
    assert "still stops" not in card and "Ask for a restart" not in card, card
    assert f"While {held} runs" not in card and KILL not in command and "no liaison yet" not in card, card
    assert _run(tmp_path, *command) == 0
    # the heartbeat decides, not the program: fresh without a program is refused, old with one is stopped
    assert _decides(store, held, stale=False) == _decides(store, held, stale=False, running=False) == REFUSED
    assert _decides(store, held, stale=True) == (sup.RELAUNCH, "MANUAL_RESTART", True)
    assert _decides(store, held, stale=True, running=False)[0] == sup.RELAUNCH
    assert _run(tmp_path, *command, KILL) == 0
    assert _decides(store, held, stale=False)[0] == sup.RELAUNCH


def test_the_card_of_an_ordinary_agent_has_no_acknowledgement(tmp_path, capsys):
    store = _protected_team(tmp_path)
    store.write_config_blocked_hold("beta", summary="python not found")

    command, card = _card_command(tmp_path, capsys, "beta", "lead")

    assert KILL not in card
    assert _advice(card).startswith("Repair what it names, then run agenttalk request-restart --for beta "), card
    assert _run(tmp_path, *command) == 0
    assert _decides(store, "beta", stale=False)[0] == sup.RELAUNCH


@pytest.mark.parametrize("named", ["chief", "beta"], ids=["the-lead-itself", "another-agent"])
def test_a_sole_lead_is_told_to_name_a_liaison_and_to_put_it_after_from(tmp_path, capsys, named):
    store = Store(tmp_path)
    store.init(["chief", "beta"])
    store.set_role("chief", "lead")
    store.write_config_blocked_hold("chief", summary="python not found")

    command, card = _card_command(tmp_path, capsys, "chief", "chief")

    hint = "There is no liaison yet: agenttalk roster set-operator-facing <agent>, then use that agent after --from."
    assert card.count(hint) == 1, card
    assert _advice(card).startswith("Repair what it names. Only if you want chief to restart, run agenttalk "), card
    assert _run(tmp_path, *command, KILL) == 0
    assert _decides(store, "chief", stale=False) == REFUSED
    assert _run(tmp_path, "roster", "set-operator-facing", named) == 0
    command[command.index("--from") + 1] = named  # what the card says to do
    assert _run(tmp_path, *command, KILL) == 0
    assert _decides(store, "chief", stale=False)[0] == sup.RELAUNCH
    assert _card_command(tmp_path, capsys, "chief", named)[0] == command  # the card shown again names it too
