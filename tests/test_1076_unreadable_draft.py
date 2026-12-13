"""Could not read is never absent; protection stays until the draft is accounted for."""

import os
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from agenttalk import cli, reply_transport
from agenttalk.wrapper import draft_proof, loop
from test_1076_setaside import AGENT, TEXT, Scenario, not_offered
from test_1076_setaside import refusal_outcome


@contextmanager
def unreadable_draft(draft):
    """Fail only read opens of this draft; do not change lstat, writes, or other files."""
    old_os_open, old_path_open = os.open, Path.open
    failures = []

    def os_open(path, flags, *args, **kwargs):
        if (
            isinstance(path, (str, os.PathLike))
            and Path(path) == draft
            and not (flags & (os.O_WRONLY | os.O_RDWR))
        ):
            failures.append("os.open")
            raise OSError("injected unreadable draft")
        return old_os_open(path, flags, *args, **kwargs)

    def path_open(path, mode="r", *args, **kwargs):
        if path == draft and not any(c in mode for c in "wax+"):
            failures.append("Path.open")
            raise OSError("injected unreadable draft")
        return old_path_open(path, mode, *args, **kwargs)

    with mock.patch.object(os, "open", os_open), mock.patch.object(Path, "open", path_open):
        yield failures


def _refuse_with_unreadable_draft(s, *, scoped):
    # Open failures begin only once the child has written its draft, and last until the refused turn is over. The
    # refused turn reads nothing (no snapshot at its end), so the test itself shows the condition is real.
    blocked = unreadable_draft(s.live)
    seen = []

    def drive(_record):
        s.live.write_text(TEXT, encoding="utf-8")
        if not seen:
            failures = blocked.__enter__()
            seen.append(reply_transport._draft_hash(s.live))  # the wrapper's own reader
            seen.append(list(failures))
        return refusal_outcome()

    try:
        try:
            s.run(drive, scoped=scoped)
        except OSError:
            # A safe stop is allowed, but skipping afterwards must remain safe.
            pass
        assert seen[0] is None and seen[1], "the injected unreadable condition was not in effect"
        assert draft_proof.snapshot(s.store, AGENT)[s.live.name] == draft_proof.UNREADABLE, "readable again too soon"
        assert s.live.name not in (draft_proof.read(s.store, AGENT) or {}), "the unreadable refused draft is proven"
    finally:
        blocked.__exit__(None, None, None)


def test_u1_unreadable_at_continuous_refusal_never_offered(tmp_path):
    s = Scenario(tmp_path)
    _refuse_with_unreadable_draft(s, scoped=False)
    s.skip()
    not_offered(s.next("tk-n"), s.task)


def test_u2_unreadable_at_scoped_refusal_never_offered(tmp_path):
    s = Scenario(tmp_path)
    _refuse_with_unreadable_draft(s, scoped=True)
    s.skip()
    not_offered(s.next("tk-n"), s.task)


def test_u4_missing_draft_then_later_successful_draft_is_offered(tmp_path):
    s = Scenario(tmp_path)
    s.run(lambda _record: refusal_outcome())
    assert not s.live.exists()
    record = s.store.attempt_record(AGENT, s.task.id)
    assert record is not None
    s.clock.sleep(61)

    def successful_turn(_record):
        s.live.write_text("later successful draft", encoding="utf-8")
        return True

    with mock.patch.object(loop, "_deliver_reply_draft", return_value="reply_refused"):
        assert s.run(successful_turn, polls=30, generation="w2") == 1
    assert s.live.read_text(encoding="utf-8") == "later successful draft"
    assert (s.next("tk-n").get("unsent_task_draft") or {}).get("task_id") == s.task.id


def test_u5_scoped_cleanup_after_closed_thread(tmp_path):
    s = Scenario(tmp_path)
    s.refuse(scoped=True)
    assert cli.main(["--root", str(tmp_path), "ack", "--for", AGENT, "--to-request", "tk-m"]) == 0
    s.skip()
    s.run(lambda record: True, scoped=True)
    assert s.store.attempt_record(AGENT, s.task.id) is None, "scoped cleanup did not drop the record"
    not_offered(s.next("tk-n"), s.task)
    # Addendum A1: the unproven draft of a closed thread stays live, and the lead is told once.
    assert s.live.read_text(encoding="utf-8") == TEXT
    s.scan()
    s.scan()
    told = [m for m in s.notices() if m.meta.get("srd_message_id") == s.task.id]
    assert len(told) == 1 and str(s.live) in told[0].meta.values() and TEXT not in told[0].body

