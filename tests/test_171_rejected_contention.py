import contextlib
import threading

from agenttalk.store import Store
from test_1069_tagged_reask import _team


def test_rejected_existing_file_does_not_block_plain_send(tmp_path, monkeypatch):
    store = _team(tmp_path)
    original = store.send(sender="lead", recipient="alpha", body="before")
    rejected = store.messages_dir / f"{original.id}.json"
    rejected.write_text("{broken", encoding="utf-8")

    entered = threading.Event()
    finished = threading.Event()
    scanned = []
    errors = []
    publication = Store._message_publication_lock
    retirement = Store._retirement_lock
    scan = Store._scan_messages_with_paths
    local = threading.local()

    @contextlib.contextmanager
    def watched_publication(self, **kwargs):
        with publication(self, **kwargs):
            local.locked = True
            if threading.current_thread().name == "first":
                entered.set()
            try:
                yield
            finally:
                local.locked = False

    @contextlib.contextmanager
    def short_retirement(self, **kwargs):
        if threading.current_thread().name == "second":
            kwargs["timeout"] = 2.0
        with retirement(self, **kwargs):
            yield

    def watched_scan(self, **kwargs):
        paths = kwargs.get("paths")
        if getattr(local, "locked", False) and paths is not None and rejected in paths:
            scanned.append(rejected)
            if threading.current_thread().name == "first":
                finished.wait(8)
        return scan(self, **kwargs)

    monkeypatch.setattr(Store, "_message_publication_lock", watched_publication)
    monkeypatch.setattr(Store, "_retirement_lock", short_retirement)
    monkeypatch.setattr(Store, "_scan_messages_with_paths", watched_scan)

    def send_task():
        try:
            store.send(sender="lead", recipient="alpha", kind="task", body="task", meta={"request_id": "task-171"})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    first = threading.Thread(target=send_task, name="first")
    first.start()
    try:
        assert entered.wait(8), "first send did not enter the publication lock"
        threading.current_thread().name = "second"
        try:
            store.send(sender="lead", recipient="alpha", body="plain")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            threading.current_thread().name = "MainThread"
    finally:
        finished.set()
        first.join(8)
    assert not first.is_alive()
    assert not errors, errors
    assert not scanned
    assert sorted(m.body for m in store.valid_messages()) == ["plain", "task"]


def test_missing_order_uses_snapshot_without_full_locked_read(tmp_path, monkeypatch):
    store = _team(tmp_path)
    original = store.send(sender="lead", recipient="alpha", body="before")
    store._message_publication_order_path.unlink()
    store._message_publication_order_anchor_path.unlink()
    locked = False
    locked_reads = []
    publication = Store._message_publication_lock
    read = Store.valid_messages

    @contextlib.contextmanager
    def watched_publication(self, **kwargs):
        nonlocal locked
        with publication(self, **kwargs):
            locked = True
            try:
                yield
            finally:
                locked = False

    def watched_read(self):
        if locked:
            locked_reads.append(True)
        return read(self)

    monkeypatch.setattr(Store, "_message_publication_lock", watched_publication)
    monkeypatch.setattr(Store, "valid_messages", watched_read)
    sent = store.send(sender="lead", recipient="alpha", body="after")
    assert not locked_reads
    assert [m.id for m in store.publication_ordered_messages()] == [original.id, sent.id]
