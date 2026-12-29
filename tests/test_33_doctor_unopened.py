"""#33 rule 3: doctor names a request nobody has opened only when its receiver's wrapper is seen idle or gone.

A request counts when it is still owed, nobody opened it (neither the read position nor the thread's own read mark
reaches it) for at least the mail-age limit, and the receiver's last sign of life is older than its own limit. Then
the wrapper is looked at: a running or starting turn says nothing, a waiting or finished wrapper or one that is
definitely gone names the request, and everything that cannot be told is "unknown" with the request's age. Process
probes are stand-ins here; no real process is asked.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from agenttalk import doctor, wrapper_runtime
from agenttalk import store as store_mod
from agenttalk.store import Store

START, CHILD, REUSED = "2025-01-01T00:00:00.000000Z", "2025-01-01T00:00:01.000000Z", "2025-01-01T00:00:02.000000Z"
WRAPPER, LAUNCHER = 8881, 8882
LATER = timedelta(hours=2)  # doctor looks two hours after the request was sent


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    return store


def _ask(store, to="beta", rid="r-1", body="please look"):
    return store.send(sender="alpha", recipient=to, kind="question", body=body, meta={"request_id": rid})


def _heartbeat(store, agent, age=timedelta(hours=7)):
    (store.state_dir / f"{agent}.heartbeat").write_text((datetime.now(timezone.utc) - age).isoformat(), "utf-8")


def _record(agent, phase):
    active = phase == "active"
    return {
        "schema_version": 2,
        "agent": agent,
        "wrapper_pid": WRAPPER,
        "wrapper_start": START,
        "wrapper_generation": "fake",
        "phase": phase,
        "turn_generation": 0 if phase == "idle" else 1,
        "turn_id": None if phase == "idle" else "turn",
        "message_id": None,
        "cli_launcher_pid": LAUNCHER if active else None,
        "cli_launcher_start": CHILD if active else None,
        "cli_launcher_lifetime": None,
        "progress_sequence": 0,
        "last_progress_at": None,
        "last_outcome": "success" if phase == "terminal" else None,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def _runtime(store, agent, phase):
    wrapper_runtime.runtime_path(store.state_dir, agent).write_text(json.dumps(_record(agent, phase)), "utf-8")


def _look(store, wrapper="alive", child="alive", now=None):
    """Run the check with stand-in process probes: ``wrapper`` is alive, dead, unknown or reused."""

    def liveness(pid):
        return (store_mod.PROC_ALIVE if wrapper == "reused" else wrapper) if pid == WRAPPER else child

    def token(pid):
        return (REUSED if wrapper == "reused" else START) if pid == WRAPPER else CHILD

    when = now or datetime.now(timezone.utc) + LATER
    with (
        patch.object(store_mod, "_process_liveness", side_effect=liveness),
        patch.object(store_mod, "_process_start_token", side_effect=token),
        patch.object(wrapper_runtime, "process_start_token", side_effect=token),
    ):
        return doctor._check_unopened_requests(store, store.valid_messages(), now=when)


def _files(store):
    """Every store file and its hash; doctor's own PowerShell check keeps a lock file of its own, which is left out."""
    return {
        p: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in store.dir.rglob("*")
        if p.is_file() and not p.name.startswith(".powershell-host.lock")
    }


def _ids(check, key):
    return [item.get("message_id") for item in (check.data or {}).get(key, [])] if check else []


@pytest.mark.parametrize(
    ("phase", "wrapper", "child", "expected"),
    [
        ("starting", "alive", "alive", "nothing"),
        ("active", "alive", "alive", "nothing"),
        ("idle", "alive", "alive", "named"),
        ("terminal", "alive", "alive", "named"),
        ("active", "alive", "dead", "unknown"),  # the started program ended; another may go on
        ("idle", "dead", "alive", "named"),  # the recorded wrapper is gone
        ("idle", "reused", "alive", "named"),  # its number now belongs to another program
        ("idle", "unknown", "alive", "unknown"),  # the probe cannot tell
    ],
)
def test_each_observation_gives_its_answer(team, phase, wrapper, child, expected):
    msg = _ask(team)
    _heartbeat(team, "beta")
    _runtime(team, "beta", phase)
    check = _look(team, wrapper, child)
    if expected == "nothing":
        assert check is None
        return
    assert check.status == "warn" and _ids(check, expected) == [msg.id]
    assert _ids(check, "unknown" if expected == "named" else "named") == []
    assert "r-1" in check.details and "beta" in check.details and "120 min" in check.details
    assert "dead" not in check.details.lower()


def test_a_stopped_wrapper_with_an_old_unopened_request_is_named(team):
    """The other direction: an invented agent whose wrapper has stopped, with an unopened old request, IS named."""
    msg = _ask(team, to="gamma", rid="r-old")
    _heartbeat(team, "gamma", age=timedelta(hours=7))
    _runtime(team, "gamma", "idle")
    check = _look(team, wrapper="dead")
    assert _ids(check, "named") == [msg.id] and "recorded wrapper was not observed" in check.details


def test_an_invented_agent_whose_wrapper_really_exited_is_named(tmp_path):
    """No stand-in probe here: a real program plays the wrapper and has exited, so doctor's own probe finds it gone,
    and the old request nobody opened for that invented agent is named."""
    store = Store(tmp_path)
    store.init(["alpha", "ghost"])
    program = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    start = store_mod._process_start_token(program.pid)
    program.stdin.close()
    assert program.wait(timeout=60) == 0 and start
    gone = (store_mod.OWNER_IDENTITY_DEAD, store_mod.OWNER_IDENTITY_PID_REUSED)
    assert store_mod._probe_owner_identity(program.pid, start) in gone
    msg = _ask(store, to="ghost", rid="r-ghost")
    _heartbeat(store, "ghost")
    record = {**_record("ghost", "idle"), "wrapper_pid": program.pid, "wrapper_start": start}
    wrapper_runtime.runtime_path(store.state_dir, "ghost").write_text(json.dumps(record), "utf-8")
    check = doctor._check_unopened_requests(store, store.valid_messages(), now=datetime.now(timezone.utc) + LATER)
    assert _ids(check, "named") == [msg.id] and _ids(check, "unknown") == []
    assert "r-ghost to ghost (120 min): its recorded wrapper was not observed" in check.details


@pytest.mark.parametrize("damage", ["missing", "invalid"])
def test_a_missing_or_unreadable_wrapper_record_is_unknown(team, damage):
    msg = _ask(team)
    _heartbeat(team, "beta")
    if damage == "invalid":
        wrapper_runtime.runtime_path(team.state_dir, "beta").write_text("{not json", "utf-8")
    check = _look(team)
    assert _ids(check, "unknown") == [msg.id] and _ids(check, "named") == []


def test_a_record_replaced_while_it_is_checked_is_unknown(team):
    msg = _ask(team)
    _heartbeat(team, "beta")
    _runtime(team, "beta", "idle")
    view = wrapper_runtime.read_runtime(team.state_dir, "beta")
    changed = dict(view, record={**view["record"], "wrapper_generation": "replacement"})
    with patch.object(wrapper_runtime, "read_runtime", side_effect=[view, changed]):
        check = _look(team, wrapper="dead")
    assert _ids(check, "unknown") == [msg.id] and _ids(check, "named") == []


@pytest.mark.parametrize("heartbeat", ["missing", "unreadable"])
def test_a_missing_or_unreadable_sign_of_life_is_unknown_never_healthy(team, heartbeat):
    msg = _ask(team)
    if heartbeat == "unreadable":
        (team.state_dir / "beta.heartbeat").write_text("not a time", "utf-8")
    _runtime(team, "beta", "idle")
    check = _look(team)
    assert _ids(check, "unknown") == [msg.id] and _ids(check, "named") == []


def test_a_fresh_sign_of_life_or_a_young_request_says_nothing(team):
    _ask(team)
    _heartbeat(team, "beta", age=timedelta(seconds=-LATER.total_seconds() + 30))  # 30 s before doctor looks
    _runtime(team, "beta", "idle")
    assert _look(team) is None
    _heartbeat(team, "beta")
    limit = 900.0  # the mail-age limit this store uses (the deadman default)
    assert _look(team, now=datetime.now(timezone.utc) + timedelta(seconds=limit - 60)) is None
    assert _look(team, now=datetime.now(timezone.utc) + timedelta(seconds=limit + 60)) is not None


def test_an_opened_request_is_not_named(team):
    first = _ask(team, rid="r-read")
    second = _ask(team, rid="r-seen")
    _ask(team, to="gamma", rid="r-gamma")
    for agent in ("beta", "gamma"):
        _heartbeat(team, agent)
        _runtime(team, agent, "idle")
    team.advance_cursor("beta", first.id)  # read through the inbox up to the first
    team.mark_thread_seen("beta", "r-seen", second.id)  # the second opened through its thread
    check = _look(team)
    assert [item["receiver"] for item in check.data["named"]] == ["gamma"]


def _unknown_with_age(check, msg, why):
    """The request itself is "unknown", with its age and why; nothing is named."""
    assert check is not None and check.status == "warn" and check.data["named"] == []
    (item,) = check.data["unknown"]
    assert (item["request_id"], item["message_id"], item["receiver"]) == ("r-1", msg.id, "beta")
    assert 7190 <= item["age_seconds"] <= 7210 and f"r-1 to beta (120 min): {why}" in check.details


@pytest.mark.parametrize("damage", ["position", "marks"])
def test_a_read_position_or_read_marks_that_cannot_be_read_give_each_request_unknown_with_its_age(team, damage):
    msg = _ask(team)
    _heartbeat(team, "beta", age=timedelta(seconds=-LATER.total_seconds() + 30))  # a fresh sign of life
    _runtime(team, "beta", "active")
    if damage == "position":
        (team.state_dir / "beta.cursor").write_text("half-written", "utf-8")
    else:
        (team.state_dir / "beta.threadstate.json").write_text('{"r-1": {"seen_msg_', "utf-8")
    _unknown_with_age(_look(team), msg, "whether it was opened cannot be told")


@pytest.mark.parametrize(
    "mark",
    [{"seen_msg_id": "zzzz"}, {"seen_msg_id": 7}, {"seen_msg_id": ["x"]}, "seen"]
    + [{"seen_msg_id": falsy} for falsy in (0, False, [], {}, None)],
    ids=["not-an-id", "a-number", "a-list", "not-an-object", "zero", "false", "empty-list", "empty-object", "null"],
)
def test_a_damaged_read_mark_gives_unknown_never_silence(team, mark):
    """Codex review, P1 (rounds 1 and 2): a read mark that is valid JSON but not a message id must not count as
    "opened", the falsy ones (0, false, [], {}, null) included, even while the receiver looks busy."""
    msg = _ask(team)
    _heartbeat(team, "beta", age=timedelta(seconds=-LATER.total_seconds() + 30))  # a fresh sign of life
    _runtime(team, "beta", "active")
    (team.state_dir / "beta.threadstate.json").write_text(json.dumps({"r-1": mark}), "utf-8")
    _unknown_with_age(_look(team), msg, "whether it was opened cannot be told")


@pytest.mark.parametrize(
    "mark", [None, {}, {"seen_msg_id": ""}, {"closed": False}], ids=["none", "no-key", "empty", "other"]
)
def test_an_absent_or_empty_read_mark_is_not_damage(team, mark):
    """Only the raw value is judged: a missing entry, a missing key or an empty text mark stays "not opened through
    the thread", as before, so the request is named as usual."""
    msg = _ask(team)
    _heartbeat(team, "beta")
    _runtime(team, "beta", "idle")
    if mark is not None:
        (team.state_dir / "beta.threadstate.json").write_text(json.dumps({"r-1": mark}), "utf-8")
    check = _look(team)
    assert _ids(check, "named") == [msg.id] and _ids(check, "unknown") == []


def test_a_good_read_position_still_counts_when_the_read_marks_are_damaged(team):
    msg = _ask(team)
    team.advance_cursor("beta", msg.id)
    (team.state_dir / "beta.threadstate.json").write_text('{"r-1": {"seen_msg_id": "zzzz"}}', "utf-8")
    assert _look(team) is None


def test_an_unread_scan_is_unknown_not_empty(team):
    with patch.object(Store, "valid_messages", side_effect=OSError("cannot list messages")):
        check = doctor._check_unopened_requests(team, None)  # no shared read, and its own read fails
    assert check is not None and check.status == "warn" and "unknown" in check.details


def test_a_fallback_read_that_misses_a_file_is_unknown_not_empty(team, monkeypatch):
    """Codex read r4, P1: valid_messages leaves out a file it cannot read, so that read is not the whole history."""
    msg = _ask(team)
    real = type(team.messages_dir).read_text

    def read_text(path, *args, **kwargs):
        if path.name == f"{msg.id}.json":
            raise PermissionError(13, "denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(type(team.messages_dir), "read_text", read_text)
    check = doctor._check_unopened_requests(team, None, now=datetime.now(timezone.utc) + LATER)
    assert check is not None and check.status == "warn" and "unknown" in check.details


def test_no_second_read_when_history_unavailable(team):
    with patch.object(Store, "valid_messages", side_effect=AssertionError("unexpected second read")):
        check = doctor._check_unopened_requests(team, None)
    assert check is not None and check.status == "warn" and "unknown" in check.details


def test_a_shared_read_whose_roster_read_failed_is_not_an_empty_history(team, monkeypatch):
    """Codex read r10, P1: in a whole doctor run, the shared read's team-list read fails once and then recovers. That
    read rejects every message for want of a team list; doctor must not take it as "no message" and stay silent."""
    _ask(team)
    original, real_look, failed = Store._validated_message_snapshot, doctor._check_unopened_requests, []

    def snapshot(self, **kwargs):
        if kwargs.get("collect_problems") and not failed:  # only the shared read asks for problems
            failed.append(True)
            recovered = self.load_config

            def fails_once():
                self.load_config = recovered
                raise OSError("injected roster read failure")

            self.load_config = fails_once
        return original(self, **kwargs)

    monkeypatch.setattr(Store, "_validated_message_snapshot", snapshot)
    monkeypatch.setattr(
        doctor,
        "_check_unopened_requests",
        lambda store, valid, now=None, observed=None: real_look(
            store, valid, now=datetime.now(timezone.utc) + LATER, observed=observed
        ),
    )
    checks = {c["name"]: c for c in _doctor_json(team)["checks"]}
    assert failed, "the shared read never ran, so this does not test it"
    check = checks.get("unopened_requests")
    assert check is not None and check["status"] == "warn"
    assert "unknown" in check["details"]


def test_a_shared_empty_history_stays_silent(team):
    assert doctor._check_unopened_requests(team, team.valid_messages()) is None


def test_doctor_reuses_its_read_messages_and_changes_no_file(team, monkeypatch):
    msg = _ask(team)
    _heartbeat(team, "beta")
    _runtime(team, "beta", "idle")
    before = _files(team)
    given = []
    real = doctor._check_unopened_requests

    def spy(store, valid, now=None, observed=None):
        given.append(valid)
        with patch.object(Store, "valid_messages", side_effect=AssertionError("the messages were read again")):
            return real(store, valid, now=datetime.now(timezone.utc) + LATER, observed=observed)

    monkeypatch.setattr(doctor, "_check_unopened_requests", spy)
    with (
        patch.object(store_mod, "_process_liveness", return_value=store_mod.PROC_ALIVE),
        patch.object(store_mod, "_process_start_token", return_value=START),
        patch.object(wrapper_runtime, "process_start_token", return_value=START),
    ):
        report = doctor.run(team.root)
    check = next(c for c in report.checks if c.name == "unopened_requests")
    assert _ids(check, "named") == [msg.id] and [m.id for m in given[0]] == [msg.id]
    assert _files(team) == before


def _doctor_json(store):
    with (
        patch.object(store_mod, "_process_liveness", return_value=store_mod.PROC_ALIVE),
        patch.object(store_mod, "_process_start_token", return_value=START),
        patch.object(wrapper_runtime, "process_start_token", return_value=START),
    ):
        return json.loads(json.dumps(doctor.run(store.root).to_dict()))


def test_doctor_json_only_gains_the_new_entry(team, monkeypatch):
    """`doctor --json` keeps every key and every check it printed before. With nothing to say there is no new entry;
    with a named request there is exactly one more check, with its data, and the others keep their names and order."""
    real = doctor._check_unopened_requests

    def as_before(store, valid, now=None, observed=None):
        return None

    def two_hours_later(store, valid, now=None, observed=None):
        return real(store, valid, now=datetime.now(timezone.utc) + LATER, observed=observed)

    def shape(report):
        return sorted(report), [(c["name"], sorted(c)) for c in report["checks"]]

    added_each = []
    for prepare in (lambda: None, lambda: (_ask(team), _heartbeat(team, "beta"), _runtime(team, "beta", "idle"))):
        prepare()
        monkeypatch.setattr(doctor, "_check_unopened_requests", as_before)
        old = _doctor_json(team)
        monkeypatch.setattr(doctor, "_check_unopened_requests", two_hours_later)
        new = _doctor_json(team)
        added = [c for c in new["checks"] if c["name"] == "unopened_requests"]
        new["checks"] = [c for c in new["checks"] if c["name"] != "unopened_requests"]
        assert shape(new) == shape(old)
        added_each.append(added)
    assert [len(added) for added in added_each] == [0, 1]
    added = added_each[1]
    assert [sorted(c["data"]) for c in added] == [["named", "unknown"]]
    assert sorted(added[0]["data"]["named"][0]) == ["age_seconds", "message_id", "receiver", "request_id", "text"]


def test_unreadable_position_is_local_to_its_agent(team, monkeypatch):
    beta = _ask(team)
    gamma = _ask(team, to="gamma", rid="r-gamma")
    for agent in ("beta", "gamma"):
        _heartbeat(team, agent)
        _runtime(team, agent, "idle")
    original = team.cursor_unknown
    monkeypatch.setattr(team, "cursor_unknown", lambda a: (None, "busy") if a == "beta" else original(a))
    check = _look(team)
    assert _ids(check, "unknown") == [beta.id]
    assert _ids(check, "named") == [gamma.id]


def test_unreadable_position_does_not_name_a_seen_request(team, monkeypatch):
    msg = _ask(team)
    team.mark_thread_seen("beta", "r-1", msg.id)
    monkeypatch.setattr(team, "cursor_unknown", lambda agent: (None, "busy"))
    assert _look(team) is None


def test_text_false_does_not_close_request(team):
    msg = _ask(team)
    _heartbeat(team, "beta")
    _runtime(team, "beta", "idle")
    (team.state_dir / "beta.threadstate.json").write_text(json.dumps({"r-1": {"closed": "false"}}), "utf-8")
    assert _ids(_look(team), "named") == [msg.id]


def test_report_shares_one_observation_per_agent(team, monkeypatch):
    _ask(team)
    _heartbeat(team, "beta")
    _runtime(team, "beta", "idle")
    calls = []
    real = wrapper_runtime.observe_turn

    def observe(state, agent):
        calls.append(agent)
        return real(state, agent)

    monkeypatch.setattr(wrapper_runtime, "observe_turn", observe)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + LATER

    monkeypatch.setattr(doctor, "datetime", Later)
    _doctor_json(team)
    assert calls.count("beta") == 1


@pytest.mark.parametrize(
    "content", ["{broken", "{}", "unknown-sender"], ids=["invalid-json", "invalid-message", "unknown-sender"]
)
def test_damaged_history_makes_unopened_unknown(team, content):
    _ask(team)
    damaged = _ask(team, to="gamma", rid="damaged")
    path = team.messages_dir / f"{damaged.id}.json"
    if content == "unknown-sender":
        record = json.loads(path.read_text("utf-8"))
        record["from"] = "unknown-agent"
        content = json.dumps(record)
    path.write_text(content, "utf-8")
    history = doctor._read_history(team)
    valid = history[0] if history and not history[1][1] and len(history[0] or ()) == len(history[1][0]) else None
    check = doctor._check_unopened_requests(team, valid)
    assert check is not None and "unknown" in check.details and not _ids(check, "named")


def test_unmeasurable_request_age_is_unknown(team, monkeypatch):
    from agenttalk import deadman

    msg = _ask(team)
    _heartbeat(team, "beta")
    _runtime(team, "beta", "idle")
    monkeypatch.setattr(deadman, "_parse_ts", lambda value: None)
    check = _look(team)
    assert _ids(check, "unknown") == [msg.id] and not _ids(check, "named")


def test_extreme_date_cannot_crash_doctor(team, monkeypatch):
    _ask(team)
    messages = team.valid_messages()
    messages[0].ts = "0001-01-01T00:00:00+14:00"
    monkeypatch.setattr(team, "valid_messages", lambda: messages)
    check = _look(team)
    assert check is not None and "unknown" in check.details and not _ids(check, "named")


def test_rejected_message_reuses_history_and_explains_unknown(team, monkeypatch):
    message = _ask(team)
    path = team.messages_dir / f"{message.id}.json"
    data = json.loads(path.read_text("utf-8"))
    data["from"] = "unknown-agent"
    path.write_text(json.dumps(data), "utf-8")
    scans = []
    original = Store._scan_messages_with_paths

    def scan(self, *args, **kwargs):
        scans.append(True)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_scan_messages_with_paths", scan)
    history = doctor._read_history(team)
    doctor._check_store_hygiene(team, history)
    doctor._check_hmac(team, team.root, history)
    assert len(scans) == 1
    check = next(c for c in _doctor_json(team)["checks"] if c["name"] == "unopened_requests")
    assert "the message history could not be read completely" in check["details"]
    assert "store_hygiene" in check["details"] and "ValueError" not in check["details"]
