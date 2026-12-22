from contextlib import contextmanager
import json
import threading
from pathlib import Path

import pytest

from agenttalk.store import PreparedMessageRefused, Store
from test_1069_tagged_reask import _team


@pytest.mark.parametrize("where", ["early_read", "lock"])
def test_overtaken_send_is_delivered_after_reader_advances(tmp_path, monkeypatch, where):
    store = _team(tmp_path)
    other = Store(tmp_path)
    received = []

    def interleave():
        other.send(sender="lead", recipient="alpha", body="second")
        received.extend(other.messages_for("alpha"))

    if where == "early_read":
        original = store.valid_messages

        def read():
            result = original()
            interleave()
            return result

        monkeypatch.setattr(store, "valid_messages", read)
    else:
        from agenttalk import store as store_mod

        original = store._retirement_lock
        other_original = other._message_publication_lock
        b_locked, a_waiting, a_attempting, b_published, a_locked, allow_b, allow_a, start_a = (
            threading.Event() for _ in range(8)
        )
        errors = []
        result = []
        try_lock = store_mod._try_acquire_file_lock

        def attempted(fd):
            acquired = try_lock(fd)
            if threading.current_thread() is a and not acquired:
                a_attempting.set()
            return acquired

        @contextmanager
        def other_lock():
            with other_original():
                b_locked.set()
                assert allow_b.wait(30)
                yield

        @contextmanager
        def lock():
            a_waiting.set()
            assert start_a.wait(30)
            with original():
                a_locked.set()
                assert allow_a.wait(30)
                yield

        def send_b():
            try:
                other.send(sender="lead", recipient="alpha", body="second")
            except Exception as exc:
                errors.append(exc)
            finally:
                b_published.set()

        def send_a():
            try:
                result.append(store.send(sender="lead", recipient="alpha", body="first"))
            except Exception as exc:
                errors.append(exc)

        monkeypatch.setattr(other, "_message_publication_lock", other_lock)
        monkeypatch.setattr(store, "_retirement_lock", lock)
        monkeypatch.setattr(store_mod, "_try_acquire_file_lock", attempted)
        a = threading.Thread(target=send_a)
        a.start()
        assert a_waiting.wait(30)
        b = threading.Thread(target=send_b)
        b.start()
        assert b_locked.wait(30)
        start_a.set()
        assert a_attempting.wait(30)
        allow_b.set()
        assert b_published.wait(30)
        assert a_locked.wait(30)
        received.extend(other.messages_for("alpha"))
        allow_a.set()
        a.join(30)
        b.join(30)
        assert not a.is_alive() and not b.is_alive() and not errors
        first = result[0]
        assert [m.body for m in received] == ["second"]
        assert [m.body for m in other.messages_for("alpha", since_id=received[-1].id)] == ["first"]
        assert first.id > received[-1].id
        return
    first = store.send(sender="lead", recipient="alpha", body="first")
    assert [m.body for m in received] == ["second"]
    assert [m.body for m in other.messages_for("alpha", since_id=received[-1].id)] == ["first"]
    assert first.id > received[-1].id


def test_reset_during_early_read_refuses_send(tmp_path, monkeypatch):
    store = _team(tmp_path)
    other = Store(tmp_path)
    original = store.valid_messages

    def read():
        result = original()
        other.reset()
        return result

    monkeypatch.setattr(store, "valid_messages", read)
    with pytest.raises(PreparedMessageRefused):
        store.send(sender="lead", recipient="alpha", body="old session")
    assert not other.messages_for("alpha")


def test_overtaken_signed_send_is_resigned(tmp_path, monkeypatch):
    from agenttalk import signing

    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "key"))
    store = _team(tmp_path)
    signing.init_key(store.project_id())
    other = Store(tmp_path)
    original = store._retirement_lock
    seen = []

    @contextmanager
    def lock():
        seen.append(other.send(sender="lead", recipient="alpha", body="second", sign=True))
        with original():
            yield

    monkeypatch.setattr(store, "_retirement_lock", lock)
    first = store.send(sender="lead", recipient="alpha", body="first", sign=True)
    assert first.id > seen[0].id
    assert [m.id for m in other.messages_for("alpha")] == [seen[0].id, first.id]


@pytest.mark.parametrize("damage", [b"\xff", b"{"])
def test_invalid_file_in_refresh_keeps_plain_send_behavior(tmp_path, monkeypatch, damage):
    store = _team(tmp_path)
    old = store.send(sender="lead", recipient="alpha", body="old")
    original = store.valid_messages
    damaged = store.messages_dir / f"{old.id}.json"

    def read():
        result = original()
        damaged.write_bytes(damage)
        return result

    monkeypatch.setattr(store, "valid_messages", read)
    sent = store.send(sender="lead", recipient="alpha", body="new")
    assert set(store.messages_dir.glob("*.json")) == {damaged, store.messages_dir / f"{sent.id}.json"}
    assert damaged.read_bytes() == damage


def test_wrapper_gets_the_serialized_audience(tmp_path, monkeypatch):
    from agenttalk.wrapper import obligations

    store = _team(tmp_path)
    observed = []
    monkeypatch.setattr(obligations, "note_bus_message", lambda _store, message, **kw: observed.append(message))
    store.send(sender="lead", recipient="alpha", body="hello", meta={"membership_snapshot": ("alpha", "beta")})
    assert observed[0].meta["membership_snapshot"] == ["alpha", "beta"]


@pytest.mark.parametrize("persistent", [False, True])
def test_hook_rereads_transient_failures_or_defers(tmp_path, monkeypatch, persistent):
    from agenttalk.wrapper import loop, obligations

    store = _team(tmp_path)
    store.send(sender="lead", recipient="alpha", body="wake")
    gate = obligations.DetectionCommitGate(store, "alpha", obligations.PolicySnapshot.inactive("alpha"), fence="test")
    loop.run_loop(store, "alpha", lambda rec: True, max_polls=1, commit_gate=gate)
    other = Store(tmp_path)
    original_read = store.valid_messages
    real_text = Path.read_text
    later = []
    failed = []
    observed = []

    def early():
        snapshot = original_read()
        later.append(other.send(sender="lead", recipient="alpha", body="interleaved"))
        return snapshot

    def text(path, *args, **kwargs):
        if later and path == store.messages_dir / f"{later[0].id}.json" and (persistent or not failed):
            failed.append(True)
            raise OSError("transient read failure")
        return real_text(path, *args, **kwargs)

    def note(_store, message, **kwargs):
        if message.body == "new":
            observed.append(kwargs.get("snapshot"))

    monkeypatch.setattr(store, "valid_messages", early)
    monkeypatch.setattr(Path, "read_text", text)
    monkeypatch.setattr(obligations, "note_bus_message", note)
    store.send(sender="lead", recipient="alpha", body="new")
    assert failed
    if persistent:
        assert not observed
    else:
        assert observed and later[0].id in [m.id for m in observed[0][0]]


def test_order_recovers_old_writer_file_without_an_early_view(tmp_path):
    from agenttalk.store import _new_id

    store = _team(tmp_path)
    old = store.send(sender="lead", recipient="alpha", body="first")
    data = old.to_dict()
    data["id"] = _new_id()
    data["body"] = "older writer"
    (store.messages_dir / f"{data['id']}.json").write_text(json.dumps(data), encoding="utf-8")
    with store._message_publication_lock():
        store._reserve_message_publication_sequence(None)
    assert store._read_message_publication_order()["messages"][data["id"]] > 0
