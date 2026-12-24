"""#1184: when only the lock's clean-up is blocked, the command reports its saved work instead of "retry".

A real second handle, which lets nobody else open the file, blocks the lock's guard. It is opened at the moment the
release starts, or before the command for the opposite case. Only the waiting time is shortened."""

from __future__ import annotations

import contextlib
import errno
import logging
import os
from pathlib import Path

import pytest

from agenttalk import cli, close, gates, store as store_mod
from agenttalk.store import Store

windows_only = pytest.mark.skipif(os.name != "nt", reason="only Windows refuses a second open of a held file")


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    store.set_operator_facing("lead")
    store.send(
        sender="beta",
        recipient="lead",
        kind="question",
        body="should I proceed?",
        meta={"needs_operator": "true", "request_id": "esc-1"},
    )
    real_deadline = store_mod._lock_deadline
    monkeypatch.setattr(store_mod, "_lock_deadline", lambda timeout: real_deadline(min(timeout, 0.3)))
    yield store
    with store_mod._STRANDED_MARKERS_LOCK:
        entries = list(store_mod._STRANDED_MARKERS.values())
    for path, _identity, generation in entries:
        if tmp_path in path.parents:
            store_mod._forget_stranded_marker(path, generation)


def _guard(lock: Path) -> Path:
    return lock.with_name(f".{lock.name}.generation")


@contextlib.contextmanager
def _held(path: Path):
    import _winapi

    handle = _winapi.CreateFile(str(path), 0x80000000, 0, 0, 3, 0, 0)  # read, shared with nobody, must exist
    try:
        yield
    finally:
        _winapi.CloseHandle(handle)


@contextlib.contextmanager
def _held_from_release(monkeypatch, lock_name: str):
    """Hold the guard of `lock_name` from the moment its release starts; yields the locks whose guard was held."""
    real_release, blocked = Store._release_owned_marker, []
    with contextlib.ExitStack() as handles, monkeypatch.context() as patch:

        def release(self, lock, *args, **kwargs):
            if lock.name == lock_name and not blocked:
                assert lock.exists()
                handles.enter_context(_held(_guard(lock)))
                blocked.append(lock)
            return real_release(self, lock, *args, **kwargs)

        patch.setattr(Store, "_release_owned_marker", release)
        yield blocked


def _answers(store: Store) -> list[str]:
    return [m.body for m in store.valid_messages() if m.meta.get("operator_answer")]


COMMANDS = {
    "gate set": (
        ["gate", "set", "--name", "qa", "--status", "red", "--from", "lead", "--evidence", "ran it"],
        lambda store: [gate["status"] for gate in gates.load_gate_state(store.root)["gates"].values()],
        ["red"],
        3,
    ),
    "close open": (
        ["close", "open", "--id", "rel", "--from", "lead", "--scope", "release", "--revision", "a" * 40],
        lambda store: [path.stem for path in close.closes_dir(store).glob("*.json")],
        ["rel"],
        3,
    ),
    "relay operator-answer": (
        ["relay", "operator-answer", "--from", "lead", "--to-request", "esc-1", "-m", "proceed", "--quiet"],
        _answers,
        ["proceed"],
        2,
    ),
}
LOCKS = {
    "gate set": ["config.lock", ".acceptance-write.lock"],
    "close open": [".rel.lock", ".acceptance-write.lock"],
    "relay operator-answer": ["config.lock", ".acceptance-write.lock"],
}


@windows_only
@pytest.mark.parametrize(("command", "lock_name"), [(c, name) for c, names in LOCKS.items() for name in names])
def test_a_guard_blocked_only_at_release_reports_the_saved_work(
    store, monkeypatch, capsys, caplog, command, lock_name
) -> None:
    argv, saved, expected, _refused = COMMANDS[command]
    capsys.readouterr()
    with caplog.at_level(logging.WARNING), _held_from_release(monkeypatch, lock_name) as blocked:
        code = cli.main(["--root", str(store.root), *argv])
        [lock] = blocked
        assert lock.exists()  # the marker could not be removed while the guard is held
    out, err = capsys.readouterr()
    assert (code, saved(store)) == (0, expected)
    assert out and "HOLD - " not in err and "Retry" not in err and "no answer was sent" not in err
    [warning] = [r.getMessage() for r in caplog.records if "marker left behind" in r.getMessage()]
    assert str(lock) in warning and str(_guard(lock)) in warning and "held by another program" in warning
    assert "what it saved is kept" in warning and "cleaned up later" in warning
    assert store.complete_stranded_lock_releases() == 1 and not lock.exists()


@windows_only
@pytest.mark.parametrize(
    ("command", "lock_name"),
    [("gate set", "config.lock"), ("close open", ".acceptance-write.lock"), ("relay operator-answer", "config.lock")],
)
def test_a_guard_blocked_before_the_work_still_saves_nothing(store, capsys, caplog, command, lock_name) -> None:
    argv, saved, _expected, refused = COMMANDS[command]
    with store._config_lock():
        pass  # creates both guard files
    [guard] = [path for path in store.dir.rglob("*.generation") if path == _guard(path.with_name(lock_name))]
    capsys.readouterr()
    with caplog.at_level(logging.WARNING), _held(guard):
        assert cli.main(["--root", str(store.root), *argv]) == refused
    err = capsys.readouterr().err
    assert saved(store) == [] and "concurrent" not in err and "what it saved is kept" not in caplog.text
    if refused == 3:
        assert "HOLD - could not take the lock: " in err and str(guard) in err and "held by another program" in err
    else:
        assert "no answer was sent" in err


@windows_only
def test_the_next_command_removes_the_marker_left_behind(store, monkeypatch) -> None:
    argv = COMMANDS["gate set"][0]
    with _held_from_release(monkeypatch, "config.lock") as blocked:
        assert cli.main(["--root", str(store.root), *argv]) == 0
    assert blocked[0].exists()
    assert cli.main(["--root", str(store.root), *argv]) == 0
    assert not blocked[0].exists()


@windows_only
def test_an_error_of_the_work_itself_still_reaches_the_caller(store, monkeypatch, caplog) -> None:
    lock = store.state_dir / "work.lock"
    with caplog.at_level(logging.WARNING), _held_from_release(monkeypatch, lock.name) as blocked:
        with pytest.raises(ValueError, match="the work failed"):
            with store._exclusive_lock(lock):
                raise ValueError("the work failed")
    assert blocked and "marker left behind" in caplog.text and "saved" not in caplog.text


FAILURES = {
    "timeout": TimeoutError(errno.ETIMEDOUT, "the drive did not answer"),
    "other": OSError(errno.EIO, "the drive did not answer"),
}


@contextlib.contextmanager
def _drive_fails(monkeypatch, failure: OSError, lock_names: list[str], step: str = "_release_owned_marker"):
    """The operating system fails while these locks are given back (or, for another `step`, while they are taken)."""
    real = getattr(Store, step)

    def refuse(*_args, **_kwargs):
        raise failure

    def wrapped(self, lock, *args, **kwargs):
        with monkeypatch.context() as inner:
            if lock.name in lock_names:
                inner.setattr(store_mod, "_open_existing_lock_file", refuse)
            return real(self, lock, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Store, step, wrapped)
        yield


@pytest.mark.parametrize("failure", list(FAILURES))
@pytest.mark.parametrize("which", ["inner", "outer", "both"])
@pytest.mark.parametrize("command", list(COMMANDS))
def test_an_error_of_the_drive_at_release_never_reads_as_work_not_done(
    store, monkeypatch, capsys, caplog, command, which, failure
) -> None:
    argv, saved, expected, _refused = COMMANDS[command]
    inner, outer = LOCKS[command]
    names = {"inner": [inner], "outer": [outer], "both": [inner, outer]}[which]
    capsys.readouterr()
    with caplog.at_level(logging.WARNING), _drive_fails(monkeypatch, FAILURES[failure], names):
        code = cli.main(["--root", str(store.root), *argv])
    out, err = capsys.readouterr()
    assert saved(store) == expected
    for false_claim in ("HOLD - ", "Retry", "retry", "could not take", "could not acquire", "no answer was sent"):
        assert false_claim not in err
    said = caplog.text if command == "relay operator-answer" else err
    assert "do not repeat it" in said and "the drive did not answer" in said
    if command == "relay operator-answer":  # the answer is known to be sent, so that is the result
        assert code == 0 and "request_id=esc-1" in out
    else:
        assert code == 2


@pytest.mark.parametrize("command", list(COMMANDS))
def test_a_timeout_of_the_drive_before_the_work_still_reads_as_not_acquired(store, monkeypatch, capsys, command):
    argv, saved, _expected, refused = COMMANDS[command]
    capsys.readouterr()

    def refuse(*_args, **_kwargs):
        raise FAILURES["timeout"]

    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "_open_existing_lock_file", refuse)
        assert cli.main(["--root", str(store.root), *argv]) == refused
    err = capsys.readouterr().err
    assert saved(store) == [] and "do not repeat it" not in err
    assert "could not take the lock" in err or "no answer was sent" in err


@pytest.mark.parametrize("failure", list(FAILURES))
def test_an_error_of_the_drive_at_release_is_raised_as_a_release_error(store, monkeypatch, failure) -> None:
    lock = store.state_dir / "work.lock"
    with _drive_fails(monkeypatch, FAILURES[failure], [lock.name]), pytest.raises(OSError) as caught:
        with store._exclusive_lock(lock):
            pass
    assert type(caught.value) is store_mod.LockReleaseError and not isinstance(caught.value, TimeoutError)
    assert caught.value.__cause__ is FAILURES[failure] and str(lock) in str(caught.value)
    assert store.complete_stranded_lock_releases() == 1 and not lock.exists()


@pytest.mark.parametrize("marker", ["left", "gone"])
@pytest.mark.parametrize("failure", list(FAILURES))
def test_an_error_of_the_drive_at_release_does_not_hide_the_error_of_the_work(
    store, monkeypatch, caplog, failure, marker
) -> None:
    lock = store.state_dir / "work.lock"
    with caplog.at_level(logging.WARNING), _drive_fails(monkeypatch, FAILURES[failure], [lock.name]):
        with pytest.raises(ValueError, match="the work failed"):
            with store._exclusive_lock(lock):
                if marker == "gone":
                    monkeypatch.setattr(store_mod, "_same_file", lambda *_args: False)
                raise ValueError("the work failed")
    assert "the drive did not answer" in caplog.text and "do not repeat it" not in caplog.text


def test_a_close_that_changed_meanwhile_is_still_called_a_conflict(capsys) -> None:
    assert cli._close_conflict_result("ack", close.CloseConflict("generation changed")) == 3
    err = capsys.readouterr().err
    assert "concurrent close update conflict: generation changed. Reload the close and retry." in err


OPEN_CLOSE = COMMANDS["close open"][0]
PUBLISH = ["close", "publish", "--id", "rel", "--from", "lead", "--verdict"]
REFUSALS = {  # a command that ends normally under its locks with a refusal: nothing was saved
    "relay operator-answer": (
        ["relay", "operator-answer", "--from", "lead", "--to-request", "esc-none", "-m", "proceed", "--quiet"],
        "no answer was sent",
        LOCKS["relay operator-answer"],
    ),
    "close publish": ([*PUBLISH, "go"], "refusing GO", [".rel.lock", ".acceptance-write.lock"]),
}


def _published(store: Store) -> list:
    return [close.load_close(store, "rel").get("status") == close.PUBLISHED]


@pytest.mark.parametrize("failure", list(FAILURES))
@pytest.mark.parametrize("command", list(REFUSALS))
def test_a_refusal_whose_lock_cannot_be_given_back_is_never_called_saved(
    store, monkeypatch, capsys, caplog, command, failure
) -> None:
    argv, refusal, names = REFUSALS[command]
    if command == "close publish":
        assert cli.main(["--root", str(store.root), *OPEN_CLOSE]) == 0
    capsys.readouterr()
    with caplog.at_level(logging.WARNING), _drive_fails(monkeypatch, FAILURES[failure], names):
        code = cli.main(["--root", str(store.root), *argv])
    err = capsys.readouterr().err
    assert code != 0 and refusal in err and "the drive did not answer" in err + caplog.text
    if command == "close publish":
        assert _published(store) == [False] and "retry the same publish command" not in err.lower()
    else:
        assert _answers(store) == []
    for advice in ("do not repeat it", "what it saved is kept"):
        assert advice not in err and advice not in caplog.text


@pytest.mark.parametrize("failure", list(FAILURES))
def test_a_published_close_whose_lock_cannot_be_given_back_says_only_do_not_repeat(
    store, monkeypatch, capsys, caplog, failure
) -> None:
    assert cli.main(["--root", str(store.root), *OPEN_CLOSE]) == 0
    capsys.readouterr()
    with caplog.at_level(logging.WARNING), _drive_fails(monkeypatch, FAILURES[failure], REFUSALS["close publish"][2]):
        code = cli.main(["--root", str(store.root), *PUBLISH, "hold", "--reason", "not yet"])
    err = capsys.readouterr().err
    assert (code, _published(store)) == (2, [True])
    assert "do not repeat it" in err and "the drive did not answer" in err and "retry" not in err.lower()
