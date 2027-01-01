"""Tests for CLI subcommands via the parser, exercised through main().

Most CLI logic is identity resolution + roster validation. We invoke
`main(argv)` rather than subprocess-ing to keep tests fast and to
capture stderr/stdout via capsys.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agenttalk import cli, health as hm
from agenttalk.store import Store
from agenttalk.wrapper.events import Event, EventType
from agenttalk.wrapper.health import WrapperHealthWriter


def _all_planner_states() -> list[str]:
    """Every literal state string `supervisor._plan_one` can emit, extracted
    directly from the LIVE source (never hand-copied into this test) - see
    the identical helper + rationale in test_doctor.py. Duplicated rather
    than shared: this repo's test modules are self-contained by convention.

    round-3 review minor: assert the healthy allowlist is a SUBSET of the
    extraction rather than a bare length floor - a floor tolerates coverage
    silently shrinking; a subset check fails positively if a rename drops an
    allowlisted state out of the extraction."""
    src = inspect.getsource(cli.sup._plan_one)
    states = set(re.findall(r'state\s*=\s*"([A-Z][A-Z0-9_]+)"', src))
    states.update(re.findall(r'_healthy\(\s*"([A-Z][A-Z0-9_]+)"', src))
    assert cli.sup.CLI_CHILD_HEALTHY_STATES <= states, (
        f"extraction missed a known-healthy state: "
        f"{cli.sup.CLI_CHILD_HEALTHY_STATES - states} not found in {sorted(states)}")
    return sorted(states)


# Helper: run main() under a fixed root so we don't depend on cwd
def _run(argv: list[str], root: Path) -> int:
    return cli.main(["--root", str(root), *argv])


def test_git_timeout_returns_failure_sentinel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def timeout(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="git", timeout=15)

    monkeypatch.setattr(subprocess, "run", timeout)
    assert cli._git(tmp_path, ["status"]) == (-1, "")


def _run_expect_exit(argv: list[str], root: Path, code: int) -> None:
    """Run main() and assert it exits with the given code.

    Handles both error paths: `sys.exit(N)` raises SystemExit, while
    `raise ValueError(...)` is caught in main() and returned as an
    integer. Either way, the wrapper script (`sys.exit(main())`) ends
    up with the same OS-level exit code, so the test treats them
    equivalently.
    """
    try:
        rc = cli.main(["--root", str(root), *argv])
    except SystemExit as e:
        actual = 0 if e.code is None else int(e.code)
    else:
        actual = int(rc)
    assert actual == code, f"expected exit code {code}, got {actual}"


@pytest.mark.parametrize("command", ["send", "reply", "escalate"])
def test_bus_write_command_exits_nonzero_when_publication_lock_fails(
    command: str,
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(store_root)
    inbound = store.send(
        sender="alpha",
        recipient="beta",
        kind="question",
        body="answer?",
        meta={"request_id": "q-durability-contract"},
    )
    argv = {
        "send": [
            "send", "--from", "beta", "--to", "alpha",
            "-m", "payload", "--quiet",
        ],
        "reply": [
            "reply", "--from", "beta", "--to-id", inbound.id,
            "-m", "answer", "--quiet",
        ],
        "escalate": [
            "escalate", "--from", "beta", "--to", "alpha",
            "-m", "operator decision needed", "--quiet",
        ],
    }[command]
    before = [message.id for message in store.valid_messages()]
    lock_attempted = False

    def fail_publication_lock(_self: Store, **_kwargs):
        nonlocal lock_attempted
        lock_attempted = True
        raise TimeoutError("injected message-publication lock failure")

    monkeypatch.setattr(Store, "_message_publication_lock", fail_publication_lock)

    rc = _run(argv, store_root)
    after = [message.id for message in store.valid_messages()]

    assert (rc, lock_attempted, after) == (2, True, before)


def _approval_meta_args() -> list[str]:
    return [
        "--meta", "status=approved",
        "--meta", "risk_class=none",
        "--meta", "release_blocker=no",
        "--meta", "tests_referenced=n/a",
        "--meta", "tests_executed=n/a",
        "--meta", "evidence=n/a",
        "--meta", "residual_risk=n/a",
        "--meta", "na_reason=lightweight review",
    ]


def test_start_init_if_absent_requires_explicit_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.chdir(tmp_path)

    rc = cli.main(["start", "--init-if-absent", "--agents", "alpha,beta", "--dry-run"])

    assert rc == 2
    assert not (tmp_path / ".agenttalk").exists()
    assert "requires an explicit location" in capsys.readouterr().err


def test_start_init_if_absent_here_dry_run_bootstraps_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.chdir(tmp_path)

    rc = cli.main(["start", "--init-if-absent", "--here", "--agents", "alpha,beta", "--dry-run"])

    assert rc == 0
    assert (tmp_path / ".agenttalk" / "config.json").exists()
    out = capsys.readouterr().out
    assert '"initialized": true' in out


# ----------------------------------------------------- init: hint emission

def test_init_prints_concrete_env_hint_for_two_agents(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    rc = cli.main(["init", "--path", str(tmp_path), "--agents", "claude,codex"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "AGENTTALK_SELF='claude'" in out
    assert "AGENTTALK_PEER='codex'" in out
    assert "Terminal A" in out
    assert "Terminal B" in out


def test_init_accepts_single_claude_agent(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    rc = cli.main(["init", "--path", str(tmp_path), "--agents", "claude"])

    assert rc == 0
    assert json.loads((tmp_path / ".agenttalk" / "config.json").read_text())["agents"] == ["claude"]
    assert "AGENTTALK_SELF='claude'" in capsys.readouterr().out


def test_init_accepts_single_codex_agent(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    rc = cli.main(["init", "--path", str(tmp_path), "--agents", "codex"])

    assert rc == 0
    assert json.loads((tmp_path / ".agenttalk" / "config.json").read_text())["agents"] == ["codex"]
    assert "AGENTTALK_SELF='codex'" in capsys.readouterr().out


def test_init_uses_generic_hint_for_three_agents(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    rc = cli.main(["init", "--path", str(tmp_path), "--agents", "a,b,c"])
    assert rc == 0
    out = capsys.readouterr().out
    # Generic guidance, no Terminal A/B with specific names
    assert "<name>" in out
    assert "Terminal A" not in out


# ------------------------------------------- identity resolution: explicit

def test_send_with_explicit_from_and_to(store_root: Path, capsys: pytest.CaptureFixture) -> None:
    rc = _run(["send", "--from", "alpha", "--to", "beta", "-m", "hi"], store_root)
    assert rc == 0
    msgs = list((store_root / ".agenttalk" / "messages").glob("*.json"))
    assert len(msgs) == 1
    data = json.loads(msgs[0].read_text(encoding="utf-8"))
    assert data["from"] == "alpha"
    assert data["to"] == "beta"


# --------------------------------------------- identity resolution: env

def test_send_picks_up_env_self_and_peer(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTTALK_SELF", "beta")
    monkeypatch.setenv("AGENTTALK_PEER", "alpha")
    rc = _run(["send", "-m", "via env"], store_root)
    assert rc == 0
    msgs = list((store_root / ".agenttalk" / "messages").glob("*.json"))
    data = json.loads(msgs[0].read_text(encoding="utf-8"))
    assert data["from"] == "beta"
    assert data["to"] == "alpha"


def test_send_auto_peer_in_two_agent_roster(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    rc = _run(["send", "-m", "auto-peered"], store_root)
    assert rc == 0
    msgs = list((store_root / ".agenttalk" / "messages").glob("*.json"))
    data = json.loads(msgs[0].read_text(encoding="utf-8"))
    assert data["from"] == "alpha"
    assert data["to"] == "beta"


# ----------------------------------------------- resolution: failure modes

def test_send_exits_2_when_no_self_anywhere(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    _run_expect_exit(["send", "-m", "no self"], store_root, 2)
    err = capsys.readouterr().err
    assert "AGENTTALK_SELF" in err


def test_send_exits_2_when_self_not_in_roster(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setenv("AGENTTALK_SELF", "typo")
    _run_expect_exit(["send", "-m", "typo"], store_root, 2)
    err = capsys.readouterr().err
    assert "'typo' is not in the project roster" in err


def test_send_rejects_self_mail(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    monkeypatch.setenv("AGENTTALK_PEER", "alpha")
    _run_expect_exit(["send", "-m", "self mail"], store_root, 2)
    err = capsys.readouterr().err
    assert "self-message" in err or "same as self" in err


def test_send_exits_2_when_peer_ambiguous_in_3_agent_roster(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    Store(tmp_path).init(["a", "b", "c"])
    monkeypatch.setenv("AGENTTALK_SELF", "a")
    _run_expect_exit(["send", "-m", "no peer"], tmp_path, 2)
    err = capsys.readouterr().err
    assert "AGENTTALK_PEER" in err


def test_wait_exits_2_before_loop_on_unknown_self(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """Regression for Codex blocker: unknown self must exit 2 before the
    poll loop and must NOT write a phantom heartbeat file."""
    monkeypatch.setenv("AGENTTALK_SELF", "typo")
    _run_expect_exit(
        ["wait", "--timeout", "0.3", "--heartbeat-interval", "0.1", "--quiet"],
        store_root,
        2,
    )
    assert not (store_root / ".agenttalk" / "state" / "typo.heartbeat").exists()


def test_invalid_meta_exits_2_not_1(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Regression: --meta without `=` used to raise SystemExit(str),
    which exits 1 — that collides with `agenttalk wait`'s timeout
    signal and would confuse a wait-consuming loop. Must exit 2 instead.
    """
    _run_expect_exit(
        ["send", "--from", "alpha", "--to", "beta", "-m", "x", "--meta", "bad_no_equals"],
        store_root,
        2,
    )
    err = capsys.readouterr().err
    assert "--meta expects key=value" in err


def test_init_rejects_path_traversal_in_agent_name(
    tmp_path: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Regression for the v0.2.0 review blocker: path-like agent names
    must not be allowed to escape .agenttalk/state/ during init."""
    _run_expect_exit(
        ["init", "--path", str(tmp_path), "--agents", "alpha,..\\..\\outside"],
        tmp_path,
        2,
    )
    err = capsys.readouterr().err
    assert "not a safe identifier" in err
    # And no escaped file was created
    assert not (tmp_path.parent / "outside.cursor").exists()
    assert not (tmp_path / "outside.cursor").exists()


def test_init_rejects_duplicate_agents(
    tmp_path: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    _run_expect_exit(
        ["init", "--path", str(tmp_path), "--agents", "alpha,alpha"],
        tmp_path,
        2,
    )
    err = capsys.readouterr().err
    assert "more than once" in err


def test_unsafe_env_self_exits_2(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """A malicious AGENTTALK_SELF env var (e.g. ../outside) must be
    rejected with exit 2 before any filesystem interpolation, even if
    it would also fail the roster check later."""
    monkeypatch.setenv("AGENTTALK_SELF", "../outside")
    _run_expect_exit(["recv"], store_root, 2)
    err = capsys.readouterr().err
    assert "not a safe identifier" in err


# ----------------------------------------------------- recv / status flow

def test_recv_then_status_shows_unread_count(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "one"], store_root)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "two"], store_root)
    capsys.readouterr()  # discard
    _run(["status"], store_root)
    out = capsys.readouterr().out
    assert "unread=2" in out


def test_recv_ack_advances_cursor(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "one"], store_root)
    rc = _run(["recv", "--for", "beta", "--ack"], store_root)
    assert rc == 0
    capsys.readouterr()
    _run(["status"], store_root)
    out = capsys.readouterr().out
    assert "unread=0" in out


# ------------------------------------------------------ status --json output

def test_status_json_schema(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """status --json must emit a stable contract that the consult skill
    and any other automation can parse without regex-ing the human text."""
    import json as _json
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "hello"], store_root)
    capsys.readouterr()
    rc = _run(["status", "--json"], store_root)
    assert rc == 0
    payload = _json.loads(capsys.readouterr().out)
    # Required top-level keys
    assert "root" not in payload and "project_id" not in payload
    assert _run(["status", "--json", "--show-personal"], store_root) == 0
    assert _json.loads(capsys.readouterr().out)["root"] == str(store_root)
    assert payload["session_id"]
    assert payload["message_count"] == 1
    assert payload["stale_threshold_seconds"] == 60.0
    # Per-agent shape
    names = {a["name"] for a in payload["agents"]}
    assert names == {"alpha", "beta"}
    for a in payload["agents"]:
        # heartbeat / last_seen / stale tri-null when no wait has run
        assert a["heartbeat"] is None
        assert a["last_seen_seconds"] is None
        assert a["stale"] is None
        # cursor is None until something ack'd
        assert a["cursor"] is None
        assert "capacity" not in a
    # beta got the message, so beta is unread=1
    beta = next(a for a in payload["agents"] if a["name"] == "beta")
    assert beta["unread"] == 1
    from agenttalk import capacity as capmod
    Store(store_root).write_capacity(
        "alpha", capmod.CapacitySnapshot.unknown("alpha", account="codex:test:home-12345678").to_dict()
    )
    assert _run(["status", "--json"], store_root) == 0
    rows = {a["name"]: a for a in _json.loads(capsys.readouterr().out)["agents"]}
    assert set(rows["alpha"]["capacity"]) == {"state", "observed_at", "reason", "account_group"}
    assert rows["alpha"]["capacity"]["account_group"] == ["alpha"]
    assert "capacity" not in rows["beta"]


def test_status_json_includes_heartbeat_when_set(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """If an agent has a heartbeat on disk, status --json must surface
    its ISO timestamp + computed age + stale flag."""
    import json as _json
    from agenttalk.store import Store
    s = Store(store_root)
    s.write_heartbeat("alpha")
    capsys.readouterr()
    _run(["status", "--json"], store_root)
    payload = _json.loads(capsys.readouterr().out)
    alpha = next(a for a in payload["agents"] if a["name"] == "alpha")
    assert alpha["heartbeat"] is not None
    assert alpha["heartbeat"].endswith("Z")
    assert isinstance(alpha["last_seen_seconds"], float)
    assert alpha["last_seen_seconds"] < 5
    assert alpha["stale"] is False


def test_status_operator_lead_uses_last_seen_liveness_when_health_missing(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    s = Store(store_root)
    s.set_role("alpha", "lead")
    s.set_operator_facing("alpha")
    s.write_heartbeat("alpha")

    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    alpha = next(a for a in payload["agents"] if a["name"] == "alpha")
    assert alpha["health"]["state"] == "unknown"
    assert alpha["health"]["reason_code"] == "health_missing"
    assert alpha["lead_liveness"]["state"] == "active"
    assert alpha["health_display"] == {"state": "active", "source": "bus_last_seen"}

    rc = _run(["status"], store_root)

    assert rc == 0
    out = capsys.readouterr().out
    assert "alpha" in out
    assert "health=active" in out


def test_status_operator_lead_liveness_uses_status_stale_threshold(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    s = Store(store_root)
    s.set_role("alpha", "lead")
    s.set_operator_facing("alpha")
    old = datetime.now(timezone.utc) - timedelta(seconds=75)
    (s.state_dir / "alpha.heartbeat").write_text(
        old.isoformat().replace("+00:00", "Z"), encoding="utf-8")

    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    alpha = next(a for a in payload["agents"] if a["name"] == "alpha")
    assert alpha["stale"] is True
    assert alpha["lead_liveness"]["state"] == "unknown"
    assert "health_display" not in alpha


def test_status_wrapped_lead_stale_health_not_forced_active(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    s = Store(store_root)
    s.set_role("alpha", "lead")
    s.set_operator_facing("alpha")
    s.write_heartbeat("alpha")
    old = datetime.now(timezone.utc) - timedelta(seconds=999)
    old_iso = old.isoformat(timespec="microseconds").replace("+00:00", "Z")
    s.write_health("alpha", hm.build_snapshot(
        agent="alpha",
        cli="codex",
        mode="wrapped",
        state=hm.STATE_IDLE_WAITING,
        updated_at=old_iso,
        since=old_iso,
        reason_code="idle_waiting",
    ))

    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    alpha = next(a for a in payload["agents"] if a["name"] == "alpha")
    assert alpha["stale"] is False
    assert alpha["health"]["state"] == hm.STATE_UNKNOWN
    assert alpha["health"]["reason_code"] == "health_stale_ttl"
    assert "lead_liveness" not in alpha
    assert "health_display" not in alpha


def test_status_supervisor_assessment_fail_safe(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    def boom(*_args, **_kwargs):
        raise ValueError("bad supervisor report")

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", boom)

    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert "supervisor_assessment_unavailable:ValueError" in payload["warnings"]


def test_supervisor_cli_read_fail_safe(
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    def boom(*_args, **_kwargs):
        raise ValueError("bad supervisor report")

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", boom)

    rc = _run(["supervisor", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["agents"] == []
    assert "supervisor_read_unavailable:ValueError" in payload["event_ring"]["warnings"]


def test_supervisor_cli_now_infinity_is_rejected(store_root: Path) -> None:
    _run_expect_exit(["supervisor", "--json", "--now", "Infinity"], store_root, 2)


def test_status_human_output_unchanged_for_no_heartbeat(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Backwards-compat: bare `status` (no --json) still emits the
    same human format we had before."""
    _run(["status"], store_root)
    out = capsys.readouterr().out
    assert "root:" in out
    assert "session_id:" in out
    assert "agents:" in out
    assert "(no heartbeat)" in out


def test_status_shows_last_progress_note_while_working(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """#164: status surfaces the seat's own most recent progress note (text
    read from the actual bus message, never from health.json) while its
    health state is a working one."""
    s = Store(store_root)
    since = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    s.write_health("beta", hm.build_snapshot(
        agent="beta", cli="claude", mode="continuous",
        state=hm.STATE_WORKING_TURN, since=since, reason_code="turn_spawned",
    ))
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"], store_root)
    mid = Store(store_root).all_messages()[0].id
    _run(["progress", "--from", "beta", "--to-id", mid,
          "-m", "checking the 3rd file now"], store_root)
    capsys.readouterr()
    _run(["status"], store_root)
    out = capsys.readouterr().out
    beta_line = next(line for line in out.splitlines() if line.strip().startswith("beta"))
    assert 'progress="checking the 3rd file now"' in beta_line

    _run(["status", "--json"], store_root)
    payload = json.loads(capsys.readouterr().out)
    beta_row = next(a for a in payload["agents"] if a["name"] == "beta")
    assert beta_row["last_progress_note"]["text"] == "checking the 3rd file now"
    assert isinstance(beta_row["last_progress_note"]["age_seconds"], (int, float))


def test_status_keeps_the_progress_note_when_the_turn_changes_state(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """#369: ``since`` restarts at every change of state inside a turn, so the
    wrapper's own writes must not hide the note about the message being worked."""
    s = Store(store_root)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"], store_root)
    mid = s.all_messages()[0].id
    writer = WrapperHealthWriter(s, "beta", "claude", mode="loop")
    writer.turn_start({"id": mid})
    writer.event(Event(EventType.MODEL_OUTPUT, text="working"))
    _run(["progress", "--from", "beta", "--to-id", mid, "-m", "half way"], store_root)
    time.sleep(0.05)
    writer.degraded(None)
    writer.event(Event(EventType.MODEL_OUTPUT, text="still working"))
    writer._write(hm.STATE_WORKING_TURN, reason_code="progress_event", force=True)
    capsys.readouterr()
    _run(["status", "--json"], store_root)
    row = next(a for a in json.loads(capsys.readouterr().out)["agents"] if a["name"] == "beta")
    assert row["health"]["state"] == hm.STATE_WORKING_TURN
    assert row["last_progress_note"]["text"] == "half way"

    writer.turn_start({"id": "another-message"})
    writer._write(hm.STATE_WORKING_TURN, reason_code="progress_event", force=True)
    _run(["status", "--json"], store_root)
    row = next(a for a in json.loads(capsys.readouterr().out)["agents"] if a["name"] == "beta")
    assert "last_progress_note" not in row


def test_status_shows_the_note_of_the_message_being_worked_not_a_later_note_of_an_earlier_one(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """#369: a note about another message is not this turn's note, however new it is."""
    s = Store(store_root)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "first"], store_root)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "second"], store_root)
    earlier, current = (m.id for m in s.all_messages())
    WrapperHealthWriter(s, "beta", "claude", mode="loop").turn_start({"id": current})
    _run(["progress", "--from", "beta", "--to-id", current, "-m", "on the second"], store_root)
    _run(["progress", "--from", "beta", "--to-id", earlier, "-m", "about the first"], store_root)
    capsys.readouterr()
    _run(["status", "--json"], store_root)
    row = next(a for a in json.loads(capsys.readouterr().out)["agents"] if a["name"] == "beta")
    assert row["last_progress_note"]["text"] == "on the second"


def test_status_progress_note_absent_once_idle(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Once the seat's health returns to idle_waiting, an EARLIER turn's
    progress note stops showing (resolved-aware, same convention as #162's
    reply-refused summary)."""
    s = Store(store_root)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"], store_root)
    mid = Store(store_root).all_messages()[0].id
    s.write_health("beta", hm.build_snapshot(
        agent="beta", cli="claude", mode="continuous",
        state=hm.STATE_WORKING_TURN, since="2026-01-01T00:00:00Z",
        reason_code="turn_spawned",
    ))
    _run(["progress", "--from", "beta", "--to-id", mid, "-m", "in progress"],
         store_root)
    s.write_health("beta", hm.build_snapshot(
        agent="beta", cli="claude", mode="continuous",
        state=hm.STATE_IDLE_WAITING, since=datetime.now(timezone.utc)
        .isoformat().replace("+00:00", "Z"), reason_code="idle_waiting",
    ))
    capsys.readouterr()
    _run(["status"], store_root)
    out = capsys.readouterr().out
    assert "in progress" not in out
    _run(["status", "--json"], store_root)
    payload = json.loads(capsys.readouterr().out)
    beta_row = next(a for a in payload["agents"] if a["name"] == "beta")
    assert "last_progress_note" not in beta_row


def test_status_human_output_primary_health_is_strict_verdict_when_present(
    store_root: Path,
    capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#105: `health=` in the human `status` line is the wrapper's OWN
    self-report - it cannot notice its own CLI child dying, so a fresh
    heartbeat + healthy-looking self-report can coexist with a confirmed-dead
    CLI child. When the supervisor has an independently-verified strict
    verdict, it must be the PRIMARY `health=` value (never the self-report),
    with the self-report demoted to a parenthetical, not dropped."""
    s = Store(store_root)
    s.write_heartbeat("alpha")
    s.write_health("alpha", hm.build_snapshot(
        agent="alpha", cli="codex", mode="wrapped",
        state=hm.STATE_IDLE_WAITING,
        updated_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        since=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        reason_code="idle_waiting",
    ))

    def fake_observation(store, *, now_epoch, state, supervisor_config,
                         snapshot, event_limit, lead_liveness_stale_after_seconds):
        return {"schema_version": 1, "agents": [
            {"name": "alpha", "decision": {"state": "STUCK_OR_DEAD", "action": "warn_only"}},
        ], "event_ring": {"warnings": []}}

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", fake_observation)
    _run(["status"], store_root)
    out = capsys.readouterr().out
    alpha_line = next(line for line in out.splitlines() if line.strip().startswith("alpha"))
    assert "health=STUCK_OR_DEAD" in alpha_line
    assert "wrapper self-reports idle_waiting" in alpha_line
    # Never the bare self-reported state as the primary indicator.
    assert "health=idle_waiting" not in alpha_line


@pytest.mark.parametrize("verdict_state", _all_planner_states())
def test_status_human_output_never_shows_self_report_for_a_non_healthy_verdict(
    store_root: Path,
    capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    verdict_state: str,
) -> None:
    """#105 round-2: drive EVERY planner-emittable state through `status`'s
    human output with a fresh heartbeat and a healthy-looking self-report.
    Only the two states that confirm the child healthy may leave the raw
    self-report as the primary `health=` value - every other state, known or
    not, must override it. Parametrized over the extracted state list (see
    _all_planner_states) so this inherits a new state automatically."""
    s = Store(store_root)
    s.write_heartbeat("alpha")
    s.write_health("alpha", hm.build_snapshot(
        agent="alpha", cli="codex", mode="wrapped",
        state=hm.STATE_IDLE_WAITING,
        updated_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        since=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        reason_code="idle_waiting",
    ))

    def fake_observation(store, *, now_epoch, state, supervisor_config,
                         snapshot, event_limit, lead_liveness_stale_after_seconds):
        return {"schema_version": 1, "agents": [
            {"name": "alpha", "decision": {"state": verdict_state, "action": "none"}},
        ], "event_ring": {"warnings": []}}

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", fake_observation)
    _run(["status"], store_root)
    out = capsys.readouterr().out
    alpha_line = next(line for line in out.splitlines() if line.strip().startswith("alpha"))

    if cli.sup.cli_child_verdict_is_healthy(verdict_state):
        assert "health=idle_waiting" in alpha_line, (verdict_state, alpha_line)
    else:
        assert f"health={verdict_state}" in alpha_line, (
            f"verdict state {verdict_state!r} is not confirmed healthy but the "
            f"self-report still won: {alpha_line!r}")
        assert "health=idle_waiting" not in alpha_line, alpha_line


def test_status_marks_stale_supervisor_snapshot_and_ignores_its_process_data(
    store_root: Path,
    capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#124: the supervisor-snapshot.json file carries no timestamp of its
    own - the file's mtime is the ONLY freshness signal. `status` used to
    read+trust it regardless of age, so a snapshot from a supervisor that
    stalled or died minutes ago would render as current process truth. A
    stale snapshot must (a) surface a warning naming it stale and (b) be
    treated as ABSENT - never handed to the planner as live process facts -
    mirroring #105's degrade-safe `snapshot=None` contract exactly."""
    snap_path = Store(store_root).dir / "supervisor-snapshot.json"
    snap_path.write_text(json.dumps([{"pid": 4242}]), encoding="utf-8")
    old = time.time() - 999
    os.utime(snap_path, (old, old))

    captured: dict[str, object] = {}

    def spy_observation(store, *, now_epoch, state, supervisor_config,
                        snapshot, event_limit, lead_liveness_stale_after_seconds):
        captured["snapshot"] = snapshot
        return {"agents": [], "event_ring": {"warnings": []}}

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", spy_observation)
    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert any(w.startswith("supervisor_snapshot_stale:") for w in payload["warnings"]), (
        payload["warnings"]
    )
    assert captured["snapshot"] is None


def test_status_fresh_supervisor_snapshot_passes_through_unstaled(
    store_root: Path,
    capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#124 companion: a snapshot written just now is NOT penalized - the
    fix must gate on age, not reject every snapshot outright."""
    snap_path = Store(store_root).dir / "supervisor-snapshot.json"
    snap_path.write_text(json.dumps([{"pid": 4242}]), encoding="utf-8")

    captured: dict[str, object] = {}

    def spy_observation(store, *, now_epoch, state, supervisor_config,
                        snapshot, event_limit, lead_liveness_stale_after_seconds):
        captured["snapshot"] = snapshot
        return {"agents": [], "event_ring": {"warnings": []}}

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", spy_observation)
    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert not any(w.startswith("supervisor_snapshot_stale:") for w in payload["warnings"])
    assert captured["snapshot"] == [{"pid": 4242}]


def test_status_supervisor_snapshot_staleness_scales_with_configured_poll_seconds(
    store_root: Path,
    capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#124 round-2 minor (a): a bare 60s threshold would misclassify EVERY
    snapshot as stale for an operator who configured a slower poll cadence
    than the default. A snapshot older than the OLD fixed 60s bound, but
    still fresh relative to 4x the CONFIGURED poll_seconds, must NOT be
    treated as stale."""
    s = Store(store_root)
    (s.dir / "supervisor.json").write_text(
        json.dumps({"poll_seconds": 30}), encoding="utf-8")
    snap_path = s.dir / "supervisor-snapshot.json"
    snap_path.write_text(json.dumps([{"pid": 4242}]), encoding="utf-8")
    age = 70.0  # > the old fixed 60s bound, < max(60, 4*30)=120s
    old_mtime = time.time() - age
    os.utime(snap_path, (old_mtime, old_mtime))

    captured: dict[str, object] = {}

    def spy_observation(store, *, now_epoch, state, supervisor_config,
                        snapshot, event_limit, lead_liveness_stale_after_seconds):
        captured["snapshot"] = snapshot
        return {"agents": [], "event_ring": {"warnings": []}}

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", spy_observation)
    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert not any(w.startswith("supervisor_snapshot_stale:") for w in payload["warnings"]), (
        payload["warnings"])
    assert captured["snapshot"] == [{"pid": 4242}]


def test_status_supervisor_snapshot_unstatable_after_read_is_visible_not_silent(
    store_root: Path,
    capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#124 round-2 minor (b): a stat() failure AFTER a successful read/parse
    (the file existed and parsed, then vanished/became unreadable between
    the two calls) used to silently drop the snapshot with no warning - the
    exact silent-degrade shape #124 exists to close. Must surface a warning
    like every other degrade path here.

    round-6 review (CI platform bug): this originally monkeypatched the
    SHARED ``pathlib.Path.stat`` classmethod, which also backs
    ``Path.exists()`` - and ``exists()``'s own OSError-handling is
    platform/version-sensitive (it only swallows specific errno-tagged
    errors on some pathlib implementations, and our plain ``OSError("...")``
    has no errno), so on Linux/macOS CI the SAME patched failure leaked out
    of ``_read_supervisor_snapshot``'s unrelated ``path.exists()`` check
    before the "successful read" this test needs ever happened, crashing
    `status` outright instead of reaching the code path under test. Testing
    the CONDITION instead: monkeypatch cli._supervisor_snapshot_path (our
    own accessor, called ONLY for its later `.stat()` call - see
    _fresh_supervisor_snapshot) to return a stand-in whose `.stat()` raises,
    never touching the real Path class or its `.exists()`/`.read_text()`
    behavior at all."""
    snap_path = Store(store_root).dir / "supervisor-snapshot.json"
    snap_path.write_text(json.dumps([{"pid": 4242}]), encoding="utf-8")

    class _UnstatablePath:
        def stat(self):
            raise OSError("simulated stat failure after a successful read")

    monkeypatch.setattr(cli, "_supervisor_snapshot_path",
                        lambda store, path_value=None: _UnstatablePath())

    def spy_observation(store, *, now_epoch, state, supervisor_config,
                        snapshot, event_limit, lead_liveness_stale_after_seconds):
        return {"agents": [], "event_ring": {"warnings": []}}

    monkeypatch.setattr(cli.sup, "build_supervisor_observation", spy_observation)
    rc = _run(["status", "--json"], store_root)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert any(w.startswith("supervisor_snapshot_unstatable:") for w in payload["warnings"]), (
        payload["warnings"])


# ---------------------------------------------------------- cmd_end / transcript

def test_end_sends_kind_end_to_peers_and_exports_transcript(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """`agenttalk end` must (a) send kind=end to every other agent so
    their listen loops exit, and (b) export a markdown transcript."""
    from agenttalk.store import Store
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "hi"], store_root)
    capsys.readouterr()
    rc = _run(["end", "--from", "alpha", "--reason", "wrapping up"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "transcript at" in out
    # The peer agent should have an unread kind=end message
    s = Store(store_root)
    end_msgs = [m for m in s.messages_for("beta") if m.kind == "end"]
    assert len(end_msgs) == 1
    assert end_msgs[0].body == "wrapping up"
    # And a transcript file was written under sessions/
    transcripts = list((store_root / ".agenttalk" / "sessions").glob("transcript-*.md"))
    assert len(transcripts) == 1


def test_end_with_no_reason_uses_default_body(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    from agenttalk.store import Store
    _run(["end", "--from", "alpha"], store_root)
    s = Store(store_root)
    end_msgs = [m for m in s.messages_for("beta") if m.kind == "end"]
    assert end_msgs[0].body == "session ended"


def test_transcript_subcommand_writes_markdown_by_default(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "one"], store_root)
    capsys.readouterr()
    rc = _run(["transcript"], store_root)
    assert rc == 0
    path = Path(capsys.readouterr().out.strip())
    assert path.exists()
    assert path.suffix == ".md"
    assert "alpha → beta" in path.read_text(encoding="utf-8")


def test_transcript_jsonl_format(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    import json as _json
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "one"], store_root)
    capsys.readouterr()
    _run(["transcript", "--format", "jsonl"], store_root)
    path = Path(capsys.readouterr().out.strip())
    assert path.suffix == ".jsonl"
    lines = [ln for ln in path.read_text(encoding="utf-8").split("\n") if ln]
    assert len(lines) == 1
    assert _json.loads(lines[0])["body"] == "one"


# ------------------------------------------------------------- cmd_wait

def test_wait_returns_0_when_message_already_present(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """If a message is already waiting, `wait` returns 0 immediately."""
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "queued"], store_root)
    capsys.readouterr()
    rc = _run(["wait", "--for", "beta", "--timeout", "1",
               "--heartbeat-interval", "0"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "RECEIVED" in out
    assert "queued" in out


def test_wait_returns_1_on_timeout(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Empty queue + short timeout = exit 1 (the reserved timeout
    signal). Critical so loop skills can distinguish it from errors."""
    rc = _run(["wait", "--for", "beta", "--timeout", "0.5",
               "--heartbeat-interval", "0", "--quiet"], store_root)
    assert rc == 1


def test_wait_writes_heartbeat_at_configured_interval(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """The wait subprocess stamps `.agenttalk/state/<agent>.heartbeat`
    so peers can see who's actively listening."""
    rc = _run(["wait", "--for", "beta", "--timeout", "0.5",
               "--heartbeat-interval", "0.1", "--quiet"], store_root)
    assert rc == 1
    hb = store_root / ".agenttalk" / "state" / "beta.heartbeat"
    assert hb.exists()
    content = hb.read_text(encoding="utf-8").strip()
    assert content.endswith("Z")  # ISO 8601 UTC


def test_wait_advances_cursor_on_received_message(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Default --ack advances the cursor so the same message is
    not re-delivered on the next wait."""
    from agenttalk.store import Store
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "first"], store_root)
    capsys.readouterr()
    _run(["wait", "--for", "beta", "--timeout", "1",
          "--heartbeat-interval", "0"], store_root)
    s = Store(store_root)
    assert s.cursor("beta") != ""
    # Second wait with no new messages should time out
    capsys.readouterr()
    rc = _run(["wait", "--for", "beta", "--timeout", "0.3",
               "--heartbeat-interval", "0", "--quiet"], store_root)
    assert rc == 1


def test_wait_no_ack_keeps_message_unread(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """`--no-ack` returns the message but leaves the cursor; useful
    for browsing / re-handling."""
    from agenttalk.store import Store
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "browse"], store_root)
    capsys.readouterr()
    _run(["wait", "--for", "beta", "--timeout", "1",
          "--heartbeat-interval", "0", "--no-ack"], store_root)
    s = Store(store_root)
    assert s.cursor("beta") == ""
    assert len(s.unread_for("beta")) == 1


# ----------------------------------------- cmd_wait: composing + post-timeout grace

def test_wait_post_timeout_grace_returns_late_message(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """A real reply landing during the post-timeout grace window is still
    delivered with exit 0, not lost to exit 1. Regression for the
    "reply landed 12s after wait timed out" report that motivated 0.8.0."""
    import threading
    from agenttalk.store import Store

    s = Store(store_root)

    def _inject_after_deadline() -> None:
        # Sync on the wait's ACTUAL deadline via the .waiting marker's
        # deadline_epoch (NOT a fixed thread sleep, which races a late arm and
        # could land before the real deadline -> caught by the normal scan, not
        # grace). Send just AFTER the deadline but well within the 3s grace
        # window, so the message is delivered ONLY by the post-timeout grace
        # scan — deterministically exercising the grace path.
        deadline_epoch = None
        poll_until = time.monotonic() + 2.0
        while time.monotonic() < poll_until:
            m = s.read_waiting("beta")
            if m is not None and isinstance(m.get("deadline_epoch"), (int, float)):
                deadline_epoch = m["deadline_epoch"]
                break
            time.sleep(0.02)
        assert deadline_epoch is not None, "wait never published a deadline"
        while time.time() <= deadline_epoch + 0.2:  # past the deadline, in grace
            time.sleep(0.02)
        s.send(sender="alpha", recipient="beta",
               body="just barely in time", kind="message")

    t = threading.Thread(target=_inject_after_deadline, daemon=True)
    t.start()
    try:
        rc = _run(["wait", "--for", "beta", "--timeout", "1",
                   "--grace", "3",
                   "--heartbeat-interval", "0"], store_root)
        assert rc == 0
        out = capsys.readouterr().out
        assert "RECEIVED" in out
        assert "just barely in time" in out
    finally:
        t.join(timeout=5)


def test_wait_grace_zero_returns_immediately_on_deadline(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """--grace 0 reproduces the pre-0.8.0 hard-edge behavior: deadline
    fires, wait exits 1 with no post-scan."""
    rc = _run(["wait", "--for", "beta", "--timeout", "0.3",
               "--grace", "0",
               "--heartbeat-interval", "0", "--quiet"], store_root)
    assert rc == 1


def test_wait_composing_extends_deadline_and_returns_real_reply(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """A `composing` ping extends the deadline so a later real reply is still
    surfaced (and the composing body itself is never returned as a payload).

    PRE-STAGE the composing so the very first poll is guaranteed to see it and
    extend the 0.5s deadline by 2s — no fixed-sleep-vs-deadline race on a tight
    margin (the prior 0.4s-vs-0.5s injection flaked on a loaded runner). The
    real reply is then injected from a thread at a modest 0.3s, which dwarfs
    scheduler jitter inside the ~2.5s extended window. Same model as
    test_wait_duplicate_composing_counted_only_once."""
    import threading
    from agenttalk.store import Store

    s = Store(store_root)
    # Pre-staged: present before the wait arms, so the first scan extends.
    s.send(sender="alpha", recipient="beta", body="hold on", kind="composing")

    def _inject_reply() -> None:
        time.sleep(0.3)  # well inside the +2s extension; not racing a deadline
        s.send(sender="alpha", recipient="beta",
               body="here's the real answer", kind="message")

    t = threading.Thread(target=_inject_reply, daemon=True)
    t.start()
    try:
        rc = _run(["wait", "--for", "beta", "--timeout", "0.5",
                   "--grace", "0",
                   "--composing-extend", "2",
                   "--heartbeat-interval", "0"], store_root)
        assert rc == 0
        out = capsys.readouterr().out
        # The composing log line + the real reply, NOT the composing body
        # as a "received" payload.
        assert "composing from alpha" in out
        assert "RECEIVED" in out
        assert "here's the real answer" in out
        assert "hold on" not in out  # composing body never surfaced
    finally:
        t.join(timeout=5)


def test_wait_composing_extends_deadline_duration(
    store_root: Path,
) -> None:
    """Prove the composing actually extends the deadline BY ITS AMOUNT (not
    just that a reply lands). Pre-stage one composing, send NO real reply, and
    assert the wait runs at least base_timeout + composing_extend before timing
    out. The lower bound is race-free — the loop never returns before its
    (extended) deadline and sleeps never undershoot — so this can't flake, and
    a base-only timeout (~0.5s) would fall well short of the 0.85s floor."""
    from agenttalk.store import Store

    s = Store(store_root)
    s.send(sender="alpha", recipient="beta", body="hold on", kind="composing")
    started = time.time()
    rc = _run(["wait", "--for", "beta", "--timeout", "0.5",
               "--grace", "0",
               "--composing-extend", "0.5",  # extends 0.5 -> ~1.0s effective
               "--heartbeat-interval", "0", "--quiet"], store_root)
    elapsed = time.time() - started
    assert rc == 1  # no real reply: still times out, just later
    assert elapsed >= 0.85, (
        f"composing did not extend the deadline by its amount: {elapsed:.2f}s "
        "(base 0.5 + extend 0.5 should be ~1.0s)"
    )


def test_wait_composing_extension_disabled_with_zero(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """--composing-extend 0: a composing is still consumed (never surfaced as a
    reply) but does NOT extend the deadline.

    PRE-STAGE the composing so the consume-but-don't-extend path is exercised
    on the first scan deterministically; with no extension and no real reply
    the wait times out at its base 0.5s deadline (rc 1) regardless of jitter.
    No thread, no race."""
    from agenttalk.store import Store

    s = Store(store_root)
    s.send(sender="alpha", recipient="beta", body="hold on", kind="composing")
    rc = _run(["wait", "--for", "beta", "--timeout", "0.5",
               "--grace", "0",
               "--composing-extend", "0",
               "--heartbeat-interval", "0", "--quiet"], store_root)
    assert rc == 1  # consumed, not extended, no real reply -> timeout


def test_wait_duplicate_composing_counted_only_once(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """The same composing message id must extend the deadline only on
    its first appearance — the wait loop re-scans the inbox on every
    poll iteration, so we must dedupe by id."""
    # Pre-write a composing so the very first scan sees it.
    store.send(sender="alpha", recipient="beta",
               body="hold on", kind="composing")
    capsys.readouterr()
    # Deadline 0.5s + one extension of 0.5s = 1.0s effective.
    # If the same composing extended on every poll iteration (every 0.1s),
    # the wait would never time out. With dedup, it times out around 1.0s.
    started = time.time()
    rc = _run(["wait", "--for", "beta", "--timeout", "0.5",
               "--grace", "0",
               "--composing-extend", "0.5",
               "--interval", "0.1",
               "--heartbeat-interval", "0"], store_root)
    elapsed = time.time() - started
    assert rc == 1
    # Should land between ~1.0s (one extension) and ~2.5s (slack for CI).
    # Critically, NOT > 5s (which would indicate runaway extension).
    assert elapsed < 4.0, f"wait extended runaway: {elapsed:.2f}s"


def test_wait_consumed_composing_does_not_extend_subsequent_wait(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """A composing ping consumed in one wait must not survive to extend
    the NEXT wait. Under --ack (the default) the first wait advances the
    on-disk cursor past the consumed composing, so a later wait never
    re-sees it and cannot re-extend. Regression for Codex's iter-1
    BLOCKER #2: "single stale composing makes every later wait pay the
    extension again, contradicting the recv --ack rationale that stale
    control pings should not pin the cursor."

    Asserted on the extension's OBSERVABLE output: `wait` prints a
    "composing from <peer>" notice exactly when a ping extends its
    deadline. This is fully deterministic. We deliberately do NOT assert
    on wall-clock elapsed (absolute or relative): the poll loop's
    `time.sleep` can be descheduled and overshoot under CI load, which
    makes any timing threshold flaky while proving nothing the output
    does not already prove.
    """
    # One stale composing in the inbox.
    store.send(sender="alpha", recipient="beta",
               body="hold on", kind="composing")
    capsys.readouterr()
    # First wait: the composing is fresh, so it is consumed for extension
    # (the "composing from alpha" notice prints) AND --ack advances the
    # cursor past it. Run non-quiet so the notice is observable.
    rc1 = _run(["wait", "--for", "beta", "--timeout", "0.2",
                "--grace", "0",
                "--composing-extend", "0.5",
                "--heartbeat-interval", "0"], store_root)
    out1 = capsys.readouterr().out
    assert rc1 == 1
    assert "composing from alpha" in out1            # fresh ping DID extend
    assert Store(store_root).cursor("beta") != ""    # ...and advanced the cursor
    # Second wait: same stale composing, but the cursor is now past it, so it
    # must not be re-seen and must not extend. If the bug existed, the notice
    # would print again.
    rc2 = _run(["wait", "--for", "beta", "--timeout", "0.2",
                "--grace", "0",
                "--composing-extend", "0.5",
                "--heartbeat-interval", "0"], store_root)
    out2 = capsys.readouterr().out
    assert rc2 == 1
    assert "composing from alpha" not in out2, (
        f"second wait re-extended on a stale composing: {out2!r}"
    )


def test_wait_no_ack_leaves_consumed_composings_in_place(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """`--no-ack` documents that the user wants the cursor untouched.
    Under --no-ack, a consumed composing is intentionally NOT
    cursor-advanced — symmetric with how --no-ack treats real
    messages. This pins the tradeoff as a deliberate choice."""
    store.send(sender="alpha", recipient="beta",
               body="hold on", kind="composing")
    capsys.readouterr()
    rc = _run(["wait", "--for", "beta", "--timeout", "0.2",
               "--grace", "0",
               "--composing-extend", "0.5",
               "--heartbeat-interval", "0", "--no-ack", "--quiet"], store_root)
    assert rc == 1
    assert Store(store_root).cursor("beta") == ""


# ------------------------------------------------------------- cmd_composing

def test_composing_subcommand_writes_composing_kind(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    from agenttalk.store import Store
    rc = _run(["composing", "--from", "alpha", "--to", "beta",
               "-m", "still drafting"], store_root)
    assert rc == 0
    msgs = Store(store_root).all_messages()
    assert len(msgs) == 1
    assert msgs[0].kind == "composing"
    assert msgs[0].sender == "alpha"
    assert msgs[0].recipient == "beta"
    assert msgs[0].body == "still drafting"


def test_composing_subcommand_default_body(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    rc = _run(["composing", "--from", "alpha", "--to", "beta"], store_root)
    assert rc == 0
    msgs = Store(store_root).all_messages()
    assert msgs[0].body.startswith("still drafting")


# -------------------------------------------------------------- cmd_progress (#164)

def test_progress_subcommand_writes_progress_kind(store_root: Path) -> None:
    inbound = _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"],
                    store_root)
    assert inbound == 0
    mid = Store(store_root).all_messages()[0].id
    rc = _run(["progress", "--from", "beta", "--to-id", mid,
               "-m", "still working, 3/10 done"], store_root)
    assert rc == 0
    msgs = Store(store_root).all_messages()
    note = msgs[-1]
    assert note.kind == "progress"
    assert note.sender == "beta"
    assert note.recipient == "alpha"
    assert note.body == "still working, 3/10 done"
    assert note.meta.get("progress_for") == mid
    # #164: must never look like a real reply to the two mechanisms that
    # decide whether a turn's answer landed / a thread closed.
    assert "in_reply_to" not in note.meta
    assert "request_id" not in note.meta


def test_progress_is_ungated_unlike_composing(store_root: Path) -> None:
    """Unlike `composing --to-request` (refused off an owed-inbound thread),
    `progress --to-id` works for ANY validated message addressed to the
    sender, with no thread-state gate at all."""
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "fyi, no reply owed"],
         store_root)
    mid = Store(store_root).all_messages()[0].id
    rc = _run(["progress", "--from", "beta", "--to-id", mid, "-m", "noted"],
              store_root)
    assert rc == 0


def test_progress_to_id_not_addressed_to_sender_is_refused(
    store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "hi"], store_root)
    mid = Store(store_root).all_messages()[0].id
    # gamma never received this message - not in this store's roster either,
    # but the anchor lookup itself is what must refuse it.
    rc = _run(["progress", "--from", "alpha", "--to-id", mid, "-m", "noted"],
              store_root)
    assert rc == 2
    err = capsys.readouterr().err
    assert "not found" in err


def test_progress_never_satisfies_landed_reply_exists(store_root: Path) -> None:
    """The wrapper's own dedupe guard (#201) must never treat a progress
    note as the freeform reply it is waiting to publish."""
    from agenttalk import reply_transport
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"],
         store_root)
    record = Store(store_root).all_messages()[0]
    mid = record.id
    _run(["progress", "--from", "beta", "--to-id", mid, "-m", "still going"],
         store_root)
    store = Store(store_root)
    assert reply_transport.landed_reply_exists(
        store, agent="beta",
        record={"id": mid, "from": "alpha", "meta": {}},
    ) is False


def test_recv_hides_progress_by_default(store_root: Path, capsys: pytest.CaptureFixture) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"], store_root)
    mid = Store(store_root).all_messages()[0].id
    _run(["progress", "--from", "beta", "--to-id", mid, "-m", "working on it"],
         store_root)
    rc = _run(["recv", "--for", "alpha"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "working on it" not in out


def test_progress_stamps_health_reason_code_not_text(store_root: Path) -> None:
    """#164: health.json records the reason code + timestamp, NEVER the
    note's own free text (health.py's schema is explicitly content-free)."""
    store = Store(store_root)
    snap = hm.build_snapshot(agent="beta", cli="claude", mode="continuous",
                             state=hm.STATE_WORKING_TURN, since="2026-01-01T00:00:00Z",
                             reason_code="turn_spawned")
    store.write_health("beta", snap)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"], store_root)
    mid = Store(store_root).all_messages()[0].id
    _run(["progress", "--from", "beta", "--to-id", mid, "-m", "secret status text"],
         store_root)
    raw = store.read_health_raw("beta")
    assert raw["reason_code"] == "progress_note"
    assert raw["last_progress_at"] is not None
    assert raw["since"] == "2026-01-01T00:00:00Z"  # unchanged - same turn
    assert "secret status text" not in json.dumps(raw)


def test_progress_health_stamp_is_noop_when_idle(store_root: Path) -> None:
    """A progress note posted with no turn in flight (idle_waiting, or no
    health record at all) leaves health.json untouched - nothing to
    annotate."""
    store = Store(store_root)
    snap = hm.build_snapshot(agent="beta", cli="claude", mode="continuous",
                             state=hm.STATE_IDLE_WAITING, since="2026-01-01T00:00:00Z",
                             reason_code="idle_waiting")
    store.write_health("beta", snap)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "do the thing"], store_root)
    mid = Store(store_root).all_messages()[0].id
    _run(["progress", "--from", "beta", "--to-id", mid, "-m", "hello"], store_root)
    raw = store.read_health_raw("beta")
    assert raw["reason_code"] == "idle_waiting"
    assert raw["last_progress_at"] is None


# ------------------------------------------------------------- cmd_recv: control filter

def test_recv_hides_composing_by_default(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """composing kind is wait-only flow control; recv should not surface
    it (or count it as a "new message") by default."""
    from agenttalk.store import Store
    s = Store(store_root)
    s.send(sender="alpha", recipient="beta",
           body="still drafting", kind="composing")
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "no new messages" in out
    assert "still drafting" not in out


def test_recv_include_control_shows_composing(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    from agenttalk.store import Store
    s = Store(store_root)
    s.send(sender="alpha", recipient="beta",
           body="still drafting", kind="composing")
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta", "--include-control"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "still drafting" in out


def test_recv_ack_advances_past_composing_even_when_hidden(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """A stale composing ping shouldn't pin the cursor forever — --ack
    advances past it even though the visible view was empty."""
    from agenttalk.store import Store
    s = Store(store_root)
    msg = s.send(sender="alpha", recipient="beta",
                 body="ping", kind="composing")
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta", "--ack"], store_root)
    assert rc == 0
    assert Store(store_root).cursor("beta") == msg.id


# ----------------------------------------------------------- agenttalk --version

def test_version_flag_prints_current_version(
    capsys: pytest.CaptureFixture,
) -> None:
    """`agenttalk --version` is part of the support contract; argparse
    raises SystemExit(0) after printing."""
    from agenttalk import __version__
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert __version__ in out
    assert "agenttalk" in out


# ============================================================ issue #5: v0.9.0
# recv footgun + drain + .waiting markers + status warnings + request_id
# ---------------------------------------------------------------------------

# ----------------------------------------------------------- drain command


class _FailOnSecondFlush:
    """Accept two records but confirm delivery of only the first."""

    def __init__(self) -> None:
        self.writes: list[str] = []
        self.flushes = 0

    def write(self, text: str) -> int:
        self.writes.append(text)
        return len(text)

    def flush(self) -> None:
        self.flushes += 1
        if self.flushes == 2:
            raise BrokenPipeError("short reader stopped")


def test_drain_consumes_and_advances_to_newest(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """`drain` prints all unread AND moves the cursor to the newest id —
    the single 'consume my inbox' verb issue #5 found missing."""
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "one"], store_root)
    m2 = store.send(sender="alpha", recipient="beta", body="two", kind="message")
    capsys.readouterr()
    rc = _run(["drain", "--for", "beta"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "one" in out.split("\n") and "two" in out.split("\n")
    assert store.cursor("beta") == m2.id
    # A second drain has nothing left to consume.
    rc = _run(["drain", "--for", "beta"], store_root)
    assert rc == 0
    assert "no new messages" in capsys.readouterr().out


@pytest.mark.parametrize(
    "command",
    [
        ["drain", "--for", "beta"],
        ["recv", "--for", "beta", "--ack"],
        ["recv", "--for", "beta", "--ack", "--json"],
    ],
)
def test_unbounded_consuming_receive_refuses_pipe_without_consuming(
    command: list[str],
    store: Store,
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """A real FIFO is refused before output, so a short reader cannot eat mail."""
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    store.send(sender="alpha", recipient="beta", body="two", kind="message")
    read_fd, write_fd = os.pipe()
    try:
        with os.fdopen(write_fd, "w", encoding="utf-8") as pipe_writer:
            with monkeypatch.context() as patch:
                patch.setattr(cli.sys, "stdout", pipe_writer)
                rc = _run(command, store_root)
        pipe_output = os.read(read_fd, 65536)
    finally:
        os.close(read_fd)

    assert rc == 2
    assert pipe_output == b""
    assert store.cursor("beta") == ""
    error = capsys.readouterr().err
    assert "unbounded consuming read" in error
    assert "--limit" in error


def test_drain_unbounded_regular_file_redirect_consumes_everything(
    store: Store,
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A regular file captures the complete stream and must not trip the FIFO guard."""
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    newest = store.send(sender="alpha", recipient="beta", body="two", kind="message")
    output_path = store_root / "drain-output.txt"

    with output_path.open("w", encoding="utf-8") as output:
        with monkeypatch.context() as patch:
            patch.setattr(cli.sys, "stdout", output)
            rc = _run(["drain", "--for", "beta"], store_root)

    assert rc == 0
    assert output_path.read_text(encoding="utf-8").count("AGENTTALK :: INBOX") == 2
    assert store.cursor("beta") == newest.id


def test_drain_commits_only_records_whose_flush_succeeded(
    store: Store,
    store_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = store.send(sender="alpha", recipient="beta", body="one", kind="message")
    store.send(sender="alpha", recipient="beta", body="two", kind="message")
    output = _FailOnSecondFlush()

    with monkeypatch.context() as patch:
        patch.setattr(cli.sys, "stdout", output)
        rc = _run(["drain", "--for", "beta"], store_root)

    assert rc == 2
    assert len(output.writes) == 2
    assert store.cursor("beta") == first.id


def test_drain_limit_pages_visible_messages_with_control_interleaving(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    before = store.send(sender="alpha", recipient="beta", body="before", kind="composing")
    first = store.send(sender="alpha", recipient="beta", body="one", kind="message")
    between = store.send(sender="alpha", recipient="beta", body="between", kind="composing")
    second = store.send(sender="alpha", recipient="beta", body="two", kind="message")
    trailing = store.send(sender="alpha", recipient="beta", body="after", kind="composing")

    assert _run(["drain", "--for", "beta", "-n", "1"], store_root) == 0
    first_page = capsys.readouterr().out
    # a page also prints the message id, whose random end can spell a short body word (#795): absence is by id
    assert "one" in first_page and first.id in first_page and second.id not in first_page
    assert before.id not in first_page and between.id not in first_page
    assert store.cursor("beta") == first.id

    assert _run(["drain", "--for", "beta", "--limit", "1"], store_root) == 0
    second_page = capsys.readouterr().out
    assert "two" in second_page and second.id in second_page and first.id not in second_page
    assert between.id not in second_page and trailing.id not in second_page
    assert store.cursor("beta") == second.id

    assert _run(["drain", "--for", "beta", "--quiet"], store_root) == 0
    assert capsys.readouterr().out == ""
    assert store.cursor("beta") == trailing.id


def test_drain_limit_counts_control_messages_when_they_are_included(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    control = store.send(
        sender="alpha", recipient="beta", body="drafting", kind="composing"
    )
    store.send(sender="alpha", recipient="beta", body="answer", kind="message")

    assert _run([
        "drain", "--for", "beta", "--include-control", "--limit", "1",
    ], store_root) == 0

    output = capsys.readouterr().out
    assert "drafting" in output and "answer" not in output
    assert store.cursor("beta") == control.id


@pytest.mark.parametrize("limit", ["0", "-1"])
def test_drain_limit_must_be_positive(
    limit: str,
    store_root: Path,
) -> None:
    _run_expect_exit(["drain", "--for", "beta", "--limit", limit], store_root, 2)


def test_recv_limit_peeks_one_message_without_advancing(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    second = store.send(sender="alpha", recipient="beta", body="two", kind="message")

    assert _run(["recv", "--for", "beta", "--limit", "1"], store_root) == 0

    output = capsys.readouterr().out
    assert "one" in output and second.id not in output  # by id: the printed id can spell "two" (#795)
    assert store.cursor("beta") == ""


def test_drain_advances_past_hidden_control_only_unread(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """When the only unread is a hidden composing ping, drain still moves
    the cursor past it (clears stale-control backlog) even though the
    visible output is empty."""
    cmp_msg = store.send(sender="alpha", recipient="beta",
                         body="hold on", kind="composing")
    capsys.readouterr()
    rc = _run(["drain", "--for", "beta"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "no new messages" in out  # composing hidden from view
    assert "hold on" not in out
    assert store.cursor("beta") == cmp_msg.id  # but cursor advanced past it


def test_drain_include_control_shows_composing(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """--include-control surfaces the otherwise-hidden composing body."""
    store.send(sender="alpha", recipient="beta", body="hold on", kind="composing")
    capsys.readouterr()
    rc = _run(["drain", "--for", "beta", "--include-control"], store_root)
    assert rc == 0
    assert "hold on" in capsys.readouterr().out


def test_drain_quiet_suppresses_empty_notice_but_still_acks(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    cmp_msg = store.send(sender="alpha", recipient="beta",
                         body="hold on", kind="composing")
    capsys.readouterr()
    rc = _run(["drain", "--for", "beta", "--quiet"], store_root)
    assert rc == 0
    assert capsys.readouterr().out == ""
    assert store.cursor("beta") == cmp_msg.id


# ----------------------------------------------------------- recv hint

def test_recv_hint_fires_on_plain_peek(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Plain `recv` (no --ack, no --since) that shows messages nudges the
    user toward acknowledging handled messages — and leaves the cursor untouched."""
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta"], store_root)
    assert rc == 0
    captured = capsys.readouterr()
    assert "one" in captured.out.split("\n")
    assert "hint:" in captured.err
    assert "ack --for beta --id <last handled message id>" in captured.err
    assert store.cursor("beta") == ""  # peek did not move the cursor


def test_recv_hint_suppressed_with_ack(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta", "--ack"], store_root)
    assert rc == 0
    assert "hint:" not in capsys.readouterr().err


def test_recv_hint_suppressed_with_since(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Explicit --since is deliberate history inspection; don't nag."""
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta", "--since", ""], store_root)
    assert rc == 0
    assert "hint:" not in capsys.readouterr().err


def test_recv_hint_suppressed_when_quiet(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta", "--quiet"], store_root)
    assert rc == 0
    assert "hint:" not in capsys.readouterr().err


def test_recv_hint_absent_when_nothing_visible(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    capsys.readouterr()
    rc = _run(["recv", "--for", "beta"], store_root)
    assert rc == 0
    assert "hint:" not in capsys.readouterr().err


# ----------------------------------------------------- .waiting markers

def test_wait_writes_and_clears_waiting_marker_on_message(
    store_root: Path,
) -> None:
    """`wait` stamps .waiting while blocking and clears it once a real
    message is delivered."""
    import threading

    s = Store(store_root)
    saw_marker: dict = {}

    def _inject() -> None:
        # POLL for the marker over a bounded window instead of reading once at
        # a fixed offset — arm-time work (foreign-pid scan, soft-cap, optional
        # auto-compact) can delay the marker write on a slow/loaded runner, and
        # a single fixed read raced it (3.12/windows CI flake). Bounded well
        # under the wait's 3s timeout so a genuinely missing marker still fails.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            marker = s.read_waiting("beta")
            if marker is not None:
                saw_marker["mid_wait"] = marker
                break
            time.sleep(0.02)
        s.send(sender="alpha", recipient="beta", body="hi", kind="message")

    t = threading.Thread(target=_inject, daemon=True)
    t.start()
    try:
        rc = _run(["wait", "--for", "beta", "--timeout", "3",
                   "--heartbeat-interval", "0", "--quiet"], store_root)
        assert rc == 0
    finally:
        t.join(timeout=5)
    assert saw_marker.get("mid_wait") is not None
    assert saw_marker["mid_wait"]["agent"] == "beta"
    assert "pid" in saw_marker["mid_wait"]
    assert s.read_waiting("beta") is None  # cleared on exit


def test_wait_clears_waiting_marker_on_timeout(
    store_root: Path,
) -> None:
    s = Store(store_root)
    rc = _run(["wait", "--for", "beta", "--timeout", "0.3", "--grace", "0",
               "--heartbeat-interval", "0", "--quiet"], store_root)
    assert rc == 1
    assert s.read_waiting("beta") is None


def test_wait_clears_marker_on_pre_loop_error(
    store_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: an error AFTER the early marker write but BEFORE the poll
    loop (here the second cursor() read raises) must still clear the .waiting
    marker — the top-level try/finally covers the widened arm window. Without
    it, moving the marker earlier would leak a ghost waiter on a setup error."""
    orig_cursor = Store.cursor
    calls = {"n": 0}

    def flaky_cursor(self: Store, agent: str) -> str:
        calls["n"] += 1
        if calls["n"] >= 2:          # the 2nd read (cursor_at_start) blows up
            raise OSError("boom")
        return orig_cursor(self, agent)

    monkeypatch.setattr(Store, "cursor", flaky_cursor)
    rc = _run(["wait", "--for", "beta", "--timeout", "3",
               "--heartbeat-interval", "0", "--quiet"], store_root)
    assert rc == 2                    # OSError surfaces as a usage/error exit
    assert calls["n"] >= 2            # we really hit the raising read
    monkeypatch.undo()
    assert Store(store_root).read_waiting("beta") is None  # NOT leaked


# ------------------------------------------------- status actionable warnings

def test_status_warns_never_acked_unread(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """An agent that has run (it has a heartbeat) with unread but cursor=(none) is flagged as never-acked."""
    store.write_heartbeat("beta")
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    capsys.readouterr()
    rc = _run(["status"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert f"WARN:       {_OLD}" in out.split("\n")
    assert "never acked" in out
    assert "drain --for beta" in out
    # #726: the advice says what drain does and who should run it, not that it is a repair anyone can run
    assert "reads and consumes the messages for whoever runs it" in out
    assert "only beta itself, or someone who will hand the messages on, should run it" in out
    assert "to consume + advance" not in out


# ----------------------------- #716: no recorded sign of running is not proof that a seat never ran

# Plain `recv` without --ack leaves no heartbeat, waiting or health file, so a seat that peeks looks exactly like a
# seat that never started, and there are other ways to the same state. With no sign at all the warning says what is
# known and gives the causes as examples, and says what `drain` does.
_NO_SIGN = (
    "beta: 1 unread, no saved acknowledgement (no cursor) and no recorded sign that it has run. Possible causes "
    "include: it has not started yet; it reads with `recv` without --ack; its records were moved or removed. "
    "`agenttalk drain --for beta` reads and consumes the messages for whoever runs it, so only beta itself, or "
    "someone who will hand the messages on, should run it."
)
# What the recorded-sign rule says for a seat that has run. The selection rule is the same as ever; since #726 the
# advice says what `drain` does and who should run it, as the line for a seat with no sign does.
_OLD = (
    "beta: 1 unread but cursor=(none) \u2014 never acked. It is likely peeking with `recv`. "
    "`agenttalk drain --for beta` reads and consumes the messages for whoever runs it, so only beta itself, or "
    "someone who will hand the messages on, should run it."
)
# #726: a capacity snapshot is shown in the seat's row but is not counted as a sign that the seat ran.
_CAPACITY_NOTE = (
    " Its capacity snapshot is not counted as a sign that it ran, because anyone can publish one for a seat "
    "(`agenttalk capacity refresh --for beta`)."
)
_DEFINITELY_NOT_STARTED = "has not started yet. Start it to read them"


def _beta_warnings(store: Store, store_root: Path, capsys: pytest.CaptureFixture) -> tuple[list[str], str]:
    """The `status --json` warnings that name beta, and the plain `status` output."""
    capsys.readouterr()
    assert _run(["status", "--json"], store_root) == 0
    warnings = [w for w in json.loads(capsys.readouterr().out)["warnings"] if w.startswith("beta:")]
    assert _run(["status"], store_root) == 0
    return warnings, capsys.readouterr().out


def test_status_a_seat_with_no_recorded_sign_gets_the_wording_that_is_true_both_ways(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture
) -> None:
    """No heartbeat, waiting or health file and nothing sent: it may not have started, or it may be a `recv` peeker."""
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_NO_SIGN]
    assert _NO_SIGN in out and _DEFINITELY_NOT_STARTED not in out
    assert "either" not in out  # no invented either/or: the causes are examples
    assert "reads and consumes the messages for whoever runs it" in out


def test_status_a_real_recv_peeker_is_never_told_it_has_not_started(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture
) -> None:
    """The reviewer's case: beta reads its message with plain `recv` (no --ack), which leaves no sign at all."""
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    assert _run(["recv", "--for", "beta"], store_root) == 0
    assert not store.cursor("beta") and store.read_heartbeat("beta") is None

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_NO_SIGN]
    assert _DEFINITELY_NOT_STARTED not in out and "drain --for beta" in out


def test_status_a_sent_message_that_moved_to_dead_letter_never_makes_a_definite_not_started(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture
) -> None:
    """Beta's own valid message left the live store (alpha dead-lettered it): the history is unknown, not empty."""
    sent = store.send(sender="beta", recipient="alpha", body="hello", kind="message")
    store.dead_letter(
        "alpha",
        {"id": sent.id, "from": "beta", "to": "alpha", "subject": "", "kind": "message", "request_id": None},
        reason="test",
        failure_class="test",
        at="2026-11-09T00:00:00Z",
    )
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    # Beta did start and never called recv, so neither "not started" nor "reads with recv" is the whole story: the
    # line says what is known, and "records were moved or removed" is one of its examples.
    assert warnings == [_NO_SIGN] and "Possible causes include" in warnings[0] and "either" not in warnings[0]
    assert "records were moved or removed" in warnings[0] and _DEFINITELY_NOT_STARTED not in out


@pytest.mark.parametrize("marker", ["heartbeat", "waiting"])
@pytest.mark.parametrize("how", ["empty", "corrupt", "unreadable"])
def test_status_a_heartbeat_or_waiting_file_that_cannot_be_read_is_never_a_definite_not_started(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    marker: str,
    how: str,
) -> None:
    path = store.state_dir / f"beta.{marker}"
    path.write_text("" if how == "empty" else "[1, 2" if how == "corrupt" else "2026-11-09T10:00:00Z", encoding="utf-8")
    if how == "unreadable":
        real = Path.read_text

        def read(self: Path, *args, **kwargs):
            if self == path:
                raise PermissionError(13, "held by another program", str(self))
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert len(warnings) == 1 and "never acked" in warnings[0] and _DEFINITELY_NOT_STARTED not in out


@pytest.mark.parametrize("sign", ["heartbeat", "health-record", "sent-a-message"])
def test_status_a_seat_that_has_run_but_never_acked_keeps_the_old_warning(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, sign: str
) -> None:
    if sign == "heartbeat":
        store.write_heartbeat("beta")
    elif sign == "health-record":
        store.write_health("beta", {"agenttalk_version": "0.104.0"})
    else:
        store.send(sender="beta", recipient="alpha", body="hello", kind="message")
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_OLD] and "not started" not in out


@pytest.mark.parametrize(
    "damage", ["empty-heartbeat", "garbage-heartbeat", "naive-heartbeat", "garbage-waiting", "garbage-health"]
)
def test_status_a_damaged_sign_of_running_still_counts_as_running(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, damage: str
) -> None:
    """A torn or odd file reads as nothing, but it is still a file the seat wrote: never say "not started" on doubt."""
    marker, content = {
        "empty-heartbeat": ("heartbeat", ""),
        "garbage-heartbeat": ("heartbeat", "not a time"),
        "naive-heartbeat": ("heartbeat", "2026-11-09T10:00:00"),
        "garbage-waiting": ("waiting", "{"),
        "garbage-health": ("health.json", "["),
    }[damage]
    path = store.state_dir / f"beta.{marker}"
    path.write_text(content, encoding="utf-8")
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert len(warnings) == 1 and "never acked" in warnings[0] and "not started" not in out


@pytest.mark.parametrize(
    "content",
    ["2026-11-10T01", "zzz", "\x00\x00", " ", "\n", "\t", "\r\n", "\u2003"],
    ids=["truncated", "garbage", "nul", "space", "newline", "tab", "crlf", "unicode-space"],
)
def test_status_a_torn_nonempty_cursor_file_is_a_sign_of_running(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, content: str
) -> None:
    """`Store.cursor()` reads a truncated or blank cursor as "" on purpose, but a nonempty file (whitespace
    included: only a zero-byte file is the sentinel the store writes) is something a seat wrote."""
    (store.state_dir / "beta.cursor").write_bytes(content.encode("utf-8"))
    position, error = store.cursor_unknown("beta")
    assert position in ("", None)
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert (_unsure(warnings, error) if error else warnings == [_OLD]) and "Possible causes" not in out


def _unsure(warnings: list[str], error: str) -> bool:
    """The one warning with the reason; `status` may shorten the project folder in its path."""
    start = "beta: the number of unread messages is not certain. Cannot read this agent's position ("
    return (len(warnings) == 1 and warnings[0].startswith(start)
            and warnings[0].endswith("beta.cursor" + error.split("beta.cursor")[1]) and "drain" not in warnings[0])


def _deny_reading(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    """Reading ``path`` fails as under a Windows sharing lock or a changed permission; its size stays visible."""
    real = Path.read_text

    def read(self: Path, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "held by another program", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)


def test_status_an_unreadable_nonempty_cursor_file_is_a_sign_of_running(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = store.state_dir / "beta.cursor"
    path.write_bytes(b"2026-11-10T01")  # something a seat wrote
    _deny_reading(monkeypatch, path)
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, _out = _beta_warnings(store, store_root, capsys)

    assert _unsure(warnings, store.cursor_unknown("beta")[1])


def test_status_an_unreadable_zero_byte_cursor_file_is_the_stores_own_sentinel_and_no_sign(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#726: `Store.init()` writes a zero-byte cursor file for every new seat. When a brief lock or a changed
    permission stops it being read, its size still says nothing was ever written there: a seat that never started is
    told the careful wording, not that it is "likely peeking"."""
    path = store.state_dir / "beta.cursor"
    assert path.stat().st_size == 0
    _deny_reading(monkeypatch, path)
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_NO_SIGN] and "likely peeking" not in out


def test_status_a_cursor_file_that_can_neither_be_read_nor_measured_stays_a_sign(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With nothing known about the file, the older, more cautious wording is kept."""
    path = store.state_dir / "beta.cursor"
    _deny_reading(monkeypatch, path)
    real = Path.stat

    def stat(self: Path, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "no access", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)

    assert cli._seat_left_a_sign(store, "beta", None) is True


@pytest.mark.parametrize("state", ["empty-sentinel", "missing-file"])
def test_status_an_empty_or_missing_cursor_file_is_no_sign(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, state: str
) -> None:
    """The store writes an empty cursor file for every new seat; that, or no file, is no cursor and no sign."""
    path = store.state_dir / "beta.cursor"
    if state == "missing-file":
        path.unlink()
    else:
        assert path.read_text(encoding="utf-8") == ""
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, _out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_NO_SIGN]


_SNAPSHOT = {
    "source_agent": "beta",
    "observed_at": "2026-11-11T00:00:00Z",
    "source": "unknown",
    "confidence": "unknown",
    "reason": "claude_seat_source_unknown",
    "schema_version": 2,
}


def test_status_a_seat_with_only_a_capacity_snapshot_is_told_why_it_still_counts_as_no_sign(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture
) -> None:
    """#726: `agenttalk capacity refresh --for beta` leaves a snapshot that `status` shows in beta's row, but anyone
    can publish it for a seat, so it is not a sign that beta ran. The line says so instead of contradicting the row."""
    store.write_capacity("beta", dict(_SNAPSHOT))
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_NO_SIGN + _CAPACITY_NOTE]
    assert "capacity=unknown(claude_seat_source_unknown)" in out  # the row still shows the snapshot it names


@pytest.mark.parametrize("reason,shown", [
    ("claude_source_not_configured", "no reading yet"),
    ("claude_seat_source_unknown", "claude_seat_source_unknown"),
    (None, "no signal"),
    (["not", "text"], "['not', 'text']"),
    ("line" + chr(10) + "break", "line" + chr(92) + "u000abreak"),  # a stored line break never starts a line
])
def test_status_shows_a_claude_seat_with_no_reading_yet_in_plain_words(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, reason, shown
) -> None:
    """#824: a new Claude seat has no reading until its first turn, so the plain line says so instead of naming a
    fault; every other reason is shown as it is, and `status --json` keeps the stored reason that programs read."""
    store.write_capacity("beta", dict(_SNAPSHOT, reason=reason))
    capsys.readouterr()

    assert _run(["status", "--json"], store_root) == 0
    beta = next(a for a in json.loads(capsys.readouterr().out)["agents"] if a["name"] == "beta")
    assert _run(["status"], store_root) == 0
    out = capsys.readouterr().out

    assert beta["capacity"]["reason"] == reason
    assert f"capacity=unknown({shown})" in out
    assert reason != "claude_source_not_configured" or "claude_source_not_configured" not in out


def test_status_a_seat_without_a_capacity_snapshot_gets_no_capacity_note(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture
) -> None:
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, _out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_NO_SIGN] and "capacity" not in warnings[0]


def test_status_a_seat_with_a_capacity_snapshot_and_a_real_sign_keeps_the_ran_wording(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture
) -> None:
    store.write_capacity("beta", dict(_SNAPSHOT))
    store.write_heartbeat("beta")
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, _out = _beta_warnings(store, store_root, capsys)

    assert warnings == [_OLD]


@pytest.mark.parametrize("name", ["../ghost", "a/b", ".hidden", "x\n", ""])
def test_status_a_name_that_is_not_a_safe_seat_name_is_not_looked_up_as_a_file(store: Store, name: str) -> None:
    """A name is checked before it becomes part of a file name; one that fails counts as a sign (the older wording)."""
    assert cli._seat_left_a_sign(store, name, None) is True
    assert cli._seat_left_a_sign(store, "beta", None) is False  # a real seat with no files is still no sign


@pytest.mark.parametrize("more_unread", [False, True], ids=["all-read", "new-unread"])
def test_status_a_seat_that_has_acked_gets_neither_warning(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, more_unread: bool
) -> None:
    first = store.send(sender="alpha", recipient="beta", body="one", kind="message")
    store.set_cursor("beta", first.id)
    if more_unread:
        store.send(sender="alpha", recipient="beta", body="two", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert warnings == []
    assert "not started" not in out and "never acked" not in out and "peeking" not in out


def test_status_json_exposes_warnings_and_waiting_keys(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """JSON gains `warnings` (top level) and `waiting`/`waiting_stale`
    (per agent) without dropping any pre-existing agent fields."""
    store.write_heartbeat("beta")
    store.send(sender="alpha", recipient="beta", body="one", kind="message")
    capsys.readouterr()
    rc = _run(["status", "--json"], store_root)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert "warnings" in payload
    assert any("never acked" in w for w in payload["warnings"])
    for a in payload["agents"]:
        # additive only — old consumers still find these
        assert "cursor" in a and "unread" in a and "stale" in a
        assert "waiting" in a and "waiting_stale" in a
        assert a["waiting"] is None  # nobody is waiting in this test


def test_status_does_not_infer_stall_from_generic_waiters(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Generic waiting is not a dependency edge and must stay low-noise."""
    store.send(sender="alpha", recipient="beta", kind="question", body="work?")
    now_epoch = time.time()
    for name in ("alpha", "beta"):
        s_path = store.state_dir / f"{name}.heartbeat"
        from datetime import datetime, timezone
        s_path.write_text(
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            encoding="utf-8",
        )
        store.write_waiting(name, {
            "agent": name, "pid": 1234, "since": "now",
            "cursor_at_start": "", "timeout_seconds": 120.0,
            "deadline_epoch": now_epoch + 120,
        })
    capsys.readouterr()
    rc = _run(["status"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "soft-deadlock" not in out
    assert "coordination stalled" not in out


def test_status_does_not_warn_for_healthy_idle_live_waiters(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Multiple live waiters with empty inboxes are a healthy idle team,
    not a soft-deadlock that needs operator action."""
    now_epoch = time.time()
    for name in ("alpha", "beta"):
        s_path = store.state_dir / f"{name}.heartbeat"
        from datetime import datetime, timezone
        s_path.write_text(
            datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            encoding="utf-8",
        )
        store.write_waiting(name, {
            "agent": name, "pid": 1234, "since": "now",
            "cursor_at_start": "", "timeout_seconds": 120.0,
            "deadline_epoch": now_epoch + 120,
        })
    capsys.readouterr()
    rc = _run(["status"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "soft-deadlock" not in out


def test_status_ignores_stale_waiting_marker_for_deadlock(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """A waiting marker whose deadline has long passed (orphan from a
    crashed shell, no heartbeat) must NOT count toward a soft-deadlock."""
    for name in ("alpha", "beta"):
        store.write_waiting(name, {
            "agent": name, "pid": 1234, "since": "old",
            "cursor_at_start": "", "timeout_seconds": 1.0,
            "deadline_epoch": time.time() - 10_000,
        })
    capsys.readouterr()
    rc = _run(["status"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "soft-deadlock" not in out
    # And the per-agent line marks the marker stale.
    assert "waiting(stale)" in out


# ----------------------------------------------------- request_id correlation

def test_send_review_request_autogenerates_request_id(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """A review-request with no explicit request_id gets one minted +
    printed, so the peer's review-result has something to echo."""
    rc = _run(["send", "--from", "alpha", "--to", "beta",
               "--kind", "review-request", "-m", "please review"], store_root)
    assert rc == 0
    assert "auto request_id" in capsys.readouterr().out
    msgs = store.messages_for("beta")
    assert msgs[-1].meta.get("request_id", "").startswith("rq-")


def test_send_review_request_preserves_explicit_request_id(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    rc = _run(["send", "--from", "alpha", "--to", "beta",
               "--kind", "review-request", "--meta", "request_id=mine-123",
               "-m", "please review"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "auto request_id" not in out
    assert store.messages_for("beta")[-1].meta["request_id"] == "mine-123"


def test_send_review_result_without_request_id_warns_soft(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Missing request_id on a review-result is a soft stderr warning,
    exit still 0 (don't break mixed-version peers)."""
    rc = _run(["send", "--from", "alpha", "--to", "beta",
               "--kind", "review-result", "-m", "looks good"], store_root)
    assert rc == 0
    assert "no request_id" in capsys.readouterr().err


def test_send_rejects_invalid_review_result_status_before_persisting(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    before = len(store.valid_messages())

    rc = _run([
        "send", "--from", "alpha", "--to", "beta",
        "--kind", "review-result", "--meta", "status=approve",
        "-m", "not a valid verdict",
    ], store_root)

    assert rc == 2
    assert "review-result status must be one of" in capsys.readouterr().err
    assert len(store.valid_messages()) == before


def test_reply_review_request_autogenerates_request_id(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """A reply that is itself a fresh review-request (no id to echo from
    the original) mints one too."""
    store.send(sender="alpha", recipient="beta", body="ping", kind="message")
    capsys.readouterr()
    rc = _run(["reply", "--from", "beta", "--kind", "review-request",
               "-m", "now review my counter-work"], store_root)
    assert rc == 0
    assert "auto request_id" in capsys.readouterr().out
    assert store.messages_for("alpha")[-1].meta.get("request_id", "").startswith("rq-")


def test_reply_review_request_does_not_inherit_original_request_id(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Regression (issue #5 / Codex R5 blocker): a reply that is itself a
    review-request opens a NEW correlation thread, so it must MINT a fresh
    request_id rather than echo the request_id of the message it replies
    to — otherwise two distinct request/result pairs alias each other."""
    # alpha sends a review-request that already carries a request_id.
    _run(["send", "--from", "alpha", "--to", "beta",
          "--kind", "review-request", "--meta", "request_id=orig-123",
          "-m", "review my work"], store_root)
    capsys.readouterr()
    # beta hands back a COUNTER review-request via reply.
    rc = _run(["reply", "--from", "beta", "--kind", "review-request",
               "-m", "ok, now review mine"], store_root)
    assert rc == 0
    new_rid = store.messages_for("alpha")[-1].meta.get("request_id", "")
    assert new_rid != "orig-123"      # did NOT inherit the original id
    assert new_rid.startswith("rq-")  # minted a fresh one


def test_reply_review_result_still_echoes_request_id(
    store: Store,
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    """Counterpart to the above: a review-RESULT reply MUST still echo the
    original request_id so the verdict correlates to the open request."""
    _run(["send", "--from", "alpha", "--to", "beta",
          "--kind", "review-request", "--meta", "request_id=orig-456",
          "-m", "review my work"], store_root)
    capsys.readouterr()
    rc = _run(["reply", "--from", "beta", "--kind", "review-result",
               *_approval_meta_args(), "-m", "looks good"], store_root)
    assert rc == 0
    assert store.messages_for("alpha")[-1].meta.get("request_id") == "orig-456"


# ============================ 0.10.0: proposals ============================

def test_propose_mints_pp_id_and_proposal_kind(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    rc = _run(["propose", "--from", "alpha", "--to", "beta",
               "--subject", "use X", "-m", "## Problem\nneed X"], store_root)
    assert rc == 0
    msg = store.messages_for("beta")[-1]
    assert msg.kind == "proposal"
    assert msg.meta.get("request_id", "").startswith("pp-")


def test_propose_print_id_outputs_request_id(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    rc = _run(["propose", "--from", "alpha", "--to", "beta",
               "-m", "do X", "--print-id", "--quiet"], store_root)
    assert rc == 0
    out = capsys.readouterr().out.strip()
    # --quiet suppresses the render + the "(proposal id: ...)" line, so the
    # only stdout is the bare correlation id for capture.
    assert out.startswith("pp-")
    assert store.messages_for("beta")[-1].meta["request_id"] == out


def test_propose_in_reply_to_sets_meta(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    rc = _run(["propose", "--from", "alpha", "--to", "beta",
               "--in-reply-to", "pp-old123", "-m", "counter"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].meta.get("in_reply_to") == "pp-old123"


def test_propose_empty_body_errors(store_root: Path) -> None:
    _run_expect_exit(["propose", "--from", "alpha", "--to", "beta"], store_root, 2)


# ============================ #163: task work orders ========================

def _mark_current(store: Store, agent: str) -> None:
    """Stamp `agent`'s health.json with a current agenttalk_version, so the
    roster-version gate (which fails CLOSED on no-advertisement) does not
    block a happy-path test that isn't about that gate."""
    from agenttalk import __version__
    store.write_health(agent, {"agenttalk_version": __version__})


def test_task_from_sole_lead_mints_tk_id_and_task_kind(
    store: Store, store_root: Path,
) -> None:
    store.set_role("alpha", "lead")
    _mark_current(store, "beta")
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "rename the field"],
              store_root)
    assert rc == 0
    msg = store.messages_for("beta")[-1]
    assert msg.kind == "task"
    assert msg.meta.get("request_id", "").startswith("tk-")


def test_task_from_operator_facing_liaison_succeeds(
    store: Store, store_root: Path,
) -> None:
    # No role=lead at all - the operator_facing liaison alone is enough,
    # mirroring the existing release-kind precedent.
    store.set_operator_facing("alpha")
    _mark_current(store, "beta")
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].kind == "task"


# --------------------------------------- #297: a refused send prints no request id

def test_task_refuses_a_dotted_work_item_before_printing_anything(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297: `release-0.96.0` (a dot is not a lowercase-slug character) used to still
    print `(auto request_id: tk-...)` before the refusal - proof-of-send output for a
    work order that never went out. The refusal must come first, name the refused
    value and suggest a corrected one, and nothing resembling an id may print at all."""
    store.set_role("alpha", "lead")
    _mark_current(store, "beta")
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go",
              "--meta", "work_item=release-0.96.0"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "tk-" not in err and "request_id" not in err
    assert 'work_item "release-0.96.0" is not allowed' in err
    assert '"release-0-96-0"' in err  # the corrected example
    assert store.messages_for("beta") == []


def test_task_refuses_an_unknown_stage_before_printing_anything(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297, the stage half of the same bug: `--meta stage=review` (not one of the six
    valid stages) must refuse before any output, the same as a dotted work_item."""
    store.set_role("alpha", "lead")
    _mark_current(store, "beta")
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go",
              "--meta", "stage=review"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "tk-" not in err and "request_id" not in err
    assert 'stage "review" is not allowed' in err
    assert "design, build, read, fix, delta, sweep" in err
    assert store.messages_for("beta") == []


def test_task_valid_send_prints_its_id_only_after_the_message_is_written(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#297: the id must appear only once the message file actually exists - not
    merely once the work-tag fields pass format validation. Proven by making the
    real write fail for an UNRELATED reason (a store-level refusal format
    validation cannot see) after format validation has already passed clean, and
    confirming the id still never prints."""
    store.set_role("alpha", "lead")
    _mark_current(store, "beta")
    real_send = Store.send

    def failing_send(self, **kwargs):
        raise ValueError("store refuses this write for a reason format validation never sees")

    monkeypatch.setattr(Store, "send", failing_send)
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    assert rc == 2
    out = capsys.readouterr().out
    assert out == "" and "tk-" not in out

    monkeypatch.setattr(Store, "send", real_send)
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    msg = store.messages_for("beta")[-1]
    assert f"(auto request_id: {msg.meta['request_id']})" in out


def _publish_before_id_argv(store: Store, name: str) -> list[str]:
    """One send-type command's argv, mirroring codex-agenttalk-developer-5's own
    reproduction (326_r1_probes.py's ``command()``) - the exact shape that
    found the original bugs this matrix now guards against."""
    if name == "task":
        return ["task", "--from", "alpha", "--to", "beta", "-m", "work"]
    if name == "propose":
        return ["propose", "--from", "alpha", "--to", "beta", "-m", "plan"]
    if name == "escalate":
        return ["escalate", "--from", "beta", "--to", "alpha", "-m", "decision"]
    if name == "relay":
        return ["relay", "operator-command", "--from", "alpha", "--to", "beta",
                "--kind", "question", "-m", "question"]
    if name == "reply":
        anchor = store.send(sender="alpha", recipient="beta", kind="proposal",
                            body="plan", meta={"request_id": "pp-original"})
        return ["reply", "--from", "beta", "--to-id", anchor.id,
                "--kind", "proposal", "-m", "counter-plan"]
    return ["send", "--from", "alpha", "--to", "beta", "--kind", name, "-m", "hello"]


def _format_refusal_argv(name: str, argv: list[str]) -> list[str]:
    """A format-only refusal trigger for ``name`` - ``relay operator-command``
    does not validate work_item/stage (it carries no opener meta), so its own
    "a caller cannot forge the correlation id" check stands in for the same
    "refused before anything is minted or written" shape every other command
    gets from a bad work_item."""
    if name == "relay":
        return argv + ["--meta", "request_id=forged-id"]
    return argv + ["--meta", "work_item=bad.slug"]


_PUBLISH_BEFORE_ID_CASES = [
    "question", "review-request", "wake", "propose", "task", "reply", "escalate", "relay",
]

# The two commands (escalate, relay operator-command) that always print a
# machine-readable `request_id=<id>` correlation line regardless of --quiet -
# every other case here prints its id only in a bracketed, non-quiet-only
# advisory line (`_print_autogen_request_id`'s own format).
_ALWAYS_PRINTS_CORRELATION_LINE = {"escalate", "relay"}


def _success_output_signature(name: str, stored_id: str) -> str:
    """The exact substring a successful, non-quiet run of ``name`` must print,
    naming the REAL id of the message this call actually wrote - not merely a
    non-empty exit status (#333 fix round 1, connector tk-29bc1945f252,
    codex-agenttalk-reviewer-1's P3: the old success assertion checked only
    rc==0 and a stored-message count, so disabling every cli.print call still
    passed all 24 matrix cases)."""
    if name in _ALWAYS_PRINTS_CORRELATION_LINE:
        return f"request_id={stored_id}"
    label = {"wake": "wake id", "propose": "proposal id", "reply": "proposal id"}.get(
        name, "auto request_id")
    return f"({label}: {stored_id})"


@pytest.mark.parametrize("name", _PUBLISH_BEFORE_ID_CASES)
@pytest.mark.parametrize("failure", [None, "format", "write"])
def test_every_send_type_command_prints_no_id_before_a_durable_write(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch, name: str, failure: str | None,
) -> None:
    """#326 recast (work item send-output-after-durable-write): across every
    send-type command the reviewer's own audit covers, nothing that names an
    id, a route, a delivery or a compatibility override may print unless this
    send has actually written at least one durable copy - exercised here as a
    clean send, a pure format refusal, and an injected write failure a format
    check cannot see. A clean send must still print the REAL id of the
    message it actually wrote, once the write succeeds, in both plain and
    --quiet mode (with separate expectations: a command that always prints a
    machine-readable correlation line still does so under --quiet; the rest
    suppress their bracketed advisory id line under --quiet) - this is not a
    "never print" rule, only a "never print early, and never print someone
    else's id" one."""
    from agenttalk import __version__
    store.set_role("beta", "lead")
    store.set_operator_facing("alpha")
    store.write_health("beta", {"agenttalk_version": __version__})
    store.write_health("alpha", {"agenttalk_version": __version__})
    argv = _publish_before_id_argv(store, name)  # may itself write a setup message (reply's anchor)
    if failure == "format":
        argv = _format_refusal_argv(name, argv)
    before = len(store.valid_messages())
    if failure == "write":
        def failing_send(self, **kwargs):
            raise OSError("synthetic disk failure")
        monkeypatch.setattr(Store, "send", failing_send)
        monkeypatch.setattr(Store, "send_operation", failing_send)
    capsys.readouterr()
    rc = cli.main(["--root", str(store_root), *argv])
    out, err = capsys.readouterr()
    if failure:
        assert rc != 0, (out, err)
        assert len(store.valid_messages()) == before
        for forbidden in ("request_id=", "auto request_id", "proposal id", "wake id"):
            assert forbidden not in out, (forbidden, out)
        return
    assert rc == 0, err
    assert len(store.valid_messages()) == before + 1
    stored = store.valid_messages()[-1]
    stored_id = stored.meta.get("request_id", stored.id)
    assert _success_output_signature(name, stored_id) in out, (stored_id, out)

    # --quiet, against a FRESH send (a second anchor for "reply", so the
    # counter-proposal targets its own thread rather than re-answering one
    # already closed): the always-correlating commands keep their line; the
    # rest suppress their bracketed advisory id line entirely.
    quiet_argv = _publish_before_id_argv(store, name) + ["--quiet"]
    capsys.readouterr()
    rc_quiet = cli.main(["--root", str(store_root), *quiet_argv])
    out_quiet, err_quiet = capsys.readouterr()
    assert rc_quiet == 0, err_quiet
    stored_quiet = store.valid_messages()[-1]
    quiet_id = stored_quiet.meta.get("request_id", stored_quiet.id)
    if name in _ALWAYS_PRINTS_CORRELATION_LINE:
        assert f"request_id={quiet_id}" in out_quiet, (quiet_id, out_quiet)
    else:
        assert quiet_id not in out_quiet, (quiet_id, out_quiet)


def test_send_refuses_a_dotted_work_item_before_printing_anything(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297: the bug was not unique to `task` - every send-type command that mints a
    request id shares `_maybe_autogen_request_id`/`_refuse_bad_work_tags`."""
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "review-request",
              "-m", "please review", "--meta", "work_item=release-0.96.0"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "rq-" not in err
    assert 'work_item "release-0.96.0" is not allowed' in err
    assert store.messages_for("beta") == []


def test_reply_counter_proposal_refuses_a_dotted_work_item_before_printing_anything(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297: `reply` auto-mints a request id too, for a reply that opens a fresh
    thread of its own (a counter-proposal here) - same guard, same test shape."""
    msg = store.send(sender="alpha", recipient="beta", kind="proposal",
                     body="a plan", meta={"request_id": "pp-original"})
    rc = _run(["reply", "--from", "beta", "--to-id", msg.id, "--kind", "proposal",
              "-m", "a counter-plan", "--meta", "work_item=release-0.96.0"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "pp-" not in err
    assert 'work_item "release-0.96.0" is not allowed' in err
    assert store.messages_for("alpha") == []


# ------------------------------------------- #297 fix round 1 (tk-e9de811082dd)

@pytest.mark.parametrize("field", ["work_item", "stage"])
def test_a_rejected_value_cannot_forge_a_standalone_acknowledgement_line(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, field,
) -> None:
    """codex-agenttalk-developer-5's cold read (tk-d6135c2a4ccd, connector 4178202847):
    work_tags.value interpolated the rejected value unescaped - a work_item or stage
    containing an embedded newline, then text shaped exactly like
    "(auto request_id: tk-forged)", then more text, printed that forged line as its
    OWN standalone line on stderr. Escaping (json.dumps) keeps the whole diagnostic
    on one line regardless of what the rejected value contains."""
    forged = field + "=bad\n(auto request_id: tk-forged)\nx"
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "question",
              "-m", "hello", "--meta", forged], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "\n(auto request_id: tk-forged)" not in err, repr(err)
    assert store.messages_for("beta") == []


def test_task_force_notice_does_not_announce_a_refused_send(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """codex-agenttalk-developer-5's cold read (connector 4178202853): with an
    old-version recipient, --force and a bad stage together, stderr used to print
    "--force - sending anyway" BEFORE the metadata refusal that followed - the
    advisory announced a send that then never happened. Metadata is now validated
    first, and the advisory itself is held until the write actually succeeds, so
    this cannot print even if some OTHER, later check also ends up refusing."""
    store.set_role("alpha", "lead")
    store.write_health("beta", {"agenttalk_version": "0.1.0"})  # predates task-kind support
    rc = _run(["task", "--from", "alpha", "--to", "beta", "--force",
              "-m", "go", "--meta", "stage=review"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "sending anyway" not in err, repr(err)
    assert store.messages_for("beta") == []


def test_broadcast_refuses_a_dotted_work_item_before_any_copy_is_written(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297 P3: format-validate before batch creation, same as every other
    send-type command - a bad work_item must refuse before any per-recipient
    copy is attempted, not partway through a fan-out."""
    rc = _run(["broadcast", "--from", "alpha", "--all", "--kind", "question",
              "-m", "question", "--json", "--meta", "work_item=bad.slug"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert 'work_item "bad.slug" is not allowed' in err
    assert store.messages_for("beta") == []


def test_owed_decision_warning_never_claims_a_store_refused_send(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297 fix round 2 (tk-ae24ae339328, codex-agenttalk-developer-5's delta read,
    connector 4178355290): _warn_owed_decision_to_peer printed its "this message was
    still sent" text BEFORE Store.send ran - a send refused entirely INSIDE the store
    (here, a format-valid but non-existent supersedes target) still claimed success.
    Older code the first #297 fix round left uncovered, not a new regression - it
    defeated the PR's own core promise just the same."""
    store.send(sender="beta", recipient="alpha", kind="proposal", body="plan",
              meta={"request_id": "pp-pending"})
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "review-request",
              "-m", "review", "--meta", "supersedes=missing-request"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "this message was still sent" not in err, repr(err)
    assert store.messages_for("beta") == []


def test_owed_decision_warning_never_claims_a_write_failed_send(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#297 fix round 2: same guarantee, for a write that fails for a reason no
    pre-send check could ever see."""
    store.send(sender="beta", recipient="alpha", kind="proposal", body="plan",
              meta={"request_id": "pp-pending"})

    def failing_send(self, **kwargs):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(Store, "send", failing_send)
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "question",
              "-m", "hello"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "this message was still sent" not in err, repr(err)


def test_broadcast_force_notice_does_not_announce_a_refused_task_dispatch(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297 fix round 2 (connector 4178355282): broadcast's version-floor --force
    notice ("task kind unsupported by ...") printed before the metadata format check
    that follows it - with an old-version recipient, --force and a bad stage
    together, stderr announced the forced send, then refused it. Metadata is now
    validated first."""
    store.set_role("alpha", "lead")
    store.write_health("beta", {"agenttalk_version": "0.1.0"})  # predates task-kind support
    rc = _run(["broadcast", "--from", "alpha", "--all", "--kind", "task", "--force",
              "-m", "work", "--meta", "stage=review"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "--force;" not in err, repr(err)
    assert store.messages_for("beta") == []


def test_escalate_fallback_notice_does_not_announce_a_refused_escalation(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#297 fix round 2 (connector 4178355285): escalate's no-liaison fallback
    ("routing to the lead ...") printed before the metadata format check that
    follows it - with no liaison configured, a usable lead and a bad stage, stderr
    announced the fallback route, then refused. Metadata is now validated first."""
    store.set_role("beta", "lead")
    store.set_operator_facing(None)
    rc = _run(["escalate", "--from", "alpha", "-m", "decision",
              "--meta", "stage=review"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "routing to the lead" not in err, repr(err)
    assert store.messages_for("beta") == []


def test_escalate_fallback_notice_does_not_announce_an_origin_pair_refusal(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """#326 finding 3 (P3, connector 4178550609, work item
    send-output-after-durable-write): round 2 moved metadata validation ahead of
    the fallback-routing notice, but a SEPARATE later check - --origin-request
    without --origin-id - still followed the notice, so a refusal on THAT check
    still printed 'routing to the lead ...' first. The notice is now deferred
    (not reordered) until a message actually exists, so no later check in the
    function can ever let it precede a refusal."""
    store.set_role("beta", "lead")
    store.set_operator_facing(None)
    rc = _run(["escalate", "--from", "alpha", "-m", "decision",
              "--origin-request", "tk-original"], store_root)
    assert rc == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "routing to the lead" not in err, repr(err)
    assert "origin-request" in err
    assert store.messages_for("beta") == []


def test_task_from_non_lead_non_liaison_refuses(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    # beta is neither the lead nor the liaison.
    _run_expect_exit(["task", "--from", "beta", "--to", "alpha", "-m", "go"], store_root, 2)
    assert "is not the roster's lead" in capsys.readouterr().err


def test_task_no_lead_and_no_liaison_refuses_with_clear_message(
    store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    # Fresh roster: no role=lead, no operator_facing - reviewer-3's
    # non-blocking note: must be a clear message, not a bare exit 2.
    _run_expect_exit(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root, 2)
    err = capsys.readouterr().err
    assert "no agent can send a task" in err
    assert "set-role" in err and "set-operator-facing" in err


def test_send_kind_task_rejected_even_from_lead(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    _run_expect_exit(
        ["send", "--from", "alpha", "--to", "beta", "--kind", "task", "-m", "go"],
        store_root, 2)
    assert "agenttalk task" in capsys.readouterr().err


def test_reply_kind_task_rejected(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    _run(["send", "--from", "beta", "--to", "alpha", "-m", "hi"], store_root)
    _run_expect_exit(
        ["reply", "--from", "alpha", "--kind", "task", "-m", "go"], store_root, 2)
    assert "agenttalk task" in capsys.readouterr().err


def test_task_response_is_not_gated_and_closes_thread(
    store: Store, store_root: Path,
) -> None:
    # Unlike `task` itself, `task-response` goes through generic send/reply
    # like review-result/proposal-response already do - any recipient can
    # accept/decline/finish a task addressed to them.
    store.set_role("alpha", "lead")
    _mark_current(store, "beta")
    _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    rid = store.messages_for("beta")[-1].meta["request_id"]
    rc = _run(["reply", "--from", "beta", "--kind", "task-response",
               "--meta", "status=declined", "--meta", "reason=out of scope",
               "-m", "not doing this"], store_root)
    assert rc == 0
    resp = store.messages_for("alpha")[-1]
    assert resp.kind == "task-response"
    assert resp.meta["status"] == "declined"
    assert resp.meta["request_id"] == rid


def test_task_refuses_when_recipient_advertises_old_version(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    store.write_health("beta", {"agenttalk_version": "0.80.0"})
    _run_expect_exit(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root, 2)
    err = capsys.readouterr().err
    assert "beta (0.80.0)" in err
    assert "--force" in err


def test_task_refuses_when_recipient_advertises_no_version_at_all(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    store.write_health("beta", {"state": "idle_waiting"})  # no agenttalk_version key
    _run_expect_exit(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root, 2)
    assert "beta (unknown)" in capsys.readouterr().err


def test_task_to_a_seat_that_never_started_says_so_not_old_build(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    # #508 item 3: no heartbeat and no health record at all means the seat
    # has never started, not that its build is old.
    store.set_role("alpha", "lead")
    _run_expect_exit(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root, 2)
    err = capsys.readouterr().err
    assert "beta has not started yet" in err
    assert "predates" not in err
    assert "--force" in err
    assert store.messages_for("beta") == []


def test_task_force_to_a_seat_that_never_started_says_when_it_arrives(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    rc = _run(["task", "--from", "alpha", "--to", "beta", "--force", "-m", "go"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].kind == "task"
    err = capsys.readouterr().err
    assert "beta has not started yet" in err
    assert "when it starts" in err
    assert "predates" not in err


def test_task_to_a_seat_with_only_a_heartbeat_still_reports_unknown_build(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    store.write_heartbeat("beta")
    _run_expect_exit(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root, 2)
    err = capsys.readouterr().err
    assert "beta has a heartbeat but no health record" in err and "Two ways on:" in err
    assert "not started" not in err


def test_task_force_sends_anyway_past_the_version_gate(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.set_role("alpha", "lead")
    store.write_health("beta", {"agenttalk_version": "0.80.0"})
    rc = _run(["task", "--from", "alpha", "--to", "beta", "--force", "-m", "go"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].kind == "task"
    # reviewer-3 (PR #165): --force must still print exactly who will not
    # see the message, matching its own docstring/help/CHANGELOG claim -
    # not silently skip the computation just because it isn't blocking.
    err = capsys.readouterr().err
    assert "--force" in err
    assert "beta (0.80.0)" in err


def test_task_ignores_senders_own_stale_health_for_the_version_gate(
    store: Store, store_root: Path,
) -> None:
    # The sender is obviously current (it is running this exact check) - its
    # own possibly-absent/stale health.json must never self-block a task.
    store.set_role("alpha", "lead")
    # The peer advertises the CURRENT package version: it is far above the
    # 0.88.0 task-kind floor, so the gate accepts it. (Under the old
    # "no peer older than me" rule this pinned literal went red on every
    # release bump - it did on 0.89.0; the fixed floor made that class of
    # test breakage impossible.)
    from agenttalk import __version__
    store.write_health("beta", {"agenttalk_version": __version__})
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    assert rc == 0
    # The `exclude` skip is pinned at the function level too: the sender
    # never counts as behind, even if it were listed as a recipient and
    # never advertised a version itself.
    assert cli._recipients_behind_kind(store, ["alpha", "beta"],
                                       kind="task",
                                       exclude="alpha") == []


def test_task_accepts_recipient_exactly_at_the_floor(
    store: Store, store_root: Path,
) -> None:
    # The `task` kind was first understood in v0.88.0: a recipient
    # advertising EXACTLY the floor can parse it, whatever the sender runs.
    store.set_role("alpha", "lead")
    store.write_health("beta", {"agenttalk_version": "0.88.0"})
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].kind == "task"


def test_task_refuses_recipient_below_the_floor_and_names_its_version(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    # A recipient on 0.87.3 (just below the 0.88.0 floor) would silently
    # drop a `task` — the refusal must name it WITH its advertised version.
    store.set_role("alpha", "lead")
    store.write_health("beta", {"agenttalk_version": "0.87.3"})
    _run_expect_exit(["task", "--from", "alpha", "--to", "beta", "-m", "go"],
                     store_root, 2)
    err = capsys.readouterr().err
    assert "beta (0.87.3)" in err
    assert "--force" in err
    assert store.messages_for("beta") == []


def test_task_ignores_non_recipient_roster_members_below_the_floor(
    store: Store, store_root: Path,
) -> None:
    # #201: a `task` goes to exactly ONE recipient, so a stale seat that
    # does not receive it must not block the dispatch (the old gate scanned
    # the WHOLE roster against the sender's own version).
    store.set_role("alpha", "lead")
    store.add_agent("gamma")  # a REAL roster member, so a whole-roster scan sees it
    store.write_health("beta", {"agenttalk_version": "0.90.0"})
    store.write_health("gamma", {"agenttalk_version": "0.80.0"})
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].kind == "task"
    assert store.messages_for("gamma") == []


def test_task_version_bump_alone_changes_nothing(
    store: Store, store_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The gate is a FIXED per-kind floor (task: 0.88.0), not the sender's
    # running version: with the sender's version patched to 9.99.0, a
    # recipient on 0.94.0 (>= 0.88.0) is still accepted. The old
    # "no peer older than me" rule would have refused here on every release.
    store.set_role("alpha", "lead")
    store.write_health("beta", {"agenttalk_version": "0.94.0"})
    monkeypatch.setattr(cli, "__version__", "9.99.0")
    rc = _run(["task", "--from", "alpha", "--to", "beta", "-m", "go"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].kind == "task"


def test_broadcast_task_kind_gates_on_resolved_audience_not_roster(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    # #201 for fan-out: `broadcast --kind task` must gate on the RESOLVED
    # audience only. A below-floor seat OUTSIDE the audience must not
    # block; one INSIDE it must.
    root = _role_root(tmp_path)  # lead, rev-a, rev-b, impl-c
    assert _run(["roster", "set-role", "lead", "lead"], root) == 0  # sole lead
    s = Store(root)
    # Audience seats advertise a current version (>= the 0.88.0 floor);
    # impl-c is below the floor but OUTSIDE the audience.
    s.write_health("rev-a", {"agenttalk_version": "0.94.0"})
    s.write_health("rev-b", {"agenttalk_version": "0.94.0"})
    s.write_health("impl-c", {"agenttalk_version": "0.80.0"})

    # impl-c is below the floor but OUTSIDE the audience: no block.
    rc = _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
               "--kind", "task", "-m", "fresh eyes", "--quiet"], root)
    assert rc == 0
    copies = [m for m in _msgs_on_disk(root) if m["kind"] == "task"]
    assert sorted(m["to"] for m in copies) == ["rev-a", "rev-b"]
    capsys.readouterr()

    # Now a below-floor seat INSIDE the audience: the fan-out is refused.
    Store(root).write_health("rev-b", {"agenttalk_version": "0.87.0"})
    _run_expect_exit(["broadcast", "--from", "lead", "--to-role", "reviewer",
                      "--kind", "task", "-m", "fresh eyes", "--quiet"],
                     root, 2)
    assert "rev-b (0.87.0)" in capsys.readouterr().err


def test_send_question_autogen_q_request_id(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    rc = _run(["send", "--from", "alpha", "--to", "beta",
               "--kind", "question", "-m", "what now?"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].meta.get("request_id", "").startswith("q-")


def test_reply_proposal_response_echoes_request_id(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    _run(["propose", "--from", "alpha", "--to", "beta",
          "--meta", "request_id=pp-abc", "-m", "do X"], store_root)
    capsys.readouterr()
    rc = _run(["reply", "--from", "beta", "--kind", "proposal-response",
               "--meta", "status=accepted", "-m", "agreed"], store_root)
    assert rc == 0
    resp = store.messages_for("alpha")[-1]
    assert resp.kind == "proposal-response"
    assert resp.meta.get("request_id") == "pp-abc"
    assert resp.meta.get("status") == "accepted"


def test_reply_rejects_invalid_proposal_response_status_before_persisting(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    store.send(
        sender="alpha", recipient="beta", kind="proposal", body="do X",
        meta={"request_id": "pp-invalid-status"},
    )
    before = len(store.valid_messages())
    capsys.readouterr()

    rc = _run([
        "reply", "--from", "beta", "--kind", "proposal-response",
        "--meta", "status=accept", "-m", "not a valid response",
    ], store_root)

    assert rc == 2
    assert "proposal-response status must be one of" in capsys.readouterr().err
    assert len(store.valid_messages()) == before


def test_reply_counter_proposal_opens_fresh_thread(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """A reply whose own kind is `proposal` (a counter) must NOT inherit the
    anchored proposal's request_id — it opens a new thread."""
    _run(["propose", "--from", "alpha", "--to", "beta",
          "--meta", "request_id=pp-abc", "-m", "do X"], store_root)
    capsys.readouterr()
    rc = _run(["reply", "--from", "beta", "--kind", "proposal",
               "-m", "do Y instead"], store_root)
    assert rc == 0
    new_rid = store.messages_for("alpha")[-1].meta.get("request_id", "")
    assert new_rid != "pp-abc"
    assert new_rid.startswith("pp-")


def test_proposal_response_missing_request_id_warns(
    store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    rc = _run(["send", "--from", "beta", "--to", "alpha",
               "--kind", "proposal-response", "--meta", "status=accepted",
               "-m", "ok"], store_root)
    assert rc == 0
    err = capsys.readouterr().err
    assert "proposal-response has no request_id" in err


# ====================== 0.10.0: anchored reply ============================

def test_reply_to_id_anchors_specific_message(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    # Two threads open toward alpha, each from a different peer-side msg.
    _run(["send", "--from", "beta", "--to", "alpha", "--kind", "review-request",
          "--meta", "request_id=first", "-m", "thread one"], store_root)
    first_id = store.messages_for("alpha")[0].id
    _run(["send", "--from", "beta", "--to", "alpha", "--kind", "question",
          "--meta", "request_id=second", "-m", "thread two"], store_root)
    capsys.readouterr()
    # Anchor explicitly to the FIRST (older) message, not the most recent.
    rc = _run(["reply", "--from", "alpha", "--to-id", first_id,
               "--kind", "review-result", *_approval_meta_args(),
               "-m", "verdict for thread one"], store_root)
    assert rc == 0
    reply = store.messages_for("beta")[-1]
    assert reply.meta.get("request_id") == "first"  # echoed the anchor's id
    assert reply.recipient == "beta"


def test_reply_to_id_not_found_errors(store_root: Path) -> None:
    _run_expect_exit(
        ["reply", "--from", "alpha", "--to-id", "nope-404", "-m", "x"],
        store_root, 2,
    )


def test_reply_to_id_and_to_request_are_mutually_exclusive(store_root: Path) -> None:
    # Supplying both anchors must be a usage error, not a silent pick.
    _run_expect_exit(
        ["reply", "--from", "alpha", "--to-id", "x", "--to-request", "y", "-m", "z"],
        store_root, 2,
    )


def test_propose_no_longer_accepts_allow_empty(store_root: Path) -> None:
    # --allow-empty was removed from propose (a proposal must have a body).
    _run_expect_exit(
        ["propose", "--from", "alpha", "--to", "beta", "--allow-empty"],
        store_root, 2,
    )


def test_reply_to_request_anchors_by_request_id(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "beta", "--to", "alpha", "--kind", "review-request",
          "--meta", "request_id=first", "-m", "thread one"], store_root)
    _run(["send", "--from", "beta", "--to", "alpha", "--kind", "question",
          "--meta", "request_id=second", "-m", "thread two"], store_root)
    capsys.readouterr()
    rc = _run(["reply", "--from", "alpha", "--to-request", "first",
               "--kind", "review-result", *_approval_meta_args(),
               "-m", "verdict"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].meta.get("request_id") == "first"


# ============================ 0.10.0: threads =============================

def test_threads_json_open_outbound(
    store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    _run(["propose", "--from", "alpha", "--to", "beta",
          "--meta", "request_id=pp-1", "-m", "do X", "--quiet"], store_root)
    capsys.readouterr()
    rc = _run(["threads", "--for", "alpha", "--json"], store_root)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["agent"] == "alpha"
    assert payload["counts"]["open-outbound"] == 1
    assert payload["threads"][0]["request_id"] == "pp-1"
    assert payload["threads"][0]["state"] == "open-outbound"


def test_threads_default_hides_closed_all_shows(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    _run(["propose", "--from", "alpha", "--to", "beta",
          "--meta", "request_id=pp-1", "-m", "do X", "--quiet"], store_root)
    _run(["reply", "--from", "beta", "--kind", "proposal-response",
          "--meta", "status=accepted", "-m", "ok"], store_root)
    # alpha consumes the verdict so the thread is closed for them.
    _run(["drain", "--for", "alpha", "--quiet"], store_root)
    capsys.readouterr()
    # default: no actionable rows
    _run(["threads", "--for", "alpha", "--json"], store_root)
    default = json.loads(capsys.readouterr().out)
    assert default["threads"] == []
    assert default["counts"]["closed"] == 1
    # --all: the closed thread shows
    _run(["threads", "--for", "alpha", "--all", "--json"], store_root)
    allrows = json.loads(capsys.readouterr().out)
    assert len(allrows["threads"]) == 1
    assert allrows["threads"][0]["state"] == "closed"


def test_status_warns_about_unconsumed_reply(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    _run(["propose", "--from", "alpha", "--to", "beta",
          "--meta", "request_id=pp-1", "-m", "do X", "--quiet"], store_root)
    _run(["reply", "--from", "beta", "--kind", "proposal-response",
          "--meta", "status=accepted", "-m", "ok"], store_root)
    capsys.readouterr()
    _run(["status", "--json"], store_root)
    payload = json.loads(capsys.readouterr().out)
    warnings = " ".join(payload["warnings"])
    # alpha has an unconsumed proposal-response sitting in the inbox.
    assert "unconsumed response" in warnings
    assert "pp-1" in warnings


# ======================== #184: single-scan status regression fix =========

def test_status_json_matches_expected_values_across_cursor_and_validity_edge_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    """Acceptance evidence for #184's fix: `_gather_status` now derives
    message_count/invalid_messages/per-agent unread/thread warnings from
    ONE shared `_validated_message_snapshot` call instead of each
    independently re-scanning the message store. This asserts the exact
    payload values for a fixture store that exercises every dimension the
    refactor touches: a fresh cursor, a stale (non-head) cursor, no cursor
    at all, a correlated thread with an unconsumed reply, and one invalid
    (malformed JSON) message file. Any future change to the shared-scan
    plumbing that alters these values breaks this test.
    """
    root = _team_root(tmp_path, agents="alpha,beta,gamma")
    s = Store(root)

    # A correlated thread: alpha proposes, beta replies - alpha has an
    # unconsumed response sitting unread (same proven pattern as
    # test_status_warns_about_unconsumed_reply above).
    _run(["propose", "--from", "alpha", "--to", "beta",
          "--meta", "request_id=pp-1", "-m", "do X", "--quiet"], root)
    _run(["reply", "--from", "beta", "--kind", "proposal-response",
          "--meta", "status=accepted", "-m", "ok"], root)
    # A message to gamma with no cursor set at all - fully unread.
    _run(["send", "--from", "alpha", "--to", "gamma", "-m", "task for gamma",
          "--quiet"], root)
    # Two messages to beta, in order; beta's cursor advances past only the
    # FIRST, so beta's unread must be exactly the messages after it (the
    # proposal-response beta itself sent doesn't address beta, so this is
    # independent of the thread above).
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "beta msg 1",
          "--quiet"], root)
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "beta msg 2",
          "--quiet"], root)
    # beta's inbox now has 3 messages: alpha's original propose (pp-1),
    # "beta msg 1", "beta msg 2". Advance the cursor to "beta msg 1" - a
    # stale-but-not-empty cursor that marks the propose AND msg 1 read,
    # leaving only "beta msg 2" unread.
    beta_msg_1 = next(
        m for m in s.all_messages() if m.recipient == "beta" and m.body == "beta msg 1"
    )
    s.set_cursor("beta", beta_msg_1.id)

    valid_before = len(s.all_messages())

    # One malformed (unparseable) message file, injected directly - never
    # produced by send(), but a real corrupt-file scenario the invalid-
    # messages report must still surface.
    (root / ".agenttalk" / "messages" / "20260101-000000-000000-ZZZZ.json").write_text(
        "{not valid json", encoding="utf-8",
    )

    capsys.readouterr()
    rc = _run(["status", "--json"], root)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)

    # message_count: parse+schema-valid files only - the malformed one is
    # excluded (same definition as before the fix: all_messages()'s count).
    assert payload["message_count"] == valid_before

    # invalid_messages: exactly the one malformed file, with its RAW
    # (not stable-coded) reason text preserved - list_invalid_messages()'s
    # existing, documented contract.
    assert len(payload["invalid_messages"]) == 1
    entry = payload["invalid_messages"][0]
    assert entry["id"] == "20260101-000000-000000-ZZZZ"
    assert "invalid JSON" in entry["reason"]

    agents = {a["name"]: a for a in payload["agents"]}
    assert agents["alpha"]["unread"] == 1  # beta's proposal-response
    assert agents["beta"]["unread"] == 1  # only "beta msg 2" (cursor skips msg 1)
    assert agents["gamma"]["unread"] == 1  # "task for gamma", no cursor at all

    warnings = " ".join(payload["warnings"])
    assert "unconsumed response" in warnings
    assert "pp-1" in warnings


def test_status_scans_the_message_store_exactly_once(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#184 acceptance evidence: a wall-clock perf assertion on a fixture
    store would flake (#160) since fixture stores are tiny regardless of
    the bug. Assert the SCAN COUNT instead: exactly one
    `Store._validated_message_snapshot` call per `status` invocation, via
    a counting spy - this is what a fixture-sized store CAN prove, and it
    is the actual mechanism of the fix (multiple roster agents no longer
    trigger multiple re-scans).
    """
    root = _team_root(tmp_path, agents="alpha,beta,gamma,delta,epsilon")
    _run(["send", "--from", "alpha", "--to", "beta", "-m", "hi", "--quiet"], root)

    calls = {"n": 0}
    real = Store._validated_message_snapshot

    def counting_spy(self, *args, **kwargs):
        calls["n"] += 1
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_validated_message_snapshot", counting_spy)
    capsys.readouterr()
    rc = _run(["status", "--json"], root)
    assert rc == 0
    json.loads(capsys.readouterr().out)  # still well-formed
    assert calls["n"] == 1, (
        f"expected exactly one full-store scan per status call regardless of "
        f"the 5-agent roster, got {calls['n']}"
    )


# ======================== 0.13.0: ergonomics (#6/#7/#8) ====================

def test_reply_dry_run_resolves_without_sending(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "beta", "--to", "alpha", "--kind", "review-request",
          "--meta", "request_id=r1", "-m", "review"], store_root)
    before = len(list((store_root / ".agenttalk" / "messages").glob("*.json")))
    capsys.readouterr()
    # No body on purpose: --dry-run must NOT require one (it sends nothing).
    rc = _run(["reply", "--from", "alpha", "--dry-run", "--kind", "review-result",
               "--meta", "status=approved"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "dry-run" in out and "r1" in out and "-> beta" in out
    after = len(list((store_root / ".agenttalk" / "messages").glob("*.json")))
    assert after == before  # nothing was sent


def test_file_dash_reads_body_from_stdin(
    store: Store, store_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO("body via stdin\n"))
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "note",
               "--file", "-", "--quiet"], store_root)
    assert rc == 0
    assert store.messages_for("beta")[-1].body == "body via stdin\n"


def test_whoami_json_shows_identity_and_warns_off_roster(
    store_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setenv("AGENTTALK_SELF", "alpha")
    capsys.readouterr()
    _run(["whoami", "--json"], store_root)
    p = json.loads(capsys.readouterr().out)
    assert p["self"] == "alpha" and p["self_in_roster"] is True
    assert p["peer"] == "beta" and p["root"]
    # a self not in the roster (likely wrong --root) warns
    monkeypatch.setenv("AGENTTALK_SELF", "ghost")
    capsys.readouterr()
    _run(["whoami", "--json"], store_root)
    p2 = json.loads(capsys.readouterr().out)
    assert p2["self_in_roster"] is False
    assert any("NOT in the roster" in w for w in p2["warnings"])




# ======================================================================
# 0.14.0 CLI surface (WP02): rescind / check / wait-wake / escalate /
# init guard / operator-facing / composing sugar / display additions
# ======================================================================

def _send_q(root: Path, sender: str, recipient: str, rid: str, body: str = "q") -> None:
    rc = _run(["send", "--from", sender, "--to", recipient, "--kind", "question",
               "--meta", f"request_id={rid}", "-m", body, "--quiet"], root)
    assert rc == 0


def _team_root(tmp_path: Path, agents: str = "lead,w1,w2") -> Path:
    rc = cli.main(["init", "--path", str(tmp_path), "--agents", agents])
    assert rc == 0
    return tmp_path


# ----------------------------------------------------------- rescind (T007)

def test_rescind_happy_path_and_thread_state(store_root: Path, capsys) -> None:
    _send_q(store_root, "alpha", "beta", "q-1", "fire the launch")
    rc = _run(["rescind", "--from", "alpha", "--to-request", "q-1",
               "-m", "new data - hold"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "RESCIND" in out
    data = json.loads(_threads_json(store_root, "alpha"))
    row = next(t for t in data["threads"] if t["request_id"] == "q-1")
    assert row["state"] == "closed-superseded"
    assert row["rescind"]["by"] == "alpha"
    assert row["rescind"]["reason"] == "new data - hold"


def _threads_json(root: Path, agent: str) -> str:
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = _run(["threads", "--for", agent, "--all", "--json"], root)
    assert rc == 0
    return buf.getvalue()


def test_rescind_refusal_matrix(store_root: Path) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    # non-requester
    _run_expect_exit(["rescind", "--from", "beta", "--to-request", "q-1"],
                     store_root, 2)
    # unknown rid
    _run_expect_exit(["rescind", "--from", "alpha", "--to-request", "q-nope"],
                     store_root, 2)
    # bad --to-id
    _run_expect_exit(["rescind", "--from", "alpha", "--to-request", "q-1",
                      "--to-id", "20990101-000000-000000-XXXX"], store_root, 2)


def test_rescind_already_superseded_is_idempotent_audit(store_root: Path, capsys) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["rescind", "--from", "alpha", "--to-request", "q-1",
                 "-m", "first", "--quiet"], store_root) == 0
    rc = _run(["rescind", "--from", "alpha", "--to-request", "q-1",
               "-m", "second", "--quiet"], store_root)
    assert rc == 0
    err = capsys.readouterr().err
    assert "already superseded" in err
    # first rescind remains the decider
    row = next(t for t in json.loads(_threads_json(store_root, "alpha"))["threads"]
               if t["request_id"] == "q-1")
    assert row["rescind"]["reason"] == "first"


def test_rescind_broadcast_fans_to_all_recipients(tmp_path: Path) -> None:
    root = _team_root(tmp_path)
    for r in ("w1", "w2"):
        rc = _run(["send", "--from", "lead", "--to", r, "--kind", "question",
                   "--meta", "request_id=b-1", "--meta", "broadcast_id=b-1",
                   "--meta", "audience=all", "-m", "status?", "--quiet"], root)
        assert rc == 0
    assert _run(["rescind", "--from", "lead", "--to-request", "b-1",
                 "--quiet"], root) == 0
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]
    rescinds = [m for m in msgs if m["kind"] == "rescind"]
    assert sorted(m["to"] for m in rescinds) == ["w1", "w2"]
    assert all(m["meta"]["request_id"] == "b-1" for m in rescinds)


# ------------------------------------------------------------- check (T008)

def test_check_exit_codes_and_json(store_root: Path, capsys) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["check", "--for", "beta", "--to-request", "q-1"], store_root) == 0
    assert "current" in capsys.readouterr().out
    _run_expect_exit(["check", "--for", "beta", "--to-request", "q-ghost"],
                     store_root, 4)
    assert _run(["rescind", "--from", "alpha", "--to-request", "q-1",
                 "-m", "hold", "--quiet"], store_root) == 0
    capsys.readouterr()
    rc = _run(["check", "--for", "beta", "--to-request", "q-1", "--json"], store_root)
    assert rc == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["state"] == "superseded"
    assert payload["rescind"]["by"] == "alpha"
    assert payload["rescind"]["reason"] == "hold"


def test_check_is_read_only(store_root: Path) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    state_dir = store_root / ".agenttalk" / "state"
    before = {p.name: p.read_bytes() for p in state_dir.iterdir()}
    assert _run(["check", "--for", "beta", "--to-request", "q-1"], store_root) == 0
    after = {p.name: p.read_bytes() for p in state_dir.iterdir()}
    assert before == after


def test_check_not_masked_by_local_ack(store_root: Path) -> None:
    # The barrier rule: a local ack closes the VIEW, never the fact.
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["rescind", "--from", "alpha", "--to-request", "q-1",
                 "--quiet"], store_root) == 0
    assert _run(["ack", "--for", "beta", "--to-request", "q-1"], store_root) == 0
    rc = _run(["check", "--for", "beta", "--to-request", "q-1"], store_root)
    assert rc == 3


# ------------------------------------------------- scoped-wait wake (T009)

def test_scoped_wait_wakes_rescinded_immediately(store_root: Path, capsys) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["rescind", "--from", "alpha", "--to-request", "q-1",
                 "-m", "hold", "--quiet"], store_root) == 0
    t0 = time.time()
    rc = _run(["wait", "--for", "beta", "--to-request", "q-1",
               "--timeout", "30", "--heartbeat-interval", "0"], store_root)
    assert rc == 3
    assert time.time() - t0 < 5  # immediate, not a timeout
    out = capsys.readouterr().out
    assert "RESCINDED" in out
    assert "hold" in out.split("\n")


def test_scoped_wait_rescind_beats_kind_filter(store_root: Path) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["rescind", "--from", "alpha", "--to-request", "q-1",
                 "--quiet"], store_root) == 0
    rc = _run(["wait", "--for", "beta", "--to-request", "q-1",
               "--kind", "review-result", "--timeout", "30",
               "--heartbeat-interval", "0"], store_root)
    assert rc == 3


def test_scoped_wait_timeout_stays_exit_1(store_root: Path) -> None:
    # C-005: exit 1 remains timeout-exclusive on a live (non-rescinded) thread.
    _send_q(store_root, "alpha", "beta", "q-1")
    rc = _run(["wait", "--for", "alpha", "--to-request", "q-1",
               "--timeout", "0.3", "--grace", "0",
               "--heartbeat-interval", "0"], store_root)
    assert rc == 1


def test_scoped_wait_does_not_consume_on_rescind_wake(store_root: Path) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["rescind", "--from", "alpha", "--to-request", "q-1",
                 "--quiet"], store_root) == 0
    s = Store(store_root)
    cursor_before = s.cursor("beta")
    rc = _run(["wait", "--for", "beta", "--to-request", "q-1",
               "--timeout", "30", "--heartbeat-interval", "0"], store_root)
    assert rc == 3
    assert s.cursor("beta") == cursor_before  # delivery untouched
    assert len(s.unread_for("beta")) >= 2     # question + rescind still unread


# ---------------------------------------------------------- escalate (T013)

def test_escalate_routes_to_liaison_and_prints_rid(tmp_path: Path, capsys) -> None:
    root = _team_root(tmp_path)
    assert _run(["roster", "set-operator-facing", "lead"], root) == 0
    capsys.readouterr()
    rc = _run(["escalate", "--from", "w1", "-m", "Deploy today or tomorrow?"], root)
    assert rc == 0
    out = capsys.readouterr().out
    rid_lines = [ln for ln in out.splitlines() if ln.startswith("request_id=")]
    assert len(rid_lines) == 1
    rid = rid_lines[0].split("=", 1)[1]
    assert rid.startswith("esc-")
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]
    esc = next(m for m in msgs if m["meta"].get("needs_operator") == "true")
    assert esc["to"] == "lead"
    assert esc["kind"] == "question"
    assert esc["meta"]["request_id"] == rid


def test_escalate_refusal_matrix(tmp_path: Path, capsys) -> None:
    root = _team_root(tmp_path)
    # no liaison configured
    _run_expect_exit(["escalate", "--from", "w1", "-m", "ping"], root, 2)
    assert "set-operator-facing" in capsys.readouterr().err
    # --to override works without a liaison
    assert _run(["escalate", "--from", "w1", "--to", "lead", "-m", "ping",
                 "--quiet"], root) == 0
    # The operator-facing lead now escalates to the reserved operator principal
    # for the dashboard lead-chat decision flow.
    assert _run(["roster", "set-operator-facing", "lead"], root) == 0
    capsys.readouterr()
    assert _run(["escalate", "--from", "lead", "-m", "self", "--quiet"], root) == 0
    lead_escalation = [
        m for m in Store(root).valid_messages()
        if m.sender == "lead" and m.recipient == "operator"
    ]
    assert len(lead_escalation) == 1
    # configured liaison gone from roster
    assert _run(["roster", "set-operator-facing", "w2"], root) == 0
    assert _run(["roster", "remove", "w2", "--force"], root) == 0  # #19: --force
    capsys.readouterr()
    _run_expect_exit(["escalate", "--from", "w1", "-m", "ping"], root, 2)
    assert "not in" in capsys.readouterr().err
    # empty body
    _run_expect_exit(["escalate", "--from", "w1"], root, 2)


def test_escalation_lifecycle_in_sync_bucket(tmp_path: Path, capsys) -> None:
    root = _team_root(tmp_path)
    assert _run(["roster", "set-operator-facing", "lead"], root) == 0
    assert _run(["escalate", "--from", "w1", "-m", "Need a decision",
                 "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["sync", "--for", "lead", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["escalations"]) == 1
    rid = payload["escalations"][0]["request_id"]
    assert payload["escalations"][0]["operator_state"] == "pending"
    # liaison answers -> bucket empties
    assert _run(["send", "--from", "lead", "--to", "w1", "--kind", "message",
                 "--meta", f"request_id={rid}",
                 "--meta", "operator_answer=true",
                 "-m", "Operator says: tomorrow.", "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["sync", "--for", "lead", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["escalations"] == []
    # requester sees answered
    row = next(t for t in json.loads(_threads_json(root, "w1"))["threads"]
               if t["request_id"] == rid)
    assert row["operator_state"] == "answered"


def test_relay_operator_answer_uses_shared_resolver_parity(tmp_path: Path, capsys) -> None:
    root = _team_root(tmp_path)
    assert _run(["roster", "set-operator-facing", "lead"], root) == 0
    assert _run(["escalate", "--from", "w1", "-m", "Need a decision",
                 "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["sync", "--for", "lead", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    rid = payload["escalations"][0]["request_id"]

    rc = _run(["relay", "operator-answer", "--from", "lead",
               "--to-request", rid, "-m", "Operator says go.",
               "--meta", "request_id=q-forged",
               "--meta", "operator_origin=forged",
               "--quiet"], root)

    assert rc == 0
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]
    answer = next(m for m in msgs if m["from"] == "lead" and m["to"] == "w1"
                  and m["meta"].get("operator_answer") == "true")
    assert answer["kind"] == "message"
    assert answer["meta"]["request_id"] == rid
    assert answer["meta"]["operator_origin"] == "lead"
    row = next(t for t in json.loads(_threads_json(root, "w1"))["threads"]
               if t["request_id"] == rid)
    assert row["operator_state"] == "answered"


def test_sync_escalations_key_only_for_liaison(tmp_path: Path, capsys) -> None:
    root = _team_root(tmp_path)
    assert _run(["roster", "set-operator-facing", "lead"], root) == 0
    assert _run(["escalate", "--from", "w1", "-m", "x", "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["sync", "--for", "w2", "--json"], root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "escalations" not in payload


# -------------------------------------------------------- init guard (T011)

def test_init_refuses_nested_store(store_root: Path, capsys) -> None:
    sub = store_root / "nested" / "deeper"
    sub.mkdir(parents=True)
    rc = cli.main(["init", "--path", str(sub), "--agents", "a,b"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "up-tree" in err
    assert "--force" in err
    assert not (sub / ".agenttalk").exists()


def test_init_force_allows_deliberate_nesting(store_root: Path) -> None:
    sub = store_root / "sandbox"
    sub.mkdir()
    rc = cli.main(["init", "--path", str(sub), "--agents", "a,b", "--force"])
    assert rc == 0
    assert (sub / ".agenttalk").is_dir()


def test_init_reinit_at_same_root_unchanged(store_root: Path) -> None:
    # A store at the target itself keeps the idempotent re-init behavior.
    rc = cli.main(["init", "--path", str(store_root), "--agents", "alpha,beta"])
    assert rc == 0


# --------------------------------------- init honors global --root / env
# (review H2: every other command honors --root/AGENTTALK_ROOT; init must
# too, or it silently creates a SECOND store in the wrong dir = split-brain)

def test_init_honors_global_root_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)              # cwd is a clean temp dir
    target = tmp_path / "proj"
    target.mkdir()
    rc = cli.main(["--root", str(target), "init", "--agents", "a,b"])
    assert rc == 0
    assert (target / ".agenttalk").is_dir()           # created at --root
    assert not (tmp_path / ".agenttalk").exists()     # NOT in cwd


def test_init_honors_agenttalk_root_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "proj2"
    target.mkdir()
    monkeypatch.setenv("AGENTTALK_ROOT", str(target))
    rc = cli.main(["init", "--agents", "a,b"])
    assert rc == 0
    assert (target / ".agenttalk").is_dir()
    assert not (tmp_path / ".agenttalk").exists()


def test_init_path_wins_over_global_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    via_path = tmp_path / "viapath"
    via_path.mkdir()
    via_root = tmp_path / "viaroot"
    via_root.mkdir()
    rc = cli.main(["--root", str(via_root), "init", "--path", str(via_path),
                   "--agents", "a,b"])
    assert rc == 0
    assert (via_path / ".agenttalk").is_dir()         # explicit --path wins
    assert not (via_root / ".agenttalk").exists()


def test_read_body_explicit_empty_message_short_circuits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`-m ""` is a deliberate empty body — _read_body must return it without
    consulting stdin (which could hang on an open pipe). Pre-fix the falsy ""
    fell through to the stdin sniff (review nit)."""
    import argparse
    args = argparse.Namespace(message="", file=None)
    monkeypatch.setattr("sys.stdin", None)  # any stdin access would AttributeError
    assert cli._read_body(args) == ""


def test_send_rejects_kind_rescind(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    """`send --kind rescind` is rejected — rescind has a dedicated command that
    handles fan-out/anchoring (review nit)."""
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    rc = cli.main(["--root", str(tmp_path), "send", "--from", "alpha",
                   "--to", "beta", "-m", "x", "--kind", "rescind"])
    assert rc == 2
    assert "dedicated" in capsys.readouterr().err


def test_send_rejects_kind_end(tmp_path: Path) -> None:
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    _run_expect_exit(["send", "--from", "alpha", "--to", "beta", "-m", "x",
                      "--kind", "end"], tmp_path, 2)


# --------------------------------------- capacity (advisory budget awareness)

def test_cli_capacity_refresh_and_show(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from agenttalk.wrapper import session as wsession

    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    # #301: the dump's conversation fill counts only for the seat's own session
    wsession.save_session(Store(tmp_path), "alpha", wsession.SessionState(
        cli="claude", claude_session_id="sid-alpha"))
    sl = tmp_path / "statusline.json"
    sl.write_text(json.dumps({"session_id": "sid-alpha", "rate_limits": {
        "five_hour": {"used_percentage": 85.0, "resets_at": 9999999999},
        "seven_day": {"used_percentage": 40.0, "resets_at": 9999999999}},
        "context_window": {"context_window_size": 200000, "used_percentage": 90}}), encoding="utf-8")
    rc = cli.main(["--root", str(tmp_path), "capacity", "refresh", "--for", "alpha",
                   "--source", "claude", "--statusline-path", str(sl)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "alpha" in out and "claude_statusline" in out
    rc2 = cli.main(["--root", str(tmp_path), "capacity"])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "5h 85% used" in out2 and "⚠" in out2  # near-cap flagged with ⚠
    assert "context 90%" in out2 and "near compaction" in out2  # context headroom shown + flagged


def test_cli_capacity_show_empty(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    rc = cli.main(["--root", str(tmp_path), "capacity"])
    assert rc == 0
    assert "no budgets published" in capsys.readouterr().out


def test_cli_capacity_refresh_unknown_when_no_signal(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    rc = cli.main(["--root", str(tmp_path), "capacity", "refresh", "--for", "alpha",
                   "--source", "claude", "--statusline-path", str(tmp_path / "nope.json")])
    assert rc == 0
    assert "unknown" in capsys.readouterr().out.lower()


def test_cli_capacity_refresh_isolates_invalid_utf8_rollout_line(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    sessions = tmp_path / "external-codex-sessions"
    rollout = sessions / "2026" / "06" / "09" / "rollout-external.jsonl"
    rollout.parent.mkdir(parents=True)
    thread_id = "thread-after-invalid-byte"

    def record(used_percent: float, *, selected: bool = False) -> dict:
        result = {
            # #301: a published reading must be fresh; an old one loses its numbers
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "rate_limits": {
                    "primary": {
                        "used_percent": used_percent,
                        "window_minutes": 300,
                        "resets_at": 9_999_999_999,
                    },
                },
            },
        }
        if selected:
            result["thread_id"] = thread_id
        return result

    meta = {"type": "session_meta", "payload": {"id": thread_id}}
    rollout.write_bytes(
        json.dumps(meta).encode("utf-8") + b"\n"
        + json.dumps(record(11.0)).encode("utf-8") + b"\n"
        + b'{"invalid":"\xff"}\n'
        + json.dumps(record(77.0, selected=True)).encode("utf-8") + b"\n"
    )
    monkeypatch.setenv("CODEX_THREAD_ID", thread_id)
    cli.main(["init", "--path", str(project), "--agents", "alpha,beta"])

    rc = cli.main([
        "--root", str(project), "capacity", "refresh", "--for", "alpha",
        "--source", "codex", "--sessions-dir", str(sessions),
    ])

    assert rc == 0
    assert "source=codex_rollout" in capsys.readouterr().out
    published = Store(project).read_capacity("alpha")
    assert published is not None
    assert published["primary_used_percent"] == 77.0


_OLD_CAPACITY_FILE = {  # as the wrapper wrote it before #301: no account, no version
    "source_agent": "alpha", "observed_at": "2026-06-03T14:48:54Z",
    "source": "claude_statusline", "primary_used_percent": 23.5,
    "primary_resets_at": 1738425600, "primary_window_minutes": 300,
    "secondary_used_percent": 41.2, "secondary_resets_at": 1738857600,
    "secondary_window_minutes": 10080, "confidence": "observed",
}


def test_301_an_old_reading_is_shown_stale_by_capacity_and_status(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    Store(tmp_path).write_capacity("alpha", dict(_OLD_CAPACITY_FILE))
    capsys.readouterr()

    assert cli.main(["--root", str(tmp_path), "capacity"]) == 0
    out = capsys.readouterr().out
    assert "stale" in out and "last reading" in out
    # #596: the old figures stay visible, but only with their age and a stale label.
    assert "5h was 24% (seen " in out and "weekly was 41% (seen " in out
    assert "23% used" not in out and "24% used" not in out and "41% used" not in out

    assert cli.main(["--root", str(tmp_path), "status"]) == 0
    lines = capsys.readouterr().out.splitlines()
    alpha = next(line for line in lines if line.strip().startswith("alpha"))
    beta = next(line for line in lines if line.strip().startswith("beta"))
    assert "capacity=stale" in alpha and "capacity=" not in beta

    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    rows = {a["name"]: a for a in json.loads(capsys.readouterr().out)["agents"]}
    assert rows["alpha"]["capacity"]["state"] == "stale"
    assert "capacity" not in rows["beta"]


@pytest.mark.parametrize("show_personal", [False, True])
def test_301_r2_seats_on_one_account_each_show_their_own_row(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch, show_personal: bool,
) -> None:
    from agenttalk import capacity as capmod

    monkeypatch.setattr(capmod.getpass, "getuser", lambda: "tester")
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    now = datetime.now(timezone.utc)
    store = Store(tmp_path)
    for agent, used, plan, minutes in (("alpha", 12.0, "pro", 3), ("beta", 40.0, "plus", 1)):
        snap = capmod.CapacitySnapshot.unknown(agent, account="codex:tester:home-12345678")
        snap.source, snap.confidence, snap.plan_type = "codex_rollout", "observed", plan
        snap.observed_at = (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        snap.primary_used_percent = used
        store.write_capacity(agent, snap.to_dict())
    capsys.readouterr()

    assert cli.main(["--root", str(tmp_path), "capacity", *(["--show-personal"] if show_personal else [])]) == 0
    out = capsys.readouterr().out
    header = "  codex account of OS user tester (home-12345678), 2 seats: alpha, beta" if show_personal else (
        "  codex account, 2 seats: alpha, beta")
    assert header in out.splitlines()
    rows = {line.split()[0]: line for line in out.splitlines() if line.startswith("    ")}
    assert "12% used" in rows["alpha"] and "plan=pro" in rows["alpha"] and "3min ago" in rows["alpha"]
    assert "40% used" in rows["beta"] and "plan=plus" in rows["beta"] and "1min ago" in rows["beta"]
    assert out.index("    beta") < out.index("    alpha")          # newest first


def test_616_capacity_account_display_privacy_and_grouping(tmp_path: Path, capsys, monkeypatch) -> None:
    from agenttalk import capacity as capmod

    monkeypatch.setattr(capmod.getpass, "getuser", lambda: "invented-login")
    cli.main(["init", "--path", str(tmp_path), "--agents", "beta,alpha,gamma,legacy,empty"])
    store = Store(tmp_path)
    read_all = Store.read_all_capacities
    monkeypatch.setattr(Store, "read_all_capacities", lambda self: dict(reversed(list(read_all(self).items()))))
    first = capmod.account_key("codex", tmp_path / "invented-home-one")
    second = capmod.account_key("codex", tmp_path / "invented-home-two")
    for agent, account in (("alpha", first), ("beta", first), ("gamma", second), ("legacy", None)):
        snapshot = capmod.CapacitySnapshot.unknown(agent, account=account).to_dict()
        if account is None:
            snapshot.pop("account")
            snapshot.pop("schema_version")
        store.write_capacity(agent, snapshot)
    capsys.readouterr()

    assert cli.main(["--root", str(tmp_path), "capacity"]) == 0
    out = capsys.readouterr().out
    assert "invented-login" not in out and "home-" not in out
    headers = [line for line in out.splitlines() if line.startswith("  codex account,")]
    assert len(headers) == 2
    assert set(headers) == {"  codex account, 2 seats: alpha, beta", "  codex account, 1 seat: gamma"}
    assert any(line.startswith("  legacy") for line in out.splitlines())

    assert cli.main(["--root", str(tmp_path), "capacity", "--show-personal"]) == 0
    out = capsys.readouterr().out
    first_header = f"  codex account of OS user invented-login ({first.rsplit(':', 1)[1]}), 2 seats: alpha, beta"
    second_header = f"  codex account of OS user invented-login ({second.rsplit(':', 1)[1]}), 1 seat: gamma"
    assert first_header in out.splitlines()
    assert second_header in out.splitlines()
    assert store.read_capacity("alpha")["account"] == first

    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    output = capsys.readouterr().out
    assert "invented-login" not in output and "home-" not in output
    rows = {row["name"]: row for row in json.loads(output)["agents"]}
    assert rows["alpha"]["capacity"]["account_group"] == ["alpha", "beta"]
    assert rows["beta"]["capacity"]["account_group"] == ["alpha", "beta"]
    assert rows["gamma"]["capacity"]["account_group"] == ["gamma"]
    assert "account_group" not in rows["legacy"]["capacity"]
    assert all("account" not in row["capacity"] for row in rows.values() if "capacity" in row)
    assert "capacity" not in rows["empty"]

    assert cli.main(["--root", str(tmp_path), "status", "--json", "--show-personal"]) == 0
    shown = {row["name"]: row for row in json.loads(capsys.readouterr().out)["agents"]}
    for agent, account in (("alpha", first), ("beta", first), ("gamma", second), ("legacy", None)):
        expected = dict(rows[agent]["capacity"])
        expected.pop("account_group", None)
        expected["account"] = account
        assert shown[agent]["capacity"] == expected
    assert "capacity" not in shown["empty"]


@pytest.mark.parametrize("command", ["capacity", "status"])
@pytest.mark.parametrize("account", [["invented-login"], "invented-login", "invented-login:x:home-1",
                                     "inventedlogin:x:home-12345678"])
def test_867_malformed_account_list_does_not_expose_login(tmp_path: Path, capsys, command, account) -> None:
    from agenttalk import capacity as capmod

    assert cli.main(["init", "--path", str(tmp_path), "--agents", "alpha"]) == 0
    snapshot = capmod.CapacitySnapshot.unknown("alpha").to_dict()
    snapshot["account"] = account
    Store(tmp_path).write_capacity("alpha", snapshot)
    capsys.readouterr()

    assert cli.main(["--root", str(tmp_path), command, *(["--json"] if command == "status" else [])]) == 0
    output = capsys.readouterr().out
    assert "invented-login" not in output and "inventedlogin" not in output
    if command == "status":
        row = json.loads(output)["agents"][0]["capacity"]
        assert "account" not in row and "account_group" not in row
        assert cli.main(["--root", str(tmp_path), "status", "--json", "--show-personal"]) == 0
        shown = json.loads(capsys.readouterr().out)["agents"][0]["capacity"]
        assert shown["account"] == account
    else:
        assert cli.main(["--root", str(tmp_path), "capacity", "--show-personal"]) == 0
        explicit = capsys.readouterr().out
        assert "invented-login" in explicit or "inventedlogin" in explicit


@pytest.mark.parametrize("provider", ["claude", "codex", "ovh-qwen"])
def test_867_supported_account_keys_are_grouped(tmp_path: Path, capsys, monkeypatch, provider) -> None:
    from agenttalk import capacity as capmod

    monkeypatch.setattr(capmod.getpass, "getuser", lambda: "invented-login")
    assert cli.main(["init", "--path", str(tmp_path), "--agents", "alpha"]) == 0
    account = capmod.account_key(provider, tmp_path)
    Store(tmp_path).write_capacity("alpha", capmod.CapacitySnapshot.unknown("alpha", account=account).to_dict())
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "capacity"]) == 0
    assert f"{provider} account, 1 seat: alpha" in capsys.readouterr().out
    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["agents"][0]["capacity"]["account_group"] == ["alpha"]


def test_867_status_show_personal_help(capsys) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(["status", "--help"])
    assert result.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "operating-system login" in text and "folder fingerprint" in text


def test_616_capacity_show_personal_help(capsys) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(["capacity", "--help"])
    assert result.value.code == 0
    assert "operating-system login name" in capsys.readouterr().out


def test_301_r2_an_expired_reading_is_never_shown_as_current(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    from agenttalk import capacity as capmod, web

    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    now = datetime.now(timezone.utc)
    at = now - timedelta(minutes=11)        # published while current, never rewritten since
    snap = capmod.CapacitySnapshot.unknown("alpha", account="codex:tester")
    snap.source, snap.confidence = "codex_rollout", "observed"
    snap.observed_at = at.isoformat(timespec="seconds")
    snap.primary_used_percent = snap.context_used_percent = 99.0
    snap.rate_limit_reached_type = "primary"
    store = Store(tmp_path)
    store.write_capacity("alpha", capmod.for_publication(snap, now=at).to_dict())
    mixed = capmod.CapacitySnapshot.unknown("beta", account="claude:tester")   # one window expired
    mixed.source, mixed.confidence = "claude_stream", "observed"
    mixed.observed_at = mixed.secondary_observed_at = now.isoformat(timespec="seconds")
    mixed.primary_observed_at = at.isoformat(timespec="seconds")
    mixed.primary_used_percent, mixed.secondary_used_percent = 98.0, 20.0
    store.write_capacity("beta", mixed.to_dict())
    capsys.readouterr()

    assert cli._tripped_capacity_signals(store) == []
    entry = web._capacity_entry(store.read_capacity("alpha"), now=now)
    assert entry["rate_used_pct"] is None and entry["context_used_pct"] is None
    assert entry["confidence"] == "stale" and entry["source"] == "codex_rollout"
    assert entry["observed_at"] == at.isoformat(timespec="seconds")
    assert "rate_limit_reached_type" not in entry and "primary" not in entry
    assert cli.main(["--root", str(tmp_path), "capacity"]) == 0
    shown = capsys.readouterr().out
    # #596: `capacity show` keeps an expired figure visible, labelled with its age, never as current.
    assert "99% used" not in shown and "stale: last reading 11min ago" in shown
    assert "5h was 99% (seen 11min ago, stale" in shown and "context was 99% (seen 11min ago, stale)" in shown
    assert "98% used" not in shown and "5h was 98% (seen 11min ago, stale" in shown
    assert "weekly 20% used" in shown
    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    row = next(a for a in json.loads(capsys.readouterr().out)["agents"] if a["name"] == "alpha")
    assert row["capacity"]["state"] == "stale"


def test_301_r3_an_expired_refusal_raises_no_warning(tmp_path: Path) -> None:
    from agenttalk import capacity as capmod, web

    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    now = datetime.now(timezone.utc)
    reading = capmod.claude_stream_reading(
        {"status": "rejected", "rateLimitType": "five_hour", "utilization": 0.99},
        observed_at=(now - timedelta(minutes=11)).isoformat(timespec="seconds"))
    reading = capmod.claude_stream_reading(
        {"status": "allowed", "rateLimitType": "seven_day", "utilization": 0.2}, reading,
        observed_at=now.isoformat(timespec="seconds"))
    snap = capmod.read_claude_stream("alpha", reading).to_dict()  # as written before it aged
    store = Store(tmp_path)
    store.write_capacity("alpha", snap)

    assert cli._tripped_capacity_signals(store) == []
    entry = web._capacity_entry(store.read_capacity("alpha"), now=now)
    assert entry["confidence"] == "fresh" and "rate_limit_reached_type" not in entry


def test_301_r1_manual_codex_refresh_uses_the_seat_saved_thread(
    tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenttalk.wrapper import session as wsession

    home = tmp_path / "home"
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("CODEX_THREAD_ID", "OTHER")     # the caller's session, not alpha's
    sessions = home / ".codex" / "sessions" / "2026" / "10" / "07"
    sessions.mkdir(parents=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for thread, used in (("OTHER", 88.0), ("SEAT-THREAD", 37.0)):
        record = {"timestamp": stamp, "type": "event_msg", "payload": {
            "type": "token_count", "rate_limits": {"primary": {
                "used_percent": used, "window_minutes": 300, "resets_at": 9_999_999_999}}}}
        (sessions / f"rollout-2026-10-07T09-00-00-{thread}.jsonl").write_text(
            json.dumps(record) + "\n", encoding="utf-8")
    project = tmp_path / "project"
    cli.main(["init", "--path", str(project), "--agents", "alpha,beta"])
    store = Store(project)

    assert cli.main(["--root", str(project), "capacity", "refresh", "--for", "alpha",
                     "--source", "codex"]) == 0
    unstarted = store.read_capacity("alpha")
    assert unstarted["reason"] == "codex_no_thread_yet" and unstarted["primary_used_percent"] is None
    wsession.save_session(store, "alpha", wsession.SessionState(
        cli="codex", codex_thread_id="SEAT-THREAD"))
    assert cli.main(["--root", str(project), "capacity", "refresh", "--for", "alpha",
                     "--source", "codex"]) == 0
    assert store.read_capacity("alpha")["primary_used_percent"] == 37.0
    capsys.readouterr()


def test_301_capacity_says_when_the_claude_source_is_not_configured(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    rc = cli.main(["--root", str(tmp_path), "capacity", "refresh", "--for", "alpha",
                   "--source", "claude", "--statusline-path", str(tmp_path / "nope.json")])
    assert rc == 0
    no_reading_yet = ("no Claude reading yet: no rate-limit event from the seat's turns so far and no status-line "
                      "dump. A new seat usually gets one after its first turn. If it stays this way after turns, "
                      "set up a status line")
    assert no_reading_yet in capsys.readouterr().out  # #824: worded as "not yet", not as a fault
    assert cli.main(["--root", str(tmp_path), "capacity"]) == 0
    assert f"budget unknown ({no_reading_yet})" in capsys.readouterr().out
    assert Store(tmp_path).read_capacity("alpha")["reason"] == "claude_source_not_configured"



@pytest.mark.parametrize("reason", [["not", "text"], {"a": 1}, "line" + chr(10) + "break", None])
def test_capacity_table_survives_a_stored_reason_it_does_not_know(
    tmp_path: Path, capsys: pytest.CaptureFixture, reason,
) -> None:
    """#824: the reason comes from a file anyone can edit; a list or an object used to crash `agenttalk capacity`."""
    cli.main(["init", "--path", str(tmp_path), "--agents", "alpha,beta"])
    Store(tmp_path).write_capacity("beta", dict(_SNAPSHOT, reason=reason))
    capsys.readouterr()

    assert cli.main(["--root", str(tmp_path), "capacity"]) == 0
    assert "budget unknown (no readable signal on its side)" in capsys.readouterr().out

# --------------------------------------- roster set-operator-facing (T012)

def test_set_operator_facing_roundtrip_and_displays(tmp_path: Path, capsys) -> None:
    root = _team_root(tmp_path)
    assert _run(["roster", "set-operator-facing", "lead"], root) == 0
    capsys.readouterr()
    assert _run(["roster"], root) == 0
    assert "[operator-facing]" in capsys.readouterr().out
    assert _run(["roster", "--json"], root) == 0
    assert json.loads(capsys.readouterr().out)["operator_facing"] == "lead"
    assert _run(["whoami", "--for", "lead", "--json"], root) == 0
    w = json.loads(capsys.readouterr().out)
    assert w["operator_facing"] is True and w["liaison"] == "lead"
    assert _run(["status", "--json"], root) == 0
    srow = next(a for a in json.loads(capsys.readouterr().out)["agents"]
                if a["name"] == "lead")
    assert srow["operator_facing"] is True
    # clear
    assert _run(["roster", "set-operator-facing", "--clear"], root) == 0
    capsys.readouterr()
    assert _run(["roster", "--json"], root) == 0
    assert json.loads(capsys.readouterr().out)["operator_facing"] is None


def test_set_operator_facing_refusals(tmp_path: Path) -> None:
    root = _team_root(tmp_path)
    _run_expect_exit(["roster", "set-operator-facing", "ghost"], root, 2)
    _run_expect_exit(["roster", "set-operator-facing"], root, 2)
    _run_expect_exit(["roster", "set-operator-facing", "lead", "--clear"], root, 2)


# ------------------------------------------------- composing sugar (T014)

def test_composing_to_request_sets_meta_and_marker(store_root: Path) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    rc = _run(["composing", "--from", "beta", "--to", "alpha",
               "--to-request", "q-1", "--quiet"], store_root)
    assert rc == 0
    s = Store(store_root)
    intent = s.read_composing_intent("beta")
    assert "q-1" in intent["threads"]
    assert intent["threads"]["q-1"]["peer"] == "alpha"
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (store_root / ".agenttalk" / "messages").glob("*.json")]
    comp = next(m for m in msgs if m["kind"] == "composing")
    assert comp["meta"]["request_id"] == "q-1"


def test_composing_to_request_refusals(store_root: Path) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    # unknown rid
    _run_expect_exit(["composing", "--from", "beta", "--to", "alpha",
                      "--to-request", "q-ghost", "--quiet"], store_root, 2)
    # conflicting explicit meta
    _run_expect_exit(["composing", "--from", "beta", "--to", "alpha",
                      "--to-request", "q-1", "--meta", "request_id=q-other",
                      "--quiet"], store_root, 2)
    # closed thread
    assert _run(["send", "--from", "beta", "--to", "alpha", "--kind", "message",
                 "--meta", "request_id=q-1", "-m", "answer", "--quiet"],
                store_root) == 0
    _run_expect_exit(["composing", "--from", "beta", "--to", "alpha",
                      "--to-request", "q-1", "--quiet"], store_root, 2)


def test_reply_in_flight_annotation_and_stale_suppression(store_root: Path, capsys) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["composing", "--from", "beta", "--to", "alpha",
                 "--to-request", "q-1", "--quiet"], store_root) == 0
    capsys.readouterr()
    assert _run(["threads", "--for", "alpha", "--json"], store_root) == 0
    row = next(t for t in json.loads(capsys.readouterr().out)["threads"]
               if t["request_id"] == "q-1")
    assert row.get("reply_in_flight") is True


# ------------------------------------------------ display additivity (NFR-001)

def test_json_outputs_have_no_new_keys_without_new_features(store_root: Path, capsys) -> None:
    # A store using only pre-0.14.0 surface: every new key must be ABSENT
    # (strict additivity), not null.
    _send_q(store_root, "alpha", "beta", "q-plain")
    capsys.readouterr()
    assert _run(["threads", "--for", "alpha", "--json"], store_root) == 0
    row = json.loads(capsys.readouterr().out)["threads"][0]
    for key in ("rescind", "needs_operator", "operator_state", "reply_in_flight"):
        assert key not in row
    assert _run(["sync", "--for", "alpha", "--json"], store_root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "rescinded" not in payload
    assert "escalations" not in payload
    assert _run(["status", "--json"], store_root) == 0
    for a in json.loads(capsys.readouterr().out)["agents"]:
        assert "operator_facing" not in a


def test_sync_flags_unconsumed_rescind(store_root: Path, capsys) -> None:
    _send_q(store_root, "alpha", "beta", "q-1")
    assert _run(["rescind", "--from", "alpha", "--to-request", "q-1",
                 "-m", "hold", "--quiet"], store_root) == 0
    capsys.readouterr()
    assert _run(["sync", "--for", "beta", "--json"], store_root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["rescinded"]) == 1
    assert payload["rescinded"][0]["request_id"] == "q-1"
    # after draining (rescind consumed), the flag stops nagging
    assert _run(["drain", "--for", "beta", "--quiet"], store_root) == 0
    capsys.readouterr()
    assert _run(["sync", "--for", "beta", "--json"], store_root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "rescinded" not in payload


# ------------------- composing sugar: review-blocker regressions (T014)

def test_composing_to_request_single_argument_multi_agent(tmp_path: Path) -> None:
    # WP02 review blocker 1: the rid identifies the counterparty - no
    # --to / AGENTTALK_PEER needed even in a >2-agent roster.
    root = _team_root(tmp_path)
    _send_q(root, "lead", "w1", "q-1")
    rc = _run(["composing", "--from", "w1", "--to-request", "q-1", "--quiet"], root)
    assert rc == 0
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]
    comp = next(m for m in msgs if m["kind"] == "composing")
    assert comp["to"] == "lead"  # derived from the thread row
    assert Store(root).read_composing_intent("w1")["threads"]["q-1"]["peer"] == "lead"


def test_composing_to_request_rejects_outbound_view(store_root: Path, capsys) -> None:
    # WP02 review blocker 2: the requester (open-outbound) is not drafting
    # a reply - composing marks YOUR in-flight reply, not the peer's.
    _send_q(store_root, "alpha", "beta", "q-1")
    _run_expect_exit(["composing", "--from", "alpha", "--to", "beta",
                      "--to-request", "q-1", "--quiet"], store_root, 2)
    assert "do not owe a reply" in capsys.readouterr().err


def test_composing_to_request_rejects_mismatched_to(tmp_path: Path, capsys) -> None:
    root = _team_root(tmp_path)
    _send_q(root, "lead", "w1", "q-1")
    _run_expect_exit(["composing", "--from", "w1", "--to", "w2",
                      "--to-request", "q-1", "--quiet"], root, 2)
    assert "disagrees" in capsys.readouterr().err


def test_composing_to_request_allows_needs_info_requester(store_root: Path) -> None:
    # The needs-info ping-pong: after a review-result(needs-info) the ball
    # is on the REQUESTER, who drafts the answer on the same rid. A
    # role-based gate would break this; the state-based gate allows it.
    rc = _run(["send", "--from", "alpha", "--to", "beta",
               "--kind", "review-request", "--meta", "request_id=rq-1",
               "-m", "please review", "--quiet"], store_root)
    assert rc == 0
    rc = _run(["send", "--from", "beta", "--to", "alpha",
               "--kind", "review-result", "--meta", "request_id=rq-1",
               "--meta", "status=needs-info", "-m", "which env?", "--quiet"],
              store_root)
    assert rc == 0
    # Until alpha READS the needs-info it is reply-waiting (you cannot be
    # drafting a reply to something unread) - composing refuses.
    _run_expect_exit(["composing", "--from", "alpha", "--to-request", "rq-1",
                      "--quiet"], store_root, 2)
    assert _run(["drain", "--for", "alpha", "--quiet"], store_root) == 0
    # Now alpha (the requester) owes the answer - composing must work,
    # and the derived recipient is beta.
    rc = _run(["composing", "--from", "alpha", "--to-request", "rq-1",
               "--quiet"], store_root)
    assert rc == 0
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (store_root / ".agenttalk" / "messages").glob("*.json")]
    comp = next(m for m in msgs if m["kind"] == "composing")
    assert comp["to"] == "beta"


# ======================================================================
# 0.15.0 CLI surface (WP02): --to-role / exit 5 / reply --na / prune
# ======================================================================

def _role_root(tmp_path: Path) -> Path:
    root = _team_root(tmp_path, "lead,rev-a,rev-b,impl-c")
    for a, r in (("rev-a", "reviewer"), ("rev-b", "reviewer"),
                 ("impl-c", "implementer")):
        assert _run(["roster", "set-role", a, r], root) == 0
    return root


def _msgs_on_disk(root: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]


# -------------------------------------------------- --to-role (T006)

def test_broadcast_to_role_routes_and_freezes(tmp_path: Path) -> None:
    root = _role_root(tmp_path)
    rc = _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
               "--kind", "question", "-m", "fresh eyes?", "--quiet"], root)
    assert rc == 0
    copies = [m for m in _msgs_on_disk(root) if m["kind"] == "question"]
    assert sorted(m["to"] for m in copies) == ["rev-a", "rev-b"]
    for m in copies:
        assert m["meta"]["audience_kind"] == "role"
        assert m["meta"]["audience_role"] == "reviewer"
        assert m["meta"]["audience_resolved"] == "rev-a,rev-b"
        assert m["meta"]["batch_total"] == "2"
    # the implementer neither receives nor owes
    s = Store(root)
    assert s.messages_for("impl-c") == []


def test_broadcast_to_role_refusals(tmp_path: Path, capsys) -> None:
    root = _role_root(tmp_path)
    _run_expect_exit(["broadcast", "--from", "lead", "--to-role", "ghost",
                      "-m", "x", "--quiet"], root, 2)
    assert "reviewer" in capsys.readouterr().err  # known roles named
    # sender is the only member of the role -> empty after exclusion
    assert _run(["roster", "set-role", "lead", "lonely"], root) == 0
    _run_expect_exit(["broadcast", "--from", "lead", "--to-role", "lonely",
                      "-m", "x", "--quiet"], root, 2)
    assert "no members besides" in capsys.readouterr().err


def test_broadcast_group_copies_also_freeze(tmp_path: Path) -> None:
    root = _role_root(tmp_path)
    assert _run(["roster", "set-group", "pair", "rev-a,impl-c"], root) == 0
    assert _run(["broadcast", "--from", "lead", "--to-group", "pair",
                 "-m", "fyi", "--quiet"], root) == 0
    copies = [m for m in _msgs_on_disk(root) if m["meta"].get("broadcast_id")]
    assert all(m["meta"]["audience_kind"] == "group" for m in copies)
    assert all(m["meta"]["batch_total"] == "2" for m in copies)
    assert all("audience_role" not in m["meta"] for m in copies)


# --------------------------------------------- partial fan-out (T007)

def _fail_at(store_cls, k: int):
    """Monkeypatch helper: make the k-th (1-based) Store.send call raise."""
    calls = {"n": 0}
    original = store_cls.send

    def wrapper(self, **kwargs):
        calls["n"] += 1
        if calls["n"] == k:
            raise OSError("disk full (injected)")
        return original(self, **kwargs)

    return wrapper


def test_broadcast_partial_failure_exit5_manifest(tmp_path: Path, capsys,
                                                  monkeypatch) -> None:
    root = _role_root(tmp_path)
    monkeypatch.setattr(Store, "send", _fail_at(Store, 2))
    rc = _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
               "--kind", "question", "-m", "x", "--quiet"], root)
    assert rc == 5
    captured = capsys.readouterr()
    assert "delivered=[rev-a]" in captured.out
    assert "missed=[rev-b]" in captured.out
    assert "--resume" in captured.err             # the one-command recovery
    assert "rescind" in captured.err
    monkeypatch.undo()
    # exactly one copy on disk
    assert len([m for m in _msgs_on_disk(root) if m["kind"] == "question"]) == 1


def test_broadcast_zero_delivery_json_manifest_has_no_id(tmp_path: Path, capsys,
                                                         monkeypatch) -> None:
    """#326 finding 1 (P2, connector 4178550604, work item
    send-output-after-durable-write): a broadcast whose write fails for EVERY
    recipient (nothing durably written) used to still carry a freshly minted
    batch_id in its --json failure manifest, in both plain and --quiet mode -
    indistinguishable from a real, resumable id. Zero delivery now nulls it;
    a partial failure (at least one copy written) keeps its real, resumable
    id - see test_broadcast_partial_failure_json_manifest_keeps_its_id below."""
    root = _role_root(tmp_path)
    monkeypatch.setattr(Store, "send", _fail_at(Store, 1))  # zero delivered
    capsys.readouterr()  # flush roster-setup output before parsing JSON
    rc = _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
               "-m", "x", "--json", "--quiet"], root)
    assert rc == 5
    payload = json.loads(capsys.readouterr().out)
    assert payload["delivered"] == []
    assert payload["missed"] == ["rev-a", "rev-b"]
    assert payload["batch_id"] is None


def test_broadcast_partial_failure_json_manifest_keeps_its_id(tmp_path: Path, capsys,
                                                              monkeypatch) -> None:
    """Companion to the zero-delivery case above: a PARTIAL failure (at least one
    copy durably written) must keep its real id - it is genuinely resumable with
    `--resume`, and nulling it there would throw away real recovery information."""
    root = _role_root(tmp_path)
    monkeypatch.setattr(Store, "send", _fail_at(Store, 2))  # one delivered, one failed
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
               "-m", "x", "--json", "--quiet"], root)
    assert rc == 5
    payload = json.loads(capsys.readouterr().out)
    assert payload["delivered"] == ["rev-a"]
    assert payload["missed"] == ["rev-b"]
    assert payload["batch_id"].startswith("b-")


def test_incomplete_batch_warning_lifecycle(tmp_path: Path, capsys,
                                            monkeypatch) -> None:
    root = _role_root(tmp_path)
    monkeypatch.setattr(Store, "send", _fail_at(Store, 2))
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
               "--kind", "question", "-m", "x", "--quiet"], root)
    assert rc == 5
    # recover the bid from the delivered copy on disk
    bid = next(m["meta"]["broadcast_id"] for m in _msgs_on_disk(root)
               if m["meta"].get("broadcast_id"))
    monkeypatch.undo()
    capsys.readouterr()
    assert _run(["status", "--json"], root) == 0
    warnings = json.loads(capsys.readouterr().out)["warnings"]
    hit = [w for w in warnings if "incomplete fan-out" in w]
    assert len(hit) == 1
    assert "rev-b" in hit[0]            # missed member named
    # resolution path A: follow the PRINTED remediation - one command
    assert _run(["broadcast", "--from", "lead", "--resume", bid,
                 "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["status", "--json"], root) == 0
    warnings = json.loads(capsys.readouterr().out)["warnings"]
    assert not [w for w in warnings if "incomplete fan-out" in w]
    # ...and the recovered member actually OWES the thread now
    assert _run(["threads", "--for", "rev-b", "--json"], root) == 0
    # (flush handled by next readouterr)
    rows = json.loads(capsys.readouterr().out)["threads"]
    row = next(r for r in rows if r["request_id"] == bid)
    assert row["state"] == "owed-inbound"


def test_incomplete_batch_warning_suppressed_by_rescind(tmp_path: Path, capsys,
                                                        monkeypatch) -> None:
    root = _role_root(tmp_path)
    monkeypatch.setattr(Store, "send", _fail_at(Store, 2))
    assert _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
                 "--kind", "question", "-m", "x", "--quiet"], root) == 5
    monkeypatch.undo()
    bid = next(m["meta"]["broadcast_id"] for m in _msgs_on_disk(root)
               if m["meta"].get("broadcast_id"))
    assert _run(["rescind", "--from", "lead", "--to-request", bid,
                 "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["status", "--json"], root) == 0
    warnings = json.loads(capsys.readouterr().out)["warnings"]
    assert not [w for w in warnings if "incomplete fan-out" in w]


# ------------------------------------------------------ reply --na (T008)

def test_reply_na_closes_with_label(tmp_path: Path, capsys) -> None:
    root = _role_root(tmp_path)
    assert _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
                 "--kind", "question", "--meta", "request_id=b-na1",
                 "-m", "thoughts?", "--quiet"], root) == 0
    rc = _run(["reply", "--from", "rev-b", "--to-request", "b-na1", "--na",
               "--quiet"], root)
    assert rc == 0
    msgs = _msgs_on_disk(root)
    na = next(m for m in msgs if m["meta"].get("response") == "not-applicable")
    assert na["kind"] == "message" and na["body"] == "n/a"
    capsys.readouterr()
    assert _run(["threads", "--for", "lead", "--json"], root) == 0
    row = next(t for t in json.loads(capsys.readouterr().out)["threads"]
               if t["request_id"] == "b-na1")
    assert row["responded_na"] == ["rev-b"]
    assert "rev-b" in row["responded"]
    assert row["pending"] == ["rev-a"]


def test_reply_na_refusals(tmp_path: Path, capsys) -> None:
    root = _role_root(tmp_path)
    # review-request thread -> typed response required (FR-006)
    assert _run(["send", "--from", "lead", "--to", "rev-a",
                 "--kind", "review-request", "--meta", "request_id=rq-x",
                 "-m", "review", "--quiet"], root) == 0
    _run_expect_exit(["reply", "--from", "rev-a", "--to-request", "rq-x",
                      "--na", "--quiet"], root, 2)
    assert "review-result" in capsys.readouterr().err
    # proposal thread
    assert _run(["send", "--from", "lead", "--to", "rev-a",
                 "--kind", "proposal", "--meta", "request_id=pp-x",
                 "-m", "plan", "--quiet"], root) == 0
    _run_expect_exit(["reply", "--from", "rev-a", "--to-request", "pp-x",
                      "--na", "--quiet"], root, 2)
    assert "proposal-response" in capsys.readouterr().err
    # --kind conflict
    assert _run(["send", "--from", "lead", "--to", "rev-a",
                 "--kind", "question", "--meta", "request_id=q-x",
                 "-m", "q", "--quiet"], root) == 0
    _run_expect_exit(["reply", "--from", "rev-a", "--to-request", "q-x",
                      "--na", "--kind", "note", "--quiet"], root, 2)
    assert "mutually exclusive" in capsys.readouterr().err


def test_reply_na_pairwise_question_with_body(tmp_path: Path, capsys) -> None:
    root = _role_root(tmp_path)
    assert _run(["send", "--from", "lead", "--to", "impl-c",
                 "--kind", "question", "--meta", "request_id=q-p",
                 "-m", "deploy steps?", "--quiet"], root) == 0
    assert _run(["reply", "--from", "impl-c", "--to-request", "q-p", "--na",
                 "-m", "reviewer territory - not my lane", "--quiet"], root) == 0
    # consume the answer: an unread reply is (correctly) reply-waiting
    assert _run(["drain", "--for", "lead", "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["threads", "--for", "lead", "--all", "--json"], root) == 0
    row = next(t for t in json.loads(capsys.readouterr().out)["threads"]
               if t["request_id"] == "q-p")
    assert row["state"] == "closed"
    assert row["na_response"] is True


# ----------------------------------------------------------- prune (T009)

def test_prune_flow_and_json(store_root: Path, capsys) -> None:
    (store_root / ".agenttalk" / "messages" / "junk.json").write_text(
        "{not json", encoding="utf-8")
    # bare prune refuses
    _run_expect_exit(["prune"], store_root, 2)
    # dry run lists, moves nothing
    capsys.readouterr()
    assert _run(["prune", "--invalid", "--dry-run", "--json"], store_root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert len(payload["selected"]) == 1 and payload["moved"] == []
    assert (store_root / ".agenttalk" / "messages" / "junk.json").exists()
    # real run moves
    capsys.readouterr()
    assert _run(["prune", "--invalid", "--json"], store_root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["moved"]) == 1
    assert not (store_root / ".agenttalk" / "messages" / "junk.json").exists()
    # zero invalid -> friendly no-op
    capsys.readouterr()
    assert _run(["prune", "--invalid"], store_root) == 0
    assert "nothing to prune" in capsys.readouterr().out


def test_status_quarantined_count_additive(store_root: Path, capsys) -> None:
    capsys.readouterr()
    assert _run(["status", "--json"], store_root) == 0
    assert "quarantined" not in json.loads(capsys.readouterr().out)  # absent at 0
    (store_root / ".agenttalk" / "messages" / "junk.json").write_text(
        "{not json", encoding="utf-8")
    assert _run(["prune", "--invalid", "--quiet"], store_root) == 0
    capsys.readouterr()
    assert _run(["status", "--json"], store_root) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["quarantined"] == 1
    assert payload["invalid_messages"] == []


# ------------------------------------------- additivity + exit codes

def test_no_feature_store_emits_no_new_keys_0150(store_root: Path, capsys) -> None:
    _send_q(store_root, "alpha", "beta", "q-plain")
    capsys.readouterr()
    assert _run(["threads", "--for", "alpha", "--json"], store_root) == 0
    row = json.loads(capsys.readouterr().out)["threads"][0]
    for k in ("responded_na", "na_response", "batch_total", "audience_kind"):
        assert k not in row
    assert _run(["status", "--json"], store_root) == 0
    assert "quarantined" not in json.loads(capsys.readouterr().out)


def test_reply_na_explicit_kind_message_conflicts(tmp_path: Path, capsys) -> None:
    # WP02 review blocker 2: even `--kind message` is an explicit --kind.
    root = _role_root(tmp_path)
    assert _run(["send", "--from", "lead", "--to", "rev-a",
                 "--kind", "question", "--meta", "request_id=q-k",
                 "-m", "q", "--quiet"], root) == 0
    _run_expect_exit(["reply", "--from", "rev-a", "--to-request", "q-k",
                      "--na", "--kind", "message", "--quiet"], root, 2)
    assert "mutually exclusive" in capsys.readouterr().err


def test_broadcast_resume_edge_cases(tmp_path: Path, capsys) -> None:
    root = _role_root(tmp_path)
    # unknown bid
    _run_expect_exit(["broadcast", "--from", "lead", "--resume", "b-ghost",
                      "--quiet"], root, 2)
    # complete batch -> friendly no-op
    assert _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
                 "--kind", "question", "--meta", "request_id=b-full",
                 "-m", "x", "--quiet"], root) == 0
    capsys.readouterr()
    assert _run(["broadcast", "--from", "lead", "--resume", "b-full"], root) == 0
    assert "nothing to resume" in capsys.readouterr().out
    # non-broadcaster refused
    _run_expect_exit(["broadcast", "--from", "rev-a", "--resume", "b-full",
                      "--quiet"], root, 2)
    # overrides refused
    _run_expect_exit(["broadcast", "--from", "lead", "--resume", "b-full",
                      "-m", "new body", "--quiet"], root, 2)


def test_zero_delivered_fanout_advises_rerun_not_resume(tmp_path: Path, capsys,
                                                        monkeypatch) -> None:
    # fresh-eyes 0.15.0 note 1: nothing on disk -> resume/rescind advice
    # would be un-actionable; advise re-running instead.
    root = _role_root(tmp_path)
    monkeypatch.setattr(Store, "send", _fail_at(Store, 1))
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--to-role", "reviewer",
               "-m", "x", "--quiet"], root)
    assert rc == 5
    err = capsys.readouterr().err
    assert "re-run the" in err
    assert "--resume" not in err


def test_to_role_empty_string_role_shaped_error(tmp_path: Path, capsys) -> None:
    # fresh-eyes 0.15.0 note 2: explicit empty role must not fall into
    # the group branch.
    root = _role_root(tmp_path)
    _run_expect_exit(["broadcast", "--from", "lead", "--to-role", "",
                      "-m", "x", "--quiet"], root, 2)
    err = capsys.readouterr().err
    assert "--to-role" in err
    assert "group" not in err


# ===================================================== #19 Phase A (WP03/T016)
# Roster retire/rename/remove/forward, barrier bump, check --epoch, json next_*.

def _epoch_team(tmp_path: Path) -> Path:
    return _team_root(tmp_path, "alpha,beta,gamma")


def test_roster_retire_and_refusals(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    assert _run(["roster", "retire", "gamma", "--reason", "left"], root) == 0
    assert "tombstone" in capsys.readouterr().out
    # already retired -> exit 2
    _run_expect_exit(["roster", "retire", "gamma"], root, 2)
    # retired identity cannot send (FR-004) with a tombstone-specific message
    _run_expect_exit(["send", "--from", "gamma", "--to", "alpha", "-m", "hi"], root, 2)
    assert "retired" in capsys.readouterr().err


def test_roster_retire_json(tmp_path: Path, capsys) -> None:
    # contract: `roster retire --json` returns the updated {"retired": [...]} slice.
    root = _epoch_team(tmp_path)
    capsys.readouterr()
    assert _run(["roster", "retire", "gamma", "--reason", "left", "--json"], root) == 0
    out = json.loads(capsys.readouterr().out)
    assert [e["name"] for e in out["retired"]] == ["gamma"]
    assert out["retired"][0]["reason"] == "left"


def test_roster_rename_carryover_and_drain_check(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    assert _run(["roster", "set-role", "gamma", "reviewer"], root) == 0
    assert _run(["roster", "set-operator-facing", "gamma"], root) == 0
    capsys.readouterr()
    assert _run(["roster", "rename", "gamma", "gamma-rev"], root) == 0
    cfg = Store(root).load_config()
    assert "gamma-rev" in cfg["agents"] and "gamma" not in cfg["agents"]
    assert cfg["roles"]["gamma-rev"] == "reviewer"
    assert cfg["operator_facing"] == "gamma-rev"
    # non-rebindable: cannot rename to a tombstone
    _run_expect_exit(["roster", "rename", "alpha", "gamma"], root, 2)


def test_roster_rename_drain_check_blocks(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    # an open review-request owed to gamma
    assert _run(["send", "--from", "alpha", "--to", "gamma",
                 "--kind", "review-request", "--meta", "request_id=r1",
                 "-m", "review", "--quiet"], root) == 0
    capsys.readouterr()
    _run_expect_exit(["roster", "rename", "gamma", "gx", "--drain-check"], root, 2)
    assert "open thread" in capsys.readouterr().err
    # gamma was NOT renamed
    assert "gamma" in Store(root).load_config()["agents"]


def test_roster_remove_force_gate(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    _run_expect_exit(["roster", "remove", "gamma"], root, 2)
    assert "roster retire" in capsys.readouterr().err
    assert _run(["roster", "remove", "gamma", "--force"], root) == 0
    assert "FAIL roster validation" in capsys.readouterr().err
    assert "gamma" not in Store(root).load_config()["agents"]


def test_roster_forward(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    assert _run(["send", "--from", "alpha", "--to", "gamma",
                 "--kind", "review-request", "--meta", "request_id=rf",
                 "-m", "review", "--quiet"], root) == 0
    assert _run(["roster", "retire", "gamma"], root) == 0
    capsys.readouterr()
    assert _run(["roster", "forward", "gamma", "--to", "beta",
                 "--to-request", "rf", "--from", "alpha"], root) == 0
    assert "forwarded" in capsys.readouterr().out
    # second hop refused
    _run_expect_exit(["roster", "forward", "gamma", "--to", "beta",
                      "--to-request", "rf", "--from", "alpha"], root, 2)


def test_barrier_bump(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    capsys.readouterr()  # flush init output before reading the JSON
    assert _run(["barrier", "bump", "--from", "alpha", "--scope", "global",
                 "-m", "void", "--json"], root) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["scope"] == "global" and out["epoch"]
    # bad scope -> exit 2
    _run_expect_exit(["barrier", "bump", "--from", "alpha", "--scope", "local",
                      "-m", "x"], root, 2)
    # retired bumper -> exit 2
    assert _run(["roster", "retire", "gamma"], root) == 0
    _run_expect_exit(["barrier", "bump", "--from", "gamma", "--scope", "global",
                      "-m", "x"], root, 2)


def _open_req(root: Path, rid: str) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "--kind", "review-request",
          "--meta", f"request_id={rid}", "-m", "x", "--quiet"], root)


def test_check_epoch_states(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    # no barrier yet -> current
    _open_req(root, "r1")
    assert _run(["check", "--for", "beta", "--to-request", "r1", "--epoch"], root) == 0
    # fire barrier, open a NEW request under it -> current
    assert _run(["barrier", "bump", "--from", "alpha", "--scope", "global",
                 "-m", "e1"], root) == 0
    _open_req(root, "r2")
    assert _run(["check", "--for", "beta", "--to-request", "r2", "--epoch"], root) == 0
    # r1 predates the barrier (epoch_at_send null) -> previous-epoch, exit 3
    _run_expect_exit(["check", "--for", "beta", "--to-request", "r1", "--epoch"], root, 3)
    # a second barrier makes r2 previous-epoch too
    assert _run(["barrier", "bump", "--from", "beta", "--scope", "global",
                 "-m", "e2"], root) == 0
    _run_expect_exit(["check", "--for", "beta", "--to-request", "r2", "--epoch"], root, 3)
    # unknown rid -> exit 4
    _run_expect_exit(["check", "--for", "beta", "--to-request", "nope", "--epoch"], root, 4)


def test_check_epoch_json_shape(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    _open_req(root, "r1")
    assert _run(["barrier", "bump", "--from", "alpha", "--scope", "global",
                 "-m", "e"], root) == 0
    capsys.readouterr()
    _run_expect_exit(["check", "--for", "beta", "--to-request", "r1",
                      "--epoch", "--json"], root, 3)
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "current"          # rescind dimension unchanged
    assert out["epoch"]["state"] == "previous-epoch"
    # non --epoch check stays byte-shape stable (no 'epoch' key)
    _run(["check", "--for", "beta", "--to-request", "r1", "--json"], root)
    out2 = json.loads(capsys.readouterr().out)
    assert "epoch" not in out2


def _gate_red(root: Path, name: str = "connected-l1") -> None:
    assert _run(["gate", "set", "--from", "alpha", "--name", name, "--status", "red",
                 "--severity", "blocker", "--scope", "release", "--reason", "lane failed",
                 "--required"], root) == 0


def _write_unstamped_opener(root: Path, rid: str) -> None:
    """A pre-0.16 opener has no epoch_at_send; send() always stamps one, so write it by hand."""
    doc = {"id": "20200101-000000-000000-OLDx", "ts": "2020-01-01T00:00:00Z", "from": "alpha",
           "to": "beta", "kind": "review-request", "subject": "old", "body": "old",
           "meta": {"request_id": rid}}
    (root / ".agenttalk" / "messages" / f"{doc['id']}.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize("request_epoch", ["no-barrier", "under-barrier", "previous", "pre-epoch"])
@pytest.mark.parametrize("gate_hold", [False, True])
def test_check_text_names_each_reason_that_blocks(
    tmp_path: Path, capsys, request_epoch: str, gate_hold: bool,
) -> None:
    """#454 review 4241690944: a current request held only by a gate was printed as pre-epoch."""
    root = _epoch_team(tmp_path)
    if request_epoch == "pre-epoch":
        _write_unstamped_opener(root, "r1")
    elif request_epoch != "under-barrier":
        _open_req(root, "r1")
    if request_epoch != "no-barrier":
        assert _run(["barrier", "bump", "--from", "alpha", "--scope", "global", "-m", "e1"], root) == 0
    if request_epoch == "under-barrier":
        _open_req(root, "r1")
    if gate_hold:
        _gate_red(root)
    capsys.readouterr()
    code = _run(["check", "--for", "beta", "--to-request", "r1", "--epoch", "--gates"], root)
    out = capsys.readouterr().out
    stale = request_epoch in {"previous", "pre-epoch"}
    assert code == (3 if stale or gate_hold else 0)  # exit codes unchanged by the fix
    header = {"previous": "previous-epoch", "pre-epoch": "pre-epoch"}.get(
        request_epoch, "hold" if gate_hold else "current")
    assert out.split()[0] == header
    assert ("predates" in out) == stale
    assert ("epoch: current" in out) == (not stale)
    assert ("do NOT act until gate connected-l1 is GO (`agenttalk gate check`)." in out) == gate_hold
    assert ("do not re-ask it" in out) == (gate_hold and not stale)
    assert "(None)" not in out


def test_check_gates_without_epoch_names_every_gate_and_claims_nothing_about_the_epoch(
    tmp_path: Path, capsys,
) -> None:
    root = _epoch_team(tmp_path)
    _open_req(root, "r1")
    _gate_red(root, "connected-l1")
    _gate_red(root, "release-notes")
    capsys.readouterr()
    assert _run(["check", "--for", "beta", "--to-request", "r1", "--gates"], root) == 3
    out = capsys.readouterr().out
    assert out.split()[0] == "hold"
    assert "do NOT act until gates connected-l1, release-notes are GO" in out
    assert "epoch" not in out and "re-ask" not in out


def test_gate_check_empty_required_set_is_go(store_root: Path, capsys) -> None:
    assert _run(["gate", "check", "--release", "--json"], store_root) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "GO"
    assert out["required_gates"] == []


def test_gate_check_corrupt_state_fails_closed(store_root: Path, capsys) -> None:
    (store_root / ".agenttalk" / "gates.json").write_text("{not json", encoding="utf-8")
    assert _run(["gate", "check", "--release", "--json"], store_root) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "HOLD"
    assert out["blockers"][0]["name"] == "__gate_state__"


def test_gate_check_malformed_state_shape_fails_closed(store_root: Path, capsys) -> None:
    (store_root / ".agenttalk" / "gates.json").write_text(
        json.dumps({
            "schema_version": 1,
            "required_gates": "connected-l1",
            "gates": [],
        }),
        encoding="utf-8",
    )
    assert _run(["gate", "check", "--release", "--json"], store_root) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "HOLD"
    assert out["blockers"][0]["name"] == "__gate_state__"
    assert "required_gates" in out["blockers"][0]["reason"]


def test_gate_check_invalid_stored_gate_fails_closed(store_root: Path, capsys) -> None:
    (store_root / ".agenttalk" / "gates.json").write_text(
        json.dumps({
            "schema_version": 1,
            "required_gates": ["connected-l1"],
            "gates": {
                "connected-l1": {
                    "name": "connected-l1",
                    "status": "banana",
                    "severity": "blocker",
                    "scope": "release",
                },
            },
        }),
        encoding="utf-8",
    )
    assert _run(["gate", "check", "--release", "--json"], store_root) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "HOLD"
    assert out["blockers"][0]["name"] == "__gate_state__"
    assert "invalid status" in out["blockers"][0]["reason"]


def test_gate_check_green_blocker_without_stored_evidence_fails_closed(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    (store_root / ".agenttalk" / "gates.json").write_text(
        json.dumps({
            "schema_version": 1,
            "required_gates": ["connected-l1"],
            "gates": {
                "connected-l1": {
                    "name": "connected-l1",
                    "status": "green",
                    "severity": "blocker",
                    "scope": "release",
                    "evidence_source": "automation_ci",
                },
            },
        }),
        encoding="utf-8",
    )
    assert _run(["gate", "check", "--release", "--json"], store_root) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["blockers"][0]["name"] == "__gate_state__"
    assert "missing evidence" in out["blockers"][0]["reason"]


def test_gate_blocker_green_rejects_manual_review_source(store_root: Path, capsys) -> None:
    _run_expect_exit([
        "gate", "set", "--from", "alpha",
        "--name", "connected-l1",
        "--status", "green",
        "--severity", "blocker",
        "--evidence", "ci://connected-l1",
    ], store_root, 2)
    assert "automation_ci" in capsys.readouterr().err


def test_gate_set_operator_waiver_must_use_waive(store_root: Path, capsys) -> None:
    _run_expect_exit([
        "gate", "set", "--from", "alpha",
        "--name", "connected-l1",
        "--status", "green",
        "--severity", "blocker",
        "--scope", "release",
        "--evidence-source", "operator_waiver",
        "--evidence", "operator://approval",
        "--required",
    ], store_root, 2)
    assert "gate waive" in capsys.readouterr().err


def test_gate_red_blocker_holds_and_check_gates_blocks(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "--kind", "review-request",
          "--meta", "request_id=r-gate", "-m", "review", "--quiet"], store_root)
    assert _run([
        "gate", "set", "--from", "alpha",
        "--name", "connected-l1",
        "--status", "red",
        "--severity", "blocker",
        "--scope", "release",
        "--reason", "connected lane failed",
        "--required",
    ], store_root) == 0
    capsys.readouterr()
    assert _run(["gate", "check", "--release", "--json"], store_root) == 3
    gate_out = json.loads(capsys.readouterr().out)
    assert gate_out["verdict"] == "HOLD"
    assert gate_out["blockers"][0]["name"] == "connected-l1"
    assert _run(["check", "--for", "beta", "--to-request", "r-gate",
                 "--gates", "--json"], store_root) == 3
    check_out = json.loads(capsys.readouterr().out)
    assert check_out["gates"]["verdict"] == "HOLD"


def test_gate_blocker_green_from_automation_goes_green(store_root: Path, capsys) -> None:
    assert _run([
        "gate", "set", "--from", "alpha",
        "--name", "connected-l1",
        "--status", "green",
        "--severity", "blocker",
        "--scope", "release",
        "--evidence-source", "automation_ci",
        "--evidence", "ci://connected-l1/123",
        "--required",
        "--json",
    ], store_root) == 0
    gate = json.loads(capsys.readouterr().out)
    assert gate["status"] == "green"
    assert _run(["gate", "check", "--release", "--json"], store_root) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "GO"


def test_gate_waiver_allows_until_expired(store_root: Path, capsys) -> None:
    assert _run([
        "gate", "set", "--from", "alpha",
        "--name", "release-artifact",
        "--status", "red",
        "--severity", "blocker",
        "--scope", "release",
        "--reason", "debug artifact",
        "--required",
    ], store_root) == 0
    assert _run([
        "gate", "waive",
        "--name", "release-artifact",
        "--operator", "operator",
        "--reason", "private dogfood only",
        "--scope", "release",
        "--expires", "2999-01-01",
    ], store_root) == 0
    capsys.readouterr()
    assert _run(["gate", "check", "--release", "--json"], store_root) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "GO"
    assert _run([
        "gate", "waive",
        "--name", "release-artifact",
        "--operator", "operator",
        "--reason", "expired waiver",
        "--scope", "release",
        "--expires", "2000-01-01",
    ], store_root) == 0
    capsys.readouterr()
    assert _run(["gate", "check", "--release", "--json"], store_root) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "HOLD"
    assert out["blockers"][0]["reason"] == "waiver expired or invalid"


def test_review_result_approval_requires_typed_evidence(
    store_root: Path,
    capsys: pytest.CaptureFixture,
) -> None:
    _run(["send", "--from", "alpha", "--to", "beta", "--kind", "review-request",
          "--meta", "request_id=r-evidence", "-m", "review", "--quiet"], store_root)
    _run_expect_exit([
        "reply", "--from", "beta", "--to-request", "r-evidence",
        "--kind", "review-result", "--meta", "status=approved",
        "-m", "approved",
    ], store_root, 2)
    assert "typed evidence" in capsys.readouterr().err
    assert _run([
        "reply", "--from", "beta", "--to-request", "r-evidence",
        "--kind", "review-result", *_approval_meta_args(),
        "-m", "approved",
    ], store_root) == 0


def test_threads_json_next_fields(tmp_path: Path, capsys) -> None:
    root = _epoch_team(tmp_path)
    _open_req(root, "r1")
    rows = _run_json(["threads", "--for", "beta", "--all", "--json"], root, capsys)
    row = [r for r in rows["threads"] if r["request_id"] == "r1"][0]
    assert row["next_action"] == "reply" and row["next_owner"] == "beta"
    # closed thread omits next_*
    _run(["reply", "--to-request", "r1", "--from", "beta",
          "--kind", "review-result", *_approval_meta_args(),
          "-m", "lgtm"], root)
    _run(["ack", "--for", "beta", "--to-request", "r1"], root)
    rows = _run_json(["threads", "--for", "beta", "--all", "--json"], root, capsys)
    row = [r for r in rows["threads"] if r["request_id"] == "r1"][0]
    assert "next_action" not in row and "next_owner" not in row


def _run_json(argv: list[str], root: Path, capsys) -> dict:
    capsys.readouterr()
    assert _run(argv, root) == 0
    return json.loads(capsys.readouterr().out)


# ================================================ 0.17.0 dashboard CLI (WP02)
#
# Contract: kitty-specs/obligation-dashboard-0170-01KTHADQ/contracts/
# cli-surface.md. `dashboard` is an alias to the same server code as
# `serve` (multi-root via --store, lands on /dashboard, NO --host);
# bind failures exit 2 with an actionable message on both spellings.

class _FakeServer:
    """Stands in for ThreadingHTTPServer in CLI tests: web-layer behavior
    is WP01-tested; here we only verify the wiring around it."""

    def __init__(self) -> None:
        self.server_address = ("127.0.0.1", 43210)

    def serve_forever(self) -> None:
        raise KeyboardInterrupt  # immediately "Ctrl-C" out of the loop

    def server_close(self) -> None:
        pass


def _exit_code(argv: list[str]) -> tuple[int, None]:
    try:
        return int(cli.main(argv)), None
    except SystemExit as e:
        return (0 if e.code is None else int(e.code)), None


def test_top_level_help_advertises_supported_wrap_clis(
    capsys: pytest.CaptureFixture,
) -> None:
    code, _ = _exit_code(["--help"])
    assert code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert (
        "Codex (`codex exec --json`) and Claude (`stream-json`) structured streams"
        in out
    )
    assert "Phase 1: --cli codex" not in out


def test_dashboard_help_surface(capsys: pytest.CaptureFixture) -> None:
    code, _ = _exit_code(["dashboard", "--help"])
    assert code == 0
    out = capsys.readouterr().out
    assert "--store" in out and "--port" in out and "--access-log" in out
    assert "--host" not in out


def test_dashboard_rejects_host_option(
    store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """NFR-002(a): the alias has NO host surface at all — `--host` is an
    unknown option (usage exit 2), not a refused value."""
    code, _ = _exit_code(["--root", str(store_root), "dashboard",
                          "--host", "0.0.0.0", "--port", "0"])  # noqa: S104 — proving the option is REJECTED
    assert code == 2
    assert "--host" in capsys.readouterr().err


def test_serve_parser_unchanged(capsys: pytest.CaptureFixture) -> None:
    code, _ = _exit_code(["serve", "--help"])
    assert code == 0
    out = capsys.readouterr().out
    assert "--host" in out and "--port" in out and "--access-log" in out
    assert "--store" not in out


def test_bind_failure_exit2_both_spellings(
    store_root: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-010 (research D10; live WinError 10013 repro 2026-06-07): a
    bind OSError becomes exit 2 + an actionable message naming the
    spelling, the host:port, and the --port remedies.

    Raised via monkeypatch rather than a real second bind: HTTPServer
    sets SO_REUSEADDR, whose Windows semantics let it bind straight
    over a plain listener — a real-socket repro is not deterministic
    cross-platform, and the contract under test is OUR handling, not
    OS bind semantics."""
    from agenttalk import web as _web

    def boom(*a, **k):
        raise OSError("[WinError 10013] An attempt was made to access a "
                      "socket in a way forbidden by its access permissions")

    monkeypatch.setattr(_web, "make_server", boom)
    rc = cli.main(["--root", str(store_root), "serve", "--port", "8765"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "agenttalk serve: could not bind 127.0.0.1:8765" in err
    assert "--port 0" in err
    rc = cli.main(["--root", str(store_root), "dashboard", "--port", "8765"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "agenttalk dashboard: could not bind 127.0.0.1:8765" in err
    assert "--port 0" in err


def test_serve_nonloopback_host_still_exits2(
    store_root: Path, capsys: pytest.CaptureFixture,
) -> None:
    """The pre-0.17.0 ValueError path is untouched (and ordered before
    the new OSError handler)."""
    rc = cli.main(["--root", str(store_root), "serve",
                   "--host", "0.0.0.0", "--port", "0"])  # noqa: S104 — proving the host is REFUSED
    assert rc == 2
    err = capsys.readouterr().err
    assert "agenttalk serve:" in err and "loopback" in err


@pytest.mark.parametrize("actions, said", [
    ([], "agenttalk: serving read-only dashboard at "),
    (["--enable-actions"], "agenttalk: serving dashboard with actions switched on at "),
])
def test_serve_says_when_actions_are_switched_on(
    store_root: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch, actions: list, said: str,
) -> None:
    """#1277: with --enable-actions the page is not read-only, and the line must not say it is."""
    from agenttalk import web as _web
    monkeypatch.setattr(_web, "make_server", lambda *a, **k: _FakeServer())
    assert cli.main(["--root", str(store_root), "serve", "--port", "0", *actions]) == 0
    assert said + "http://127.0.0.1:" in capsys.readouterr().err


def test_dashboard_store_plumbing(
    tmp_path: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agenttalk import web as _web
    a = tmp_path / "proj-a"
    a.mkdir()
    Store(a).init(["alpha", "beta"])
    b = tmp_path / "proj-b"
    b.mkdir()
    Store(b).init(["lead", "dev"])
    captured: dict = {}

    def fake_make_server(store, host, port, *, quiet=True, extra=None,
                         enable_actions=False, enable_budget=False):
        captured.update(store=store, host=host, port=port,
                        extra=list(extra or []),
                        enable_actions=enable_actions)
        return _FakeServer()

    monkeypatch.setattr(_web, "make_server", fake_make_server)
    rc = cli.main(["dashboard", "--store", str(a), "--store", str(b),
                   "--port", "0"])
    assert rc == 0
    assert captured["host"] == "127.0.0.1"
    assert captured["enable_actions"] is False
    assert captured["store"].root == a.resolve()  # first --store is root[0]
    assert [d.store.root for d in captured["extra"]] == [b.resolve()]
    assert [d.label for d in captured["extra"]] == ["proj-b"]
    err = capsys.readouterr().err
    assert "obligation dashboard" in err
    assert "/dashboard" in err  # the alias lands on the hierarchy view


def test_dashboard_missing_store_warns_not_fatal(
    tmp_path: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Research D4: a --store path without .agenttalk WARNS and still
    becomes a (degraded) root — a viewer observes, it does not gate."""
    from agenttalk import web as _web
    good = tmp_path / "good"
    good.mkdir()
    Store(good).init(["alpha", "beta"])
    empty = tmp_path / "empty"
    empty.mkdir()
    captured: dict = {}

    def fake_make_server(store, host, port, *, quiet=True, extra=None,
                         enable_actions=False, enable_budget=False):
        captured.update(extra=list(extra or []), enable_actions=enable_actions)
        return _FakeServer()

    monkeypatch.setattr(_web, "make_server", fake_make_server)
    rc = cli.main(["dashboard", "--store", str(good), "--store", str(empty),
                   "--port", "0"])
    assert rc == 0
    err = capsys.readouterr().err
    assert "no .agenttalk store yet" in err
    assert str(empty.resolve()) in err
    # the missing store is still passed through as a root descriptor
    assert [d.store.root for d in captured["extra"]] == [empty.resolve()]


# ===================================== 0.18.0 (WP03): review-hardening CLI

def test_tail_shows_retired_history(tmp_path: Path, capsys) -> None:
    """FR-004: a retired identity's history prints in `tail` (known roster),
    not as TAIL INVALID."""
    root = _team_root(tmp_path, agents="lead,beta")
    assert _run(["send", "--from", "beta", "--to", "lead",
                 "-m", "HISTORY_FROM_BETA", "--quiet"], root) == 0
    assert _run(["roster", "retire", "beta"], root) == 0
    capsys.readouterr()
    # bounded timeout: --from-start replays existing messages on the first
    # scan, then the loop exits at the deadline. (timeout 0 means "forever".)
    assert _run(["tail", "--from-start", "--timeout", "1",
                 "--interval", "0.1"], root) == 0
    captured = capsys.readouterr()
    assert "HISTORY_FROM_BETA" in captured.out
    assert "INVALID" not in captured.out and "INVALID" not in captured.err


def _partial_broadcast(root: Path, bid: str, members) -> None:
    """Send a frozen-audience broadcast to only the FIRST member, leaving the
    rest 'missed' (audience_resolved names all)."""
    resolved = ",".join(members)
    _run(["send", "--from", "lead", "--to", members[0], "--kind", "question",
          "--meta", f"request_id={bid}", "--meta", f"broadcast_id={bid}",
          "--meta", "audience=all", "--meta", f"audience_resolved={resolved}",
          "-m", "status?", "--quiet"], root)


def test_resume_all_retired_exit0_json_parseable(tmp_path: Path, capsys) -> None:
    """FR-005: when every still-missing recipient is retired, resume resolves
    (exit 0) and `--json` stdout is a single parseable manifest with dropped."""
    root = _team_root(tmp_path, agents="lead,w1,w2")
    _partial_broadcast(root, "b-1", ["w1", "w2"])   # only w1 delivered
    assert _run(["roster", "retire", "w2"], root) == 0
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-1", "--json"], root)
    assert rc == 0
    out = capsys.readouterr().out
    manifest = json.loads(out)   # stdout must be ONLY JSON
    assert manifest["dropped"] == ["w2"]
    assert manifest["missed"] == []
    # no new copy was sent to the retired recipient
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]
    assert all(m["to"] != "w2" for m in msgs)


def test_resume_mixed_active_and_retired_json_parseable(tmp_path: Path, capsys) -> None:
    """FR-005: a mix of one active-missing + one retired recipient → the
    active copy is (re)sent, the retired one dropped, exit 0, and `--json`
    success stdout is a single parseable manifest carrying both."""
    root = _team_root(tmp_path, agents="lead,w1,w2,w3")
    _partial_broadcast(root, "b-mix", ["w1", "w2", "w3"])  # only w1 delivered
    assert _run(["roster", "retire", "w3"], root) == 0     # w2 active, w3 retired
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-mix", "--json"], root)
    assert rc == 0
    manifest = json.loads(capsys.readouterr().out)   # stdout must be ONLY JSON
    assert "w2" in manifest["delivered"]
    assert manifest["dropped"] == ["w3"]
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]
    assert any(m["to"] == "w2" and m["meta"].get("broadcast_id") == "b-mix"
               for m in msgs)
    assert all(m["to"] != "w3" for m in msgs)


def test_resume_active_recipient_present_completes(tmp_path: Path, capsys) -> None:
    """A still-active missing recipient is actually (re)sent on resume."""
    root = _team_root(tmp_path, agents="lead,w1,w2")
    _partial_broadcast(root, "b-2", ["w1", "w2"])   # w2 still missing + active
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-2"], root)
    assert rc == 0
    msgs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / ".agenttalk" / "messages").glob("*.json")]
    assert any(m["to"] == "w2" and m["meta"].get("broadcast_id") == "b-2"
               for m in msgs)


def test_resume_complete_batch_json_parseable(tmp_path: Path, capsys) -> None:
    """Fresh-eyes M1: `--resume --json` on an already-complete batch emits a
    single parseable manifest, not a human line."""
    root = _team_root(tmp_path, agents="lead,w1")
    # full single-recipient broadcast (audience_resolved == delivered)
    _run(["send", "--from", "lead", "--to", "w1", "--kind", "question",
          "--meta", "request_id=b-done", "--meta", "broadcast_id=b-done",
          "--meta", "audience=all", "--meta", "audience_resolved=w1",
          "-m", "q", "--quiet"], root)
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-done", "--json"], root)
    assert rc == 0
    manifest = json.loads(capsys.readouterr().out)   # stdout must be ONLY JSON
    assert manifest["delivered"] == ["w1"]
    assert manifest["missed"] == []


def _partial_task_broadcast(root: Path, bid: str, members) -> None:
    """A PARTIAL task-kind frozen-audience batch: a copy goes ONLY to the
    first member; ``audience_resolved`` names all (the rest are 'missed').
    Built via direct Store.send (CLI ``send --kind task`` is refused, and
    ``broadcast`` would send to everyone, so neither CLI path can make a
    partial task batch) - the opener copy's meta is copied from
    ``cmd_broadcast``'s own send loop (request_id/broadcast_id +
    audience_resolved + the per-member vendor map)."""
    s = Store(root)
    vendors = dict.fromkeys(members, "unverified")
    s.send(sender="lead", recipient=members[0], kind="task", body="do X",
           meta={
               "request_id": bid, "broadcast_id": bid,
               "audience": "all", "audience_kind": "all",
               "audience_resolved": ",".join(members),
               "batch_total": str(len(members)),
           }, _dispatch_vendors=vendors)


def test_resume_task_broadcast_retired_below_floor_is_dropped_not_blocking(
    tmp_path: Path, capsys,
) -> None:
    # #259 fix-round-1 F1: the resume version gate must look only at the
    # ACTIVE, still-missing recipients - NOT the whole frozen audience. A
    # retired below-floor member (w3) can never receive (store.send refuses
    # it; it is reported under `dropped`), so gating it would trap the
    # resume and strand the active missing copy (w2). Exit 0, w2 delivered,
    # w3 dropped.
    root = _team_root(tmp_path, agents="lead,w1,w2,w3")
    assert _run(["roster", "set-role", "lead", "lead"], root) == 0  # sole lead
    s = Store(root)
    s.write_health("w1", {"agenttalk_version": "0.94.0"})
    s.write_health("w2", {"agenttalk_version": "0.94.0"})
    s.write_health("w3", {"agenttalk_version": "0.87.0"})   # below the floor
    _partial_task_broadcast(root, "b-probe", ["w1", "w2", "w3"])  # only w1 sent
    assert _run(["roster", "retire", "w3"], root) == 0      # w2 active, w3 retired
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-probe", "--json"], root)
    assert rc == 0
    manifest = json.loads(capsys.readouterr().out)   # stdout must be ONLY JSON
    assert "w2" in manifest["delivered"]             # the active copy was sent
    assert manifest["dropped"] == ["w3"]             # the retired one, not blocking
    assert manifest["missed"] == []


def test_resume_task_broadcast_active_below_floor_missing_refused(
    tmp_path: Path, capsys,
) -> None:
    # #259 fix-round-1 F1 (the refusal side): a resume whose only ACTIVE,
    # still-missing member is below the floor is REFUSED - it would never
    # parse the task - and the error names it with its version. (This pins
    # the gate: it must still block a genuinely-below-floor ACTIVE recipient.)
    root = _team_root(tmp_path, agents="lead,w1,w2")
    assert _run(["roster", "set-role", "lead", "lead"], root) == 0  # sole lead
    s = Store(root)
    s.write_health("w1", {"agenttalk_version": "0.94.0"})
    s.write_health("w2", {"agenttalk_version": "0.87.0"})   # below the floor, ACTIVE
    _partial_task_broadcast(root, "b-ref", ["w1", "w2"])    # only w1 sent, w2 active-missing
    capsys.readouterr()
    _run_expect_exit(["broadcast", "--from", "lead", "--resume", "b-ref"], root, 2)
    err = capsys.readouterr().err
    assert "w2 (0.87.0)" in err
    assert "--force" in err


def test_resume_task_broadcast_complete_batch_below_floor_noop_exit0(
    tmp_path: Path, capsys,
) -> None:
    # #259 fix-round-1 F1 (the no-op side): an already-COMPLETE batch with a
    # below-floor member that already got its copy must resume as a no-op
    # (exit 0) - the `not missed` path is not version-gated at all.
    root = _team_root(tmp_path, agents="lead,w1")
    s = Store(root)
    s.write_health("w1", {"agenttalk_version": "0.87.0"})   # below the floor, but...
    _partial_task_broadcast(root, "b-done", ["w1"])         # ...already delivered
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-done", "--json"], root)
    assert rc == 0
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["delivered"] == ["w1"]
    assert manifest["missed"] == []


def test_resume_force_notice_printed_only_after_resume_actually_delivers(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#326 (work item send-output-after-durable-write): --resume's --force
    compatibility notice for a below-floor recipient used to print directly
    from inside check_task_dispatch, before this call's own fan-out loop ran
    - so even a resumed call that wrote NO new copy could still show it. It
    is now deferred, gated on whether THIS resume call durably wrote at
    least one copy (its own `existing` recipients from an earlier call never
    substitute for that)."""
    root = _team_root(tmp_path, agents="lead,w1,w2")
    assert _run(["roster", "set-role", "lead", "lead"], root) == 0
    s = Store(root)
    s.write_health("w1", {"agenttalk_version": "0.94.0"})
    s.write_health("w2", {"agenttalk_version": "0.87.0"})   # below the floor, ACTIVE
    _partial_task_broadcast(root, "b-force", ["w1", "w2"])  # only w1 sent

    def failing_send(self, **kwargs):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(Store, "send", failing_send)
    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-force", "--force"], root)
    assert rc == 5
    assert "--force;" not in capsys.readouterr().err
    monkeypatch.undo()

    capsys.readouterr()
    rc = _run(["broadcast", "--from", "lead", "--resume", "b-force", "--force"], root)
    assert rc == 0
    assert "--force; task kind unsupported by w2 (0.87.0)" in capsys.readouterr().err


def test_wait_warns_on_live_duplicate(tmp_path: Path, capsys,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """FR-007: `wait` warns when foreign_wait_pid reports a live duplicate;
    the warning never changes the exit code."""
    root = _team_root(tmp_path, agents="lead,beta")
    monkeypatch.setattr("agenttalk.store.Store.foreign_wait_pid",
                        lambda self, agent, pid, **kw: 4242)
    capsys.readouterr()
    # timeout 1 so the wait returns (exit 1, the documented wait-timeout)
    rc = _run(["wait", "--for", "lead", "--timeout", "1",
               "--heartbeat-interval", "0"], root)
    err = capsys.readouterr().err
    assert "another live process (PID 4242)" in err
    assert "one window per agent" in err.lower()
    assert rc == 1   # warning did NOT change the exit code


def test_wait_no_warning_when_no_duplicate(tmp_path: Path, capsys,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    root = _team_root(tmp_path, agents="lead,beta")
    monkeypatch.setattr("agenttalk.store.Store.foreign_wait_pid",
                        lambda self, agent, pid, **kw: None)
    capsys.readouterr()
    rc = _run(["wait", "--for", "lead", "--timeout", "1",
               "--heartbeat-interval", "0"], root)
    err = capsys.readouterr().err
    assert "another live process" not in err
    assert rc == 1


# --- 0.24.0: escalate lead-fallback (WP02, FR-001/002/003) ----------------

def _lead_team(tmp_path: Path) -> Path:
    Store(tmp_path).init(["alpha", "beta", "gamma"])
    return tmp_path


def test_escalate_falls_back_to_lead(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    Store(root).set_role("beta", "lead")
    rc = _run(["escalate", "--from", "alpha", "-m", "need a ruling"], root)
    out = capsys.readouterr()
    assert rc == 0
    assert "routing to the lead 'beta'" in out.err
    assert "request_id=esc-" in out.out


def test_escalate_no_liaison_no_lead_exits_2_with_both_remediations(
    tmp_path: Path, capsys,
) -> None:
    root = _lead_team(tmp_path)
    rc = _run(["escalate", "--from", "alpha", "-m", "x"], root)
    err = capsys.readouterr().err
    assert rc == 2
    assert "set-operator-facing" in err and "set-role" in err


def test_escalate_liaison_takes_precedence_over_lead(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    s = Store(root)
    s.set_operator_facing("gamma")
    s.set_role("beta", "lead")
    rc = _run(["escalate", "--from", "alpha", "-m", "x"], root)
    out = capsys.readouterr()
    assert rc == 0
    assert "routing to the lead" not in out.err  # liaison wins


def test_escalate_to_override_beats_lead(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    Store(root).set_role("beta", "lead")
    rc = _run(["escalate", "--from", "alpha", "--to", "gamma", "-m", "x"], root)
    assert rc == 0
    assert "routing to the lead" not in capsys.readouterr().err


def test_escalate_two_legacy_leads_exits_2(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    s = Store(root)
    cfg = s.load_config()
    cfg["roles"] = {"beta": "lead", "gamma": "lead"}
    s._write_config(cfg)
    rc = _run(["escalate", "--from", "alpha", "-m", "x"], root)
    assert rc == 2  # sole_lead() ambiguous -> None -> refuse


# --- 0.24.0: roster set-role demote/promote notice (WP02, FR-005) ---------

def test_roster_set_role_lead_prints_demote_promote(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    _run(["roster", "set-role", "alpha", "lead"], root)
    capsys.readouterr()
    rc = _run(["roster", "set-role", "beta", "lead"], root)
    out = capsys.readouterr().out
    assert rc == 0
    assert "demoted alpha, promoted beta to lead" in out


def test_roster_set_role_lead_idempotent_no_demote_line(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    _run(["roster", "set-role", "alpha", "lead"], root)
    capsys.readouterr()
    _run(["roster", "set-role", "alpha", "lead"], root)
    assert "demoted" not in capsys.readouterr().out


# --- 0.24.0: wake wk- correlation id (WP02, FR-010/011) -------------------

def test_send_wake_mints_wk_id(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "wake",
               "-m", "resume"], root)
    out = capsys.readouterr().out
    assert rc == 0
    assert "wk-" in out
    wake = [m for m in Store(root).valid_messages() if m.kind == "wake"][-1]
    assert (wake.meta or {}).get("request_id", "").startswith("wk-")


def test_send_wake_honors_explicit_request_id(tmp_path: Path) -> None:
    root = _lead_team(tmp_path)
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "wake",
               "--meta", "request_id=mine-123", "-m", "resume"], root)
    assert rc == 0
    wake = [m for m in Store(root).valid_messages() if m.kind == "wake"][-1]
    assert (wake.meta or {}).get("request_id") == "mine-123"


# --- 0.24.0: owed-inbound pre-send warning (WP02, FR-012/013/014) ---------

def test_send_warns_when_owing_peer_a_proposal(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    _run(["propose", "--from", "beta", "--to", "alpha", "-m", "a vs b"], root)
    capsys.readouterr()
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "note",
               "-m", "ping"], root)
    out = capsys.readouterr()
    assert rc == 0  # send still succeeds
    assert "you owe beta an open decision-request" in out.err
    assert "proposal pp-" in out.err


def test_send_no_warning_when_replying_same_request_id(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    _run(["propose", "--from", "beta", "--to", "alpha", "-m", "a vs b"], root)
    pp = [m for m in Store(root).valid_messages()
          if m.kind == "proposal"][-1].meta["request_id"]
    capsys.readouterr()
    _run(["send", "--from", "alpha", "--to", "beta", "--kind", "note",
          "--meta", f"request_id={pp}", "-m", "go with a"], root)
    assert "you owe" not in capsys.readouterr().err


def test_send_no_warning_for_non_decision_owed(tmp_path: Path, capsys) -> None:
    root = _lead_team(tmp_path)
    _run(["send", "--from", "beta", "--to", "alpha", "--kind", "question",
          "-m", "status?"], root)
    capsys.readouterr()
    _run(["send", "--from", "alpha", "--to", "beta", "--kind", "note",
          "-m", "hi"], root)
    assert "you owe" not in capsys.readouterr().err


def test_send_owed_warning_is_best_effort(tmp_path: Path, capsys, monkeypatch) -> None:
    root = _lead_team(tmp_path)

    def _boom(*a, **k):
        raise RuntimeError("derivation exploded")

    monkeypatch.setattr(cli.th, "derive_threads", _boom)
    rc = _run(["send", "--from", "alpha", "--to", "beta", "--kind", "note",
               "-m", "hi"], root)
    assert rc == 0  # the send is never disturbed by a derivation failure


def test_roster_add_with_role_lead_demotes_prior(tmp_path: Path) -> None:
    # review BLOCKING #1: the add path must honor at-most-one-lead too.
    root = _lead_team(tmp_path)
    _run(["roster", "set-role", "alpha", "lead"], root)
    _run(["roster", "add", "delta", "--role", "lead"], root)
    assert Store(root).sole_lead() == "delta"


# =========================== #156 increment 1: backup =======================

def test_backup_writes_snapshot_and_prints_manifest_path(
    store: Store, store_root: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(tmp_path / "recovery"))
    rc = _run(["backup"], store_root)
    assert rc == 0
    out = capsys.readouterr().out
    assert "agenttalk: backup written to" in out
    assert "manifest:" in out
    assert "hash:" in out


def test_backup_json_output_is_machine_readable(
    store: Store, store_root: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(tmp_path / "recovery"))
    rc = _run(["backup", "--json"], store_root)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project_id"] == store.project_id()
    assert Path(payload["manifest_path"]).is_file()
    assert payload["file_count"] > 0


def test_backup_refuses_uninitialized_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setenv("AGENTTALK_RECOVERY_DIR", str(tmp_path / "recovery"))
    empty_root = tmp_path / "never-initialized"
    empty_root.mkdir()
    _run_expect_exit(["backup"], empty_root, 2)

@pytest.mark.parametrize("signing", [False, True])
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("home_style", ["windows", "unix"])
def test_870_status_hides_personal_paths_and_recovers(tmp_path, capsys, monkeypatch, signing, as_json, home_style):
    import copy

    home = tmp_path / ("Users" if home_style == "windows" else "home") / "invented-login"
    # LOCALAPPDATA is a Windows folder: status reads it only on Windows, so off Windows the
    # path holds no login and is expected to stay as it is.
    local_owner = "invented-login" if os.name == "nt" else "shared"
    local = tmp_path / "outside" / local_owner / "appdata"
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert cli.main(["init", "--path", str(tmp_path / "store"), "--agents", "alpha"]) == 0
    capsys.readouterr()
    pid = "invented-project-id"
    path = str(home / "some" / "file")
    alt = path.replace("\\", "/")
    local_path = str(local / "file")
    payload = {
        "root": str(home / "project"), "session_id": "session", "project_id": pid,
        "signing_enforced": signing, "message_count": 0, "invalid_messages": [{"id": "bad", "reason": path}],
        "agents": [], "warnings": [alt, local_path], "lead_chat": {"request_id": "req", "detail": path},
        "powershell_host": {"status": "ok", "edition": "Core", "version": {"major": 7}, "age_seconds": 1,
                            "path": path, "identity": {"final_path": path}, "project_id": pid,
                            "warning": local_path, "future": path},
    }
    if signing:
        payload["hmac_key"] = {"path": str(home / pid), "exists": True, "readable": True,
                               "mode_warning": path, "in_project_dir": False}
    monkeypatch.setattr(cli, "_gather_status", lambda store: copy.deepcopy(payload))
    monkeypatch.setattr(Store, "legacy_config_project_id", lambda self: pid)
    args = ["--root", str(tmp_path / "store"), "status", *(["--json"] if as_json else [])]
    assert cli.main(args) == 0
    default = capsys.readouterr().out
    assert "invented-login" not in default and pid not in default
    assert "<home>" in default
    assert ("<localappdata>" in default) is (os.name == "nt")
    if as_json:
        data = json.loads(default)
        assert "root" not in data and "project_id" not in data
        assert set(data["powershell_host"]) == {"status", "edition", "version", "age_seconds", "warning"}
        assert data["lead_chat"]["detail"].startswith("<home>")
        if signing:
            assert "path" not in data["hmac_key"]
    else:
        assert "root:       (hidden; add --show-personal" in default
        assert "legacy project_id = (hidden; add --show-personal)" in default
        if signing:
            assert "path hidden; add --show-personal" in default
    assert cli.main(args + ["--show-personal"]) == 0
    shown = capsys.readouterr().out
    if as_json:
        assert shown == json.dumps(payload, indent=2) + "\n"
    else:
        lines = [f"root:       {payload['root']}", "session_id: session", "agents:     ", "messages:   0",
                 "operator:   0 operator question(s) pending", f"powershell: OK {path}",
                 f"  warning:  {local_path}"]
        if signing:
            lines.extend([f"hmac:       enforced · key PROBLEM ({payload['hmac_key']['path']})",
                          f"  warning:  {path}"])
        lines.extend(["hmac:       NOTE: legacy fields in config.json are IGNORED",
                      "            (enforcement is anchored to the per-user key file at the",
                      "             PATH-DERIVED project_id, not to anything in config.json).",
                      f"            legacy project_id = {pid}",
                      "INVALID:    1 message failed schema/roster validation "
                      "(see `agenttalk status --json` for details under invalid_messages[]; "
                      "`agenttalk prune --invalid --dry-run` to inspect)",
                      f"WARN:       {alt}", f"WARN:       {local_path}"])
        assert shown == "\n".join(lines) + "\n"


@pytest.mark.parametrize("command", ["status", "capacity"])
def test_870_old_option_rejected(command, capsys, tmp_path):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--root", str(tmp_path), command, "--show-account"])
    assert exc.value.code == 2
    capsys.readouterr()


def test_870_web_status_keeps_project_and_key_values(tmp_path):
    from agenttalk import signing, web

    store = Store(tmp_path)
    store.init(["alpha"])
    data = web.status_payload(store)
    assert data["project_root"] == str(store.root)
    assert data["project_id"] == store.project_id()
    assert data["hmac_key"]["path"] == signing.inspect_key(store.project_id(), store.root).to_dict()["path"]


@pytest.mark.parametrize("platform,home,local,sample,expected", [
    ("nt", r"C:\Users\Invented-Login", r"C:\Users\Invented-Login\AppData\Local",
     "c:/users/invented-login/AppData/Local/file", "<home>/AppData/Local/file"),
    ("nt", r"C:\Users\Invented-Login", r"D:\private\Invented-Login",
     r"d:/PRIVATE/invented-login/file", "<localappdata>/file"),
    ("posix", "/home/invented-login", "", "/home/invented-login/file", "<home>/file"),
])
def test_870_redaction_platform_paths(monkeypatch, platform, home, local, sample, expected):
    with monkeypatch.context() as patch:
        patch.setattr(cli.os, "name", platform)
        patch.setattr(cli.os.path, "expanduser", lambda _: home)
        patch.setenv("LOCALAPPDATA", local)
        result = cli._status_redact_home(sample)
    assert result == expected


@pytest.mark.parametrize("signing", [False, True])
@pytest.mark.parametrize("as_json", [False, True])
def test_870_real_store_under_home(tmp_path, monkeypatch, capsys, signing, as_json):
    from agenttalk import signing as signing_module

    home = tmp_path / "invented-login"
    root = home / "project"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    assert cli.main(["init", "--path", str(root), "--agents", "alpha"]) == 0
    store = Store(root)
    pid = store.project_id()
    if signing:
        signing_module.init_key(pid)
    capsys.readouterr()
    args = ["--root", str(root), "status", *(["--json"] if as_json else [])]
    assert cli.main(args) == 0
    hidden = capsys.readouterr().out
    assert "invented-login" not in hidden and pid not in hidden
    assert cli.main(args + ["--show-personal"]) == 0
    shown = capsys.readouterr().out
    assert "invented-login" in shown
    if as_json:
        assert json.loads(shown)["project_id"] == pid
    elif signing:
        assert pid in shown


def test_870_r1_damaged_key_hides_project_id(tmp_path, monkeypatch, capsys):
    from agenttalk import signing

    home = tmp_path / "invented-login"
    root = home / "project"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    assert cli.main(["init", "--path", str(root), "--agents", "alpha"]) == 0
    store = Store(root)
    pid = store.project_id()
    key = signing.init_key(pid)
    key.write_text("not-a-hex-key", encoding="utf-8")
    capsys.readouterr()
    args = ["--root", str(root), "status", "--json"]
    assert cli.main(args) == 0
    default = capsys.readouterr().out
    assert pid not in default
    assert "<project_id>" in json.loads(default)["hmac_key"]["key_error"]
    assert cli.main(args + ["--show-personal"]) == 0
    assert pid in json.loads(capsys.readouterr().out)["hmac_key"]["key_error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX key permissions")
@pytest.mark.parametrize("as_json", [False, True])
def test_870_r1_key_mode_warning_hides_project_id(tmp_path, monkeypatch, capsys, as_json):
    from agenttalk import signing

    home = tmp_path / "invented-login"
    root = home / "project"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    assert cli.main(["init", "--path", str(root), "--agents", "alpha"]) == 0
    pid = Store(root).project_id()
    key = signing.init_key(pid)
    key.chmod(0o644)
    capsys.readouterr()
    args = ["--root", str(root), "status", *(["--json"] if as_json else [])]
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert pid not in output and "<project_id>" in output
    assert cli.main(args + ["--show-personal"]) == 0
    assert pid in capsys.readouterr().out


@pytest.mark.parametrize("as_json", [False, True])
def test_870_r1_exception_paths_hidden(tmp_path, monkeypatch, capsys, as_json):
    home = tmp_path / "invented-login"
    root = tmp_path / "project"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert cli.main(["init", "--path", str(root), "--agents", "alpha"]) == 0
    capsys.readouterr()
    original = cli._gather_status
    detail = str(PermissionError(13, "invented failure", str(home / "secret.txt")))

    def gather(store):
        data = original(store)
        data["warnings"].append(detail)
        data["powershell_host"] = {"status": "error", "warning": detail}
        return data

    monkeypatch.setattr(cli, "_gather_status", gather)
    args = ["--root", str(root), "status", *(["--json"] if as_json else [])]
    assert cli.main(args) == 0
    default = capsys.readouterr().out
    assert "invented-login" not in default
    if as_json:
        data = json.loads(default)
        assert "<home>" in data["warnings"][-1]
        assert "<home>" in data["powershell_host"]["warning"]
    else:
        assert default.count("<home>") == 2
    assert cli.main(args + ["--show-personal"]) == 0
    assert "invented-login" in capsys.readouterr().out


@pytest.mark.parametrize("platform,home,root,sample,expected", [
    ("nt", r"C:\Users\invented-login", None, r"C:\Users\invented-login2\file",
     r"C:\Users\invented-login2\file"),
    ("nt", r"C:\Users\invented-login", None, r"C:\Users\invented-login.old\file",
     r"C:\Users\invented-login.old\file"),
    ("nt", r"C:\Users\invented-login", None, r"C:\Users\invented-loginX\file",
     r"C:\Users\invented-loginX\file"),
    ("nt", "C:\\", None, r"C:\Windows\file and D:\C:\x", r"C:\Windows\file and D:\C:\x"),
    ("nt", "\\\\", None, "abc", "abc"),
    ("nt", r"C:\Users\invented-login", None, r"under C:\Users\invented-login.", "under <home>."),
    ("nt", r"C:\Users\invented-login", None, r"under C:\Users\invented-login, then D:", "under <home>, then D:"),
    ("nt", r"C:\Users\invented-login", None, r"(home C:\Users\invented-login)", "(home <home>)"),
    ("nt", r"C:\Users\invented-login", None, r"C:\Users\invented-login: access denied", "<home>: access denied"),
    ("nt", r"C:\Users\invented-login", None, r"C:\Users\invented-login; retry", "<home>; retry"),
    ("nt", r"C:\Users\invented-login", r"D:\invented-login-work", r"(D:\invented-login-work)", "(<root>)"),
    ("posix", "/home/invented-login", None, "under /home/invented-login.", "under <home>."),
])
def test_870_r1_home_boundary_and_root(monkeypatch, platform, home, root, sample, expected):
    with monkeypatch.context() as patch:
        patch.setattr(cli.os, "name", platform)
        patch.setattr(cli.os.path, "expanduser", lambda _: home)
        patch.delenv("LOCALAPPDATA", raising=False)
        result = cli._status_redact_home(sample, root=root)
    assert result == expected


def test_870_r2_root_home_keeps_local_and_project(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(cli.os, "name", "nt")
        patch.setattr(cli.os.path, "expanduser", lambda _: "C:\\")
        patch.setenv("USERPROFILE", "C:\\")
        patch.setenv("LOCALAPPDATA", r"C:\Users\invented-login\AppData\Local")
        result = cli._status_redact_home(
            r"C:\Users\invented-login\AppData\Local\file and C:\project\file",
            root=r"C:\project",
        )
    assert result == r"<localappdata>\file and <root>\file"


@pytest.mark.parametrize("as_json", [False, True])
def test_870_r1_project_root_outside_home_hidden(tmp_path, monkeypatch, capsys, as_json):
    home = tmp_path / "invented-home"
    root = tmp_path / "outside-project"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    assert cli.main(["init", "--path", str(root), "--agents", "alpha"]) == 0
    capsys.readouterr()
    original = cli._gather_status

    def gather(store):
        data = original(store)
        data["warnings"].append(str(root / "file"))
        return data

    monkeypatch.setattr(cli, "_gather_status", gather)
    args = ["--root", str(root), "status", *(["--json"] if as_json else [])]
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "<root>" in output
    if as_json:
        assert "<root>" in json.loads(output)["warnings"][-1]
    else:
        assert str(root) not in output
    assert cli.main(args + ["--show-personal"]) == 0
    output = capsys.readouterr().out
    assert str(root) in (json.loads(output)["warnings"][-1] if as_json else output)


def test_status_a_cursor_file_that_is_not_utf_8_does_not_stop_and_is_a_sign_of_running(
    store: Store, store_root: Path, capsys: pytest.CaptureFixture
) -> None:
    (store.state_dir / "beta.cursor").write_bytes(b"\xff\xfe")
    store.send(sender="alpha", recipient="beta", body="one", kind="message")

    warnings, out = _beta_warnings(store, store_root, capsys)

    assert _unsure(warnings, store.cursor_unknown("beta")[1]) and "Possible causes" not in out
