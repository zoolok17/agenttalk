"""#1258: the complete table of a held file around a checked question's turn, compared with main.

Another program (a virus scanner, a backup) can hold a file without sharing. Two files matter here: the helper file
that keeps a saved wait (``state/dead-letter-attempts/<agent>.json``) and the file with the paid-turn counts
(``state/owed-action/ledger.json``). Each row holds one of them, both or neither, at one moment:

* ``before``  from the moment the turn is reserved (its paid-turn count already made) until two pauses of the loop;
* ``during``  while the program runs the turn;
* ``after``   from the end of the turn until two pauses of the loop.

A hold also ends when that wrapper start ends: a scanner does not hold a file forever. A supervisor stand-in starts the
wrapper up to three times. The row then records the turns started, the paid turns counted, the answers sent, whether the
question was marked failed and whether a wrapper start died, and, in a second run with a stop request queued behind the
question, whether the stop request got through.

``MAIN`` holds the same rows measured on main 1219e6cc (run this file there with TABLE_OUT_1258 set). The rule the
test checks: no row is worse than main. The real wrap drive, loop and commit gate; the program is a scripted stand-in
behind the real event parsing, and the clock is a fake whose every pause lasts at least half an hour.
"""

from __future__ import annotations

import contextlib
import copy
import io
import itertools
import json
import os
import sys
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, run, session
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot
from test_879_safety import REAL, limit_turn
from test_usage_park_loop import Clock, Stream, T0, case1, ok_turn

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="a handle without sharing is Windows only")

SEAT = "beta"
ANSWER = "399"
CODEX_OK = [
    {"type": "thread.started", "thread_id": "t-1"},
    {"type": "turn.started"},
    {"type": "item.completed", "item": {"id": "i1", "type": "agent_message", "text": "done"}},
    {"type": "turn.completed", "usage": {}},
]
HOLDS = ["helper", "count", "both"]
WHENS = ["before", "during", "after"]
ROWS = [
    (hold, when, turn, wait, kind, provider)
    for (hold, when), turn, wait, kind, provider in itertools.product(
        [*itertools.product(HOLDS, WHENS), ("neither", "-")],
        ["first", "last"],
        ["no-wait", "saved-wait"],
        ["answers", "limit-then-answers"],
        ["codex", "claude"],
    )
]


@pytest.fixture(autouse=True)
def _earlier_wrappers_are_gone(monkeypatch):
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")


class Pauses(Clock):
    """Every pause of the loop lasts at least half an hour, and it is counted (a hold ends after two of them)."""

    def __init__(self, t, on_pause):
        super().__init__(t)
        self.on_pause = on_pause

    def sleep(self, delay):
        super().sleep(max(delay, 1800.0))
        self.on_pause()


class Hold:
    """Holds files with a Windows handle that denies all sharing, as a scanner or a backup does."""

    def __init__(self, paths: list[tuple[Path, bool]]):
        self.paths, self.handles, self.pauses_left, self.used = paths, [], None, False
        import ctypes
        from ctypes import wintypes

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateFileW.restype = wintypes.HANDLE
        self.kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        self.invalid = wintypes.HANDLE(-1).value

    def take(self, *, pauses: int | None) -> None:
        """Hold the files, once per row; ``pauses``: freed after that many loop pauses. The helper file is created
        empty when it is missing (an empty one reads as no saved wait); an absent count file is left absent."""
        if self.used:
            return
        self.used, self.pauses_left = True, pauses
        for path, create in self.paths:
            if create or path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                handle = self.kernel.CreateFileW(str(path), 0x80000000, 0, None, 4 if create else 3, 0x80, None)
                assert handle not in (None, self.invalid), self.kernel.GetLastError()
                self.handles.append(handle)

    def free(self) -> None:
        while self.handles:
            self.kernel.CloseHandle(self.handles.pop())
        self.pauses_left = None

    def paused(self) -> None:
        if self.pauses_left is not None:
            self.pauses_left -= 1
            if self.pauses_left <= 0:
                self.free()


class Model:
    """A stand-in program: ``limit`` meets the provider's limit, ``answer`` sends the reply the wrapper gave,
    ``nothing`` ends well without doing anything. Each turn takes the next step; the last one repeats."""

    def __init__(self, root: Path, provider: str, steps: list[str]):
        self.root, self.provider, self.steps = root, provider, steps
        self.limit = limit_turn(REAL) if provider == "codex" else case1()
        self.state = session.SessionState(cli=provider, claude_session_id="sid-1")
        self.turns = 0
        self.current: dict = {}

    def _cli(self, args: list[str]) -> int:
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            try:
                return cli.main(["--root", str(self.root), *args])
            except SystemExit as exc:
                return exc.code if isinstance(exc.code, int) else 2

    def spawn(self, argv, stdin):
        owed = self.current.get("owed_action")
        if owed is None:
            return Stream(json.dumps(e) for e in (CODEX_OK if self.provider == "codex" else ok_turn()))
        step = self.steps[min(self.turns, len(self.steps) - 1)]
        self.turns += 1
        if step == "nothing":
            return Stream(json.dumps(e) for e in (CODEX_OK if self.provider == "codex" else ok_turn()))
        if step == "limit":
            return Stream(json.dumps(e) for e in copy.deepcopy(self.limit))
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        args = list(owed["argv"][3:])
        code = self._cli(args)
        if self.provider != "codex":
            return Stream(json.dumps(e) for e in ok_turn())
        item = {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "exit_code": code,
                "status": "completed" if code == 0 else "failed",
                "command": "agenttalk " + " ".join(args),
                "aggregated_output": "",
            },
        }
        return Stream(json.dumps(e) for e in [*CODEX_OK[:2], item, *CODEX_OK[2:]])


def _gate(store: Store, fence: str, hold: Hold | None, when: str) -> DetectionCommitGate:
    store.write_waiting(
        SEAT, {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence, "pid": os.getpid()}
    )
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {SEAT: {"grade": DETECTION_GRADE}}}, SEAT)
    gate = DetectionCommitGate(store, SEAT, policy, fence=fence)
    if hold is not None and when == "before":
        reserved = gate.dispatch_record

        def dispatch_record(record, permit):
            out = reserved(record, permit)
            hold.take(pauses=2)  # the turn is reserved and counted, not started yet
            return out

        gate.dispatch_record = dispatch_record
    return gate


def _start(store: Store, model: Model, clock: Clock, fence: str, *, polls: int, hold=None, when="-") -> str | None:
    """One wrapper start; the name of the error a start died with, else None."""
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
        usage_limit_park=True,
    )

    def drive(record):
        model.current = record
        if hold is not None and when == "during":
            hold.take(pauses=None)
            try:
                return real(record)
            finally:
                hold.free()
        out = real(record)
        if hold is not None and when == "after":
            hold.take(pauses=2)
        return out

    try:
        loop.run_loop(
            store,
            SEAT,
            drive,
            commit_gate=_gate(store, fence, hold, when),
            clock=clock.now,
            sleep=clock.sleep,
            now_iso=clock.iso,
            max_polls=polls,
            wrapper_generation=fence,
            usage_limit_park=True,
            on_escalate=lambda info: True,
        )
    except Exception as exc:  # noqa: BLE001 - the row records how a start ended
        return type(exc).__name__
    finally:
        if hold is not None:
            hold.free()
    return None


def _paid(store: Store) -> int:
    path = store.state_dir / "owed-action" / "ledger.json"
    if not path.exists():
        return 0
    rows = json.loads(path.read_text(encoding="utf-8"))["obligations"].values()
    return sum(int(r.get("paid_dispatches_total") or 0) for r in rows)


def measure(root: Path, hold_name: str, when: str, turn: str, wait: str, kind: str, provider: str, *, stop: bool):
    store = Store(root)
    store.init(["alpha", SEAT, "lead"])
    store.set_operator_facing("lead")
    inbound = store.send(sender="alpha", recipient=SEAT, kind="question", body="19 * 21?", meta={"request_id": "q-1"})
    setup = (["nothing"] if turn == "last" else []) + (["limit"] if wait == "saved-wait" else [])
    steps = [*setup, *(["answer"] if kind == "answers" else ["limit", "answer"])]
    model = Model(root, provider, steps)
    clock = Clock(T0)
    died = []
    for i, _step in enumerate(setup):  # the earlier history, with no file held
        error = _start(store, model, clock, f"setup-{i}", polls=1 if setup[i] == "nothing" else 2)
        if error:
            died.append(f"setup:{error}")
    before_turns, before_paid = model.turns, _paid(store)
    release = None
    if stop:
        code = model._cli(["release", "--from", "lead", "--to", SEAT, "--relay-human", "-m", "stop for today"])
        assert code == 0
        release = next(m for m in store.valid_messages() if m.kind == "release")
    helper, count = (store._attempts_path(SEAT), True), (store.state_dir / "owed-action" / "ledger.json", False)
    paths = {"helper": [helper], "count": [count], "both": [helper, count], "neither": []}[hold_name]
    hold = Hold(paths) if paths else None
    pauses = Pauses(clock.t, lambda: hold.paused() if hold is not None else None)
    for i in range(3):
        error = _start(store, model, pauses, f"run-{i}", polls=60, hold=hold, when=when)
        if error:
            died.append(error)
        if stop and (store.stand_down_honoured(SEAT, release.id) or store.cursor(SEAT) >= release.id):
            break
    answers = [
        m for m in store.valid_messages() if m.sender == SEAT and (m.meta or {}).get("in_reply_to") == inbound.id
    ]
    out = {
        "turns": model.turns - before_turns,
        "paid": _paid(store) - before_paid,
        "answers": len(answers),
        "failed": obligations.delivery_failed_for(store, "q-1", "alpha") is not None,
        "died": died,
    }
    if stop:
        out = {"stop": bool(store.stand_down_honoured(SEAT, release.id) or store.cursor(SEAT) >= release.id)}
    return out


def _key(row) -> str:
    return "|".join(row)


def _load_main() -> dict:
    path = Path(__file__).with_name("data_1258_held_file_table_main.json")
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


MAIN = _load_main()


@pytest.mark.parametrize("row", ROWS, ids=[_key(r) for r in ROWS])
def test_no_row_is_worse_than_main(tmp_path, row):
    result = measure(tmp_path / "a", *row, stop=False)
    result.update(measure(tmp_path / "b", *row, stop=True))
    out = os.environ.get("TABLE_OUT_1258")
    if out:  # record mode: write this row's measurement and check nothing
        Path(out, _key(row).replace("|", "__") + ".json").write_text(json.dumps(result), encoding="utf-8")
        return
    main = MAIN[_key(row)]
    assert result["answers"] <= 1  # never two answers
    assert result["answers"] >= main["answers"], (result, main)
    assert not (result["failed"] and not main["failed"]), (result, main)
    assert result["stop"] or not main["stop"], (result, main)
    assert not result["died"] or main["died"], (result, main)
    if result["answers"] == main["answers"]:
        assert result["paid"] <= main["paid"], (result, main)
