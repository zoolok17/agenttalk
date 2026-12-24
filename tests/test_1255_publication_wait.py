"""Publication lock timeouts explain when a message was not sent."""

import contextlib
import threading
import time

import pytest

from agenttalk import cli
from agenttalk.store import GuardOpenTimeout, LockContention, LockReleaseError, Store

PLAIN = (
    "Nothing was sent. Another program, often a backup, is using the message store right now. Try again in a minute."
)


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


@contextlib.contextmanager
def held_publication(store, monkeypatch):
    ready, release = threading.Event(), threading.Event()
    errors = []

    def hold():
        try:
            with store._message_publication_lock():
                ready.set()
                release.wait(10)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
            ready.set()

    owner = threading.Thread(target=hold)
    owner.start()
    try:
        assert ready.wait(5) and not errors
        monkeypatch.setenv("AGENTTALK_LOCK_WAIT_UNTIL", str(time.time() + 0.3))
        yield
    finally:
        release.set()
        owner.join(10)
    assert not owner.is_alive() and not errors


@pytest.mark.parametrize("kind", ["note", "question"])
def test_cli_send_locked_publication_says_nothing_sent_and_can_retry(store, monkeypatch, capsys, kind):
    args = ["--root", str(store.root), "send", "--from", "alpha", "--to", "beta", "--kind", kind, "-m", "hello"]
    before = len(store.valid_messages())
    with held_publication(store, monkeypatch):
        assert cli.main(args) == 2
        output = capsys.readouterr()
        assert output.out == ""
        assert output.err.startswith(f"agenttalk: {PLAIN}\n")
        assert "could not acquire the generation guard for message publication" in output.err
        assert len(store.valid_messages()) == before
    monkeypatch.delenv("AGENTTALK_LOCK_WAIT_UNTIL")
    assert cli.main(args) == 0
    assert [m.body for m in store.valid_messages()] == ["hello"]


@pytest.mark.parametrize("kind", ["note", "question"])
def test_publication_timeout_keeps_exception_type_and_details(store, monkeypatch, kind):
    with held_publication(store, monkeypatch), pytest.raises(LockContention) as raised:
        store.send(sender="alpha", recipient="beta", kind=kind, body="hello")
    assert raised.value.what == "message publication"
    assert raised.value.lock_file == ".message-publication.generation"
    assert "could not acquire the generation guard for message publication" in str(raised.value)
    assert not store.valid_messages()


def test_release_failure_after_publish_does_not_say_nothing_was_sent(store, monkeypatch):
    original = Store._message_publication_lock

    @contextlib.contextmanager
    def release_fails(self, **kwargs):
        with original(self, **kwargs):
            yield
        raise LockReleaseError("could not release the generation guard")

    monkeypatch.setattr(Store, "_message_publication_lock", release_fails)
    with pytest.raises(LockReleaseError, match="could not release") as raised:
        store.send(sender="alpha", recipient="beta", kind="note", body="already published")
    assert PLAIN not in str(raised.value)
    assert [m.body for m in store.valid_messages()] == ["already published"]


@pytest.mark.parametrize("kind", ["note", "question"])
def test_guard_open_failure_keeps_its_own_type_and_text(store, monkeypatch, kind):
    @contextlib.contextmanager
    def cannot_open(self, **kwargs):
        raise GuardOpenTimeout("guard cannot be opened")
        yield

    monkeypatch.setattr(Store, "_message_publication_lock", cannot_open)
    with pytest.raises(GuardOpenTimeout, match="^guard cannot be opened$"):
        store.send(sender="alpha", recipient="beta", kind=kind, body="hello")
    assert not store.valid_messages()


def test_contention_inside_publication_keeps_its_own_text(store, monkeypatch):
    def fail_inside():
        raise LockContention("inside publication", what="inner", lock_file="inner.lock")

    monkeypatch.setattr(store, "_read_message_publication_order", fail_inside)
    with pytest.raises(LockContention, match="^inside publication$") as raised:
        store.send(sender="alpha", recipient="beta", kind="note", body="hello")
    assert raised.value.what == "inner" and raised.value.lock_file == "inner.lock"


def test_retirement_lock_timeout_explains_nothing_was_sent(store, monkeypatch):
    @contextlib.contextmanager
    def retirement_busy(self, **kwargs):
        raise LockContention("retirement busy", what="retirement", lock_file=".retirement.generation")
        yield

    monkeypatch.setattr(Store, "_retirement_lock", retirement_busy)
    monkeypatch.setenv("AGENTTALK_LOCK_WAIT_UNTIL", str(time.time() - 1))
    with pytest.raises(LockContention) as raised:
        store.send(sender="alpha", recipient="beta", kind="note", body="hello")
    assert raised.value.what == "retirement"
    assert str(raised.value).startswith(PLAIN + "\n")
    assert raised.value.publication_detail and "Send it again" not in raised.value.publication_detail
