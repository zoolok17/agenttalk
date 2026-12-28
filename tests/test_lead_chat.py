from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agenttalk import cli, doctor, health as hm, intents, supervisor as sup, web
from agenttalk.store import Store


def _store(tmp_path: Path) -> Store:
    s = Store(tmp_path)
    s.init(["lead", "dev", "reviewer"])
    s.set_role("lead", "lead")
    s.set_role("dev", "developer")
    s.set_role("reviewer", "reviewer")
    s.set_group("reviewers", ["reviewer"])
    return s


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _available(store: Store, agent: str = "lead") -> None:
    ts = _now_iso()
    store.write_heartbeat(agent)
    store.write_health(agent, hm.build_snapshot(
        agent=agent,
        cli="codex",
        mode="wrapper-loop",
        state=hm.STATE_IDLE_WAITING,
        updated_at=ts,
        since=ts,
        last_progress_at=ts,
        reason_code=hm.STATE_IDLE_WAITING,
    ))


def _stale_heartbeat(store: Store, agent: str = "lead") -> None:
    old = datetime.now(timezone.utc) - timedelta(seconds=300)
    (store.state_dir / f"{agent}.heartbeat").write_text(
        old.isoformat().replace("+00:00", "Z"), encoding="utf-8")


def _heartbeat_at(store: Store, agent: str, epoch: float) -> None:
    value = datetime.fromtimestamp(epoch, timezone.utc)
    (store.state_dir / f"{agent}.heartbeat").write_text(
        value.isoformat().replace("+00:00", "Z"), encoding="utf-8")


def _lead_question(
    store: Store, rid: str = "esc-choice", *, sender: str = "lead"
) -> None:
    store.send(
        sender=sender,
        recipient="operator",
        kind="question",
        subject="operator input needed",
        body="body visible in lead chat only",
        meta={
            "request_id": rid,
            "needs_operator": "true",
            "attention": {
                "decision": "Choose release path",
                "recommendation": "ship the narrow fix",
                "priority": "urgent",
                "options": ["ship", "hold"],
            },
        },
    )


def _session(base: str) -> str:
    with urllib.request.urlopen(f"{base}/api/session", timeout=5) as resp:  # noqa: S310
        assert resp.status == 200
        return json.loads(resp.read())["csrf_token"]


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310
        assert resp.status == 200
        return json.loads(resp.read())


def _post_lead_chat(base: str, token: str, payload: dict) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310
        f"{base}/api/lead-chat",
        method="POST",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-CSRF-Token": token,
            "Origin": base,
        },
    )
    with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310
        assert resp.status == 202
        return json.loads(resp.read())


@pytest.mark.parametrize("path,payload", [
    ("/api/lead-chat", {"to_request": "esc-choice", "body": "keep this draft"}),
    ("/api/intent", {"kind": "answer_escalation", "payload": {
        "to_request": "esc-choice", "body": "keep this draft"}}),
])
def test_old_page_answer_requests_reload(tmp_path, path, payload):
    store = _store(tmp_path)
    _available(store)
    _lead_question(store)
    srv, _, base = web.serve_in_thread(store, port=0, enable_actions=True)
    try:
        token = _session(base)
        req = urllib.request.Request(  # noqa: S310
            base + path, method="POST", data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "X-CSRF-Token": token, "Origin": base},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=5)  # noqa: S310
        assert exc.value.code == 400
        result = json.loads(exc.value.read())
        assert result["error"] == "question_required"
        assert "reload" in result["detail"].lower()
    finally:
        srv.shutdown()
        srv.server_close()


def test_operator_identity_has_no_fallback_and_stable_lc_request_id(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)

    assert s.operator_identity(lead="lead") == "operator"
    rid = s.lead_chat_request_id(operator="operator", lead="lead")
    assert rid.startswith("lc-")
    assert rid == s.lead_chat_request_id(operator="operator", lead="lead")

    cfg = s.load_config()
    cfg["session_id"] = "20260705T190000-ABCDZ"
    s._write_config(cfg)
    assert s.lead_chat_request_id(operator="operator", lead="lead") != rid

    cfg["roles"] = {"lead": "developer", "dev": "developer", "reviewer": "reviewer"}
    cfg.pop("operator_identity", None)
    s._write_config(cfg)
    with pytest.raises(ValueError, match="operator_identity is not configured"):
        s.operator_identity()

    cfg["operator_identity"] = "dev"
    s._write_config(cfg)
    with pytest.raises(ValueError, match="not a reserved bus principal"):
        s.operator_identity()

    cfg["operator_identity"] = "operator"
    s._write_config(cfg)
    with pytest.raises(ValueError, match="must not equal the lead"):
        s.operator_identity(lead="operator")


def test_operator_identity_backfills_upgraded_operator_facing_store(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    s.set_operator_facing("lead")
    cfg = s.load_config()
    cfg.pop("operator_identity", None)
    s._write_config(cfg)

    assert s.operator_identity(lead="lead") == "operator"
    assert s.lead_chat_identities() == ("operator", "lead")


def test_operator_identity_backfills_upgraded_sole_lead_store(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    cfg = s.load_config()
    cfg.pop("operator_facing", None)
    cfg.pop("operator_identity", None)
    s._write_config(cfg)

    assert s.operator_identity(lead="lead") == "operator"
    assert s.lead_chat_identities() == ("operator", "lead")


def test_operator_identity_does_not_backfill_ambiguous_sole_lead_store(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    cfg = s.load_config()
    cfg.pop("operator_facing", None)
    cfg.pop("operator_identity", None)
    cfg["roles"]["dev"] = "LeAd"
    s._write_config(cfg)

    with pytest.raises(ValueError, match="operator_identity is not configured"):
        s.operator_identity()
    with pytest.raises(ValueError, match="lead chat needs"):
        s.lead_chat_identities()


def test_lead_chat_request_id_is_shared_by_cli_and_endpoint(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    s = _store(tmp_path)
    _available(s)
    expected = s.lead_chat_request_id(operator="operator", lead="lead")

    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["lead_chat"]["request_id"] == expected

    got = web.build_lead_chat(web.RootDescriptor(store=s, label="root"))
    assert got["request_id"] == expected


def test_lead_chat_intent_schema_is_body_only() -> None:
    assert intents.validate_intent("lead_chat_send", {"body": "hello"}) == []
    assert intents.validate_intent("lead_chat_send", {"body": "hello", "to": "lead"})
    assert intents.validate_intent("lead_chat_send", {"subject": "x"})


def test_queued_lead_chat_send_never_authorizes_operator_sender(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    _available(s)
    with pytest.raises(ValueError, match="reserved bus principal"):
        s.send(sender="operator", recipient="lead", body="spoofed")
    rec = s.write_intent(
        "lead_chat_send",
        {"body": "agent forged"},
        origin={"source": "agent", "from": "dev"},
    )

    summary = intents.drain_intents(s, pid=123, max_per_tick=1)

    assert summary["denied"] == 1
    stored = s.read_intent(rec["intent_id"])
    assert stored["state"] == Store.INTENT_DENIED
    assert stored["code"] == "lead_chat_send_not_queue_authorized"
    assert not [
        m for m in s.valid_messages()
        if m.sender == "operator" and m.body == "agent forged"
    ]


def test_lead_chat_stable_meta_shape_is_exact(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    stable = intents.lead_chat_stable_meta(
        s, operator="operator", lead="lead")

    assert set(stable) == {
        "request_id",
        "lead_chat",
        "operator_identity",
        "operator_facing_lead",
    }
    assert stable == {
        "request_id": s.lead_chat_request_id(operator="operator", lead="lead"),
        "lead_chat": "true",
        "operator_identity": "operator",
        "operator_facing_lead": "lead",
    }


def test_lead_chat_liveness_requires_fresh_heartbeat_and_allows_current_lead(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    now = _now_iso()
    s.write_health("lead", hm.build_snapshot(
        agent="lead",
        cli="codex",
        mode="wrapper-loop",
        state=hm.STATE_IDLE_WAITING,
        updated_at=now,
        since=now,
        last_progress_at=now,
        reason_code=hm.STATE_IDLE_WAITING,
    ))
    missing = s.lead_chat_liveness(lead="lead")
    assert missing["available"] is False
    assert missing["code"] == "lead_unavailable"
    assert missing["reason"] == "lead heartbeat is missing"

    s.write_heartbeat("lead")
    s.write_health("lead", hm.build_snapshot(
        agent="lead",
        cli="codex",
        mode="manual",
        state=hm.STATE_IDLE_WAITING,
        updated_at=now,
        since=now,
        last_progress_at=now,
        reason_code=hm.STATE_IDLE_WAITING,
    ))
    unwrapped = s.lead_chat_liveness(lead="lead")
    assert unwrapped["available"] is True
    assert unwrapped["status"] == "idle"
    assert unwrapped["code"] == "unwrapped_live"

    s.write_heartbeat("dev")
    s.write_health("dev", hm.build_snapshot(
        agent="dev",
        cli="codex",
        mode="manual",
        state=hm.STATE_IDLE_WAITING,
        updated_at=now,
        since=now,
        last_progress_at=now,
        reason_code=hm.STATE_IDLE_WAITING,
    ))
    non_lead_unwrapped = s.lead_chat_liveness(lead="dev")
    assert non_lead_unwrapped["available"] is False
    assert non_lead_unwrapped["code"] == "lead_unwrapped"

    _stale_heartbeat(s)
    s.write_health("lead", hm.build_snapshot(
        agent="lead",
        cli="codex",
        mode="wrapper-loop",
        state=hm.STATE_IDLE_WAITING,
        updated_at=now,
        since=now,
        last_progress_at=now,
        reason_code=hm.STATE_IDLE_WAITING,
    ))
    stale = s.lead_chat_liveness(lead="lead", heartbeat_stale_after=60)
    assert stale["available"] is False
    assert stale["code"] == "lead_unavailable"
    assert stale["reason"] == "lead heartbeat is stale"


def test_lead_chat_liveness_allows_fresh_heartbeat_without_health_for_current_lead(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    s.set_operator_facing("lead")
    s.write_heartbeat("lead")

    live = s.lead_chat_liveness(lead="lead")

    assert live["available"] is True
    assert live["status"] == "idle"
    assert live["code"] == "unwrapped_live"
    assert live["reason"] == "lead heartbeat is fresh"


def test_lead_chat_liveness_bounds_future_heartbeat_skew(tmp_path: Path) -> None:
    store = _store(tmp_path)
    now = 1_000_000.0

    _heartbeat_at(
        store,
        "lead",
        now + hm.DEFAULT_HEARTBEAT_SKEW_SECONDS + 1.0,
    )
    future = store.lead_chat_liveness(lead="lead", now_epoch=now)
    assert future["available"] is False
    assert future["code"] == "lead_unavailable"
    assert future["heartbeat_age_seconds"] is None

    _heartbeat_at(store, "lead", now + hm.DEFAULT_HEARTBEAT_SKEW_SECONDS)
    within_skew = store.lead_chat_liveness(lead="lead", now_epoch=now)
    assert within_skew["available"] is True
    assert within_skew["heartbeat_age_seconds"] == 0.0


def test_queued_operator_answer_never_authorizes_operator_sender(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    _available(s)
    _lead_question(s, "esc-choice")
    rec = s.write_intent(
        "answer_escalation",
        {"to_request": "esc-choice", "body": "agent forged"},
        origin={"source": "web-lead-chat", "from": "dev"},
    )

    summary = intents.drain_intents(s, pid=123, max_per_tick=1)

    assert summary["denied"] == 1
    assert s.read_intent(rec["intent_id"])["code"] == (
        "operator_answer_not_queue_authorized"
    )
    assert not [
        m for m in s.valid_messages()
        if m.sender == "operator"
        and m.recipient == "lead"
        and (m.meta or {}).get("operator_answer") == "true"
    ]


def test_operator_answer_drain_denies_when_lead_goes_unavailable(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    _available(s)
    _lead_question(s, "esc-choice")
    rec = s.write_intent("answer_escalation", {
        "to_request": "esc-choice",
        "body": "ship",
    })
    _stale_heartbeat(s)

    summary = intents.drain_intents(s, pid=123, max_per_tick=1)

    assert summary["denied"] == 1
    assert s.read_intent(rec["intent_id"])["code"] == (
        "operator_answer_not_queue_authorized"
    )
    assert not [
        m for m in s.valid_messages()
        if m.sender == "operator"
        and m.recipient == "lead"
        and (m.meta or {}).get("operator_answer") == "true"
    ]


def test_legacy_lead_relay_operator_answer_still_works(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    s.send(
        sender="dev",
        recipient="lead",
        kind="question",
        subject="operator input needed",
        body="worker needs a decision",
        meta={"request_id": "esc-worker", "needs_operator": "true"},
    )

    assert cli.main([
        "--root", str(tmp_path), "reply",
        "--from", "lead",
        "--to-request", "esc-worker",
        "--meta", "operator_answer=true",
        "-m", "ship",
        "--quiet",
    ]) == 0

    answers = [
        m for m in s.valid_messages()
        if m.sender == "lead"
        and m.recipient == "dev"
        and (m.meta or {}).get("operator_answer") == "true"
    ]
    assert len(answers) == 1
    assert answers[0].meta["request_id"] == "esc-worker"


def test_lead_escalate_defaults_to_operator_principal(tmp_path: Path) -> None:
    s = _store(tmp_path)
    assert cli.main([
        "--root", str(tmp_path), "escalate",
        "--from", "lead", "--quiet", "-m", "choose",
    ]) == 0

    messages = list(s.valid_messages())
    assert len(messages) == 1
    assert messages[0].sender == "lead"
    assert messages[0].recipient == "operator"
    assert messages[0].meta["needs_operator"] == "true"
    assert messages[0].meta["request_id"].startswith("esc-")


def test_api_lead_chat_get_post_and_pending_decision_shape(
    tmp_path: Path,
) -> None:
    s = _store(tmp_path)
    _available(s)
    _lead_question(s)
    _lead_question(s, "esc-dev", sender="dev")
    srv, _t, base = web.serve_in_thread(s, port=0, enable_actions=True)
    try:
        token = _session(base)
        payload = _get_json(f"{base}/api/lead-chat")
        assert payload["available"] is True
        assert payload["status"] == "idle"
        assert payload["request_id"] == s.lead_chat_request_id(
            operator="operator", lead="lead")
        assert payload["pending_decisions"][0]["request_id"] == "esc-choice"
        assert payload["pending_decisions"][0]["options"] == ["ship", "hold"]
        assert {p["request_id"] for p in payload["pending_decisions"]} == {
            "esc-choice"
        }
        choice_id = payload["pending_decisions"][0]["question_id"]

        before = s.list_intents()
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_lead_chat(base, token, {"body": "x", "from": "operator"})
        assert exc.value.code == 400
        assert s.list_intents() == before

        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_lead_chat(base, token, {"to_request": "esc-choice", "body": "old card"})
        assert exc.value.code == 400
        assert not any((m.meta or {}).get("operator_answer") for m in s.valid_messages())

        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_lead_chat(base, token, {
                "to_request": "esc-dev",
                "question_id": choice_id,
                "body": "ship",
            })
        assert exc.value.code == 409
        assert json.loads(exc.value.read())["error"] == "decision_not_pending"
        assert s.list_intents() == before

        send = _post_lead_chat(base, token, {"body": "hello"})
        assert send["kind"] == "lead_chat_send"
        assert send["state"] == "sent"
        assert send["message_id"]
        assert send["request_id"] == payload["request_id"]
        lead_chat_messages = [
            m for m in s.valid_messages()
            if m.sender == "operator"
            and m.recipient == "lead"
            and (m.meta or {}).get("lead_chat") == "true"
        ]
        assert len(lead_chat_messages) == 1
        assert lead_chat_messages[0].body == "hello"
        assert lead_chat_messages[0].meta == {
            "request_id": payload["request_id"],
            "lead_chat": "true",
            "operator_identity": "operator",
            "operator_facing_lead": "lead",
        }
        assert s.list_intents() == before

        answer = _post_lead_chat(base, token, {
            "to_request": "esc-choice",
            "question_id": choice_id,
            "body": "ship",
        })
        assert answer["kind"] == "answer_escalation"
        assert answer["state"] == "sent"
        assert answer["message_id"]
        assert answer["request_id"] == "esc-choice"
        assert s.list_intents() == before
        operator_answers = [
            m for m in s.valid_messages()
            if m.sender == "operator"
            and m.recipient == "lead"
            and (m.meta or {}).get("operator_answer") == "true"
        ]
        assert len(operator_answers) == 1
        assert operator_answers[0].body == "ship"
        assert operator_answers[0].meta == {
            "request_id": "esc-choice",
            "operator_answer": "true",
            "operator_origin": "operator",
            "in_reply_to": next(m.id for m in s.valid_messages()
                                if m.kind == "question" and m.meta.get("request_id") == "esc-choice"),
        }
        refreshed = _get_json(f"{base}/api/lead-chat")
        bodies = [m["body"] for m in refreshed["messages"]]
        assert "body visible in lead chat only" in bodies
        assert "ship" in bodies
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.parametrize("bad_to_request", [[], 123, {"request_id": "esc-choice"}])
def test_api_lead_chat_answer_rejects_non_string_to_request_without_disconnect(
    tmp_path: Path,
    bad_to_request: object,
) -> None:
    s = _store(tmp_path)
    _available(s)
    _lead_question(s)
    srv, _t, base = web.serve_in_thread(s, port=0, enable_actions=True)
    try:
        token = _session(base)

        question_id = next(m.id for m in s.valid_messages() if m.kind == "question")

        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_lead_chat(base, token, {
                "to_request": bad_to_request,
                "question_id": question_id,
                "body": "x",
            })

        assert exc.value.code == 400
        payload = json.loads(exc.value.read())
        assert payload["error"] == "invalid_intent"
        assert any("to_request" in detail for detail in payload["details"])
        assert s.list_intents() == []
        assert not [
            m for m in s.valid_messages()
            if m.sender == "operator"
            and (m.meta or {}).get("operator_answer") == "true"
        ]
    finally:
        srv.shutdown()
        srv.server_close()


def test_api_lead_chat_stays_open_during_a_silent_start(tmp_path: Path) -> None:
    from agenttalk.wrapper.health import WrapperHealthWriter

    s = _store(tmp_path)
    s.write_heartbeat("lead")
    writer = WrapperHealthWriter(s, "lead", "codex", mode="wrapper-loop")
    writer.turn_start(None)
    writer.startup("prompt_unread")
    live = s.lead_chat_liveness(lead="lead")
    assert live["available"] and live["status"] == live["code"] == "away"
    assert live["state"] == hm.STATE_STUCK_SUSPECTED
    writer.startup("no_output")
    srv, _t, base = web.serve_in_thread(s, port=0, enable_actions=True)
    try:
        token = _session(base)
        assert _get_json(f"{base}/api/lead-chat")["status"] == "away"
        assert _post_lead_chat(base, token, {"body": "hello"})["state"] == "sent"
        assert [m.body for m in s.valid_messages() if m.recipient == "lead"] == ["hello"]
    finally:
        srv.shutdown()
        srv.server_close()
    _stale_heartbeat(s)
    assert not s.lead_chat_liveness(lead="lead", heartbeat_stale_after=60)["available"]


def test_watchdog_warning_still_blocks_lead_chat(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.write_heartbeat("lead")
    now = _now_iso()
    s.write_health("lead", hm.build_snapshot(
        agent="lead", cli="codex", mode="wrapper-loop", state=hm.STATE_STUCK_SUSPECTED,
        updated_at=now, since=now, last_progress_at=now, reason_code="turn_watchdog_fired",
    ))
    assert s.lead_chat_liveness(lead="lead")["code"] == "lead_unavailable"


def test_api_lead_chat_unavailable_never_queues(tmp_path: Path) -> None:
    s = _store(tmp_path)
    srv, _t, base = web.serve_in_thread(s, port=0, enable_actions=True)
    try:
        token = _session(base)
        payload = _get_json(f"{base}/api/lead-chat")
        assert payload["available"] is False
        assert payload["error"] == "lead_unavailable"
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_lead_chat(base, token, {"body": "hello"})
        assert exc.value.code == 409
        assert json.loads(exc.value.read())["error"] == "lead_unavailable"
        assert s.list_intents() == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_operator_principal_is_not_in_agent_only_walks(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    s = _store(tmp_path)
    s.send(sender="lead", recipient="operator", body="operator-visible")
    for audience in (
        {"kind": "all"},
        {"kind": "role", "value": "reviewer"},
        {"kind": "group", "value": "reviewers"},
    ):
        s.write_intent("broadcast", {
            "audience": audience,
            "body": f"hello {audience['kind']}",
            "message_kind": "message",
        })
    summary = intents.drain_intents(s, pid=123, max_per_tick=10)
    assert summary["applied"] == 3
    assert not [
        m for m in s.valid_messages()
        if m.recipient == "operator" and m.body.startswith("hello ")
    ]

    assert cli.main(["--root", str(tmp_path), "status", "--json"]) == 0
    status_payload = json.loads(capsys.readouterr().out)
    assert "operator" not in [a["name"] for a in status_payload["agents"]]
    web_status = web.status_payload(s)
    assert "operator" not in web_status["agents"]
    assert "operator" not in web_status["agent_health"]

    doctor_report = doctor.run(tmp_path).to_dict()
    heartbeat_names = [
        c["name"] for c in doctor_report["checks"]
        if c["name"].startswith("heartbeat.")
    ]
    assert "heartbeat.operator" not in heartbeat_names

    report = sup.build_report(s, now_epoch=time.time())
    assert "operator" not in report["roster"]
    assert "operator" not in report["agents"]
    obs = sup.build_supervisor_observation(s, now_epoch=time.time())
    assert "operator" not in [a["name"] for a in obs["agents"]]


def test_lead_chat_store_refusal_reports_conflict(tmp_path, monkeypatch):
    from agenttalk.store import PreparedMessageRefused

    store = _store(tmp_path)
    _available(store)

    def refuse(**kwargs):
        raise PreparedMessageRefused("nothing was published")

    monkeypatch.setattr(store, "send", refuse)
    server, _thread, base = web.serve_in_thread(store, port=0, enable_actions=True)
    try:
        token = _session(base)
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post_lead_chat(base, token, {"body": "hello"})
        assert exc.value.code == 409
        error = json.loads(exc.value.read())
        assert error["error"] == "lead_chat_send_rejected"
        assert "nothing was published" in error["detail"]
        assert not store.messages_for("lead")
    finally:
        server.shutdown()
        server.server_close()


def test_a_lead_chat_answer_reaches_the_lead_when_another_seat_asked_the_operator_too(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _available(s)
    _lead_question(s, "esc-choice", sender="dev")
    _lead_question(s, "esc-choice")
    message, _, problem = web._send_authenticated_lead_chat_answer(s, request_id="esc-choice", body="ship")
    assert problem is None and (message.sender, message.recipient) == ("operator", "lead")


def test_lead_chat_refuses_unnumbered_answer_when_question_changed(tmp_path: Path) -> None:
    s = _store(tmp_path)
    _available(s)
    _lead_question(s)
    first = next(m for m in s.valid_messages() if m.kind == "question" and m.meta.get("request_id") == "esc-choice")
    s.send(sender="operator", recipient="lead", kind="message", body="answered", _allow_reserved_sender=True,
           meta={"request_id": "esc-choice", "in_reply_to": first.id})
    _lead_question(s)
    message, _, error = web._send_authenticated_lead_chat_answer(s, request_id="esc-choice", body="old answer")
    assert message is None
    assert error["error"] == "operator_question_changed"
