"""Unreadable turn markers must not stop a turn or make its draft provable."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agenttalk.wrapper import draft_proof
from test_1076_snapshot_proof import AGENT, Journey


def _run_with_marker(journey):
    called = []

    def drive(_record):
        called.append(True)
        journey.write("answer")
        return True

    assert draft_proof.proving(journey.store, AGENT, drive)({"id": "turn"}) is True
    assert called == [True]
    digest = hashlib.sha256(b"answer").hexdigest()
    assert not draft_proof.offerable(journey.store, AGENT, journey.live, digest)


def _fifo_scenario(root):
    journey = Journey(root)
    turns = journey.proof.with_suffix(".turns")
    turns.mkdir(parents=True, exist_ok=True)
    marker = turns / "other.json"
    os.mkfifo(marker)
    _run_with_marker(journey)
    assert marker.exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX os.mkfifo; Windows has no FIFO")
def test_fifo_marker_without_writer_does_not_block_or_prove(tmp_path):
    script = (
        "import sys; from pathlib import Path; "
        f"sys.path.insert(0, {str(Path(__file__).parent)!r}); "
        "from test_1076_fifo_marker import _fifo_scenario; _fifo_scenario(Path(sys.argv[1]))"
    )
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_rejected_marker_is_kept_and_turn_proves_nothing(tmp_path, monkeypatch):
    journey = Journey(tmp_path)
    turns = journey.proof.with_suffix(".turns")
    turns.mkdir(parents=True, exist_ok=True)
    marker = turns / "other.json"
    marker.write_text('{"pid": 1, "start": "gone"}', encoding="utf-8")
    original = draft_proof.reply_transport._read_bounded_regular
    rejected = []

    def reader(path, limit):
        if path == marker:
            rejected.append(path)
            return None
        return original(path, limit)

    monkeypatch.setattr(draft_proof.reply_transport, "_read_bounded_regular", reader)
    monkeypatch.setattr(draft_proof, "_owner_identity_gone", lambda *_: True)
    _run_with_marker(journey)
    assert marker.exists()
    assert len(rejected) >= 2
