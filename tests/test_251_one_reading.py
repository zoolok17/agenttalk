"""The needs-you list and the lead chat read the messages once for each request, and keep nothing (#251)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agenttalk import attention, signing, web
from agenttalk.store import Store


def _project(tmp_path: Path) -> Store:
    bus = Store(tmp_path / "project")
    bus.init(["alpha", "beta"])
    bus.set_role("beta", "lead")  # alpha is the person's desk, beta the lead who asks
    bus.set_operator_facing("alpha")
    return bus


def _ask(bus: Store):
    return bus.send(sender="beta", recipient="alpha", kind="question", subject="Ship it?", body="Ship it?",
                    meta={"needs_operator": "true", "request_id": "esc-ship"})


def _answer(bus: Store):
    return bus.send(sender="alpha", recipient="beta", kind="message", body="yes",
                    meta={"request_id": "esc-ship", "operator_answer": "true"})


def _list(bus: Store) -> dict:
    return web.build_attention(web.RootDescriptor(store=bus, label="p"))


def _chat(bus: Store) -> dict:
    with pytest.MonkeyPatch.context() as patched:  # the chat of the lead (beta) with the person at the desk (alpha)
        patched.setattr(Store, "lead_chat_identities", lambda self: ("alpha", "beta"))
        return web.build_lead_chat(web.RootDescriptor(store=bus, label="p"))


def _asked(bus: Store) -> list[str]:
    return [item["source"] for item in _list(bus)["items"]]


def _full_reads(monkeypatch) -> list:
    reads: list = []
    original = Store._scan_messages_with_paths

    def counted(self, *args, **kwargs):
        reads.append(1)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_scan_messages_with_paths", counted)
    return reads


def test_one_request_reads_all_messages_once(tmp_path, monkeypatch):
    bus = _project(tmp_path)
    _ask(bus)
    (bus.dir / "supervisor-state.json").write_text(json.dumps({"agents": {}, "ephemeral_reviewers": {
        "active": {"rid-1": {"agent": "beta", "requested_by": "alpha"}}}}), encoding="utf-8")
    reads = _full_reads(monkeypatch)
    assert "errors" not in _list(bus)
    assert len(reads) == 1
    reads.clear()
    assert _chat(bus)["pending_decisions"]
    assert len(reads) == 1


@pytest.mark.parametrize("damage", ["cut short", "locked", "broken signature"])
def test_a_damaged_answer_brings_the_question_back_with_the_next_request(tmp_path, monkeypatch, damage):
    bus = _project(tmp_path)
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "test.key"))
    signing.init_key(bus.project_id())
    _ask(bus)
    answer = _answer(bus)
    assert _asked(bus) == [] and _chat(bus)["pending_decisions"] == []
    path = bus.messages_dir / f"{answer.id}.json"
    if damage == "cut short":
        path.write_bytes(path.read_bytes()[:20])
    elif damage == "broken signature":
        data = json.loads(path.read_text(encoding="utf-8"))
        data["body"] = "no"
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        original = Path.read_text

        def locked(self, *args, **kwargs):
            if self.name == path.name:
                raise PermissionError("locked")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", locked)
    assert _asked(bus) == (["supervisor", "escalation"] if damage == "locked" else ["escalation"])
    assert [d["sender"] for d in _chat(bus)["pending_decisions"]] == ["beta"]


def test_signing_switched_on_applies_to_the_next_request(tmp_path, monkeypatch):
    bus = _project(tmp_path)
    _ask(bus)
    assert _asked(bus) == ["escalation"]
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "test.key"))
    signing.init_key(bus.project_id())
    assert _asked(bus) == []  # the unsigned question is no longer a valid message


def test_a_message_folder_that_cannot_be_listed_is_an_error_every_time(tmp_path, monkeypatch):
    bus = _project(tmp_path)
    _ask(bus)
    iterdir = Path.iterdir

    def refused(self):
        if self == bus.messages_dir:
            raise PermissionError("access denied")
        return iterdir(self)

    monkeypatch.setattr(Path, "iterdir", refused)
    for _ in range(10):
        payload = _list(bus)
        assert payload["errors"] and payload["items"] == []
        assert _chat(bus)["error"] == "lead_chat_unavailable"


def test_a_missing_message_folder_is_an_error_not_an_empty_list(tmp_path):
    bus = _project(tmp_path)
    bus.messages_dir.rmdir()
    assert _list(bus)["errors"]
    assert _chat(bus)["error"] == "lead_chat_unavailable"


def _listings(monkeypatch, bus: Store) -> list:
    listed: list = []
    iterdir = Path.iterdir

    def counted(self):
        if self == bus.messages_dir:
            listed.append(1)
        return iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counted)
    return listed


def test_the_folder_is_listed_once_for_a_request_and_not_at_all_when_no_slot_is_free(tmp_path, monkeypatch):
    bus = _project(tmp_path)
    _ask(bus)
    listed = _listings(monkeypatch, bus)
    for request in (_list, _chat):
        listed.clear()
        request(bus)
        assert len(listed) == 1, request.__name__
    monkeypatch.setattr(web, "_SCAN_WAIT_TIMEOUT_SECONDS", 0.01)
    slots = web._scan_semaphore(bus)
    for _ in range(web._SCAN_CONCURRENCY_LIMIT):
        assert slots.acquire(blocking=False)
    for request in (_list, _chat):
        listed.clear()
        with pytest.raises(web.ScanBusy):
            request(bus)
        assert listed == [], request.__name__


@pytest.mark.parametrize("request_of", [_list, _chat])
def test_a_folder_that_goes_while_the_request_waits_for_its_turn_is_an_error(tmp_path, monkeypatch, request_of):
    bus = _project(tmp_path)
    _ask(bus)
    turn = web._acquire_scan_slot

    def gone_while_waiting(store):
        if bus.messages_dir.exists():
            bus.messages_dir.rename(tmp_path / "aside")
        return turn(store)

    monkeypatch.setattr(web, "_acquire_scan_slot", gone_while_waiting)
    payload = request_of(bus)
    assert payload.get("errors") or payload.get("error") == "lead_chat_unavailable", payload


def test_damaged_team_settings_do_not_turn_a_missing_folder_into_a_partial_list(tmp_path):
    bus = _project(tmp_path)
    bus.config_path.write_text("{ not valid json", encoding="utf-8")
    bus.messages_dir.rmdir()
    payload = _list(bus)
    assert payload["errors"] and payload["items"] == []


def test_an_emptied_team_list_with_a_retired_member_never_counts_zero_questions(tmp_path):
    bus = Store(tmp_path / "project")  # no roles: with a role naming a gone agent the settings do not load at all
    bus.init(["alpha", "beta", "gamma"])
    bus.set_operator_facing("alpha")
    bus.retire_agent("gamma")
    _ask(bus)
    assert _list(bus)["summary_line"].startswith("Questions waiting for an answer: 1.")  # healthy: counts are shown
    cfg = json.loads(bus.config_path.read_text(encoding="utf-8"))
    assert cfg["retired"]
    bus.config_path.write_text(json.dumps(cfg | {"agents": []}), encoding="utf-8")
    payload = _list(bus)
    assert "source_error:messages" in [item["id"] for item in payload["items"]]
    assert "summary_line" not in payload and "errors" not in payload


def test_a_reading_that_fails_is_an_error_not_an_empty_list(tmp_path, monkeypatch):
    bus = _project(tmp_path)
    _ask(bus)

    def broken(*args, **kwargs):
        raise OSError("disk says no")

    monkeypatch.setattr(web, "_validated_for_state", broken)
    assert _list(bus)["errors"] == ["disk says no"]
    assert _chat(bus)["error"] == "lead_chat_unavailable"


def test_the_saved_resolutions_are_read_once_for_the_list(tmp_path, monkeypatch):
    bus = _project(tmp_path)
    bus.send(sender="beta", recipient="alpha", kind="question", subject="set aside", body="x",
             meta={"needs_operator": "true", "dead_letter": "true", "dl_disposed": "true", "dl_msg_id": "m1",
                   "request_id": "esc-dl"})
    monkeypatch.setattr(Store, "list_dead_letters", lambda self, agent=None: [{"agent": "beta", "message_id": "m1"}])
    reads: list = []
    original = attention.read_dispositions
    monkeypatch.setattr(attention, "read_dispositions", lambda store: reads.append(1) or original(store))
    assert "errors" not in _list(bus)
    assert len(reads) == 1


def test_a_launch_notice_is_not_counted_as_a_question(tmp_path):
    bus = _project(tmp_path)
    bus.send(sender="beta", recipient="alpha", kind="question", subject="wrapper launch config-blocked", body="x",
             meta={"needs_operator": "true", "config_blocked": "true", "launch_config_blocked": "true",
                   "request_id": "esc-launch"})
    payload = _list(bus)
    assert payload["summary_line"].startswith("Questions waiting for an answer: 0.")
    assert "operator_questions_pending" not in payload
    assert [item["notice"] for item in payload["items"]] == [True]


def test_two_holds_on_one_agent_are_one_held_agent():
    holds = [{"source": source, "source_refs": [{"agent": "beta"}]}
             for source in (attention.SOURCE_CONFIG_BLOCKED, attention.SOURCE_PROCESS_TREE_HOLD)]
    assert attention.kind_counts(holds)["held"] == 1
