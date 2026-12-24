"""A busy publication lock must not deny already delivered copies."""

import contextlib
import time

import pytest

from agenttalk import cli, intents
from agenttalk.store import LockContention, Store, _new_id


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "alpha", "beta", "gamma"])
    store.set_operator_facing("lead")
    store.set_group("team", ["alpha", "beta", "gamma"])
    return store


def busy_for(monkeypatch, recipient, *, first_lock=False):
    send = Store.send

    @contextlib.contextmanager
    def busy(_self, **_kwargs):
        raise LockContention(
            "publication busy", what="message publication", lock_file=".message-publication.generation"
        )
        yield

    def send_copy(self, **kwargs):
        if kwargs.get("recipient") == recipient:
            with monkeypatch.context() as patch:
                patch.setattr(Store, "_retirement_lock" if first_lock else "_message_publication_lock", busy)
                return send(self, **kwargs)
        return send(self, **kwargs)

    monkeypatch.setattr(Store, "send", send_copy)
    monkeypatch.setenv("AGENTTALK_LOCK_WAIT_UNTIL", str(time.time() - 1))


def run(team, *args):
    return cli.main(["--root", str(team.root), *args])


def test_partial_broadcast_reports_resume_without_claiming_nothing_sent(team, monkeypatch, capsys):
    busy_for(monkeypatch, "beta")
    assert run(team, "broadcast", "--from", "lead", "--to-group", "team", "--kind", "note", "-m", "hello") == 5
    out = capsys.readouterr()
    assert "publication busy" in out.err and "--resume" in out.err
    assert "Nothing was sent" not in out.err and "Try again in a minute" not in out.err
    assert [m.recipient for m in team.valid_messages()] == ["alpha"]


@pytest.mark.parametrize("quiet", [False, True], ids=["normal", "quiet"])
def test_partial_release_reports_only_missed_recipients_without_plain_retry(team, monkeypatch, capsys, quiet):
    busy_for(monkeypatch, "beta")
    assert (
        run(team, "release", "--from", "lead", "--all", "--relay-human", "-m", "stop", *(["--quiet"] if quiet else []))
        == 5
    )
    out = capsys.readouterr()
    assert "publication busy" in out.err
    assert "Nothing was sent" not in out.err and "Try again in a minute" not in out.err
    assert "Re-run" not in out.err and "missed" in out.err
    report = out.err if quiet else out.out
    assert "delivered=[alpha]" in report and "missed=[beta, gamma]" in report
    assert "agenttalk release" in out.err and "--to beta" in out.err and "--to gamma" in out.err
    assert "--relay-human" in out.err and ".." not in out.err
    assert [m.recipient for m in team.valid_messages()] == ["alpha"]


def test_resume_partial_broadcast_does_not_claim_nothing_sent(team, monkeypatch, capsys):
    with monkeypatch.context() as patch:
        busy_for(patch, "beta")
        assert run(team, "broadcast", "--from", "lead", "--to-group", "team", "--kind", "note", "-m", "hello") == 5
    capsys.readouterr()
    batch = team.valid_messages()[0].meta["broadcast_id"]
    busy_for(monkeypatch, "gamma")
    assert run(team, "broadcast", "--from", "lead", "--resume", batch) == 5
    out = capsys.readouterr()
    assert "publication busy" in out.err and "Nothing was sent" not in out.err
    assert sorted(m.recipient for m in team.valid_messages()) == ["alpha", "beta"]


def test_resume_immediately_blocked_does_not_deny_the_existing_copy(team, monkeypatch, capsys):
    busy_for(monkeypatch, "beta")
    assert run(team, "broadcast", "--from", "lead", "--to-group", "team", "--kind", "note", "-m", "hello") == 5
    capsys.readouterr()
    batch = team.valid_messages()[0].meta["broadcast_id"]
    assert run(team, "broadcast", "--from", "lead", "--resume", batch) == 5
    out = capsys.readouterr()
    assert "publication busy" in out.err and "Nothing was sent" not in out.err
    assert [m.recipient for m in team.valid_messages()] == ["alpha"]


@pytest.mark.parametrize(("command", "quiet"), [("end", False), ("rescind", False), ("rescind", True)])
def test_other_fanouts_do_not_claim_nothing_sent_after_a_copy(team, monkeypatch, capsys, command, quiet):
    if command == "rescind":
        assert run(team, "broadcast", "--from", "lead", "--to-group", "team", "--kind", "question", "-m", "ask") == 0
        batch = team.valid_messages()[0].meta["broadcast_id"]
        args = ["rescind", "--from", "lead", "--to-request", batch]
        if quiet:
            args.append("--quiet")
    else:
        args = ["end", "--from", "lead"]
    capsys.readouterr()
    busy_for(monkeypatch, "beta")
    assert run(team, *args) != 0
    out = capsys.readouterr()
    assert "publication busy" in out.err and "Nothing was sent" not in out.err
    assert "Try again in a minute" not in out.err
    assert "delivered=[alpha]" in out.err and "missed=[beta, gamma]" in out.err
    if command == "rescind":
        assert "run the same rescind again" in out.err
    else:
        assert "transcript has not been saved" in out.err and "run end again" in out.err
    assert [m.recipient for m in team.valid_messages() if m.kind == command] == ["alpha"]


def test_broadcast_with_no_copy_can_say_nothing_sent(team, monkeypatch, capsys):
    busy_for(monkeypatch, "alpha")
    assert run(team, "broadcast", "--from", "lead", "--to-group", "team", "--kind", "note", "-m", "hello") == 5
    assert "Nothing was sent" in capsys.readouterr().err
    assert not team.valid_messages()


def test_queued_partial_broadcast_error_does_not_claim_nothing_sent(team, monkeypatch):
    queued = team.write_intent("broadcast", {"audience": {"kind": "group", "value": "team"}, "body": "hello"})
    busy_for(monkeypatch, "beta")
    assert intents.drain_intents(team, pid=123, max_per_tick=1)["failed"] == 1
    saved = team.read_intent(queued["intent_id"])
    assert "publication busy" in saved["error"]
    assert "Nothing was sent" not in saved["error"] and "Try again in a minute" not in saved["error"]
    assert [m.recipient for m in team.valid_messages()] == ["alpha"]


def test_queued_broadcast_with_no_copy_can_say_nothing_sent(team, monkeypatch):
    queued = team.write_intent("broadcast", {"audience": {"kind": "group", "value": "team"}, "body": "hello"})
    busy_for(monkeypatch, "alpha")
    assert intents.drain_intents(team, pid=123, max_per_tick=1)["failed"] == 1
    assert "Nothing was sent" in team.read_intent(queued["intent_id"])["error"]
    assert not team.valid_messages()


@pytest.mark.parametrize("command", ["rescind", "end", "release"])
def test_fanout_with_no_copy_says_nothing_sent(team, monkeypatch, capsys, command):
    if command == "rescind":
        assert run(team, "broadcast", "--from", "lead", "--to-group", "team", "--kind", "question", "-m", "ask") == 0
        batch = team.valid_messages()[0].meta["broadcast_id"]
        args = ["rescind", "--from", "lead", "--to-request", batch, "--quiet"]
    elif command == "end":
        args = ["end", "--from", "lead"]
    else:
        args = ["release", "--from", "lead", "--all", "--relay-human", "-m", "stop", "--quiet"]
    capsys.readouterr()
    busy_for(monkeypatch, "alpha")
    assert run(team, *args) != 0
    assert "Nothing was sent" in capsys.readouterr().err
    assert not [m for m in team.valid_messages() if m.kind == command]


@pytest.mark.parametrize("command", ["broadcast", "rescind", "end", "release"])
def test_partial_first_lock_has_no_single_send_retry_advice(team, monkeypatch, capsys, command):
    if command == "rescind":
        assert run(team, "broadcast", "--from", "lead", "--to-group", "team", "--kind", "question", "-m", "ask") == 0
        batch = team.valid_messages()[0].meta["broadcast_id"]
        args = ["rescind", "--from", "lead", "--to-request", batch, "--quiet"]
    elif command == "end":
        args = ["end", "--from", "lead"]
    elif command == "release":
        args = ["release", "--from", "lead", "--all", "--relay-human", "-m", "stop", "--quiet"]
    else:
        args = ["broadcast", "--from", "lead", "--to-group", "team", "--kind", "note", "-m", "hello"]
    capsys.readouterr()
    busy_for(monkeypatch, "beta", first_lock=True)
    assert run(team, *args) != 0
    err = capsys.readouterr().err
    assert "publication busy" in err
    assert "Nothing was sent" not in err and "Send it again" not in err and "Try again in a minute" not in err


@pytest.mark.parametrize("previous_state", ["delivered", "attempting"])
def test_dashboard_earlier_copy_is_not_denied_on_next_failure(team, monkeypatch, previous_state):
    rec = team.write_intent("broadcast", {"audience": {"kind": "group", "value": "team"}, "body": "hello"})
    iid = rec["intent_id"]
    plan = intents.build_plan(team, "lead", rec)
    delivery = plan["deliveries"][0]
    floor = _new_id()
    fp = intents.delivery_fingerprint(
        intent_id=iid,
        delivery_index=0,
        actor="lead",
        recipient=delivery["recipient"],
        bus_kind=delivery["bus_kind"],
        subject=delivery.get("subject") or "",
        body=delivery.get("body") or "",
        stable_meta=delivery.get("stable_meta") or {},
    )
    meta = dict(delivery["stable_meta"])
    meta.update(
        {
            "web_intent_id": iid,
            "web_intent_delivery_index": "0",
            "web_intent_fingerprint": fp,
            "web_intent_attempt_floor": floor,
            "executor_marker": intents.EXECUTOR_MARKER,
        }
    )
    sent = team.send(
        sender="lead",
        recipient=delivery["recipient"],
        kind=delivery["bus_kind"],
        subject=delivery.get("subject") or "",
        body=delivery["body"],
        meta=meta,
    )
    state = {
        "delivery_index": 0,
        "state": previous_state,
        "attempt_floor": floor,
        "fingerprint": fp,
        "recipient": delivery["recipient"],
        "bus_kind": delivery["bus_kind"],
    }
    if previous_state == "delivered":
        state["message_id"] = sent.id
    team.update_intent(iid, lambda r: r.update({"plan": plan, "deliveries": [state]}))
    busy_for(monkeypatch, "beta")
    assert intents.drain_intents(team, pid=123, max_per_tick=1)["failed"] == 1
    assert "publication busy" in team.read_intent(iid)["error"]
    assert "Nothing was sent" not in team.read_intent(iid)["error"]
    assert [m.id for m in team.valid_messages()] == [sent.id]
