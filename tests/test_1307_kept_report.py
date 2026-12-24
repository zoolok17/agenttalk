"""#1307: a report that did not go out is kept, and the "not delivered" notice says where it is.

The wrapper gives each try of a checked question its own report file. It tidied the file of the try in hand also when
it gave the question up, so the finished report was deleted and nothing told anyone where the earlier one was. A report
file is now removed only when the answer went out. The notice the asker reads (`agenttalk wait --to-request`) names the
files that are still there, never their text.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations
from test_1257_refused_send_checked_seat import _cli, _gate, _outcome, _replies, _run

REPORT = "the-finished-report-of-try"


def _wait(root: Path) -> tuple[int, str]:
    """What the asker reads: the only "not delivered" notice there is."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.main(["--root", str(root), "wait", "--for", "alpha", "--to-request", "q-1", "--timeout", "1"])
    return code, out.getvalue()


def _asked(root: Path) -> Store:
    root.mkdir(parents=True, exist_ok=True)
    store = Store(root)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    store.send(sender="alpha", recipient="beta", kind="question", body="Report?", meta={"request_id": "q-1"})
    return store


def _until_settled(store: Store, drive, monkeypatch) -> None:
    """Run the wrapper, and start it again when it ends: a provider outage ends it until #1260."""
    monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    for start in range(1, 5):
        with contextlib.suppress(obligations.DispatchRefused):
            _run(store, drive, _gate(store, f"wrapper-{start}"), one_shot=False, max_polls=20)
            return
    raise AssertionError("the wrapper never settled")


def _agent(store: Store, plan: list[str], monkeypatch):
    """A stand-in model: each try writes its report, then does what `plan` says (the last step repeats)."""
    drafts: list[Path] = []

    def drive(record: dict) -> loop.DriveOutcome:
        owed = record.get("owed_action")
        if owed is None:
            return loop.DriveOutcome(ok=True)
        step = plan[min(len(drafts), len(plan) - 1)]
        draft = Path(owed["draft_path"])
        drafts.append(draft)
        draft.write_text(f"{REPORT} {len(drafts)}\n", encoding="utf-8")
        argv = list(owed["argv"][3:])
        if step == "answer":
            code, text = _cli(store.root, argv)
            assert code == 0, text
            return loop.DriveOutcome(ok=True, bus_action_attempted=True)
        if step == "cut":  # the send fails with nothing saved and the turn is cut off
            args = ["send", "--from", "beta", "--to", "lead", "--file", str(store.root / "no-such-file")]
            return _outcome(args, *_cli(store.root, args))
        if step == "ends":
            return loop.DriveOutcome(ok=True)
        if step == "outage":
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, summary="provider outage")
        assert step in ("half", "half-once")  # the store notes the send, then fails; "half": every later attempt too
        record_intent = Store._record_operation_intent_locked

        def save_then_fail(*args, **kwargs):
            record_intent(*args, **kwargs)
            raise OSError("disk write failed")

        with monkeypatch.context() as patched:
            patched.setattr(Store, "_record_operation_intent_locked", save_then_fail)
            code, text = _cli(store.root, argv)
        if step == "half":
            monkeypatch.setattr(obligations.DetectionCommitGate, "retry_captured_operation", lambda *a, **k: False)
        return _outcome(argv, code, text)

    return drive, drafts


# case: the tries, the tries whose file stays, the tries the notice names, answered
TABLE = {
    "cut off twice": (["cut"], [1, 2], [1, 2], False),
    "ends twice without sending": (["ends"], [1, 2], [1, 2], False),
    "outage twice": (["outage"], [1, 2], [1, 2], False),
    "half-saved send keeps failing": (["half"], [1], [1], False),
    "half-saved send, the re-send works": (["half-once"], [], [], True),
    "normal answer": (["answer"], [], [], True),
    "send works at the second try": (["cut", "answer"], [1], [], True),
}


@pytest.mark.parametrize("case", TABLE)
def test_the_report_stays_and_is_named_only_when_it_did_not_go_out(tmp_path, monkeypatch, case):
    plan, kept, named, answered = TABLE[case]
    store = _asked(tmp_path)
    drive, drafts = _agent(store, plan, monkeypatch)

    _until_settled(store, drive, monkeypatch)

    assert [n for n, path in enumerate(drafts, 1) if path.is_file()] == kept
    assert len(_replies(store, store.valid_messages()[0].id)) == int(answered)
    assert [m for m in store.valid_messages() if m.sender == "beta" and not answered] == []  # no new message
    if answered:
        assert _gate(store, "reader").delivery_status("q-1", "alpha") is None
        return
    code, notice = _wait(tmp_path)
    assert code == 4 and notice.count("AGENTTALK :: DELIVERY FAILED") == 1
    assert [n for n, path in enumerate(drafts, 1) if f"Kept report: {path}\n" in notice] == named
    assert REPORT not in notice


def _given_up(store: Store, monkeypatch, plan=("cut",)):
    drive, drafts = _agent(store, list(plan), monkeypatch)
    _until_settled(store, drive, monkeypatch)
    return drafts


@pytest.mark.parametrize("damage", ["gone", "empty"])
def test_a_report_that_is_no_longer_there_is_not_named(tmp_path, monkeypatch, damage):
    store = _asked(tmp_path)
    first, second = _given_up(store, monkeypatch)
    first.unlink() if damage == "gone" else first.write_bytes(b"")

    notice = _wait(tmp_path)[1]

    assert str(first) not in notice and f"Kept report: {second}\n" in notice


def test_a_path_with_spaces_and_signs_reads_the_same_after_a_restart(tmp_path, monkeypatch):
    root = tmp_path / "a team's store & (old) né"
    store = _asked(root)
    first, second = _given_up(store, monkeypatch)

    before = _wait(root)[1]
    _run(store, lambda record: loop.DriveOutcome(ok=True), _gate(store, "wrapper-2"), one_shot=False)

    assert _wait(root)[1] == before
    assert f"Kept report: {first}\n" in before and f"Kept report: {second}\n" in before


def test_another_questions_report_is_never_named(tmp_path, monkeypatch):
    store = _asked(tmp_path)
    store.send(sender="alpha", recipient="beta", kind="question", body="Another?", meta={"request_id": "q-2"})
    drafts = _given_up(store, monkeypatch)

    notice = _wait(tmp_path)[1]

    assert len(drafts) == 4
    assert all(str(path) in notice for path in drafts[:2])
    assert not any(str(path) in notice for path in drafts[2:])


def test_the_file_stays_when_the_ledger_cannot_be_read(tmp_path, monkeypatch):
    store = _asked(tmp_path)
    gate = _gate(store)
    drafts: list[obligations.DispatchPermit] = []
    record = loop.recv_api.next_record(store, "beta")
    permit = gate.reserve_dispatch(gate.admit_or_finalize(record), purpose="initial")
    drafts.append(permit)
    permit.draft_path.write_text(REPORT, encoding="utf-8")
    gate.path.write_text("{broken", encoding="utf-8")

    gate.cleanup_permit(permit)

    assert permit.draft_path.read_text(encoding="utf-8") == REPORT
