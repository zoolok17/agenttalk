"""Turn proof: only a non-refused turn can prove draft bytes changed in that turn."""

import contextlib
import dataclasses
import hashlib
import importlib
import json
import os
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

import pytest

from agenttalk import cli, reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import loop, unsent_drafts
from test_1076_setaside import refusal_outcome
from test_usage_park_loop import Clock

AGENT = "beta"
REFUSED = "private refused partial answer"
GOOD = "DONE"


def _proof_module():
    try:
        return importlib.import_module("agenttalk.wrapper.draft_proof")
    except ModuleNotFoundError as exc:
        if exc.name == "agenttalk.wrapper.draft_proof":
            return None
        raise


def _active_gate(store, generation):
    from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot
    store.write_waiting(AGENT, {"mode": "wrapper-loop", "wrapper_generation": generation,
                                "wait_token": generation, "pid": os.getpid()})
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {AGENT: {"grade": DETECTION_GRADE}}}, AGENT)
    return DetectionCommitGate(store, AGENT, policy, fence=generation)

class Journey:
    def __init__(self, root):
        self.root, self.store, self.clock = root, Store(root), Clock(1788900000)
        self.store.init(["lead", AGENT])
        self.store.set_role("lead", "lead")
        self.task = self.send("task", "tk-task")
        self.live = reply_transport.reply_draft_path(self.store, AGENT, self.task.id)
        self.run(lambda record: True)

    def send(self, kind, rid):
        return self.store.send(sender="lead", recipient=AGENT, kind=kind, body="work", meta={"request_id": rid})

    def run(self, drive, *, scoped=None, polls=30, generation="w1", gate=None):
        return loop.run_loop(self.store, AGENT, drive, clock=self.clock.now, now_iso=self.clock.iso,
                             sleep=lambda d: self.clock.sleep(d * 400), max_polls=polls, max_turns=1,
                             only_request_id=scoped, wrapper_generation=generation, usage_limit_park=False,
                             commit_gate=gate)

    def write(self, value):
        self.live.parent.mkdir(parents=True, exist_ok=True)
        self.live.write_text(value, encoding="utf-8")

    def status(self, value, outcome=True, *, rid="tk-task", polls=1):
        msg = self.send("message", rid)
        def drive(record):
            assert record["id"] == msg.id
            if value is not None:
                self.write(value)
            return outcome
        self.run(drive, polls=polls)
        return msg

    def skip(self, msg):
        assert cli.main(["--root", str(self.root), "ack", "--for", AGENT, "--id", msg.id]) == 0

    def next(self):
        nxt = self.send("task", "tk-next")
        seen = []
        self.run(lambda record: seen.append(record) or True)
        assert seen and seen[-1]["id"] == nxt.id
        return seen[-1]

    def lead(self, record, text):
        assert (record.get("unsent_task_draft") or {}).get("task_id") != self.task.id, "unproven draft offered"
        assert unsent_drafts.eligible_task(self.store, AGENT, self.live) is None
        unsent_drafts.ReminderScan(self.store, AGENT).scan(current_id=None, wall=self.clock.now(), monotonic=0)
        notices = [m for m in self.store.messages_for("lead") if m.subject == "stray reply draft notice"
                   and m.meta.get("srd_message_id") == self.task.id]
        assert len(notices) == 1, "lead did not receive exactly one stray notice"
        assert str(self.live) in notices[0].meta.values()
        assert text not in notices[0].body

    def offered(self, record, text):
        offer = record.get("unsent_task_draft") or {}
        assert offer.get("task_id") == self.task.id, "good turn's draft not offered"
        assert offer.get("sha256") == hashlib.sha256(text.encode()).hexdigest()

    @property
    def proof(self):
        return self.store.state_dir / "draft-proofs" / (AGENT + ".json")


def test_m1_refused_status_then_unrelated_good_does_not_bless(tmp_path):
    j = Journey(tmp_path)
    status = j.status(REFUSED, refusal_outcome())
    j.skip(status)
    j.status(None, rid="tk-unrelated")
    j.lead(j.next(), REFUSED)


def test_m2_good_status_draft_is_offered(tmp_path):
    j = Journey(tmp_path)
    j.status(GOOD)
    j.offered(j.next(), GOOD)


@pytest.mark.parametrize("successful", [False, True], ids=["refused", "successful"])
def test_cadence_draft_proof(tmp_path, monkeypatch, successful):
    from agenttalk import lead_loop_cadence as cad, store as store_mod
    from agenttalk.wrapper import draft_proof, run

    j = Journey(tmp_path)
    j.store.set_managed_lead_loop(AGENT)
    monkeypatch.setattr(store_mod, "_process_liveness", lambda pid: store_mod.PROC_ALIVE)
    monkeypatch.setattr(cad, "cadence_due", lambda *a, **k: True)
    monkeypatch.setattr(cad, "build_cadence_snapshot", lambda *a, **k: {})
    monkeypatch.setattr(cad, "cadence_actionable", lambda *a, **k: [{"type": "test"}])
    monkeypatch.setattr(cad, "snapshot_for_prompt", lambda snap: snap)

    def cadence_drive(*args):
        j.write(GOOD if successful else REFUSED)
        return successful

    monkeypatch.setattr(run, "make_cadence_drive", lambda *a, **k: cadence_drive)

    def capture(store, agent, drive, **kw):
        kw["guard_cadence"](None, None)
        hook = kw["cadence"]
        if successful:
            assert hook().ok
        else:
            # A successful ordinary turn overlaps the refused cadence turn.
            draft_proof.proving(store, agent, lambda _: hook() and True)({})
        return 0

    monkeypatch.setattr(loop, "run_loop", capture)
    cli._wrap_loop_mode(j.store, AGENT, cli="codex", base_argv=["python", "-c", "pass"],
                        sender=AGENT, min_interval=5.0, render=False, lead_loop=True)
    monkeypatch.undo()
    if successful:
        j.offered(j.next(), GOOD)
    else:
        j.lead(j.next(), REFUSED)


@pytest.mark.parametrize("clears", ["cadence", "ordinary"], ids=lambda turn: turn + "-clears")
@pytest.mark.parametrize("fails", ["cadence", "ordinary"], ids=lambda turn: turn + "-fails")
def test_cadence_proof_warning_shared_with_ordinary_turn(tmp_path, monkeypatch, fails, clears):
    """#1126: through the real command and its real health writer, the saved health file keeps the warning while
    the wrapper is paused or idle, whichever kind of turn failed, until either kind of turn proves a draft."""
    from agenttalk import lead_loop_cadence as cad, store as store_mod
    from agenttalk.wrapper import draft_proof, run

    j = Journey(tmp_path)
    j.store.set_managed_lead_loop(AGENT)
    monkeypatch.setattr(store_mod, "_process_liveness", lambda pid: store_mod.PROC_ALIVE)
    monkeypatch.setattr(cad, "cadence_due", lambda *a, **k: True)
    monkeypatch.setattr(cad, "build_cadence_snapshot", lambda *a, **k: {})
    monkeypatch.setattr(cad, "cadence_actionable", lambda *a, **k: [{"type": "test"}])
    monkeypatch.setattr(cad, "snapshot_for_prompt", lambda snap: snap)
    answers = []

    def write_new_answer(*_args):  # only changed bytes are proven, so every turn writes different ones
        answers.append(f"answer {len(answers)}")
        j.write(answers[-1])
        return True

    monkeypatch.setattr(run, "make_cadence_drive", lambda *a, **k: write_new_answer)
    real_loop = loop.run_loop
    monkeypatch.setattr(loop, "run_loop", lambda store, agent, _drive, **kw: real_loop(
        store, agent, write_new_answer, **kw))

    def saved():
        health = json.loads(j.store.health_path(AGENT).read_text(encoding="utf-8"))
        return health["reason_code"], health["warnings"].count("draft_proof_marker_unavailable")

    def exercise(store, agent, drive, **kwargs):
        turns = {"cadence": lambda: kwargs["cadence"]().ok, "ordinary": lambda: drive({})}

        def saved_while_waiting():
            # Each step changes the state, so each is written at once; the reason shows the record is that step's own.
            seen = []
            for reason in ("usage_limit_parked", "config_blocked"):
                kwargs["on_health_parked"]({}, reason)
                seen.append(saved())
            kwargs["on_health_idle"]()
            return [*seen, saved()]

        with monkeypatch.context() as m:
            m.setattr(draft_proof, "_atomic_write_text", _marker_write_fails(draft_proof))
            assert turns[fails]()
        assert saved()[1] == 1
        assert saved_while_waiting() == [("usage_limit_parked", 1), ("config_blocked", 1), ("idle_waiting", 1)]
        assert turns[clears]()
        assert saved_while_waiting() == [("usage_limit_parked", 0), ("config_blocked", 0), ("idle_waiting", 0)]
        return 0

    monkeypatch.setattr(loop, "_run_continuous", exercise)
    cli._wrap_loop_mode(j.store, AGENT, cli="codex", base_argv=["python", "-c", "pass"],
                        sender=AGENT, min_interval=5.0, render=False, lead_loop=True)
    assert len(answers) == 2


@pytest.mark.parametrize("failure", ["crash", "raise"])
def test_m3_crash_or_raise_after_write_goes_to_lead(tmp_path, failure):
    j = Journey(tmp_path)
    status = j.send("message", "tk-task")
    proof = _proof_module()
    def drive(_record):
        j.write(REFUSED)
        if failure == "raise":
            raise RuntimeError("turn failed")
        if proof is None:
            raise SystemExit("simulated crash after write")
        return True
    with contextlib.ExitStack() as stack:
        if failure == "crash" and proof is not None:
            stack.enter_context(mock.patch.object(proof, "record", side_effect=SystemExit("crash")))
        with pytest.raises(SystemExit if failure == "crash" else RuntimeError):
            j.run(drive, polls=1)
    j.skip(status)
    j.lead(j.next(), REFUSED)


@contextlib.contextmanager
def proof_fault(j, point):
    proof = _proof_module()
    if point == "directory":
        j.proof.unlink(missing_ok=True)
        j.proof.mkdir(parents=True)
    elif point == "damaged":
        j.proof.parent.mkdir(parents=True, exist_ok=True)
        j.proof.write_bytes(b"{broken")
    with contextlib.ExitStack() as stack:
        if proof is not None and point == "write":
            original_write = proof._atomic_write_text

            def fail_proof_write(path, *args, **kwargs):  # only the proof: a failed turn marker never drives at all
                if Path(path) == j.proof:
                    raise OSError("proof write failed")
                return original_write(path, *args, **kwargs)

            stack.enter_context(mock.patch.object(proof, "_atomic_write_text", fail_proof_write))
        if proof is not None and point in {"start", "end"}:
            original = proof.snapshot
            calls = []
            def snapshot(*args, **kwargs):
                calls.append(1)
                if len(calls) != (1 if point == "start" else 2):
                    return original(*args, **kwargs)
                with pytest.MonkeyPatch.context() as m:  # the draft folder cannot be listed, however it is listed
                    _scans_fail(m, j.live.parent)
                    return original(*args, **kwargs)
            stack.enter_context(mock.patch.object(proof, "snapshot", snapshot))
        yield


@pytest.mark.parametrize("point", ["directory", "write", "start", "end"])
def test_m4_failed_proof_or_snapshot_goes_to_lead(tmp_path, point):
    j = Journey(tmp_path)
    with proof_fault(j, point):
        j.status(REFUSED)
    if point == "damaged":
        assert j.proof.read_bytes() == b"{broken"
    j.lead(j.next(), REFUSED)


@pytest.mark.parametrize("writer", ["status", "unrelated"])
def test_cross_refusal_of_another_message_goes_to_lead(tmp_path, writer):
    j = Journey(tmp_path)
    msg = j.status(REFUSED, refusal_outcome(), rid="tk-task" if writer == "status" else "tk-other")
    j.skip(msg)
    j.lead(j.next(), REFUSED)






@pytest.mark.parametrize("damage", ["oversize", "link"])
def test_damaged_proof_never_rewritten_or_offered(tmp_path, damage):
    j = Journey(tmp_path)
    raw = {"json": b"{broken", "schema": b'{"schema_version":2,"agent":"beta","proofs":{}}',
           "agent": b'{"schema_version":1,"agent":"other","proofs":{}}',
           "key": b'{"schema_version":1,"agent":"beta","proofs":{"invalid":"' + b"a" * 64 + b'"}}',
           "digest": json.dumps({"schema_version": 1, "agent": AGENT,
                                 "proofs": {j.task.id + ".md": "oops"}}).encode(),
           "oversize": b"x" * (1024 * 1024 + 1),
           "link": b'{"schema_version":1,"agent":"beta","proofs":{}}'}[damage]
    j.proof.parent.mkdir(parents=True, exist_ok=True)
    j.proof.write_bytes(raw)
    original_lstat = Path.lstat
    def lstat(path, *args, **kwargs):
        if damage == "link" and path == j.proof:
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return original_lstat(path, *args, **kwargs)
    with mock.patch.object(Path, "lstat", lstat):
        j.status(REFUSED)
    assert j.proof.read_bytes() == raw, "damaged proof was overwritten"
    j.lead(j.next(), REFUSED)


def test_unreadable_at_start_is_not_proven(tmp_path):
    j = Journey(tmp_path)
    j.status("earlier")
    proof = _proof_module()
    old_hash = reply_transport._draft_hash
    def unreadable(path):
        return None if path == j.live else old_hash(path)
    with contextlib.ExitStack() as stack:
        if proof is not None:
            original = proof.snapshot
            calls = []
            def snapshot(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    with mock.patch.object(reply_transport, "_draft_hash", unreadable):
                        return original(*args, **kwargs)
                return original(*args, **kwargs)
            stack.enter_context(mock.patch.object(proof, "snapshot", snapshot))
        j.status(REFUSED)
    j.lead(j.next(), REFUSED)


def test_same_bytes_after_refusal_are_not_proven(tmp_path):
    j = Journey(tmp_path)
    msg = j.status(GOOD, refusal_outcome())
    j.skip(msg)
    j.status(GOOD, rid="tk-other")
    j.lead(j.next(), GOOD)


def test_refused_change_of_proven_draft_goes_to_lead(tmp_path):
    j = Journey(tmp_path)
    j.status(GOOD)
    msg = j.status(REFUSED, refusal_outcome(), rid="tk-other")
    j.skip(msg)
    j.lead(j.next(), REFUSED)


@pytest.mark.parametrize("case", ["nonrefusal", "restart", "other_refusal"])
def test_never_refused_controls(tmp_path, case):
    if case == "nonrefusal":
        from test_1076_setaside import Scenario
        s = Scenario(tmp_path)
        def fail_own_turn(_record):
            s.live.write_text(GOOD, encoding="utf-8")
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, summary="failure")
        s.run(fail_own_turn)
        s.skip()
        offered = s.next("tk-next").get("unsent_task_draft") or {}
        assert offered.get("task_id") == s.task.id
        assert offered.get("sha256") == hashlib.sha256(GOOD.encode()).hexdigest()
        return
    j = Journey(tmp_path)
    j.status(GOOD)
    if case == "other_refusal":
        msg = j.send("message", "tk-other")
        other = reply_transport.reply_draft_path(j.store, AGENT, msg.id)
        def refuse_other(_record):
            other.write_text("different refused draft", encoding="utf-8")
            return refusal_outcome()
        j.run(refuse_other, polls=1)
        j.skip(msg)
    j.offered(j.next(), GOOD)


@pytest.mark.parametrize("path", ["continuous", "continuous-gate", "scoped", "scoped-gate"])
def test_every_drive_is_wrapped_by_snapshot_proof(tmp_path, path):
    proof = _proof_module()
    assert proof is not None, "turn snapshot proof is not installed"
    j = Journey(tmp_path)
    rid = "tk-gate" if "gate" in path else "tk-task"
    status = j.send("question" if "gate" in path else "message", rid)
    seen = []
    def refused(record):
        seen.append(record["id"])
        if "gate" in path:
            assert "owed_action" in record, "gate did not admit the question"
        j.write(REFUSED)
        return refusal_outcome()
    def good(record):
        seen.append(record["id"])
        j.write(GOOD)
        return True
    def run_one(drive, generation, rid=rid):
        gate = _active_gate(j.store, generation) if "gate" in path else None
        return j.run(drive, scoped=rid if "scoped" in path else None,
                     polls=30 if generation == "w2" else 1, generation=generation, gate=gate)
    with mock.patch.object(proof, "snapshot", wraps=proof.snapshot) as snap, \
         mock.patch.object(proof, "record", wraps=proof.record) as record:
        run_one(refused, "w1")
        assert record.call_count == 0, "refusal was recorded as proof"
        j.clock.sleep(61)
        second = status
        if "gate" in path:
            # Isolate the good gate drive from the refused turn's retry state.
            j = Journey(tmp_path / "good")
            second = j.send("question", "tk-gate2")
        run_one(good, "w2", rid="tk-gate2" if "gate" in path else rid)
        assert seen[:2] == [status.id, second.id], "refusal and retry did not both run"
        assert snap.call_count >= 3, "not every drive was snapshotted"
        assert record.call_count == 1, "only the good retry should record proof"


def test_unproven_interrupted_leftover_is_kept_without_resume_hint(tmp_path):
    from test_1076_setaside import Scenario
    s = Scenario(tmp_path)
    s.live.parent.mkdir(parents=True, exist_ok=True)
    s.live.write_text(REFUSED, encoding="utf-8")
    record = {"id": s.task.id, "kind": "task", "from": "lead", "meta": {"request_id": "tk-m"},
              "interrupted_redelivery": {"kind": "turn_watchdog"}}
    result = loop._with_reply_draft(s.store, AGENT, record)
    preserved = s.live.with_suffix(".interrupted.md")
    assert preserved.read_text(encoding="utf-8") == REFUSED
    assert "interrupted_redelivery" not in result, "unproven interruption was named for resume"
    assert str(preserved) not in str(result) and REFUSED not in str(result)
    with mock.patch.object(s.store, "attempt_record", return_value={"last_interrupted": True}):
        rejoin = cli._interruption_rejoin_for(s.store, AGENT, 3)(result)
    assert rejoin and str(preserved) not in rejoin and REFUSED not in rejoin
    assert not s.live.exists()


@pytest.mark.parametrize("path", ["continuous", "scoped"])
def test_cross_refusal_of_task_turn_goes_to_lead(tmp_path, path):
    from test_1076_setaside import Scenario
    s = Scenario(tmp_path)
    s.refuse(scoped=path == "scoped")
    s.skip()
    record = s.next("tk-n")
    assert (record.get("unsent_task_draft") or {}).get("task_id") != s.task.id
    assert unsent_drafts.eligible_task(s.store, AGENT, s.live) is None


@pytest.mark.parametrize("variant", ["status-continuous-gate", "status-scoped", "status-scoped-gate",
                                    "unrelated-continuous-gate", "unrelated-scoped", "unrelated-scoped-gate"])
def test_cross_refusal_other_writer_paths_go_to_lead(tmp_path, variant):
    j = Journey(tmp_path)
    writer, path = variant.split("-", 1)
    rid = "tk-task" if writer == "status" else "tk-other"
    msg = j.send("message", rid)
    seen = []
    def drive(record):
        seen.append(record["id"])
        j.write(REFUSED)
        return refusal_outcome()
    gate = _active_gate(j.store, "w1") if "gate" in path else None
    j.run(drive, scoped=rid if "scoped" in path else None, polls=1, gate=gate)
    assert seen == [msg.id], "the intended refusal turn did not run"
    j.skip(msg)
    j.lead(j.next(), REFUSED)


@pytest.mark.parametrize("path", ["continuous-gate", "scoped-gate"])
def test_cross_refusal_task_turn_gate_goes_to_lead(tmp_path, path):
    from test_1076_setaside import Scenario
    s = Scenario(tmp_path)
    seen = []
    def drive(record):
        seen.append(record["id"])
        s.live.write_text(REFUSED, encoding="utf-8")
        return refusal_outcome()
    gate = _active_gate(s.store, "w1")
    loop.run_loop(s.store, AGENT, drive, clock=s.clock.now, now_iso=s.clock.iso,
                  sleep=lambda d: s.clock.sleep(d * 400), max_polls=1, max_turns=1,
                  only_request_id="tk-m" if "scoped" in path else None,
                  wrapper_generation="w1", usage_limit_park=False, commit_gate=gate)
    assert seen == [s.task.id], "the intended refusal turn did not run"
    s.skip()
    record = s.next("tk-n")
    assert (record.get("unsent_task_draft") or {}).get("task_id") != s.task.id
    assert unsent_drafts.eligible_task(s.store, AGENT, s.live) is None


def test_seat_written_interrupted_file_is_not_named_for_rejoin(tmp_path):
    from test_1076_setaside import Scenario
    s = Scenario(tmp_path)
    s.refuse()
    preserved = s.live.with_suffix(".interrupted.md")
    preserved.write_text(REFUSED, encoding="utf-8")
    record = {"id": s.task.id, "kind": "task", "from": "lead", "meta": {"request_id": "tk-m"},
              "interrupted_redelivery": {"kind": "turn_watchdog"}}
    rejoin = cli._interruption_rejoin_for(s.store, AGENT, 3)(record) or ""
    assert str(preserved) not in rejoin, "unproven interruption was named for resume"


def test_interrupted_refusal_signal_cannot_prove_draft(tmp_path):
    j = Journey(tmp_path)
    interrupted = dataclasses.replace(refusal_outcome(), interrupted=True, interruption_kind="turn_watchdog")
    msg = j.status(REFUSED, interrupted)
    j.skip(msg)
    j.lead(j.next(), REFUSED)


@pytest.mark.parametrize("scoped", [False, True])
def test_cross_refusal_admitted_question_goes_to_lead(tmp_path, scoped):
    j = Journey(tmp_path)
    msg = j.send("question", "tk-question")
    seen = []
    def drive(record):
        seen.append(record["id"])
        assert "owed_action" in record, "gate did not admit the question"
        j.write(REFUSED)
        return refusal_outcome()
    gate = _active_gate(j.store, "w1")
    j.run(drive, scoped="tk-question" if scoped else None, polls=1, gate=gate)
    assert seen == [msg.id], "the admitted question did not run"
    j.skip(msg)
    j.lead(j.next(), REFUSED)


class _TaggedJourney(Journey):
    def send(self, kind, rid):
        if kind == "task" and rid == "tk-task":
            return self.store.send(sender="lead", recipient=AGENT, kind=kind, body="work",
                                   meta={"request_id": rid, "work_item": "item", "stage": "build"})
        return super().send(kind, rid)

def _close_task_for_notice_test(j, closure):
    if closure == "closed":
        j.store.close_thread(AGENT, "tk-task")
    elif closure == "rescinded":
        msg = j.store.send(sender="lead", recipient=AGENT, kind="rescind", body="stop",
                           meta={"request_id": "tk-task"})
        j.skip(msg)
    elif closure == "superseded":
        msg = j.store.send(sender="lead", recipient=AGENT, kind="task", body="replacement",
                           meta={"request_id": "tk-replacement", "supersedes": "tk-task",
                                 "work_item": "item", "stage": "build"})
        j.skip(msg)
    else:
        j.store.send(sender=AGENT, recipient="lead", kind="task-response", body="completed",
                     meta={"in_reply_to": j.task.id, "status": "done"})


def _unrelated_clean_turn(j, rid):
    msg = j.send("message", rid)
    seen = []
    j.run(lambda record: seen.append(record) or True)
    assert seen and seen[-1]["id"] == msg.id
    assert (seen[-1].get("unsent_task_draft") or {}).get("task_id") != j.task.id


def _task_stray_notices(j):
    return [m for m in j.store.messages_for("lead") if m.subject == "stray reply draft notice"
            and m.meta.get("srd_message_id") == j.task.id]


@pytest.mark.parametrize("closure", ["terminal answer"])
def test_unproven_draft_of_closed_thread_is_reported_once(tmp_path, closure):
    j = _TaggedJourney(tmp_path) if closure == "superseded" else Journey(tmp_path)
    if closure == "terminal answer":
        _close_task_for_notice_test(j, closure)
    status = j.status(REFUSED, refusal_outcome())
    j.skip(status)
    if closure != "terminal answer":
        _close_task_for_notice_test(j, closure)
    _unrelated_clean_turn(j, "tk-unrelated-1")
    assert j.live.read_text(encoding="utf-8") == REFUSED, "refused bytes were not kept"
    assert reply_transport.superseded_sidecar_path(j.live).exists()
    first = _task_stray_notices(j)
    assert not first
    _unrelated_clean_turn(j, "tk-unrelated-2")
    assert j.live.read_text(encoding="utf-8") == REFUSED
    assert reply_transport.superseded_sidecar_path(j.live).exists()
    assert not _task_stray_notices(j)


def test_proven_draft_of_closed_thread_stays_silent(tmp_path):
    j = Journey(tmp_path)
    j.status(GOOD)
    _close_task_for_notice_test(j, "closed")
    _unrelated_clean_turn(j, "tk-unrelated-1")
    _unrelated_clean_turn(j, "tk-unrelated-2")
    assert j.live.read_text(encoding="utf-8") == GOOD
    assert not _task_stray_notices(j), "proven draft of a closed thread was reported"


def test_overlap_of_two_loops_for_one_seat_is_not_proven(tmp_path):
    """Plan P-OVL (build step 0 found that two wrapper loops can drive one seat): loop B's refused turn writes T's
    draft while loop A's good turn runs; A must not prove those bytes."""
    proof = _proof_module()
    assert proof is not None, "turn snapshot proof is not installed"
    j = Journey(tmp_path)
    j.send("message", "tk-other")

    def loop_b_refused(_record):
        j.write(REFUSED)
        return refusal_outcome()

    def loop_a_good(_record):
        proof.proving(j.store, AGENT, loop_b_refused)({"id": "loop-b-turn"})
        return True

    j.run(loop_a_good, polls=1)
    j.lead(j.next(), REFUSED)


# --- fix round (review of edeb29c3): the whole end of a turn, through the proof write, is covered -------------------


def _refused_turn(j, proof, name):
    """Loop B's whole refused turn: it writes T's draft and ends refused."""
    def drive(_record):
        j.write(REFUSED)
        return refusal_outcome()
    return proof.proving(j.store, AGENT, drive)({"id": name})


def _during_second_snapshot(proof, monkeypatch, action):
    """Run ``action`` inside the good turn's final snapshot, before it reads the drafts (the reviewer's window)."""
    original, calls = proof.snapshot, []

    def snapshot(store, agent):
        calls.append(agent)
        if len(calls) == 2:
            action()
        return original(store, agent)

    monkeypatch.setattr(proof, "snapshot", snapshot)


def test_a_turn_that_starts_and_ends_after_the_alone_check_is_not_proven(tmp_path, monkeypatch):
    """The reviewer's interleaving: loop B starts after loop A last looked for other turns, writes refused bytes and
    ends before A's final snapshot; A must not prove what B wrote."""
    proof = _proof_module()
    j = Journey(tmp_path)
    _during_second_snapshot(proof, monkeypatch, lambda: _refused_turn(j, proof, "loop-b"))
    proof.proving(j.store, AGENT, lambda _record: True)({"id": "loop-a"})
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None
    monkeypatch.undo()
    j.lead(j.next(), REFUSED)


def test_a_turn_still_running_through_the_proof_write_is_not_proven(tmp_path, monkeypatch):
    """Loop B starts in the same window but is still running while A would write its proof."""
    proof = _proof_module()
    j = Journey(tmp_path)
    written, release = threading.Event(), threading.Event()

    def loop_b():
        def drive(_record):
            j.write(REFUSED)
            written.set()
            assert release.wait(30)
            return refusal_outcome()
        proof.proving(j.store, AGENT, drive)({"id": "loop-b"})

    b = threading.Thread(target=loop_b)
    _during_second_snapshot(proof, monkeypatch, lambda: (b.start(), written.wait(30)))
    try:
        proof.proving(j.store, AGENT, lambda _record: True)({"id": "loop-a"})
    finally:
        release.set()
        b.join(30)
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None
    monkeypatch.undo()
    j.lead(j.next(), REFUSED)


def test_a_turn_that_starts_during_the_proof_write_is_not_proven(tmp_path, monkeypatch):
    """Loop B starts while A writes its proof (A holds the proof lock) and writes refused bytes over A's good draft:
    A's proof names only the bytes A's turn wrote, so B's bytes are not offered."""
    proof = _proof_module()
    j = Journey(tmp_path)
    original = proof._atomic_write_text

    def write(path, text, *args, **kwargs):
        if Path(path) == j.proof:
            _refused_turn(j, proof, "loop-b")
        return original(path, text, *args, **kwargs)

    monkeypatch.setattr(proof, "_atomic_write_text", write)
    proof.proving(j.store, AGENT, lambda _record: j.write(GOOD) or True)({"id": "loop-a"})
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None
    monkeypatch.undo()
    j.lead(j.next(), REFUSED)


KILLED_TURN = """
import sys, time
from agenttalk.store import Store
from agenttalk.wrapper import draft_proof
draft_proof.proving(Store(sys.argv[1]), sys.argv[2], lambda _record: time.sleep(120))({"id": "killed"})
"""


def _turns(j):
    return j.proof.with_suffix(".turns")


def test_a_killed_turns_marker_and_flag_are_removed_by_the_next_turn(tmp_path):
    """A killed process cannot run its own cleanup: the next turn removes the marker of a provably dead owner and the
    flag another turn put on it, and then proves its own draft."""
    j = Journey(tmp_path)
    env = {**os.environ, "PYTHONPATH": str(Path(reply_transport.__file__).parents[1])}
    child = subprocess.Popen([sys.executable, "-c", KILLED_TURN, str(tmp_path), AGENT], env=env)
    try:
        deadline = time.monotonic() + 60
        while not list(_turns(j).glob("*.json")) and time.monotonic() < deadline:
            time.sleep(0.05)
        (marker,) = _turns(j).glob("*.json")
        marker.with_suffix(".overlapped").touch()  # as a turn that started beside it would have
    finally:
        child.kill()
        child.wait(30)
    assert marker.exists(), "the killed turn removed its own marker"

    j.status(GOOD)
    assert sorted(p.name for p in _turns(j).iterdir()) == []
    j.offered(j.next(), GOOD)


def test_a_late_touched_flag_is_removed_and_a_live_turns_evidence_is_kept(tmp_path):
    """A flag touched after its owner removed its marker belongs to no turn and goes; a live turn's marker and its
    flag stay, and that live turn keeps the next turn from proving anything."""
    proof = _proof_module()
    j = Journey(tmp_path)
    turns = _turns(j)
    turns.mkdir(parents=True, exist_ok=True)
    (turns / "0123456789abcdef.overlapped").touch()  # its owner already ended
    live = turns / "fedcba9876543210.json"
    live.write_text(json.dumps({"pid": os.getpid(), "start": proof._process_start_token(os.getpid())}))
    live.with_suffix(".overlapped").touch()

    j.status(GOOD)
    assert sorted(p.name for p in turns.iterdir()) == [live.name, live.with_suffix(".overlapped").name]
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None


# --- Marker failure still drives, but cannot prove any overlapping local turn --------------------------------------


def _marker_write_fails(proof):
    """A write of the turn marker fails (a transient storage error); every other write works."""
    original = proof._atomic_write_text

    def write(path, text, *args, **kwargs):
        if Path(path).parent.name.endswith(".turns"):
            raise OSError("injected transient marker failure")
        return original(path, text, *args, **kwargs)

    return write


def _flag_fails(original=Path.touch):
    """Flagging another turn as overlapped fails; every other touch works."""

    def touch(self, *args, **kwargs):
        if self.suffix == ".overlapped":
            raise OSError("injected flag failure")
        return original(self, *args, **kwargs)

    return touch


def _scan_fails(folder, original):
    """Listing ``folder`` fails (a transient storage error); every other listing works."""

    def scan(path=".", *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and Path(path) == folder:
            raise OSError("injected scan failure")
        return original(path, *args, **kwargs)

    return scan


def _scans_fail(m, folder):
    """Both ways of listing a folder fail for ``folder``: ``Path.glob`` uses ``os.scandir`` on Python 3.14."""
    for name in ("listdir", "scandir"):
        m.setattr(os, name, _scan_fails(folder, getattr(os, name)))


@pytest.mark.parametrize("fault", ["marker", "flag", "scan"])
def test_failed_registration_during_final_snapshot_does_not_prove_refusal(tmp_path, monkeypatch, fault):
    """A failed marker, flag or scan does not let the outer turn prove a refused answer."""
    proof = _proof_module()
    j = Journey(tmp_path)
    ended = []

    def loop_b():
        with monkeypatch.context() as m:
            if fault == "marker":
                m.setattr(proof, "_atomic_write_text", _marker_write_fails(proof))
            elif fault == "flag":
                m.setattr(Path, "touch", _flag_fails())
            else:  # review of 01397939: the scan for the other turns' markers fails after B's marker is written
                _scans_fail(m, _turns(j))
            ended.append(_refused_turn(j, proof, "loop-b"))

    _during_second_snapshot(proof, monkeypatch, loop_b)
    proof.proving(j.store, AGENT, lambda _record: True)({"id": "loop-a"})
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None
    assert j.live.read_text(encoding="utf-8") == REFUSED
    assert not ended[0].ok
    assert sorted(p.name for p in _turns(j).iterdir()) == []


def test_a_turn_that_cannot_register_still_runs_the_message(tmp_path, monkeypatch):
    """A missing marker must not hold up the seat."""
    proof = _proof_module()
    j = Journey(tmp_path)
    msg = j.send("message", "tk-retry")
    driven = []
    monkeypatch.setattr(proof, "_atomic_write_text", _marker_write_fails(proof))
    j.run(lambda record: driven.append(record["id"]) or True, polls=1)
    assert driven == [msg.id]


# --- fix round 3 (review of 01397939): a failed scan is "could not look", never "nobody there" -----------------------


@pytest.mark.parametrize("fault", [False, True])
def test_a_good_turn_whose_last_look_for_other_turns_fails_proves_nothing(tmp_path, monkeypatch, fault):
    """On Python 3.14 ``Path.glob`` swallows a failed folder scan and yields nothing. A good turn whose final look for
    other turns fails must not read that as "alone": it proves nothing, and the draft goes to the lead. Without the
    fault the same turn proves its draft (the control)."""
    proof = _proof_module()
    j = Journey(tmp_path)

    def drive(_record):
        j.write(GOOD)
        if fault:
            _scans_fail(monkeypatch, _turns(j))
        return True

    proof.proving(j.store, AGENT, drive)({"id": "loop-a"})
    monkeypatch.undo()
    assert (unsent_drafts.eligible_task(j.store, AGENT, j.live) is None) is fault


def test_a_failed_draft_scan_before_a_good_turn_proves_nothing(tmp_path, monkeypatch):
    """A failed scan of the drafts folder in a turn's first snapshot is "could not look", never "no drafts": a refused
    draft left by an earlier turn must not count as written by the good turn that follows."""
    proof = _proof_module()
    j = Journey(tmp_path)
    j.write(REFUSED)
    original, calls = proof.snapshot, []

    def snapshot(store, agent):
        calls.append(agent)
        with monkeypatch.context() as m:
            if len(calls) == 1:
                _scans_fail(m, j.live.parent)
            return original(store, agent)

    monkeypatch.setattr(proof, "snapshot", snapshot)
    proof.proving(j.store, AGENT, lambda _record: True)({"id": "loop-a"})
    monkeypatch.undo()
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None
    j.lead(j.next(), REFUSED)


# --- fix round 4 (review of d7a9f29d): a failed lookup is "could not look", never "not there" ------------------------


def _lookup_fails(m, wanted):
    """Every way of checking whether a path picked by ``wanted`` exists fails, as on a transient storage error:
    ``os.stat`` and ``os.lstat`` raise, and the yes-or-no helpers answer False, which they do on any error."""

    def failing(original, answer):
        def check(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and wanted(Path(path)):
                return answer()
            return original(path, *args, **kwargs)

        return check

    def denied():
        raise PermissionError("injected lookup failure")

    for name in ("stat", "lstat"):
        m.setattr(os, name, failing(getattr(os, name), denied))
        m.setattr(Path, name, failing(getattr(Path, name), denied))
    for name in ("exists", "lexists"):
        m.setattr(os.path, name, failing(getattr(os.path, name), lambda: False))
    m.setattr(Path, "exists", failing(Path.exists, lambda: False))


def test_a_failed_lookup_of_the_drafts_folder_before_a_good_turn_proves_nothing(tmp_path, monkeypatch):
    """Review of d7a9f29d, probe 1: the first snapshot cannot check whether the drafts folder exists. That is "could
    not look", never "no drafts": a refused draft left by an earlier turn must not count as the good turn's."""
    proof = _proof_module()
    j = Journey(tmp_path)
    j.write(REFUSED)
    original, calls = proof.snapshot, []

    def snapshot(store, agent):
        calls.append(agent)
        with monkeypatch.context() as m:
            if len(calls) == 1:
                _lookup_fails(m, lambda p: p == j.live.parent)
            return original(store, agent)

    monkeypatch.setattr(proof, "snapshot", snapshot)
    proof.proving(j.store, AGENT, lambda _record: True)({"id": "loop-a"})
    monkeypatch.undo()
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None
    j.lead(j.next(), REFUSED)


def test_a_flag_whose_lookup_fails_is_not_read_as_no_flag(tmp_path, monkeypatch):
    """Review of d7a9f29d, probe 2: a refused turn runs during the good turn's final snapshot and flags it as
    overlapped, and the good turn's check for that flag fails. That is "could not look", never "no flag"."""
    proof = _proof_module()
    j = Journey(tmp_path)
    _during_second_snapshot(proof, monkeypatch, lambda: _refused_turn(j, proof, "loop-b"))
    _lookup_fails(monkeypatch, lambda p: p.suffix == ".overlapped")
    proof.proving(j.store, AGENT, lambda _record: True)({"id": "loop-a"})
    monkeypatch.undo()
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None
    j.lead(j.next(), REFUSED)


def test_a_live_turns_flag_is_kept_when_its_marker_cannot_be_looked_up(tmp_path, monkeypatch):
    """The sweep removes a flag only when its marker is confirmed gone. A failed lookup of a live turn's marker must
    not take that turn's flag, or the live turn could prove bytes written beside another turn."""
    proof = _proof_module()
    j = Journey(tmp_path)
    turns = _turns(j)
    turns.mkdir(parents=True, exist_ok=True)
    live = turns / "fedcba9876543210.json"
    live.write_text(json.dumps({"pid": os.getpid(), "start": proof._process_start_token(os.getpid())}))
    live.with_suffix(".overlapped").write_text("flagged before", encoding="utf-8")  # a new flag would be empty
    with monkeypatch.context() as m:
        _lookup_fails(m, lambda p: p == live)
        j.status(GOOD)
    assert live.with_suffix(".overlapped").read_text(encoding="utf-8") == "flagged before", "the live flag was removed"


def test_a_proof_file_whose_lookup_fails_is_not_read_as_no_proofs(tmp_path, monkeypatch):
    """A proof file whose lookup fails is "could not look", never "no proofs yet": a good turn must not write a fresh
    proof file over a damaged one (it is evidence), and nothing is proven."""
    j = Journey(tmp_path)
    j.proof.parent.mkdir(parents=True, exist_ok=True)
    j.proof.write_bytes(b"{broken")
    with monkeypatch.context() as m:
        _lookup_fails(m, lambda p: p == j.proof)
        j.status(GOOD)
    assert j.proof.read_bytes() == b"{broken", "the damaged proof file was rewritten"
    assert unsent_drafts.eligible_task(j.store, AGENT, j.live) is None

@pytest.mark.parametrize("interrupted", [False, True])
def test_future_refusal_outcome_never_proves_draft(tmp_path, interrupted):
    j = Journey(tmp_path)
    outcome = loop.DriveOutcome(ok=False, failure_class="provider_refusal", limit_fact="provider_refusal",
                                interrupted=interrupted)
    msg = j.status(REFUSED, outcome)
    j.skip(msg)
    j.lead(j.next(), REFUSED)


def test_unknown_provider_code_never_proves_draft(tmp_path):
    j = Journey(tmp_path)
    outcome = loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS, summary="unknown provider code")
    msg = j.status(REFUSED, outcome)
    j.skip(msg)
    j.lead(j.next(), REFUSED)


@pytest.mark.parametrize("kind", ["other", "turn_watchdog"])
def test_unknown_interruption_class_never_proves_draft(tmp_path, kind):
    j = Journey(tmp_path)
    outcome = loop.DriveOutcome(ok=False, failure_class="future_unknown", interrupted=True,
                                interruption_kind=kind)
    msg = j.status(REFUSED, outcome)
    j.skip(msg)
    j.lead(j.next(), REFUSED)

