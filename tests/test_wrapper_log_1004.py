"""Regressions for the wrapper's quiet-turn diagnostic and lead guidance."""

import contextlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import run, session


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_zero_recognised_events_warns_once_without_output(tmp_path, capsys, cli):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    state = session.SessionState(cli=cli, claude_session_id="test-session" if cli == "claude" else None)
    secret = "PRIVATE-UNRECOGNISED-CHILD-CONTENT"
    drive = run.make_drive(store, "beta", cli, state, [cli], spawn=lambda *_: [secret], render=True)
    record = {"id": "msg-1", "from": "alpha", "to": "beta", "kind": "question", "body": "hello"}
    drive(record)
    drive({**record, "id": "msg-2"})
    out, err = capsys.readouterr()
    lines = [line for line in err.splitlines() if "no events were recognised" in line]
    assert len(lines) == 1
    assert err.splitlines() == lines
    assert cli in lines[0]
    assert secret not in out + err
    assert str(tmp_path) not in lines[0]


@pytest.mark.parametrize("error", [OSError, ValueError])
@pytest.mark.parametrize("failure_point", ["write", "flush"])
def test_unavailable_error_log_does_not_end_or_retry_turn(tmp_path, error, failure_point):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    record = {"id": "msg-1", "from": "alpha", "to": "beta", "kind": "question", "body": "hello"}

    def make_drive():
        return run.make_drive(
            store,
            "beta",
            "codex",
            session.SessionState(cli="codex"),
            ["codex"],
            spawn=lambda *_: ["unrecognised"],
            render=False,
        )

    with open(os.devnull, "w", encoding="utf-8") as null:
        with contextlib.redirect_stderr(null):
            expected = make_drive()(record)

    class BrokenLog:
        writes = 0
        flushes = 0

        def write(self, text):
            self.writes += 1
            if failure_point == "write":
                raise error("log unavailable")

        def flush(self):
            self.flushes += 1
            if failure_point == "flush":
                raise error("log unavailable")

    log = BrokenLog()
    drive = make_drive()
    with contextlib.redirect_stderr(log):
        first = drive(record)
        second = drive({**record, "id": "msg-2"})
    assert (first.ok, first.failure_class) == (expected.ok, expected.failure_class)
    assert (second.ok, second.failure_class) == (expected.ok, expected.failure_class)
    assert log.writes == 1
    assert log.flushes == (1 if failure_point == "flush" else 0)


def test_recognised_event_does_not_warn(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    state = session.SessionState(cli="codex")
    lines = [json.dumps({"type": "turn.started"}), json.dumps({"type": "turn.completed"})]
    drive = run.make_drive(store, "beta", "codex", state, ["codex"], spawn=lambda *_: lines, render=False)
    drive({"id": "msg-1", "from": "alpha", "to": "beta", "kind": "question", "body": "hello"})
    assert "no events were recognised" not in capsys.readouterr().err


def test_missing_error_stream_does_not_end_quiet_turn(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])

    def make_drive():
        return run.make_drive(
            store,
            "beta",
            "codex",
            session.SessionState(cli="codex"),
            ["codex"],
            spawn=lambda *_: ["unrecognised"],
            render=False,
        )

    record = {"id": "msg-1", "from": "alpha", "to": "beta", "kind": "question", "body": "hello"}
    with open(os.devnull, "w", encoding="utf-8") as null, contextlib.redirect_stderr(null):
        expected = make_drive()(record)
    with contextlib.redirect_stderr(None):
        result = make_drive()(record)
    assert (result.ok, result.failure_class) == (expected.ok, expected.failure_class)


def test_real_child_replies_but_emits_no_recognised_events(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    question = store.send(sender="alpha", recipient="beta", kind="question", body="hello")
    answer = tmp_path / "reply.txt"
    answer.write_text("ok", encoding="utf-8")
    script = tmp_path / "quiet_model.py"
    script.write_text(
        "import subprocess, sys\n"
        "sys.stdin.read()\n"
        "result = subprocess.run([sys.executable, '-m', 'agenttalk', '--root', sys.argv[1], "
        "'reply', '--from', 'beta', '--to-id', sys.argv[2], '--file', sys.argv[3]], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "print('PRIVATE-UNRECOGNISED-CHILD-CONTENT', flush=True)\n"
        "raise SystemExit(result.returncode)\n",
        encoding="utf-8",
    )
    drive = run.make_drive(
        store,
        "beta",
        "codex",
        session.SessionState(cli="codex"),
        [sys.executable, str(script), str(tmp_path), question.id, str(answer)],
        agenttalk_preflight=lambda: None,
    )
    out_log, err_log = tmp_path / "out.log", tmp_path / "err.log"
    with out_log.open("w", encoding="utf-8") as stdout, err_log.open("w", encoding="utf-8") as stderr:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            drive(question.to_dict())
            drive(question.to_dict())
    out, err = out_log.read_text(encoding="utf-8"), err_log.read_text(encoding="utf-8")
    assert len(err.splitlines()) == 1 and "no events were recognised from codex" in err
    assert "PRIVATE-UNRECOGNISED-CHILD-CONTENT" not in out + err
    assert len([message for message in store.messages_for("alpha") if message.sender == "beta"]) == 2


def test_redirected_wrap_flushes_each_event_before_child_finishes(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    release = tmp_path / "release"
    script = tmp_path / "model.py"
    script.write_text(
        "import json, pathlib, sys, threading\n"
        "print(json.dumps({'type': 'turn.started'}), flush=True)\n"
        "print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'hello'}}), "
        "flush=True)\n"
        "gate = pathlib.Path(sys.argv[1])\n"
        "while not gate.exists(): threading.Event().wait(0.02)\n"
        "print(json.dumps({'type': 'turn.completed'}), flush=True)\n",
        encoding="utf-8",
    )
    log = tmp_path / "out.log"
    errors = tmp_path / "err.log"
    with log.open("wb") as out, errors.open("wb") as err:
        proc = subprocess.Popen(  # noqa: S603  # nosec B603 - fixed test-only program
            [
                sys.executable,
                "-m",
                "agenttalk",
                "--root",
                str(tmp_path),
                "wrap",
                "--for",
                "beta",
                "--cli",
                "codex",
                "--",
                sys.executable,
                str(script),
                str(release),
            ],
            cwd=tmp_path,
            env=os.environ.copy(),
            stdout=out,
            stderr=err,
        )
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                text = log.read_text(encoding="utf-8")
                if "[turn_started]" in text and "[model_output]" in text:
                    break
                assert proc.poll() is None, errors.read_text(encoding="utf-8")
                threading.Event().wait(0.02)
            else:
                pytest.fail("the redirected log did not receive both events during the turn")
            assert proc.poll() is None
            assert "[turn_finished]" not in text
            status = next(row for row in cli._gather_status(store)["agents"] if row["name"] == "beta")
            assert status["health"]["state"] == "working_turn"
            assert status["last_seen_seconds"] is not None
            future = datetime.now(timezone.utc) + timedelta(seconds=20)

            class FutureDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return future if tz is not None else future.replace(tzinfo=None)

            monkeypatch.setattr(cli, "datetime", FutureDatetime)
            later = next(row for row in cli._gather_status(store)["agents"] if row["name"] == "beta")
            assert later["last_seen_seconds"] >= status["last_seen_seconds"] + 19
            assert later["health"]["age_seconds"] >= status["health"]["age_seconds"] + 19
        finally:
            release.touch()
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=10)
    assert proc.returncode == 0, errors.read_text(encoding="utf-8")
    assert "[turn_finished]" in log.read_text(encoding="utf-8")


def test_brief_distinguishes_alive_from_works():
    brief = (Path(__file__).resolve().parents[1] / "docs/LEAD-SETUP-BRIEF.md").read_text(encoding="utf-8")
    section_5a = brief.split("### 5a.", 1)[1].split("### 5b.", 1)[0]
    section_5d = brief.split("### 5d.", 1)[1].split("## Step 6", 1)[0]
    section_12 = brief.split("## Step 12", 1)[1].split("## Where to read more", 1)[0]
    assert "agenttalk status" in section_5a and "alive" in section_5a
    assert ".err.log" in section_5d
    assert "alive" in section_12 and "works" in section_12 and "fresh question" in section_12
    assert "after more than five minutes without a health write" in section_12
    assert "out.log` should keep growing" not in section_12
