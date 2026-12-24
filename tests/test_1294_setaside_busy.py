"""#1294: a continuous wrapper must not end when it cannot set a failed message aside.

Each case runs the real ``run_loop`` with a turn that always fails, puts one fault into the set-aside step, and
then starts the wrapper again. A busy store is waited out in place. A failed write leaves the message first in line
and is tried again without another turn. A set-aside that was cut short is finished: one dead letter, never two.
"""

from __future__ import annotations

import errno
import faulthandler
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import attention
from agenttalk import store as store_module
from agenttalk.cli import main
from agenttalk.store import LockContention, Store
from agenttalk.wrapper import loop, recv_api
from agenttalk.wrapper.obligations import (
    DETECTION_GRADE,
    LEDGER_REPLAY_CONTENDED,
    DetectionCommitGate,
    PolicySnapshot,
    Resolution,
    ResolverState,
)

SEATS = ["plain", "gate", "checked"]  # no gate; a gate with no checking set (what `wrap` builds); answers checked
HOLD = """
import sys
from agenttalk.store import Store
with Store(sys.argv[1])._message_publication_lock():
    print("held", flush=True)
    sys.stdin.readline()
"""


@pytest.fixture(autouse=True, scope="module")
def _a_hang_ends_the_run(request: pytest.FixtureRequest):
    """After 10 minutes for the whole file, print every thread's stack and end the process: a failure, not a stand."""
    with request.config.pluginmanager.getplugin("capturemanager").global_and_fixture_disabled():
        console = os.dup(2)                           # the real error output, not pytest's capture
    faulthandler.dump_traceback_later(600, exit=True, file=console)
    yield
    faulthandler.cancel_dump_traceback_later()
    os.close(console)


class _Run:
    """One store with one message that every turn fails on, and what the wrapper did about it."""

    def __init__(self, root: Path, seat: str, *, meta: dict | None = None, kind: str | None = None) -> None:
        self.root, self.seat = root, seat
        self.store = Store(root)
        self.store.init(["alpha", "beta", "lead"])
        self.store.set_operator_facing("lead")
        # A checked seat owes a question an answer and settles it through its gate, not through this step; a
        # message it owes nothing for takes the step like any other seat's.
        kind = kind or ("message" if seat == "checked" else "question")
        self.mid = self.store.send(sender="alpha", recipient="beta", kind=kind, body="do it",
                                   meta=meta or {"request_id": "q-1"}).id
        self.turns: list[str] = []
        self.warnings: list[str] = []
        self.notices: list[str] = []
        self.parked: list[str] = []
        self.delays: list[float] = []
        self.on_warning = self.on_sleep = self.on_busy = lambda: None
        self.delivered = True

    def _gate(self):
        if self.seat == "plain":
            return None
        self.store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "w-1",
                                          "wait_token": "w-1", "pid": os.getpid()})
        agents = {"beta": {"grade": DETECTION_GRADE}} if self.seat == "checked" else {}
        policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": agents}, "beta")
        return DetectionCommitGate(self.store, "beta", policy, fence="w-1")

    def wrap(self, *, max_polls: int = 12, **kwargs) -> None:
        def drive(record: dict) -> loop.DriveOutcome:
            if record["id"] != self.mid:
                return loop.DriveOutcome(ok=True)
            self.turns.append(record["id"])
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS, summary="boom")

        def warn(info: dict) -> bool:
            self.warnings.append(info["msg_id"])
            self.on_warning()
            return self.delivered

        def sleep(delay: float) -> None:
            self.delays.append(delay)
            self.on_sleep()

        loop.run_loop(
            self.store, "beta", drive, commit_gate=self._gate(), clock=lambda: 0.0, sleep=sleep,
            max_polls=max_polls, k_escalate=3, k_poison=50, on_escalate=warn,
            on_dead_letter=lambda info: self.notices.append(info["msg_id"]),
            on_health_parked=lambda record, reason: self.parked.append(reason),
            on_health_contention=lambda phase: self.on_busy(), **kwargs)

    def first_in_line(self) -> bool:
        record = recv_api.next_record(self.store, "beta")
        return record is not None and record["id"] == self.mid and self.store.cursor("beta") < self.mid

    def assert_set_aside_once(self) -> None:
        sink = self.store.dead_letter_dir / "beta"
        assert sorted(p.name for p in sink.glob("*.json")) == [f"{self.mid}.deadletter.json", f"{self.mid}.json"]
        record = json.loads((sink / f"{self.mid}.deadletter.json").read_text(encoding="utf-8"))
        assert record["message_id"] == self.mid and record["from"] == "alpha"
        assert record["sha256"] and record["size_bytes"] == (sink / f"{self.mid}.json").stat().st_size
        assert not (self.store.messages_dir / f"{self.mid}.json").exists()
        assert self.store.cursor("beta") >= self.mid
        assert self.store.attempt_record("beta", self.mid) is None
        assert self.warnings == [self.mid] and self.notices == [self.mid] and len(self.turns) == 3


def _fault(monkeypatch: pytest.MonkeyPatch, name: str, *, times: int) -> list[int]:
    """Make one write of the set-aside step fail ``times`` times. Returns the count of failures so far."""
    count = [0]
    error = LockContention("busy", what="test") if name == "busy" else OSError(errno.ENOSPC, "No space left")

    def failing(real, matches=lambda *args: True):
        def call(*args, **kwargs):
            if count[0] < times and matches(*args):
                count[0] += 1
                raise error
            return real(*args, **kwargs)
        return call

    if name == "move":                  # the message file is in use
        monkeypatch.setattr(store_module.os, "rename", failing(
            store_module.os.rename, lambda source, *rest: Path(source).parent.name == "messages"))
    elif name == "sidecar":             # the disk is full when the dead-letter record is written
        monkeypatch.setattr(store_module, "_atomic_write_text", failing(
            store_module._atomic_write_text, lambda path, *rest: str(path).endswith(".deadletter.json")))
    elif name == "position":            # ... when the reading position is moved
        monkeypatch.setattr(Store, "set_cursor", failing(Store.set_cursor))
    elif name in ("clear", "busy"):     # ... when the attempt record is cleared
        monkeypatch.setattr(Store, "clear_attempt", failing(Store.clear_attempt))
    elif name == "commit":
        monkeypatch.setattr(recv_api, "commit", failing(recv_api.commit))
    return count


FAULTS = ["move", "sidecar", "clear", "position", "busy"]
AFTER_MOVE = ("sidecar", "clear", "position")     # a failed write there ends the program; the next start finishes


def _wrap_until_it_ends(run: _Run) -> int:
    """Run the wrapper again after each failed write, as its supervisor would. Returns how often it ended."""
    ended = 0
    while ended < 10:
        try:
            run.wrap()
            return ended
        except OSError:
            ended += 1
    return ended


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("fault", ["none", *FAULTS])
def test_a_short_fault_is_retried_in_the_same_run_without_another_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], seat: str, fault: str,
) -> None:
    run = _Run(tmp_path, seat)
    failed = _fault(monkeypatch, fault, times=2)

    ended = _wrap_until_it_ends(run)

    assert failed[0] == (0 if fault == "none" else 2)
    assert ended == (1 if fault in AFTER_MOVE else 0)     # the start after that goes on if it fails again
    if fault in AFTER_MOVE:
        run.wrap()
    run.assert_set_aside_once()
    said = capsys.readouterr().err.count("could not set aside")
    assert said == (1 if fault == "move" else 0)
    run.wrap()                                          # and a restart finds nothing left to do
    run.assert_set_aside_once()


@pytest.mark.parametrize("seat", SEATS)
def test_a_lasting_file_in_use_neither_ends_the_wrapper_nor_costs_a_turn_and_a_restart_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    with monkeypatch.context() as broken:
        failed = _fault(broken, "move", times=10_000)
        run.wrap()
        assert failed[0] > 2 and len(run.turns) == 3 and run.warnings == [run.mid]
        assert run.delays[-3:] == sorted(run.delays[-3:]) and run.delays[-1] == 2.0  # the usual growing pause
        assert run.parked and set(run.parked) == {"dead_letter_write_failed"}
        assert capsys.readouterr().err.count("could not set aside") == 1
        assert run.first_in_line()

    run.wrap()

    run.assert_set_aside_once()


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("fault", AFTER_MOVE)
def test_a_write_error_after_the_move_ends_the_wrapper_and_a_restart_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str, fault: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = _Run(tmp_path, seat)
    with monkeypatch.context() as broken:
        _fault(broken, fault, times=10_000)
        with pytest.raises(OSError):
            run.wrap()
        capsys.readouterr()
        run.wrap()                                    # still full at the next start: it goes on
        moved_to = run.store.dead_letter_dir / "beta" / f"{run.mid}.json"
        assert f"cannot finish with {moved_to}" in capsys.readouterr().err
        run.wrap()
        assert list((run.store.dead_letter_dir / "beta").glob("*.unfinished"))

    run.wrap()

    run.assert_set_aside_once()


@pytest.mark.parametrize("seat", SEATS)
def test_a_release_sent_while_the_set_aside_keeps_failing_still_stops_the_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    failed = _fault(monkeypatch, "move", times=10_000)
    sent: list[str] = []

    def release() -> None:
        if failed[0] and not sent:
            sent.append(run.store.send(
                sender="lead", recipient="beta", kind="release", body="stand down",
                meta={"release_authority": "human", "operator_decision": "true", "authority_reason": "test"}).id)

    run.on_sleep = release

    run.wrap(max_polls=30)

    assert sent and run.store.stand_down_honoured("beta", sent[0])
    assert failed[0] <= 2 and run.first_in_line()


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("fault", ["commit", "clear"])
def test_a_resolve_note_that_cannot_be_skipped_does_not_end_the_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str, fault: str,
) -> None:
    run = _Run(tmp_path, seat, kind="message", meta={"dead_letter_msg_id": "20260101-000000-000000-AAAA"})
    monkeypatch.setattr(attention, "is_recorded_resolve_note", lambda *args: True)
    with monkeypatch.context() as broken:
        failed = _fault(broken, fault, times=10_000)
        run.wrap()
        assert failed[0] >= 1 and len(run.turns) == 3

    run.wrap()

    assert run.store.cursor("beta") >= run.mid and len(run.turns) == 3
    assert run.store.attempt_record("beta", run.mid) is None
    assert run.store.dead_lettered_count("beta") == 0 and not run.notices and not run.warnings


@pytest.mark.parametrize("seat", SEATS)
def test_a_full_disk_from_the_warning_on_is_recovered_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    """Every durable write fails from the third failed turn's warning on, the note that it was sent among them,
    until the disk has room again. The warning itself went out, so this run does not send it a second time."""
    run = _Run(tmp_path, seat)
    full: list[bool] = []
    refused: list[int] = []
    real = os.fsync

    def fsync(fd: int) -> None:
        if full and full[-1]:
            refused.append(1)
            raise OSError(errno.ENOSPC, "No space left on device")
        real(fd)

    def room_again() -> None:
        if len(refused) > 4:
            full.append(False)

    monkeypatch.setattr(os, "fsync", fsync)
    run.on_warning = lambda: full.append(True)
    run.on_sleep = room_again

    ended = []
    try:
        run.wrap(max_polls=30)
    except OSError:                   # the plain seat: the message had moved when its record could not be written
        ended.append(1)
        full.append(False)
        run.wrap()

    assert refused and bool(ended) == (seat == "plain")
    run.assert_set_aside_once()


@pytest.mark.parametrize("seat", SEATS)
def test_a_warning_that_was_not_delivered_is_tried_again_while_the_set_aside_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    _fault(monkeypatch, "move", times=2)
    run.delivered = False

    def deliver_next_time() -> None:
        run.delivered = len(run.warnings) > 1

    run.on_warning = deliver_next_time

    run.wrap()

    assert run.warnings == [run.mid, run.mid] and len(run.turns) == 3
    assert run.store.dead_lettered_count("beta") == 1


@pytest.mark.parametrize("seat", ["gate", "checked"])
def test_contention_the_gate_reports_as_a_result_is_waited_out_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    real = DetectionCommitGate.validate_no_admission_authority
    busy: list[int] = []

    def contended_once(gate, *args, **kwargs):
        if not busy:
            return Resolution(ResolverState.BLOCKED, LEDGER_REPLAY_CONTENDED)
        return real(gate, *args, **kwargs)

    monkeypatch.setattr(DetectionCommitGate, "validate_no_admission_authority", contended_once)
    run.on_busy = lambda: busy.append(1)

    run.wrap()

    assert busy == [1]
    run.assert_set_aside_once()


class _LostLease(Exception):
    pass


@pytest.mark.parametrize("seat", SEATS)
def test_a_wrapper_that_lost_its_place_does_not_retry_the_set_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    failed = _fault(monkeypatch, "move", times=1)

    def guard() -> None:
        if failed[0]:
            raise _LostLease

    with pytest.raises(_LostLease):
        run.wrap(pre_commit=guard)

    assert run.first_in_line() and run.store.dead_lettered_count("beta") == 0


@pytest.mark.parametrize("seat", ["gate", "checked", "plain"])
@pytest.mark.parametrize("seconds", [0.3, 1.5], ids=["shorter_than_the_wait", "longer_than_the_wait"])
def test_a_store_held_by_another_process_is_waited_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str, seconds: float,
) -> None:
    """The holder takes the publication lock right after the warning, where the set-aside starts. The wait for it
    is shortened from 10 s to 0.8 s: a longer hold reports contention, and the wrapper waits in place."""
    run = _Run(tmp_path, seat)
    real = Store._message_publication_lock
    monkeypatch.setattr(Store, "_message_publication_lock",
                        lambda self, *, timeout=10.0, poll=0.005: real(self, timeout=0.8, poll=poll))
    holder: list[subprocess.Popen] = []
    busy: list[int] = []
    timers: list = []

    def release() -> None:
        if holder[0].poll() is None:
            holder[0].communicate("\n", timeout=30)

    def take() -> None:
        import threading

        holder.append(subprocess.Popen([sys.executable, "-c", HOLD, str(tmp_path)], text=True,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE))
        assert holder[0].stdout.readline().strip() == "held"
        timers.append(threading.Timer(seconds, release))
        timers[0].start()

    run.on_warning = take
    run.on_busy = lambda: busy.append(1)
    try:
        run.wrap()
    finally:
        for timer in timers:
            timer.join()
        if holder:
            release()

    run.assert_set_aside_once()
    if seat != "plain":  # without a gate the set-aside does not take this lock
        assert bool(busy) == (seconds > 0.8)
    run.wrap()
    run.assert_set_aside_once()


def _take_the_seat(store: Store) -> None:
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "w-2",
                                 "wait_token": "w-2", "pid": os.getpid()})


@pytest.mark.parametrize("seat", SEATS)
def test_a_wrapper_whose_seat_was_taken_does_not_set_aside_on_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    failed = _fault(monkeypatch, "move", times=1)
    run.on_sleep = lambda: failed[0] and _take_the_seat(run.store)

    with pytest.raises(RuntimeError, match="could not confirm that it still owns the seat"):
        run.wrap(wrapper_generation="w-1")

    assert run.first_in_line() and run.store.dead_lettered_count("beta") == 0


@pytest.mark.parametrize("seat", SEATS)
def test_a_wrapper_whose_seat_was_taken_does_not_finish_at_its_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    with monkeypatch.context() as broken:
        _fault(broken, "sidecar", times=1)
        with pytest.raises(OSError):
            run.wrap()
    real = Store.unfinished_dead_letter

    def taken_meanwhile(self, *args):
        _take_the_seat(self)
        return real(self, *args)

    monkeypatch.setattr(Store, "unfinished_dead_letter", taken_meanwhile)

    with pytest.raises(RuntimeError, match="could not confirm that it still owns the seat"):
        run.wrap(wrapper_generation="w-1")

    assert run.store.cursor("beta") < run.mid


def _cut_short(run: _Run, mid: str) -> None:
    sink = run.store.dead_letter_dir / "beta"
    sink.mkdir(parents=True, exist_ok=True)
    (sink / f"{mid}.unfinished").write_text(f"{mid}.json", encoding="utf-8")
    os.replace(run.store.messages_dir / f"{mid}.json", sink / f"{mid}.json")


@pytest.mark.parametrize("seat", SEATS)
def test_two_unfinished_set_asides_are_finished_oldest_first(tmp_path: Path, seat: str) -> None:
    run = _Run(tmp_path, seat)
    newer = run.store.send(sender="alpha", recipient="beta", kind="message", body="more").id
    _cut_short(run, run.mid)
    _cut_short(run, newer)

    run.wrap()

    assert run.notices == [run.mid, newer] and run.turns == []
    sink = run.store.dead_letter_dir / "beta"
    assert sorted(p.name for p in sink.glob("*.deadletter.json")) == [
        f"{run.mid}.deadletter.json", f"{newer}.deadletter.json"]
    assert run.store.cursor("beta") >= newer


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("what", ["the moved message", "the folder"])
def test_what_cannot_be_read_is_named_and_the_wrapper_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], seat: str, what: str,
) -> None:
    run = _Run(tmp_path, seat)
    later = run.store.send(sender="alpha", recipient="beta", kind="message", body="more").id
    _cut_short(run, run.mid)
    sink = run.store.dead_letter_dir / "beta"
    target = sink / f"{run.mid}.json" if what == "the moved message" else sink

    def refuse(real):
        def call(path, *args, **kwargs):
            if Path(path) == target:
                raise PermissionError(errno.EACCES, "cannot read")
            return real(path, *args, **kwargs)
        return call

    with monkeypatch.context() as broken:
        if what == "the folder":
            broken.setattr(os, "listdir", refuse(os.listdir))
        else:
            broken.setattr(Path, "read_bytes", refuse(Path.read_bytes))
        run.wrap()
        assert capsys.readouterr().err.count(f"cannot finish with {target}") == 1
        assert run.store.cursor("beta") >= later and run.notices == []

    run.wrap()                                        # readable again: the mark is still there

    assert run.notices == [run.mid] and (sink / f"{run.mid}.deadletter.json").is_file()
    assert not list(sink.glob("*.unfinished"))


@pytest.mark.parametrize("seat", SEATS)
def test_a_damaged_marked_file_does_not_end_the_wrapper_at_every_start(tmp_path: Path, seat: str) -> None:
    run = _Run(tmp_path, seat)
    later = run.store.send(sender="alpha", recipient="beta", kind="message", body="more").id
    _cut_short(run, run.mid)
    (run.store.dead_letter_dir / "beta" / f"{run.mid}.json").write_bytes(b"{")

    for _ in range(3):
        run.wrap()

    assert run.store.cursor("beta") >= later and run.notices == []


@pytest.mark.parametrize("old", [1, 3])
@pytest.mark.parametrize("damaged", [False, True], ids=["whole", "one_damaged"])
def test_old_set_asides_are_left_alone_after_a_reset(tmp_path: Path, old: int, damaged: bool) -> None:
    run = _Run(tmp_path, "plain")
    ids = [run.mid, *(run.store.send(sender="alpha", recipient="beta", kind="message", body="x").id
                      for _ in range(old - 1))]
    for mid in ids:
        run.store.dead_letter("beta", {"id": mid}, reason="x", failure_class="ambiguous", at="2026-12-01T00:00:00Z")
    sink = run.store.dead_letter_dir / "beta"
    if damaged:
        (sink / f"{ids[0]}.json").write_bytes(b"{")
    before = {p.name: p.read_bytes() for p in sink.iterdir()}
    assert not [name for name in before if name.endswith(".unfinished")]
    assert main(["--root", str(tmp_path), "reset"]) == 0
    fresh = run.store.send(sender="alpha", recipient="beta", kind="message", body="new").id

    run.wrap()

    assert run.notices == [] and run.store.cursor("beta") >= fresh
    assert {p.name: p.read_bytes() for p in sink.iterdir()} == before
@pytest.mark.parametrize("seat", SEATS)
def test_an_unfinished_set_aside_behind_the_message_in_line_is_not_forgotten(tmp_path: Path, seat: str) -> None:
    run = _Run(tmp_path, seat)
    newer = run.store.send(sender="alpha", recipient="beta", kind="message", body="more").id
    _cut_short(run, newer)

    run.wrap()

    assert run.notices == [run.mid, newer]
    assert (run.store.dead_letter_dir / "beta" / f"{newer}.deadletter.json").is_file()
