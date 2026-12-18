"""Guard regressions for unsent task draft reminders."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from agenttalk import reply_transport, supervisor
from agenttalk.store import Store
from agenttalk.wrapper import loop, prompt, unsent_drafts
from test_task_done_draft_1015 import prove


@pytest.fixture
def task_draft(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    store.advance_cursor("builder", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    return store, task, draft


@pytest.mark.parametrize("operation", ["discover", "notify", "notify_unknown", "offer", "finish", "reconcile"])
def test_each_state_operation_waits_for_an_existing_lock(task_draft, monkeypatch, operation):
    store, _, draft = task_draft
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    if operation == "finish":
        assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    calls = {
        "discover": lambda: unsent_drafts.discover(store, "builder", draft, now=1001),
        "notify": lambda: unsent_drafts.notify(store, "builder", draft, digest, "ignored"),
        "notify_unknown": lambda: unsent_drafts.notify_unknown(store, "builder", draft),
        "offer": lambda: unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa"),
        "finish": lambda: unsent_drafts.finish(
            store, "builder", draft, digest, "aaaaaaaaaaaa", delivered=False, clean=True
        ),
        "reconcile": lambda: unsent_drafts.reconcile(store, "builder", draft, digest),
    }
    original = store._exclusive_lock
    attempted = threading.Event()

    @contextmanager
    def observed(path, *args, **kwargs):
        if path.name == "builder.unsent-drafts.lock":
            attempted.set()
        with original(path, *args, **kwargs):
            yield

    with ThreadPoolExecutor(max_workers=1) as pool:
        with original(store.state_dir / "builder.unsent-drafts.lock", what="test holder"):
            monkeypatch.setattr(store, "_exclusive_lock", observed)
            future = pool.submit(calls[operation])
            assert attempted.wait(2), "operation never attempted the shared state lock"
            assert not future.done()
        future.result(timeout=10)


def test_nan_first_seen_is_rejected_without_rewriting_state(task_draft):
    store, _, draft = task_draft
    row = unsent_drafts.discover(store, "builder", draft, now=1000)
    state = draft.with_suffix(".unsent.json")
    data = json.loads(state.read_text(encoding="utf-8"))
    data["contents"][row["sha256"]]["first_seen"] = float("nan")
    state.write_text(json.dumps(data), encoding="utf-8")
    before = state.read_bytes()
    assert unsent_drafts.discover(store, "builder", draft, now=1001) is None
    assert state.read_bytes() == before


def test_competing_scans_offer_a_draft_only_once(task_draft, monkeypatch):
    store, _, draft = task_draft
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    loaded, release, second_started, second_loaded, armed = (threading.Event() for _ in range(5))
    original = unsent_drafts._load_state

    def paused(path):
        result = original(path)
        if not armed.is_set():
            return result
        if not loaded.is_set():
            loaded.set()
            assert release.wait(10)
        else:
            second_loaded.set()
        return result

    monkeypatch.setattr(unsent_drafts, "_load_state", paused)

    def first_scan():
        _, candidates = unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1000, monotonic=0)
        assert (draft, digest) in candidates
        armed.set()
        return unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")

    def second_scan():
        second_started.set()
        _, candidates = unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1000, monotonic=0)
        if (draft, digest) not in candidates:
            return False
        return unsent_drafts.offer(store, "builder", draft, digest, "bbbbbbbbbbbb")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(first_scan)
        assert loaded.wait(10)
        other = pool.submit(second_scan)
        assert second_started.wait(10)
        try:
            assert not second_loaded.wait(1), "second scan read state before first completed"
        finally:
            release.set()
        assert sorted([first.result(timeout=10), other.result(timeout=10)]) == [False, True]


def test_nontext_configured_shell_has_no_ready_dialect():
    assert supervisor.resolve_draft_reply_shell({"reply_shell": 123}, {}, cli="claude") is None


def test_strict_without_interpreter_has_no_ready_command(tmp_path, monkeypatch):
    from test_strict_reply_form import _wrap

    assert prompt.strict_reply_required("claude", ["claude", "--permission-mode", "dontAsk"])
    assert prompt.strict_reply_invocation("claude", ["claude", "--permission-mode", "dontAsk"], None) is None
    seen = _wrap(tmp_path, monkeypatch, str(tmp_path / "missing-python"), "--permission-mode", "dontAsk")
    assert seen["reply_invocation"] is None
    assert seen["draft_reply_shell"] is None


def test_startup_scan_runs_before_idle_poll(task_draft):
    store, task, draft = task_draft
    unsent_drafts.discover(store, "builder", draft, now=1000)
    seen = []
    loop.run_loop(
        store,
        "builder",
        lambda record: True,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now_iso=lambda: "1970-01-01T00:46:41Z",
        max_polls=1,
        manage_waiting=False,
        on_idle_poll=lambda: seen.extend(store.messages_for("lead")),
    )
    assert any(m.meta.get("srd_message_id") == task.id for m in seen)


def test_second_broadcast_copy_for_same_seat_is_not_selected(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    meta = {"request_id": "task-broadcast", "broadcast_id": "task-broadcast"}
    first = store.send(sender="lead", recipient="builder", kind="task", body="work", meta=meta)
    other = store.send(sender="lead", recipient="builder", kind="task", body="work", meta=meta)
    first, other = sorted([first, other], key=lambda message: message.id)
    draft = reply_transport.reply_draft_path(store, "builder", first.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "first")
    second = reply_transport.reply_draft_path(store, "builder", other.id)
    prove(store, "builder", second, "second")
    warnings, candidates = unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1000, monotonic=0)
    assert (draft, unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]) in candidates
    assert all(path != second for path, _ in candidates)
    assert f"unsent_task_draft:{first.id}" in warnings


def test_later_broadcast_copy_stays_ineligible_after_reopening(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    meta = {"request_id": "task-broadcast", "broadcast_id": "task-broadcast"}
    first = store.send(sender="lead", recipient="builder", kind="task", body="work", meta=meta)
    store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-broadcast", "in_reply_to": first.id, "status": "done"},
    )
    second = store.send(sender="lead", recipient="builder", kind="task", body="work", meta=meta)
    assert first.id < second.id
    draft = reply_transport.reply_draft_path(store, "builder", second.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("later copy", encoding="utf-8")
    _, candidates = unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1000, monotonic=0)
    assert not candidates


@pytest.mark.parametrize("recipient", [None, "builder"])
def test_notice_without_operator_recipient_is_not_sent(task_draft, monkeypatch, recipient):
    store, _, draft = task_draft
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    monkeypatch.setattr(store, "operator_facing", lambda: recipient)
    monkeypatch.setattr(store, "sole_lead", lambda: None)
    monkeypatch.setattr(loop, "_notify_stray_reply_draft", lambda *a, **k: pytest.fail("notification attempted"))
    assert not unsent_drafts.notify(store, "builder", draft, digest, "ignored")
    assert not [m for m in store.valid_messages() if m.meta.get("stray_reply_draft") == "true"]


@pytest.mark.parametrize("recipient", [None, "builder"])
def test_unknown_draft_without_other_recipient_is_not_notified(tmp_path, monkeypatch, recipient):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    question = store.send(sender="lead", recipient="builder", kind="question", body="question")
    draft = reply_transport.reply_draft_path(store, "builder", question.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("unsent", encoding="utf-8")
    assert unsent_drafts.eligible_task(store, "builder", draft) is None
    monkeypatch.setattr(store, "operator_facing", lambda: recipient)
    monkeypatch.setattr(store, "sole_lead", lambda: None)
    monkeypatch.setattr(loop, "_notify_stray_reply_draft", lambda *a, **k: pytest.fail("notification attempted"))
    assert not unsent_drafts.notify_unknown(store, "builder", draft)
    assert not [m for m in store.valid_messages() if m.meta.get("stray_reply_draft") == "true"]


def test_changed_draft_is_rechecked_before_offer(task_draft):
    store, _, draft = task_draft
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    draft.write_text("changed", encoding="utf-8")
    assert not unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")


def test_answered_task_is_rechecked_before_offer(task_draft):
    store, task, draft = task_draft
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-1", "in_reply_to": task.id, "status": "done"},
    )
    assert not unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")


def test_matching_notice_marker_needs_no_duplicate_write(task_draft, monkeypatch):
    store, _, draft = task_draft
    digest = unsent_drafts.discover(store, "builder", draft, now=1000)["sha256"]
    marker = reply_transport.stray_draft_notified_path(draft)
    marker.write_bytes(f"sha256:{digest}\n".encode())
    monkeypatch.setattr(unsent_drafts, "_load_state", lambda *args: pytest.fail("state reread after marker match"))
    monkeypatch.setattr(loop, "_notify_stray_reply_draft", lambda *args, **kwargs: pytest.fail("duplicate notice"))
    assert unsent_drafts._fallback_notice(store, "builder", draft, digest, "unresolved")
