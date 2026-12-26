"""The warning about a damaged file, on a plain reply after a question was asked back (#1165, #1136).

``lead`` sends a request to ``alpha``, ``alpha`` asks back, ``lead`` answers, and ``alpha`` replies with a plain
message. A file that could be ``lead``'s withdrawal must be named to ``alpha``; the reply is sent in every case."""

from __future__ import annotations

import json

import pytest

from agenttalk import cli
from agenttalk.store import Store

RID = "R"
AGENTS = ("lead", "alpha", "beta")
WARNING = "agenttalk: warning: answer was sent; "
# what was said -> whether the damaged file is named, when it can be lead's withdrawal
STORIES = {
    "question, asked back once, by the number": True,
    "question, asked back once, by the message id": True,
    "question, asked back twice, by the number": True,
    "question, asked back twice, by the message id": True,
    "question, asked back with send (no reply link)": True,
    "question, a proposal sent back": True,
    "task, asked back once, a progress note": True,
    "group question of two, asked back once": True,
    "question, asked back and already answered, a reply to thanks": True,
    "question, not asked back, a reply to a note of the asker": False,
    "alpha's own question, a reply to the answer": False,
}
# the damaged file -> whether it can be lead's withdrawal
DAMAGE = {
    "unreadable file after the request": True,
    "unreadable file before the request": False,
    "rescind without a number, from the asker": True,
    "rescind without a number, from a third agent": False,
}


def _run(store: Store, *argv: str) -> None:
    assert cli.main(["--root", str(store.root), *argv]) == 0


def _read(store: Store) -> None:
    for who in AGENTS:
        store.set_cursor(who, store.valid_messages()[-1].id)


def _send(store: Store, sender: str, recipient: str, kind: str = "message", rid: str = RID, **meta) -> str:
    sent = store.send(sender=sender, recipient=recipient, kind=kind, body="x", meta={"request_id": rid, **meta})
    _read(store)
    return sent.id


def _reply(store: Store, who: str, *argv: str) -> str:
    _run(store, "reply", "--from", who, *argv, "-m", f"from {who}", "--quiet")
    sent = store.valid_messages()[-1].id
    _read(store)
    return sent


def _damage(store: Store, how: str) -> str:
    """Put one damaged file into the store now; its name."""
    sender = "beta" if "third agent" in how else "lead"
    kind = "rescind" if how.startswith("rescind") else "note"
    sent = _send(store, sender, "alpha", kind, rid="unrelated")
    path = store.messages_dir / f"{sent}.json"
    if kind == "rescind":
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["meta"]["request_id"]
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        path.write_text("{broken", encoding="utf-8")
    return path.name


def play(store: Store, story: str, damage: str) -> tuple[str, list[str]]:
    """Make the conversation up to alpha's last reply; return the damaged file's name and that reply's arguments."""
    store.init(list(AGENTS))
    store.set_role("lead", "lead")
    store.set_group("pair", ["alpha", "beta"])
    early = _damage(store, damage) if "before" in damage else None
    target = ["--to-request", RID]
    if story.startswith("alpha's own"):
        _send(store, "alpha", "lead", "question")
        target = ["--to-id", _reply(store, "lead", "--to-request", RID)]
    else:
        if story.startswith("group"):
            _run(store, "broadcast", "--from", "lead", "--to-group", "pair", "--kind", "question",
                 "--meta", f"request_id={RID}", "-m", "Which size?", "--quiet")
            _read(store)
            _reply(store, "beta", "--to-request", RID)
        else:
            _send(store, "lead", "alpha", story.split(",")[0])
        if "not asked back" in story:
            target = ["--to-id", _send(store, "lead", "alpha")]
        else:
            for _ in range(2 if "twice" in story else 1):
                if "no reply link" in story:
                    _send(store, "alpha", "lead", "question")
                elif "proposal" in story:
                    opener = store.valid_messages()[0].id
                    _send(store, "alpha", "lead", "proposal", in_reply_to=opener)
                else:
                    _reply(store, "alpha", "--to-request", RID, "--kind", "question")
                if "proposal" in story:
                    answer = _reply(store, "lead", "--to-request", RID, "--kind", "proposal-response",
                                    "--meta", "status=rejected")
                else:
                    answer = _reply(store, "lead", "--to-request", RID)
            if "by the message id" in story:
                target = ["--to-id", answer]
            if "already answered" in story:
                _reply(store, "alpha", "--to-request", RID)
                target = ["--to-id", _send(store, "lead", "alpha")]
    return early or _damage(store, damage), target


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("story", STORIES)
def test_the_reply_is_sent_and_names_a_possible_withdrawal(tmp_path, capsys, story, damage):
    store = Store(tmp_path)
    name, target = play(store, story, damage)
    before = len(store.valid_messages())
    capsys.readouterr()

    _run(store, "reply", "--from", "alpha", *target, "-m", "the last answer", "--quiet")

    warned = [line for line in capsys.readouterr().err.splitlines() if line.startswith(WARNING)]
    assert len(store.valid_messages()) == before + 1
    if STORIES[story] and DAMAGE[damage]:
        assert len(warned) == 1 and name in warned[0], warned
    else:
        assert not warned, warned
