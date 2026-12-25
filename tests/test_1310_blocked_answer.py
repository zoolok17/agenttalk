"""#1310 / #1313: a half-saved or moved answer. Real wrapper loop and real commands; only the model and the faults
are stand-ins. A second answer to the same question must never appear."""
from __future__ import annotations

import contextlib
import io
import json
import os
import threading
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import store as store_module
from agenttalk.store import LockContention, Store
from agenttalk.wrapper import loop, obligations

MOVED = [
    "archived/compacted",
    "quarantine",
    "dead-letter/alpha",
    "dead-letter-archive/20260101T000000Z/alpha",
    "archived/20260101T000000Z-aaaa/messages",
]


def run_cli(root: Path, args: list[str]) -> int:
    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
        try:
            return cli.main(["--root", str(root), *args])
        except SystemExit as exc:
            return exc.code


class Seat:
    """One checked seat with a question at its head and a second message behind it."""

    def __init__(self, root: Path, monkeypatch) -> None:
        self.root, self.patch = root, monkeypatch
        self.store = store = Store(root)
        store.init(["alpha", "beta", "lead"])
        store.set_operator_facing("lead")
        self.question = store.send(sender="alpha", recipient="beta", kind="question", body="Report?",
                                   meta={"request_id": "q-1"})
        store.send(sender="lead", recipient="beta", kind="message", body="a later message")
        self.later, self.starts, self.argv, self.report = 0, 0, None, None
        monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)

    def start(self, first_turn=lambda seat: None) -> None:
        """One start of the wrapper. ``first_turn`` is what goes wrong while the answer is being sent."""

        def drive(record):
            owed = record.get("owed_action")
            if owed is None:
                self.later += 1
                return loop.DriveOutcome(ok=True)
            self.report, self.argv = Path(owed["draft_path"]), list(owed["argv"][3:])
            self.report.write_bytes(b"the report\n")
            first_turn(self)
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS, summary="x",
                                     bus_action_attempted=True, bus_action_infra=True)

        self.starts += 1
        fence = f"w{self.starts}"
        self.store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence,
                                          "pid": os.getpid()})
        policy = obligations.PolicySnapshot.from_mapping(
            {"schema_version": 1, "agents": {"beta": {"grade": obligations.DETECTION_GRADE}}}, "beta")
        gate = obligations.DetectionCommitGate(self.store, "beta", policy, fence=fence)
        loop.run_loop(self.store, "beta", drive, commit_gate=gate, clock=lambda: 0.0, sleep=lambda _d: None,
                      max_polls=20)

    def admission(self) -> dict:
        ledger = json.loads((self.store.state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8"))
        (admission,) = ledger["obligations"].values()
        return admission

    def answers(self) -> list[Path]:
        """Every file under the store that is a sent answer of beta."""
        found = []
        for path in self.store.dir.rglob("*"):
            if not path.is_file() or "state" in path.relative_to(self.store.dir).parts:
                continue
            try:
                with open(path, encoding="utf-8") as handle:    # not through Path: a test makes that fail
                    data = json.load(handle)
            except ValueError:
                continue    # a lock or an index, not a message
            meta = data.get("meta") or {} if isinstance(data, dict) else {}
            if meta.get("operation_nonce") and data.get("from") == "beta":
                found.append(path)
        return found

    def no_retry(self) -> None:
        self.patch.setattr(obligations.DetectionCommitGate, "retry_captured_operation", lambda *a, **k: False)


def half_saved(seat: Seat) -> None:
    """The "on its way" mark is saved, then the write fails; nothing is published, and no later try works."""
    real = Store._record_operation_intent_locked

    def save_then_fail(*args, **kwargs):
        real(*args, **kwargs)
        raise OSError("disk write failed")

    with seat.patch.context() as patched:
        patched.setattr(Store, "_record_operation_intent_locked", save_then_fail)
        run_cli(seat.root, seat.argv)
    seat.no_retry()


def sent_then(seat: Seat, where: str | None, *, noted: bool = True) -> Path | None:
    """The answer is published but the mark stays "on its way"; then its file is moved (None: deleted)."""
    from agenttalk import store as store_module

    real = store_module._atomic_write_text

    def fail_sent_mark(path, text, **kwargs):
        if "operation-intents" in str(path) and '"published"' in text:
            raise OSError("disk full")
        return real(path, text, **kwargs)

    def not_noted(*args, **kwargs):
        raise OSError("stopped before the message was noted")

    with seat.patch.context() as patched:
        patched.setattr(store_module, "_atomic_write_text", fail_sent_mark)
        if not noted:
            patched.setattr(obligations, "note_bus_message", not_noted)
        run_cli(seat.root, seat.argv)
    (source,) = seat.answers()
    if where is None:
        source.unlink()
        return None
    target = seat.store.dir / where / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    os.rename(source, target)
    return target


def refuse_listing(seat: Seat, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    def deny(real):
        def listing(path="."):
            if str(path) == str(folder):
                raise PermissionError(13, "denied", str(path))
            return real(path)

        return listing

    for name in ("listdir", "scandir"):    # whichever the code lists a folder with
        seat.patch.setattr(os, name, deny(getattr(os, name)))


def refuse_reading(seat: Seat, file: Path) -> None:
    real = Path.read_bytes

    def read_bytes(self):
        if self == file:
            raise PermissionError(13, "denied", str(self))
        return real(self)

    seat.patch.setattr(Path, "read_bytes", read_bytes)
    real_text = Path.read_text

    def read_text(self, *args, **kwargs):
        if self == file:
            raise PermissionError(13, "denied", str(self))
        return real_text(self, *args, **kwargs)

    seat.patch.setattr(Path, "read_text", read_text)


@pytest.fixture
def seat(tmp_path, monkeypatch) -> Seat:
    return Seat(tmp_path, monkeypatch)


def assert_stays_blocked(seat: Seat) -> None:
    assert seat.admission()["state"] == "blocked"
    assert "not proven" in seat.admission()["blocked_reason"]
    assert obligations.delivery_failed_for(seat.store, "q-1", "alpha") is None
    assert not seat.later


def test_half_saved_answer_is_reported_as_not_delivered_and_the_seat_goes_on(seat):
    seat.start(half_saved)

    notice = obligations.delivery_failed_for(seat.store, "q-1", "alpha")
    assert notice["reason"] == "the answer was saved and never sent"
    assert notice["kept_reports"] == [str(seat.report)]
    assert seat.later == 1
    assert seat.answers() == []


def test_a_message_that_only_quotes_the_send_number_is_not_a_copy(seat):
    def quoted(seat):
        half_saved(seat)
        number = seat.argv[seat.argv.index("--operation-nonce") + 1]
        seat.store.send(sender="beta", recipient="alpha", kind="note", body=f"seen {number}")

    seat.start(quoted)

    assert seat.admission()["state"] == "delivery_failed"


def test_an_unfinished_file_of_a_killed_send_does_not_count(seat):
    def killed_before_the_rename(seat):
        target = sent_then(seat, "messages", noted=False)
        target.rename(target.with_name(f".{target.stem}.0.pending"))
        seat.no_retry()

    seat.start(killed_before_the_rename)

    assert seat.admission()["state"] == "delivery_failed"


def test_a_stray_file_or_folder_does_not_keep_a_question_blocked(seat):
    def strays(seat):
        half_saved(seat)
        for name in ("dead-letter/note.txt", "dead-letter-archive/note.txt", "archived/note.txt"):
            (seat.store.dir / name).parent.mkdir(parents=True, exist_ok=True)
            (seat.store.dir / name).write_text("left by a person", encoding="utf-8")
        (seat.store.dir / "messages" / "a-folder").mkdir()

    seat.start(strays)

    assert seat.admission()["state"] == "delivery_failed"


def test_a_file_dated_long_before_the_send_is_still_read(seat):
    """A clock set back or a restored folder gives an answer an old date, so no date may rule a file out."""
    def with_an_old_file(seat):
        half_saved(seat)
        old = seat.store.compacted_dir / "old.json"
        old.parent.mkdir(parents=True)
        old.write_text("{}", encoding="utf-8")
        os.utime(old, (0, 0))
        refuse_reading(seat, old)

    seat.start(with_an_old_file)

    assert_stays_blocked(seat)


@pytest.mark.parametrize("where", MOVED)
def test_a_moved_answer_stays_blocked_when_the_retries_are_used_up(seat, where):
    def moved(seat):
        sent_then(seat, where, noted=False)
        seat.no_retry()

    seat.start(moved)

    assert_stays_blocked(seat)


def test_an_answer_agenttalk_noted_and_that_was_then_deleted_stays_blocked(seat):
    def deleted(seat):
        sent_then(seat, None)
        seat.no_retry()

    seat.start(deleted)

    assert_stays_blocked(seat)


def test_a_mark_that_says_sent_stays_blocked_although_no_copy_is_left(seat):
    def sent_and_deleted(seat):
        with seat.patch.context() as patched:
            patched.setattr(obligations, "note_bus_message", lambda *args, **kwargs: None)
            run_cli(seat.root, seat.argv)
        seat.answers()[0].unlink()
        seat.no_retry()

    seat.start(sent_and_deleted)

    assert_stays_blocked(seat)


@pytest.mark.parametrize("what", ["folder", "file", "damaged"])
def test_what_cannot_be_read_is_not_proof_and_is_named(seat, what):
    def unreadable(seat):
        half_saved(seat)
        folder = seat.store.dir / "quarantine"
        if what == "folder":
            refuse_listing(seat, folder)
            return
        folder.mkdir()
        other = folder / "other.json"
        number = seat.argv[seat.argv.index("--operation-nonce") + 1]
        other.write_text(f'{{"cut off after {number}', encoding="utf-8")
        if what == "file":
            refuse_reading(seat, other)

    seat.start(unreadable)

    assert_stays_blocked(seat)
    assert "quarantine" in seat.admission()["blocked_reason"]


def block(seat: Seat) -> None:
    """Blocked because a folder could not be listed once; it can be listed again afterwards."""
    seat.start(lambda seat: (half_saved(seat), refuse_listing(seat, seat.store.dir / "quarantine")))
    assert_stays_blocked(seat)
    seat.patch.undo()
    seat.patch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    seat.no_retry()


def test_a_blocked_question_is_released_when_the_asker_withdraws_it(seat):
    block(seat)

    assert run_cli(seat.root, ["rescind", "--from", "alpha", "--to-request", "q-1"]) == 0
    seat.start()

    assert seat.admission()["terminal_state"] == "superseded"
    assert seat.later == 2    # the message that waited behind it, and the withdrawal itself


def test_a_blocked_question_is_released_when_the_answer_arrives(seat):
    block(seat)

    assert run_cli(seat.root, seat.argv) == 0
    seat.start()

    assert seat.admission()["terminal_state"] == "satisfied"
    assert seat.later == 1
    assert len(seat.answers()) == 1


def test_a_hand_written_reply_does_not_count_as_the_answer(seat):
    block(seat)

    run_cli(seat.root, ["reply", "--from", "beta", "--to-id", seat.question.id, "-m", "by hand"])
    seat.start()

    # the seat's own answer was never sent: the next start says so, and does not call the question answered
    assert seat.admission()["state"] == "delivery_failed"
    # the asker did get something: the notice names it, so it is not overlooked behind "not delivered"
    (by_hand,) = [m for m in seat.store.valid_messages() if m.body == "by hand"]
    assert by_hand.id in obligations.delivery_failed_for(seat.store, "q-1", "alpha")["reason"]


# every place a command can put a message file in; a file's date (days from now) is no proof of anything
PLACES = ["messages", "messages.reset-keep.20260101T000000Z-aaaa", "messages.reset-drop.20260101T000000Z-aaaa", *MOVED]
DATES = {"normal": 0, "old": -400, "future": 400}


@pytest.mark.parametrize("moment", ["before the retry", "when blocked", "at a start"])
@pytest.mark.parametrize("date", DATES)
@pytest.mark.parametrize("where", PLACES)
def test_a_sent_answer_is_found_in_every_place_whatever_its_date(seat, where, date, moment):
    def put(seat, moved):
        target = seat.store.dir / where / moved.name
        target.parent.mkdir(parents=True, exist_ok=True)
        os.rename(moved, target)
        when = target.stat().st_mtime + DATES[date] * 86400
        os.utime(target, (when, when))

    def sent(seat):
        put(seat, sent_then(seat, "messages", noted=False))

    if moment == "before the retry":
        seat.start(sent)
        seat.start()
        assert seat.admission()["terminal_state"] == "satisfied"
    elif moment == "when blocked":
        seat.start(lambda seat: (sent(seat), seat.no_retry()))
        assert seat.admission()["state"] in ("blocked", "finalized")
    else:
        # blocked while the answer lay where it could not be looked for; then it turns up in `where`
        held = []
        block_for_good(seat, lambda seat: held.append(sent_then(seat, "quarantine", noted=False)))
        put(seat, held[0])
        start_again(seat)
        assert seat.admission()["terminal_state"] == "satisfied"

    assert obligations.delivery_failed_for(seat.store, "q-1", "alpha") is None
    assert len(seat.answers()) == 1


@pytest.mark.parametrize("where", ["messages", *MOVED])
def test_the_retry_does_not_send_a_sent_answer_again(seat, where):
    seat.start(lambda seat: sent_then(seat, where))
    seat.start()

    assert len(seat.answers()) == 1
    assert seat.admission()["terminal_state"] == "satisfied"
    assert seat.later == 1


def test_the_retry_does_not_send_again_when_the_mark_says_sent_and_the_file_is_gone(seat):
    def sent_and_deleted(seat):
        run_cli(seat.root, seat.argv)
        seat.answers()[0].unlink()

    seat.start(sent_and_deleted)
    seat.start()

    assert seat.answers() == []
    assert seat.admission()["terminal_state"] == "satisfied"


@pytest.mark.parametrize("what", ["folder", "file", "live file"])
def test_the_retry_does_not_send_when_it_cannot_look(seat, what, caplog):
    searches = []
    real = Store.find_operation_copy

    def counted(*args, **kwargs):
        if not kwargs:    # the read ahead judges nothing
            searches.append(1)
        return real(*args, **kwargs)

    seat.patch.setattr(Store, "find_operation_copy", counted)

    def cannot_look(seat):
        moved = sent_then(seat, "messages" if what == "live file" else "archived/compacted")
        if what == "folder":
            refuse_listing(seat, seat.store.dir / "quarantine")
        else:
            refuse_reading(seat, moved)

    seat.start(cannot_look)
    seat.start()

    assert len(seat.answers()) == 1
    assert_stays_blocked(seat)
    named = {"folder": "quarantine", "file": "compacted", "live file": "messages"}[what]
    assert named in seat.admission()["blocked_reason"]
    assert named in caplog.text
    assert len(searches) <= obligations.MAX_OPERATION_INFRA_ATTEMPTS + 1 + 2    # per try, at the end, at the new start
    used = len(searches)
    seat.start()
    assert len(searches) == used + 2    # once more at each start (was it sent, was it never sent), then not again


def used_up(seat: Seat) -> None:
    """Blocked at the used-up retries because a folder could not be listed."""
    seat.patch.setattr(obligations, "MAX_OPERATION_INFRA_ATTEMPTS", 2)


def start_again(seat: Seat) -> None:
    """The obstacle is gone, the real retry is back: a new program start, on which nothing may be sent."""
    seat.patch.undo()
    seat.patch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    seat.patch.setattr(obligations, "MAX_OPERATION_INFRA_ATTEMPTS", 2)
    seat.patch.setattr(obligations.subprocess, "run", lambda *a, **k: pytest.fail("an answer was about to be sent"))
    seat.start(lambda seat: pytest.fail("the model was called"))


def block_for_good(seat: Seat, setup=half_saved, *, unlistable: bool = True) -> None:
    used_up(seat)

    def first(seat):
        setup(seat)
        if unlistable:
            refuse_listing(seat, seat.store.dir / "quarantine")

    seat.start(first)
    assert_stays_blocked(seat)


def test_a_start_after_the_obstacle_is_gone_reports_a_never_sent_answer(seat):
    block_for_good(seat)
    report = seat.report

    start_again(seat)

    notice = obligations.delivery_failed_for(seat.store, "q-1", "alpha")
    assert notice["reason"] == "the answer was saved and never sent"
    assert notice["kept_reports"] == [str(report)]
    assert seat.later == 1
    assert seat.answers() == []
    ledger = (seat.store.state_dir / "owed-action" / "ledger.json").read_bytes()

    start_again(seat)

    assert (seat.store.state_dir / "owed-action" / "ledger.json").read_bytes() == ledger


def test_a_start_after_the_obstacle_is_gone_counts_a_sent_answer_as_answered(seat):
    block_for_good(seat, lambda seat: sent_then(seat, "archived/compacted", noted=False))

    start_again(seat)

    assert seat.admission()["terminal_state"] == "satisfied"
    assert obligations.delivery_failed_for(seat.store, "q-1", "alpha") is None
    assert seat.later == 1
    assert len(seat.answers()) == 1


def test_a_start_while_the_obstacle_is_there_says_so_once_and_changes_nothing_else(seat, caplog):
    block_for_good(seat)
    messages = len(seat.store.valid_messages())
    seat.patch.setattr(obligations.subprocess, "run", lambda *a, **k: pytest.fail("an answer was about to be sent"))
    for _ in range(2):
        caplog.clear()
        seat.start(lambda seat: pytest.fail("the model was called"))

        (line,) = [r.getMessage() for r in caplog.records if r.name == obligations.__name__]
        assert "next start looks again" in line and "quarantine" in line
        assert_stays_blocked(seat)
    assert len(seat.store.valid_messages()) == messages


def test_a_question_blocked_with_retries_left_is_not_reopened(seat):
    block_for_good(seat)
    seat.patch.undo()
    seat.patch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    seat.patch.setattr(obligations, "MAX_OPERATION_INFRA_ATTEMPTS", 99)    # a reopened one would be sent again

    seat.start()

    assert_stays_blocked(seat)


@pytest.mark.parametrize("change", [
    {"terminal_state": "satisfied"},    # it had ended once; blocked later for another step
    {"blocked_reason": "failed-delivery transaction is structurally torn"},
], ids=["ended", "other-reason"])
def test_a_start_leaves_other_blocked_questions_alone(seat, change):
    block_for_good(seat)
    path = seat.store.state_dir / "owed-action" / "ledger.json"
    ledger = json.loads(path.read_text(encoding="utf-8"))
    next(iter(ledger["obligations"].values())).update(change)
    path.write_text(json.dumps(ledger), encoding="utf-8")

    seat.patch.undo()
    seat.patch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    seat.patch.setattr(obligations, "MAX_OPERATION_INFRA_ATTEMPTS", 2)
    seat.start()

    assert seat.admission()["state"] == "blocked"
    assert obligations.delivery_failed_for(seat.store, "q-1", "alpha") is None


@contextlib.contextmanager
def held_elsewhere(store: Store, lock: Path, real_lock):
    """Another holder takes the real lock, and keeps it until this block ends."""
    held, done = threading.Event(), threading.Event()

    def hold():
        with real_lock(store, lock):
            held.set()
            done.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert held.wait(10)
        yield
    finally:
        done.set()
        thread.join(10)


def start_again_with_a_busy_ledger(seat: Seat, nth: int) -> list:
    """A new start on which the ledger is busy once: at the ``nth`` time the second look asks for its lock."""
    real_lock, real_look = Store._exclusive_lock, obligations.DetectionCommitGate._look_again
    looking, asked, refused = [False], [0], []

    def look(gate, record):
        looking[0] = True
        try:
            return real_look(gate, record)
        finally:
            looking[0] = False

    @contextlib.contextmanager
    def lock(store, path, **kwargs):
        if looking[0] and path.name == "ledger.lock":
            asked[0] += 1
            if asked[0] == nth:
                try:
                    with held_elsewhere(store, path, real_lock), real_lock(store, path, **{**kwargs, "timeout": 0.2}):
                        pytest.fail("the held lock was not busy")
                except LockContention:
                    refused.append((seat.store.state_dir / "owed-action" / "ledger.json").read_bytes())
                    raise
        with real_lock(store, path, **kwargs):
            yield

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(obligations.DetectionCommitGate, "_look_again", look)
        patched.setattr(Store, "_exclusive_lock", lock)
        start_again(seat)
    return refused


def test_a_busy_ledger_while_the_sent_copy_is_noted_reopens_nothing(seat):
    block_for_good(seat, lambda seat: sent_then(seat, "archived/compacted", noted=False))

    (ledger_then,) = start_again_with_a_busy_ledger(seat, nth=2)

    assert b"OBLIGATION_REOPENED" not in ledger_then
    assert b"OBLIGATION_REOPENED" not in (seat.store.state_dir / "owed-action" / "ledger.json").read_bytes()
    assert obligations.delivery_failed_for(seat.store, "q-1", "alpha") is None
    assert seat.admission()["terminal_state"] == "satisfied"    # the same start tried again


@pytest.mark.parametrize("nth", [1, 2], ids=["reading-the-bound", "reopening"])
def test_a_busy_ledger_elsewhere_in_the_look_is_looked_at_again_in_the_same_start(seat, nth):
    block_for_good(seat)

    (ledger_then,) = start_again_with_a_busy_ledger(seat, nth=nth)

    assert b"OBLIGATION_REOPENED" not in ledger_then
    assert seat.admission()["state"] == "delivery_failed"
    notice = obligations.delivery_failed_for(seat.store, "q-1", "alpha")
    assert notice["reason"] == "the answer was saved and never sent"


# The long search runs before the send lock; under the lock only new or changed files are read again.


def between_the_two_searches(seat: Seat, action) -> list[tuple[bool, bool]]:
    """Run ``action`` after the search ahead and before the one under the send lock. Returns, per search, whether it
    was the one ahead and whether the send lock was held."""
    real_find, real_lock = Store.find_operation_copy, Store._message_publication_lock
    held, calls = [], []

    @contextlib.contextmanager
    def lock(store, *args, **kwargs):
        with real_lock(store, *args, **kwargs):
            held.append(1)
            try:
                yield
            finally:
                held.pop()

    def find(store, *args, ahead=False, **kwargs):
        calls.append((ahead, bool(held)))
        result = real_find(store, *args, ahead=ahead, **kwargs)
        if ahead:
            action()
        return result

    seat.patch.setattr(Store, "_message_publication_lock", lock)
    seat.patch.setattr(Store, "find_operation_copy", find)
    return calls


@pytest.mark.parametrize("how", ["arrives", "is moved"])
def test_an_answer_that_turns_up_between_the_two_searches_is_found(seat, how):
    calls = []

    def first(seat):
        moved = sent_then(seat, "quarantine", noted=False)
        if how == "arrives":    # not in the store at all during the search ahead
            moved = moved.replace(seat.root / moved.name)
        target = seat.store.compacted_dir / moved.name
        target.parent.mkdir(parents=True, exist_ok=True)
        calls.append(between_the_two_searches(seat, lambda: os.replace(moved, target)))
        seat.no_retry()

    seat.start(first)

    assert_stays_blocked(seat)
    assert calls == [[(True, False), (False, True)]]


def test_a_file_half_written_during_the_search_ahead_is_read_again(seat):
    """A send writes the file in place where a rename is refused. Size and date are made equal here, so that only
    "half a record is never ruled out" can find it."""
    def first(seat):
        answer = sent_then(seat, "archived/compacted", noted=False)
        whole, dated = answer.read_bytes(), answer.stat().st_mtime_ns

        def write(data):
            answer.write_bytes(data)
            os.utime(answer, ns=(dated, dated))

        write(whole[:20].ljust(len(whole)))
        between_the_two_searches(seat, lambda: write(whole))
        seat.no_retry()

    seat.start(first)

    assert_stays_blocked(seat)


@pytest.mark.parametrize("still", [False, True], ids=["readable again", "still unreadable"])
def test_a_file_that_cannot_be_read_ahead_is_decided_under_the_lock(seat, still):
    def first(seat):
        answer = sent_then(seat, "archived/compacted", noted=False)
        real = Path.read_bytes
        refused = []

        def read_bytes(path):
            if path == answer and (still or not refused):
                refused.append(1)
                raise PermissionError(13, "denied", str(path))
            return real(path)

        seat.patch.setattr(Path, "read_bytes", read_bytes)
        seat.no_retry()

    seat.start(first)

    assert_stays_blocked(seat)
    assert ("denied" in seat.admission()["blocked_reason"]) is still


def test_under_the_lock_only_new_and_unread_files_are_read(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    kept = store.compacted_dir
    kept.mkdir(parents=True)
    for name in ("a", "b", "c", "d"):
        (kept / f"{name}.json").write_text('{"id": "x"}', encoding="utf-8")
    real = Path.read_bytes
    read, denied = [], {kept / "b.json"}

    def read_bytes(path):
        if path.parent == kept:
            read.append(path.name)
        if path in denied:
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    ruled_out: dict = {}
    assert store.find_operation_copy("beta", "no-such-number", ruled_out, ahead=True) is None
    assert sorted(read) == ["a.json", "b.json", "c.json", "d.json"]    # one that fails does not end it

    denied.clear()
    read.clear()
    (kept / "c.json").write_text('{"id": "changed"}', encoding="utf-8")
    (kept / "e.json").write_text('{"id": "new"}', encoding="utf-8")
    assert store.find_operation_copy("beta", "no-such-number", ruled_out) is None
    assert sorted(read) == ["b.json", "c.json", "e.json"]


def test_a_file_whose_size_cannot_be_asked_leaves_the_question_blocked(seat):
    """Linux or macOS: a folder that can be listed but not entered. It must not end the agent's program."""
    bad = seat.store.quarantine_dir / "x.json"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("{}", encoding="utf-8")
    real = os.scandir

    class Entry:
        def __init__(self, entry):
            self.entry, self.name, self.path = entry, entry.name, entry.path

        def stat(self, **kwargs):
            raise PermissionError(13, "denied", self.path)

        def __getattr__(self, name):
            return getattr(self.entry, name)

    class Listing(list):    # what scandir returns: a list that can be used in a "with"
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def scandir(folder="."):
        if str(folder) != str(bad.parent):
            return real(folder)
        with real(folder) as listed:
            return Listing(Entry(entry) for entry in listed)

    seat.patch.setattr(os, "scandir", scandir)

    seat.start(half_saved)
    seat.start()
    seat.start()

    assert_stays_blocked(seat)
    assert len(obligations.read_stuck_questions(seat.store)) == 1


@pytest.mark.parametrize("kind", ["composing", "progress", "question"])
def test_the_notice_names_only_what_can_be_read_as_an_answer(seat, kind):
    def with_another_message(seat):
        half_saved(seat)
        seat.store.send(sender="beta", recipient="alpha", kind=kind, body="working on it", meta={"request_id": "q-1"})

    seat.start(with_another_message)

    notice = obligations.delivery_failed_for(seat.store, "q-1", "alpha")
    assert notice["reason"] == "the answer was saved and never sent"


def test_a_long_search_keeps_giving_a_sign_of_life(tmp_path, monkeypatch):
    """The supervisor restarts an agent that has been silent for some minutes, and the search would start again."""
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    for _ in range(5):
        store.send(sender="alpha", recipient="beta", body="x")
    clock = [0.0]
    monkeypatch.setattr(store_module.time, "monotonic", lambda: clock[0])
    real = Path.read_bytes

    def slow(path):
        clock[0] += 4
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", slow)
    beats = []
    monkeypatch.setattr(Store, "write_heartbeat", lambda self, agent: beats.append((agent, clock[0])))

    store.find_operation_copy("beta", "no-such-number", {}, ahead=True)

    assert beats == [("beta", 12.0)]


def test_a_damaged_answer_restored_between_the_two_searches_is_found(seat):
    """docs/BACKUP.md: a damaged message file is restored by copying it back. Same length, old date."""
    def first(seat):
        answer = sent_then(seat, "archived/compacted", noted=False)
        whole, dated = answer.read_bytes(), answer.stat().st_mtime_ns
        nonce = json.loads(whole)["meta"]["operation_nonce"].encode()

        def write(data):
            answer.write_bytes(data)
            os.utime(answer, ns=(dated, dated))

        write(whole.replace(nonce, nonce[::-1].replace(nonce[-1:], b"0")))
        assert len(answer.read_bytes()) == len(whole) and nonce not in answer.read_bytes()
        between_the_two_searches(seat, lambda: write(whole))
        seat.no_retry()

    seat.start(first)

    assert_stays_blocked(seat)


@pytest.mark.parametrize(
    "request_id", ['q "quoted"', "q-back\\slash", "vraag-\u00e9\u00e9n", "broken-\ud800-character"],
    ids=["quoted", "backslash", "not-ascii", "broken-character"])
def test_a_file_under_the_request_number_is_not_ruled_out(tmp_path, request_id):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    broken = "\ud800" in request_id    # no writer can save one; only a file made by hand, with it spelled out, has it
    theirs = None if broken else store.send(sender="beta", recipient="alpha", body="x", meta={"request_id": request_id})
    other = store.send(sender="beta", recipient="alpha", body="x", meta={"request_id": "q-other"})
    ruled_out: dict = {}

    store.find_operation_copy("beta", "no-such-number", ruled_out, ahead=True, request_id=request_id)

    assert [Path(path).stem for path in ruled_out] == [other.id] and (broken or theirs.id != other.id)


def test_under_the_lock_only_the_files_under_this_request_number_are_read_again(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.compacted_dir.mkdir(parents=True)
    for index in range(2003):
        request_id = "q-1" if index >= 2000 else f"q-1{index}"    # near numbers must not count
        (store.compacted_dir / f"{index}.json").write_text(
            json.dumps({"meta": {"request_id": request_id}}), encoding="utf-8")
    ruled_out: dict = {}
    store.find_operation_copy("beta", "no-such-number", ruled_out, ahead=True, request_id="q-1")
    real, read = Path.read_bytes, []

    def read_bytes(path):
        read.append(path.name)
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)

    assert store.find_operation_copy("beta", "no-such-number", ruled_out) is None
    assert sorted(read) == ["2000.json", "2001.json", "2002.json"]


def test_a_ledger_held_at_the_first_look_ends_nothing_and_the_look_is_made_again(seat):
    block_for_good(seat, lambda seat: sent_then(seat, "archived/compacted", noted=False))
    real, left = Path.read_text, [3]

    def read_text(path, *args, **kwargs):
        if left[0] and path.name == "ledger.json":
            left[0] -= 1
            raise PermissionError(13, "held by another program")
        return real(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(Path, "read_text", read_text)
        start_again(seat)

    assert left == [0]
    assert seat.admission()["terminal_state"] == "satisfied"
    assert len(seat.answers()) == 1
