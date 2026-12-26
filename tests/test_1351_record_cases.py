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
