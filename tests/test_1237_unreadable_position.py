"""#1237 part 2, step 1a: a read position that cannot be read is never taken for "nothing read".

Before this, ``Store.cursor`` returned "" (no position) for a file it could not open and for any text that was not a
message id. A command that writes the position then moved it back, and the wrapper delivered old work again. Now a
missing file, or one that stays empty, is still "nothing read"; everything else stops what would write or decide, with
a reason. A direct write (the Codex sandbox) can be caught empty or half-written, so the reader looks again shortly.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import store as store_mod
from agenttalk.store import CursorUnreadable, Store
from agenttalk.wrapper import loop, obligations, recv_api

CANNOT = "Cannot read this agent's position"


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


@pytest.fixture(params=[False, True], ids=["no-gate", "wrap-gate"])
def run_loop(request, monkeypatch):
    """#1368: run the loop as the tests always did, and again with the commit gate that ``agenttalk wrap`` always
    passes (DetectionCommitGate.from_environment, with no policy set), so code that runs only without one is seen."""
    if not request.param:
        return loop.run_loop
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)

    def with_wraps_gate(store, agent, drive, **kwargs):
        store.write_waiting(
            agent, {"mode": "wrapper-loop", "wrapper_generation": "w1", "wait_token": "w1", "pid": os.getpid()}
        )
        gate = obligations.DetectionCommitGate.from_environment(store, agent, fence="w1")
        return loop.run_loop(store, agent, drive, commit_gate=gate, **kwargs)

    return with_wraps_gate


def _position(store: Store) -> Path:
    return store.state_dir / "beta.cursor"


def _pauses(monkeypatch, then=None) -> list[float]:
    """Record the reader's pauses instead of sleeping; ``then(n)`` runs at the n-th pause."""
    pauses: list[float] = []

    def sleep(seconds):
        pauses.append(seconds)
        if then is not None:
            then(len(pauses))

    monkeypatch.setattr(store_mod, "_pause", sleep)
    return pauses


def _unreadable(monkeypatch, store: Store, when=lambda: True) -> None:
    """The position file cannot be opened (another program holds it, or access is denied) while ``when()``."""
    real, path = Path.read_text, _position(store)

    def read_text(p, *args, **kwargs):
        if p == path and when():
            raise PermissionError(13, "Access is denied", str(p))
        return real(p, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


# ---------------------------------------------------------------- the reader


def test_a_missing_position_is_nothing_read_without_a_second_look(team, monkeypatch):
    _position(team).unlink()
    pauses = _pauses(monkeypatch)
    assert team.cursor("beta") == "" and pauses == []


def test_an_empty_position_gets_one_short_second_look_and_stays_nothing_read(team, monkeypatch):
    _position(team).write_bytes(b"")
    pauses = _pauses(monkeypatch)
    assert team.cursor("beta") == "" and len(pauses) == 1


def test_the_second_look_is_not_one_of_the_callers_own_sleeps(team, monkeypatch):
    """A caller that counts its own sleeps (wait's backoff) sees the same ones as before #1237 (combined run)."""
    _position(team).write_bytes(b"")
    pauses = _pauses(monkeypatch)
    monkeypatch.setattr(time, "sleep", lambda _s: pytest.fail("the reader's look went through time.sleep"))
    assert team.cursor("beta") == "" and pauses == [0.005]


def test_an_empty_position_written_during_the_second_look_is_read(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_bytes(b"")
    _pauses(monkeypatch, then=lambda n: _position(team).write_text(first.id, encoding="utf-8"))
    assert team.cursor("beta") == first.id


def test_a_half_written_id_completed_during_the_looks_is_read(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_text(first.id[:12], encoding="utf-8")
    _pauses(monkeypatch, then=lambda n: n == 2 and _position(team).write_text(first.id, encoding="utf-8"))
    assert team.cursor("beta") == first.id


def test_a_half_written_id_that_stays_is_a_write_in_progress_not_nothing_read(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_text(first.id[:12], encoding="utf-8")
    pauses = _pauses(monkeypatch)
    with pytest.raises(store_mod.CursorUnreadable, match=CANNOT) as refused:
        team.cursor("beta")
    assert refused.value.busy and "write may still be under way" in str(refused.value)
    assert 0 < sum(pauses) <= 0.2


@pytest.mark.parametrize("content", [b"not an id", b"\xff\xfe\x00junk"], ids=["text", "not-utf8"])
def test_damaged_content_stops_with_a_reason(team, monkeypatch, content):
    _position(team).write_bytes(content)
    _pauses(monkeypatch)
    with pytest.raises(store_mod.CursorUnreadable, match=CANNOT) as refused:
        team.cursor("beta")
    assert not refused.value.busy and str(_position(team)) in str(refused.value)


def test_a_position_that_cannot_be_opened_is_not_nothing_read(team, monkeypatch):
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team)
    with pytest.raises(store_mod.CursorUnreadable, match="Access is denied"):
        team.cursor("beta")


@pytest.mark.parametrize("start", [0, 12], ids=["empty-first", "half-first"])
def test_a_real_direct_write_running_beside_the_reader_is_read_whole(team, monkeypatch, start):
    """No stand-in reads: another thread writes the real file as the sandbox does (open, part, then the rest),
    and finishes while the reader pauses before its second look."""
    first = team.send(sender="alpha", recipient="beta", body="one")
    begun, go = threading.Event(), threading.Event()

    def direct_write():
        with open(_position(team), "w", encoding="utf-8") as f:
            f.write(first.id[:start])
            f.flush()
            begun.set()
            go.wait(5)
            f.write(first.id[start:])

    writer = threading.Thread(target=direct_write)
    _pauses(monkeypatch, then=lambda n: n == 1 and (go.set(), writer.join(5)))
    writer.start()
    begun.wait(5)
    try:
        assert team.cursor("beta") == first.id
    finally:
        go.set()
        writer.join(5)


def test_the_display_reader_says_unknown_with_the_reason(team, monkeypatch):
    _position(team).write_bytes(b"not an id")
    _pauses(monkeypatch)
    known, why = team.cursor_unknown("beta")
    assert known is None and CANNOT in why
    _position(team).write_bytes(b"")
    assert team.cursor_unknown("beta") == ("", "")


# ------------------------------------------------------------- the writers


def test_issue_case_1_ack_of_an_older_id_does_not_move_the_position_back(team, monkeypatch):
    first = team.send(sender="alpha", recipient="beta", body="one")
    second = team.send(sender="alpha", recipient="beta", body="two")
    team.advance_cursor("beta", second.id)
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team)
    with pytest.raises(store_mod.CursorUnreadable):
        team.advance_cursor("beta", first.id)
    monkeypatch.undo()
    assert team.cursor("beta") == second.id


@pytest.mark.parametrize(
    "argv",
    [["ack"], ["ack", "--id", "{second}"], ["recv", "--ack"], ["drain"], ["wait", "--timeout", "0"], ["sync"]],
    ids=["ack", "ack-id", "recv-ack", "drain", "wait", "sync"],
)
def test_commands_that_write_the_position_stop_and_change_nothing(team, monkeypatch, capsys, argv):
    first = team.send(sender="alpha", recipient="beta", body="one", meta={"request_id": "r-1"})
    second = team.send(sender="alpha", recipient="beta", body="two")
    _position(team).write_text("half-" + first.id, encoding="utf-8")
    before = {p.name: p.read_bytes() for p in team.state_dir.rglob("*") if p.is_file()}
    _pauses(monkeypatch)
    argv = [a.format(second=second.id) for a in argv]
    rc = cli.main(["--root", str(team.root), *argv[:1], "--for", "beta", *argv[1:]])
    assert rc != 0 and CANNOT in capsys.readouterr().err
    after = {p.name: p.read_bytes() for p in team.state_dir.rglob("*") if p.is_file()}
    assert after.get("beta.cursor") == before["beta.cursor"]
    assert {k: v for k, v in after.items() if k in before} == before  # nothing written that was there


def test_reply_with_an_unreadable_position_says_the_answer_was_not_sent_and_where_it_is_kept(
    team, monkeypatch, capsys, tmp_path
):
    team.send(sender="alpha", recipient="beta", kind="question", body="?", meta={"request_id": "r-1"})
    draft = tmp_path / "answer.md"
    draft.write_text("the answer\n", encoding="utf-8")
    _position(team).write_bytes(b"\xff")
    count = len(team.valid_messages())
    rc = cli.main(["--root", str(team.root), "reply", "--from", "beta", "--to-request", "r-1", "--file", str(draft)])
    err = " ".join(capsys.readouterr().err.split())
    assert rc == 2 and "your answer was not sent" in err and str(draft) in err and CANNOT in err, err
    assert len(team.valid_messages()) == count and draft.read_text(encoding="utf-8") == "the answer\n"


# ------------------------------------------------------------- the wrapper


def test_a_set_aside_with_an_unreadable_position_moves_nothing(team):
    """Before: the message left the inbox first, and only then did the position fail to read."""
    msg = team.send(sender="alpha", recipient="beta", body="poison")
    _position(team).write_bytes(b"\xff\xfe")
    with pytest.raises(store_mod.CursorUnreadable, match="not UTF-8"):
        team.dead_letter("beta", {"id": msg.id}, reason="test", failure_class="poison", at="t")
    assert (team.messages_dir / f"{msg.id}.json").exists()
    assert not (team.dead_letter_dir / "beta").exists() or not any((team.dead_letter_dir / "beta").iterdir())


def test_a_usage_notice_still_shows_when_that_agents_position_is_unknown(tmp_path):
    """Before: an unreadable position hid the agent's notices that nobody was told about."""
    from test_provider_wait_readers import cool, make_store

    store, mid = make_store(tmp_path)
    cool(store, mid, "overloaded")
    _position(store).write_bytes(b"\xff\xfe")
    assert [n["message_id"] for n in store.list_unrouted_usage_notices()] == [mid]


class Drive:
    def __init__(self, then=None):
        self.bodies: list[str] = []
        self.then = then

    def __call__(self, record):
        self.bodies.append(record["body"])
        if self.then is not None:
            self.then()
        return loop.DriveOutcome(ok=True)


def _handled_one_unread_one(team):
    first = team.send(sender="alpha", recipient="beta", body="handled")
    team.send(sender="alpha", recipient="beta", body="unread")
    team.advance_cursor("beta", first.id)
    return first


def test_wrapper_admission_with_an_unreadable_position_drives_no_turn(team, monkeypatch, run_loop):
    """Before: the position read as nothing, and the handled message was delivered again (a paid turn)."""
    _handled_one_unread_one(team)
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team)
    drive = Drive()
    with pytest.raises(store_mod.CursorUnreadable, match=CANNOT):
        run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=lambda _d: None, max_polls=5)
    assert drive.bodies == []


def test_wrapper_waits_for_a_write_in_progress_and_then_goes_on_without_a_turn_meanwhile(team, monkeypatch, run_loop):
    first = _handled_one_unread_one(team)
    _position(team).write_text(first.id[:15], encoding="utf-8")
    store_pauses = _pauses(monkeypatch)
    waits: list[float] = []

    def sleep(seconds):  # the wrapper's own wait: the writer finishes meanwhile
        waits.append(seconds)
        if len(waits) == 1:
            _position(team).write_text(first.id, encoding="utf-8")

    drive = Drive()
    turns = run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=sleep, max_polls=3)
    assert drive.bodies == ["unread"] and turns == 1 and waits and store_pauses


def test_wrapper_reports_a_write_that_never_finishes_after_a_stated_time(team, monkeypatch, run_loop):
    first = _handled_one_unread_one(team)
    _position(team).write_text(first.id[:15], encoding="utf-8")
    _pauses(monkeypatch)
    waits: list[float] = []
    drive = Drive()
    with pytest.raises(store_mod.CursorUnreadable, match="write may still be under way"):
        run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=waits.append, max_polls=3)
    assert drive.bodies == [] and sum(waits) >= loop.CURSOR_UNREADABLE_WAIT


def test_wrapper_boundary_after_a_turn_with_an_unreadable_position_drives_no_second_turn(team, monkeypatch, run_loop):
    team.send(sender="alpha", recipient="beta", body="only")
    broken = []
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team, when=lambda: bool(broken))
    drive = Drive(then=lambda: broken.append(True))
    with pytest.raises(store_mod.CursorUnreadable):
        run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=lambda _d: None, max_polls=5)
    assert drive.bodies == ["only"]


def test_scoped_wrapper_with_an_unreadable_position_drives_no_turn(team, monkeypatch, run_loop):
    """Before: the scoped floor fell back to nothing, and a message the agent had already read was delivered again."""
    done = team.send(sender="alpha", recipient="beta", kind="question", body="already read", meta={"request_id": "r-1"})
    team.advance_cursor("beta", done.id)
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team)
    drive = Drive()
    with pytest.raises(store_mod.CursorUnreadable):
        run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=lambda _d: None, max_polls=5, only_request_id="r-1")
    assert drive.bodies == []


def test_scoped_wrapper_waits_for_a_write_in_progress_without_a_turn(team, monkeypatch, run_loop):
    done = team.send(sender="alpha", recipient="beta", kind="question", body="already read", meta={"request_id": "r-1"})
    team.advance_cursor("beta", done.id)
    _position(team).write_text(done.id[:15], encoding="utf-8")
    _pauses(monkeypatch)
    waits: list[float] = []

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 1:
            _position(team).write_text(done.id, encoding="utf-8")

    drive = Drive()
    turns = run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=sleep, max_polls=3, only_request_id="r-1")
    assert (drive.bodies, turns, waits[0]) == ([], 0, loop.CURSOR_UNREADABLE_PAUSE)


def test_tidying_attempts_is_skipped_while_the_position_cannot_be_read(team):
    msg = team.send(sender="alpha", recipient="beta", body="one")
    team.record_attempt_start("beta", recv_api.next_record(team, "beta"), attempt_id="aaaaaaaaaaaa", at="t")
    team.advance_cursor("beta", msg.id)
    _position(team).write_bytes(b"\xff\xfe")
    loop._gc_attempts(team, "beta")
    assert team.attempt_record("beta", msg.id)


# ------------------------------------------------------- round 1 review: a finished turn, the scoped mark, the setter


def test_a_finished_turn_whose_position_cannot_be_saved_is_not_driven_again_after_a_restart(
    team, monkeypatch, run_loop
):
    """Review P1-1. The turn finished, then the position could not be read to save it: the run stops. Before, the
    attempt still said "in progress", so the restart took it for a crash and drove the same message again."""
    msg = team.send(sender="alpha", recipient="beta", body="only")
    broken = []
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team, when=lambda: bool(broken))
    drive = Drive(then=lambda: broken.append(True))
    with pytest.raises(store_mod.CursorUnreadable):
        run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=lambda _d: None, max_polls=5)
    assert team.attempt_record("beta", msg.id)["turn_finished_at"]
    broken.clear()  # access comes back; the wrapper is started again
    run_loop(team, "beta", drive, clock=lambda: 0.0, sleep=lambda _d: None, max_polls=5, max_turns=1)
    assert drive.bodies == ["only"]
    assert team.cursor("beta") == msg.id and team.attempt_record("beta", msg.id) is None


def test_scoped_turn_is_marked_read_and_the_stop_says_so_while_the_position_cannot_be_read(team, monkeypatch, run_loop):
    """Review P1-2, round 2: the one-time reviewer's mark is its record of the finished turn, so it is written; the
    run then stops, and its error says that this question was marked read (before, the run said nothing)."""
    msg = team.send(sender="alpha", recipient="beta", kind="question", body="work", meta={"request_id": "r-1"})
    broken = []
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team, when=lambda: bool(broken))
    drive = Drive(then=lambda: broken.append(True))
    with pytest.raises(store_mod.CursorUnreadable, match=loop.ONE_SHOT_MARKED):
        run_loop(
            team,
            "beta",
            drive,
            clock=lambda: 0.0,
            sleep=lambda _d: None,
            max_polls=5,
            max_turns=1,
            only_request_id="r-1",
        )
    assert drive.bodies == ["work"] and team.thread_seen("beta", "r-1") == msg.id


def test_scoped_mark_waits_for_the_position_and_then_marks(team, monkeypatch, run_loop):
    msg = team.send(sender="alpha", recipient="beta", kind="question", body="work", meta={"request_id": "r-1"})
    broken = []
    _pauses(monkeypatch)
    _unreadable(monkeypatch, team, when=lambda: bool(broken))
    waits: list[float] = []

    def sleep(seconds):  # the wrapper's own wait: access comes back meanwhile
        waits.append(seconds)
        broken.clear()

    drive = Drive(then=lambda: broken.append(True))
    turns = run_loop(
        team, "beta", drive, clock=lambda: 0.0, sleep=sleep, max_polls=5, max_turns=1, only_request_id="r-1"
    )
    assert (turns, drive.bodies, team.thread_seen("beta", "r-1")) == (1, ["work"], msg.id)
    assert waits[0] == loop.CURSOR_UNREADABLE_PAUSE


def test_set_cursor_never_overwrites_a_position_that_cannot_be_read(team):
    """Review P2: the setter itself refuses, not only the callers that read first."""
    msg = team.send(sender="alpha", recipient="beta", body="one")
    _position(team).write_text("damaged", encoding="utf-8")
    with pytest.raises(store_mod.CursorUnreadable):
        team.set_cursor("beta", msg.id)
    assert _position(team).read_text(encoding="utf-8") == "damaged"


def test_the_wait_for_a_write_in_progress_is_counted_by_elapsed_time(team, monkeypatch, run_loop):
    """Review P3: slow looks count too, so the wait ends at the stated time, not after that many pauses."""
    first = _handled_one_unread_one(team)
    _position(team).write_text(first.id[:15], encoding="utf-8")
    _pauses(monkeypatch)
    now = [0.0]

    def clock():  # every look at the clock is ten seconds later
        now[0] += 10.0
        return now[0]

    waits: list[float] = []
    with pytest.raises(store_mod.CursorUnreadable, match="write may still be under way"):
        run_loop(team, "beta", Drive(), clock=clock, sleep=waits.append, max_polls=3)
    assert sum(waits) < loop.CURSOR_UNREADABLE_WAIT


# ------------------------------------------- round 2 review: a finished one-shot turn is not driven again (codex-rev)


@pytest.mark.parametrize("use_gate", [False, True])
def test_completed_one_shot_is_not_repeated(tmp_path, monkeypatch, use_gate):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="work", meta={"request_id": "r1"})
    if use_gate:
        store.write_waiting(
            "beta", {"mode": "wrapper-loop", "wrapper_generation": "w1", "wait_token": "w1", "pid": 1234}
        )

    def gate():
        return obligations.DetectionCommitGate.from_environment(store, "beta", fence="w1") if use_gate else None

    broken = [False]
    real = Path.read_text

    def read(path, *args, **kwargs):
        if path == store.state_dir / "beta.cursor" and broken[0]:
            raise PermissionError(13, "denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(store_mod, "_pause", lambda _: None)
    calls = []

    def drive(record):
        calls.append(record["body"])
        if len(calls) == 1:
            broken[0] = True
        return loop.DriveOutcome(ok=True)

    with pytest.raises(CursorUnreadable):
        loop.run_loop(
            store,
            "beta",
            drive,
            commit_gate=gate(),
            sleep=lambda _: None,
            max_polls=5,
            max_turns=1,
            only_request_id="r1",
        )
    broken[0] = False
    loop.run_loop(
        store, "beta", drive, commit_gate=gate(), sleep=lambda _: None, max_polls=5, max_turns=1, only_request_id="r1"
    )
    assert calls == ["work"]


# ------------------------------------- round 6: one-time stop, then a restart (codex-rev cross-mode case, #1237 limit)


def _blocked_position(monkeypatch, store: Store) -> list[bool]:
    blocked = [False]
    real = Path.read_text

    def read(path, *args, **kwargs):
        if path == store.state_dir / "beta.cursor" and blocked[0]:
            raise PermissionError(13, "denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(store_mod, "_pause", lambda _: None)
    return blocked


def test_later_same_thread_message_survives(tmp_path, monkeypatch):
    """A message that arrives in the same thread during the one-time turn is still unread after the stop."""
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    first = store.send(sender="alpha", recipient="beta", kind="question", body="first", meta={"request_id": "r1"})
    blocked = _blocked_position(monkeypatch, store)
    other = []

    def drive(record):
        other.append(
            store.send(sender="alpha", recipient="beta", kind="message", body="second", meta={"request_id": "r1"})
        )
        blocked[0] = True
        return loop.DriveOutcome(ok=True)

    with pytest.raises(CursorUnreadable):
        loop.run_loop(store, "beta", drive, sleep=lambda _: None, max_polls=5, max_turns=1, only_request_id="r1")
    blocked[0] = False
    assert store.thread_seen("beta", "r1") == first.id
    assert [r["id"] for r in recv_api.records(store, "beta", scoped_request_id="r1")] == [other[0].id]


@pytest.mark.xfail(
    strict=True, reason="#1237 known limit: a continuous restart after a one-time stop repeats the finished turn"
)
def test_continuous_restart_does_not_redrive_finished_one_shot(tmp_path, monkeypatch):
    """After a one-time stop, start the agent one-time again (the guide says so). A continuous wrapper started
    instead reads only the global position, which the stop did not move, so it runs the finished question again."""
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="work", meta={"request_id": "r1"})
    blocked = _blocked_position(monkeypatch, store)
    calls = []

    def drive(record):
        calls.append(record["body"])
        if len(calls) == 1:
            blocked[0] = True
        return loop.DriveOutcome(ok=True)

    with pytest.raises(CursorUnreadable):
        loop.run_loop(store, "beta", drive, sleep=lambda _: None, max_polls=5, max_turns=1, only_request_id="r1")
    blocked[0] = False
    loop.run_loop(store, "beta", drive, sleep=lambda _: None, max_polls=5, max_turns=1)
    assert calls == ["work"]
