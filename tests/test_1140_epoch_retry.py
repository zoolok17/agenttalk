"""#1140: retry epoch reads and keep unreadable history from passing the gate."""

from pathlib import Path

import pytest

from agenttalk.cli import main
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    return store


def barrier(bus):
    return bus.send(
        sender="alice",
        recipient="alice",
        kind="message",
        body="barrier",
        meta={"barrier": {"version": 1, "scope": "global", "type": "epoch-bump"}},
    )


def question(bus, **meta):
    return bus.send(
        sender="alice", recipient="bob", kind="question", body="question", meta={"request_id": "q-1140", **meta}
    )


def check(bus, *extra):
    return main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", "q-1140", "--epoch", *extra])


def block_file(monkeypatch, path, *, once=False):
    real = Path.read_text
    count = []

    def read(self, *args, **kwargs):
        if self == path:
            count.append(1)
            if not once or len(count) == 1:
                raise OSError("simulated unreadable file")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    return count


def test_transient_unreadable_barrier_stamps_request(bus, monkeypatch):
    event = barrier(bus)
    block_file(monkeypatch, bus.messages_dir / f"{event.id}.json", once=True)
    assert question(bus).meta["epoch_at_send"] == event.id


def test_transient_raised_history_error_is_retried(bus, monkeypatch):
    real = bus.valid_messages
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("temporary")
        return real()

    monkeypatch.setattr(bus, "valid_messages", flaky)
    assert question(bus).body == "question"


def test_persistent_raised_history_error_still_raises(bus, monkeypatch):
    calls = []

    def broken():
        calls.append(1)
        raise OSError("persistent")

    monkeypatch.setattr(bus, "valid_messages", broken)
    with pytest.raises(OSError, match="persistent"):
        question(bus)
    assert len(calls) > 1
    assert list(bus.messages_dir.glob("*.json")) == []


def test_persistent_unreadable_barrier_keeps_old_stamp(bus, monkeypatch):
    event = barrier(bus)
    block_file(monkeypatch, bus.messages_dir / f"{event.id}.json")
    assert bus.current_epoch() is None


def test_explicit_stamp_is_unchanged(bus, monkeypatch):
    def unexpected():
        raise AssertionError("should not recompute")

    monkeypatch.setattr(bus, "current_epoch", unexpected)
    assert question(bus, epoch_at_send=None).meta["epoch_at_send"] is None


def test_check_refuses_unreadable_barrier_then_passes_after_repair(bus, monkeypatch, capsys):
    event = barrier(bus)
    question(bus)
    path = bus.messages_dir / f"{event.id}.json"
    with monkeypatch.context() as fault:
        block_file(fault, path)
        assert check(bus) == 3
        output = capsys.readouterr().out
        assert path.name in output
        assert "prune --invalid" in output
    assert check(bus) == 0


def test_quarantine_unreadable_file_allows_check_and_can_restore(bus, monkeypatch, capsys):
    question(bus)
    path = bus.messages_dir / "damaged.json"
    path.write_text("broken", encoding="utf-8")
    with monkeypatch.context() as fault:
        block_file(fault, path)
        assert check(bus) == 3
        assert main(["--root", str(bus.root), "prune", "--invalid", "--dry-run"]) == 0
        assert path.name in capsys.readouterr().out
        assert main(["--root", str(bus.root), "prune", "--invalid"]) == 0
        assert check(bus) == 0
    quarantined = bus.quarantine_dir / path.name
    assert quarantined.exists() and not path.exists()
    quarantined.rename(path)
    assert path.exists()


def test_send_allowed_even_when_epoch_check_refuses(bus, monkeypatch):
    event = barrier(bus)
    block_file(monkeypatch, bus.messages_dir / f"{event.id}.json")
    assert question(bus).meta["epoch_at_send"] is None
    assert check(bus) == 3


def test_plain_check_keeps_existing_read_error_behavior(bus, monkeypatch):
    question(bus)

    def broken(self):
        raise OSError("whole read failure")

    monkeypatch.setattr(Store, "valid_messages", broken)
    assert main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", "q-1140"]) == 2


def test_prune_and_new_barrier_protect_old_request(bus, monkeypatch, capsys):
    event = barrier(bus)
    question(bus)
    path = bus.messages_dir / f"{event.id}.json"
    with monkeypatch.context() as fault:
        block_file(fault, path)
        assert check(bus) == 3
        message = capsys.readouterr().out
        assert "agenttalk doctor" in message
        assert message.index("agenttalk barrier bump") < message.index("If it worked, run agenttalk prune --invalid")
        assert "messages/" in message
        assert main(["--root", str(bus.root), "barrier", "bump", "--from", "alice"]) == 0
        assert check(bus) == 3
        assert main(["--root", str(bus.root), "prune", "--invalid"]) == 0
        assert check(bus) == 3
        bus.send(sender="alice", recipient="bob", kind="question", body="new", meta={"request_id": "q-new"})
        assert main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", "q-new", "--epoch"]) == 0


def test_expired_caller_deadline_does_not_wait_for_retry(bus, monkeypatch):
    monkeypatch.setenv("AGENTTALK_LOCK_WAIT_UNTIL", "0")
    calls = []

    def broken():
        calls.append(1)
        raise OSError("unreadable")

    monkeypatch.setattr(bus, "valid_messages", broken)
    with pytest.raises(OSError, match="unreadable"):
        bus.current_epoch()
    assert len(calls) == 1


def test_plain_check_refuses_unreadable_file(bus, monkeypatch):
    question(bus)
    path = bus.messages_dir / "unreadable.json"
    path.write_text("damaged", encoding="utf-8")
    block_file(monkeypatch, path)
    assert main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", "q-1140"]) == 3
    assert check(bus) == 3


def test_json_epoch_refusal_lists_files_and_recovery(bus, monkeypatch, capsys):
    import json

    event = barrier(bus)
    question(bus)
    path = bus.messages_dir / f"{event.id}.json"
    block_file(monkeypatch, path)
    assert check(bus, "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert result["request_id"] == "q-1140" and str(path) in result["files"]
    assert "agenttalk barrier bump" in result["advice"]


def test_retry_does_not_start_after_callers_deadline(bus, monkeypatch):
    import agenttalk.store as store_module

    clock = [0.0]
    calls = []

    def broken():
        calls.append(1)
        raise OSError("read failure")

    monkeypatch.setattr(bus, "valid_messages", broken)
    monkeypatch.setattr(store_module, "_lock_deadline", lambda _: 1.0)
    monkeypatch.setattr(store_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(store_module.time, "sleep", lambda _: clock.__setitem__(0, 1.0))
    with pytest.raises(OSError, match="read failure"):
        bus.current_epoch()
    assert len(calls) == 1


@pytest.mark.parametrize("damage", ["truncated", "zero-filled"])
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_damaged_barrier_refuses_until_bump_then_prune(bus, damage, as_json, capsys):
    import json

    question(bus)
    event = barrier(bus)
    path = bus.messages_dir / f"{event.id}.json"
    assert check(bus) == 3
    original = path.read_bytes()
    path.write_bytes(original[:len(original) // 2] if damage == "truncated" else b"\0" * len(original))
    capsys.readouterr()
    assert check(bus, *(["--json"] if as_json else [])) == 3
    output = capsys.readouterr().out
    if as_json:
        assert str(path) in json.loads(output)["files"]
    else:
        assert path.name in output
    assert main(["--root", str(bus.root), "barrier", "bump", "--from", "alice"]) == 0
    assert check(bus) == 3
    assert main(["--root", str(bus.root), "prune", "--invalid"]) == 0
    capsys.readouterr()
    assert check(bus, "--json") == 3
    assert json.loads(capsys.readouterr().out)["epoch"]["state"] == "previous-epoch"
    bus.send(sender="alice", recipient="bob", kind="question", body="new", meta={"request_id": "q-new"})
    assert main(["--root", str(bus.root), "check", "--for", "bob", "--to-request", "q-new", "--epoch"]) == 0


def test_slow_first_read_does_not_consume_retry_wait(bus, monkeypatch):
    import agenttalk.store as store_module

    event = barrier(bus)
    path = bus.messages_dir / f"{event.id}.json"
    block_file(monkeypatch, path, once=True)
    clock = [0.0]
    calls = []
    real = bus.valid_messages

    def slow_read():
        calls.append(1)
        result = real()
        if len(calls) == 1:
            clock[0] += 0.2
        return result

    monkeypatch.setattr(bus, "valid_messages", slow_read)
    monkeypatch.setattr(store_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(store_module.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    assert bus.current_epoch() == event.id
    assert len(calls) == 2


@pytest.mark.parametrize("contents", [b"{}", b"null"], ids=["object", "null"])
@pytest.mark.parametrize("is_barrier", [False, True], ids=["message", "barrier"])
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_invalid_message_shape_refuses_epoch_check(bus, contents, is_barrier, as_json, capsys):
    import json

    question(bus)
    event = barrier(bus) if is_barrier else bus.send(
        sender="alice", recipient="bob", kind="message", body="ordinary"
    )
    path = bus.messages_dir / f"{event.id}.json"
    path.write_bytes(contents)
    capsys.readouterr()

    assert check(bus, *(["--json"] if as_json else [])) == 3
    output = capsys.readouterr().out
    if as_json:
        assert str(path) in json.loads(output)["files"]
    else:
        assert path.name in output


@pytest.mark.parametrize("failure", ["file", "history"])
def test_epoch_json_unreadable_keeps_stable_envelope(bus, monkeypatch, capsys, failure):
    import json

    event = barrier(bus)
    question(bus)
    if failure == "file":
        path = bus.messages_dir / f"{event.id}.json"
        block_file(monkeypatch, path)
    else:
        def broken(self):
            raise OSError("whole history unavailable")

        monkeypatch.setattr(Store, "_epoch_history", broken)
    assert check(bus, "--json") == 3
    result = json.loads(capsys.readouterr().out)
    assert result["request_id"] == "q-1140"
    assert result["state"] == "unreadable"
    assert result["rescind"] is None
    if failure == "file":
        assert str(path) in result["files"]
    else:
        assert result["error"] == "whole history unavailable"
    assert "agenttalk doctor" in result["advice"]
