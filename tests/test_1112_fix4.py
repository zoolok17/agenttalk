import json
import os
from contextlib import contextmanager

import pytest

from agenttalk import store as storage
from agenttalk.store import Store
from test_1069_tagged_reask import _team


@pytest.mark.parametrize("change", ["removed", "replaced"])
def test_overtaken_original_preparation_must_survive(tmp_path, monkeypatch, change):
    store = _team(tmp_path)
    other = Store(tmp_path)
    lock = store._retirement_lock
    real_write = storage._write_text_exclusive
    original = []
    own_writes = []
    foreign_identity = []
    foreign_bytes = b"another writer owns this file"

    def observed(path, payload):
        if json.loads(payload).get("body") == "first":
            original.append(path)
            own_writes.append(path)
        return real_write(path, payload)

    @contextmanager
    def overtaken():
        other.send(sender="lead", recipient="alpha", body="second")
        path = original[0]
        if change == "removed":
            path.unlink()
        else:
            foreign = tmp_path / "foreign"
            foreign.write_bytes(foreign_bytes)
            identity = foreign.stat()
            os.replace(foreign, path)
            foreign_identity.append((identity.st_dev, identity.st_ino))
        with lock():
            yield

    monkeypatch.setattr(storage, "_write_text_exclusive", observed)
    monkeypatch.setattr(store, "_retirement_lock", overtaken)
    with pytest.raises(storage.PreparedMessageRefused, match="The store may have been reset"):
        store.send(sender="lead", recipient="alpha", body="first")
    assert [m.body for m in other.messages_for("alpha")] == ["second"]
    assert len(own_writes) == 1
    remaining = list(store.messages_dir.glob("*.pending"))
    if change == "removed":
        assert remaining == []
    else:
        assert remaining == original[:1]
        stat = original[0].stat()
        assert (stat.st_dev, stat.st_ino) == foreign_identity[0]
        assert original[0].read_bytes() == foreign_bytes


def test_failed_old_preparation_cleanup_is_retried(tmp_path, monkeypatch):
    store = _team(tmp_path)
    other = Store(tmp_path)
    lock = store._retirement_lock
    unlink = storage._unlink_if_same_file
    failed = []

    def fail_once(path, identity):
        if not failed:
            failed.append(path)
            raise PermissionError("injected failure")
        return unlink(path, identity)

    @contextmanager
    def overtaken():
        other.send(sender="lead", recipient="alpha", body="second")
        monkeypatch.setattr(storage, "_unlink_if_same_file", fail_once)
        with lock():
            yield

    monkeypatch.setattr(store, "_retirement_lock", overtaken)
    store.send(sender="lead", recipient="alpha", body="first")
    assert failed
    assert [m.body for m in store.messages_for("alpha")] == ["second", "first"]
    assert list(store.messages_dir.glob("*.pending")) == []


def test_non_ascii_id_is_skipped_and_warned(tmp_path, monkeypatch, caplog):
    store = _team(tmp_path)
    normal = store.send(sender="lead", recipient="alpha", body="before")
    odd = "".join(chr(0xFF10 + int(d)) for d in "2026") + "1216-120000-000000-aaaa"
    with monkeypatch.context() as patch:
        patch.setattr(storage, "_new_id", lambda: odd)
        store.send(sender="lead", recipient="beta", body="odd")
    after = store.send(sender="lead", recipient="alpha", body="after")
    assert odd in caplog.text
    assert after.id.isascii() and after.id > normal.id
    assert [m.body for m in store.messages_for("alpha") if m.id > normal.id] == ["after"]


@pytest.mark.parametrize("persistent", [False, True])
def test_unreadable_rescind_is_retried_and_never_publishes(tmp_path, monkeypatch, capsys, persistent):
    from pathlib import Path

    from test_1043_cancelled_broadcast_resume import copies, fan_out, rescind, resume

    team = Store(tmp_path)
    team.init(["lead", "alpha", "beta", "gamma"])
    team.set_role("lead", "lead")
    for seat in ("alpha", "beta", "gamma"):
        team.set_role(seat, "builder")
        team.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    bid = fan_out(team, monkeypatch)
    real_write = storage._write_text_exclusive
    rescinded = []

    def prepare(path, payload, *args, **kwargs):
        identity = real_write(path, payload, *args, **kwargs)
        message = json.loads(payload)
        if message.get("kind") == "task" and message.get("to") == "gamma" and not rescinded:
            rescinded.append(True)
            rescind(team)
        return identity

    monkeypatch.setattr(storage, "_write_text_exclusive", prepare)
    original_guard = Store._refuse_cancelled_broadcast
    original_read = Path.read_text
    failures = []

    def guard(self, sender, kind, meta):
        rescinds = [m for m in self.valid_messages() if m.kind == "rescind"]
        if kind != "task" or not rescinds:
            return original_guard(self, sender, kind, meta)
        targets = {self.messages_dir / f"{m.id}.json" for m in rescinds}

        def read(path, *args, **kwargs):
            if path in targets and (persistent or path not in failures):
                failures.append(path)
                raise OSError("injected unreadable rescind")
            return original_read(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_text", read)
            return original_guard(self, sender, kind, meta)

    monkeypatch.setattr(Store, "_refuse_cancelled_broadcast", guard)
    capsys.readouterr()
    code = resume(team, bid, "--quiet")
    out = capsys.readouterr()
    assert failures
    assert code == (5 if persistent else 3)
    assert ("Cannot check whether this broadcast was cancelled" if persistent else "cancelled") in out.err
    if persistent:
        assert any(path.name in out.err for path in failures)
    assert sorted(m.recipient for m in copies(team)) == ["alpha", "beta"]


@pytest.mark.parametrize("kind", ["task", "review-request"])
@pytest.mark.parametrize("entry", ["file", "folder"])
def test_old_unreadable_file_does_not_block_a_new_broadcast(tmp_path, monkeypatch, kind, entry):
    from pathlib import Path

    from test_1043_cancelled_broadcast_resume import run

    team = Store(tmp_path)
    team.init(["lead", "alpha", "beta", "gamma"])
    team.set_role("lead", "lead")
    for seat in ("alpha", "beta", "gamma"):
        team.set_role(seat, "builder")
        team.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    if entry == "folder":
        (team.messages_dir / "20000101-000000-000000-aaaa.json").mkdir()
    else:
        old = team.send(sender="alpha", recipient="lead", body="old unrelated note")
        target = team.messages_dir / f"{old.id}.json"
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            if path == target:
                raise OSError("old unrelated message is unreadable")
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    code = run(
        team,
        "broadcast",
        "--from",
        "lead",
        "--to-role",
        "builder",
        "--kind",
        kind,
        "--meta",
        "request_id=rq-old-unreadable",
        "--quiet",
        "-m",
        "work",
    )
    assert code == 0
    copies = [m for m in team.valid_messages() if m.kind == kind and m.meta.get("request_id") == "rq-old-unreadable"]
    assert sorted(m.recipient for m in copies) == ["alpha", "beta", "gamma"]
