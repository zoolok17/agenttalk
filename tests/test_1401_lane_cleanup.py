"""Regression checks for lane cleanup records and the sweep."""
# ruff: noqa: F811

import json
import os
import re
import shlex
import shutil
import time

import pytest

from agenttalk import cli, janitor, lanes, worktree_release
from test_841_keep_branches import _delivered_while_held
from test_janitor_active_lanes import checkout, sweep, sweep_a_temporary_folder_inside_a_saved_leftover
from test_lane_leftover import MISSING, PREFIX, deliver, leftover_row
from test_lanes import _abandon_with_the_worktree_kept, _assign_worktree, _repo, _run_raw
from test_worktree_release import estate, put_saved_leftover, run  # noqa: F401


def test_finished_cleanup_does_not_keep_a_folder():
    assert not lanes.folder_kept_for_inspection({"status": "delivered", "worktree_state": "delivered",
                                                 "cleanup_pending": False, "publish_pending": False})


@pytest.mark.parametrize("state", ["cleanup_failed", "delivered"])
def test_failed_cleanup_keeps_registered_checkout(estate, state):
    repo, _, cfg = estate
    folder = checkout(repo, "failed1401")
    row = {"status": "delivered", "publish_pending": False, "cleanup_pending": True,
           "worktree_state": state, "worktree_path": str(folder), "worktree_cleanup_error": "could not save"}
    path = repo / ".agenttalk" / "state" / "lanes.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"lanes": {"failed1401": row}}))
    _, result = sweep(cfg)
    assert folder.exists() and "failed1401" in result, result


def test_gc_leftover_note_save_failure_still_keeps_registered_checkout(tmp_path, monkeypatch, capsys):
    root, folder, store = _delivered_while_held(tmp_path, "save1401")
    real_save, real_git = lanes.save_lanes, cli._git_write

    def save(store_arg, data):
        reason = data["lanes"]["save1401"].get("worktree_cleanup_error", "")
        if reason.startswith(lanes.LEFTOVER):
            raise OSError("injected leftover save failure")
        return real_save(store_arg, data)

    def git(root_arg, args, **kwargs):
        if args[:2] == ["worktree", "remove"]:
            return 0, "", ""
        return real_git(root_arg, args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(lanes, "save_lanes", save)
        patch.setattr(cli, "_git_write", git)
        _run_raw(["lane", "gc", "--delete"], root)
    row = lanes.load_lanes(store)["lanes"]["save1401"]
    assert row["worktree_state"] == "delivered" and row["cleanup_pending"] is True
    assert folder.exists() and (folder / ".git").exists()
    capsys.readouterr()
    assert _run_raw(["lane", "status"], root) == 0
    status = capsys.readouterr().out
    assert "lane deliver --id save1401 --from <you>" in status
    _run_raw(["lane", "deliver", "--id", "save1401", "--from", "dev"], root)
    assert folder.exists() and "remove the folder yourself only if safe" in capsys.readouterr().err


@pytest.mark.parametrize("when", ["before-the-preview", "after-the-preview", "at-the-last-look"])
@pytest.mark.parametrize("cwd", ["repo", "other"])
def test_relative_kept_folder_protects_child(estate, monkeypatch, when, tmp_path, cwd):
    def put(repo, saved):
        _, row = put_saved_leftover(repo, saved)
        row["worktree_path"] = str(saved.relative_to(repo))
        path = repo / ".agenttalk" / "state" / "lanes.json"
        path.write_text(json.dumps({"lanes": {row["lane_id"]: row}}))

    monkeypatch.chdir(estate[0] if cwd == "repo" else tmp_path)
    sweep_a_temporary_folder_inside_a_saved_leftover(estate, monkeypatch, when, put)


def test_both_absolute_paths_keep_their_children_when_record_disagrees(estate, monkeypatch):
    def put(repo, saved):
        _, row = put_saved_leftover(repo, saved)
        row["worktree_path"] = str(repo / "another-absolute-folder")
        row["worktree_toplevel_canonical"] = str(saved)
        path = repo / ".agenttalk" / "state" / "lanes.json"
        path.write_text(json.dumps({"lanes": {row["lane_id"]: row}}))

    sweep_a_temporary_folder_inside_a_saved_leftover(estate, monkeypatch, "before-the-preview", put)


@pytest.mark.parametrize("form", ["absolute", "root-token"])
def test_report_lists_kept_folder_known_only_by_full_path(estate, form):
    repo, _, cfg = estate
    folder, row = put_saved_leftover(repo)
    row.pop("worktree_path")
    row["worktree_toplevel_canonical"] = (str(folder) if form == "absolute" else
                                           "{ROOT}/" + folder.relative_to(repo).as_posix())
    (repo / ".agenttalk" / "state" / "lanes.json").write_text(json.dumps({"lanes": {"left849": row}}))
    _, text = run(cfg, None)
    assert f"KEPT {folder}: " in text and "lanes.json lane left849" in text, text


def test_report_marks_relative_full_path_unreadable(estate, monkeypatch):
    repo, _, cfg = estate
    _, row = put_saved_leftover(repo)
    row.pop("worktree_path")
    row["worktree_toplevel_canonical"] = "damaged-relative-path"
    (repo / ".agenttalk" / "state" / "lanes.json").write_text(json.dumps({"lanes": {"left849": row}}))
    real = worktree_release._identities

    def identities(config, target=None):
        assert target is None or str(target) != "damaged-relative-path"
        return real(config, target)

    monkeypatch.setattr(worktree_release, "_identities", identities)
    _, text = run(cfg, None)
    assert "KEPT damaged-relative-path:" in text and "left849" in text and "unreadable" in text


def test_deliver_does_not_overwrite_leftover_when_short_path_lost(tmp_path, monkeypatch, capsys):
    root, wt, store = leftover_row(tmp_path, monkeypatch, worktree_path=MISSING)
    capsys.readouterr()
    deliver(root)
    row = lanes.load_lanes(store)["lanes"]["d1"]
    assert wt.exists() and row["worktree_cleanup_error"].startswith(PREFIX), row


@pytest.mark.parametrize("state", ["cleanup_failed", "delivered"])
def test_status_step_for_held_cleanup_finishes_or_says_what_to_do(tmp_path, capsys, state):
    root, folder, store = _delivered_while_held(tmp_path, "way1401")
    data = lanes.load_lanes(store)
    data["lanes"]["way1401"]["worktree_state"] = state
    lanes.save_lanes(store, data)
    capsys.readouterr()
    assert _run_raw(["lane", "status"], root) == 0
    status = capsys.readouterr().out
    assert "lane deliver --id way1401 --from <you>" in status
    _run_raw(["lane", "deliver", "--id", "way1401", "--from", "dev"], root)
    output = capsys.readouterr()
    if state == "delivered":
        assert folder.exists() and "check it by hand" in output.err
    else:
        assert not folder.exists()


@pytest.mark.parametrize("state", ["abandoned", "delivered", "cleanup_failed"])
def test_abandoned_removal_marker_status_step_can_be_completed(tmp_path, capsys, state):
    root, base = _repo(tmp_path)
    folder = _assign_worktree(root, base, "abandoned1401")["worktree_path"]
    _abandon_with_the_worktree_kept(root, "abandoned1401")
    from agenttalk.store import Store

    store = Store(root)
    data = lanes.load_lanes(store)
    row = data["lanes"]["abandoned1401"]
    row["worktree_state"] = state
    if state != "cleanup_failed":
        row["cleanup_pending"] = True
    else:
        row.pop("cleanup_pending", None)
    lanes.save_lanes(store, data)
    assert lanes.folder_kept_for_inspection(lanes.load_lanes(store)["lanes"]["abandoned1401"])
    capsys.readouterr()
    assert _run_raw(["lane", "status"], root) == 0
    status = capsys.readouterr().out
    if state == "cleanup_failed":  # an ordinary saved reason: deal with it, then abandon again
        printed = re.search(r"then run `(lane abandon --id abandoned1401)` again", status)
        assert printed and "deal with what the last check names" in status and "remove it yourself" not in status
        assert _run_raw(shlex.split(printed.group(1)), root) == 0
        assert not os.path.exists(folder)
        assert lanes.load_lanes(store)["lanes"]["abandoned1401"]["worktree_state"] == lanes.STATUS_ABANDONED
        return
    printed = re.search(r"`(lane abandon --id abandoned1401 --acknowledge-missing-worktree)`", status)
    assert printed and "save any work" in status and "remove it yourself" in status
    assert "its end was not saved" in status and "Last check" not in status
    shutil.rmtree(folder)
    assert _run_raw(shlex.split(printed.group(1)), root) == 0
    assert lanes.load_lanes(store)["lanes"]["abandoned1401"]["worktree_state"] == lanes.STATUS_CLEANUP_ACKNOWLEDGED


@pytest.mark.parametrize("kind", ["checkout", "parent", "temporary", "scratch", "family"])
@pytest.mark.parametrize("state", ["cleanup_failed", "delivered"])
@pytest.mark.parametrize("when", ["preview", "apply", "last-look"])
def test_unfinished_cleanup_keeps_every_candidate_kind(estate, monkeypatch, kind, state, when, tmp_path):
    repo, _, cfg = estate
    monkeypatch.chdir(tmp_path)
    if kind in ("checkout", "parent"):
        saved = checkout(repo, "held1401") if kind == "checkout" else checkout(repo, "group1401", "held")
        candidate = saved if kind == "checkout" else saved.parent
        witness = saved / "source.txt"
    else:
        saved = repo / (".review-holder1401/held" if kind == "family" else "lane-checkouts/held1401")
        if kind == "family":
            candidate, witness = saved.parent, saved / "only-copy.txt"
        elif kind == "temporary":
            candidate = saved / "temp" / "pytest-of-alice"
            witness = candidate / "only-copy.txt"
        else:
            candidate = saved / "scratch" / "seat" / "task"
            witness = candidate / "only-copy.txt"
        witness.parent.mkdir(parents=True)
        witness.write_text("only copy")
        if kind in ("temporary", "scratch"):
            old = time.time() - 3 * 86400
            for path in (witness, candidate):
                os.utime(path, (old, old))
        if kind == "temporary":
            config_path = repo / ".agenttalk" / "config.json"
            config = json.loads(config_path.read_text())
            config["scratch"].update(tmp_root=str(saved / "temp"), tmp_families=["pytest-of-*"])
            config_path.write_text(json.dumps(config))
            cfg = janitor.JanitorConfig.load(repo)
        elif kind == "scratch":
            cfg.scratch_root = saved / "scratch"

    def put():
        row = {"status": "delivered", "publish_pending": False, "cleanup_pending": True,
               "worktree_state": state, "worktree_path": str(saved.relative_to(repo) if kind == "scratch" else saved),
               "worktree_cleanup_error": "save failed"}
        path = repo / ".agenttalk" / "state" / "lanes.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"lanes": {"held1401": row}}))

    if when == "preview":
        put()
    report = janitor.build_report(cfg)
    preview = janitor.format_report(report, cfg, apply=False)
    if when == "apply":
        put()
    if when == "last-look":
        real = worktree_release.RemovalGuard.reread

        def reread(guard):
            if candidate in guard.targets:
                put()
            return real(guard)

        monkeypatch.setattr(worktree_release.RemovalGuard, "reread", reread)
    result = janitor.apply(cfg, report)
    assert witness.exists() and "lanes.json lane held1401" in result, result
    if when == "preview":
        assert "lanes.json lane held1401" in preview, preview
