"""#1334: a lock file is moved aside and then deleted. A refused deletion of that copy is no failure, except while the
copy is still a second name of a lock being taken. Real files and locks; only the refusal is a stand-in."""
import json
import logging
import os
import uuid
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk import store as store_mod
from agenttalk.store import Store


def refuse(monkeypatch, times, *, names: int = 1) -> list[str]:
    """Refuse deleting a moved-aside copy of a file with ``names`` names, ``times`` times; returns what was refused."""
    real, refused = os.unlink, []

    def unlink(path, *args, **kwargs):
        if str(path).endswith(".unlink") and len(refused) < times and os.lstat(path).st_nlink == names:
            refused.append(str(path))
            raise PermissionError(13, "in use", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(store_mod.os, "unlink", unlink)
    return refused


@pytest.fixture
def store(tmp_path) -> Store:
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    return store


@pytest.mark.parametrize("times", [1, 999], ids=["once", "always"])
def test_a_lock_given_back_ends_nothing_and_the_copy_is_named_once(store, monkeypatch, caplog, times):
    lock = store.state_dir / "x.lock"

    with caplog.at_level(logging.WARNING), store._exclusive_lock(lock, timeout=1.0):
        refused = refuse(monkeypatch, times)

    assert len(refused) == 1 and not lock.exists()
    (warning,) = caplog.records
    assert refused[0] in warning.getMessage()
    with store._exclusive_lock(lock, timeout=1.0):
        assert lock.exists()


def test_one_refusal_while_a_lock_is_taken_is_tried_again(store, monkeypatch, caplog):
    lock = store.state_dir / "x.lock"
    refused = refuse(monkeypatch, 1, names=2)

    with caplog.at_level(logging.WARNING), store._exclusive_lock(lock, timeout=1.0):
        assert os.lstat(lock).st_nlink == 1

    assert len(refused) == 1 and not caplog.records and not lock.exists()


def test_a_refusal_that_stays_while_a_lock_is_taken_is_still_an_error_and_leaves_no_lock(store, monkeypatch):
    path = store.state_dir / "x.lock"
    refused = refuse(monkeypatch, 999, names=2)
    waited: list[float] = []
    monkeypatch.setattr(store_mod.time, "sleep", waited.append)

    with pytest.raises(OSError, match="hardlink count is 2"):
        store_mod._publish_text_no_replace(path, "x", prepare_token=uuid.uuid4().hex)

    assert len(refused) > 1 and not path.exists()
    assert 0 < sum(waited) <= 0.41    # two copies, 0.2 s each: another program's 10 seconds run while this one tries


def test_a_crashed_publication_is_finished_despite_one_refusal(store, monkeypatch):
    lock, token = store.state_dir / "x.lock", uuid.uuid4().hex
    prepared = store_mod._prepare_path(lock, token, short=False)
    prepared.write_text(json.dumps({"protocol": "o_excl_v2", "pid": 999999999, "generation": token}), encoding="utf-8")
    os.link(prepared, lock)
    refuse(monkeypatch, 1, names=2)

    assert store_mod._recover_published_prepare_link(lock)

    assert os.lstat(lock).st_nlink == 1


def test_a_command_that_meets_one_refusal_ends_well(store, monkeypatch, capsys):
    refused = refuse(monkeypatch, 1)

    assert cli.main(["--root", str(store.root), "managed-lead-loop", "set", "beta"]) == 0

    assert len(refused) == 1 and Path(refused[0]).exists()
    assert store.is_managed_lead_loop("beta")
