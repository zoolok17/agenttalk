from pathlib import Path

import pytest

from agenttalk import intents
from agenttalk.store import Store


def _store(tmp_path):
    store = Store(tmp_path / "store")
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    return store


def test_old_finished_request_that_cannot_move_is_counted_and_named(tmp_path, monkeypatch):
    store = _store(tmp_path)
    record = store.write_intent("send", {"target": "worker", "body": "done"})
    store.mark_intent_terminal(record["intent_id"], state=Store.INTENT_APPLIED)
    store.update_intent(record["intent_id"], lambda rec: rec.update(terminal_at="2020-01-01T00:00:00Z"))
    path = store._intent_path(record["intent_id"])
    before = path.read_bytes()
    unlink = Path.unlink

    def held(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "file is held")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", held)
    result = intents.drain_intents(store, pid=123, now_epoch=1_700_000_000)
    assert result["rotation"]["failed_count"] == 1
    assert path.name in result["rotation"]["failed_files"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("phase", ["read", "claim"])
def test_access_denied_reports_system_reason(tmp_path, monkeypatch, capsys, phase):
    store = _store(tmp_path)
    record = store.write_intent("send", {"target": "worker", "body": "pending"})
    path = store._intent_path(record["intent_id"])
    before = path.read_bytes()
    read = Path.read_bytes
    if phase == "read":

        def denied(self):
            if self == path:
                raise PermissionError(13, "Permission denied")
            return read(self)

        monkeypatch.setattr(Path, "read_bytes", denied)
    else:

        def denied_claim(*args, **kwargs):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(store, "claim_intent", denied_claim)
    intents.drain_intents(store, pid=123, max_per_tick=0 if phase == "read" else 25)
    error = capsys.readouterr().err
    assert str(path) in error
    assert "Permission denied" in error
    assert "may be in use" not in error
    assert read(path) == before
