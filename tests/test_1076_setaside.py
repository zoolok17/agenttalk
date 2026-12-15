import os
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import pytest

from agenttalk import cli, reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import loop, unsent_drafts

from test_usage_park_loop import Clock

AGENT = "beta"
TEXT = "private refused partial answer"


def refusal_outcome():
    return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_POISON, summary="blocked by content policy")


class Scenario:
    def __init__(self, root):
        self.root = root
        self.store = Store(root)
        self.store.init(["lead", AGENT])
        self.store.set_role("lead", "lead")
        self.clock = Clock(1788900000)
        self.task = self.store.send(
            sender="lead", recipient=AGENT, kind="task", body="do X", meta={"request_id": "tk-m"}
        )
        self.live = reply_transport.reply_draft_path(self.store, AGENT, self.task.id)
        self.seen = []

    def run(self, drive, *, scoped=False, polls=1, generation="w1"):
        args = {"only_request_id": "tk-m", "max_wall": 30.0} if scoped else {"max_turns": 1}
        return loop.run_loop(self.store, AGENT, drive, clock=self.clock.now, now_iso=self.clock.iso,
                             sleep=lambda d: self.clock.sleep(d * 400), max_polls=polls,
                             wrapper_generation=generation, usage_limit_park=False, **args)

    def refuse(self, *, scoped=False):
        def drive(record):
            self.seen.append(record)
            self.live.write_text(TEXT, encoding="utf-8")
            return refusal_outcome()
        self.run(drive, scoped=scoped, polls=1)
        assert self.live.read_text(encoding="utf-8") == TEXT

    def skip(self):
        assert cli.main(["--root", str(self.root), "ack", "--for", AGENT, "--id", self.task.id]) == 0

    def next(self, rid):
        task = self.store.send(sender="lead", recipient=AGENT, kind="task", body="another", meta={"request_id": rid})
        seen = []
        self.run(lambda record: seen.append(record) or True, polls=30)
        assert seen and seen[-1]["id"] == task.id
        return seen[-1]

    def scan(self):
        return unsent_drafts.ReminderScan(self.store, AGENT).scan(current_id=None, wall=self.clock.now(), monotonic=0)

    def notices(self):
        return [m for m in self.store.messages_for("lead") if m.subject == "stray reply draft notice"]


def not_offered(record, task):
    assert (record.get("unsent_task_draft") or {}).get("task_id") != task.id, "refused draft was offered"


def test_t1_repro(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    s.skip()
    not_offered(s.next("tk-n"), s.task)


def test_t1b_cleanup_across_two_following_tasks(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    s.skip()
    second = s.next("tk-n")
    third = s.next("tk-o")
    not_offered(second, s.task)
    not_offered(third, s.task)
    assert s.store.attempt_record(AGENT, s.task.id) is None


def test_t2_scoped_refusal_and_scoped_cleanup(tmp_path):
    s = Scenario(tmp_path)
    s.refuse(scoped=True)
    s.skip()
    s.run(lambda record: True, scoped=True)
    not_offered(s.next("tk-n"), s.task)


def test_t7_failed_refusal_record_only_reaches_the_lead(tmp_path):
    s = Scenario(tmp_path)
    with mock.patch.object(s.store, "record_attempt_result", side_effect=OSError("cannot record refusal")):
        with pytest.raises(OSError):
            s.refuse()
    s.skip()
    not_offered(s.next("tk-n"), s.task)  # no seat stop: the next task runs
    assert s.live.read_text(encoding="utf-8") == TEXT
    s.scan()
    assert any(str(s.live) in m.meta.values() and TEXT not in m.body for m in s.notices()), "the lead was not told"


def test_t7_scoped_refusal_without_record_only_reaches_the_lead(tmp_path):
    s = Scenario(tmp_path)
    s.refuse(scoped=True)
    assert s.store.attempt_record(AGENT, s.task.id) is None
    s.skip()
    not_offered(s.next("tk-n"), s.task)
    assert s.live.read_text(encoding="utf-8") == TEXT
    s.scan()
    assert any(str(s.live) in m.meta.values() and TEXT not in m.body for m in s.notices())


def test_t9_changed_draft_survives_clear_and_is_offered(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    s.clock.sleep(61)
    def successful_turn(record):
        s.live.write_text("later successful turn, unsent", encoding="utf-8")
        return True
    # Simulate a clean turn whose draft publication was refused: it stays unsent.
    with mock.patch.object(loop, "_deliver_reply_draft", return_value="reply_refused"):
        assert s.run(successful_turn, polls=30, generation="w2") == 1
    assert s.live.read_text(encoding="utf-8") == "later successful turn, unsent"
    assert s.store.attempt_record(AGENT, s.task.id) is None
    assert (s.next("tk-n").get("unsent_task_draft") or {}).get("task_id") == s.task.id


def test_t10_ordinary_unsent_is_still_offered(tmp_path):
    s = Scenario(tmp_path)

    def good_turn(record):
        s.live.write_text("ordinary unsent draft", encoding="utf-8")
        return True

    with mock.patch.object(loop, "_deliver_reply_draft", return_value="reply_refused"):
        s.run(good_turn)
    assert (s.next("tk-n").get("unsent_task_draft") or {}).get("task_id") == s.task.id


def test_t11_refused_draft_is_not_interrupted_progress(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    record = {"id": s.task.id, "kind": "task", "from": "lead", "meta": {"request_id": "tk-m"},
              "interrupted_redelivery": {"kind": "turn_watchdog"}}
    result = loop._with_reply_draft(s.store, AGENT, record)
    assert not s.live.with_suffix(".interrupted.md").exists(), "refused draft preserved as interrupted progress"
    assert "interrupted_redelivery" not in result
    kept = list(s.live.parent.glob(f"{s.task.id}.set-aside-unproven-leftover-*.bad"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == TEXT


def test_t12_set_aside_notice_once_has_path_not_content(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    s.clock.sleep(61)
    s.run(lambda record: True, polls=30, generation="w2")  # the retry start sets the refused leftover aside
    s.scan()
    s.scan()
    kept = sorted(s.live.parent.glob(f"{s.task.id}.set-aside-*.bad"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == TEXT
    notices = [m for m in s.store.messages_for("lead") if "draft set aside" in m.subject]
    assert len(notices) == 1, "the set-aside draft was not reported once"
    assert str(kept[0]) in notices[0].meta.values()
    assert TEXT not in str(notices[0].meta) + notices[0].body


def test_h1_close_held_request_never_offers(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    assert cli.main(["--root", str(tmp_path), "ack", "--for", AGENT, "--to-request", "tk-m"]) == 0
    s.skip()
    not_offered(s.next("tk-n"), s.task)


@pytest.mark.parametrize("bad", ["oserror", "utf8"])
def test_h2_unreadable_threadstate_fails_closed(tmp_path, bad):
    s = Scenario(tmp_path)
    s.live.parent.mkdir(parents=True, exist_ok=True)
    s.live.write_text("ordinary draft", encoding="utf-8")
    path = s.store.state_dir / f"{AGENT}.threadstate.json"
    path.write_bytes(b"\xff" if bad == "utf8" else b"{}")
    old_os_open = os.open
    def os_open(p, *args, **kwargs):
        if Path(p) == path:
            raise OSError("unreadable thread state")
        return old_os_open(p, *args, **kwargs)
    with ExitStack() as stack:
        if bad == "oserror":
            stack.enter_context(mock.patch.object(os, "open", os_open))
        _, candidates = s.scan()
        assert not candidates


BAD_LEDGERS = {"torn": b'{"messages": {"x', "empty": b"", "utf8": b"\xff\xfe{", "oserror": None}




def notices_about(s, subject):
    return [m for m in s.store.messages_for("lead") if m.subject == subject]


def test_r2_identical_later_good_scoped_draft_is_its_own_output(tmp_path):
    s = Scenario(tmp_path)
    s.refuse(scoped=True)
    def good_turn(record):
        s.live.write_text(TEXT, encoding="utf-8")   # the later good turn writes exactly the refused bytes
        return True
    with mock.patch.object(loop, "_deliver_reply_draft", return_value="reply_refused"):
        s.run(good_turn, scoped=True, polls=30, generation="w2")
    kept = sorted(s.live.parent.glob(f"{s.task.id}.set-aside-*.bad"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == TEXT, "the refused bytes were not kept"
    s.skip()
    offer = s.next("tk-n").get("unsent_task_draft") or {}
    assert offer.get("task_id") == s.task.id, "the good turn's own draft was not offered"




def test_p1b_a_new_record_for_the_same_task_does_not_prove_the_draft(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    s.store._attempts_path(AGENT).write_bytes(BAD_LEDGERS["torn"])
    s.store.record_attempt_start(  # the same task starts again: the torn ledger is set aside, a new record is made
        AGENT, {"id": s.task.id, "kind": "task"}, attempt_id="b" * 12, at="2026-12-11T00:00:00Z"
    )
    assert s.live.read_text(encoding="utf-8") == TEXT
    s.skip()  # ... and is skipped before it writes a new draft
    not_offered(s.next("tk-n"), s.task)
    warnings, _ = s.scan()
    assert f"stray_reply_draft:{s.task.id}" in warnings, "the withheld draft is not reported"
    assert s.notices(), "the lead was not told about the withheld draft"




def test_one_refused_draft_has_one_notice_across_scan_and_retry(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    s.scan()
    s.clock.sleep(61)
    s.run(lambda record: True, polls=30, generation="w2")
    s.scan()
    loop._notify_set_aside_drafts(s.store, AGENT)
    kept = list(s.live.parent.glob(f"{s.task.id}.set-aside-*.bad"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == TEXT
    notices = [m for m in s.store.messages_for("lead")
               if m.subject in {"stray reply draft notice", "draft set aside"}]
    assert len(notices) == 1
    assert f"{s.task.id}.set-aside-*.bad" in notices[0].body


def test_changed_draft_gets_its_own_set_aside_notice(tmp_path):
    s = Scenario(tmp_path)
    s.refuse()
    s.scan()
    s.live.write_text("different private draft", encoding="utf-8")
    s.clock.sleep(61)
    s.run(lambda record: True, polls=30, generation="w2")
    loop._notify_set_aside_drafts(s.store, AGENT)
    kept = list(s.live.parent.glob(f"{s.task.id}.set-aside-*.bad"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8") == "different private draft"
    notices = [m for m in s.store.messages_for("lead")
               if m.subject in {"stray reply draft notice", "draft set aside"}]
    assert len(notices) == 2
    assert str(kept[0]) in notices[1].meta.values()

