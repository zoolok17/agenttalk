"""#171: a wrapper answer waits for the operation lock like a send does, and never past the time limit of its caller."""

import contextlib
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from test_owed_action_detection import (
    _gate,
    _question,
    _record,
    _record_captured_intent,
    _record_delivery_exhaustion,
)
from test_owed_action_detection import (
    _store as _captured_store,
)

from test_wrapper_lock_contention import CountedDriver, Health, _bus, _inactive_gate, _replies, _run

from agenttalk import store as store_mod
from agenttalk.reply_transport import operation_digest_for
from agenttalk.store import LockContention, Store
from agenttalk.wrapper import draft_proof, obligations

LIMIT = "AGENTTALK_LOCK_WAIT_UNTIL"
OPERATION = "operation-publication.lock"
WINDOWS = 6


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


def _answer(store, number=0, sender="alpha"):
    body, meta = f"answer {number}", {"request_id": f"q-{number}"}
    digest = operation_digest_for(meta, operation="terminal", body=body, kind="message", recipient="beta")
    return store.send_operation(
        sender=sender, recipient="beta", body=body, kind="message", meta=meta,
        operation_nonce=f"{number:032x}", operation_digest=digest,
    )  # fmt: skip


def _bodies(store):
    return [m.body for m in store.messages_for("beta")]


def _turn(store):
    return store_mod._read_turn(store.state_dir / f".{OPERATION}.generation")


def _unlucky(monkeypatch, *, lost, others_move=True):
    """The next ``lost`` waits for the operation lock end without it; no clock and no sleep."""
    real, waits, busy = Store._exclusive_lock, [], []

    @contextlib.contextmanager
    def lock(self, path, **kwargs):
        if path.name == OPERATION and not busy:
            if len(waits) < lost:
                waits.append("lost")
                if others_move:
                    busy.append(1)
                    _answer(self, 100 + len(waits))  # another answer has its turn
                    busy.clear()
                raise LockContention("could not acquire the lock", what="wrapper operation publication")
            waits.append("got")
        with real(self, path, **kwargs):
            yield

    monkeypatch.setattr(Store, "_exclusive_lock", lock)
    return waits


@contextlib.contextmanager
def _holder(store, code):
    """A process of its own that holds a lock until the block ends."""
    prelude = "import sys,time; from agenttalk.store import Store; s=Store(sys.argv[1]); op=s.state_dir/sys.argv[2]\n"
    with subprocess.Popen(
        [sys.executable, "-c", prelude + code, str(store.root), OPERATION],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as child:  # fmt: skip
        try:
            assert child.stdout.readline().strip() == "held"
            yield child
        finally:
            child.communicate(timeout=60)  # its input ends, so it lets go; on Windows the venv's Python is a grandchild


HOLD = "with {lock}:\n    print('held', flush=True); sys.stdin.readline()\n"
HOLD_OPERATION = HOLD.format(lock="s._exclusive_lock(op)")


# -------------------------------------------------------------------------------------------- waiting like a send
@pytest.mark.parametrize("lost", [1, WINDOWS - 1])
def test_an_answer_waits_on_while_others_get_through(store, monkeypatch, lost):
    waits = _unlucky(monkeypatch, lost=lost)
    message, published = _answer(store)
    assert published and waits == ["lost"] * lost + ["got"]
    assert sorted(_bodies(store)) == sorted(["answer 0", *(f"answer {101 + i}" for i in range(lost))])
    assert _answer(store) == (message, False)  # the same operation again is still the same message


def test_an_answer_gives_up_after_two_quiet_waits(store, monkeypatch):
    waits = _unlucky(monkeypatch, lost=99, others_move=False)
    with pytest.raises(LockContention, match=r"in 2 tries; no other sender got through; nothing moved for 20 seconds"):
        _answer(store)
    assert waits == ["lost", "lost"] and _bodies(store) == []


def test_an_answer_gives_up_at_the_firm_limit(store, monkeypatch):
    waits = _unlucky(monkeypatch, lost=99)
    with pytest.raises(LockContention, match=r"in 6 tries; other senders got through"):
        _answer(store)
    assert waits == ["lost"] * WINDOWS and "answer 0" not in _bodies(store)


def test_an_answer_under_another_store_lock_keeps_the_single_wait(store, monkeypatch):
    waits = _unlucky(monkeypatch, lost=99)
    with store._exclusive_lock(store.state_dir / "alpha.unsent-drafts.lock"), pytest.raises(LockContention):
        _answer(store)
    assert waits == ["lost"]


def test_saving_an_answer_before_it_is_sent_waits_the_same_way(store, monkeypatch):
    waits = _unlucky(monkeypatch, lost=2)
    digest = operation_digest_for({}, operation="terminal", body="kept", kind="message", recipient="beta")
    store.record_operation_intent(sender="alpha", operation_nonce="a" * 32, operation_digest=digest, body="kept")
    assert waits == ["lost", "lost", "got"]


def test_a_compliance_notice_keeps_the_single_wait(tmp_path, monkeypatch):
    """As for the other notices of a wrapper: two long waits in a row would age its heartbeat."""
    bus = _captured_store(tmp_path)
    gate = _gate(bus)
    for index in range(2):
        _record_delivery_exhaustion(bus, gate, request_id=f"q-notice-{index}", compliance_dominant=True)
    _question(bus, "q-notice-3")
    record = _record(bus)
    admitted = gate.admit_or_finalize(record)
    permit = gate.reserve_dispatch(admitted, purpose="initial")
    gate.dispatch_record(record, permit)
    gate.mark_dispatch_result(permit, action_attempted=False)
    revision = gate.resolve(record).scoped_revision
    waits = _unlucky(monkeypatch, lost=99, others_move=False)
    gate.delivery_failed(record, admitted.key, reason="third compliance exhaustion", expected_revision=revision)
    assert waits == ["lost"]


def test_a_damaged_proof_notice_keeps_the_single_wait(store, monkeypatch):
    """The loop sends it outside its own lock retries, where nothing keeps the heartbeat fresh during a long wait."""
    store.set_role("beta", "lead")
    folder = store.state_dir / "draft-proofs"
    folder.mkdir()
    (folder / f"alpha.corrupt-{'a' * 32}.pending.bad").write_text("damaged", encoding="utf-8")

    def notices():
        return [m.subject for m in store.messages_for("beta") if m.subject]

    waits = _unlucky(monkeypatch, lost=1)
    draft_proof.notify_pending(store, "alpha")
    assert waits == ["lost"] and notices() == []
    draft_proof.notify_pending(store, "alpha")  # the next look of the loop sends it
    assert waits == ["lost", "got"] and notices() == ["damaged draft proof"]


def test_a_batch_of_damaged_proof_notices_stops_after_one_slow_wait(store, monkeypatch):
    """Nothing renews the heartbeat between two notices, so slow waits must not add up inside one look."""
    store.set_role("beta", "lead")
    folder = store.state_dir / "draft-proofs"
    folder.mkdir()
    for number in range(4):
        (folder / f"alpha.corrupt-{number:032x}.pending.bad").write_text("damaged", encoding="utf-8")
    clock, wait, real = [0.0], [9.0], Store._operation_turn

    @contextlib.contextmanager
    def turn(self, *args, **kwargs):
        clock[0] += wait[0]  # the lock is won, but only after this long
        with real(self, *args, **kwargs):
            yield

    monkeypatch.setattr(Store, "_operation_turn", turn)
    monkeypatch.setattr(draft_proof, "time", SimpleNamespace(monotonic=lambda: clock[0]), raising=False)

    def notices():
        return [m.meta["request_id"] for m in store.messages_for("beta") if m.subject == "damaged draft proof"]

    for look in (1, 2):
        draft_proof.notify_pending(store, "alpha")
        assert (len(notices()), clock[0]) == (look, look * 9.0)  # one slow wait for each look, and the next goes on
    wait[0] = 0.0
    draft_proof.notify_pending(store, "alpha")  # quick waits: all the rest go out together
    assert sorted(notices()) == [f"proof-{number:032x}" for number in range(4)]


def test_four_holders_in_a_row_longer_than_ten_seconds(store):
    """Real processes and real time: 4 x 3 s, so a wait of 10 s is not enough for the last one."""
    code = (
        "from agenttalk.reply_transport import operation_digest_for as d\n"
        "n=int(sys.argv[3]); body=f'answer {n}'; meta={'request_id': f'q-{n}'}\n"
        "real=s.send\n"
        "def slow(**k):\n    time.sleep(3); return real(**k)\n"
        "s.send=slow\n"
        "print('ready', flush=True); sys.stdin.readline()\n"
        "s.send_operation(sender='alpha', recipient='beta', body=body, kind='message', meta=meta,\n"
        "    operation_nonce=f'{n:032x}',\n"
        "    operation_digest=d(meta, operation='terminal', body=body, kind='message', recipient='beta'))\n"
    )
    prelude = "import sys,time; from agenttalk.store import Store; s=Store(sys.argv[1])\n"
    children = [
        subprocess.Popen([sys.executable, "-c", prelude + code, str(store.root), OPERATION, str(n)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for n in range(1, 6)
    ]  # fmt: skip
    try:
        for child in children:
            assert child.stdout.readline().strip() == "ready"
        began = time.monotonic()
        for child in children:
            child.stdin.write("go\n")
            child.stdin.flush()
        results = [(child.communicate(timeout=60)[1], child.returncode) for child in children]
        elapsed = time.monotonic() - began
    finally:
        for child in children:
            child.kill()
    assert [code for _, code in results] == [0] * 5, results
    assert elapsed > 14  # five turns of 3 s: the last one waited for four others
    assert sorted(_bodies(store)) == [f"answer {n}" for n in range(1, 6)]


def test_a_holder_that_stops_is_not_waited_for_longer_than_two_windows(store, monkeypatch):
    monkeypatch.setattr(store_mod, "_RETIREMENT_LOCK_TIMEOUT", 0.5)
    with _holder(store, HOLD_OPERATION):
        began = time.monotonic()
        with pytest.raises(LockContention, match=r"nothing moved for 1 seconds; nothing was published"):
            _answer(store)
        assert 1.0 <= time.monotonic() - began < 5
    assert _bodies(store) == []
    assert _answer(store)[1]  # the holder is gone: the next try gets through


def test_a_wrapper_that_waits_for_its_turn_shows_that_it_is_alive(tmp_path, monkeypatch):
    """The supervisor restarts a wrapper whose heartbeat is 120 s old; a whole wait alone may take 60 s."""
    bus, message = _bus(tmp_path)
    health, beats, at_turn = Health(), [], []

    def heartbeat():
        beats.append(1)
        if len(waits) == 2:
            raise LockContention("the lease lock is busy")  # the next sign of life comes after the next wait

    waits = []
    driver = CountedDriver(on_complete=lambda: waits.append("turn"))
    real, busy = Store._exclusive_lock, []

    @contextlib.contextmanager
    def lock(self, path, **kwargs):
        if path.name == OPERATION and not busy and 1 <= len(waits) <= 3:
            at_turn.append(len(beats))
            waits.append("lost")
            busy.append(1)
            _answer(Store(self.root), len(waits), sender="alpha")
            busy.clear()
            raise LockContention("busy", what="wrapper operation publication")
        with real(self, path, **kwargs):
            yield

    monkeypatch.setattr(Store, "_exclusive_lock", lock)
    assert _run(bus, _inactive_gate(bus), driver, health, heartbeat=heartbeat) == 1
    assert waits == ["turn", "lost", "lost", "lost"]
    assert at_turn == [at_turn[0], at_turn[0] + 1, at_turn[0] + 2]  # one sign of life after each lost wait
    assert [m.body for m in _replies(bus) if m.kind == "message"] == ["the answer"]
    assert health.contended_phases() == [] and bus.cursor("beta") == message.id
    assert bus.on_lock_wait is None


# ----------------------------------------------------------------------------------------------- what counts as a turn
def test_a_finished_answer_and_a_failed_one_are_turns(store):
    assert _turn(store) == b""
    _answer(store)
    first = _turn(store)
    with pytest.raises(ValueError, match="different payload"):
        body = "something else"
        digest = operation_digest_for({}, operation="terminal", body=body, kind="message", recipient="beta")
        store.send_operation(sender="alpha", recipient="beta", body=body, kind="message", meta={},
                             operation_nonce="0" * 32, operation_digest=digest)  # fmt: skip
    assert first and _turn(store) not in (b"", first)


def test_a_holder_that_only_waited_for_the_next_lock_is_not_a_turn(store, monkeypatch):
    _answer(store)
    before = _turn(store)

    @contextlib.contextmanager
    def busy(self, **kwargs):
        raise LockContention("publication busy", what="message publication")
        yield

    monkeypatch.setattr(Store, "_message_publication_lock", busy)
    with pytest.raises(LockContention, match=r"(?s)^Nothing was sent\..*publication busy"):
        _answer(store, 1)
    assert before and _turn(store) == before


def test_a_compaction_batch_is_a_turn_and_keeps_its_single_wait(store, monkeypatch):
    _answer(store)
    before = _turn(store)
    store.archive_messages_batched(lambda: "")
    assert _turn(store) not in (b"", before)
    waits = _unlucky(monkeypatch, lost=99)
    with pytest.raises(LockContention, match="^could not acquire the lock$"):
        store.archive_messages_batched(lambda: "")
    assert waits == ["lost"]


# --------------------------------------------------------------------------------------------- the limit of the caller
@pytest.mark.parametrize(
    "lock", ["s._exclusive_lock(op)", "s._retirement_lock()", "s._message_publication_lock()"],
    ids=["operation", "retirement", "publication"],
)  # fmt: skip
def test_every_wait_ends_before_the_limit_of_the_caller(store, monkeypatch, lock):
    with _holder(store, HOLD.format(lock=lock)):
        until = time.time() + 1.5
        monkeypatch.setenv(LIMIT, repr(until))
        with pytest.raises(LockContention) as refused:
            _answer(store)
        assert until - 0.1 <= time.time() < until + 1.5
    if "op" in lock:
        assert "stopped at the time limit of its caller" in str(refused.value)
        assert "nothing was published" in str(refused.value)
    assert _bodies(store) == []


def test_the_wait_for_a_first_number_ends_before_the_limit_of_the_caller(store, monkeypatch):
    """#1131: a new request waits for the publication lock to take its number, before it waits for its turn."""
    with _holder(store, HOLD.format(lock="s._message_publication_lock()")):
        until = time.time() + 1.5
        monkeypatch.setenv(LIMIT, repr(until))
        with pytest.raises(LockContention, match=r"(?s)^Nothing was sent\..*stopped at the time limit of its caller"):
            store.send(sender="alpha", recipient="beta", kind="task", body="work", meta={"request_id": "tk-1"})
        assert until - 0.1 <= time.time() < until + 1.5
    assert _bodies(store) == []


def test_after_the_limit_there_is_no_second_try(store, monkeypatch):
    monkeypatch.setenv(LIMIT, repr(time.time() - 5))
    waits = _unlucky(monkeypatch, lost=99)
    with pytest.raises(LockContention, match=r"in 1 try; other senders got through; stopped at the time limit"):
        _answer(store)
    assert waits == ["lost"]


def test_after_the_limit_a_free_lock_is_still_taken(store, monkeypatch):
    monkeypatch.setenv(LIMIT, repr(time.time() - 5))
    assert _answer(store)[1]
    assert _bodies(store) == ["answer 0"]
    assert not (store.state_dir / OPERATION).exists()


@pytest.mark.parametrize(
    ("step", "left", "lost", "reason"),
    [
        (0.015625, 0.0074, 2, "in 2 tries; no other sender got through; stopped at the time limit of its caller"),
        (0.015625, 0.0, 1, "in 1 try; no other sender got through; stopped at the time limit of its caller"),
        (0.015625, 0.020, 2, "in 2 tries; no other sender got through; nothing moved for 20 seconds"),
        (1e-7, 0.001, 2, "in 2 tries; no other sender got through; nothing moved for 20 seconds"),
    ],
    ids=["within-one-step", "limit-reached", "more-than-a-step", "fine-clock"],
)
def test_a_wait_that_ends_one_clock_step_early_names_the_limit_of_the_caller(
    store, monkeypatch, step, left, lost, reason
):
    """#1268: the wait ends by one clock and the limit is read from another, which may not have moved on yet."""
    wall, ran = [1000.0], []
    monkeypatch.setattr(store_mod, "time", SimpleNamespace(
        time=lambda: wall[0],
        monotonic=lambda: wall[0] - 500,
        get_clock_info=lambda name: SimpleNamespace(resolution=step),
    ))  # fmt: skip
    monkeypatch.setenv(LIMIT, repr(1000.0 + 10 * lost + left))

    @contextlib.contextmanager
    def take():
        wall[0] += 10
        ran.append("lost")
        raise LockContention("could not acquire the lock", what="wrapper operation publication")
        yield

    with pytest.raises(LockContention, match=reason), store._patient_lock(take, store.state_dir / "no-turn-yet"):
        pass
    assert ran == ["lost"] * lost


def test_with_one_clock_step_left_there_is_still_a_next_try(store, monkeypatch):
    """#1268: only the reason allows for the step. A lock that is free on the next try still sends the message."""
    monkeypatch.setattr(store_mod, "_caller_time_left", lambda: 0.0074)
    monkeypatch.setattr(store_mod.time, "get_clock_info", lambda name: SimpleNamespace(resolution=0.015625))
    waits = _unlucky(monkeypatch, lost=1, others_move=False)
    assert _answer(store)[1]
    assert waits == ["lost", "got"] and _bodies(store) == ["answer 0"]


@pytest.mark.parametrize("value", ["", "soon", "nan", "inf"])
def test_an_unusable_limit_is_no_limit(store, monkeypatch, value):
    monkeypatch.setenv(LIMIT, value)
    waits = _unlucky(monkeypatch, lost=2)
    assert _answer(store)[1] and waits == ["lost", "lost", "got"]


def _captured(tmp_path):
    store = _captured_store(tmp_path)
    _question(store)
    gate, record = _gate(store), _record(store)
    admitted = gate.admit_or_finalize(record)
    permit = gate.reserve_dispatch(admitted, purpose="initial")
    gate.dispatch_record(record, permit)
    permit.draft_path.write_text("captured answer", encoding="utf-8")
    _record_captured_intent(store, gate, permit)
    gate.mark_dispatch_result(permit, action_attempted=True, action_infra=True)
    assert gate.record_retry_barrier(
        admitted.key, category="operation_infra", expected_revision=gate.resolve(record).scoped_revision
    )
    return store, gate, permit, record


def test_the_captured_answer_tells_its_process_when_to_stop_waiting(tmp_path, monkeypatch):
    _, gate, permit, record = _captured(tmp_path)
    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs, now=time.time())
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(obligations.subprocess, "run", run)
    assert gate.retry_captured_operation(permit, record) is False  # a stopped process is one failed try, not a crash
    assert seen["timeout"] == 30
    assert float(seen["env"][LIMIT]) == pytest.approx(seen["now"] + 20, abs=1)


def test_a_real_captured_answer_gives_up_by_itself_and_reaches_its_next_try(tmp_path, monkeypatch):
    store, gate, permit, record = _captured(tmp_path)
    monkeypatch.setattr(obligations, "_CAPTURED_RETRY_SECONDS", 28.0, raising=False)  # 18 s waiting, 10 s left
    finished = []
    real = subprocess.run

    def run(argv, **kwargs):
        finished.append(real(argv, **kwargs))
        return finished[-1]

    monkeypatch.setattr(obligations.subprocess, "run", run)
    before = len(store.valid_messages())
    with _holder(store, HOLD_OPERATION):
        assert gate.retry_captured_operation(permit, record) is False
    assert finished[0].returncode != 0 and "time limit of its caller" in finished[0].stderr
    assert len(store.valid_messages()) == before
    assert gate.retry_captured_operation(permit, record) is True, finished[-1].stderr
    assert [m.body for m in store.valid_messages()][before:] == ["captured answer"]
