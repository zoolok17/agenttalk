"""`agenttalk task --fresh` (#475): one work order starts on a new conversation. Stand-ins and throwaway stores only."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from _wrap_loop import run_wrapped_loop

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, run, session
from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot

OLD = {"claude": "11111111-1111-4111-8111-111111111111", "codex": "thread-old"}


def _store(tmp_path: Path, version: str | None = "0.115.0") -> Store:
    s = Store(tmp_path)
    s.init(["lead", "beta", "gamma"])
    s.set_operator_facing("lead")
    if version is not None:
        s.health_path("beta").write_text(json.dumps({"agenttalk_version": version}), encoding="utf-8")
    return s


def _task(s: Store, body: str, *extra: str) -> int:
    return cli.main(["--root", str(s.root), "task", "--from", "lead", "--to", "beta", "-m", body, "--quiet", *extra])


def _queue(s: Store, *bodies: str) -> dict[str, str]:
    for body in bodies:
        assert _task(s, body, *(["--fresh"] if body == "B" else [])) == 0
    return {m.body: m.id for m in s.messages_for("beta")}


def _state(s: Store, cli_name: str) -> session.SessionState:
    state = session.SessionState(cli=cli_name, turns=5, resume_available=True)
    setattr(state, "claude_session_id" if cli_name == "claude" else "codex_thread_id", OLD[cli_name])
    session.save_session(s, "beta", state)
    return state


def _load(s: Store) -> session.SessionState:
    return session.SessionState(**json.loads((s.state_dir / "beta.wrapper-session.json").read_text("utf-8")))


def _save(s: Store):
    return lambda st: session.save_session(s, "beta", st)


def _broken(state) -> None:
    raise OSError("disk full")


def _drive(s: Store, state, calls: list):
    """The real drive, with a stand-in for the AI program: remembers which conversation each task went to."""
    def spawn(argv, stdin):
        body = next(b for b in "ABC?" if b == "?" or f'"body": "{b}"' in (stdin or " ".join(argv)))
        calls.append((body, " ".join(argv)))
        lines = [{"type": "thread.started", "thread_id": f"thread-{body}"}] if state.cli == "codex" else []
        lines += ([{"type": "turn.started"}, {"type": "turn.completed"}] if state.cli == "codex" else
                  [{"type": "stream_event", "event": {"type": "message_start"}},
                   {"type": "stream_event", "event": {"type": "message_stop"}}])
        return [json.dumps(line) for line in lines]

    return run.make_drive(s, "beta", state.cli, state, [state.cli], render=False, clock=lambda: 0.0,
                          persist=_save(s), spawn=spawn)


def _listen(s: Store, state, calls: list, *, save=None, polls=8, told=None, gate=None, before=None):
    told = set() if told is None else told

    def prepare(record):
        ready = run.fresh_before(s, "beta", state, save or _save(s), record, told)
        if before is not None:
            before(record)
        return ready

    loop.run_loop(s, "beta", _drive(s, state, calls), prepare_head=prepare, max_polls=polls, commit_gate=gate,
                  clock=lambda: 0.0, sleep=lambda _: None)


def _notes(s: Store) -> list:
    return [m for m in s.messages_for("lead") if (m.meta or {}).get("fresh_held_for")]


def _backups(s: Store) -> list:
    return list(s.state_dir.glob("beta.wrapper-session.before-fresh-msg-*"))


def _gate(s: Store) -> DetectionCommitGate:
    s.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "test", "wait_token": "test",
                             "pid": os.getpid()})
    policy = PolicySnapshot.from_mapping(
        {"schema_version": 1, "agents": {"beta": {"grade": DETECTION_GRADE}}}, "beta")
    return DetectionCommitGate(s, "beta", policy, fence="test")


@pytest.mark.parametrize("cli_name", ["claude", "codex"])
def test_only_the_marked_task_starts_a_new_conversation(tmp_path, cli_name):
    s = _store(tmp_path)
    ids = _queue(s, "A", "B", "C")
    state, calls = _state(s, cli_name), []
    _listen(s, state, calls)
    assert [body for body, _ in calls] == ["A", "B", "C"]
    first, marked, after = (argv for _, argv in calls)
    assert OLD[cli_name] in first
    assert OLD[cli_name] not in marked and "resume" not in marked
    assert "resume" in after and OLD[cli_name] not in after
    assert state.fresh_request_id == f"msg-{ids['B']}" and len(_backups(s)) == 1 and not _notes(s)


@pytest.mark.parametrize("cli_name", ["claude", "codex"])
def test_a_failed_save_holds_the_task_tells_the_sender_once_and_heals(tmp_path, cli_name):
    s = _store(tmp_path)
    ids = _queue(s, "A", "B", "C")
    state, calls = _state(s, cli_name), []
    _listen(s, state, calls, save=_broken)
    assert [body for body, _ in calls] == ["A"] and s.cursor("beta") == ids["A"]
    assert not s.attempt_record("beta", ids["B"]) and s.read_gateway_held("beta") == ids["B"]
    (note,) = _notes(s)
    assert note.kind == "note" and note.meta["fresh_held_for"] == ids["B"]
    assert "disk full" in note.body and "do not send it again" in note.body and ids["B"] in note.body

    state = _load(s)  # a restart while the task is held
    _listen(s, state, calls, save=_broken)
    assert [body for body, _ in calls] == ["A"] and len(_notes(s)) == 1

    state = _load(s)
    _listen(s, state, calls)
    assert [body for body, _ in calls] == ["A", "B", "C"]
    assert "resume" not in calls[1][1] and len(_backups(s)) == 1


@pytest.mark.parametrize("cli_name", ["claude", "codex"])
def test_a_restart_between_saving_and_delivery_neither_resets_again_nor_loses_the_task(tmp_path, cli_name):
    s = _store(tmp_path)
    ids = _queue(s, "A", "B", "C")
    state, calls = _state(s, cli_name), []

    def die_on_b(record):
        if record["id"] == ids["B"]:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _listen(s, state, calls, before=die_on_b)
    saved = _load(s)
    assert [body for body, _ in calls] == ["A"] and saved.fresh_request_id == f"msg-{ids['B']}"
    fresh_id = saved.claude_session_id
    _listen(s, saved, calls)
    assert [body for body, _ in calls] == ["A", "B", "C"] and len(_backups(s)) == 1
    assert "resume" not in calls[1][1] and (cli_name == "codex" or fresh_id in calls[1][1])


@pytest.mark.parametrize("policy", [False, True])
def test_a_held_task_is_not_run_with_or_without_a_policy(tmp_path, policy):
    s = _store(tmp_path)
    ids = _queue(s, "B")
    state, calls = _state(s, "claude"), []
    _listen(s, state, calls, save=_broken, gate=_gate(s) if policy else None)
    assert not calls and s.cursor("beta") != ids["B"] and len(_notes(s)) == 1
    _listen(s, state, calls, gate=_gate(s) if policy else None, polls=1)
    assert [body for body, _ in calls] == ["B"] and OLD["claude"] not in calls[0][1]


@pytest.mark.parametrize("policy", [False, True])
def test_a_held_task_that_is_cancelled_is_let_go_without_a_turn(tmp_path, policy):
    s = _store(tmp_path)
    ids = _queue(s, "B")
    state, calls = _state(s, "claude"), []
    _listen(s, state, calls, save=_broken)
    command = _notes(s)[0].body.split("cancel it: ")[1].split()  # the command exactly as the sender reads it
    assert command[:3] == ["agenttalk", "rescind", "--to-request"]
    assert cli.main(["--root", str(s.root), "rescind", "--from", "lead", "--to-request", command[3],
                     "-m", "given up"]) == 0
    _listen(s, state, calls, save=_broken, gate=_gate(s) if policy else None)
    assert "B" not in [body for body, _ in calls] and s.cursor("beta") >= ids["B"]


def _cancel(s: Store, message_id: str) -> None:
    rid = next(m for m in s.messages_for("beta") if m.id == message_id).meta["request_id"]
    assert cli.main(["--root", str(s.root), "rescind", "--from", "lead", "--to-request", rid, "-m", "no"]) == 0


@pytest.mark.parametrize("policy", [False, True])
def test_a_task_cancelled_before_the_save_recovers_is_not_reset_for_or_run(tmp_path, policy):
    s = _store(tmp_path)
    ids = _queue(s, "B")
    state, calls = _state(s, "claude"), []
    _listen(s, state, calls, save=_broken)
    _cancel(s, ids["B"])
    _listen(s, state, calls, gate=_gate(s) if policy else None)  # the save works again
    assert "B" not in [body for body, _ in calls] and s.cursor("beta") >= ids["B"]
    assert state.claude_session_id == OLD["claude"] and not state.fresh_request_id


@pytest.mark.parametrize("policy", [False, True])
def test_a_one_shot_lets_a_cancelled_task_go(tmp_path, policy):
    s = _store(tmp_path)
    assert _task(s, "B", "--fresh", "--meta", "request_id=one-shot-1") == 0
    message = s.messages_for("beta")[0]
    state, calls = _state(s, "claude"), []

    def listen(save):
        return loop.run_loop(s, "beta", _drive(s, state, calls), only_request_id="one-shot-1",  # no-gate: one-shot
                             max_turns=1, max_polls=4, clock=lambda: 0.0, sleep=lambda _: None,
                             commit_gate=_gate(s) if policy else None,
                             prepare_head=lambda r: run.fresh_before(s, "beta", state, save, r, set()))

    listen(_broken)
    _cancel(s, message.id)
    listen(_save(s))
    assert not calls and state.claude_session_id == OLD["claude"]


@pytest.mark.parametrize("failed_first", [False, True])
def test_a_change_of_roles_never_sends_a_fresh_task_to_the_old_conversation(tmp_path, monkeypatch, failed_first):
    s = _store(tmp_path)
    ids = _queue(s, "B")
    state, calls = _state(s, "claude"), []
    if failed_first:  # not even a saved notice to remember it by
        with monkeypatch.context() as patch:
            patch.setattr(Store, "send", lambda *a, **k: (_ for _ in ()).throw(OSError("busy")))
            _listen(s, state, calls, save=_broken)
    s.set_operator_facing("gamma")
    assert "lead" not in s.protected_agents()
    _listen(s, _load(s), calls, save=_broken)
    assert not calls and s.cursor("beta") != ids["B"]
    _listen(s, _load(s), calls)
    assert [body for body, _ in calls] == ["B"] and OLD["claude"] not in calls[0][1]


def _damage(s: Store) -> None:
    (s.messages_dir / "29990101-000000-000000-zzzz.json").write_text("{broken", encoding="utf-8")


def test_a_damaged_later_file_holds_the_task_because_it_may_cancel_it(tmp_path):
    s = _store(tmp_path)
    ids = _queue(s, "B")
    _damage(s)
    state, calls = _state(s, "claude"), []
    _listen(s, state, calls)
    assert not calls and s.cursor("beta") != ids["B"] and not state.fresh_request_id


def test_a_proven_cancellation_counts_although_another_file_is_damaged(tmp_path):
    s = _store(tmp_path)
    ids = _queue(s, "B")
    _cancel(s, ids["B"])
    _damage(s)
    state, calls = _state(s, "claude"), []
    _listen(s, state, calls)
    assert "B" not in [body for body, _ in calls] and s.cursor("beta") >= ids["B"] and not state.fresh_request_id


def test_fresh_with_a_hand_written_broadcast_id_is_refused(tmp_path, capsys):
    s = _store(tmp_path)
    assert _task(s, "B", "--fresh", "--meta", "broadcast_id=b-1") == 2
    assert "one agent only" in capsys.readouterr().err and not s.messages_for("beta")


def test_a_broadcast_cannot_carry_the_mark(tmp_path, capsys):
    s = _store(tmp_path)
    root = ["--root", str(s.root)]
    for command in (["broadcast", "--from", "lead", "--all", "--kind", "task"],
                    ["send", "--from", "lead", "--to", "beta", "--kind", "note"]):
        assert cli.main([*root, *command, "-m", "B", "--meta", "fresh_start=1"]) == 2
        assert "agenttalk task --fresh" in capsys.readouterr().err
    assert not s.messages_for("beta")
    state = _state(s, "claude")  # a copy written by an older version
    record = {"id": "x", "kind": "task", "from": "lead", "meta": {"fresh_start": "1", "broadcast_id": "b-1"}}
    assert run.fresh_before(s, "beta", state, _broken, record, set()) is True


def test_a_fresh_task_is_decided_on_one_reading_of_the_receiver(tmp_path, capsys, monkeypatch):
    s = _store(tmp_path, "0.114.0")
    reads, read_text = [], Path.read_text

    def changing(path, *args, **kwargs):
        if path != s.health_path("beta"):
            return read_text(path, *args, **kwargs)
        reads.append(path)
        return json.dumps({"agenttalk_version": "0.115.0" if len(reads) > 1 else "0.114.0"})

    monkeypatch.setattr(Path, "read_text", changing)
    assert _task(s, "B", "--fresh", "--force") == 2 and len(reads) == 1
    assert not s.messages_for("beta")


def test_through_the_normal_wrap_gate_only_the_marked_task_is_reset(tmp_path):
    s = _store(tmp_path)
    ids = _queue(s, "A", "B", "C")
    _state(s, "codex")
    seen = []

    def drive(record):
        seen.append((record["id"], _load(s).fresh_request_id))
        return True

    run_wrapped_loop(s, "beta", drive)
    rid = f"msg-{ids['B']}"
    assert seen == [(ids["A"], ""), (ids["B"], rid), (ids["C"], rid)]


def test_a_one_shot_holds_the_task_too(tmp_path):
    s = _store(tmp_path)
    assert _task(s, "B", "--fresh", "--meta", "request_id=one-shot-1") == 0
    state, calls = _state(s, "claude"), []
    loop.run_loop(s, "beta", _drive(s, state, calls), only_request_id="one-shot-1", max_turns=1,  # no-gate: one-shot
                  max_polls=4, clock=lambda: 0.0, sleep=lambda _: None,
                  prepare_head=lambda r: run.fresh_before(s, "beta", state, _broken, r, set()))
    assert not calls and len(_notes(s)) == 1


@pytest.mark.parametrize("version,words", [
    ("0.114.0", "runs agenttalk 0.114.0"), (None, "has not started yet"), ("", "health record has no version")])
@pytest.mark.parametrize("force", [False, True])
def test_an_old_or_unknown_receiver_is_refused_and_nothing_is_sent(tmp_path, capsys, version, words, force):
    s = _store(tmp_path, version)
    assert _task(s, "B", "--fresh", *(["--force"] if force else [])) == 2
    err = capsys.readouterr().err
    assert "refusing --fresh" in err and words in err and "Nothing was sent" in err
    assert not s.messages_for("beta")


def test_the_option_is_only_for_a_task_and_only_a_task_counts(tmp_path, capsys):
    s = _store(tmp_path)
    root = ["--root", str(s.root)]
    for command in (["send", "--from", "lead", "--to", "beta", "-m", "x"],
                    ["broadcast", "--from", "lead", "--all", "-m", "x"]):
        with pytest.raises(SystemExit):
            cli.main([*root, *command, "--fresh"])
        assert "only for `agenttalk task`" in capsys.readouterr().err
    assert _task(s, "B", "--meta", "fresh_start=1") == 2
    assert cli.main([*root, "task", "--from", "gamma", "--to", "beta", "-m", "B", "--fresh"]) == 2
    assert not s.messages_for("beta")
    for sender, kind in (("lead", "note"), ("lead", "question")):
        s.send(sender=sender, recipient="beta", body="x", kind=kind, meta={"fresh_start": "1"})
    state = _state(s, "claude")
    for message in s.messages_for("beta"):
        record = {"id": message.id, "kind": message.kind, "from": message.sender, "meta": message.meta}
        assert run.fresh_before(s, "beta", state, _broken, record, set()) is True
    assert state.claude_session_id == OLD["claude"]
