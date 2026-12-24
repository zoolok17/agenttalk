"""Git-backed integration cases; run in a throwaway repository."""

import errno
import inspect
import os
from pathlib import Path

import pytest

from agenttalk import lanes
from test_lanes import _advisory_delivery_fixture, _leave_rebound_publish_pending, _quarantined, _repo, _run_raw


def _deny_final_inspection(final, hits, real_lstat):
    def deny(path, *args, **kwargs):
        frame = inspect.currentframe()
        caller = frame.f_back if frame else None
        if (isinstance(path, (str, os.PathLike)) and Path(path) == final and not hits
                and caller is not None and caller.f_code is lanes.existing_committed_delivery_artifact.__code__):
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected inspection error", str(path))
        return real_lstat(path, *args, **kwargs)
    return deny


def test_stat_fault_waits_for_the_final_inspection_after_an_earlier_lookup(tmp_path, monkeypatch):
    final = tmp_path / "committed.json"
    final.write_text("evidence", encoding="utf-8")
    hits = []

    def resolve_after_lookup(*_args):
        os.lstat(final)  # A platform's path resolution may inspect this name first.
        return final

    monkeypatch.setattr(lanes, "delivery_transaction_final_path", resolve_after_lookup)
    monkeypatch.setattr(os, "lstat", _deny_final_inspection(final, hits, os.lstat))
    with pytest.raises(lanes.ArtifactUnavailable, match="could not inspect delivery artifact"):
        lanes.existing_committed_delivery_artifact(None, {})
    assert hits == [True]
    assert final.read_text(encoding="utf-8") == "evidence"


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
    read, lstat = Path.read_text, os.lstat
    hits = []

    def deny_read(path, *args, **kwargs):
        target = dependency if fault == "dependency" else final
        if fault != "stat" and path == target and not hits:
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected read error", str(path))
        return read(path, *args, **kwargs)

    capsys.readouterr()
    with monkeypatch.context() as patch:
        if fault == "stat":
            patch.setattr(os, "lstat", _deny_final_inspection(final, hits, lstat))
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
