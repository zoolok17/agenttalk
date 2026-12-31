"""Unreadable lane state never becomes an empty or orphaned registry."""

import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli, lanes, store as store_mod, supervisor
from agenttalk.store import Store


@pytest.fixture
def lane_store(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    lanes.save_lanes(store, {"schema_version": 1, "lanes": {}})
    return store


def fail_inspection(monkeypatch, path, at):
    original_exists, original_lstat = Path.exists, Path.lstat
    counts = {"exists": 0, "lstat": 0}

    def exists(self, *args, **kwargs):
        if self == path:
            counts["exists"] += 1
            if counts["exists"] == at:
                return False
        return original_exists(self, *args, **kwargs)

    def lstat(self, *args, **kwargs):
        if self == path:
            counts["lstat"] += 1
            if counts["lstat"] == at:
                raise PermissionError(13, "inspection refused", str(self))
        return original_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(Path, "lstat", lstat)


def test_recover_names_uninspectable_registry(lane_store, monkeypatch, capsys):
    path = lanes.lanes_path(lane_store)
    before = path.read_bytes()
    fail_inspection(monkeypatch, path, 1)
    rc = cli.main(["--root", str(lane_store.root), "lane", "recover", "--id", "l1", "--reason", "test"])
    output = capsys.readouterr()
    assert rc == 2 and "lanes.json" in output.err and "inspection refused" in output.err
    assert "no incomplete" not in output.err
    assert path.read_bytes() == before


@pytest.mark.parametrize("failure_at", [1, 2, 3, 4])
def test_gc_stops_on_registry_error_and_reports_prior_progress(lane_store, monkeypatch, capsys, failure_at):
    path = lanes.lanes_path(lane_store)
    fail_inspection(monkeypatch, path, failure_at)
    writes = []
    monkeypatch.setattr(cli, "_store_repository_refusal", lambda *args: None)
    monkeypatch.setattr(cli, "_worktree_records", lambda *args: [])
    monkeypatch.setattr(cli, "_managed_worktree_paths", lambda *args: {})
    monkeypatch.setattr(cli, "_git", lambda *args: (0, "lane/l1\nlane/l2\n"))
    monkeypatch.setattr(cli, "_git_write", lambda root, args: writes.append(args) or (0, "", ""))
    monkeypatch.setattr(cli, "_lane_branch_delete_safe", lambda *args: (True, "branch tip is safe"))
    monkeypatch.setattr(cli, "_lane_branch_gc_allowed", lambda *args: (True, "safe"))
    monkeypatch.setattr(cli, "_lane_worktree_remove_safe", lambda *args: (False, "none"))
    monkeypatch.setattr(cli, "_lane_unlisted_checkout_evidence", lambda *args: None)
    monkeypatch.setattr(cli.lane_occupancy, "cleanup_claim", lambda *args: contextlib.nullcontext(None))
    rc = cli.main(["--root", str(lane_store.root), "lane", "gc", "--delete"])
    output = capsys.readouterr()
    assert rc == 2 and "lanes.json" in output.err and "inspection refused" in output.err
    assert "orphaned" not in output.out
    assert writes == []  # #841: gc never deletes a branch, so the earlier lane wrote nothing either
    if failure_at == 4:
        assert "l1" in output.err and '"branch_deleted": false' in output.err


def test_missing_registry_is_empty_and_malformed_still_fails(lane_store):
    path = lanes.lanes_path(lane_store)
    path.unlink()
    assert lanes.load_lanes(lane_store)["lanes"] == {}
    path.write_text("{", encoding="utf-8")
    with pytest.raises(lanes.LaneError, match="lanes.json"):
        lanes.load_lanes(lane_store)


@pytest.mark.parametrize("error", [FileNotFoundError("registry disappeared"), PermissionError("read refused")])
def test_registry_read_failure_after_inspection_is_not_empty(lane_store, monkeypatch, error):
    path = lanes.lanes_path(lane_store)
    original = Path.read_text

    def read(self, *args, **kwargs):
        if self == path:
            raise error
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(lanes.LaneError, match=str(error)):
        lanes.load_lanes(lane_store)


def test_supervisor_fails_closed_on_registry_error(lane_store, monkeypatch):
    fail_inspection(monkeypatch, lanes.lanes_path(lane_store), 1)
    assert supervisor.active_ephemeral_lane_workspaces(lane_store) is None


def test_missing_secret_advises_restoring_backup(lane_store):
    with pytest.raises(lanes.ArtifactUnavailable, match="backup"):
        lanes._integrity_secret(lane_store, create=False)


def test_unreadable_final_has_unknown_diagnosis(lane_store, monkeypatch, tmp_path):
    final = tmp_path / "final.json"
    final.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli, "_lane_transaction_matches", lambda *args: True)
    monkeypatch.setattr(lanes, "delivery_transaction_final_path", lambda *args: final)

    def unavailable(*args):
        raise lanes.ArtifactUnavailable("cannot read final")

    monkeypatch.setattr(lanes, "existing_committed_delivery_artifact", unavailable)
    state, detail = cli._lane_recovery_diagnosis(lane_store, {"publish_pending": {}})
    assert state == "final_unknown" and "cannot read" in detail


def test_private_alias_cleanup_continues_after_one_failure(monkeypatch, tmp_path):
    target = tmp_path / "final.json"
    aliases = [tmp_path / ("." + ch * 32 + ".prepare") for ch in ("a", "b")]
    calls = []
    monkeypatch.setattr(lanes.os, "lstat", lambda path: SimpleNamespace(st_nlink=2))
    monkeypatch.setattr(Path, "glob", lambda self, pattern: iter(aliases))

    def unlink(alias, identity):
        calls.append(alias)
        if alias == aliases[0]:
            raise OSError("first alias busy")

    monkeypatch.setattr(store_mod, "_unlink_if_same_file", unlink)
    lanes.remove_private_names(target)
    assert calls == aliases
