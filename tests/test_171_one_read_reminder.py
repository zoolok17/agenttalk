"""#171 step A: the "you owe an open decision-request" reminder uses the history that the send reads anyway.

`agenttalk send` read every stored message twice: once for the reminder and once for itself. What the reminder says,
when it is printed and what happens when a read fails stay as they were.
"""

import builtins
import contextlib
import hashlib
import io
import json
import os
import pathlib
from collections import Counter
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop
from agenttalk.wrapper.obligations import DetectionCommitGate, PolicySnapshot
from test_1069_tagged_reask import _cli, _ok, _team

SEND = ["send", "--from", "alpha", "--to", "lead", "-m", "work"]
OWED = {"proposal": ("proposal", {}), "operator escalation": ("question", {"needs_operator": "true"})}


def _warning(*labels):
    return (
        f"agenttalk send: warning: you owe lead an open decision-request ({', '.join(labels)}) — answer or rescind it "
        "before unrelated traffic (this message was still sent).\n"
    )


def _ask(store, label, rid):
    kind, meta = OWED[label]
    return store.send(sender="lead", recipient="alpha", kind=kind, body="decide", meta={"request_id": rid, **meta})


def _roster_revision(store):
    cfg = store.load_config()
    roster = {"agents": cfg["agents"], "roles": cfg["roles"], "operator_facing": cfg.get("operator_facing")}
    text = json.dumps(roster, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture
def team(tmp_path):
    return _team(tmp_path)


@pytest.fixture
def run(team, capsys):
    return lambda *argv: _cli(capsys, team.root, *argv)


@contextlib.contextmanager
def _opened_messages(monkeypatch, store):
    """How often each message file is opened for reading."""
    opened = Counter()
    io_open, builtin_open, os_open = io.open, builtins.open, os.open

    def record(path):
        if isinstance(path, (str, bytes, os.PathLike)):
            path = Path(os.fsdecode(path))
            if path.parent == store.messages_dir and path.suffix == ".json":
                opened[path.name] += 1

    def watched(real):
        def opener(path, mode="r", *args, **kwargs):
            if "r" in mode or "+" in mode:
                record(path)
            return real(path, mode, *args, **kwargs)

        return opener

    def watched_os_open(path, flags, *args, **kwargs):
        if not flags & os.O_WRONLY:
            record(path)
        return os_open(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(io, "open", watched(io_open))
        if hasattr(pathlib, "_NormalAccessor"):  # Python 3.10
            patch.setattr(pathlib._NormalAccessor, "open", staticmethod(watched(io_open)))
        patch.setattr(builtins, "open", watched(builtin_open))
        patch.setattr(os, "open", watched_os_open)
        yield opened


@pytest.mark.parametrize("wrapped", [False, True], ids=["fresh", "wrapped"])
@pytest.mark.parametrize("kind, reads", [("message", 1), ("review-request", 2)])  # a review also reads for its epoch
def test_a_send_reads_the_history_once_for_itself_and_the_reminder(team, run, monkeypatch, kind, reads, wrapped):
    _ask(team, "proposal", "pp-1")
    if wrapped:
        gate = DetectionCommitGate(team, "alpha", PolicySnapshot.inactive("alpha"), fence="test")
        loop.run_loop(
            team, "alpha", lambda rec: True, clock=lambda: 0.0, sleep=lambda _: None, max_polls=1, commit_gate=gate
        )
        assert (team.state_dir / "owed-action" / "ledger.json").is_file()
    for index in range(5):
        team.send(sender="lead", recipient="alpha", body=f"good {index}")
    damaged = team.send(sender="lead", recipient="alpha", body="damaged")
    (team.messages_dir / f"{damaged.id}.json").write_text("{broken", encoding="utf-8")
    stored = {path.name for path in team.messages_dir.glob("*.json")}
    with _opened_messages(monkeypatch, team) as opened:
        rc, _, err = run(*SEND, "--kind", kind)
    assert rc == 0 and _warning("proposal pp-1") in err
    assert {name: opened[name] for name in stored} == dict.fromkeys(stored, reads)


@pytest.mark.parametrize("label", OWED)
def test_the_reminder_names_the_owed_decision_but_not_the_one_this_send_answers(team, run, label):
    _ask(team, label, "ask-1")
    _, _, err = run(*SEND, "--meta", "request_id=other")
    assert err == _warning(f"{label} ask-1")
    second = _ask(team, label, "ask-2")
    # Only the request id closes a decision: an answer that names just the message leaves it open, so it is named.
    _, _, err = run(*SEND, "--meta", f"in_reply_to={second.id}")
    assert err == _warning(f"{label} ask-1", f"{label} ask-2")
    _, _, err = run(*SEND, "--meta", "request_id=ask-1")
    assert err == _warning(f"{label} ask-2")


def test_the_reminder_is_worked_out_before_the_publication_lock(team, run, monkeypatch):
    _ask(team, "proposal", "pp-1")
    real_lock, real_notice, locked, seen = Store._message_publication_lock, cli._owed_decision_notice, [], []

    @contextlib.contextmanager
    def lock(self, **kwargs):
        with real_lock(self, **kwargs):
            locked.append(True)
            try:
                yield
            finally:
                locked.pop()

    def notice(*args):
        seen.append(bool(locked))
        return real_notice(*args)

    monkeypatch.setattr(Store, "_message_publication_lock", lock)
    monkeypatch.setattr(cli, "_owed_decision_notice", notice)
    _, _, err = run(*SEND)
    assert err == _warning("proposal pp-1") and seen == [False]


def test_a_send_that_holds_the_settings_lock_still_gives_the_reminder(team, run):
    """A send for an earlier request of someone else runs again under the settings lock."""
    _ask(team, "proposal", "pp-1")
    origin = ["--meta", "origin_request_id=r-1", "--meta", "origin_inbound_id=m-1"]
    rc, _, err = run(*SEND, *origin, "--meta", f"expected_roster_revision={_roster_revision(team)}")
    assert rc == 0 and err == _warning("proposal pp-1")


def _failing_reads(monkeypatch, failures):
    real, calls = Store.valid_messages, []

    def read(self):
        calls.append(1)
        if len(calls) <= failures:
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return real(self)

    monkeypatch.setattr(Store, "valid_messages", read)
    return calls


def test_one_failed_read_costs_the_reminder_and_not_the_send(team, run, monkeypatch):
    _ask(team, "proposal", "pp-1")
    calls = _failing_reads(monkeypatch, 1)
    rc, _, err = run(*SEND)
    assert rc == 0 and err == "" and len(calls) == 2
    assert [m.body for m in team.messages_for("lead")] == ["work"]


def test_a_second_failed_read_stops_the_send_without_a_reminder(team, run, monkeypatch):
    _ask(team, "proposal", "pp-1")
    with monkeypatch.context() as broken:
        calls = _failing_reads(broken, 2)
        rc, _, err = run(*SEND)
    assert rc == 2 and "invalid start byte" in err and "you owe" not in err
    assert len(calls) == 2 and not team.messages_for("lead")


def test_another_caller_of_send_gets_no_second_read(team, monkeypatch):
    calls = _failing_reads(monkeypatch, 1)
    with pytest.raises(UnicodeDecodeError):
        team.send(sender="alpha", recipient="lead", body="work")
    assert len(calls) == 1


def test_a_request_that_cannot_be_read_for_a_moment_is_left_out_of_the_reminder(team, run, monkeypatch):
    _ask(team, "proposal", "pp-1")
    hidden = _ask(team, "proposal", "pp-2")
    real, looks = Path.read_text, []

    def read_text(self, *args, **kwargs):
        if self.stem == hidden.id and not looks:
            looks.append(1)
            raise PermissionError("busy")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    rc, _, err = run(*SEND)
    assert rc == 0 and err == _warning("proposal pp-1") and looks


def test_a_refused_send_gives_no_reminder(team, run):
    _ask(team, "proposal", "pp-1")
    question = [*SEND, "--kind", "question", "--meta", "request_id=q-1"]
    _ok(run(*question))
    _ok(run("rescind", "--from", "alpha", "--to-request", "q-1", "-m", "cancelled"))
    rc, _, err = run(*question)
    assert rc == 3 and "you owe" not in err and "was rescinded" in err
