"""#1258: a seat whose answers are checked waits when its usage allowance runs out on a question it must answer.

Before: the turn that met the limit was handed to the retry of a saved bus operation that did not exist, and the wrapper
stopped; after a restart the question was marked failed without being tried. Now the wrapper keeps the existing wait
(Codex's limit sentence: 15, 30 and 60 minutes, no try before the wait is over; Claude's usage limit: its stated reset,
and one try after every restart), and the turn that met the limit is set back as the same unused reservation, so the
paid-turn count never drops and never climbs for it. Unused means: the answer is not in the message log, nothing was
captured, and no recognised send was attempted (only a fresh Codex session reports its commands; Claude's adapter does
not, #1267, nor does a failed resumed Codex turn). Work done before the limit can repeat after the wait.

The real wrap drive, loop and commit gate; only the program (a scripted stand-in model behind the real event parsing)
and the clock are fakes. The model runs the real CLI in process for the commands it gives.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, run, session
from agenttalk.wrapper import usage_park as park
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, DispatchRefused, PolicySnapshot
from test_1257_refused_send_checked_seat import _captured
from test_879_safety import REAL, limit_turn
from test_usage_park_loop import Clock, Crash, Stream, T0, case1, ok_turn

SEAT = "beta"
QUESTION = "What is 19 * 21?"
ANSWER = "399"
CODEX_OK = [
    {"type": "thread.started", "thread_id": "t-1"},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "done"}},
    {"type": "turn.completed", "usage": {}},
]


@pytest.fixture(autouse=True)
def _earlier_wrappers_are_gone(monkeypatch):
    """A restart: the wrapper that held the question before has exited (the same test process plays both)."""
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.init(["alpha", SEAT, "lead"])
    store.set_operator_facing("lead")
    return store


def _question(store: Store, request_id: str = "q-1", body: str = QUESTION):
    return store.send(sender="alpha", recipient=SEAT, kind="question", body=body, meta={"request_id": request_id})


def _gate(store: Store, fence: str) -> DetectionCommitGate:
    store.write_waiting(
        SEAT, {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence, "pid": os.getpid()}
    )
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {SEAT: {"grade": DETECTION_GRADE}}}, SEAT)
    return DetectionCommitGate(store, SEAT, policy, fence=fence)


def _cli(root: Path, args: list[str]) -> tuple[int, str]:
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        try:
            code = cli.main(["--root", str(root), *args])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, err.getvalue()


def claude_limit(reset: int | None = None) -> list[dict]:
    """Claude's real five-hour limit event and error result; ``reset`` moves its stated reset time."""
    events = case1()
    if reset is not None:
        info = events[1]["rate_limit_info"]
        info["resetsAt"] = info["unifiedWindows"]["five_hour"]["resetsAt"] = reset
    return events


class Model:
    """A stand-in model behind the real wrap drive. Each turn takes the next step (the last repeats):

    ``limit``     the provider's limit, nothing else done
    ``answer``    writes the answer to the turn's draft and runs the reply the wrapper gave, then ends well
    ``draft``     writes the answer to the draft only, then meets the limit
    ``send``      runs the reply the wrapper gave with the draft as it is, then ends well
    ``other``     sends another message (to alpha), then meets the limit
    ``answered``  answers, then meets the limit in the same turn
    ``nothing``   ends well without doing anything
    ``crash``     the wrapper dies during the turn
    """

    def __init__(self, root: Path, provider: str, *steps, limit=None, resumable=True):
        self.root, self.provider, self.steps, self.resumable = root, provider, list(steps), resumable
        self.limit = limit or (limit_turn(REAL) if provider == "codex" else claude_limit())
        self.state = session.SessionState(cli=provider, claude_session_id="sid-1")
        self.turns: list[dict] = []  # the owed action of every turn the program was started for
        self.plain: list[str] = []  # the bodies of the messages without an owed answer it worked on
        self.current: dict = {}

    def _step(self) -> str:
        return self.steps[min(len(self.turns) - 1, len(self.steps) - 1)]

    def _ran(self, args: list[str], code: int) -> list[dict]:
        if self.provider != "codex":  # Claude's adapter passes no command (#1267)
            return []
        return [
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "exit_code": code,
                    "status": "completed" if code == 0 else "failed",
                    "command": "agenttalk " + " ".join(args),
                    "aggregated_output": "",
                },
            }
        ]

    def _ended(self, items: list[dict], *, limited: bool) -> list[dict]:
        if self.provider == "codex":
            tail = self.limit if limited else CODEX_OK
            head = tail[:2] if self.resumable else tail[1:2]  # without a thread id the next turn starts afresh
            return [*head, *items, *tail[2:]]
        return copy.deepcopy(self.limit) if limited else ok_turn()

    def spawn(self, argv, stdin):
        owed = self.current.get("owed_action")
        if owed is None:  # a message nobody waits an answer for
            self.plain.append(self.current.get("body"))
            return Stream(json.dumps(e) for e in self._ended([], limited=False))
        self.turns.append(owed)
        step = self._step()
        draft = Path(owed["draft_path"])
        if step == "crash":
            raise Crash("the wrapper died during the turn")
        if step == "nothing":
            return Stream(json.dumps(e) for e in self._ended([], limited=False))
        if step == "limit":
            return Stream(json.dumps(e) for e in self._ended([], limited=True))
        if step == "draft":
            draft.write_text(ANSWER, encoding="utf-8")
            return Stream(json.dumps(e) for e in self._ended([], limited=True))
        if step == "torn":  # the reply was saved for sending, but its saved record is damaged
            draft.write_text(ANSWER, encoding="utf-8")
            marker = Store(self.root)._operation_intent_path(SEAT, owed["terminal_operation_nonce"])
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("{ torn", encoding="utf-8")
            return Stream(json.dumps(e) for e in self._ended([], limited=True))
        if step == "no-draft":  # the reply was saved for sending, then its text went missing
            _captured(Store(self.root), owed, ANSWER)
            draft.unlink()
            return Stream(json.dumps(e) for e in self._ended([], limited=True))
        if step == "other":
            args = ["send", "--from", SEAT, "--to", "alpha", "-m", "working on it"]
            code, _ = _cli(self.root, args)
            return Stream(json.dumps(e) for e in self._ended(self._ran(args, code), limited=True))
        if step in ("answer", "answered"):
            draft.write_text(ANSWER, encoding="utf-8")
        args = list(owed["argv"][3:])
        code, _ = _cli(self.root, args)
        return Stream(json.dumps(e) for e in self._ended(self._ran(args, code), limited=step == "answered"))


def serve(store: Store, model: Model, clock: Clock, fence: str, *, polls: int, notices=None, park_on=True, **kw) -> int:
    """One wrapper run: the real drive, loop and gate, a new fence and wrapper generation for each start."""
    real = run.make_drive(
        store,
        SEAT,
        model.provider,
        model.state,
        [model.provider],
        spawn=model.spawn,
        clock=clock.now,
        render=False,
        heartbeat=lambda: None,
        usage_limit_park=park_on,
    )

    def drive(record):
        model.current = record
        return real(record)

    told = notices if notices is not None else []
    return loop.run_loop(
        store,
        SEAT,
        drive,
        commit_gate=_gate(store, fence),
        clock=clock.now,
        sleep=clock.sleep,
        now_iso=clock.iso,
        max_polls=polls,
        wrapper_generation=fence,
        usage_limit_park=park_on,
        on_escalate=lambda info: told.append(info) or True,
        **kw,
    )


class Steps(Clock):
    """Every sleep of the loop is at least ``step`` seconds, so a wait of minutes or hours passes in a few polls."""

    def __init__(self, t, step=600.0):
        super().__init__(t)
        self.step = step

    def sleep(self, delay):
        super().sleep(max(delay, self.step))


def admission(store: Store) -> dict:
    ledger = json.loads((store.state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8"))
    [row] = ledger["obligations"].values()
    return row


def replies(store: Store, inbound_id: str) -> list[str]:
    return [
        m.body for m in store.valid_messages() if m.sender == SEAT and (m.meta or {}).get("in_reply_to") == inbound_id
    ]


def nonces(model: Model) -> list[str]:
    return [owed["terminal_operation_nonce"] for owed in model.turns]


def waiting(store: Store, inbound) -> None:
    """The question is open, unread, unanswered and not failed, and its wait is saved."""
    assert admission(store)["state"] == "open"
    assert store.cursor(SEAT) == "" and replies(store, inbound.id) == []
    assert obligations.delivery_failed_for(store, "q-1", "alpha") is None
    assert park.is_parked(store.attempt_record(SEAT, inbound.id))


def answered_once(store: Store, inbound, *, paid: int) -> None:
    assert replies(store, inbound.id) == [ANSWER]
    assert store.cursor(SEAT) == inbound.id
    assert obligations.delivery_failed_for(store, "q-1", "alpha") is None
    assert admission(store)["paid_dispatches_total"] == paid
    assert store.attempt_record(SEAT, inbound.id) is None  # no saved wait is left behind
    assert not store.usage_limit_park_path(SEAT).exists()


# ------------------------------------------------------------- three starts, then the allowance is back


@pytest.mark.parametrize(("provider", "tries_per_start"), [("codex", 0), ("claude", 1)])
def test_three_starts_neither_fail_the_question_nor_try_early_then_it_is_answered_once(
    tmp_path, provider, tries_per_start
):
    """Codex: no try before the saved wait is over, also after a restart. Claude: exactly one try per restart (the
    only way out when its reset time is unusable); each try is the same reservation, so no paid turn is spent."""
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Clock(T0)
    model = Model(tmp_path, provider, "limit")
    told: list = []

    serve(store, model, clock, "wrapper-1", polls=6, notices=told)
    assert len(model.turns) == 1
    waiting(store, inbound)
    for start in (2, 3):
        serve(store, model, clock, f"wrapper-{start}", polls=6, notices=told)
        assert len(model.turns) == 1 + (start - 1) * tries_per_start
        waiting(store, inbound)
    assert admission(store)["paid_dispatches_total"] == 1
    assert len(set(nonces(model))) == 1 and {t["purpose"] for t in model.turns} == {"initial"}
    assert told and all(info["failure_class"] == loop.CLASS_USAGE_LIMIT for info in told)

    clock.t = store.attempt_record(SEAT, inbound.id)["wake_epoch"] + 1
    model.steps = ["answer"]
    serve(store, model, clock, "wrapper-4", polls=6)
    answered_once(store, inbound, paid=1)
    assert len(set(nonces(model))) == 1  # the answer went out under the first reservation


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_repeated_real_limits_in_one_run_then_one_answer_with_the_same_reservation(tmp_path, provider):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, provider, "limit", "limit", "limit", "answer")
    if provider == "claude":  # each probe states a later reset
        resets = iter([T0 + 1800, T0 + 3600, T0 + 5400])
        original = model._ended

        def later(items, *, limited):
            if limited:
                model.limit = claude_limit(next(resets))
            return original(items, limited=limited)

        model._ended = later

    serve(store, model, clock, "wrapper-1", polls=60)

    assert len(model.turns) == 4
    answered_once(store, inbound, paid=1)
    assert len(set(nonces(model))) == 1


def test_a_limit_after_one_paid_turn_is_already_used_waits_and_then_answers(tmp_path):
    """The first turn did nothing (a paid turn is used); the second (the recovery) meets the limit: the question waits
    and the same recovery turn answers later, never a third paid turn and never a failed question."""
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "codex", "nothing", "limit", "limit", "answer")

    serve(store, model, clock, "wrapper-1", polls=60)

    assert [t["purpose"] for t in model.turns] == ["initial", "recovery", "recovery", "recovery"]
    assert len(set(nonces(model)[1:])) == 1
    answered_once(store, inbound, paid=2)


@pytest.mark.parametrize("reset", [T0 - 60, T0 + 9 * 86400], ids=["in-the-past", "too-far-ahead"])
def test_a_claude_limit_with_an_unusable_reset_tries_once_per_restart_and_is_answered(tmp_path, reset):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "claude", "limit", limit=claude_limit(reset))

    serve(store, model, clock, "wrapper-1", polls=20)  # no wake time: it waits until the next start
    assert len(model.turns) == 1
    assert store.attempt_record(SEAT, inbound.id).get("wake_epoch") is None
    waiting(store, inbound)
    serve(store, model, clock, "wrapper-2", polls=20)
    assert len(model.turns) == 2
    waiting(store, inbound)
    model.steps = ["answer"]
    serve(store, model, clock, "wrapper-3", polls=6)
    assert len(model.turns) == 3
    answered_once(store, inbound, paid=1)
    assert len(set(nonces(model))) == 1


# ------------------------------------------------------------- what the turn did before the limit


def test_a_limit_turn_that_wrote_the_draft_but_did_not_send_it_sends_that_draft_later(tmp_path):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "codex", "draft", "send")

    serve(store, model, clock, "wrapper-1", polls=30)

    assert len(model.turns) == 2 and model.turns[0]["draft_path"] == model.turns[1]["draft_path"]
    answered_once(store, inbound, paid=1)  # the draft of the first turn is the answer


def test_a_limit_after_the_answer_gives_no_second_turn(tmp_path):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "codex", "answered")

    serve(store, model, clock, "wrapper-1", polls=30)

    assert len(model.turns) == 1
    answered_once(store, inbound, paid=1)


@pytest.mark.parametrize(("provider", "paid"), [("codex", 2), ("claude", 1)])
def test_a_limit_after_another_send_does_not_stop_the_wrapper(tmp_path, provider, paid):
    """Codex: the send is recognised, so that turn counts as used and the recovery turn answers after the wait.
    Claude: its adapter cannot tell (#1267), so the first two checks decide and the same reservation answers; the
    other send repeats, an accepted tradeoff."""
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0, step=3600)  # Claude's stated reset is 13 hours ahead
    model = Model(tmp_path, provider, "other", "answer")

    serve(store, model, clock, "wrapper-1", polls=60)

    assert len(model.turns) == 2
    answered_once(store, inbound, paid=paid)
    assert [m.body for m in store.messages_for("alpha") if m.body == "working on it"] == ["working on it"]


@pytest.mark.parametrize("resumable", [False, True], ids=["new-turns", "continued-turns"])
def test_the_extra_turn_after_a_send_is_given_once(tmp_path, resumable):
    """#1285: the turn after the wait sends and meets the limit again: no third wait, the question fails as before."""
    store = _store(tmp_path)
    inbound = _question(store)
    model = Model(tmp_path, "codex", "nothing", "other", resumable=resumable)

    for start in (1, 2, 3):
        serve(store, model, Steps(T0 + start * 10**6, step=3600), f"wrapper-{start}", polls=60)

    assert [t["purpose"] for t in model.turns] == ["initial", "recovery", "recovery"]
    assert obligations.delivery_failed_for(store, "q-1", "alpha") is not None
    assert admission(store)["paid_dispatches_total"] == 2 and replies(store, inbound.id) == []
    assert [m.body for m in store.messages_for("alpha") if m.body == "working on it"] == ["working on it"] * 2


@pytest.mark.parametrize("resumable", [False, True], ids=["new-turns", "continued-turns"])
@pytest.mark.parametrize(("provider", "after"), [("codex", "answer"), ("claude", "answer"), ("codex", "nothing")])
def test_a_limit_on_the_last_paid_turn_after_a_send_waits_for_one_more_turn(tmp_path, provider, after, resumable):
    """#1285: the allowance does not fail the question, the used turns stay counted, and if the turn after the wait
    fails for another reason the question fails as before."""
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0, step=3600)
    model = Model(tmp_path, provider, "nothing", "other", after, resumable=resumable)

    serve(store, model, clock, "wrapper-1", polls=60)

    assert [t["purpose"] for t in model.turns] == ["initial", "recovery", "recovery"]
    assert len(set(nonces(model)[1:])) == 1
    if after == "answer":
        answered_once(store, inbound, paid=2)
    else:
        assert replies(store, inbound.id) == [] and admission(store)["paid_dispatches_total"] == 2
        assert obligations.delivery_failed_for(store, "q-1", "alpha") is not None


# ------------------------------------------------------------- crashes, stops and the question ending by itself


def test_a_crash_during_a_try_gives_at_most_one_extra_try(tmp_path):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Clock(T0)
    model = Model(tmp_path, "codex", "limit", "crash", "answer")

    serve(store, model, clock, "wrapper-1", polls=6)
    clock.t = store.attempt_record(SEAT, inbound.id)["wake_epoch"] + 1
    with pytest.raises(Crash):
        serve(store, model, clock, "wrapper-2", polls=6)
    assert len(model.turns) == 2

    serve(store, model, Steps(clock.t), "wrapper-3", polls=30)  # the wait the crash left, then one try

    assert len(model.turns) == 3  # the try after the crash is the only extra one
    answered_once(store, inbound, paid=2)


def test_a_crash_after_the_reservation_is_set_back_and_before_the_wait_is_saved_costs_one_early_try(
    tmp_path, monkeypatch
):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Clock(T0)
    model = Model(tmp_path, "codex", "limit", "answer")
    saved = Store.record_attempt_result

    def dies(self, *args, **kw):
        if kw.get("cooldown") or kw.get("usage_limit"):
            raise Crash("the wrapper died before the wait was saved")
        return saved(self, *args, **kw)

    monkeypatch.setattr(Store, "record_attempt_result", dies)
    with pytest.raises(Crash):
        serve(store, model, clock, "wrapper-1", polls=6)
    monkeypatch.setattr(Store, "record_attempt_result", saved)
    assert admission(store)["paid_dispatches_total"] == 1

    serve(store, model, clock, "wrapper-2", polls=6)

    assert len(model.turns) == 2 and len(set(nonces(model))) == 1
    answered_once(store, inbound, paid=1)


def test_a_stop_request_during_the_wait_stands_the_seat_down_without_a_turn(tmp_path):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Clock(T0)
    model = Model(tmp_path, "codex", "limit")
    serve(store, model, clock, "wrapper-1", polls=4)
    rc = cli.main(
        ["--root", str(tmp_path), "release", "--from", "lead", "--to", SEAT, "--relay-human", "-m", "stop for today"]
    )
    assert rc == 0

    clock.t = store.attempt_record(SEAT, inbound.id)["wake_epoch"] + 1  # even with the wait over
    assert serve(store, model, clock, "wrapper-2", polls=50) == 0

    assert len(model.turns) == 1
    waiting(store, inbound)


@pytest.mark.parametrize("how", ["answered", "withdrawn"])
def test_an_answer_or_withdrawal_during_the_wait_leaves_no_wait_and_the_next_message_runs(tmp_path, how):
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Clock(T0)
    model = Model(tmp_path, "codex", "limit")
    serve(store, model, clock, "wrapper-1", polls=4)
    waiting(store, inbound)
    if how == "answered":  # the reply the wrapper gave lands after all, under the set-back reservation
        owed = model.turns[0]
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        assert _cli(tmp_path, list(owed["argv"][3:]))[0] == 0
    else:
        store.send(
            sender="alpha",
            recipient=SEAT,
            kind="rescind",
            body="withdrawn",
            meta={"request_id": "q-1", "target_msg_id": inbound.id},
        )

    serve(store, model, clock, "wrapper-2", polls=6)  # still inside the saved wait

    assert store.cursor(SEAT) >= inbound.id and len(model.turns) == 1  # resolved, without another turn
    assert store.attempt_record(SEAT, inbound.id) is None
    assert not store.usage_limit_park_path(SEAT).exists()
    assert obligations.delivery_failed_for(store, "q-1", "alpha") is None
    later = store.send(sender="alpha", recipient=SEAT, kind="message", body="a later message")
    serve(store, model, clock, "wrapper-3", polls=6)
    assert model.plain[-1:] == ["a later message"] and store.cursor(SEAT) == later.id


@pytest.mark.parametrize("damage", ["torn", "no-draft"])
@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_an_uncertain_saved_reply_at_the_limit_stays_held_and_nothing_is_sent(tmp_path, provider, damage):
    """Something is saved under the turn's operation number, but it cannot be sent as it is (a damaged record, or a
    record whose text is gone): the limit does not change #1257's handling. The wrapper stops before anything else is
    sent, the question stays open and unread, no second paid turn is spent, and nothing is marked failed."""
    store = _store(tmp_path)
    inbound = _question(store)
    model = Model(tmp_path, provider, damage, "answer")

    with pytest.raises(DispatchRefused, match="not durably reserved"):
        serve(store, model, Steps(T0), "wrapper-1", polls=30)

    assert len(model.turns) == 1 and replies(store, inbound.id) == []
    assert store.cursor(SEAT) == "" and admission(store)["state"] == "open"
    assert admission(store)["paid_dispatches_total"] == 1
    assert obligations.delivery_failed_for(store, "q-1", "alpha") is None


# ------------------------------------------------------------- the attempt file cannot be written at the start

HOLDER = """
import ctypes, sys
from ctypes import wintypes
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateFileW.restype = wintypes.HANDLE
kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
handle = kernel.CreateFileW(sys.argv[1], 0x80000000, 0, None, 4, 0x80, None)  # read, NO sharing, open or create
if handle in (None, wintypes.HANDLE(-1).value):
    sys.exit(ctypes.get_last_error() or 1)
print("held", flush=True)
sys.stdin.readline()
kernel.CloseHandle(handle)
"""


@contextlib.contextmanager
def held(store: Store, how: str, monkeypatch):
    """The attempt file is held by another program (a virus scanner, a backup) that denies all sharing: on Windows a
    real handle without sharing, from this process or from another one; elsewhere a stand-in that refuses the write
    and reads nothing, as such a handle does."""
    path = store._attempts_path(SEAT)
    path.parent.mkdir(parents=True, exist_ok=True)
    if how == "stand-in":
        with monkeypatch.context() as patch:

            def refuse(self, agent, data):
                raise PermissionError(13, "The process cannot access the file because it is being used", str(path))

            patch.setattr(Store, "_write_attempts", refuse)
            patch.setattr(
                Store, "dead_letter_attempts", lambda self, agent: {"schema_version": 1, "agent": agent, "messages": {}}
            )
            yield
        return
    holder = (
        subprocess.Popen(
            [sys.executable, "-I", "-c", HOLDER, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        if how == "another-process"
        else None
    )
    if holder is not None:
        assert holder.stdout.readline().strip() == "held"
        try:
            yield
        finally:
            holder.communicate("\n", timeout=30)
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 4, 0x80, None)
    assert handle not in (None, wintypes.HANDLE(-1).value), ctypes.get_last_error()
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


HOLDS = [
    pytest.param("stand-in", id="stand-in"),
    pytest.param(
        "this-process",
        id="this-process",
        marks=pytest.mark.skipif(sys.platform != "win32", reason="a handle without sharing is Windows only"),
    ),
    pytest.param(
        "another-process",
        id="another-process",
        marks=pytest.mark.skipif(sys.platform != "win32", reason="a handle without sharing is Windows only"),
    ),
]


def start(store, model, clock, fence, **kw) -> None:
    """One wrapper start; a start that dies with an error is a start that failed (the supervisor starts it again)."""
    with contextlib.suppress(OSError):
        serve(store, model, clock, fence, polls=4, **kw)


@pytest.mark.parametrize("how", HOLDS)
@pytest.mark.parametrize("park_on", [True, False], ids=["waiting-on", "waiting-off"])
@pytest.mark.parametrize("used", [0, 1], ids=["two-tries-left", "one-try-left"])
def test_a_held_attempt_file_at_the_start_does_not_keep_the_question_from_its_turn(
    tmp_path, monkeypatch, how, park_on, used
):
    """The helper file serves the waiting; it never decides whether a question gets its turn. While it cannot be
    written, the turn starts anyway, as on main, and the question is answered once, also with one paid turn left."""
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Clock(T0)
    model = Model(tmp_path, "codex", *(["nothing"] * used), "answer")
    if used:
        serve(store, model, clock, "wrapper-0", polls=1, park_on=park_on)
        assert len(model.turns) == 1 and admission(store)["paid_dispatches_total"] == 1

    with held(store, how, monkeypatch):
        serve(store, model, clock, "wrapper-1", polls=4, park_on=park_on)
        assert len(model.turns) == used + 1
        assert replies(store, inbound.id) == [ANSWER] and store.cursor(SEAT) == inbound.id
        assert admission(store)["paid_dispatches_total"] == used + 1
        assert obligations.delivery_failed_for(store, "q-1", "alpha") is None


@pytest.mark.parametrize("how", HOLDS)
def test_a_held_attempt_file_costs_a_saved_wait_one_early_try_at_most(tmp_path, monkeypatch, how):
    """While the file is held, the saved wait cannot be read: one try comes early. It meets the limit, the wrapper
    keeps that wait in memory (no crash, no further try, no paid turn), and after the wait the question is answered
    once with its first reservation."""
    store = _store(tmp_path)
    inbound = _question(store)
    clock = Steps(T0)
    model = Model(tmp_path, "codex", "limit", "limit", "answer")
    serve(store, model, Clock(T0), "wrapper-1", polls=2)
    waiting(store, inbound)

    with held(store, how, monkeypatch):
        serve(store, model, Clock(T0), "wrapper-2", polls=8)  # no time passes: the in-memory wait holds
        assert len(model.turns) == 2  # the one early try
        assert replies(store, inbound.id) == [] and admission(store)["paid_dispatches_total"] == 1

    serve(store, model, clock, "wrapper-3", polls=30)
    assert len(model.turns) == 3
    answered_once(store, inbound, paid=1)
    assert len(set(nonces(model))) == 1


@pytest.mark.parametrize("how", HOLDS)
def test_a_stop_request_is_honoured_during_a_wait_kept_only_in_memory(tmp_path, monkeypatch, how):
    """The file is held: the one early try meets the limit and its wait is kept in memory. A stop request queued
    behind the question then stands the seat down at the next poll, without another turn."""
    store = _store(tmp_path)
    inbound = _question(store)
    model = Model(tmp_path, "codex", "limit", "limit", "answer")
    serve(store, model, Clock(T0), "wrapper-1", polls=2)
    waiting(store, inbound)
    rc = cli.main(
        ["--root", str(tmp_path), "release", "--from", "lead", "--to", SEAT, "--relay-human", "-m", "stop for today"]
    )
    assert rc == 0

    with held(store, how, monkeypatch):
        serve(store, model, Clock(T0), "wrapper-2", polls=8)
        assert len(model.turns) == 2  # the one early try, then no further turn
    assert store.stand_down_honoured_ids(SEAT)
    assert replies(store, inbound.id) == [] and store.cursor(SEAT) == ""
    assert admission(store)["paid_dispatches_total"] == 1


# ------------------------------------------------------------- what this change leaves alone


def test_a_refused_reply_without_a_limit_still_takes_1257s_path(tmp_path):
    """A real refused reply (a malformed --meta value, exit 2): the second turn is told why and answers."""
    store = _store(tmp_path)
    inbound = _question(store)
    model = Model(tmp_path, "codex", "answer")
    original = model.spawn

    def refused_first(argv, stdin):
        if model.turns:
            return original(argv, stdin)
        owed = model.current["owed_action"]
        model.turns.append(owed)
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        args = [*owed["argv"][3:], "--meta", "oops"]
        code, out = _cli(tmp_path, args)
        assert code == 2
        item = {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "exit_code": code,
                "status": "failed",
                "command": "agenttalk " + " ".join(args),
                "aggregated_output": out,
            },
        }
        return Stream(json.dumps(e) for e in [*CODEX_OK[:2], item, *CODEX_OK[2:]])

    model.spawn = refused_first
    serve(store, model, Steps(T0), "wrapper-1", polls=12)

    assert [t["purpose"] for t in model.turns] == ["initial", "recovery"]
    assert model.turns[1]["previous_attempt_refused"]["kind"] == "malformed_meta"
    answered_once(store, inbound, paid=2)
