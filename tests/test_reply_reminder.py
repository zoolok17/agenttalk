"""A reply reminds its sender about answers still marked unread (#990)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from agenttalk import cli, store as store_mod
from agenttalk.store import Store


def run(root, *args):
    return cli.main(["--root", str(root), *args])


def seed(store, *, kind="question", answered=True, rid="q-own"):
    anchor = store.send(sender="alpha", recipient="beta", body="Please report.")
    store.send(sender="beta", recipient="alpha", kind=kind,
               body="Which direction?", meta={"request_id": rid})
    if answered:
        store.send(sender="alpha", recipient="beta", kind="note",
                   body="Use the revised direction.", meta={"request_id": rid})
    return anchor


def reply(root, anchor, *args):
    return run(root, "reply", "--from", "beta", "--to-id", anchor.id,
               "-m", "Work complete.", *args)


@pytest.mark.parametrize("quiet", [False, True])
def test_unread_answer_adds_only_one_stderr_line(store, tmp_path, capsysbinary, monkeypatch, quiet):
    anchor = seed(store)
    baseline = tmp_path / "drained"
    baseline.mkdir()
    shutil.copytree(store.dir, baseline / ".agenttalk")
    assert run(baseline, "drain", "--for", "beta") == 0
    capsysbinary.readouterr()
    # Both real sends get the same envelope, in separate stores.
    monkeypatch.setattr(store_mod, "_new_id", lambda: "20990101-000000-000000-test")
    monkeypatch.setattr(store_mod, "_now_iso", lambda: "2099-01-01T00:00:00+00:00")
    args = ["--quiet"] if quiet else []
    before = (store.cursor("alpha"), store.cursor("beta"), store.read_threadstate("beta"))
    baseline_rc = reply(baseline, anchor, *args)
    baseline_output = capsysbinary.readouterr()
    warned_rc = reply(store.root, anchor, *args)
    warned_output = capsysbinary.readouterr()
    assert baseline_rc == warned_rc == 0
    assert warned_output.out == baseline_output.out
    assert baseline_output.err == b""
    assert warned_output.err == (
        b"agenttalk reply: the answer to your question q-own is still marked unread; "
        b"if wrapped, let the wrapper deliver it.\n"
    )
    assert (store.cursor("alpha"), store.cursor("beta"), store.read_threadstate("beta")) == before
    assert store.messages_for("alpha")[-1].body == "Work complete."


def test_scoped_wait_shows_answer_but_reminder_still_describes_unread_mark(store, capsys):
    anchor = seed(store)
    assert run(store.root, "wait", "--for", "beta", "--to-request", "q-own", "--timeout", "1") == 0
    assert "Use the revised direction." in capsys.readouterr().out
    before = (store.cursor("beta"), store.read_threadstate("beta"))
    assert reply(store.root, anchor) == 0
    err = capsys.readouterr().err
    assert "q-own is still marked unread" in err
    assert "missed" not in err and "did not read" not in err
    assert (store.cursor("beta"), store.read_threadstate("beta")) == before


@pytest.mark.parametrize("state", ["no-question", "unanswered", "drained", "closed", "review", "other-seat"])
def test_no_reminder_without_own_reply_waiting_question(store, capsys, state):
    if state in {"no-question", "other-seat"}:
        anchor = store.send(sender="alpha", recipient="beta", body="Please report.")
        if state == "other-seat":
            store.send(sender="alpha", recipient="beta", kind="question", body="Which direction?",
                       meta={"request_id": "q-other"})
            store.send(sender="beta", recipient="alpha", kind="note", body="Revised direction.",
                       meta={"request_id": "q-other"})
    else:
        anchor = seed(store, kind="review-request" if state == "review" else "question",
                      answered=state != "unanswered")
        if state == "review":
            store.send(sender="alpha", recipient="beta", kind="review-result", body="More information?",
                       meta={"request_id": "q-own", "status": "needs-info"})
        elif state == "drained":
            assert run(store.root, "drain", "--for", "beta") == 0
        elif state == "closed":
            store.close_thread("beta", "q-own")
    capsys.readouterr()
    assert reply(store.root, anchor) == 0
    assert capsys.readouterr().err == ""


def test_many_answers_produce_one_reminder(store, capsys):
    anchor = seed(store)
    seed(store, rid="q-second")
    assert reply(store.root, anchor) == 0
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "still marked unread" in err
    assert "q-own" in err or "q-second" in err


def test_stored_question_id_cannot_add_terminal_lines(store, capsys):
    anchor = seed(store, rid="q-legacy\n\x1b[31m")
    assert reply(store.root, anchor) == 0
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "\x1b" not in err
    assert r"q-legacy\u000a\u001b" in err


def test_reply_json_remains_an_unknown_option(store, capsys):
    anchor = seed(store)
    with pytest.raises(SystemExit) as exc:
        reply(store.root, anchor, "--json")
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "unrecognized arguments: --json" in output.err
    assert "still marked unread" not in output.err


@pytest.mark.parametrize("anchor_mode", ["id", "request", "latest"])
def test_reminder_reuses_anchor_history_read(store, monkeypatch, capsys, anchor_mode):
    anchor = seed(store)
    scans = []
    original = Store._scan_messages_with_paths

    def counted_scan(self, *args, **kwargs):
        scans.append(self.root)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Store, "_scan_messages_with_paths", counted_scan)
    anchors = {"id": ["--to-id", anchor.id], "request": ["--to-request", "q-own"], "latest": []}
    assert run(store.root, "reply", "--from", "beta", "-m", "Done.", *anchors[anchor_mode]) == 0
    assert "still marked unread" in capsys.readouterr().err
    # Routing reads once; Store.send reads no history for publication order when
    # the order already lists every message (#171). The reminder must not add a
    # second history read, with any anchor choice.
    assert scans == [store.root]


@pytest.mark.parametrize("case", ["dry-run", "empty-body", "invalid-answer", "control-answer", "superseded"])
def test_no_reminder_for_unsent_reply_or_nonanswer(store, capsys, case):
    anchor = seed(store, answered=case != "control-answer")
    if case == "invalid-answer":
        answer = store.messages_for("beta")[-1]
        path = store.messages_dir / f"{answer.id}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["from"] = "unregistered"
        path.write_text(json.dumps(record), encoding="utf-8")
    elif case == "control-answer":
        store.send(sender="alpha", recipient="beta", kind="composing", body="Still thinking.",
                   meta={"request_id": "q-own"})
    elif case == "superseded":
        store.send(sender="beta", recipient="alpha", kind="rescind", body="No longer needed.",
                   meta={"request_id": "q-own"})
    capsys.readouterr()
    if case == "empty-body":
        assert run(store.root, "reply", "--from", "beta", "--to-id", anchor.id, "-m", "") == 2
    else:
        assert reply(store.root, anchor, *(["--dry-run"] if case == "dry-run" else [])) == 0
    assert "still marked unread" not in capsys.readouterr().err


def test_broadcast_question_answer_is_also_reminded(store, capsys):
    anchor = store.send(sender="alpha", recipient="beta", body="Please report.")
    assert run(store.root, "broadcast", "--from", "beta", "--all", "--kind", "question",
               "--meta", "request_id=q-broadcast", "-m", "Which direction?") == 0
    question = store.messages_for("alpha")[-1]
    store.send(sender="alpha", recipient="beta", kind="note", body="Revised direction.",
               meta={"request_id": question.meta["request_id"]})
    capsys.readouterr()
    assert reply(store.root, anchor) == 0
    assert f"question {question.meta['request_id']} is still marked unread" in capsys.readouterr().err


def test_wrapped_call_receives_reminder_on_stderr_without_moving_cursor(store):
    anchor = seed(store)
    before = (store.cursor("alpha"), store.cursor("beta"), store.read_threadstate("beta"))
    env = dict(os.environ, AGENTTALK_WRAPPER_GENERATION="test-generation",
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    result = subprocess.run(
        [sys.executable, "-m", "agenttalk", "--root", str(store.root), "reply", "--from", "beta",
         "--to-id", anchor.id, "--kind", "task-response", "--meta", "status=done", "-m", "Done."],
        env=env, capture_output=True, check=False,
    )
    assert result.returncode == 0
    assert b"AGENTTALK :: REPLY" in result.stdout
    assert b"q-own is still marked unread; if wrapped, let the wrapper deliver it." in result.stderr
    assert b"drain" not in result.stderr and b"wait --" not in result.stderr
    assert (store.cursor("alpha"), store.cursor("beta"), store.read_threadstate("beta")) == before
