"""#1351: three rare cases about the wrapper's record files (ledger.json and epoch-anchor.json) in ack and doctor.

The maintainers' decisions: (1) a read the system refused is "busy, run it again", not "damaged"; (2) a number that
is far too big (``1e999``, ``Infinity``) counts as a damaged file, never a Python error; (3) for a really damaged file
the words name it, say that agenttalk closed nothing on purpose, and say where a good copy can come from (a backup
made with ``agenttalk backup``). No repair command.
"""

import json
import os
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper.obligations import DetectionCommitGate
from test_1165_answer_kinds import ANCHOR_FILE, LEDGER_FILE, RID, send, setup_bus


def _whole_records(tmp_path):
    """A whole ledger and anchor written by a first close by hand, then one open question to close."""
    store = setup_bus(tmp_path)
    store.send(sender="alice", recipient="carol", kind="question", body="x", meta={"request_id": "q-first"})
    assert cli.main(["--root", str(tmp_path), "ack", "--for", "carol", "--to-request", "q-first"]) == 0
    send(store, "alice", "carol", "question")
    return store


def _ack(tmp_path) -> int:
    return cli.main(["--root", str(tmp_path), "ack", "--for", "carol", "--to-request", RID])


def _doctor_gate_line(tmp_path, monkeypatch, capsys) -> str:
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    capsys.readouterr()
    cli.main(["--root", str(tmp_path), "doctor"])
    [line] = [line for line in capsys.readouterr().out.splitlines() if "wrapped_commit_gate" in line]
    return line


# ------------------------------------------------------------------ case 1: a read the system refused


def _refuse_reads_of(monkeypatch, path: Path) -> None:
    real = Path.read_text

    def read_text(self, *args, **kwargs):
        if self == path:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


@pytest.mark.parametrize("held", [LEDGER_FILE, ANCHOR_FILE], ids=["ledger", "anchor"])
def test_a_refused_read_is_busy_and_the_same_close_works_afterwards(tmp_path, monkeypatch, capsys, held):
    store = _whole_records(tmp_path)
    stored = len(store.valid_messages())
    with monkeypatch.context() as patch:
        _refuse_reads_of(patch, tmp_path / held)
        capsys.readouterr()
        assert _ack(tmp_path) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert "busy" in err and "Run the same command again" in err and "damaged" not in err, err
    assert not store.thread_closed("carol", RID) and len(store.valid_messages()) == stored
    assert _ack(tmp_path) == 0  # the file is free again: running it again does work
    assert store.thread_closed("carol", RID) and len(store.valid_messages()) == stored


@pytest.mark.skipif(os.name != "nt", reason="a byte-range lock that refuses reads is a Windows lock")
def test_a_record_file_held_by_a_real_windows_lock_is_busy(tmp_path, capsys):
    import msvcrt

    store = _whole_records(tmp_path)
    ledger = tmp_path / LEDGER_FILE
    with open(ledger, "rb") as held:  # another program holding the file for a moment
        size = os.path.getsize(ledger)
        msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, size)
        try:
            capsys.readouterr()
            assert _ack(tmp_path) == 2
        finally:
            held.seek(0)
            msvcrt.locking(held.fileno(), msvcrt.LK_UNLCK, size)
    err = " ".join(capsys.readouterr().err.split())
    assert "busy" in err and "Run the same command again" in err and "damaged" not in err, err
    assert not store.thread_closed("carol", RID)
    assert _ack(tmp_path) == 0 and store.thread_closed("carol", RID)


def test_doctor_says_a_refused_read_is_busy(tmp_path, monkeypatch, capsys):
    _whole_records(tmp_path)
    _refuse_reads_of(monkeypatch, tmp_path / LEDGER_FILE)
    line = _doctor_gate_line(tmp_path, monkeypatch, capsys)
    assert "busy" in line and "damaged" not in line and LEDGER_FILE in line, line


# ------------------------------------------------------------------ case 2: a number that is far too big


@pytest.mark.parametrize("number", ["1e999", "Infinity", "-Infinity"])
@pytest.mark.parametrize("where", [LEDGER_FILE, ANCHOR_FILE], ids=["ledger", "anchor"])
def test_a_number_far_too_big_counts_as_a_damaged_file(tmp_path, monkeypatch, capsys, where, number):
    store = _whole_records(tmp_path)
    path = tmp_path / where
    values = json.loads(path.read_text(encoding="utf-8"))
    values["revision"] = "<big>"
    damaged = json.dumps(values).replace('"<big>"', number).encode()
    path.write_bytes(damaged)
    stored = len(store.valid_messages())
    capsys.readouterr()
    assert _ack(tmp_path) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert f"the record file {where} is damaged" in err and "Traceback" not in err, err
    assert not store.thread_closed("carol", RID) and len(store.valid_messages()) == stored
    line = _doctor_gate_line(tmp_path, monkeypatch, capsys)
    assert line.lstrip().startswith("[warn]") and f"{where} is damaged" in line, line
    assert path.read_bytes() == damaged


# ------------------------------------------------------------------ case 3: the words for a really damaged file


def test_a_damaged_file_names_it_says_nothing_closed_on_purpose_and_where_a_good_copy_comes_from(
    tmp_path, monkeypatch, capsys
):
    store = _whole_records(tmp_path)
    (tmp_path / LEDGER_FILE).write_bytes(b'{"schema": "owed')
    stored = len(store.valid_messages())
    capsys.readouterr()
    assert _ack(tmp_path) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert f"the record file {LEDGER_FILE} is damaged" in err
    assert "nothing was closed, on purpose" in err
    assert "a backup made with `agenttalk backup`" in err
    assert "Run the same command again" not in err and "restore" not in err
    assert not store.thread_closed("carol", RID) and len(store.valid_messages()) == stored
    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    capsys.readouterr()
    cli.main(["--root", str(tmp_path), "doctor", "--json"])
    [gate] = [c for c in json.loads(capsys.readouterr().out)["checks"] if c["name"] == "wrapped_commit_gate"]
    assert LEDGER_FILE in gate["details"] and "on purpose" in gate["fix"], gate
    assert "a backup made with `agenttalk backup`" in gate["fix"], gate


# ------------------------------------------------------------------ review round 2: counters that no real file can hold

HUGE = 1000000000000000000000000000000


def _set_counter(path: Path, field: str, value: int) -> bytes:
    values = json.loads(path.read_text(encoding="utf-8"))
    values[field] = value
    damaged = json.dumps(values).encode()
    path.write_bytes(damaged)
    return damaged


def _closes_nothing_and_names(tmp_path, monkeypatch, capsys, store, where: str) -> None:
    stored = len(store.valid_messages())
    capsys.readouterr()
    assert _ack(tmp_path) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert f"the record file {where} is damaged" in err and "Traceback" not in err, err
    assert not store.thread_closed("carol", RID) and len(store.valid_messages()) == stored
    line = _doctor_gate_line(tmp_path, monkeypatch, capsys)
    assert line.lstrip().startswith("[warn]") and f"{where} is damaged" in line, line


@pytest.mark.parametrize("value", [-HUGE, -5, -1], ids=["huge", "small", "minus-one"])
@pytest.mark.parametrize("field", ["revision", "append_sequence"])
def test_a_negative_anchor_counter_counts_as_a_damaged_anchor(tmp_path, monkeypatch, capsys, field, value):
    store = _whole_records(tmp_path)
    anchor = tmp_path / ANCHOR_FILE
    damaged = _set_counter(anchor, field, value)
    _closes_nothing_and_names(tmp_path, monkeypatch, capsys, store, ANCHOR_FILE)
    assert anchor.read_bytes() == damaged


@pytest.mark.parametrize("extra", [HUGE, 1], ids=["huge", "one-more"])
def test_an_append_sequence_beyond_the_transitions_counts_as_a_damaged_ledger(tmp_path, monkeypatch, capsys, extra):
    store = _whole_records(tmp_path)
    ledger = tmp_path / LEDGER_FILE
    count = len(json.loads(ledger.read_text(encoding="utf-8"))["transitions"])
    damaged = _set_counter(ledger, "append_sequence", count + extra)
    _closes_nothing_and_names(tmp_path, monkeypatch, capsys, store, LEDGER_FILE)
    assert ledger.read_bytes() == damaged


# ------------------------------------------------------------------ review round 3: the wrapper as in 0.109.0
# Only ack and doctor say "busy". A wrapped turn treats a refused read as the unreadable record it was in 0.109.0:
# it does not wait for it as for a busy lock, so a refusal that lasts (wrong rights) stops with a reason instead.


class _WaitedOnARefusedRead(BaseException):
    """Raised by the test when the wrapper keeps retrying a read that stays refused."""


def _wrapped_start_with_a_lasting_refusal(tmp_path, monkeypatch, after: int) -> dict:
    """One wrapped start with a question to answer; from the ledger read after ``after`` good ones on, every read is
    refused and stays refused."""
    import test_1258_held_file_table as held
    from test_1258_held_file_table import SEAT, Model, _paid, _start
    from test_usage_park_loop import T0, Clock

    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")
    store = Store(tmp_path)
    store.init(["alpha", SEAT, "lead"])
    store.set_operator_facing("lead")
    store.send(sender="alpha", recipient=SEAT, kind="question", body="19 * 21?", meta={"request_id": "q-1"})
    model, clock = Model(tmp_path, "claude", ["nothing", "answer"]), Clock(T0)
    assert _start(store, model, clock, "setup", polls=1) is None  # a whole ledger, one turn counted
    turns, paid, stored = model.turns, _paid(store), len(store.valid_messages())
    ledger, real, reads, refused = store.state_dir / "owed-action" / "ledger.json", Path.read_text, [], []

    def read_text(self, *args, **kwargs):
        if self == ledger and len(reads) < after:
            reads.append(1)
        elif self == ledger:
            refused.append(1)
            if len(refused) > 200:
                raise _WaitedOnARefusedRead
            raise PermissionError(13, "Access is denied")
        return real(self, *args, **kwargs)

    # the exact texts a start shows: the error it stopped with and every block reason the gate wrote
    texts, run_loop, block = [], held.loop.run_loop, DetectionCommitGate._block_retry_exhaustion

    def noted_run_loop(*args, **kwargs):
        try:
            return run_loop(*args, **kwargs)
        except Exception as exc:
            texts.append(f"stopped: {type(exc).__name__}: {exc}")
            raise

    def noted_block(self, key, *, reason):
        texts.append(f"blocked: {reason}")
        return block(self, key, reason=reason)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", read_text)
        patch.setattr(held.loop, "run_loop", noted_run_loop)
        patch.setattr(DetectionCommitGate, "_block_retry_exhaustion", noted_block)
        try:
            died = _start(store, model, clock, "run", polls=5)
        except _WaitedOnARefusedRead:
            died = "kept waiting"
    return {
        "died": died,
        "turns": model.turns - turns,
        "paid": _paid(store) - paid,
        "stored": len(store.valid_messages()) - stored,
        "refused_reads": min(len(refused), 201),
        "texts": texts,
    }


# Measured with this very test on 052c772b (0.109.0's wrapper code, before #1351): for the refusal starting after that
# many good ledger reads, how the start ended (None, or the error it stopped with), the turns run, the turns counted as
# paid, the messages stored and the refused reads. No row waits.
RESULTS_0109 = {
    0: (None, 0, 0, 0, 10),
    1: (None, 0, 0, 0, 5),
    2: ("LedgerUnreadable", 0, 0, 0, 1),
    3: ("LedgerUnreadable", 0, 0, 0, 1),
    4: (None, 0, 0, 0, 7),
    5: (None, 0, 0, 0, 6),
    6: (None, 0, 0, 0, 5),
    7: (None, 0, 0, 0, 5),
    8: (None, 0, 1, 0, 5),
    9: ("LedgerUnreadable", 1, 1, 1, 4),
    10: ("LedgerUnreadable", 1, 1, 1, 3),
    11: ("LedgerUnreadable", 1, 1, 1, 2),
    12: ("LedgerUnreadable", 1, 1, 1, 1),
    13: ("LedgerUnreadable", 1, 1, 1, 1),
    14: ("LedgerUnreadable", 1, 1, 1, 1),
    15: ("LedgerUnreadable", 1, 1, 1, 2),
    16: ("LedgerUnreadable", 1, 1, 1, 1),
    17: (None, 1, 1, 1, 1),
    18: (None, 1, 1, 1, 0),
    19: (None, 1, 1, 1, 0),
    20: (None, 1, 1, 1, 0),
    21: (None, 1, 1, 1, 0),
    22: (None, 1, 1, 1, 0),
    23: (None, 1, 1, 1, 0),
    24: (None, 1, 1, 1, 0),
}
# The exact texts those starts showed on 052c772b, word for word; a start not listed showed none.
TEXTS_0109 = {
    after: ["stopped: LedgerUnreadable: obligation ledger unreadable: PermissionError"]
    for after in (2, 3, *range(9, 17))
}


@pytest.mark.parametrize("after", sorted(RESULTS_0109))
def test_a_lasting_refused_read_in_a_wrapped_turn_gives_the_0_109_result(tmp_path, monkeypatch, after):
    result = _wrapped_start_with_a_lasting_refusal(tmp_path / "store", monkeypatch, after)
    got = (result["died"], result["turns"], result["paid"], result["stored"], result["refused_reads"])
    assert got == RESULTS_0109[after], (after, result)
    assert result["texts"] == TEXTS_0109.get(after, []), (after, result)


def _gate_with_a_refused_read(tmp_path, monkeypatch, held: str):
    from test_owed_action_detection import _gate, _question, _record, _store

    store = _store(tmp_path)
    _question(store)
    gate, record = _gate(store), _record(store)
    admitted = gate.admit_or_finalize(record)
    _refuse_reads_of(monkeypatch, gate.path if held == LEDGER_FILE else gate.epoch_anchor_path)
    return gate, record, admitted


# Measured on 052c772b (0.109.0). Every place that prints the error (its class name, its words or its repr) gets this
# very error, so it prints what 0.109.0 printed.
REFUSED_0109 = {
    LEDGER_FILE: "LedgerUnreadable('obligation ledger unreadable: PermissionError')",
    ANCHOR_FILE: "LedgerUnreadable('obligation epoch anchor unreadable')",
}


@pytest.mark.parametrize("held", [LEDGER_FILE, ANCHOR_FILE], ids=["ledger", "anchor"])
def test_a_refused_read_raises_the_0_109_error_exactly(tmp_path, monkeypatch, held):
    gate, _record, _admitted = _gate_with_a_refused_read(tmp_path, monkeypatch, held)
    with pytest.raises(Exception) as caught:
        gate._load()  # noqa: SLF001 - the one read every gate step goes through
    assert repr(caught.value) == REFUSED_0109[held]
    assert type(caught.value).__name__ == "LedgerUnreadable"


def test_a_refused_read_during_a_failed_delivery_gives_the_0_109_block_text(tmp_path, monkeypatch):
    # the reviewer's place: fail_delivery_or_block names the error's class in its block reason, which is written down
    from agenttalk.wrapper.obligations import ResolverState

    gate, record, admitted = _gate_with_a_refused_read(tmp_path, monkeypatch, LEDGER_FILE)
    monkeypatch.setattr(gate, "resolve", lambda _record: gate._load())  # a replay whose read is refused
    blocked = gate.fail_delivery_or_block(
        record, admitted.key, reason="delivery failed", expected_revision=admitted.scoped_revision
    )
    text = "failed-delivery disposition unavailable: LedgerUnreadable"  # measured on 052c772b (0.109.0)
    assert (blocked.state, blocked.reason) == (ResolverState.BLOCKED, text)
    assert text in gate.proof_health_path.read_text(encoding="utf-8")
