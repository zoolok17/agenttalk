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
                raise PermissionError(13, "Permission denied", str(path))
            return read(self)

        monkeypatch.setattr(Path, "read_bytes", denied)
    else:

        def denied_claim(*args, **kwargs):
            raise PermissionError(13, "Permission denied", str(path))

        monkeypatch.setattr(store, "claim_intent", denied_claim)
    intents.drain_intents(store, pid=123, max_per_tick=0 if phase == "read" else 25)
    error = capsys.readouterr().err
    verb = "read" if phase == "read" else "accessed"
    right = "read" if phase == "read" else "access"
    assert error == (f"agenttalk supervise: request file {path} could not be {verb} (access denied: "
                     f"another program may hold it open, or agenttalk may not have the right to {right} it); "
                     "agenttalk will try again on its next pass.\n")
    assert read(path) == before


def test_other_read_error_names_reason_once_without_repeating_path(tmp_path, monkeypatch, capsys):
    store = _store(tmp_path)
    record = store.write_intent("send", {"target": "worker", "body": "pending"})
    path = store._intent_path(record["intent_id"])
    read = Path.read_bytes

    def broken(self):
        if self == path:
            raise OSError(5, "disk problem", str(path))
        return read(self)

    monkeypatch.setattr(Path, "read_bytes", broken)
    intents.drain_intents(store, pid=123, max_per_tick=0)
    assert capsys.readouterr().err == (f"agenttalk supervise: request file {path} could not be read: disk problem; "
                                      "agenttalk will try again on its next pass.\n")


@pytest.mark.parametrize("phase", ["read", "claim"])
@pytest.mark.parametrize("winerror", [32, 33])
def test_known_sharing_violation_keeps_sharing_message(tmp_path, monkeypatch, capsys, phase, winerror):
    store = _store(tmp_path)
    record = store.write_intent("send", {"target": "worker", "body": "pending"})
    path = store._intent_path(record["intent_id"])
    read = Path.read_bytes

    def sharing():
        error = PermissionError(13, "denied", str(path))
        error.winerror = winerror
        raise error

    if phase == "read":

        def blocked(self):
            return sharing() if self == path else read(self)

        monkeypatch.setattr(Path, "read_bytes", blocked)
    else:
        monkeypatch.setattr(store, "claim_intent", lambda *args, **kwargs: sharing())
    intents.drain_intents(store, pid=123, max_per_tick=0 if phase == "read" else 25)
    assert capsys.readouterr().err == (f"agenttalk supervise: request file {path} may be in use by another program; "
                                      "agenttalk will try again on its next pass.\n")
