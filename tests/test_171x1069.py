import pytest

from agenttalk.tagged_reask import TaggedReaskRefused
from test_1069_tagged_reask import RID, _team


def test_task_does_not_full_scan_under_publication_lock(tmp_path, monkeypatch):
    store = _team(tmp_path)
    locked = False
    full_scans = []
    original_lock = store._message_publication_lock
    original_scan = store._scan_messages_with_paths
    from contextlib import contextmanager

    @contextmanager
    def lock():
        nonlocal locked
        with original_lock():
            locked = True
            try:
                yield
            finally:
                locked = False

    def scan(*args, **kwargs):
        if locked and kwargs.get("paths") is None:
            full_scans.append(True)
        return original_scan(*args, **kwargs)

    monkeypatch.setattr(store, "_message_publication_lock", lock)
    monkeypatch.setattr(store, "_scan_messages_with_paths", scan)
    store.send(
        sender="lead", recipient="alpha", kind="task", body="work", meta={"request_id": RID, "epoch_at_send": None}
    )
    assert not full_scans


def _opener(store):
    return store.send(
        sender="lead",
        recipient="alpha",
        kind="task",
        body="work",
        meta={"request_id": RID, "work_item": "issue-1069", "stage": "build"},
    )


def _answer(store, opener, **kwargs):
    return store.send(
        sender="alpha",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": RID, "in_reply_to": opener.id, "status": "done"},
        **kwargs,
    )


def _window(store, monkeypatch, action):
    original = store.valid_messages
    fired = False

    def wrapped():
        nonlocal fired
        result = original()
        if not fired:
            fired = True
            action()
        return result

    monkeypatch.setattr(store, "valid_messages", wrapped)


def _reask(store):
    return store.send(
        sender="lead", recipient="alpha", kind="task", body="again", meta={"request_id": RID, "epoch_at_send": None}
    )


def test_answer_in_window_is_refused(tmp_path, monkeypatch):
    import pytest
    from agenttalk.store import Store

    store = _team(tmp_path)
    opener = _opener(store)
    writer = Store(tmp_path)
    order = []

    def answer():
        _answer(writer, opener)
        order.extend(message.id for message in writer.publication_ordered_messages())

    _window(store, monkeypatch, answer)
    with pytest.raises(TaggedReaskRefused, match="fresh request id"):
        _reask(store)
    assert len(writer.valid_messages()) == 2
    assert [message.id for message in writer.publication_ordered_messages()] == order


def test_lower_id_answer_in_window_is_refused(tmp_path, monkeypatch):
    import json
    import pytest
    from agenttalk import store as store_mod
    from agenttalk.store import Store

    store = _team(tmp_path)
    opener = _opener(store)
    old_id = store_mod._new_id
    lower_id = old_id()
    monkeypatch.setattr(store_mod, "_new_id", lambda: "99991231-235959-999999-AAAA")
    store.send(sender="lead", recipient="alpha", body="later", meta={"epoch_at_send": None})
    monkeypatch.setattr(store_mod, "_new_id", old_id)
    writer = Store(tmp_path)
    published = []

    def old_writer():
        message = store_mod.Message(
            id=lower_id,
            ts=store_mod._now_iso(),
            sender="alpha",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={
                "request_id": RID,
                "in_reply_to": opener.id,
                "status": "done",
                "work_item": "issue-1069",
                "stage": "build",
            },
        )
        (writer.messages_dir / f"{message.id}.json").write_text(json.dumps(message.to_dict()), encoding="utf-8")
        published.append(message)

    _window(store, monkeypatch, old_writer)
    with pytest.raises(TaggedReaskRefused, match="fresh request id"):
        _reask(store)
    assert published[0].id < "99991231-235959-999999-AAAA"
    assert len(writer.valid_messages()) == 3


def test_compacted_answer_in_window_allows_send(tmp_path, monkeypatch):
    from agenttalk.store import Store

    store = _team(tmp_path)
    opener = _opener(store)
    _answer(store, opener)
    writer = Store(tmp_path)
    _window(store, monkeypatch, lambda: writer.archive_messages_batched(lambda: "z"))
    _reask(store)
    assert len(writer.valid_messages()) == 1


def test_reset_in_window_refuses_prepared_message(tmp_path, monkeypatch):
    import pytest
    from agenttalk import store as store_mod
    from agenttalk.store import PreparedMessageRefused, Store

    store = _team(tmp_path)
    opener = _opener(store)
    _answer(store, opener)
    writer = Store(tmp_path)
    write = store_mod._write_text_exclusive

    def reset_after_prepare(path, payload):
        identity = write(path, payload)
        if path.parent == store.messages_dir and path.suffix == ".pending":
            writer.reset()
        return identity

    monkeypatch.setattr(store_mod, "_write_text_exclusive", reset_after_prepare)
    with pytest.raises(PreparedMessageRefused):
        _reask(store)
    assert not writer.valid_messages()


def test_unsigned_answer_in_window_is_ignored(tmp_path, monkeypatch):
    import pytest
    from agenttalk import signing, work_tags
    from agenttalk.store import Store

    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path / "test.key"))
    store = _team(tmp_path)
    signing.init_key(store.project_id())
    opener = _opener(store)
    writer = Store(tmp_path)
    _window(store, monkeypatch, lambda: _answer(writer, opener, sign=False))
    with pytest.raises(work_tags.AmbiguousOpenersRefused):
        _reask(store)
    assert [message.id for message in writer.valid_messages()] == [opener.id]


@pytest.mark.parametrize("damage", [b"\xff", b"{"])
def test_invalid_file_in_window_still_refuses_ambiguous_reask(tmp_path, monkeypatch, damage):
    import pytest
    from agenttalk import work_tags
    from agenttalk.store import Store

    store = _team(tmp_path)
    _opener(store)
    writer = Store(tmp_path)
    before = set(writer.messages_dir.glob("*.json"))
    damaged = writer.messages_dir / "damage.json"
    _window(store, monkeypatch, lambda: damaged.write_bytes(damage))
    with pytest.raises(work_tags.AmbiguousOpenersRefused):
        _reask(store)
    assert set(writer.messages_dir.glob("*.json")) == before | {damaged}


def test_requeue_answer_in_window_refused_without_claim(tmp_path, monkeypatch):
    import pytest
    from agenttalk.store import Store
    from test_dead_letter import _dead_payload, _requeue_store

    store = _requeue_store(tmp_path, monkeypatch, False)
    task = store.send(
        sender="lead",
        recipient="beta",
        kind="task",
        body="work",
        meta={"request_id": RID, "work_item": "issue-1069", "stage": "build"},
    )
    _dead_payload(store, task)
    writer = Store(store.root)

    def answer():
        writer.send(
            sender="beta",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": RID, "in_reply_to": task.id, "status": "done"},
        )

    _window(store, monkeypatch, answer)
    with pytest.raises(TaggedReaskRefused, match="fresh request id"):
        store.send(
            sender="lead",
            recipient="beta",
            kind="task",
            body="work",
            meta={"request_id": RID, "work_item": "issue-1069", "stage": "build", "epoch_at_send": None},
            _requeue_source=("beta", task.id),
        )
    assert store._read_requeue_state("beta", task.id) is None
