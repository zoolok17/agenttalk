"""#1105: a typed answer reads the history twice, and either read failing stops the send.

The first read is the one the work-tag check rests on; the second is made while the publication lock is held. A read
between the two, before the lock, is not made any more. The outcomes are those of 0.109.0.
"""

import contextlib

import pytest

from agenttalk.store import Store

ANSWERS = {"task-response": ("task", "done"), "review-result": ("review-request", "needs-info")}
TYPED = pytest.mark.parametrize("kind", ANSWERS)
CALLBACK = pytest.mark.parametrize("callback", [True, False], ids=["callback", "no-callback"])


def _send(tmp_path, monkeypatch, kind, callback, fail=None):
    """Answer one open request; ``fail`` names the read that raises once. Returns (published, error, reads)."""
    opener, status = ANSWERS[kind]
    store = Store(tmp_path)
    store.init(["lead", "alpha"])
    store.set_role("lead", "lead")
    store.write_health("alpha", {"state": "running", "agenttalk_version": "0.109.0"})
    store.send(sender="lead", recipient="alpha", kind=opener, body="please",
               meta={"request_id": "rq-1", "work_item": "item-a", "stage": "read"})
    before = len(list(store.messages_dir.glob("*.json")))
    reads, locked = [], []
    real_read, real_lock = Store.valid_messages, Store._message_publication_lock

    def read(self):
        reads.append("under the lock" if locked else "for the work-tag check")
        if reads[-1] == fail and reads.count(fail) == 1:
            raise OSError(5, "injected read error")
        return real_read(self)

    @contextlib.contextmanager
    def lock(self, **kwargs):
        with real_lock(self, **kwargs):
            locked.append(True)
            try:
                yield
            finally:
                locked.pop()

    monkeypatch.setattr(Store, "valid_messages", read)
    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    error = None
    try:
        store.send(sender="alpha", recipient="lead", kind=kind, body="answer",
                   meta={"request_id": "rq-1", "status": status},
                   **({"_on_history": lambda history: None} if callback else {}))
    except OSError as exc:
        error = str(exc)
    return len(list(store.messages_dir.glob("*.json"))) - before, error, reads


@CALLBACK
@TYPED
@pytest.mark.parametrize("fail", ["for the work-tag check", "under the lock"])
def test_one_failed_read_publishes_nothing(tmp_path, monkeypatch, kind, callback, fail):
    published, error, reads = _send(tmp_path, monkeypatch, kind, callback, fail)
    assert (published, error) == (0, "[Errno 5] injected read error")
    assert reads[-1] == fail and reads.count(fail) == 1, reads  # and it was not tried again


@CALLBACK
@TYPED
def test_the_second_read_before_the_lock_is_not_made_any_more(tmp_path, monkeypatch, kind, callback):
    published, error, reads = _send(tmp_path, monkeypatch, kind, callback)
    assert (published, error) == (1, None)
    assert reads == ["for the work-tag check", "under the lock"]


@CALLBACK
@TYPED
@pytest.mark.parametrize(("invalid", "reason"), [
    ({"assignee_model_vendors": {"alpha": "openai"}}, "publisher-owned"),
    ({"assignee_model_vendor": "openai"}, "publisher-owned"),
    ({"work_cycle": "invalid"}, "work_cycle must be a positive decimal integer"),
    ({"supersedes": "other"}, "supersedes belongs on a replacement dispatch"),
    # Two wrong fields: the first check in the old order still gives the refusal.
    ({"assignee_model_vendor": "openai", "work_cycle": "invalid"}, "publisher-owned"),
    ({"work_cycle": "invalid", "supersedes": "other"}, "work_cycle must be a positive decimal integer"),
])
def test_invalid_metadata_is_refused_before_a_failing_history_read(
    tmp_path, monkeypatch, kind, callback, invalid, reason,
):
    store = Store(tmp_path)
    store.init(["lead", "alpha"])
    reads = []

    def fail_read():
        reads.append(True)
        raise OSError("injected history read failure")

    monkeypatch.setattr(store, "valid_messages", fail_read)
    with pytest.raises(ValueError, match=reason):
        store.send(sender="alpha", recipient="lead", kind=kind, body="answer", meta=invalid,
                   **({"_on_history": lambda history: None} if callback else {}))
    assert not reads
    assert not list(store.messages_dir.glob("*.json"))
