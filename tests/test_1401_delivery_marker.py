"""Delivery must record removal before allowing a path to be reused."""

import json
import re
import shlex
import shutil
import subprocess

import pytest

from agenttalk import cli, lanes
from test_841_keep_branches import _delivered_while_held, _git_rc, _ignored, _LATER
from test_lanes import _run_raw


@pytest.mark.parametrize("then", ["deliver", "gc", "abandon"])
@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("ignored", [False, True])
def test_replacement_checkout_survives_failed_completion_save(tmp_path, monkeypatch, then, interrupted, ignored):
    root, checkout, store = _delivered_while_held(tmp_path, "deliver1401")
    real = lanes.save_lanes

    def save(store_arg, data):
        if not checkout.exists():
            if interrupted:
                raise KeyboardInterrupt()
            raise OSError("injected completion save failure")
        return real(store_arg, data)

    with monkeypatch.context() as patch:
        patch.setattr(lanes, "save_lanes", save)
        assert _run_raw(_LATER["deliver"]("deliver1401"), root) != 0
    assert not checkout.exists()
    assert _git_rc(root, "worktree", "add", "--", str(checkout), lanes.lane_branch("deliver1401")).returncode == 0
    ignored_file = _ignored(root, checkout) if ignored else None
    _run_raw(_LATER[then]("deliver1401"), root)
    assert checkout.exists()
    assert ignored_file is None or ignored_file.exists()


def test_failed_marker_save_does_not_remove_checkout(tmp_path, monkeypatch):
    root, checkout, store = _delivered_while_held(tmp_path, "mark1401")
    real = lanes.save_lanes

    def save(store_arg, data):
        if data["lanes"]["mark1401"].get("worktree_state") == lanes.STATUS_DELIVERED:
            raise OSError("injected marker save failure")
        return real(store_arg, data)

    with monkeypatch.context() as patch:
        patch.setattr(lanes, "save_lanes", save)
        _run_raw(_LATER["deliver"]("mark1401"), root)
    assert checkout.exists()


def _sweep_ready(root, store, lane_id):
    """Janitor folders and a remote that already has the lane's work, so the sweep would remove a clean checkout."""
    for name in ("scratch", "temp"):
        (root / name).mkdir()
    config = json.loads(store.config_path.read_text())
    config["scratch"] = {"root": str(root / "scratch"), "tmp_root": str(root / "temp")}
    store.config_path.write_text(json.dumps(config))
    remote = root / "remote.git"
    assert _git_rc(root, "clone", "--bare", str(root), str(remote)).returncode == 0
    assert _git_rc(root, "remote", "add", "origin", str(remote)).returncode == 0
    branch = _git_rc(root, "symbolic-ref", "--short", "HEAD").stdout.strip()
    head = _git_rc(root, "rev-parse", lanes.lane_branch(lane_id)).stdout.strip()
    assert _git_rc(root, "--git-dir", str(remote), "update-ref", f"refs/heads/{branch}", head).returncode == 0


def _sweeps_keep(root, checkout):
    _run_raw(["janitor", "--apply"], root)
    assert checkout.exists()
    assert _run_raw(["janitor", "--release", str(checkout)], root) != 0
    assert checkout.exists()


def _status(root, capsys):
    capsys.readouterr()
    assert _run_raw(["lane", "status"], root) == 0
    return capsys.readouterr().out


@pytest.mark.parametrize("failure", ["git-refusal", "guard-refusal", "not-started"])
def test_git_refusal_saves_the_reason_and_the_sweep_keeps_the_folder(tmp_path, monkeypatch, capsys, failure):
    root, checkout, store = _delivered_while_held(tmp_path, "refuse1401")
    real = cli._git_write

    def refuse(root_arg, argv, **kwargs):
        if argv[:2] != ["worktree", "remove"]:
            return real(root_arg, argv, **kwargs)
        if failure == "not-started":
            try:
                raise OSError("injected start failure")
            except OSError as exc:
                raise cli.GitWriteError("could not start") from exc
        error = cli._GuardRefusal("injected guard refusal") if failure == "guard-refusal" else "injected refusal"
        return 1, "", error

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_git_write", refuse)
        _run_raw(_LATER["deliver"]("refuse1401"), root)
    row = lanes.load_lanes(store)["lanes"]["refuse1401"]
    reason = {
        "git-refusal": "injected refusal",
        "guard-refusal": "injected guard refusal",
        "not-started": "could not start",
    }[failure]
    assert row["worktree_state"] == lanes.STATUS_CLEANUP_FAILED and reason in row["worktree_cleanup_error"], row
    _sweep_ready(root, store, "refuse1401")
    _sweeps_keep(root, checkout)
    step = re.search(r"`(lane deliver --id refuse1401 --from <you>)`", _status(root, capsys)).group(1)
    assert _run_raw(shlex.split(step.replace("<you>", "dev")), root) == 0
    assert not checkout.exists() and lanes.load_lanes(store)["lanes"]["refuse1401"]["cleanup_pending"] is False


def _timed_out(real):
    def git(root_arg, argv, **kwargs):
        if argv[:2] != ["worktree", "remove"]:
            return real(root_arg, argv, **kwargs)
        try:
            raise subprocess.TimeoutExpired("injected git", 1)
        except subprocess.TimeoutExpired as exc:
            raise cli.GitWriteError("timed out") from exc

    return git


def test_timeout_then_abandon_keeps_and_lists_the_folder(tmp_path, monkeypatch, capsys):
    root, checkout, store = _delivered_while_held(tmp_path, "late1401")
    with monkeypatch.context() as patch:
        patch.setattr(cli, "_git_write", _timed_out(cli._git_write))
        _run_raw(_LATER["deliver"]("late1401"), root)
    _run_raw(_LATER["abandon"]("late1401"), root)
    row = lanes.load_lanes(store)["lanes"]["late1401"]
    assert (row["status"], row["worktree_state"]) == (lanes.STATUS_ABANDONED, lanes.STATUS_DELIVERED), row
    _sweep_ready(root, store, "late1401")
    _sweeps_keep(root, checkout)
    status = _status(root, capsys)
    assert "late1401: a clean-up started removing the checkout and its end was not saved" in status, status
    assert "may belong to somebody else" in status and "Last check: none saved" not in status
    step = re.search(r"`(lane abandon --id late1401 --acknowledge-missing-worktree)`", status).group(1)
    shutil.rmtree(checkout)
    assert _run_raw(shlex.split(step), root) == 0
    assert "late1401" not in _status(root, capsys)


def test_finished_abandon_lets_a_new_checkout_there_be_released(tmp_path, capsys):
    root, checkout, store = _delivered_while_held(tmp_path, "done1401")
    assert _run_raw(_LATER["abandon"]("done1401"), root) == 0
    assert not checkout.exists()
    _sweep_ready(root, store, "done1401")
    assert _git_rc(root, "worktree", "add", "--", str(checkout), lanes.lane_branch("done1401")).returncode == 0
    assert "done1401" not in _status(root, capsys)
    assert _run_raw(["janitor", "--release", str(checkout)], root) == 0
    assert not checkout.exists()


def test_old_abandoned_mark_whose_folder_is_gone_is_not_listed(tmp_path, capsys):
    root, checkout, store = _delivered_while_held(tmp_path, "old1401")
    assert _run_raw(_LATER["abandon"]("old1401"), root) == 0 and not checkout.exists()
    data = lanes.load_lanes(store)
    data["lanes"]["old1401"]["cleanup_pending"] = True  # as saved before this version
    lanes.save_lanes(store, data)
    assert "old1401" not in _status(root, capsys)


def test_timeout_keeps_removal_started_marker(tmp_path, monkeypatch):
    root, checkout, store = _delivered_while_held(tmp_path, "slow1401")
    real = cli._git_write

    def timeout(root_arg, argv, **kwargs):
        if argv[:2] != ["worktree", "remove"]:
            return real(root_arg, argv, **kwargs)
        try:
            raise subprocess.TimeoutExpired("injected git", 1)
        except subprocess.TimeoutExpired as exc:
            raise cli.GitWriteError("timed out") from exc

    monkeypatch.setattr(cli, "_git_write", timeout)
    _run_raw(_LATER["deliver"]("slow1401"), root)
    row = lanes.load_lanes(store)["lanes"]["slow1401"]
    assert checkout.exists() and row["worktree_state"] == lanes.STATUS_DELIVERED
