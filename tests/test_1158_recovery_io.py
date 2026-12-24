import contextlib
import errno
import os
from argparse import Namespace
from pathlib import Path

import pytest

from agenttalk import cli, lanes


class Store:
    def _config_lock(self):
        return contextlib.nullcontext()

    def _exclusive_lock(self, *args, **kwargs):
        return contextlib.nullcontext()

    def load_config(self):
        return {}


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(Store, "root", tmp_path, raising=False)
    final = tmp_path / "committed.json"
    final.write_text('{"good": true}', encoding="utf-8")
    prepared = tmp_path / "prepared.json"
    prepared.write_text("prepared evidence", encoding="utf-8")
    quarantine = tmp_path / "quarantine.json"
    data = {"lanes": {"l1": {"status": "DELIVERED", "publish_pending": {"id": "pending"}}}}
    saves = []
    monkeypatch.setattr(cli, "_lane_recovery_final_candidate", lambda *args: final)
    monkeypatch.setattr(cli, "_lane_transaction_matches", lambda *args: True)
    monkeypatch.setattr(cli, "_lane_recovery_active_snapshot", lambda *args: {"status": "ACTIVE"})
    monkeypatch.setattr(cli, "_lane_quarantine_destination", lambda *args: quarantine)
    monkeypatch.setattr(lanes, "delivery_transaction_final_path", lambda *args: final)
    monkeypatch.setattr(lanes, "validate_committed_transaction_artifact", lambda p, **kw: lanes._read_artifact(p))
    monkeypatch.setattr(lanes, "load_lanes", lambda *args: data)
    monkeypatch.setattr(lanes, "save_lanes", lambda *args: saves.append(True))
    monkeypatch.setattr(lanes, "require_row_identity", lambda *args: None)
    monkeypatch.setattr(lanes, "delivery_recovery_required", lambda *args: True)
    monkeypatch.setattr(lanes, "fingerprint", lambda *args: "same")
    monkeypatch.setattr(lanes, "reservation_conflicts", lambda *args, **kw: [])
    monkeypatch.setattr(cli, "_get_store", lambda *args: Store())
    monkeypatch.setattr(cli, "_lane_transaction_lock_path", lambda *args: tmp_path / "lock")
    monkeypatch.setattr(cli, "_lane_committed_delivery_unlocatable", lambda *args: False)
    return final, prepared, quarantine, data, saves


@pytest.mark.parametrize("mode", ["stat", "read"])
def test_transient_error_keeps_committed_final_and_retry_confirms_it(recovery, monkeypatch, capsys, mode):
    final, prepared, quarantine, data, saves = recovery
    old_exists, old_stat, old_os_stat, old_lstat, old_read = Path.exists, Path.stat, os.stat, os.lstat, Path.read_text
    hits = []

    def exists(path, *args, **kwargs):
        if mode == "stat" and path == final and not hits:
            hits.append("suppressed inspection error")
            return False
        return old_exists(path, *args, **kwargs)

    def stat(path, *args, **kwargs):
        if mode == "stat" and isinstance(path, (str, os.PathLike)) and Path(path) == final and not hits:
            hits.append("stat")
            raise PermissionError(errno.EACCES, "injected", str(path))
        return old_stat(path, *args, **kwargs)

    def lstat(path, *args, **kwargs):
        if mode == "stat" and isinstance(path, (str, os.PathLike)) and Path(path) == final and not hits:
            hits.append("lstat")
            raise PermissionError(errno.EACCES, "injected", str(path))
        return old_lstat(path, *args, **kwargs)

    def os_stat(path, *args, **kwargs):
        if mode == "stat" and isinstance(path, (str, os.PathLike)) and Path(path) == final and not hits:
            hits.append("stat")
            raise PermissionError(errno.EACCES, "injected", str(path))
        return old_os_stat(path, *args, **kwargs)

    def read(path, *args, **kwargs):
        if mode == "read" and path == final and not hits:
            hits.append("read")
            raise PermissionError(errno.EACCES, "injected", str(path))
        return old_read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "exists", exists)
        patch.setattr(Path, "stat", stat)
        patch.setattr(os, "stat", os_stat)
        patch.setattr(os, "lstat", lstat)
        patch.setattr(Path, "read_text", read)
        args = Namespace(lane_cmd="recover", id="l1", reason="test")
        result = cli.cmd_lane(args)
        assert len(hits) == 1
        assert result == 2
        assert "committed.json" in capsys.readouterr().err
    assert len(hits) == 1
    assert data["lanes"]["l1"]["status"] == "DELIVERED"
    assert final.read_text(encoding="utf-8") == '{"good": true}'
    assert prepared.read_text(encoding="utf-8") == "prepared evidence"
    assert not quarantine.exists() and not saves
    assert cli.cmd_lane(args) == 3


@pytest.mark.parametrize("bad_content", [b"{", b"\xff", b"[]"])
def test_malformed_final_is_quarantined(recovery, monkeypatch, bad_content):
    final, prepared, quarantine, data, saves = recovery
    final.write_bytes(bad_content)
    monkeypatch.setattr(lanes, "remove_private_names", lambda *args: None)
    assert cli._lane_recover_delivery(Store(), "l1", reason="test")[0] == "restored"
    assert data["lanes"]["l1"]["status"] == "ACTIVE"
    assert quarantine.read_bytes() == bad_content
    assert not final.exists() and prepared.exists() and saves


def test_definitely_missing_final_is_absent(recovery):
    final, prepared, quarantine, data, saves = recovery
    final.unlink()
    assert cli._lane_recover_delivery(Store(), "l1", reason="test")[0] == "restored"
    assert data["lanes"]["l1"]["status"] == "ACTIVE"
    assert not quarantine.exists() and prepared.exists() and saves


def test_uninspectable_path_stops_before_recovery(recovery, monkeypatch, capsys):
    final, prepared, quarantine, data, saves = recovery
    monkeypatch.setattr(lanes, "delivery_transaction_final_path", lambda *args: Path("bad\0path"))
    args = Namespace(lane_cmd="recover", id="l1", reason="test")
    assert cli.cmd_lane(args) == 2
    assert "bad" in capsys.readouterr().err
    assert data["lanes"]["l1"]["status"] == "DELIVERED"
    assert final.exists() and prepared.exists() and not quarantine.exists() and not saves


def test_observed_entry_with_missing_link_target_is_unknown(recovery, monkeypatch):
    final, prepared, quarantine, data, saves = recovery
    real_read = Path.read_text

    def dangling(path, *args, **kwargs):
        if path == final:
            raise FileNotFoundError(errno.ENOENT, "missing link target", str(path))
        return real_read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", dangling)
        with pytest.raises(lanes.LaneError, match="committed.json"):
            cli._lane_recover_delivery(Store(), "l1", reason="test")
    assert final.exists() and prepared.exists() and not quarantine.exists() and not saves
    assert data["lanes"]["l1"]["status"] == "DELIVERED"


def test_unreadable_validation_dependency_keeps_final(recovery, monkeypatch, tmp_path):
    final, prepared, quarantine, data, saves = recovery
    dependency = tmp_path / "integrity-secret"
    dependency.write_text("a" * 32, encoding="utf-8")
    monkeypatch.setattr(lanes, "_integrity_secret_path", lambda store: dependency)

    def validate(path, **kwargs):
        lanes._integrity_secret(Store())
        return lanes._read_artifact(path)

    monkeypatch.setattr(lanes, "validate_committed_transaction_artifact", validate)
    read, hits = Path.read_text, []

    def deny_once(path, *args, **kwargs):
        if path == dependency and not hits:
            hits.append(True)
            raise PermissionError(errno.EACCES, "injected", str(path))
        return read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", deny_once)
        with pytest.raises(lanes.LaneError, match="integrity-secret"):
            cli._lane_recover_delivery(Store(), "l1", reason="test")
    assert hits == [True]
    assert final.exists() and prepared.exists() and not quarantine.exists() and not saves
    assert data["lanes"]["l1"]["status"] == "DELIVERED"
    assert cli._lane_recover_delivery(Store(), "l1", reason="test")[0] == "committed"


def test_publish_does_not_try_prepared_evidence_when_final_is_unreadable(recovery, monkeypatch):
    final, _, quarantine, data, saves = recovery
    read = Path.read_text

    def deny(path, *args, **kwargs):
        if path == final:
            raise PermissionError(errno.EACCES, "injected", str(path))
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(lanes.LaneError, match="committed.json"):
        lanes.publish_delivery_artifact(Store(), {"id": "pending"})
    assert not quarantine.exists() and not saves
    assert data["lanes"]["l1"]["status"] == "DELIVERED"


@pytest.mark.parametrize("condition", ["missing", "malformed"])
def test_validation_never_creates_or_replaces_unavailable_dependency(tmp_path, monkeypatch, condition):
    dependency = tmp_path / "integrity-secret"
    if condition == "malformed":
        dependency.write_text("bad", encoding="utf-8")
    monkeypatch.setattr(lanes, "_integrity_secret_path", lambda store: dependency)
    with pytest.raises(lanes.LaneError, match="integrity-secret"):
        lanes.verify_integrity_token(Store(), {"integrity_token": "0" * 64})
    if condition == "missing":
        assert not dependency.exists()
    else:
        assert dependency.read_text(encoding="utf-8") == "bad"


def test_status_diagnosis_remains_read_only_when_final_is_unreadable(recovery, monkeypatch):
    final, prepared, quarantine, data, saves = recovery
    read = Path.read_text

    def deny(path, *args, **kwargs):
        if path == final:
            raise PermissionError(errno.EACCES, "injected", str(path))
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    state, detail = cli._lane_recovery_diagnosis(Store(), data["lanes"]["l1"])
    assert state in {"final_invalid", "transaction_invalid"} and "committed.json" in detail
    assert final.exists() and prepared.exists() and not quarantine.exists() and not saves


def test_rebind_does_not_abort_when_final_is_unreadable(recovery, monkeypatch):
    final, prepared, quarantine, data, saves = recovery
    pending = data["lanes"]["l1"]["publish_pending"]
    pending.update(active_lane_fingerprints=[], lane_snapshot={}, head_sha="a" * 40)
    monkeypatch.setattr(lanes, "active_lane_fingerprints", lambda *args, **kwargs: [])
    monkeypatch.setattr(lanes, "reservation_lane_items", lambda *args, **kwargs: [])
    read = Path.read_text

    def deny(path, *args, **kwargs):
        if path == final:
            raise PermissionError(errno.EACCES, "injected", str(path))
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(lanes.LaneError, match="committed.json"):
        cli._lane_rebind_pending_delivery(Store(), "l1")
    assert final.exists() and prepared.exists() and not quarantine.exists() and not saves
    assert data["lanes"]["l1"]["status"] == "DELIVERED"


def test_verification_dependency_oserror_does_not_become_mismatch(tmp_path, monkeypatch):
    dependency = tmp_path / "integrity-secret"
    monkeypatch.setattr(lanes, "_integrity_secret_path", lambda store: dependency)

    def unavailable(*args, **kwargs):
        raise OSError(errno.EIO, "injected failure", str(dependency))

    monkeypatch.setattr(lanes, "compute_integrity_token", unavailable)
    with pytest.raises(lanes.LaneError, match="integrity-secret"):
        lanes.verify_integrity_token(Store(), {"integrity_token": "0" * 64})


@pytest.mark.parametrize("kind", ["prepared", "final"])
def test_unreadable_artifact_still_refuses_other_validators(tmp_path, kind):
    path = tmp_path / f"{kind}.json"
    with pytest.raises(lanes.LaneError, match=path.name):
        if kind == "prepared":
            lanes.validate_prepared_delivery_artifact(
                path,
                store=Store(),
                lane_id="l1",
                head_sha="a" * 40,
                transaction_id="b" * 32,
                lane_instance_id="c" * 32,
                lane_generation=1,
            )
        else:
            lanes.validate_delivery_artifact(path, lane_id="l1", head_sha="a" * 40, store=Store())
    assert not path.exists()
