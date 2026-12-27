"""The wrapper reports a committed request for which no closing reply was stored."""

import os
import sys
import threading
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

from agenttalk import threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, missing_answer, obligations, recv_api


@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("kind", ["question", "task", "review-request", "proposal"])
def test_missing_answer_notice_does_not_close_request(tmp_path, kind, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    request = store.send(sender="alpha", recipient="beta", kind=kind, body="Please respond",
                         meta={"request_id": "rq-missing"})
    options = {"only_request_id": "rq-missing"} if one_shot else {}
    loop.run_loop(store, "beta", lambda record: True, clock=lambda: 0.0, sleep=lambda _: None,
                  max_turns=1, **options)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1
    notice = notices[0]
    assert notice.kind == "note" and notice.sender == "beta"
    assert notice.meta["missing_answer_message_id"] == request.id
    assert notice.meta["missing_answer_checked"] == "yes"
    assert notice.body.endswith(" still open. A message may already be there. Check your messages and the state of "
                                "the request before you ask again: agenttalk threads --for beta --all")
    rows = threads.derive_threads(store.valid_messages(), agent="beta", cursor="", closed_rids={})
    assert any(row.request_id == "rq-missing" and row.state == "owed-inbound" for row in rows)
    assert "request_id" not in notice.meta and "in_reply_to" not in notice.meta


@pytest.mark.parametrize("one_shot", [False, True])
def test_answer_stored_during_second_look_is_silent(tmp_path, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="Please respond",
               meta={"request_id": "rq-late"})
    def sleep(_):
        store.send(sender="beta", recipient="alpha", kind="message", body="Answer",
                   meta={"request_id": "rq-late"})
    options = {"only_request_id": "rq-late"} if one_shot else {}
    loop.run_loop(store, "beta", lambda record: True, clock=lambda: 0.0, sleep=sleep,
                  max_turns=1, **options)
    assert [m.body for m in store.messages_for("alpha") if m.sender == "beta"] == ["Answer"]


@pytest.mark.parametrize("one_shot", [False, True])
def test_answer_arrives_before_notice_which_reports_only_the_earlier_check(tmp_path, monkeypatch, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    request = store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-race"})
    send = store.send

    def answer_first(**kwargs):
        if (kwargs.get("meta") or {}).get("missing_answer_request_id"):
            send(sender="beta", recipient="alpha", kind="message", body="Answer", meta={"request_id": "rq-race"})
        return send(**kwargs)

    monkeypatch.setattr(store, "send", answer_first)
    options = {"only_request_id": "rq-race"} if one_shot else {}
    waits = []
    clock = SimpleNamespace(now=lambda tz: datetime(2026, 12, 27, 12, 1, 3 + sum(waits), tzinfo=tz))
    monkeypatch.setattr(missing_answer, "datetime", clock)
    loop.run_loop(store, "beta", lambda _: True, clock=lambda: 0, sleep=waits.append, max_turns=1, **options)
    assert waits == [5]
    answer, notice = store.messages_for("alpha")
    assert answer.body == "Answer"
    assert notice.body == (
        f"[missing-answer] At 12:01:03Z, agenttalk found question {request.id} (request rq-race) from alpha to beta "
        "still open. A message may already be there. Check your messages and the state of the request before you "
        "ask again: agenttalk threads --for beta --all"
    )


def test_unlocked_history_read_does_not_block_send(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    writer_store = Store(tmp_path)
    request = store.send(sender="alpha", recipient="beta", kind="question", body="q",
                         meta={"request_id": "rq-lock"})
    record = recv_api.to_record(request, mode=recv_api.GLOBAL, cursor_before="", cursor_after="")
    entered, release = threading.Event(), threading.Event()
    original = store._validated_message_snapshot

    def held_scan(**kwargs):
        entered.set()
        assert release.wait(5)
        return original(**kwargs)

    monkeypatch.setattr(store, "_validated_message_snapshot", held_scan)
    errors = []

    def read():
        try:
            assert missing_answer.still_owed(store, "beta", record) is True
        except Exception as exc:
            errors.append(exc)
            entered.set()

    thread = threading.Thread(target=read)
    thread.start()
    try:
        assert entered.wait(2) and not errors
        sent = threading.Event()
        writer = threading.Thread(target=lambda: (writer_store.send(sender="alpha", recipient="beta", body="hi"),
                                                   sent.set()))
        writer.start()
        assert sent.wait(1)
        writer.join(5)
    finally:
        release.set()
        thread.join(5)
    assert not errors


def test_default_checked_read_takes_both_locks(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    acquired = []
    for name in ("_retirement_lock", "_message_publication_lock"):
        original = getattr(store, name)

        @contextmanager
        def tracked(original=original, name=name):
            with original():
                acquired.append(name)
                yield

        monkeypatch.setattr(store, name, tracked)
    store.validated_messages_with_problems()
    assert acquired == ["_retirement_lock", "_message_publication_lock"]


@pytest.mark.parametrize("one_shot", [False, True])
def test_later_missing_ordered_file_reports_could_not_check(tmp_path, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-incomplete"})
    def drive(record):
        # Reserve a later message exactly as a sender does before publishing its file.
        with store._message_publication_lock():
            store._reserve_message_publication_sequence("99991231-235959-999999-aaaa")
        return True

    options = {"only_request_id": "rq-incomplete"} if one_shot else {}
    loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1 and notices[0].meta["missing_answer_checked"] == "no"
    assert "could not check" in notices[0].body.lower()


@pytest.mark.parametrize("one_shot", [False, True])
@pytest.mark.parametrize("kind,response,extra", [
    ("question", "message", {}), ("question", "note", {}),
    ("question", "question", {}), ("review-request", "review-result", {"status": "needs-info"}),
    ("task", "task-response", {"status": "accepted"}),
    ("proposal", "proposal-response", {"status": "rejected"}),
])
def test_stored_answer_or_accepted_task_is_silent(tmp_path, one_shot, kind, response, extra):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    request = store.send(sender="alpha", recipient="beta", kind=kind, body="q", meta={"request_id": "rq-done"})

    def drive(record):
        store.send(sender="beta", recipient="alpha", kind=response, body="answer", meta={
            "request_id": "rq-done", "in_reply_to": request.id, **extra,
        })
        return True

    options = {"only_request_id": "rq-done"} if one_shot else {}
    loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    assert not [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]


@pytest.mark.parametrize("one_shot", [False, True])
def test_unreadable_scoped_state_is_reported_as_uncertain(tmp_path, one_shot, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-bad"})

    def damage():
        (store.state_dir / "beta.threadstate.json").write_text("{", encoding="utf-8")

    if one_shot:
        commit = loop.recv_api.commit

        def commit_then_damage(*args, **kwargs):
            result = commit(*args, **kwargs)
            damage()
            return result

        monkeypatch.setattr(loop.recv_api, "commit", commit_then_damage)

    def drive(record):
        if not one_shot:
            damage()
        return True

    options = {"only_request_id": "rq-bad"} if one_shot else {}
    loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1 and notices[0].meta["missing_answer_checked"] == "no"


def test_problem_before_request_does_not_make_notice_uncertain(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    (store.messages_dir / "20000101-000000-000000-aaaa.json").write_text("{", encoding="utf-8")
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-old"})
    loop.run_loop(store, "beta", lambda _: True, clock=lambda: 0, sleep=lambda _: None, max_turns=1)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1 and notices[0].meta["missing_answer_checked"] == "yes"


@pytest.mark.parametrize("one_shot", [False, True])
def test_non_message_filename_does_not_make_notice_uncertain(tmp_path, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-stray"})
    (store.messages_dir / "notes.json").write_text("{}", encoding="utf-8")
    options = {"only_request_id": "rq-stray"} if one_shot else {}
    loop.run_loop(store, "beta", lambda _: True, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1 and notices[0].meta["missing_answer_checked"] == "yes"


@pytest.mark.parametrize("one_shot", [False, True])
def test_later_damaged_message_reports_uncertainty(tmp_path, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-damage"})

    def drive(_):
        (store.messages_dir / "99991231-235959-999999-aaaa.json").write_text("{", encoding="utf-8")
        return True

    options = {"only_request_id": "rq-damage"} if one_shot else {}
    loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1 and notices[0].meta["missing_answer_checked"] == "no"


def test_group_question_notifies_each_member_who_owes_an_answer(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    for name in ("beta", "gamma"):
        store.send(sender="alpha", recipient=name, kind="question", body="q",
                   meta={"request_id": "rq-group", "broadcast_id": "rq-group"})
    for name in ("beta", "gamma"):
        loop.run_loop(store, name, lambda _: True, clock=lambda: 0, sleep=lambda _: None, max_turns=1)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert {m.sender for m in notices} == {"beta", "gamma"}


@pytest.mark.parametrize("one_shot", [False, True])
def test_group_member_not_applicable_is_not_notified(tmp_path, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    for name in ("beta", "gamma"):
        store.send(sender="alpha", recipient=name, kind="question", body="q",
                   meta={"request_id": "rq-na", "broadcast_id": "rq-na"})

    def drive(record):
        store.send(sender="beta", recipient="alpha", kind="message", body="not applicable",
                   meta={"request_id": "rq-na", "response": "not-applicable"})
        return True

    options = {"only_request_id": "rq-na"} if one_shot else {}
    loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    assert not [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]


def test_failed_turn_is_not_committed_or_notified(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-fail"})
    loop.run_loop(store, "beta", lambda _: False, clock=lambda: 0, sleep=lambda _: None,
                  max_polls=1, k_poison=0, k_escalate=0)
    assert not store.messages_for("alpha") and store.cursor("beta") == ""


@pytest.mark.parametrize("transition", ["replaced", "rescinded", "closed", "forwarded"])
def test_closed_replaced_and_forwarded_requests_are_silent(tmp_path, transition):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "gamma"])
    store.set_role("alpha", "lead")
    request = store.send(sender="alpha", recipient="beta", kind="task", body="q",
                         meta={"request_id": "rq-original", "work_item": "item", "stage": "build"})
    if transition == "replaced":
        store.send(sender="alpha", recipient="beta", kind="task", body="new",
                   meta={"request_id": "rq-new", "supersedes": "rq-original",
                         "work_item": "item", "stage": "build"})
    elif transition == "rescinded":
        store.send(sender="alpha", recipient="beta", kind="rescind", body="stop", meta={"request_id": "rq-original"})
    elif transition == "closed":
        store.close_thread("beta", "rq-original")
    else:
        store.retire_agent("beta")
        store.forward_retired("beta", "gamma", "rq-original", from_agent="alpha")
    record = recv_api.to_record(request, mode=recv_api.GLOBAL, cursor_before="", cursor_after="")
    assert missing_answer.still_owed(store, "beta", record) is False


def test_notice_send_refusal_does_not_undo_commit(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    request = store.send(sender="alpha", recipient="beta", kind="question", body="q",
                         meta={"request_id": "rq-refuse"})
    send = store.send

    def drive(record):
        def refuse_notice(*args, **kwargs):
            if (kwargs.get("meta") or {}).get("missing_answer_request_id"):
                raise ValueError("cannot deliver notice")
            return send(*args, **kwargs)
        monkeypatch.setattr(store, "send", refuse_notice)
        return True

    assert loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1) == 1
    assert store.cursor("beta") == request.id
    assert "cannot deliver notice" in capsys.readouterr().err


def test_gate_owned_request_is_not_checked_or_notified(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    request = store.send(sender="alpha", recipient="beta", kind="question", body="q",
                         meta={"request_id": "rq-gated"})
    record = recv_api.to_record(request, mode=recv_api.GLOBAL, cursor_before="", cursor_after="")
    checked = []
    monkeypatch.setattr(missing_answer, "still_owed", lambda *args: checked.append(True))
    missing_answer.notify(store, "beta", record, gate=SimpleNamespace(allows_legacy_commit=False), told=False,
                          sleep=lambda _: None)
    assert not checked and not store.messages_for("alpha")


@pytest.mark.parametrize("one_shot", [False, True])
def test_active_question_gate_remains_the_only_voice(tmp_path, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-gate"})
    policy = obligations.PolicySnapshot.from_mapping(
        {"schema_version": 1, "agents": {"beta": {"grade": obligations.DETECTION_GRADE}}}, "beta")
    store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "g1", "wait_token": "g1", "pid": 1})
    gate = obligations.DetectionCommitGate(store, "beta", policy, fence="g1")
    options = {"only_request_id": "rq-gate"} if one_shot else {}
    loop.run_loop(store, "beta", lambda _: True, commit_gate=gate, clock=lambda: 0, sleep=lambda _: None,
                  max_turns=1, max_polls=2, **options)
    assert not [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]


@pytest.mark.skipif(os.name != "nt", reason="needs a Windows file that no other handle may open")
@pytest.mark.parametrize("one_shot", [False, True])
def test_an_original_request_that_cannot_be_read_still_gets_a_notice(tmp_path, one_shot):
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    sent = store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-held"})
    held = []

    def drive(_):
        path = str(store.messages_dir / f"{sent.id}.json")
        held.append(ctypes.c_void_p(kernel.CreateFileW(path, 0x80000000, 0, None, 3, 0, None)))
        assert held[0].value != ctypes.c_void_p(-1).value
        return True

    options = {"only_request_id": "rq-held"} if one_shot else {}
    try:
        loop.run_loop(store, "beta", drive, clock=lambda: 0, sleep=lambda _: None, max_turns=1, **options)
    finally:
        for handle in held:
            kernel.CloseHandle(handle)
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_request_id")]
    assert len(notices) == 1 and notices[0].meta["missing_answer_checked"] == "no"
    assert notices[0].meta["missing_answer_request_id"] == "rq-held"
    assert notices[0].body == (
        f"[missing-answer] We could not check whether question {sent.id} (request rq-held) from alpha to beta is "
        "still open. A message may already be there. Check your messages and the state of the request before you "
        "ask again: agenttalk threads --for beta --all"
    )


@pytest.mark.parametrize("one_shot", [False, True])
def test_a_failed_notice_and_an_unreadable_log_change_nothing(tmp_path, monkeypatch, one_shot):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", kind="question", body="q", meta={"request_id": "rq-mute"})

    class Gone:
        def write(self, text):
            raise OSError("the reader is gone")

    def broken(**kwargs):
        monkeypatch.setattr(sys, "stderr", Gone())
        raise PermissionError("busy")

    monkeypatch.setattr(store, "send", broken)
    options = {"only_request_id": "rq-mute"} if one_shot else {}
    turns = loop.run_loop(store, "beta", lambda _: True, clock=lambda: 0, sleep=lambda _: None,
                          max_turns=1, **options)
    assert turns == 1
