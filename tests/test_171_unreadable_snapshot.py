from pathlib import Path

import pytest
from agenttalk.tagged_reask import TaggedReaskRefused

from test_1069_tagged_reask import _team
from test_171x1069 import _answer, _opener, _reask


def _fail_early_read(store, monkeypatch, target):
    original_valid = store.valid_messages
    original_read = Path.read_text
    injected = []

    def valid_messages():
        def read_text(path, *args, **kwargs):
            if path == target:
                injected.append(path)
                raise PermissionError("injected temporary read error")
            return original_read(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_text", read_text)
            result = original_valid()
        monkeypatch.setattr(store, "valid_messages", original_valid)
        return result

    monkeypatch.setattr(store, "valid_messages", valid_messages)
    return injected


def test_temporarily_unreadable_answer_still_refuses_reask(tmp_path, monkeypatch):
    store = _team(tmp_path)
    opener = _opener(store)
    answer = _answer(store, opener)
    before = {p.name for p in store.messages_dir.glob("*.json")}
    injected = _fail_early_read(store, monkeypatch, store.messages_dir / f"{answer.id}.json")
    with pytest.raises(TaggedReaskRefused, match="fresh request id"):
        _reask(store)
    assert len(injected) == 1
    assert {p.name for p in store.messages_dir.glob("*.json")} == before


def test_temporarily_unreadable_old_message_keeps_publication_order(tmp_path, monkeypatch):
    store = _team(tmp_path)
    old = [store.send(sender="lead", recipient="alpha", body=f"old{i}") for i in range(3)]
    store._message_publication_order_path.unlink()
    store._message_publication_order_anchor_path.unlink()
    injected = _fail_early_read(store, monkeypatch, store.messages_dir / f"{old[0].id}.json")
    store.send(sender="lead", recipient="alpha", body="new")
    assert len(injected) == 1
    assert [m.body for m in store.publication_ordered_messages()] == ["old0", "old1", "old2", "new"]
