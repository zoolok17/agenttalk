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


def _damage(s: Store) -> None:
    (s.messages_dir / "29990101-000000-000000-zzzz.json").write_text("{broken", encoding="utf-8")


def _no_backup(*args):
    raise OSError("no backup")


def _role_lost(s: Store) -> None:
    s.set_operator_facing("gamma")


# Each row: what happens before the wrapper looks, the outcome, and the reason the sender reads while it waits.
TABLE = {
    "cancelled": (["cancel"], "gone", ""),
    "cancelled, another file damaged": (["cancel", "damage"], "gone", ""),
    "cancelled after a failed try": (["failed try", "cancel"], "gone", ""),
    "cancelled, role lost": (["role", "cancel"], "gone", ""),
    "fresh start works": ([], "runs", ""),
    "already saved": (["saved"], "runs", ""),
    "already saved, role lost since": (["saved", "role"], "runs", ""),
    "cannot tell whether cancelled": (["damage"], "waits", "a damaged message file may be its cancellation"),
    "cannot tell, already saved": (["saved", "damage"], "waits", "a damaged message file may be its cancellation"),
    "role lost before the first try": (["role"], "waits", "lead is no longer the lead or the liaison"),
    "role lost after a failed try": (["failed try", "role"], "waits", "disk full"),
    "role lost after an unreadable save": (["unknown save", "role"], "waits", "disk full"),
    "reset fails": (["no backup"], "waits", "no backup"),
    "save fails": (["no save"], "waits", "disk full"),
}


@pytest.mark.parametrize("one_shot", [False, True], ids=["continuous", "one-shot"])
@pytest.mark.parametrize("row", TABLE)
def test_a_marked_task_is_let_go_runs_fresh_or_waits(tmp_path, monkeypatch, row, one_shot):
    steps, outcome, reason = TABLE[row]
    s = _store(tmp_path)
    assert _task(s, "B", "--fresh", "--meta", "request_id=one-shot-1") == 0
    ident = s.messages_for("beta")[0].id
    state, calls, asked = _state(s, "claude"), [], []

    def listen(state, save=None, before=None):
        def prepare(record):
            asked.append(record["id"])
            ready = run.fresh_before(s, "beta", state, save or _save(s), record, set())
            if before is not None:
                before()
            return ready

        scope = {"only_request_id": "one-shot-1", "max_turns": 1} if one_shot else {}
        loop.run_loop(s, "beta", _drive(s, state, calls), prepare_head=prepare, max_polls=4,  # no-gate: table
                      clock=lambda: 0.0, sleep=lambda _: None, **scope)

    def die():
        raise KeyboardInterrupt

    def unreadable(st):
        monkeypatch.setattr(session, "_saved_record", lambda *a: None)
        raise OSError("disk full")

    save = None
    for step in steps:
        if step == "cancel":
            _cancel(s, ident)
        elif step == "damage":
            _damage(s)
        elif step == "role":
            _role_lost(s)
        elif step == "saved":
            with pytest.raises(KeyboardInterrupt):
                listen(state, before=die)
        elif step == "failed try":
            listen(state, save=_broken)
        elif step == "unknown save":
            with monkeypatch.context():
                listen(state, save=unreadable)
        elif step == "no backup":
            monkeypatch.setattr(session, "_backup_session_record", _no_backup)
        elif step == "no save":
            save = _broken

    asked.clear()
    for restarted in (False, True):
        if restarted:
            state = _load(s)
        listen(state, save=save)
        ran = [argv for body, argv in calls if body == "B"]  # the cancellation itself is a message and may get a turn
        if outcome == "gone":
            assert asked.count(ident) <= 2  # let go, not held and asked again at every poll
            assert not ran and (one_shot or s.cursor("beta") >= ident) and state.claude_session_id == OLD["claude"]
        elif outcome == "runs":
            assert len(ran) == 1 and OLD["claude"] not in ran[0]
            assert len(_backups(s)) == 1 and not _notes(s)
        else:
            assert not ran and s.cursor("beta") != ident
            (note,) = _notes(s)
            assert f"could not start ({reason}). The task is waiting" in note.body

    if outcome == "waits":  # and the sender can always give it up, with the command from the notice
        command = _notes(s)[0].body.split("cancel it: ")[1].split()
        assert cli.main(["--root", str(s.root), "rescind", "--from", "lead", "--to-request", command[3],
                         "-m", "given up"]) == 0
        listen(_load(s), save=save)
        assert "B" not in [body for body, _ in calls] and (one_shot or s.cursor("beta") >= ident)


def test_a_one_shot_with_a_policy_lets_a_cancelled_task_go_at_once(tmp_path):
    s = _store(tmp_path)  # without a policy the one-shot drops a cancelled request before it gets this far
    assert _task(s, "B", "--fresh", "--meta", "request_id=one-shot-1") == 0
    _cancel(s, s.messages_for("beta")[0].id)
    state, calls, asked = _state(s, "claude"), [], []

    def prepare(record):
        asked.append(record["id"])
        return run.fresh_before(s, "beta", state, _broken, record, set())

    loop.run_loop(s, "beta", _drive(s, state, calls), only_request_id="one-shot-1", max_turns=1,  # no-gate: one-shot
                  max_polls=4, clock=lambda: 0.0, sleep=lambda _: None, commit_gate=_gate(s), prepare_head=prepare)
    assert len(asked) == 1 and not calls


@pytest.mark.parametrize("arrives_between", [False, True], ids=["busy at the first reading", "arrives between"])
def test_a_cancellation_only_the_second_reading_sees_still_counts(tmp_path, monkeypatch, arrives_between):
    s = _store(tmp_path)
    ids = _queue(s, "B")
    message = s.messages_for("beta")[0]
    record = {"id": message.id, "kind": "task", "from": "lead", "to": "beta", "meta": message.meta}
    state = _state(s, "claude")
    if not arrives_between:
        _cancel(s, ids["B"])

    def first_reading_misses_it(*args):
        if arrives_between:
            _cancel(s, ids["B"])
        return None

    monkeypatch.setattr("agenttalk.threads.cancelled_request", first_reading_misses_it)
    assert run.fresh_before(s, "beta", state, _save(s), record, set()) is None
    assert not _backups(s) and not state.fresh_request_id and state.claude_session_id == OLD["claude"]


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
    s.send(sender="beta", recipient="lead", body="x", kind="note")
    anchor = s.messages_for("lead")[0].id
    for command in (["composing", "--from", "lead", "--to", "beta"], ["progress", "--from", "lead", "--to-id", anchor]):
        assert cli.main([*root, *command, "-m", "B", "--meta", "fresh_start=1"]) == 2
        assert "agenttalk task --fresh" in capsys.readouterr().err
    assert not s.messages_for("beta")
    state = _state(s, "claude")  # a group copy written by an older version is under the same rule
    record = {"id": "x", "kind": "task", "from": "lead", "to": "beta",
              "meta": {"fresh_start": "1", "broadcast_id": "b"}}
    assert run.fresh_before(s, "beta", state, _broken, record, set()) is False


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
