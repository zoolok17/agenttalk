"""#1037: a task broadcast gives every delivered member its own row, and the sender one combined row.

Each member's row comes from its own copy and the ordinary task replay; the sender's row has a question broadcast's
shape (audience, responded, pending), where a member has responded only when its own task replay has ended. The
lead's result (``terminal_responses``) appears only when every delivered member has finished.
"""

import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from agenttalk import checkpoint, cli, coordination_stall, deadman, doctor, lead_loop_cadence, lead_relay, threads, web
from agenttalk import store as store_mod
from agenttalk.store import Store
from agenttalk.wrapper import recv_api

RID = "tb-1"


def run(root, *args):
    try:
        return cli.main(["--root", str(root), *args])
    except SystemExit as exc:
        return int(exc.code or 0)


@pytest.fixture
def team(tmp_path, capsys):
    """lead broadcasts one task to the builders alpha and beta; gamma is on the team but gets no copy."""
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta", "gamma"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.set_role(seat, "builder")
    for seat in ("alpha", "beta", "gamma"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(tmp_path, "broadcast", "--from", "lead", "--to-role", "builder", "--kind", "task",
               "--meta", f"request_id={RID}", "-m", "work", "--quiet") == 0
    capsys.readouterr()
    return store


def answer(store, seat, kind="task-response", **meta):
    return store.send(sender=seat, recipient="lead", kind=kind, body="x", meta={"request_id": RID, **meta})


def row(store, seat, cursor=""):
    rows = threads.derive_threads(store.valid_messages(), agent=seat, cursor=cursor,
                                  retired=set(store.retired_agents()))
    return next((t for t in rows if t.request_id == RID), None)


def result(store):
    return threads.terminal_responses(store.valid_messages(), "lead", retired=set(store.retired_agents())).get(RID)


def sender_view(store, cursor=""):
    t = row(store, "lead", cursor)
    return t.state, t.audience, t.responded, t.pending


def test_every_delivered_member_gets_its_own_row_and_the_sender_one_combined_row(team):
    for seat in ("alpha", "beta"):
        t = row(team, seat)
        assert (t.state, t.opener_recipient, t.peer, t.is_broadcast) == ("owed-inbound", seat, "lead", False)
    assert row(team, "lead").is_broadcast
    assert sender_view(team) == ("open-outbound", ["alpha", "beta"], [], ["alpha", "beta"])
    assert row(team, "gamma") is None


def test_check_with_epoch_and_gates_is_current_for_every_member(team, capsys):
    for seat in ("lead", "alpha", "beta"):
        assert run(team.root, "check", "--for", seat, "--to-request", RID, "--epoch", "--gates") == 0, seat
    assert run(team.root, "check", "--for", "gamma", "--to-request", RID) == 4  # no copy: unknown, as before


def test_accepted_wakes_the_sender_but_never_counts_as_responded(team):
    accepted = answer(team, "alpha", status="accepted")
    assert sender_view(team) == ("reply-waiting", ["alpha", "beta"], [], ["alpha", "beta"])
    assert sender_view(team, cursor=accepted.id) == ("open-outbound", ["alpha", "beta"], [], ["alpha", "beta"])
    assert row(team, "alpha").state == "owed-inbound"  # still owes the completion
    assert result(team) is None


def test_chatter_never_counts_and_never_wakes_the_sender(team):
    answer(team, "alpha", kind="message")
    assert sender_view(team) == ("open-outbound", ["alpha", "beta"], [], ["alpha", "beta"])
    assert row(team, "alpha").state == "owed-inbound"


@pytest.mark.parametrize("meta", [{"status": "done"}, {"status": "declined", "reason": "no"}, {"verdict": "GO"}],
                         ids=["done", "declined", "legacy-verdict-only"])
def test_a_finished_member_closes_only_its_own_row(team, meta):
    answer(team, "alpha", **meta)
    assert row(team, "alpha").state == "closed"
    assert row(team, "beta").state == "owed-inbound"  # another member's answer is not replayed on beta's row
    assert sender_view(team)[1:] == (["alpha", "beta"], ["alpha"], ["beta"])
    assert result(team) is None


def test_the_lead_result_appears_only_when_every_delivered_member_has_finished(team):
    answer(team, "alpha", status="done")
    answer(team, "gamma", status="done")  # gamma has no copy: it cannot finish the request
    assert result(team) is None and sender_view(team)[2] == ["alpha"]
    last = answer(team, "beta", status="done")
    assert result(team) == (min(team.valid_messages(), key=lambda m: m.id), last)
    assert sender_view(team, cursor=last.id) == ("closed", ["alpha", "beta"], ["alpha", "beta"], [])


def test_a_note_with_the_broadcast_id_is_not_a_copy(team, capsys):
    team.send(sender="lead", recipient="gamma", kind="message", body="fyi",
              meta={"request_id": RID, "broadcast_id": RID})
    assert row(team, "gamma") is None
    assert sender_view(team)[1] == ["alpha", "beta"]
    assert run(team.root, "check", "--for", "gamma", "--to-request", RID) == 4


@pytest.mark.parametrize("finished", [False, True], ids=["nobody-finished", "everybody-finished"])
def test_a_rescind_closes_every_row_and_gives_no_result(team, capsys, finished):
    if finished:
        answer(team, "alpha", status="done")
        answer(team, "beta", status="done")
        assert result(team) is not None
    assert run(team.root, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop", "--quiet") == 0
    assert {seat: row(team, seat).state for seat in ("lead", "alpha", "beta")} == dict.fromkeys(
        ("lead", "alpha", "beta"), "closed-superseded")
    assert result(team) is None
    assert run(team.root, "check", "--for", "beta", "--to-request", RID) == 3
    assert recv_api._terminal_state(team, "beta", RID) == (True, True)


def test_a_later_member_answer_by_request_reaches_the_sender_and_closes_only_that_member(team, capsys):
    assert run(team.root, "reply", "--from", "beta", "--to-request", RID, "--kind", "task-response",
               "--meta", "status=done", "-m", "done", "--quiet") == 0
    assert team.valid_messages()[-1].recipient == "lead"
    assert (row(team, "beta").state, row(team, "alpha").state) == ("closed", "owed-inbound")
    assert sender_view(team)[2:] == (["beta"], ["alpha"])


def test_a_later_member_cannot_answer_not_applicable(team, capsys):
    assert run(team.root, "reply", "--from", "beta", "--to-request", RID, "--na", "--quiet") == 2
    assert "--na is not valid on a task thread" in capsys.readouterr().err


def test_a_retired_member_without_an_answer_no_longer_blocks_the_result(team):
    done = answer(team, "alpha", status="done")
    team.retire_agent("beta")
    assert result(team) == (min(team.valid_messages(), key=lambda m: m.id), done)
    assert sender_view(team, cursor=done.id)[2:] == (["alpha"], [])


def test_a_member_that_finished_and_then_retired_keeps_its_answer(team):
    first = answer(team, "beta", status="done")
    last = answer(team, "alpha", status="done")
    team.retire_agent("beta")
    assert sender_view(team, cursor=last.id)[2] == ["alpha", "beta"]
    assert result(team)[1] == last and result(team)[1] != first  # the completing answer does not move


READERS = {
    "check and reply's guard": lambda s: cli._thread_row_for(s, "beta", RID),
    "forwarding gate": lambda s: s._open_thread_for("beta", RID),
    "rename drain check": lambda s: s._drain_check("beta"),
    "coordination stall": lambda s: coordination_stall._thread_rows(
        s, s.valid_messages(), "beta", threads.datetime.now(threads.timezone.utc)),
    "checkpoint": lambda s: checkpoint._collect_bus_state(s, "beta", deadline=time.monotonic() + 60),
    "lead-loop cadence": lambda s: lead_loop_cadence.build_cadence_snapshot(
        s, "beta", now_epoch=time.time())["threads"],
}


@pytest.mark.parametrize("reader", READERS)
def test_every_row_reader_sees_the_later_member_row(team, reader):
    assert RID in repr(READERS[reader](team))


# --- the rest of the row readers (#1037 fix round): every caller of derive_threads, terminal_responses and
# _thread_row_for at 7af77fd8. The usual state: alpha has finished, beta still owes, and everybody has read everything.
def alpha_finished(store):
    done = answer(store, "alpha", status="done")
    for seat in ("lead", "alpha", "beta", "gamma"):
        store.advance_cursor(seat, done.id)
    return done


def json_of(store, capsys, *args):
    capsys.readouterr()
    assert run(store.root, *args, "--json") == 0
    return json.loads(capsys.readouterr().out)


def test_compaction_keeps_the_request_while_a_later_member_owes_it(team):
    alpha_finished(team)
    floor = cli._compute_keep_floor(team, team.load_config(), keep_count=0, keep_age_days=0)[2]
    assert floor["thread"] == min(m.id for m in team.valid_messages())


def test_a_later_member_answer_warns_the_sender_until_read(team):
    answer(team, "beta", status="done")
    assert [w for w in cli._thread_warnings(team, team.load_config()) if w.startswith("lead: 1 unconsumed")]


def test_sync_whoami_composing_and_cadence_show_the_later_member_obligation(team, capsys):
    alpha_finished(team)
    assert RID in [t["request_id"] for t in json_of(team, capsys, "sync", "--for", "beta")["threads"]]
    assert json_of(team, capsys, "whoami", "--for", "beta")["owed"] == 1
    assert run(team.root, "composing", "--from", "beta", "--to-request", RID, "--quiet") == 0


def test_a_scoped_wait_of_a_later_member_wakes_on_the_rescind(team, capsys):
    assert run(team.root, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop", "--quiet") == 0
    assert run(team.root, "wait", "--for", "beta", "--to-request", RID, "--timeout", "1") == 3


def test_the_mail_age_alarm_names_the_later_member_obligation(team):
    alpha_finished(team)
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    stale = deadman.check(team, threshold_seconds=60, now=later)[1]["buckets"]["stale_obligation"]
    assert [(item["agent"], item["request_id"]) for item in stale] == [("beta", RID)]


def test_doctor_counts_the_sender_row_as_open_work(team, monkeypatch):
    alpha_finished(team)
    assert doctor._check_lead_unarmed(team).data["legacy"] == [{"agent": "lead", "open_work": 1}]
    monkeypatch.setattr(doctor, "_STALE_TASK_SECONDS", 0.0)
    assert [s["request_id"] for s in doctor._check_declined_lead_tasks(team).data["stale"]] == [RID]


def test_the_dashboard_shows_the_request_as_open(team):
    alpha_finished(team)
    rows = web._derive_root_thread_sets(team, team.valid_messages(), team.load_config()["agents"], None)
    assert RID in repr(rows.active) and RID not in repr(rows.terminal)


def test_a_relay_waits_for_every_delivered_member(team):
    team.send(sender="gamma", recipient="lead", kind="message", body="tell me", meta={"waiting_on": RID})
    alpha_finished(team)
    assert lead_relay.derive(team.valid_messages(), "lead") == []
    last = answer(team, "beta", status="done")
    assert [(o.seat, o.request_id, o.result_id, o.state) for o in lead_relay.derive(team.valid_messages(), "lead")] == [
        ("gamma", RID, last.id, lead_relay.OWED)]


def test_a_relay_publication_agrees_with_derive_under_its_lock(team):
    """The relay's own publication check (inside the publication lock, lead_relay._publish_once) on the task broadcast:
    it refuses the first member's answer, as derive owes nothing yet, and publishes the completing one."""
    team.send(sender="gamma", recipient="lead", kind="message", body="tell me", meta={"waiting_on": RID})
    first = alpha_finished(team)
    before = len(team.valid_messages())
    with pytest.raises(lead_relay.RelayRefused, match="is not a finished result"):  # the locked precheck itself
        lead_relay.publish_handoff(team, "lead", "gamma", result_id=first.id, body="go on")
    assert len(team.valid_messages()) == before  # nothing was sent
    assert lead_relay.derive(team.valid_messages(), "lead") == []  # and derive agrees: nothing owed yet
    last = answer(team, "beta", status="done")
    owed = lead_relay.derive(team.valid_messages(), "lead")
    assert [(o.seat, o.result_id, o.state) for o in owed] == [("gamma", last.id, lead_relay.OWED)]
    sent, created = lead_relay.publish_handoff(team, "lead", "gamma", result_id=last.id, body="go on")
    assert created and (sent.recipient, sent.meta["relay_of"], sent.meta["relay_request"]) == ("gamma", last.id, RID)
    closed = lead_relay.derive(team.valid_messages(), "lead")
    assert [(o.seat, o.result_id, o.state) for o in closed] == [("gamma", last.id, lead_relay.CLOSED_FORWARDED)]


def test_an_operator_answer_to_the_later_member_row_is_refused_as_not_an_escalation(team):
    assert threads.resolve_operator_answer_target(team, "beta", RID).denial_code == "not_operator"


UNCHANGED = {  # readers that look only at proposals, escalations or question broadcasts: nothing new for a task
    "pre-send decision notice": lambda s: cli._owed_decision_notice(s, "beta", "lead", None, s.valid_messages()),
    "pending operator questions": lambda s: threads.pending_operator_questions(s, s.valid_messages()),
    "dead-letter notices": lambda s: cli._pending_dead_letter_notices(s, agent="lead", msg_id="none"),
}


@pytest.mark.parametrize("reader", UNCHANGED)
def test_readers_that_do_not_change_for_a_task_broadcast(team, reader):
    alpha_finished(team)
    assert not UNCHANGED[reader](team)


def test_a_dead_letter_notice_of_the_later_member_reads_the_sender_row(team, monkeypatch):
    """A real dead-letter notice, as the wrapper sends it, for the later member's copy: the reader builds the notice
    recipient's rows over the task-broadcast history (cli._pending_dead_letter_notices) and finds the notice pending,
    while the sender's row it read for the request is the one combined row."""
    copy = next(m for m in team.valid_messages() if m.kind == "task" and m.recipient == "beta")
    notice = team.send(sender="beta", recipient="lead", kind="question", subject="dead-letter notice",
                       body="[dead-letter] agent beta DEAD-LETTERED message " + copy.id,
                       meta={"needs_operator": "true", "dead_letter": "true", "dl_msg_id": copy.id,
                             "dl_disposed": "true", "request_id": "esc-0123456789ab"})
    real, seen = threads.derive_threads, {}

    def spy(messages, **kwargs):
        seen[kwargs["agent"]] = real(messages, **kwargs)
        return seen[kwargs["agent"]]

    monkeypatch.setattr(threads, "derive_threads", spy)
    assert [n.id for n in cli._pending_dead_letter_notices(team, agent="beta", msg_id=copy.id)] == [notice.id]
    sender = next(t for t in seen["lead"] if t.request_id == RID)  # the rows the reader itself built
    assert (sender.is_broadcast, sender.audience, sender.pending) == (True, ["alpha", "beta"], ["alpha", "beta"])


def test_a_later_member_reply_gets_no_unread_question_reminder(team, capsys):
    assert run(team.root, "reply", "--from", "beta", "--to-request", RID, "--kind", "task-response",
               "--meta", "status=done", "-m", "done", "--quiet") == 0
    assert "still marked unread" not in capsys.readouterr().err


# --- three members, delivery by group and by role, and a fan-out that stops after some copies (#1037 fix round)
def failing_send(k):
    calls, original = {"n": 0}, Store.send

    def send(self, **kwargs):
        calls["n"] += 1
        if calls["n"] == k:
            raise OSError("disk full (injected)")
        return original(self, **kwargs)

    return send


@pytest.mark.parametrize("target, fail_at", [(["--to-role", "builder"], None), (["--to-group", "crew"], None),
                                             (["--all"], 3)], ids=["three-by-role", "three-by-group", "partial"])
def test_audience_pending_and_result_follow_the_copies_actually_delivered(tmp_path, capsys, monkeypatch,
                                                                          target, fail_at):
    store = Store(tmp_path)
    seats = ["alpha", "beta", "delta", "gamma"]
    store.init(["lead", *seats])
    store.set_role("lead", "lead")
    for seat in seats[:3]:
        store.set_role(seat, "builder")
    store.set_group("crew", seats[:3])
    for seat in seats:
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    if fail_at:
        monkeypatch.setattr(Store, "send", failing_send(fail_at))
    code = run(tmp_path, "broadcast", "--from", "lead", *target, "--kind", "task", "--meta", f"request_id={RID}",
               "-m", "work", "--quiet")
    monkeypatch.undo()
    delivered = sorted(m.recipient for m in store.valid_messages() if m.kind == "task")
    assert (code, len(delivered)) == ((5, 2) if fail_at else (0, 3))
    assert sender_view(store) == ("open-outbound", delivered, [], delivered)
    for seat in delivered:
        assert (row(store, seat).state, row(store, seat).opener_recipient) == ("owed-inbound", seat)
    for seat in sorted(set(seats) - set(delivered)):
        assert row(store, seat) is None
        answer(store, seat, status="done")  # an undelivered seat cannot finish the request
    for seat in delivered[:-1]:
        answer(store, seat, status="done")
    assert result(store) is None and sender_view(store)[2:] == (delivered[:-1], delivered[-1:])
    last = answer(store, delivered[-1], status="done")
    assert result(store) == (min(store.valid_messages(), key=lambda m: m.id), last)
    assert sender_view(store, cursor=last.id) == ("closed", delivered, delivered, [])


def test_a_copy_resumed_after_the_rescind_is_superseded_too(tmp_path, capsys, monkeypatch):
    """The review bot's P1 on #1042: a partial fan-out is rescinded, then --resume delivers the missing copy. The
    rescind covers the whole request, so the late copy's member owes nothing: its row is closed-superseded and its
    check exits 3, like every other row of the request."""
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    monkeypatch.setattr(Store, "send", failing_send(2))
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "task", "--meta", f"request_id={RID}",
               "-m", "work", "--quiet") == 5
    monkeypatch.undo()
    assert run(tmp_path, "rescind", "--from", "lead", "--to-request", RID, "-m", "stop", "--quiet") == 0
    with monkeypatch.context() as before_1043:  # #1043 refuses this resume now; the history from before stays
        before_1043.setattr(Store, "_refuse_cancelled_broadcast", lambda *args, **kwargs: None, raising=False)
        assert run(tmp_path, "broadcast", "--from", "lead", "--resume", RID, "--quiet") == 0
    assert sorted(m.recipient for m in store.valid_messages() if m.kind == "task") == ["alpha", "beta"]
    assert {seat: row(store, seat).state for seat in ("lead", "alpha", "beta")} == dict.fromkeys(
        ("lead", "alpha", "beta"), "closed-superseded")
    assert run(tmp_path, "check", "--for", "beta", "--to-request", RID) == 3
    assert result(store) is None


def test_a_member_last_activity_is_its_own_not_another_member_answer(team):
    """The review bot's P2 on #1042: alpha's answer is not part of beta's thread, so it neither becomes beta's last
    activity nor resets beta's age (which feeds the stale-obligation alarms)."""
    beta_copy = next(m for m in team.valid_messages() if m.kind == "task" and m.recipient == "beta")
    answer(team, "alpha", status="done")
    now = datetime.fromisoformat(beta_copy.ts.replace("Z", "+00:00")) + timedelta(minutes=5)
    rows = threads.derive_threads(team.valid_messages(), agent="beta", cursor="", now=now)
    beta = next(t for t in rows if t.request_id == RID)
    assert (beta.state, beta.last_msg_id) == ("owed-inbound", beta_copy.id)
    assert beta.age_seconds == 300.0


def test_a_member_reasked_after_finishing_and_then_retired_no_longer_blocks_the_result(team):
    """The review bot's P2 on #1042: alpha and beta finish (a result exists), the lead re-asks beta on the same
    request, then beta retires. Beta's earlier answer no longer stands (the re-ask reopened it) and beta can never
    answer again, so retirement excuses it: the result comes back as alpha's finished answer, the first point at
    which the request was complete, and a waiting relay can finish."""
    team.send(sender="gamma", recipient="lead", kind="message", body="tell me", meta={"waiting_on": RID})
    alpha_done = answer(team, "alpha", status="done")
    beta_done = answer(team, "beta", status="done")
    assert result(team)[1] == beta_done
    team.send(sender="lead", recipient="beta", kind="task", body="again", meta={"request_id": RID})  # a re-ask
    assert result(team) is None
    team.retire_agent("beta")
    assert result(team) == (min(team.valid_messages(), key=lambda m: m.id), alpha_done)
    assert sender_view(team, cursor=max(m.id for m in team.valid_messages()))[2:] == (["alpha"], [])
    retired = set(team.retired_agents())
    owed = lead_relay.derive(team.valid_messages(), "lead", retired=retired)
    assert [(o.seat, o.request_id, o.result_id, o.state) for o in owed] == [
        ("gamma", RID, alpha_done.id, lead_relay.OWED)]


class _Clock(datetime):
    """The store's clock, shifted: messages sent while ``offset`` is negative are stamped in the past."""

    offset = timedelta(0)

    @classmethod
    def now(cls, tz=None):
        return datetime.now(tz) + cls.offset


def old_task_broadcast(tmp_path, monkeypatch):
    """lead's task broadcast to alpha and beta, stamped 40 minutes ago; the clock is back to now on return."""
    monkeypatch.setattr(store_mod, "datetime", _Clock)
    monkeypatch.setattr(store_mod, "_last_id_dt", None)
    _Clock.offset = timedelta(minutes=-40)
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta"])
    store.set_role("lead", "lead")
    for seat in ("alpha", "beta"):
        store.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    assert run(tmp_path, "broadcast", "--from", "lead", "--all", "--kind", "task", "--meta", f"request_id={RID}",
               "-m", "old work", "--quiet") == 0
    return store


def stale_signals(store):
    """The sender row, the lead's 'awaiting' warnings and doctor's stale task entries for RID, all read."""
    for m in store.valid_messages():
        store.advance_cursor("lead", m.id)
    lead = row(store, "lead", cursor=store.cursor("lead"))
    awaiting = [w for w in cli._thread_warnings(store, store.load_config()) if w.startswith("lead:") and RID in w]
    declined = doctor._check_declined_lead_tasks(store)
    stale = [s for s in (declined.data["stale"] if declined else []) if s["request_id"] == RID]
    return lead, awaiting, stale


def test_a_reask_of_an_old_task_broadcast_ages_from_the_reask(tmp_path, monkeypatch):
    """The review bot's P2 on #1042: an old task broadcast is finished by both members, then the lead re-asks beta.
    The sender row ages from that re-ask, not from the old copies, so it is not reported stale at once."""
    store = old_task_broadcast(tmp_path, monkeypatch)
    for seat in ("alpha", "beta"):
        answer(store, seat, status="done")
    _Clock.offset = timedelta(0)
    reask = store.send(sender="lead", recipient="beta", kind="task", body="again", meta={"request_id": RID})
    lead, awaiting, stale = stale_signals(store)
    assert (lead.state, lead.pending, lead.last_msg_id) == ("open-outbound", ["beta"], reask.id)
    assert lead.age_seconds < 60
    assert awaiting == [] and stale == []


def test_a_never_answered_member_of_an_old_task_broadcast_still_ages_from_its_copy(tmp_path, monkeypatch):
    store = old_task_broadcast(tmp_path, monkeypatch)
    answer(store, "alpha", status="done")
    _Clock.offset = timedelta(0)
    lead, awaiting, stale = stale_signals(store)
    copies = [m.id for m in store.valid_messages() if m.kind == "task"]
    assert (lead.state, lead.pending) == ("open-outbound", ["beta"]) and lead.last_msg_id in copies
    assert lead.age_seconds > 1800
    assert awaiting and stale
