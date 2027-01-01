"""#1394: attention keeps independent cards while naming incomplete reads."""

from pathlib import Path

import pytest

from agenttalk import attention, envelope_snapshot, overview, web
from agenttalk.store import Store


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    message = store.send(sender="beta", recipient="lead", body="question")
    path = store.messages_dir / f"{message.id}.json"
    items = attention.dead_letter_items([{"agent": "beta", "message_id": "lost"}])
    items += attention.gate_hold_items([{"scope": "release", "name": "release-check", "reason": "hold"}])
    monkeypatch.setattr(web, "_collect_web_attention_items", lambda *_: list(items))
    return store, path


def payload(store):
    return web.build_attention(web.RootDescriptor(store, "team"), agents=[])


@pytest.mark.parametrize("problem", ["locked", "folder-gone", "folder-missing"])
def test_unreadable_message_scan_warns_first_and_keeps_other_cards(scenario, monkeypatch, problem):
    store, path = scenario
    original_read, original_iterdir, original_is_dir = Path.read_text, Path.iterdir, Path.is_dir
    reads = []
    original_scan = store._scan_messages_with_paths

    def scan(*args, **kwargs):
        reads.append(True)
        return original_scan(*args, **kwargs)

    def read(self, *args, **kwargs):
        if self == path and problem == "locked":
            raise PermissionError("injected busy file")
        if self == path and problem == "folder-gone":
            raise FileNotFoundError("folder removed after listing")
        return original_read(self, *args, **kwargs)

    def iterdir(self):
        if self == store.messages_dir and problem == "folder-missing":
            raise FileNotFoundError("folder missing")
        return original_iterdir(self)

    def is_dir(self):
        return False if self == store.messages_dir and problem == "folder-gone" else original_is_dir(self)

    monkeypatch.setattr(store, "_scan_messages_with_paths", scan)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(Path, "is_dir", is_dir)
    result = payload(store)
    if problem != "locked":
        assert result["errors"] and result["items"] == []
        assert len(reads) == (0 if problem == "folder-missing" else 1)
        return
    ids = [item["id"] for item in result["items"]]
    assert ids[0] == "source_error:messages"
    assert any(i.startswith("dead_letter:") for i in ids)
    assert any(i.startswith("gate_hold:") for i in ids)
    assert "Messages could not be read; this list may be incomplete." in result["items"][0]["title"]
    assert "errors" not in result and "summary_line" not in result
    assert len(reads) == (0 if problem == "folder-missing" else 1)
    shown = overview.render({"state": {"agents": []}, "attention": result, "gates": {}}, width=100)
    assert "Messages could not be read" in shown


@pytest.mark.parametrize("kind", ["bad-json", "bad-signature", "moved"])
def test_invalid_or_moved_messages_do_not_leave_a_permanent_warning(scenario, monkeypatch, kind):
    store, path = scenario
    monkeypatch.setattr(web, "_collect_web_attention_items", lambda *_: [])
    if kind == "bad-json":
        path.write_text("{broken", encoding="utf-8")
    elif kind == "bad-signature":
        monkeypatch.setattr(envelope_snapshot, "_trust", lambda *_: ("digest", True, "project", b"test key"))
    else:
        read = Path.read_text

        def moved(self, *args, **kwargs):
            if self == path:
                raise FileNotFoundError("moved by cleanup")
            return read(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", moved)
    result = payload(store)
    assert result["items"] == [] and result["count"] == 0
    assert "summary_line" in result and "errors" not in result


def test_unreadable_message_keeps_real_dead_letter_and_release_hold(tmp_path, monkeypatch):
    from agenttalk import gates
    from agenttalk.wrapper import recv_api

    store = Store(tmp_path)
    store.init(["lead", "beta"])
    store.send(sender="lead", recipient="beta", body="failed")
    failed = recv_api.next_record(store, "beta")
    store.dead_letter(
        "beta", failed, reason="deterministic", failure_class="poison_eligible", at="2026-07-02T00:00:00Z"
    )
    message = store.send(sender="beta", recipient="lead", body="unreadable")
    path = store.messages_dir / f"{message.id}.json"
    read = Path.read_text

    def locked(self, *args, **kwargs):
        if self == path:
            raise PermissionError("injected busy file")
        return read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    monkeypatch.setattr(
        gates,
        "check_gates",
        lambda *_args, **_kwargs: {"blockers": [{"scope": "release", "name": "release-check", "reason": "hold"}]},
    )
    ids = [item["id"] for item in payload(store)["items"]]
    assert ids[0] == "source_error:messages"
    assert any(i.startswith("dead_letter:") for i in ids)
    assert any(i.startswith("gate_hold:") for i in ids)
