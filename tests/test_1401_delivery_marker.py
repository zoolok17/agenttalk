"""Delivery must record removal before allowing a path to be reused."""

import json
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


@pytest.mark.parametrize("failure", ["git-refusal", "guard-refusal", "not-started"])
def test_git_refusal_restores_original_record(tmp_path, monkeypatch, failure):
    root, checkout, store = _delivered_while_held(tmp_path, "refuse1401")
    path = lanes.lanes_path(store)
    path.write_text(json.dumps(lanes.load_lanes(store), indent=1) + "\n", encoding="utf-8")
    before = path.read_bytes()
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

    monkeypatch.setattr(cli, "_git_write", refuse)
    _run_raw(_LATER["deliver"]("refuse1401"), root)
    assert checkout.exists() and lanes.lanes_path(store).read_bytes() == before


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
