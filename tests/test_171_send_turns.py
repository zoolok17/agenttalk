"""#171: a send waits on while the lock keeps changing hands, and gives up when nothing moves or at the firm limit."""

import contextlib
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agenttalk import store as store_mod
from agenttalk.store import LockContention, Store

WINDOWS = 6


@pytest.mark.parametrize("existing", [False, True])
def test_turn_token_with_control_z_is_read_whole(tmp_path, monkeypatch, existing):
    store = _store(tmp_path)
    guard = store.dir / ".retirement.generation"
    if existing:
        guard.write_bytes(b"\0")
    token = b"\x1a\n" + b"x" * 14
    with store._retirement_lock():
        monkeypatch.setattr(store_mod.uuid, "uuid4", lambda: SimpleNamespace(bytes=token))
    assert store_mod._read_turn(guard) == token


def _store(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


def _unlucky(monkeypatch, store, *, lost, others_move=True):
    """The next ``lost`` waits for the retirement lock end without it; no clock and no sleep."""
    real, waits = Store._retirement_lock, []

    @contextlib.contextmanager
    def lock(self, **kwargs):
        if len(waits) < lost:
            waits.append("lost")
            if others_move:
                with real(self, **kwargs):  # another sender has its turn
                    pass
            raise LockContention("could not acquire the generation guard", what="retirement/message publication")
        waits.append("got")
        with real(self, **kwargs):
            yield

    monkeypatch.setattr(Store, "_retirement_lock", lock)
    return waits


@pytest.mark.parametrize("lost", [1, WINDOWS - 1])
def test_a_send_waits_on_while_others_get_through(tmp_path, monkeypatch, lost):
    store = _store(tmp_path)
    waits = _unlucky(monkeypatch, store, lost=lost)
    store.send(sender="alpha", recipient="beta", body="hello")
    assert waits == ["lost"] * lost + ["got"]
    assert [m.body for m in store.messages_for("beta")] == ["hello"]


def test_a_send_gives_up_after_two_waits_when_nothing_moves(tmp_path, monkeypatch):
    store = _store(tmp_path)
    waits = _unlucky(monkeypatch, store, lost=99, others_move=False)
    with pytest.raises(LockContention, match=r"waited .*tries.*nothing moved for 20 seconds"):
        store.send(sender="alpha", recipient="beta", body="hello")
    assert waits == ["lost", "lost"]
    assert list(store.messages_dir.iterdir()) == []


def test_a_send_gives_up_at_the_firm_limit(tmp_path, monkeypatch):
    store = _store(tmp_path)
    waits = _unlucky(monkeypatch, store, lost=99)
    with pytest.raises(LockContention, match=r"waited .* seconds in 6 tries; other senders got through"):
        store.send(sender="alpha", recipient="beta", body="hello")
    assert waits == ["lost"] * WINDOWS
    assert list(store.messages_dir.iterdir()) == []


def test_a_send_under_another_store_lock_keeps_the_single_wait(tmp_path, monkeypatch):
    store = _store(tmp_path)
    waits = _unlucky(monkeypatch, store, lost=99)
    with store.config_lock(), pytest.raises(LockContention):
        store.send(sender="alpha", recipient="beta", body="hello")
    assert waits == ["lost"]


def test_one_failed_wait_is_described_as_one_try(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _unlucky(monkeypatch, store, lost=99)
    with store.config_lock(), pytest.raises(LockContention, match=r"in 1 try;"):
        store.send(sender="alpha", recipient="beta", body="hello")


def test_two_wrapper_notices_with_a_busy_lock_stay_below_restart_limit(tmp_path, monkeypatch):
    from agenttalk import cli
    from agenttalk.wrapper import loop

    store = _store(tmp_path)
    store.set_role("alpha", "lead")
    draft = tmp_path / "unresolved.md"
    draft.write_text("draft", encoding="utf-8")
    real = Store._retirement_lock
    elapsed = [0.0]

    @contextlib.contextmanager
    def busy(self, **kwargs):
        elapsed[0] += 10.0
        with real(self, **kwargs):
            pass  # another sender finishes during each busy wait
        raise LockContention("busy", what="retirement/message publication")
        yield

    monkeypatch.setattr(Store, "_retirement_lock", busy)
    assert loop._notify_stray_reply_draft(store, agent="beta", draft=draft) is False
    info = {"agent": "beta", "msg_id": "m1", "failure_class": "usage_limit",
            "usage_limit": {"notice_key": "park:1", "window": "five_hour"}}
    assert cli._dead_letter_notifier(store, "beta")(info, disposed=False) is False
    assert elapsed[0] == 20.0 and elapsed[0] < 120.0
    assert draft.read_text(encoding="utf-8") == "draft"


def test_quiet_duration_follows_the_number_of_waits(tmp_path, monkeypatch):
    store = _store(tmp_path)
    monkeypatch.setattr(store_mod, "_SEND_LOCK_QUIET_WINDOWS", 3)
    _unlucky(monkeypatch, store, lost=99, others_move=False)
    with pytest.raises(LockContention, match=r"nothing moved for 30 seconds"):
        store.send(sender="alpha", recipient="beta", body="hello")


def test_reset_help_explains_both_send_waits(capsys):
    from agenttalk.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["reset", "--help"])
    assert exc.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "two quiet 10-second waits" in help_text
    assert "up to 60 seconds" in help_text
    assert "waits longer than 10 seconds fails" not in help_text


def test_contention_inside_the_send_is_not_retried(tmp_path, monkeypatch):
    store = _store(tmp_path)
    waits = _unlucky(monkeypatch, store, lost=0)

    @contextlib.contextmanager
    def busy(self, **kwargs):
        raise LockContention("publication busy", what="message publication")
        yield

    monkeypatch.setattr(Store, "_message_publication_lock", busy)
    with pytest.raises(LockContention, match="publication busy"):
        store.send(sender="alpha", recipient="beta", body="hello")
    assert waits == ["got"]


def test_a_holder_that_only_waited_for_the_next_lock_is_not_a_turn(tmp_path):
    store = _store(tmp_path)
    guard = store.dir / ".retirement.generation"
    store.send(sender="alpha", recipient="beta", body="first")
    before = store_mod._read_turn(guard)
    with pytest.raises(LockContention), store._retirement_lock():
        raise LockContention("publication busy", what="message publication")
    assert before and store_mod._read_turn(guard) == before


def test_legacy_one_byte_lock_uses_two_waits_and_reports_no_progress(tmp_path, monkeypatch):
    store = _store(tmp_path)
    guard = store.dir / ".retirement.generation"
    guard.write_bytes(b"\0")
    waits = _unlucky(monkeypatch, store, lost=99, others_move=False)
    with pytest.raises(LockContention, match=r"waited .*tries.*nothing moved for 20 seconds"):
        store.send(sender="alpha", recipient="beta", body="hello")
    assert waits == ["lost", "lost"]
    assert guard.read_bytes() == b"\0"


@pytest.mark.parametrize("movement_windows", [(2,), (2, 4)])
def test_one_quiet_wait_followed_by_a_finished_turn_allows_the_send(tmp_path, monkeypatch, movement_windows):
    store = _store(tmp_path)
    real, waits = Store._retirement_lock, []

    @contextlib.contextmanager
    def lock(self):
        waits.append("try")
        if len(waits) <= movement_windows[-1]:
            if len(waits) in movement_windows:
                with real(self):
                    pass
            raise LockContention("busy", what="retirement/message publication")
        with real(self):
            yield

    monkeypatch.setattr(Store, "_retirement_lock", lock)
    store.send(sender="alpha", recipient="beta", body="hello")
    assert waits == ["try"] * (movement_windows[-1] + 1)
    assert [m.body for m in store.messages_for("beta")] == ["hello"]


def test_retirement_wait_pauses_shrink_to_one_millisecond(tmp_path, monkeypatch):
    store = _store(tmp_path)
    now = [0.0]
    pauses = []

    def clock():
        return now[0]

    def sleep(delay):
        pauses.append(delay)
        now[0] += 1.0

    monkeypatch.setattr(store_mod.time, "monotonic", clock)
    monkeypatch.setattr(store_mod.time, "sleep", sleep)
    monkeypatch.setattr(store_mod, "_try_acquire_file_lock", lambda fd: False)
    with pytest.raises(LockContention):
        with store._retirement_lock(timeout=7):
            pass
    assert pauses[0] == pytest.approx(0.04)
    assert all(a >= b >= 0.001 for a, b in zip(pauses, pauses[1:], strict=False))
    assert pauses[5:] == [0.001, 0.001]


def test_another_process_shows_its_turn_while_the_lock_is_held(tmp_path):
    store = _store(tmp_path)
    guard = store.dir / ".retirement.generation"
    before = store_mod._read_turn(guard)
    code = ("import sys; from agenttalk.store import Store\n"
            "with Store(sys.argv[1])._retirement_lock():\n"
            "    pass\n"
            "with Store(sys.argv[1])._retirement_lock():\n"
            "    print('held', flush=True); sys.stdin.readline()\n")
    with subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as child:
        assert child.stdout.readline().strip() == "held"
        during = store_mod._read_turn(guard)
        with pytest.raises(LockContention), store._retirement_lock(timeout=0):
            pass
        child.kill()  # a crash: the system frees the lock
    assert during not in (b"", before)
    store.send(sender="alpha", recipient="beta", body="after the crash")
    assert store_mod._read_turn(guard) != during


def test_first_number_waits_for_a_long_publication_turn(tmp_path, monkeypatch):
    import threading

    store = _store(tmp_path)
    held, release, attempting, done = (threading.Event() for _ in range(4))
    errors = []
    original = Store._message_publication_lock

    @contextlib.contextmanager
    def observed(self, **kwargs):
        if threading.current_thread().name == "number-waiter":
            attempting.set()
        with original(self, **kwargs):
            yield

    def hold():
        with store._send_lock(), original(store):
            held.set()
            release.wait(20)

    def send():
        try:
            store.send(sender="alpha", recipient="beta", kind="task", body="work", meta={"request_id": "tk-171"})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            done.set()

    monkeypatch.setattr(Store, "_message_publication_lock", observed)
    owner = threading.Thread(target=hold, name="owner")
    waiter = threading.Thread(target=send, name="number-waiter")
    owner.start()
    try:
        assert held.wait(5)
        waiter.start()
        assert attempting.wait(8)
        assert not done.wait(10.7), "the send gave up before the frozen turn finished"
    finally:
        release.set()
        owner.join(8)
        if waiter.ident is not None:
            waiter.join(8)
    assert not owner.is_alive() and not waiter.is_alive()
    assert not errors, errors
    assert [m.body for m in store.messages_for("beta")] == ["work"]


@pytest.mark.parametrize("move, single", [(False, False), (True, False), (False, True)])
def test_first_number_wait_uses_send_queue_policy(tmp_path, monkeypatch, move, single):
    store = _store(tmp_path)
    real, waits = Store._message_publication_lock, []

    @contextlib.contextmanager
    def busy(self, **kwargs):
        waits.append(True)
        if len(waits) <= 2:
            if move:
                with real(self):
                    pass
            raise LockContention(
                "publication busy", what="message publication", lock_file=".message-publication.generation"
            )
        with real(self):
            yield

    monkeypatch.setattr(Store, "_message_publication_lock", busy)
    def send():
        return store.send(sender="alpha", recipient="beta", kind="task", body="work", _single_wait=single,
                          meta={"request_id": "tk-171"})
    if move:
        assert send().body == "work" and len(waits) >= 3
    else:
        with pytest.raises(LockContention, match=r"(?s)^Nothing was sent\..*publication busy"):
            send()
        assert len(waits) == (1 if single else 2)
        assert not store.messages_for("beta")
