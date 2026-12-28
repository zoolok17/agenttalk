import json
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import supervisor as sup
from agenttalk import wrapper_runtime as runtime
from agenttalk.store import Store


@pytest.mark.parametrize("hot_add", [False, True])
@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize("heartbeat", ["missing", "old", "fresh", "unreadable"])
def test_first_start_decision_table(hot_add, protected, started, heartbeat):
    name = "invented"
    cfg = {"agents": {name: {"auto_restart": True, "activity_hook": True}}, "launch_grace_seconds": 120}
    row = {
        "protected": protected,
        "heartbeat_evidence": heartbeat,
        "heartbeat_stale": heartbeat != "fresh",
        "heartbeat_age_seconds": 999 if heartbeat == "old" else None,
    }
    row["wrapper_runtime"] = {"status": "absent", "error": "missing"}
    if heartbeat == "old":
        row["heartbeat_evidence"] = "observed"
    if heartbeat == "fresh":
        row.update(heartbeat_evidence="observed", heartbeat_age_seconds=1)
    report = {"agents": {name: row}}
    state = {"agents": {name: {"last_launch_epoch": 1, "launched": True}} if started else {}}
    if hot_add:
        state["agents"]["other"] = {"launched": True}
    plan = sup.plan_actions(report, state, cfg, now_epoch=1000, snapshot=[])["agents"][name]
    if heartbeat == "missing" and not started and not protected:
        assert plan["state"] == "LAUNCHING"
        assert plan["reason"] == "first start"
        assert plan["action"] == sup.RELAUNCH
        assert plan["next_state"].get("restart_budget_relaunches", []) == []
        assert plan["next_state"]["consecutive_fails"] == 0
        assert plan["next_state"]["launch_grace_until"] == 1120
        event = json.dumps(sup._decision_event(name, plan, now_epoch=1000)).lower()
        assert not any(word in event for word in ("stuck", "dead", "stop", "restart"))
    elif started and heartbeat == "missing" and not protected:
        assert plan["action"] == sup.STUCK_RECOVER
    elif heartbeat == "missing" and not started and protected:
        assert plan["action"] == sup.WARN_ONLY
        assert plan["state"] == "LAUNCHING"
        assert plan["reason"] == "not started yet"
    elif heartbeat == "fresh":
        assert plan["action"] == sup.NONE
    elif heartbeat == "unreadable":
        assert plan["action"] == sup.NONE
        assert plan["state"] == "HEARTBEAT_UNREADABLE"
    elif heartbeat == "old":
        assert plan["action"] == (sup.WARN_ONLY if protected else sup.STUCK_RECOVER)


def test_first_attempt_followed_by_failed_readiness_counts_as_recovery():
    cfg = {"agents": {"invented": {"auto_restart": True, "activity_hook": True}}, "launch_grace_seconds": 120}
    report = {
        "agents": {
            "invented": {
                "heartbeat_evidence": "missing",
                "heartbeat_stale": True,
                "wrapper_runtime": {"status": "absent", "error": "missing"},
            }
        }
    }
    first = sup.plan_actions(report, {"agents": {}}, cfg, now_epoch=1000, snapshot=[])["agents"]["invented"]
    assert first["reason"] == "first start"
    second = sup.plan_actions(report, {"agents": {"invented": first["next_state"]}}, cfg, now_epoch=1121, snapshot=[])[
        "agents"
    ]["invented"]
    assert second["action"] == sup.STUCK_RECOVER
    assert second["next_state"]["restart_budget_relaunches"] == [1121]


@pytest.mark.parametrize("status", ["invalid", "valid"])
def test_existing_run_record_is_not_first_start(status):
    cfg = {"agents": {"invented": {"auto_restart": True, "activity_hook": True}}}
    report = {
        "agents": {
            "invented": {
                "heartbeat_evidence": "missing",
                "heartbeat_stale": True,
                "wrapper_runtime": {"status": status, "error": "unreadable"},
            }
        }
    }
    plan = sup.plan_actions(report, {"agents": {}}, cfg, now_epoch=1000, snapshot=[])["agents"]["invented"]
    assert plan["action"] == sup.STUCK_RECOVER
    assert plan["state"] == "STUCK_OR_DEAD"


def test_record_file_missing_and_malformed_are_distinct(tmp_path):
    absent = runtime.read_runtime(tmp_path, "invented", now_epoch=1000)
    assert absent == {"status": "absent", "error": "missing"}
    path = runtime.runtime_path(tmp_path, "invented")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    assert runtime.read_runtime(tmp_path, "invented", now_epoch=1000)["status"] == "invalid"


def test_wrapped_absent_record_remains_unstarted_without_changing_launch_action():
    cfg = {"agents": {"invented": {"auto_restart": True, "wrapped": True}}}
    report = {
        "agents": {
            "invented": {
                "heartbeat_evidence": "missing",
                "heartbeat_stale": True,
                "wrapper_runtime": {"status": "absent", "error": "missing"},
            }
        }
    }
    plan = sup.plan_actions(report, {"agents": {}}, cfg, now_epoch=1000, snapshot=[])["agents"]["invented"]
    assert plan["action"] == sup.NONE
    assert plan["state"] == "LAUNCHING"
    assert plan["reason"] == "not started yet"


def test_first_start_event_file_has_no_recovery_words(tmp_path):
    store = Store(tmp_path)
    store.init(["invented"])
    cfg = {"agents": {"invented": {"auto_restart": True, "activity_hook": True}}}
    report = {
        "agents": {
            "invented": {
                "heartbeat_evidence": "missing",
                "heartbeat_stale": True,
                "wrapper_runtime": {"status": "absent", "error": "missing"},
            }
        }
    }
    plan = sup.plan_actions(report, {"agents": {}}, cfg, now_epoch=1000, snapshot=[])["agents"]["invented"]
    sup.append_supervisor_events(store, [sup._decision_event("invented", plan, now_epoch=1000)])
    contents = sup.supervisor_events_path(store).read_text(encoding="utf-8").lower()
    assert not any(word in contents for word in ("stuck", "dead", "stop", "restart"))


def test_refused_first_launch_uses_existing_backoff_schedule():
    cfg = {
        "agents": {"invented": {"auto_restart": True, "activity_hook": True}},
        "backoff": {"base_seconds": 30, "cap_seconds": 900, "reset_after_seconds": 180},
    }
    report = {
        "agents": {
            "invented": {
                "heartbeat_evidence": "missing",
                "heartbeat_stale": True,
                "wrapper_runtime": {"status": "absent", "error": "missing"},
            }
        }
    }
    state = {"agents": {}}
    actions = []
    for now in (1000, 1030, 1060, 1090, 1200):
        decision = sup.plan_actions(report, state, cfg, now_epoch=now, snapshot=[])["agents"]["invented"]
        actions.append(decision["action"])
        if now == 1000:
            assert decision["next_state"]["consecutive_fails"] == 0
            assert decision["barrier_state"]["consecutive_fails"] == 1
            assert decision["barrier_state"]["backoff_next_epoch"] == 1030
        state["agents"]["invented"] = decision.get("barrier_state", decision["next_state"])
    assert actions == [sup.RELAUNCH, sup.STUCK_RECOVER, sup.BACKOFF_WAIT, sup.STUCK_RECOVER, sup.BACKOFF_WAIT]


@pytest.mark.parametrize("content", ['{"state":"crashed_or_exited"}', "{broken"])
def test_existing_health_file_is_not_treated_as_first_start(tmp_path, content):
    store = Store(tmp_path)
    store.init(["invented"])
    store.health_path("invented").write_text(content, encoding="utf-8")
    cfg = {"agents": {"invented": {"auto_restart": True, "activity_hook": True}}}
    report = sup.build_report(store, now_epoch=1000, supervisor_config=cfg, state={})
    plan = sup.plan_actions(report, {}, cfg, now_epoch=1000, snapshot=[])["agents"]["invented"]
    assert plan["action"] == sup.STUCK_RECOVER
    assert plan["state"] == "STUCK_OR_DEAD"


def test_unreadable_health_file_is_not_treated_as_first_start(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["invented"])
    health_path = store.health_path("invented")
    original_stat = Path.stat

    def stat(path, *args, **kwargs):
        if path == health_path:
            raise PermissionError("unreadable health record")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    cfg = {"agents": {"invented": {"auto_restart": True, "activity_hook": True}}}
    report = sup.build_report(store, now_epoch=1000, supervisor_config=cfg, state={})
    plan = sup.plan_actions(report, {}, cfg, now_epoch=1000, snapshot=[])["agents"]["invented"]
    assert plan["action"] == sup.STUCK_RECOVER
    assert plan["state"] == "STUCK_OR_DEAD"


def test_plan_command_reports_first_start_without_an_activity_hook(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["invented"])
    config = {"root": str(tmp_path), "agents": {"invented": {"auto_restart": True, "cli": "codex"}}}
    (store.dir / "supervisor.json").write_text(json.dumps(config), encoding="utf-8")
    state = store.dir / "supervisor-state.json"
    state.write_text(json.dumps({"agents": {"invented": {}}}), encoding="utf-8")
    snapshot = store.dir / "supervisor-snapshot.json"
    snapshot.write_text("[]", encoding="utf-8")
    assert (
        cli.main(
            [
                "--root",
                str(tmp_path),
                "supervise",
                "--plan",
                "--state-file",
                str(state),
                "--snapshot-file",
                str(snapshot),
                "--now",
                "1000",
            ]
        )
        == 0
    )
    plan = json.loads(capsys.readouterr().out)["agents"]["invented"]
    assert (plan["action"], plan["state"], plan["reason"]) == (sup.SUSPECT_WARN, "LAUNCHING", "not started yet")
