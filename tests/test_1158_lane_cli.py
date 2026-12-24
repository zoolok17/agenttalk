"""Git-backed integration cases; run in a throwaway repository."""

import errno
import inspect
import os
from pathlib import Path

import pytest

from agenttalk import lanes
from test_lanes import _advisory_delivery_fixture, _leave_rebound_publish_pending, _quarantined, _repo, _run_raw


@pytest.mark.parametrize("fault", ["stat", "read", "dependency"])
def test_recover_keeps_a_committed_final_when_inspection_is_temporarily_unavailable(
    tmp_path,
    monkeypatch,
    capsys,
    fault,
):
    root, base = _repo(tmp_path)
    head = _advisory_delivery_fixture(root, base, "l1")
    deliver = ["lane", "deliver", "--id", "l1", "--from", "dev", "--head", head]
    store, row = _leave_rebound_publish_pending(root, deliver, "l1", monkeypatch)
    pending = row["publish_pending"]
    final = Path(lanes.publish_delivery_artifact(store, pending))
    prepared = Path(pending["prepared_artifact"])
    dependency = lanes._integrity_secret_path(store)
    before_row = lanes.lanes_path(store).read_bytes()
    before_final, before_prepared = final.read_bytes(), prepared.read_bytes()
    before_quarantine = _quarantined(store)
    read, exists, stat, os_stat, lstat = Path.read_text, Path.exists, Path.stat, os.stat, os.lstat
    hits = []

    def is_initial_inspection():
        return any(frame.function == "existing_committed_delivery_artifact" for frame in inspect.stack())

    def should_deny_stat(path):
        return (
            fault == "stat"
            and isinstance(path, (str, os.PathLike))
            and Path(path) == final
            and not hits
            and is_initial_inspection()
        )

    def denied_exists(path, *args, **kwargs):
        if fault == "stat" and path == final and not hits and is_initial_inspection():
            hits.append(True)
            return False
        return exists(path, *args, **kwargs)

    def deny_stat(path, *args, **kwargs):
        if should_deny_stat(path):
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected inspection error", str(path))
        return stat(path, *args, **kwargs)

    def deny_lstat(path, *args, **kwargs):
        if should_deny_stat(path):
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected inspection error", str(path))
        return lstat(path, *args, **kwargs)

    def deny_os_stat(path, *args, **kwargs):
        if should_deny_stat(path):
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected inspection error", str(path))
        return os_stat(path, *args, **kwargs)

    def deny_read(path, *args, **kwargs):
        target = dependency if fault == "dependency" else final
        if fault != "stat" and path == target and not hits:
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected read error", str(path))
        return read(path, *args, **kwargs)

    capsys.readouterr()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "exists", denied_exists)
        patch.setattr(Path, "stat", deny_stat)
        patch.setattr(os, "stat", deny_os_stat)
        patch.setattr(os, "lstat", deny_lstat)
        patch.setattr(Path, "read_text", deny_read)
        result = _run_raw(["lane", "recover", "--id", "l1", "--reason", "test"], root)
        assert hits == [True]
        assert result == 2
    target = dependency if fault == "dependency" else final
    assert hits == [True] and str(target) in capsys.readouterr().err
    assert lanes.lanes_path(store).read_bytes() == before_row
    assert final.read_bytes() == before_final and prepared.read_bytes() == before_prepared
    assert _quarantined(store) == before_quarantine
    assert _run_raw(["lane", "recover", "--id", "l1", "--reason", "test"], root) == 3


def test_delivery_retry_does_not_republish_when_committed_final_is_unreadable(tmp_path, monkeypatch, capsys):
    root, base = _repo(tmp_path)
    head = _advisory_delivery_fixture(root, base, "l1")
    deliver = ["lane", "deliver", "--id", "l1", "--from", "dev", "--head", head]
    store, row = _leave_rebound_publish_pending(root, deliver, "l1", monkeypatch)
    pending = row["publish_pending"]
    final = Path(lanes.publish_delivery_artifact(store, pending))
    prepared = Path(pending["prepared_artifact"])
    row_before, final_before, prepared_before = (
        lanes.lanes_path(store).read_bytes(),
        final.read_bytes(),
        prepared.read_bytes(),
    )
    quarantine_before = _quarantined(store)
    read, hits = Path.read_text, []

    def deny(path, *args, **kwargs):
        if path == final and not hits and any(frame.function == "_read_artifact" for frame in inspect.stack()):
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected read error", str(path))
        return read(path, *args, **kwargs)

    capsys.readouterr()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", deny)
        assert _run_raw(deliver, root) == 2
    assert hits == [True] and str(final) in capsys.readouterr().err
    assert lanes.lanes_path(store).read_bytes() == row_before
    assert final.read_bytes() == final_before and prepared.read_bytes() == prepared_before
    assert _quarantined(store) == quarantine_before
