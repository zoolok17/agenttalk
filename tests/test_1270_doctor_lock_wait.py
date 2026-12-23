"""#1270: doctor warns about an agent whose wrapper is waiting for a busy store lock."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

from agenttalk import cli
from agenttalk.store import LockContention, Store
from agenttalk.wrapper import loop, run
from agenttalk.wrapper.health import WrapperHealthWriter


def _ago(seconds: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


@pytest.fixture
def store(tmp_path):
    out = Store(tmp_path)
    out.init(["alpha", "beta"])
    out.set_role("beta", "lead")
    return out


def _writer(store, agent="beta"):
    return WrapperHealthWriter(store, agent, "claude", mode="lead-loop")


def _rewrite(store, agent="beta", **changes):
    record = store.read_health_raw(agent)
    record.update(changes)
    store.write_health(agent, record)


def _doctor(store, capsys):
    """Return (exit code of --json, the lock wait check or None, exit code of text, text)."""
    code = cli.main(["--root", str(store.root), "doctor", "--json"])
    checks = json.loads(capsys.readouterr().out)["checks"]
    text_code = cli.main(["--root", str(store.root), "doctor"])
    found = [c for c in checks if c["name"] == "lock_wait"]
    return code, (found[0] if found else None), text_code, capsys.readouterr().out


def test_a_long_wait_is_a_warning_that_keeps_the_exit_code(store, capsys):
    _writer(store).lock_contention(loop.LOCK_CONTENTION_PHASE_ADMISSION)
    _rewrite(store, since=_ago(125))

    code, check, text_code, text = _doctor(store, capsys)

    assert code == 0 and text_code == 0
    assert check["status"] == "warn"
    assert "beta" in check["details"] and "admission" in check["details"]
    (row,) = check["data"]["agents"]
    assert (row["agent"], row["phase"], row["lock"]) == ("beta", "admission", None)
    assert 125 <= row["seconds"] <= 180
    assert "lock_wait" in text and "beta: waiting " in text and "store lock (not named) (admission step)" in text


def test_every_waiting_agent_is_named(store, capsys):
    for agent in ("alpha", "beta"):
        _writer(store, agent).lock_contention(loop.LOCK_CONTENTION_PHASE_PUBLICATION)
        _rewrite(store, agent, since=_ago(90))

    _, check, _, _ = _doctor(store, capsys)

    assert [row["agent"] for row in check["data"]["agents"]] == ["alpha", "beta"]


def _short(store):
    _writer(store).lock_contention("admission")


def _ended(store):
    writer = _writer(store)
    writer.lock_contention("admission")
    _rewrite(store, since=_ago(125))
    writer.idle()


def _gone(store):
    _writer(store).lock_contention("admission")
    _rewrite(store, since=_ago(900), updated_at=_ago(600))


def _not_json(store):
    store.health_path("beta").parent.mkdir(parents=True, exist_ok=True)
    store.health_path("beta").write_bytes(b"\xff\xfe{")


def _bad_time(store):
    _writer(store).lock_contention("admission")
    _rewrite(store, since="yesterday")


def _odd_values(store):
    _writer(store).lock_contention("admission")
    _rewrite(store, since=_ago(125), reason_code=["store_lock_contention"])


@pytest.mark.parametrize("make", [_short, _ended, _gone, _not_json, _bad_time, _odd_values])
def test_no_new_alarm(store, capsys, make):
    make(store)

    code, check, _, _ = _doctor(store, capsys)

    assert check is None
    assert code == 0 or make is _not_json  # an unreadable health file is already an error on Windows


def test_damaged_detail_and_warnings_do_not_break_the_warning(store, capsys):
    _writer(store).lock_contention("admission")
    _rewrite(store, since=_ago(125), reason_detail={"a": 1}, warnings="lock_contention_admission")

    _, check, _, _ = _doctor(store, capsys)

    (row,) = check["data"]["agents"]
    assert (row["phase"], row["lock"]) == (None, None)


def test_the_wait_is_timed_from_its_own_start_not_from_an_earlier_provider_wait(store):
    writer = _writer(store)
    writer.parked({"id": "m1"}, reason_code="usage_limit_parked")
    writer._since = _ago(3600)  # the provider wait began an hour ago, in the same health state

    writer.lock_contention("finalization")

    since = datetime.fromisoformat(store.read_health_raw("beta")["since"].replace("Z", "+00:00"))
    assert (datetime.now(timezone.utc) - since).total_seconds() < 60


def test_the_lead_waiting_for_its_lease_is_named_with_the_lock(store, monkeypatch, capsys):
    store.set_managed_lead_loop("beta")
    seen = []

    def one_turn(_store, _agent, drive, **_kwargs):
        original = store.renew_lead_loop_lease
        attempts = []

        def renew(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise LockContention("busy", what="lead-loop lease lock", lock_file="lease.lock")
            if len(attempts) == 2:  # still waiting: age the record, then ask doctor
                _rewrite(store, since=_ago(125))
                seen.append(_doctor(store, capsys))
            return original(*args, **kwargs)

        monkeypatch.setattr(store, "renew_lead_loop_lease", renew)
        assert drive({"id": "sample"})
        return 1

    monkeypatch.setattr(run, "make_drive", lambda *a, **k: lambda record: True)
    monkeypatch.setattr(loop, "run_loop", one_turn)

    cli._wrap_loop_mode(store, "beta", cli="claude", base_argv=[sys.executable, "-c", "pass"],
                        sender="beta", min_interval=0, render=False, lead_loop=True)

    ((code, check, _, _),) = seen
    assert code == 0 and check["status"] == "warn"
    assert "lead-loop lease lock" in check["details"]
    assert check["data"]["agents"][0]["lock"] == "lead-loop lease lock"
