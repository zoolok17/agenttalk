import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from agenttalk import cli, web
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations


@pytest.fixture
def stopped(tmp_path, monkeypatch):
    root = tmp_path / "store"
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps({"schema_version": 1, "agents": {"beta": {"grade": "detection"}}}))
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(policy_file))
    monkeypatch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    store = Store(root)
    store.init(["alpha", "beta", "lead", "gamma"])
    store.set_operator_facing("lead")
    store.set_role("lead", "lead")
    policy = obligations.PolicySnapshot.from_mapping(
        {"schema_version": 1, "agents": {"beta": {"grade": "detection"}}}, "beta")
    starts = 0

    def run(*args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["--root", str(root), *args])
            except SystemExit as exc:
                code = exc.code
        assert code == 0, (args, code, out.getvalue(), err.getvalue())
        return out.getvalue()

    def wrapper(answer=False):
        nonlocal starts
        starts += 1
        fence = f"w{starts}"
        store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": fence,
                                     "wait_token": fence, "pid": os.getpid()})
        gate = obligations.DetectionCommitGate(store, "beta", policy, fence=fence)

        def drive(record):
            owed = record.get("owed_action")
            if answer and owed:
                Path(owed["draft_path"]).write_text("the answer", encoding="utf-8")
                run(*owed["argv"][3:], "--quiet")
            return loop.DriveOutcome(ok=True)

        loop.run_loop(store, "beta", drive, commit_gate=gate, clock=lambda: 0.0,
                      sleep=lambda _: None, max_polls=20 if answer else 12)

    def ask(rid, **meta):
        return store.send(sender="alpha", recipient="beta", kind="question", body=f"Question {rid}?",
                          meta={"request_id": rid, **meta})

    def items():
        return cli._collect_attention_items(store, for_agent="lead", roster=["alpha", "beta", "lead", "gamma"])

    for i in range(3):
        ask(f"q-{i}")
    wrapper()
    for i in range(3):
        run("rescind", "--from", "alpha", "--to-request", f"q-{i}")
    run("reply", "--from", "lead", "--to-request", "esc-owed-breaker-beta-1", "-m", "Seen")
    for item in items():
        run("attention", "defer", "--item", item["item_id"], "--until", "2999-01-01T00:00:00Z",
            "--reason", "later", "--from", "lead")
    wrapper()
    return store, run, wrapper, ask, items


def test_new_question_visible_everywhere(stopped):
    store, run, wrapper, ask, items = stopped
    old_count = json.loads(run("commit-gate", "--for", "beta", "--json", "status"))["open_obligations"]
    ask("q-new")
    wrapper()
    before = {p.relative_to(store.dir): p.read_bytes() for p in store.dir.rglob("*") if p.is_file()}
    obligations.read_stuck_questions(store)
    assert before == {p.relative_to(store.dir): p.read_bytes() for p in store.dir.rglob("*") if p.is_file()}
    card = next(i for i in items() if i["source"] == "stuck_question" and "q-new" in i["title"])
    assert "beta" in card["title"] and "alpha" in card["title"]
    assert "commit-gate --for beta reset" in card["recommendation"]
    attention = run("attention")
    assert "q-new" in attention and "commit-gate --for beta reset" in attention
    dashboard_card = next(i for i in web.build_attention(web.RootDescriptor(store, "team"))["items"]
                          if "q-new" in i["title"])
    assert "commit-gate --for beta reset" in dashboard_card["detail"]
    assert "q-new" in run("overview")
    status = json.loads(run("commit-gate", "--for", "beta", "--json", "status"))
    assert status["open_obligations"] == old_count + 1
    assert any(q["request_id"] == "q-new" for q in status["stuck_questions"])


def test_group_question_has_card(stopped):
    store, run, wrapper, ask, items = stopped
    run("roster", "set-group", "crew", "beta,gamma")
    run("broadcast", "--from", "alpha", "--to-group", "crew", "--kind", "question", "--subject", "group", "-m", "Who?")
    wrapper()
    assert len([i for i in items() if i["source"] == "stuck_question" and "beta" in i["title"]]) == 1


def test_operator_question_is_not_duplicated(stopped):
    store, run, wrapper, ask, items = stopped
    ask("q-op", needs_operator="true")
    wrapper()
    assert not any(i["source"] == "stuck_question" and "q-op" in i["title"] for i in items())
    assert any(i["source"] == "needs_operator" and "q-op" in str(i) for i in items())


def test_postponing_one_does_not_hide_later_question(stopped):
    store, run, wrapper, ask, items = stopped
    ask("q-first")
    wrapper()
    first = next(i for i in items() if i["source"] == "stuck_question" and "q-first" in i["title"])
    run("attention", "defer", "--item", first["item_id"], "--until", "2999-01-01T00:00:00Z",
        "--reason", "later", "--from", "lead")
    ask("q-later")
    ask("q-first")
    wrapper()
    shown = run("attention")
    assert "q-later" in shown
    assert shown.count("beta is stopped at question q-first from alpha") == 1
    same_request = [i for i in items() if i["source"] == "stuck_question" and "q-first" in i["title"]]
    assert len({i["item_id"] for i in same_request}) == 2


def test_reset_answers_each_waiting_question_once(stopped):
    store, run, wrapper, ask, items = stopped
    ask("q-one")
    ask("q-two")
    wrapper()
    assert len([i for i in items() if i["source"] == "stuck_question"]) == 2
    run("commit-gate", "--for", "beta", "reset", "--from", "lead", "--reason", "repaired")
    wrapper(answer=True)
    for rid in ("q-one", "q-two"):
        answers = [m for m in store.messages_for("alpha") if m.sender == "beta" and
                   (m.meta or {}).get("request_id") == rid]
        assert len(answers) == 1
    assert not any(i["source"] == "stuck_question" for i in items())
