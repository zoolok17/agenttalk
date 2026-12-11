"""Rescinded typed responses are refused before publication."""

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    return store


def _send_task(bus, rid, **extra):
    return bus.send(
        sender="lead",
        recipient="worker",
        kind="task",
        body="work",
        meta={"request_id": rid, "work_item": "sample", "stage": "build", **extra},
    )


def _run(bus, *args):
    try:
        return cli.main(["--root", str(bus.root), *args])
    except SystemExit as exc:
        return exc.code


def test_rescinded_task_check_is_refused(bus, capsys):
    _send_task(bus, "tk-old")
    rescind = _run(bus, "rescind", "--from", "lead", "--to-request", "tk-old", "-m", "cancelled")
    assert rescind == 0
    capsys.readouterr()
    checked = _run(bus, "check", "--for", "worker", "--to-request", "tk-old")
    assert checked == 3


def test_rescinded_task_response_is_refused(bus, capsys):
    old = _send_task(bus, "tk-old")
    rescind = _run(bus, "rescind", "--from", "lead", "--to-request", "tk-old", "-m", "cancelled")
    assert rescind == 0
    capsys.readouterr()
    result = _run(
        bus,
        "reply",
        "--from",
        "worker",
        "--to-id",
        old.id,
        "--kind",
        "task-response",
        "--meta",
        "status=done",
        "-m",
        "done",
    )
    output = capsys.readouterr()
    replies = [m for m in bus.messages_for("lead") if m.kind == "task-response"]
    if result == 0:
        assert len(replies) == 1
        assert replies[0].meta["in_reply_to"] == old.id
        assert replies[0].meta["status"] == "done"
    assert result == 3, output.out + output.err
    assert not replies


def test_plain_message_to_rescinded_task_is_allowed(bus, capsys):
    old = _send_task(bus, "tk-old")
    rescind = _run(bus, "rescind", "--from", "lead", "--to-request", "tk-old", "-m", "cancelled")
    assert rescind == 0
    capsys.readouterr()
    result = _run(
        bus,
        "reply",
        "--from",
        "worker",
        "--to-id",
        old.id,
        "--kind",
        "message",
        "-m",
        "noted",
    )
    output = capsys.readouterr()
    assert result == 0, output.out + output.err
    messages = [m for m in bus.messages_for("lead") if m.kind == "message"]
    assert len(messages) == 1
    assert messages[0].meta["in_reply_to"] == old.id


@pytest.mark.parametrize("status", ["accepted", "declined", "done"])
def test_store_rejects_rescinded_task_statuses(bus, status):
    old = _send_task(bus, "tk-old")
    assert _run(bus, "rescind", "--from", "lead", "--to-request", "tk-old", "-m", "cancelled") == 0
    rescind = next(m for m in bus.messages_for("worker") if m.kind == "rescind")
    with pytest.raises(ValueError, match="rescind") as refusal:
        bus.send(
            sender="worker",
            recipient="lead",
            kind="task-response",
            body="answer",
            meta={"request_id": "tk-old", "in_reply_to": old.id, "status": status},
        )
    assert rescind.sender in str(refusal.value) and rescind.ts in str(refusal.value)


def test_send_path_refuses_rescinded_task(bus, capsys):
    old = _send_task(bus, "tk-old")
    assert _run(bus, "rescind", "--from", "lead", "--to-request", "tk-old", "-m", "cancelled") == 0
    capsys.readouterr()
    result = _run(
        bus,
        "send",
        "--from",
        "worker",
        "--to",
        "lead",
        "--kind",
        "task-response",
        "--meta",
        "request_id=tk-old",
        "--meta",
        "in_reply_to=" + old.id,
        "--meta",
        "status=done",
        "-m",
        "done",
    )
    assert result == 3
    assert "rescind" in capsys.readouterr().err.lower()
    assert not bus.messages_for("lead")


def test_rescinded_review_result_is_refused(bus):
    old = bus.send(
        sender="lead", recipient="worker", kind="review-request", body="review", meta={"request_id": "rq-review"}
    )
    assert _run(bus, "rescind", "--from", "lead", "--to-request", "rq-review", "-m", "cancelled") == 0
    assert (
        _run(
            bus,
            "reply",
            "--from",
            "worker",
            "--to-id",
            old.id,
            "--kind",
            "review-result",
            "--meta",
            "status=rejected",
            "-m",
            "no",
        )
        == 3
    )


def test_pre_rescind_operation_replay_returns_same_message(bus):
    old = _send_task(bus, "tk-old")
    command = [
        "reply",
        "--from",
        "worker",
        "--to-id",
        old.id,
        "--kind",
        "task-response",
        "--meta",
        "status=done",
        "--operation-nonce",
        "a" * 32,
        "-m",
        "done",
        "--quiet",
    ]
    assert _run(bus, *command) == 0
    saved = bus.messages_for("lead")[-1]
    assert _run(bus, "rescind", "--from", "lead", "--to-request", "tk-old", "-m", "cancelled") == 0
    assert _run(bus, *command) == 0
    assert [m.id for m in bus.messages_for("lead") if m.kind == "task-response"] == [saved.id]


def test_rescind_landing_before_publication_is_seen(bus, monkeypatch):
    from agenttalk import store as store_mod

    old = _send_task(bus, "tk-old")
    real_write = store_mod._write_text_exclusive
    fired = []

    def inject(path, payload):
        result = real_write(path, payload)
        if not fired:
            fired.append(True)
            bus.send(sender="lead", recipient="worker", kind="rescind", body="withdrawn", meta={"request_id": "tk-old"})
        return result

    monkeypatch.setattr(store_mod, "_write_text_exclusive", inject)
    with pytest.raises(ValueError, match="rescind"):
        bus.send(
            sender="worker",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": "tk-old", "in_reply_to": old.id, "status": "done"},
        )
    assert fired and not bus.messages_for("lead")


def test_rescind_at_retirement_lock_is_seen(bus, monkeypatch):
    from contextlib import contextmanager

    old = _send_task(bus, "tk-old")
    real_lock = bus._retirement_lock
    fired = []

    @contextmanager
    def intercept_lock():
        if not fired:
            fired.append(True)
            bus.send(sender="lead", recipient="worker", kind="rescind", body="withdrawn", meta={"request_id": "tk-old"})
        with real_lock():
            yield

    monkeypatch.setattr(bus, "_retirement_lock", intercept_lock)
    with pytest.raises(ValueError, match="rescind"):
        bus.send(
            sender="worker",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": "tk-old", "in_reply_to": old.id, "status": "done"},
        )
    assert fired and not bus.messages_for("lead")


def test_rescinded_request_identified_by_in_reply_to(bus):
    old = bus.send(sender="lead", recipient="worker", kind="task", body="work", meta={"request_id": "rq-fallback"})
    bus.send(sender="lead", recipient="worker", kind="rescind", body="withdrawn", meta={"request_id": "rq-fallback"})
    with pytest.raises(ValueError, match="rescind"):
        bus.send(
            sender="worker",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"in_reply_to": old.id, "status": "done"},
        )
    assert not bus.messages_for("lead")


@pytest.mark.parametrize(
    "kind,metadata",
    [
        ("question", {}),
        ("question", {"consult": "true", "round": "1"}),
        ("question", {"challenge": "true"}),
        ("proposal", {}),
    ],
)
def test_other_answer_kinds_remain_allowed(bus, kind, metadata):
    old = bus.send(
        sender="lead", recipient="worker", kind=kind, body="request", meta={"request_id": "rq-other", **metadata}
    )
    bus.send(sender="lead", recipient="worker", kind="rescind", body="cancel", meta={"request_id": "rq-other"})
    response = "proposal-response" if kind == "proposal" else "message"
    meta = {"request_id": "rq-other", "in_reply_to": old.id}
    if response == "proposal-response":
        meta["status"] = "accepted"
    result = bus.send(sender="worker", recipient="lead", kind=response, body="answer", meta=meta)
    assert result.kind == response


def test_na_rules_stay_unchanged(bus):
    old = _send_task(bus, "tk-old")
    bus.send(sender="lead", recipient="worker", kind="rescind", body="cancel", meta={"request_id": "tk-old"})
    assert _run(bus, "reply", "--from", "worker", "--to-id", old.id, "--na") == 2
    question = bus.send(
        sender="lead", recipient="worker", kind="question", body="question", meta={"request_id": "rq-question"}
    )
    bus.send(sender="lead", recipient="worker", kind="rescind", body="cancel", meta={"request_id": "rq-question"})
    assert _run(bus, "reply", "--from", "worker", "--to-id", question.id, "--na") == 0
    for kind in ("review-request", "proposal"):
        request_id = "rq-" + kind
        opener = bus.send(sender="lead", recipient="worker", kind=kind, body="request", meta={"request_id": request_id})
        bus.send(sender="lead", recipient="worker", kind="rescind", body="cancel", meta={"request_id": request_id})
        assert _run(bus, "reply", "--from", "worker", "--to-id", opener.id, "--na") == 2


@pytest.mark.parametrize("one_shot", [False, True], ids=["continuous", "one-shot"])
def test_loop_preserves_rescinded_draft_across_restart(bus, one_shot):
    from pathlib import Path
    from agenttalk import reply_refusals
    from agenttalk.wrapper import loop
    from agenttalk.wrapper.health import WrapperHealthWriter

    old = _send_task(bus, "tk-old")
    paths = []

    def drive(record):
        draft = Path(record["reply_draft"]["path"])
        draft.write_bytes(b"valuable draft\n")
        paths.append(draft)
        bus.send(sender="lead", recipient="worker", kind="rescind", body="cancelled", meta={"request_id": "tk-old"})
        return True

    options = {"only_request_id": "tk-old"} if one_shot else {"max_turns": 1}
    loop.run_loop(bus, "worker", drive, clock=lambda: 0.0, sleep=lambda _: None, max_polls=5, **options)
    assert paths
    preserved = paths[0].with_suffix(".refused.md")
    assert preserved.read_bytes() == b"valuable draft\n"
    refusal = reply_refusals.list_reply_refusals(bus, "worker")
    assert len(refusal) == 1 and refusal[0]["original_message_id"] == old.id
    assert "rescind" in refusal[0]["reason"].lower()
    notices = [m for m in bus.messages_for("lead") if m.meta.get("reply_refusal") == "true"]
    assert len(notices) == 1
    assert not [m for m in bus.messages_for("lead") if m.kind == "task-response"]
    WrapperHealthWriter(bus, "worker", "claude", mode="wrapper-loop").idle()
    assert bus.read_health("worker", ttl_seconds=999999)["reason_code"] == "reply_refused"
    loop.run_loop(bus, "worker", lambda record: True, clock=lambda: 0.0, sleep=lambda _: None, max_polls=3)
    notices = [m for m in bus.messages_for("lead") if m.meta.get("reply_refusal") == "true"]
    assert len(notices) == 1
    assert not [m for m in bus.messages_for("lead") if m.kind == "task-response"]


def test_dead_letter_requeue_after_rescind_is_refused(bus, capsys):
    from agenttalk.wrapper import recv_api

    old = _send_task(bus, "tk-old")
    answer = bus.send(
        sender="worker",
        recipient="lead",
        kind="task-response",
        body="answer",
        meta={"request_id": "tk-old", "in_reply_to": old.id, "status": "done"},
    )
    record = recv_api.next_record(bus, "lead")
    assert record is not None and record["id"] == answer.id
    path = bus.dead_letter("lead", record, reason="test", failure_class="poison", at="test")
    saved = path.read_bytes()
    bus.send(sender="lead", recipient="worker", kind="rescind", body="cancel", meta={"request_id": "tk-old"})
    with pytest.raises(ValueError, match="rescind"):
        bus.send(
            sender="worker",
            recipient="lead",
            kind="task-response",
            body="answer",
            meta={"request_id": "tk-old", "in_reply_to": old.id, "status": "done"},
            _requeue_source=("lead", answer.id),
        )
    capsys.readouterr()
    assert _run(bus, "dead-letter", "requeue", "--agent", "lead", "--id", answer.id) == 3
    assert "rescind" in capsys.readouterr().err.lower()
    assert path.read_bytes() == saved
    assert not [m for m in bus.messages_for("lead") if m.kind == "task-response"]


def test_captured_operation_after_rescind_is_refused(bus):
    from agenttalk import reply_transport

    old = _send_task(bus, "tk-old")
    bus.send(sender="lead", recipient="worker", kind="rescind", body="cancel", meta={"request_id": "tk-old"})
    meta = {"request_id": "tk-old", "in_reply_to": old.id, "status": "done"}
    digest = reply_transport.operation_digest_for(
        meta, operation="terminal", body="done", kind="task-response", recipient="lead"
    )
    with pytest.raises(ValueError, match="rescind"):
        bus.send_operation(
            sender="worker",
            recipient="lead",
            kind="task-response",
            body="done",
            meta=meta,
            operation_nonce="b" * 32,
            operation_digest=digest,
        )
    assert not bus.messages_for("lead")
