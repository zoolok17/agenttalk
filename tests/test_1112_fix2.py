from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from agenttalk import store as storage
from agenttalk.store import Store
from test_1069_tagged_reask import _team


def test_many_sends_after_future_message_are_all_delivered(tmp_path, monkeypatch):
    store = _team(tmp_path)
    ahead = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y%m%d-%H%M%S-%f") + "-x7Qb"
    original = storage._new_id
    monkeypatch.setattr(storage, "_new_id", lambda: ahead)
    store.send(sender="lead", recipient="alpha", body="ahead")
    monkeypatch.setattr(storage, "_new_id", original)
    for n in range(100):
        store.send(sender="lead", recipient="alpha", body=str(n))
    assert [m.body for m in store.messages_for("alpha", since_id=ahead)] == [str(n) for n in range(100)]


@pytest.mark.parametrize(
    "maximum", ["99991231-235959-999999-zzzz", "99991301-000000-000000-zzzz", "99999999-999999-999999-zzzz"]
)
def test_maximum_existing_message_does_not_block_or_hide_later_send(tmp_path, monkeypatch, maximum):
    store = _team(tmp_path)
    seed = store.send(sender="lead", recipient="alpha", body="seed")
    original = storage._new_id
    monkeypatch.setattr(storage, "_new_id", lambda: maximum)
    first = store.send(sender="lead", recipient="beta", body="first")
    monkeypatch.setattr(storage, "_new_id", original)
    assert [m.body for m in store.messages_for("beta")] == ["first"]
    store.send(sender="lead", recipient="alpha", body="second")
    assert [m.body for m in store.messages_for("alpha", since_id=seed.id)] == ["second"]
    assert first.id == maximum


def test_renumber_succeeds_if_prepared_file_rename_is_denied(tmp_path, monkeypatch):
    store = _team(tmp_path)
    other = Store(tmp_path)
    lock = store._retirement_lock
    real_unlink = storage._unlink_if_same_file

    def no_rename(path, identity):
        if path.suffix == ".pending":
            raise PermissionError("injected sharing violation")
        return real_unlink(path, identity)

    @contextmanager
    def delayed():
        other.send(sender="lead", recipient="alpha", body="second")
        monkeypatch.setattr(storage, "_unlink_if_same_file", no_rename)
        with lock():
            yield

    monkeypatch.setattr(store, "_retirement_lock", delayed)
    store.send(sender="lead", recipient="alpha", body="first")
    assert [m.body for m in other.messages_for("alpha")] == ["second", "first"]
