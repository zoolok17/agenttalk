from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop
from test_1237_rebuild import run_on_path  # noqa: F401


def test_team_status_keeps_other_agents_visible_with_unreadable_position(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", kind="task", body="hello")
    original = Path.read_text

    def locked(path, *args, **kwargs):
        if path == store.state_dir / "beta.cursor":
            raise PermissionError("locked")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    status = cli._gather_status(store)
    rows = {row["name"]: row for row in status["agents"]}
    assert {"alpha", "beta"} <= rows.keys()
    assert rows["beta"]["cursor"] is None
    assert rows["beta"]["cursor_error"]
    assert rows["beta"]["unread_messages"] >= 1
    assert message.recipient == "beta"


@pytest.mark.parametrize("scoped", [False, True])
def test_finished_turn_restart_reports_missing_answer(tmp_path, scoped):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", kind="question", body="work", meta={"request_id": "rq"})
    store.record_attempt_start("beta", message.to_dict(), attempt_id="012345abcdef", at="2026-01-01T00:00:00Z")
    attempts = store.dead_letter_attempts("beta")
    attempts["messages"][message.id].update(turn_finished_at="2026-01-01T00:01:00Z", in_progress=False)
    store._write_attempts("beta", attempts)
    options = {"only_request_id": "rq"} if scoped else {}
    loop.run_loop(  # no-gate: test the plain path
        store,
        "beta",
        lambda _: pytest.fail("must not repeat the turn"),
        max_turns=1,
        max_polls=2,
        sleep=lambda _: None,
        **options,
    )
    notices = [m for m in store.messages_for("alpha") if (m.meta or {}).get("missing_answer_message_id") == message.id]
    assert len(notices) == 1 and notices[0].sender == "beta"


def test_brief_lock_after_checked_turn_resumes_without_stopping(tmp_path, monkeypatch, run_on_path):  # noqa: F811
    if not run_on_path.checked:
        pytest.skip("commit-check behavior")
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="work", kind="task")
    original, locked, waits = Path.read_text, [False], []

    def read(path, *args, **kwargs):
        if locked[0] and path == store.state_dir / "beta.cursor":
            raise PermissionError("locked")
        return original(path, *args, **kwargs)

    def drive(_record):
        locked[0] = True
        return True

    def sleep(delay):
        waits.append(delay)
        locked[0] = False

    monkeypatch.setattr(Path, "read_text", read)
    assert run_on_path(store, "beta", drive, max_turns=1, max_polls=2, sleep=sleep) == 1
    assert waits


@pytest.mark.parametrize("scoped", [False, True])
def test_short_lock_during_gate_projection_does_not_strand_the_agent(tmp_path, monkeypatch, scoped, run_on_path):  # noqa: F811
    if not run_on_path.checked:
        pytest.skip("commit-check behavior")
    from agenttalk.wrapper.obligations import DetectionCommitGate

    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="work", kind="task", meta={"request_id": "rq"})
    real_read, real_check = Path.read_text, DetectionCommitGate._cursor_projection_is_complete
    finished, locked, waits = [False], [False], []

    def read(path, *args, **kwargs):
        if locked[0] and path == store.state_dir / "beta.cursor":
            raise PermissionError("locked")
        return real_read(path, *args, **kwargs)

    def check(gate, record):
        if finished[0] and not waits:
            locked[0] = True
        return real_check(gate, record)

    def drive(_record):
        finished[0] = True
        return True

    def sleep(delay):
        waits.append(delay)
        locked[0] = False

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(DetectionCommitGate, "_cursor_projection_is_complete", check)
    options = {"only_request_id": "rq"} if scoped else {}
    assert run_on_path(store, "beta", drive, max_turns=1, max_polls=2, sleep=sleep, **options) == 1
    assert waits


def test_short_lock_waits_before_taking_the_gate_ledger_lock(tmp_path, monkeypatch, run_on_path):  # noqa: F811
    if not run_on_path.checked:
        pytest.skip("commit-check behavior")
    from agenttalk.wrapper.obligations import DetectionCommitGate

    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="work", kind="task")
    real_read, real_finalize = Path.read_text, DetectionCommitGate.finalize
    finished, locked, waits = [False], [False], []

    def read(path, *args, **kwargs):
        if locked[0] and path == store.state_dir / "beta.cursor":
            raise PermissionError("locked")
        return real_read(path, *args, **kwargs)

    def finalize(gate, *args, **kwargs):
        if finished[0]:
            assert waits and not locked[0], "read position should be checked before entering finalize"
        return real_finalize(gate, *args, **kwargs)

    def drive(_record):
        finished[0], locked[0] = True, True
        return True

    def sleep(delay):
        waits.append(delay)
        locked[0] = False

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(DetectionCommitGate, "finalize", finalize)
    assert run_on_path(store, "beta", drive, max_turns=1, max_polls=2, sleep=sleep) == 1
