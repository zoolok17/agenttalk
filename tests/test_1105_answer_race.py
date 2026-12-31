"""#1105: one thing changes while a typed answer is being sent; the outcome stays what it was before the change.

For a task answer and a review result, something changes at each point between the first read of the history and the
publication lock. The outcome (the refusal or the warning, what is stored, how many messages, and what a new try
does) was recorded from the code before #1105, in ``1105_answer_race_today.json``. ``RECORD_1105=1`` writes it again.
"""

import json
import logging
import os
import re
from pathlib import Path

import pytest

from agenttalk import barrier_advice, signing
from agenttalk import store as store_mod
from agenttalk.store import Store
from test_1069_tagged_reask import _team

RECORDED = Path(__file__).with_name("1105_answer_race_today.json")
# Keep the full warning check without copying the recovery steps into every recorded race.
RECOVERY = ("Each damaged file may be a withdrawal (rescind), of this request or of another one: "
            "look into each, or ask the senders. "
            + barrier_advice.damaged_barrier_steps("leave new requests to the lead").replace("\n", " "))
KINDS = {"task-response": ("task", "build", "done"), "review-result": ("review-request", "read", "needs-info")}
POINTS = ("before_first_read", "after_first_read", "after_own_read", "before_lock")
CHANGES = (
    "nothing", "withdrawn", "answered_twice", "asked_again", "linked_note", "work_tags_changed",
    "new_broken_file", "opener_replaced_by_broken", "opener_deleted", "new_note_unreadable",
    "old_note_unreadable", "opener_unreadable", "withdrawal_unreadable", "lead_removed", "sender_removed",
    "bystander_removed", "settings_broken", "signing_turned_on", "signing_key_lost", "listing_fails",
)
_ID = re.compile(r"\d{8}-\d{6}-\d{6}-[A-Za-z0-9]{4}")
_TS = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+(Z|\+00:00)")


class World:
    """A store with one open request, and the one change that happens while the answer to it is sent."""

    def __init__(self, tmp_path, monkeypatch, kind, change):
        self.kind, self.change, self.tmp = kind, change, tmp_path
        self.locked, self.listing_broken, self.warnings = set(), False, []
        self.busy, self.done, self.applied = False, False, False
        self.key_file = tmp_path / "signing.key"
        monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(self.key_file))
        self.store = _team(tmp_path / "project")
        if change == "signing_key_lost":
            signing.init_key(self.store.project_id())
        opener_kind, stage, self.status = KINDS[kind]
        self.opener = self.store.send(
            sender="lead", recipient="alpha", kind=opener_kind, body="please",
            meta={"request_id": "rq-1", "work_item": "item-a", "stage": stage})
        self.old_note = self.store.send(sender="lead", recipient="beta", body="unrelated")
        read_text, iterdir, warn = Path.read_text, Path.iterdir, store_mod._write_waiting_warning

        def guarded_read(path, *args, **kwargs):
            if path in self.locked:
                raise PermissionError(13, "held by another program", str(path))
            return read_text(path, *args, **kwargs)

        def guarded_iterdir(path):
            if self.listing_broken and path == self.store.messages_dir:
                raise OSError(5, "the folder cannot be listed", str(path))
            return iterdir(path)

        def heard(text):
            self.warnings.append(self.plain(text).replace(RECOVERY, "<recovery>"))
            return warn(text)

        monkeypatch.setattr(Path, "read_text", guarded_read)
        monkeypatch.setattr(Path, "iterdir", guarded_iterdir)
        monkeypatch.setattr(store_mod, "_write_waiting_warning", heard)

    def plain(self, text):
        text = str(text).replace("\\\\", "/").replace("\\", "/")
        text = text.replace(str(self.tmp).replace("\\", "/"), "<tmp>")
        return _TS.sub("<time>", _ID.sub("<id>", text))

    def files(self):
        return set(os.listdir(self.store.messages_dir))

    def answer(self, body="answer", **kwargs):
        return self.store.send(
            sender="alpha", recipient="lead", kind=self.kind, body=body,
            meta={"request_id": "rq-1", "in_reply_to": self.opener.id, "status": self.status}, **kwargs)

    def _rewrite(self, message, text):
        path = self.store.messages_dir / f"{message.id}.json"
        fresh = self.tmp / "replacement.tmp"
        fresh.write_text(text, encoding="utf-8")
        os.replace(fresh, path)

    def _edit_config(self, gone):
        path = self.store.config_path
        config = json.loads(path.read_bytes())
        config["agents"] = [name for name in config["agents"] if name != gone]
        config.get("roles", {}).pop(gone, None)
        path.write_text(json.dumps(config, indent=1), encoding="utf-8")

    def apply(self):
        """Make the change, once; what it writes itself is remembered and never counted as the answer's."""
        if self.busy or self.done:
            return
        self.busy = self.done = True
        before = self.files()
        send, store, opener = self.store.send, self.store, self.opener
        path = store.messages_dir / f"{opener.id}.json"
        withdraw = {"sender": "lead", "recipient": "alpha", "kind": "rescind", "body": "stop",
                    "meta": {"request_id": "rq-1", "target_msg_id": opener.id}}
        change = self.change
        if change == "withdrawn":
            send(**withdraw)
        elif change == "answered_twice":
            self.answer("another answer")
        elif change == "asked_again":
            # The store refuses to send this itself, so it arrives as a file, as from a second writer.
            data = json.loads(path.read_bytes())
            data.update(id=store_mod._new_id(), body="again")
            (store.messages_dir / f"{data['id']}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        elif change == "linked_note":
            send(sender="lead", recipient="alpha", body="more evidence",
                 meta={"request_id": "rq-1", "in_reply_to": opener.id})
        elif change == "work_tags_changed":
            data = json.loads(path.read_bytes())
            data["meta"]["work_item"] = "item-b"
            self._rewrite(opener, json.dumps(data, indent=2))
        elif change == "new_broken_file":
            (store.messages_dir / "29990101-000000-000000-zzzz.json").write_text("{broken", encoding="utf-8")
        elif change == "opener_replaced_by_broken":
            self._rewrite(opener, "{broken")
        elif change == "opener_deleted":
            path.unlink()
        elif change == "new_note_unreadable":
            note = send(sender="lead", recipient="beta", body="new")
            self.locked.add(store.messages_dir / f"{note.id}.json")
        elif change == "old_note_unreadable":
            self.locked.add(store.messages_dir / f"{self.old_note.id}.json")
        elif change == "opener_unreadable":
            self.locked.add(path)
        elif change == "withdrawal_unreadable":
            stop = send(**withdraw)
            self.locked.add(store.messages_dir / f"{stop.id}.json")
        elif change.endswith("_removed"):
            self._edit_config({"lead_removed": "lead", "sender_removed": "alpha", "bystander_removed": "beta"}[change])
        elif change == "settings_broken":
            store.config_path.write_text("{", encoding="utf-8")
        elif change == "signing_turned_on":
            signing.init_key(store.project_id())
        elif change == "signing_key_lost":
            self.key_file.unlink()
        elif change == "listing_fails":
            self.listing_broken = True
        self.by_change = self.files() - before
        self.busy, self.applied = False, True

    def attempt(self, **kwargs):
        """One try to send the answer, and everything a person could tell about it."""
        self.warnings.clear()
        listing, self.listing_broken = self.listing_broken, False
        before = self.files()
        self.listing_broken = listing
        try:
            self.answer(**kwargs)
            result = "sent"
        except Exception as exc:  # noqa: BLE001 - whatever it raises is part of the outcome
            result = f"{type(exc).__name__}: {self.plain(exc)}"
        listing, self.listing_broken = self.listing_broken, False
        stored = []
        for name in sorted(self.files() - before - getattr(self, "by_change", set())):
            data = json.loads((self.store.messages_dir / name).read_bytes())
            # What a signature holds differs from run to run; that there is one does not.
            signature = {"signature", "signature_version", "signature_alg", "key_id", "signed_at"}
            meta = {key: value for key, value in data["meta"].items() if key not in signature | {"in_reply_to"}}
            stored.append([data["kind"], data["body"], meta, "signed" if "signature" in data["meta"] else "unsigned"])
        self.listing_broken = listing
        return {"result": result, "warnings": list(self.warnings), "stored": stored}


def outcome(tmp_path, monkeypatch, caplog, kind, change, point):
    world = World(tmp_path, monkeypatch, kind, change)
    valid_messages, send_lock = Store.valid_messages, Store._send_lock
    armed = {"on": False}

    def watched_valid_messages(self):
        if armed["on"] and point == "before_first_read":
            world.apply()
        result = valid_messages(self)
        if armed["on"] and point == "after_first_read":
            world.apply()
        return result

    def watched_send_lock(self, **kwargs):
        if armed["on"] and point == "before_lock":
            world.apply()
        return send_lock(self, **kwargs)

    monkeypatch.setattr(Store, "valid_messages", watched_valid_messages)
    monkeypatch.setattr(Store, "_send_lock", watched_send_lock)
    caplog.set_level(logging.WARNING)
    armed["on"] = True
    first = world.attempt(**({"_on_history": lambda _history: world.apply()} if point == "after_own_read" else {}))
    armed["on"] = False
    assert world.applied, "the change did not happen: the point is not reached, or making it failed"
    again = world.attempt()
    logged = [world.plain(record.getMessage()) for record in caplog.records if record.levelno >= logging.WARNING]
    return {"first": first, "new try": again, "log": logged}


@pytest.fixture(scope="module")
def recorded():
    found = json.loads(RECORDED.read_text(encoding="utf-8")) if RECORDED.exists() else {}
    yield found
    if os.environ.get("RECORD_1105"):
        RECORDED.write_text(json.dumps(found, indent=1, sort_keys=True) + "\n", encoding="utf-8")


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("kind", KINDS)
def test_a_change_while_an_answer_is_sent_ends_as_before(
    tmp_path, monkeypatch, caplog, recorded, kind, change, point
):
    name = f"{kind} | {change} | {point}"
    got = outcome(tmp_path, monkeypatch, caplog, kind, change, point)
    assert len(got["first"]["stored"]) + len(got["new try"]["stored"]) <= 2
    assert len(got["first"]["stored"]) <= 1 and len(got["new try"]["stored"]) <= 1
    if os.environ.get("RECORD_1105"):
        recorded[name] = got
    else:
        assert got == recorded[name]
