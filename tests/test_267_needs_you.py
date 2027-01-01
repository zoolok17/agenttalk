"""#267: say at the top how much is a question to the person; an unknown age is not the oldest."""
from __future__ import annotations

import hashlib
from pathlib import Path

from agenttalk import attention as A
from agenttalk import cli, web
from agenttalk.store import Store
from agenttalk.wrapper import recv_api


def _question(rid: str, **meta) -> dict:
    return {"request_id": rid, "question_id": "q-" + rid, "subject": rid, "sender": "beta",
            "age_seconds": 5.0, "meta": {"needs_operator": "true", **meta}}


def test_counts_tell_questions_from_notices_failures_and_holds() -> None:
    items = A.dead_letter_items([{"agent": "beta", "message_id": "m1"},
                                 {"agent": "beta", "message_id": "m1.second"}])  # a second failed copy
    items += A.config_blocked_items([{"agent": "beta", "summary": "exec denied"}])
    items += A.needs_operator_items([
        _question("ask"),
        _question("first-copy", dead_letter="true", dl_msg_id="m1"),
        _question("second-copy", dead_letter="true", dl_msg_id="m1.second"),
        _question("still-failing", dead_letter="true", dl_msg_id="m2"),   # not on the list yet
        _question("held", dead_letter="true", config_blocked="true", dl_msg_id="m3"),
        _question("unclear", dead_letter="maybe"),                        # the records do not tell
    ])

    counts = A.kind_counts(items)

    assert (counts["questions"], counts["failed"], counts["held"]) == (2, 3, 1)
    assert counts["line"] == "Questions waiting for an answer: 2. Failed messages: 3. Held agents: 1."


def test_unknown_age_stands_behind_every_known_age_of_its_tier() -> None:
    tier = {"state": "active", "priority": "high"}
    ordered = A.sort_items([tier | {"item_id": "a-unknown", "age_unknown": True, "age_seconds": 0.0},
                            tier | {"item_id": "new", "age_seconds": 1.0},
                            tier | {"item_id": "old", "age_seconds": 500000.0},
                            {"state": "active", "priority": "normal", "item_id": "lower", "age_seconds": 9e9}])
    assert [it["item_id"] for it in ordered] == ["old", "new", "a-unknown", "lower"]


def _project(tmp_path: Path) -> Store:
    s = Store(tmp_path)
    s.init(["beta", "claude"])
    s.set_operator_facing("claude")
    message = s.send(sender="claude", recipient="beta", body="poison", kind="message", meta={})
    s.dead_letter("beta", recv_api.next_record(s, "beta"), reason="deterministic",
                  failure_class="poison_eligible", at="2026-07-02T00:00:00Z")
    assert cli._dead_letter_notifier(s, "beta")(
        {"msg_id": message.id, "agent": "beta", "from": "claude", "kind": "message", "attempts": 3,
         "failure_class": "poison_eligible"}, disposed=True)
    s.write_config_blocked_hold("beta", summary="exec denied")
    for failure, mid in (("config_blocked", "held-head"), ("poison_eligible", "still-failing")):
        assert cli._dead_letter_notifier(s, "beta")(
            {"msg_id": mid, "agent": "beta", "from": "claude", "kind": "message", "attempts": 2,
             "failure_class": failure}, disposed=False)
    (s.dead_letter_dir / "beta" / "damaged.json").write_text("{not json", encoding="utf-8")
    s.send(sender="beta", recipient="claude", kind="question", subject="Ship it?", body="Ship it?",
           meta={"needs_operator": "true", "request_id": "esc-ship"})
    return s


def _tree(root: Path) -> dict:
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob("*") if p.is_file()}


def test_both_views_say_the_same_list_everything_and_write_nothing(tmp_path, capsys) -> None:
    s = _project(tmp_path)
    line = "Questions waiting for an answer: 1. Failed messages: 3. Held agents: 1."
    before = _tree(s.dir)

    assert cli.main(["--root", str(tmp_path), "attention"]) == 0
    printed = capsys.readouterr().out
    payload = web.build_attention(web.RootDescriptor(store=s, label="p"))

    assert _tree(s.dir) == before
    assert line in printed and payload["summary_line"] == line
    # question, still-failing notice, hold, two failures: the other two notices are behind their cards already
    assert payload["active_count"] == 5 == len(payload["items"])
    assert sum(it.get("notice", False) for it in payload["items"]) == 1
    for shown in ("Ship it?", "dead-letter notice", "config-blocked hold: beta", "damaged"):
        assert shown in printed


def test_a_notice_whose_answer_could_not_be_sent_stays_on_the_list(tmp_path, monkeypatch) -> None:
    s = _project(tmp_path)
    mid = next(e["message_id"] for e in s.list_dead_letters("beta") if e["message_id"] != "damaged")
    send = Store.send

    def no_answer(self, *args, **kwargs):
        if kwargs.get("meta", {}).get("dead_letter_resolved") == "true":
            raise OSError("disk full")
        return send(self, *args, **kwargs)

    def listed() -> list:
        root = web.RootDescriptor(store=Store(tmp_path), label="p")
        return [it["title"] for it in web.build_attention(root)["items"]]

    assert not any(mid in title and "notice" in title for title in listed())
    before = sum("dead-letter notice" in title for title in listed())
    resolve = ["--root", str(tmp_path), "dead-letter", "resolve", "--agent", "beta", "--id", mid,
               "--reason", "x", "--from", "claude"]
    monkeypatch.setattr(Store, "send", no_answer)
    assert cli.main(resolve) == 0
    assert not any(title == f"dead-letter: beta/{mid}" for title in listed())
    assert sum("dead-letter notice" in title for title in listed()) == before + 1
    monkeypatch.setattr(Store, "send", send)
    assert cli.main(resolve) == 0  # repeating it sends the answer
    assert sum("dead-letter notice" in title for title in listed()) == before


def test_a_second_failed_copy_of_one_message_is_listed_beside_the_first(tmp_path) -> None:
    s = Store(tmp_path)
    s.init(["beta", "claude"])
    message = s.send(sender="claude", recipient="beta", body="poison", kind="message", meta={})
    record = recv_api.next_record(s, "beta")
    inbox = next(tmp_path.rglob(f"{message.id}*"))
    original = inbox.read_bytes()
    for _ in range(2):
        inbox.write_bytes(original)
        s.dead_letter("beta", record, reason="deterministic", failure_class="poison_eligible",
                      at="2026-07-02T00:00:00Z")
    payload = web.build_attention(web.RootDescriptor(store=s, label="p"))
    [card] = payload["items"]  # old failures of one agent are folded into one card; both stay counted and named
    assert payload["active_count"] == len({m["message_id"] for m in card["group"]["members"]}) == 2
    assert payload["summary_line"] == "Questions waiting for an answer: 0. Failed messages: 2. Held agents: 0."
