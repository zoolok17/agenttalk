"""Plain wraps participate in draft overlap checks without proving drafts."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.wrapper import draft_proof, run, unsent_drafts
from test_1076_snapshot_proof import AGENT, REFUSED, Journey


PLAIN = r"""
import sys, time
from pathlib import Path
from agenttalk import cli
from agenttalk.wrapper import run
root, draft, control = map(Path, sys.argv[1:])
def wait(name):
    deadline = time.monotonic() + 40
    while not (control / name).exists():
        if time.monotonic() > deadline:
            raise RuntimeError("timed out waiting for " + name)
        time.sleep(0.01)
def drive(**kwargs):
    (control / "ready").touch()
    wait("write")
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("private refused partial answer", encoding="utf-8")
    (control / "written").touch()
    wait("finish")
    return 0
run.run_wrapper = drive
raise SystemExit(cli.main(["--root", str(root), "wrap", "--for", "beta", "--cli", "codex", "--", sys.executable]))
"""


def wait_for(path, child):
    deadline = time.monotonic() + 40
    while not path.exists():
        assert child.poll() is None, f"plain wrap exited early: {child.returncode}"
        assert time.monotonic() < deadline, f"timed out waiting for {path.name}"
        time.sleep(0.01)


@pytest.mark.parametrize("plain_first", [False, True])
@pytest.mark.parametrize("plain_finishes_first", [False, True])
def test_plain_overlap_never_offers_refused_draft(tmp_path, plain_first, plain_finishes_first):
    journey = Journey(tmp_path)
    control = tmp_path / "control"
    control.mkdir()
    child = None

    def start():
        nonlocal child
        child = subprocess.Popen([sys.executable, "-c", PLAIN, str(tmp_path), str(journey.live), str(control)])
        wait_for(control / "ready", child)

    try:
        if plain_first:
            start()

        def loop_drive(_record):
            if not plain_first:
                start()
            (control / "write").touch()
            wait_for(control / "written", child)
            if plain_finishes_first:
                (control / "finish").touch()
                assert child.wait(timeout=40) == 0
            return True

        draft_proof.proving(journey.store, AGENT, loop_drive)({"id": "good-loop"})
        (control / "finish").touch()
        assert child.wait(timeout=40) == 0
        journey.lead(journey.next(), REFUSED)
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=10)


@pytest.mark.parametrize("failure", ["marker_os", "marker_raised", "flag_os", "flag_raised"])
def test_registration_failure_refuses_before_child_or_draft(tmp_path, monkeypatch, capsys, failure):
    journey = Journey(tmp_path)
    started = []
    monkeypatch.setattr(run, "run_wrapper", lambda **kwargs: started.append(True) or journey.write(REFUSED) or 0)
    error = OSError("disk full") if failure.endswith("os") else RuntimeError("registration failed")
    if failure.startswith("marker"):
        monkeypatch.setattr(draft_proof, "_atomic_write_text", lambda *a, **k: (_ for _ in ()).throw(error))
    else:
        turns = journey.proof.with_suffix(".turns")
        turns.mkdir(parents=True, exist_ok=True)
        (turns / "0000000000000000.json").write_text("{}", encoding="utf-8")
        original_touch = Path.touch

        def touch(path, *args, **kwargs):
            if path.suffix == ".overlapped":
                raise error
            return original_touch(path, *args, **kwargs)

        monkeypatch.setattr(Path, "touch", touch)
    result = cli.main(["--root", str(tmp_path), "wrap", "--for", AGENT, "--cli", "codex", "--", sys.executable])
    assert result == 2
    assert not started
    assert not journey.live.exists()
    turns = journey.proof.with_suffix(".turns")
    assert len(list(turns.glob("*.json"))) == (1 if failure.startswith("flag") else 0)
    err = capsys.readouterr().err
    assert "access" in err.lower()
    assert str(turns) in err  # the folder it could not write


def test_plain_wrap_does_not_prove_its_draft(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    monkeypatch.setattr(run, "run_wrapper", lambda **kwargs: journey.write(REFUSED) or 1)
    assert cli.main(["--root", str(tmp_path), "wrap", "--for", AGENT, "--cli", "codex", "--", sys.executable]) == 1
    assert unsent_drafts.eligible_task(journey.store, AGENT, journey.live) is None


def test_same_process_overlap_blocks_proof(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    monkeypatch.setattr(run, "run_wrapper", lambda **kwargs: journey.write(REFUSED) or 0)

    def loop_drive(_record):
        assert cli.main(["--root", str(tmp_path), "wrap", "--for", AGENT, "--cli", "codex", "--", sys.executable]) == 0
        return True

    draft_proof.proving(journey.store, AGENT, loop_drive)({"id": "good-loop"})
    journey.lead(journey.next(), REFUSED)


def test_plain_exception_cleans_registration(tmp_path, monkeypatch):
    journey = Journey(tmp_path)

    def fail(**kwargs):
        raise RuntimeError("child failed")

    monkeypatch.setattr(run, "run_wrapper", fail)
    with pytest.raises(RuntimeError, match="child failed"):
        cli.main(["--root", str(tmp_path), "wrap", "--for", AGENT, "--cli", "codex", "--", sys.executable])
    turns = journey.proof.with_suffix(".turns")
    assert not list(turns.glob("*.json"))
    assert not list(turns.glob("*.overlapped"))
