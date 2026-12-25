"""#1327: a program started for one request waits for a busy lock instead of ending. A second, real process holds
the lock; only the time the gate waits before it gives up is shortened."""
import contextlib
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from agenttalk.store import LockContention, Store
from agenttalk.wrapper import loop, obligations
from test_1310_blocked_answer import Seat, block_for_good, run_cli
from test_1327_cursor_blocked import held, hold, seat  # noqa: F401  (held and seat are fixtures)

HOLDER = ("import sys, time; from pathlib import Path; from agenttalk.store import Store\n"
          "with Store(Path(sys.argv[1]))._exclusive_lock(Path(sys.argv[2]), timeout=5):\n"
          "    print('held', flush=True); time.sleep(120)\n")


@contextlib.contextmanager
def busy(seat, name: str, *, dies_after: float | None):    # noqa: F811
    """Another process holds the lock ``name``; it dies after ``dies_after`` seconds, or outlives the run."""
    real = Store._exclusive_lock

    def short(store, path, **kwargs):
        return real(store, path, **{**kwargs, "timeout": 0.2})

    folder = seat.store.state_dir / "owed-action"
    folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONPATH": str(Path(loop.__file__).parents[2])}
    other = subprocess.Popen([sys.executable, "-c", HOLDER, str(seat.root), str(folder / name)],
                             stdout=subprocess.PIPE, text=True, env=env)

    def die():
        other.kill()
        other.wait()    # on Linux a killed child that nobody collects still counts as alive, and so does its lock

    timer = threading.Timer(dies_after or 0.0, die)
    try:
        assert other.stdout.readline().strip() == "held"
        with seat.patch.context() as patched:
            patched.setattr(Store, "_exclusive_lock", short)
            if dies_after is not None:
                timer.start()
            yield
    finally:
        timer.cancel()
        other.kill()
        other.wait()
        other.stdout.close()


def one_request(seat, **kwargs) -> tuple[int, list]:    # noqa: F811
    """One program for the request q-1; returns its turns and what it reported about busy locks."""

    def drive(record):
        owed = record.get("owed_action")
        if owed is None:
            return loop.DriveOutcome(ok=True)
        Path(owed["draft_path"]).write_bytes(b"the report\n")
        assert run_cli(seat.root, list(owed["argv"][3:])) == 0
        return loop.DriveOutcome(ok=True, bus_action_attempted=True)

    seat.starts += 1
    fence = f"o{seat.starts}"
    seat.store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence,
                                      "pid": os.getpid()})
    policy = obligations.PolicySnapshot.from_mapping(
        {"schema_version": 1, "agents": {"beta": {"grade": obligations.DETECTION_GRADE}}}, "beta")
    gate = obligations.DetectionCommitGate(seat.store, "beta", policy, fence=fence)
    reports = []
    turns = loop.run_loop(seat.store, "beta", drive, commit_gate=gate, only_request_id="q-1", max_turns=1,
                          idle_interval=0.1, on_one_shot_contention=reports.append, **kwargs)
    return turns, reports


@pytest.fixture
def waiting(tmp_path, monkeypatch) -> Seat:
    return Seat(tmp_path, monkeypatch)


def test_a_busy_ledger_is_waited_for_and_the_request_is_answered_once(waiting):
    with busy(waiting, "ledger.lock", dies_after=1.5):
        turns, reports = one_request(waiting, max_wall=60.0)

    assert (turns, len(waiting.answers())) == (1, 1)
    assert reports[-1:] in ([], [None])    # no busy lock is left to report


def test_a_ledger_that_never_gets_free_ends_the_run_without_a_turn(waiting):
    with busy(waiting, "ledger.lock", dies_after=None):
        turns, _ = one_request(waiting, max_wall=2.0)

    assert (turns, waiting.answers()) == (0, [])
    assert waiting.store.cursor("beta") < waiting.question.id


def test_a_busy_hold_file_is_waited_for(held):    # noqa: F811
    held.full = False

    with busy(held, "proof-health.lock", dies_after=1.5):
        _, reports = one_request(held, max_wall=8.0)

    assert isinstance(reports[0], LockContention)
    assert hold(held) is None
    assert len(held.answers()) == 1


def test_a_hold_file_that_never_gets_free_keeps_the_hold_and_the_one_answer(held):    # noqa: F811
    held.full = False

    with busy(held, "proof-health.lock", dies_after=None):
        turns, reports = one_request(held, max_wall=2.0)

    assert (turns, len(held.answers())) == (0, 1)
    assert isinstance(reports[-1], LockContention)
    assert hold(held)["reason"] == obligations.CURSOR_ACCOUNTING_UNAVAILABLE


def test_a_busy_ledger_does_not_stop_the_lift_of_a_marked_question(seat):    # noqa: F811
    seat.full = False

    with busy(seat, "ledger.lock", dies_after=1.5):
        _, reports = one_request(seat, max_wall=8.0)

    assert isinstance(reports[0], LockContention)
    assert "cursor_projection_blocked" not in seat.admission()
    assert len(seat.answers()) == 1


def test_a_busy_ledger_does_not_stop_the_second_look_at_a_blocked_question(waiting):
    block_for_good(waiting)
    waiting.patch.undo()
    waiting.patch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    waiting.patch.setattr(obligations, "MAX_OPERATION_INFRA_ATTEMPTS", 2)

    with busy(waiting, "ledger.lock", dies_after=1.5):
        turns, reports = one_request(waiting, max_wall=8.0)

    assert isinstance(reports[0], LockContention)
    assert waiting.admission()["state"] == "delivery_failed"
    assert (turns, waiting.answers()) == (0, [])


def test_a_ledger_held_at_the_first_look_is_read_again_and_the_mark_is_lifted(seat):    # noqa: F811
    seat.full = False
    real_look, real_read = obligations.DetectionCommitGate._look_again, Path.read_text
    looking, held_reads = [], [1]

    def look(gate, record):
        looking.append(1)
        try:
            return real_look(gate, record)
        finally:
            looking.pop()

    def read_text(path, *args, **kwargs):
        if looking and held_reads[0] and path.name == "ledger.json":
            held_reads[0] = 0
            raise PermissionError(13, "held by another program")
        return real_read(path, *args, **kwargs)

    seat.patch.setattr(obligations.DetectionCommitGate, "_look_again", look)
    seat.patch.setattr(Path, "read_text", read_text)

    one_request(seat, max_wall=8.0)

    assert held_reads == [0]
    assert "cursor_projection_blocked" not in seat.admission()
    assert len(seat.answers()) == 1
