"""Janitor and lane gc must agree on the publication marker."""

# ruff: noqa: F811  (estate is a pytest fixture)
import json
import os

import pytest

from agenttalk.cli import main
from test_janitor_active_lanes import checkout as make_checkout
from test_lanes import _assign_worktree, _repo, _run_raw
from test_worktree_release import _finished_lane, estate  # noqa: F401


@pytest.mark.parametrize("marker", ["absent", False, None, 0, [], {}, True, {"pending": True}])
@pytest.mark.parametrize("action", ["apply", "release"])
def test_janitor_keeps_unfinished_or_damaged_delivery(estate, capsys, marker, action):
    repo, checkout, _ = estate
    if action == "apply":
        checkout = make_checkout(repo, "one")
    _finished_lane(repo, checkout, "delivered")
    path = repo / ".agenttalk" / "state" / "lanes.json"
    data = json.loads(path.read_text())
    if marker != "absent":
        data["lanes"]["one"]["publish_pending"] = marker
    path.write_text(json.dumps(data))
    os.utime(checkout, (1_000_000_000, 1_000_000_000))
    args = ["--apply"] if action == "apply" else ["--release", str(checkout)]
    code = main(["--root", str(repo), "janitor", *args])
    output = capsys.readouterr().out
    finished = marker == "absent" or marker is False
    assert checkout.exists() is not finished, (code, output)
    if not finished:
        assert "lane" in output.lower(), output
        assert "`lane status`" in output


def test_gc_does_not_offer_invalid_delivery_commands(tmp_path, capsys):
    from agenttalk import lanes
    from agenttalk.store import Store

    repo, base = _repo(tmp_path)
    _assign_worktree(repo, base, "one")
    store = Store(repo)
    data = lanes.load_lanes(store)
    data["lanes"]["one"].update(status="delivered", publish_pending={})
    lanes.save_lanes(store, data)
    capsys.readouterr()
    assert _run_raw(["lane", "gc"], repo) == 0
    output = capsys.readouterr()
    assert "lane deliver --id" not in output.err
    assert "then run `lane gc` again" not in output.err
    assert "`lane status`" in output.err
    assert _run_raw(["lane", "status"], repo) == 0
