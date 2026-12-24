"""A later turn can recover the unsent final draft of an accepted task."""

from __future__ import annotations

import shlex
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from agenttalk import cli, reply_transport, threads
from agenttalk.store import Store
from agenttalk.wrapper import loop, prompt


def prove(store, seat, path, data):
    """#1076: write a draft the way a turn that ended well does, so its bytes are proven (test setup only)."""
    from agenttalk.wrapper import draft_proof

    before = draft_proof.snapshot(store, seat)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")
    after = draft_proof.snapshot(store, seat)
    draft_proof.record(store, seat, {name: digest for name, digest in after.items() if before.get(name) != digest})


def test_three_turns_offer_unsent_task_draft_without_losing_current_message(tmp_path):
    from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="do X", meta={"request_id": "tk-1015"})
    policy = PolicySnapshot.from_mapping(
        {"schema_version": 1, "agents": {"builder": {"grade": DETECTION_GRADE}}}, "builder"
    )
    gate = DetectionCommitGate(store, "builder", policy, fence="wrapper-test")
    rendered = []
    current = []

    def drive(record):
        text = prompt.assemble_turn_prompt(record, seat="builder", reply_shell="bash")
        rendered.append(text)
        current.append(record["id"])
        if len(current) == 1:
            store.send(
                sender="builder",
                recipient="lead",
                kind="task-response",
                body="working",
                meta={"request_id": "tk-1015", "in_reply_to": task.id, "status": "accepted"},
            )
            store.send(
                sender="lead", recipient="builder", kind="message", body="status?", meta={"request_id": "tk-1015"}
            )
        elif len(current) == 2:
            reply_transport.reply_draft_path(store, "builder", task.id).write_text("DONE", encoding="utf-8")
            store.send(
                sender="lead",
                recipient="builder",
                kind="task",
                body="another matter",
                meta={"request_id": "tk-unrelated"},
            )
        else:
            section = text.split("== UNSENT TASK DRAFT ==", 1)
            if len(section) == 2:
                command = next(line.strip() for line in section[1].splitlines() if " -m agenttalk reply " in line)
                args = shlex.split(command)
                index = args.index("agenttalk")
                assert cli.main(["--root", str(tmp_path), *args[index + 1 :]]) == 0
        if "== UNSENT TASK DRAFT ==" in text:
            return loop.DriveOutcome(ok=True, context_delivered=True)
        return True

    assert (
        loop.run_loop(
            store,
            "builder",
            drive,
            clock=lambda: 0.0,
            sleep=lambda _: None,
            max_turns=3,
            commit_gate=gate,
            wrapper_generation="wrapper-test",
        )
        == 3
    )
    done = [m for m in store.messages_for("lead") if m.kind == "task-response" and m.meta.get("status") == "done"]
    assert len(done) == 1
    assert done[0].body == "DONE" and done[0].meta["in_reply_to"] == task.id
    assert current[2] != task.id and "another matter" in rendered[2]
    rows = threads.derive_threads(store.valid_messages(), agent="builder", cursor=store.cursor("builder"))
    assert next(row for row in rows if row.request_id == "tk-unrelated").state == "owed-inbound"
    assert not [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]
    store.send(sender="lead", recipient="builder", kind="message", body="fourth turn")
    assert (
        loop.run_loop(
            store,
            "builder",
            drive,
            clock=lambda: 0.0,
            sleep=lambda _: None,
            max_turns=1,
            commit_gate=gate,
            wrapper_generation="wrapper-test",
        )
        == 1
    )
    assert "== UNSENT TASK DRAFT ==" not in rendered[-1]
    assert (
        len([m for m in store.messages_for("lead") if m.kind == "task-response" and m.meta.get("status") == "done"])
        == 1
    )
    assert not [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]


def test_unscoped_task_turns_leave_manual_closure_evidence_absent(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    store.send(sender="lead", recipient="builder", kind="task", body="do X", meta={"request_id": "tk-1015"})

    def drive(record):
        store.send(
            sender="builder",
            recipient="lead",
            kind="task-response",
            body="working",
            meta={"request_id": "tk-1015", "in_reply_to": record["id"], "status": "accepted"},
        )
        return True

    assert loop.run_loop(store, "builder", drive, clock=lambda: 0.0, sleep=lambda _: None, max_turns=1) == 1
    assert not (store.state_dir / "builder.threadstate.json").exists()


def test_superseded_marker_covers_only_the_original_draft_bytes(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    draft = reply_transport.reply_draft_path(store, "builder", "20260101-010101-010101-ABCD")
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("old draft", encoding="utf-8")
    reply_transport.write_superseded_note(draft, at="2026-01-01T00:00:00Z")
    assert draft not in reply_transport.stray_reply_drafts(store, "builder")
    draft.write_text("new draft", encoding="utf-8")
    assert draft in reply_transport.stray_reply_drafts(store, "builder")


@pytest.mark.parametrize(
    "status,verdict,owed",
    [
        ("done", None, False),
        ("declined", None, False),
        (None, "FIX", False),
        ("accepted", "FIX", True),
        ("progress", None, True),
        (None, None, True),
    ],
)
def test_task_draft_selection_obeys_completion_rule(tmp_path, status, verdict, owed):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    meta = {"request_id": "task-1", "in_reply_to": task.id}
    if status is not None and status != "progress":
        meta["status"] = status
    if verdict is not None:
        meta["verdict"] = verdict
    store.send(
        sender="builder",
        recipient="lead",
        kind="progress" if status == "progress" else "task-response",
        body="work",
        meta=meta,
    )
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "report")
    assert (unsent_drafts.eligible_task(store, "builder", draft) is not None) is owed


def test_task_draft_selection_fails_closed_without_closure_state(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "report")
    assert unsent_drafts.eligible_task(store, "builder", draft) is not None
    (store.state_dir / "builder.threadstate.json").write_text("{}", encoding="utf-8")
    assert unsent_drafts.eligible_task(store, "builder", draft) is not None
    (store.state_dir / "builder.threadstate.json").write_text('{"task-1": null}', encoding="utf-8")
    assert unsent_drafts.eligible_task(store, "builder", draft) is None
    (store.state_dir / "builder.threadstate.json").write_text("{broken", encoding="utf-8")
    assert unsent_drafts.eligible_task(store, "builder", draft) is None


def test_terminal_answer_with_only_in_reply_to_closes_the_old_task(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"in_reply_to": task.id, "status": "done"},
    )
    assert unsent_drafts.eligible_task(store, "builder", draft) is None
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1000.0, monotonic=0.0)
    assert not [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]


def test_invalid_historical_replacement_is_unknown_not_proven_closed(tmp_path):
    from agenttalk import store as store_mod
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(
        sender="lead",
        recipient="builder",
        kind="task",
        body="work",
        meta={"request_id": "task-1", "work_item": "item", "stage": "build"},
    )
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")
    bad = store_mod.Message(
        id=store_mod._new_id(),
        ts=store_mod._now_iso(),
        sender="lead",
        recipient="builder",
        kind="task",
        body="bad replacement",
        meta={"request_id": "task-2", "work_item": "wrong", "stage": "build", "supersedes": "task-1"},
    )
    store._reserve_message_publication_sequence(bad.id, store.valid_messages())
    (store.messages_dir / (bad.id + ".json")).write_text(json.dumps(bad.to_dict()), encoding="utf-8")
    warnings, candidates = unsent_drafts.ReminderScan(store, "builder").scan(
        current_id=None, wall=1000.0, monotonic=0.0
    )
    assert warnings and not candidates
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1


@pytest.mark.parametrize("transition", ["rescind", "manual-close", "replaced", "reopened", "wrong-seat"])
def test_task_draft_selection_rejects_stale_or_other_seat_tasks(tmp_path, transition):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder", "other"])
    store.set_role("lead", "lead")
    task_meta = {"request_id": "task-1"}
    if transition != "reopened":
        task_meta.update({"work_item": "item", "stage": "build"})
    task = store.send(
        sender="lead",
        recipient="builder",
        kind="task",
        body="work",
        meta=task_meta,
    )
    store.mark_thread_seen("builder", "task-1", task.id)
    if transition == "rescind":
        store.send(sender="lead", recipient="builder", kind="rescind", body="stop", meta={"request_id": "task-1"})
    elif transition == "manual-close":
        store.close_thread("builder", "task-1")
    elif transition == "replaced":
        store.send(
            sender="lead",
            recipient="builder",
            kind="task",
            body="new",
            meta={"request_id": "task-2", "supersedes": "task-1", "work_item": "item", "stage": "build"},
        )
    elif transition == "reopened":
        store.send(
            sender="builder",
            recipient="lead",
            kind="task-response",
            body="done",
            meta={"request_id": "task-1", "in_reply_to": task.id, "status": "done"},
        )
        store.send(sender="lead", recipient="builder", kind="task", body="again", meta={"request_id": "task-1"})
    seat = "other" if transition == "wrong-seat" else "builder"
    draft = reply_transport.reply_draft_path(store, seat, task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, seat, draft, "report")
    assert unsent_drafts.eligible_task(store, seat, draft) is None
    if transition in {"rescind", "manual-close", "replaced"}:
        unsent_drafts.ReminderScan(store, seat).scan(current_id=None, wall=1000.0, monotonic=0.0)
        assert not [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]


@pytest.mark.parametrize("value", ["plain", "space path", "a'b", "dollar$ and `backtick`", "C:/My Files/test"])
def test_draft_reply_argument_quote_roundtrips_for_bash(value):
    quoted = prompt.quote_reply_argument(value, "bash")
    assert quoted is not None and shlex.split(quoted) == [value]


def test_draft_reply_argument_quote_for_powershell_and_unsafe_values():
    assert prompt.quote_reply_argument("C:/seat's $draft", "powershell") == "'C:/seat''s $draft'"
    assert prompt.quote_reply_argument("C:/seat\u2019s draft", "powershell") == "'C:/seat\u2019\u2019s draft'"
    for value in ("line\nbreak", "null\0byte", "tab\tcharacter"):
        assert prompt.quote_reply_argument(value, "powershell") is None
        assert prompt.quote_reply_argument(value, "bash") is None
    assert prompt.quote_reply_argument("plain", "unknown") is None


@pytest.mark.parametrize("quote", ["\u2018", "\u2019", "\u201a", "\u201b"])
def test_powershell_curly_quote_parses_as_one_literal(quote):
    from pathlib import Path

    executable = Path("C:/Program Files/PowerShell/7/pwsh.exe")
    if not executable.is_file():
        pytest.skip("PowerShell 7 is unavailable")
    value = "C:/seat" + quote + "s draft"
    quoted = prompt.quote_reply_argument(value, "powershell")
    script = (
        "[Console]::InputEncoding=[Text.UTF8Encoding]::new(); $s=[Console]::In.ReadToEnd(); $t=$null; $e=$null; "
        "[void][System.Management.Automation.Language.Parser]::ParseInput($s,[ref]$t,[ref]$e); "
        "if ($e.Count -ne 0 -or $t.Count -ne 2 -or $t[0].Value -cne "
        "[Environment]::GetEnvironmentVariable('DRAFT_EXPECTED')) { exit 1 }"
    )
    import os

    env = dict(os.environ, DRAFT_EXPECTED=value)
    result = subprocess.run(
        [str(executable), "-NoProfile", "-NonInteractive", "-Command", script],
        input=quoted,
        text=True,
        encoding="utf-8",
        env=env,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("damage,decoder", [
    pytest.param("overflow", "native", id="overflow"),
    pytest.param("deep-draft", "native", id="deep-draft"),
    pytest.param("deep-thread", "native", id="deep-thread"),
    ("deep-draft", "recursion"), ("deep-thread", "recursion"),
    ("deep-draft", "list"), ("deep-thread", "list"),
])
def test_damaged_state_does_not_crash_scan(tmp_path, monkeypatch, damage, decoder):
    from types import SimpleNamespace

    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    path = draft.with_suffix(".unsent.json")
    depth = 100_000
    if damage == "overflow":
        data = json.loads(path.read_text(encoding="utf-8"))
        digest = next(iter(data["contents"]))
        data["contents"][digest]["first_seen"] = 10**400
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        if damage == "deep-thread":
            path = store.state_dir / "builder.threadstate.json"
        path.write_text("[" * depth + "]" * depth, encoding="utf-8")
    original = path.read_bytes()
    # The native decoder can either return a list or exhaust its stack. Exercise both on every host.
    reads = 0
    if decoder != "native":
        damaged = original.decode("utf-8")

        def load_state(text):
            nonlocal reads
            if text != damaged:
                return json.loads(text)
            reads += 1
            if decoder == "recursion":
                raise RecursionError
            value = []
            for _ in range(depth - 1):
                value = [value]
            return value

        monkeypatch.setattr(unsent_drafts, "json", SimpleNamespace(loads=load_state, dumps=json.dumps))
    if damage == "deep-thread":
        assert unsent_drafts.eligible_task(store, "builder", draft) is None
        assert not unsent_drafts._terminal_answer(store, "builder", draft)
    else:
        assert unsent_drafts.discover(store, "builder", draft, now=1001.0) is None
    before_scan = reads
    _, candidates = unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert not candidates
    if decoder != "native":
        assert reads > before_scan > 0
    assert path.read_bytes() == original
    assert draft.exists()


@pytest.mark.parametrize(
    "global_cfg,agent_cfg,seat_cli,strict,expected",
    [
        ({}, {}, "claude", False, "bash"),
        ({}, {}, "codex", False, "powershell"),
        ({}, {}, "unknown", False, None),
        ({"reply_shell": "powershell"}, {"reply_shell": "bash"}, "codex", False, "bash"),
        ({"reply_shell": "bash"}, {"reply_shell": "invalid"}, "claude", False, None),
        ({"reply_shell": "invalid"}, {}, "claude", False, None),
        ({"reply_shell": "powershell"}, {}, "claude", True, "bash"),
    ],
)
def test_draft_dialect_resolution_keeps_uncertainty(global_cfg, agent_cfg, seat_cli, strict, expected):
    from agenttalk import supervisor

    assert supervisor.resolve_draft_reply_shell(global_cfg, agent_cfg, cli=seat_cli, strict=strict) == expected


def test_strict_invocation_uses_bash_quoting_even_with_powershell_config():
    record = {
        "id": "current",
        "kind": "message",
        "from": "lead",
        "to": "builder",
        "body": "hi",
        "unsent_task_draft": {"task_id": "task-1", "path": "C:/seat's $draft", "dialect": "powershell"},
    }
    text = prompt.assemble_turn_prompt(
        record,
        seat="builder",
        reply_shell="powershell",
        reply_invocation='"C:/Program Files/python.exe" -I -m agenttalk',
    )
    line = next(
        line.strip() for line in text.splitlines() if " -m agenttalk reply " in line and "--to-id 'task-1'" in line
    )
    assert shlex.split(line)[0] == "C:/Program Files/python.exe"
    assert shlex.split(line)[-3:] == ["C:/seat's $draft", "--meta", "status=done"]


def test_strict_mode_is_known_even_when_literal_interpreter_is_unavailable():
    assert prompt.strict_reply_required("claude", ["claude", "--permission-mode", "dontAsk"])
    assert not prompt.strict_reply_required("claude", ["claude", "--permission-mode", "bypassPermissions"])
    assert not prompt.strict_reply_required("codex", ["codex", "--permission-mode", "dontAsk"])
    record = {
        "id": "current",
        "kind": "message",
        "from": "lead",
        "to": "builder",
        "body": "hi",
        "unsent_task_draft": {"task_id": "task-1", "path": "C:/draft.md", "dialect": None},
    }
    text = prompt.assemble_turn_prompt(record, seat="builder", reply_shell="bash")
    section = text.split("== UNSENT TASK DRAFT ==", 1)[1].split("== HOW TO REPLY", 1)[0]
    assert "No ready command" in section and " -m agenttalk reply " not in section


def test_reminder_displays_control_path_as_escaped_data_without_command():
    record = {
        "id": "current",
        "kind": "message",
        "from": "lead",
        "to": "builder",
        "body": "hi",
        "unsent_task_draft": {"task_id": "task-1", "path": "C:/bad\ncommand", "dialect": "bash"},
    }
    text = prompt.assemble_turn_prompt(record, seat="builder", reply_shell="bash")
    section = text.split("== UNSENT TASK DRAFT ==", 1)[1].split("== HOW TO REPLY", 1)[0]
    assert "No ready command" in section and " -m agenttalk reply " not in section
    assert "\\u000a" in section and "bad\ncommand" not in section


@pytest.mark.parametrize(
    "dialect,executable",
    [("bash", "C:/Program Files/Git/bin/bash.exe"), ("powershell", "C:/Program Files/PowerShell/7/pwsh.exe")],
)
def test_draft_quoted_argument_roundtrips_through_real_shell(tmp_path, dialect, executable):
    from pathlib import Path

    if not Path(executable).is_file():
        pytest.skip(f"{dialect} shell is unavailable")
    value = str(tmp_path / "seat's $draft `file`.md")
    quoted = prompt.quote_reply_argument(value, dialect)
    if dialect == "bash":
        argv = [executable, "-c", f'set -- {quoted}; printf %s "$1"']
    else:
        argv = [executable, "-NoProfile", "-NonInteractive", "-Command", f"[Console]::Out.Write({quoted})"]
    result = subprocess.run(argv, capture_output=True, text=True, check=True)
    assert result.stdout == value


def test_discovery_persists_first_seen_and_tracks_each_content(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("first", encoding="utf-8")
    first = unsent_drafts.discover(store, "builder", draft, now=1000.0)
    later = unsent_drafts.discover(store, "builder", draft, now=1100.0)
    assert first == later and first["first_seen"] == 1000.0
    draft.write_text("second", encoding="utf-8")
    second = unsent_drafts.discover(store, "builder", draft, now=1200.0)
    assert second["first_seen"] == 1200.0 and second["sha256"] != first["sha256"]
    draft.write_text("first", encoding="utf-8")
    assert unsent_drafts.discover(store, "builder", draft, now=1300.0) == first


def test_corrupt_draft_state_is_not_a_fresh_discovery(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")
    state = draft.with_suffix(".unsent.json")
    state.write_text("{broken", encoding="utf-8")
    assert unsent_drafts.discover(store, "builder", draft, now=1000.0) is None
    assert state.read_text(encoding="utf-8") == "{broken"


def test_competing_scans_keep_one_first_seen(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(lambda now: unsent_drafts.discover(store, "builder", draft, now=now), [1000.0, 1000.0])
        )
    assert results[0] is not None and results[0] == results[1]
    assert unsent_drafts.discover(store, "builder", draft, now=1100.0) == results[0]


def test_failed_discovery_save_never_creates_success_evidence(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")

    def fail(*args, **kwargs):
        raise OSError("injected write failure")

    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", fail)
    assert unsent_drafts.discover(store, "builder", draft, now=1000.0) is None
    assert not draft.with_suffix(".unsent.json").exists()


def test_future_first_seen_is_corrected_once_and_persisted(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")
    row = unsent_drafts.discover(store, "builder", draft, now=1000.0)
    path = draft.with_suffix(".unsent.json")
    state = json.loads(path.read_text(encoding="utf-8"))
    state["contents"][row["sha256"]]["first_seen"] = 2000.0
    path.write_text(json.dumps(state), encoding="utf-8")
    corrected = unsent_drafts.discover(store, "builder", draft, now=1100.0)
    assert corrected["first_seen"] == 1100.0 and corrected["corrected"] is True
    assert unsent_drafts.discover(store, "builder", draft, now=1200.0) == corrected
    state = json.loads(path.read_text(encoding="utf-8"))
    state["contents"][row["sha256"]]["first_seen"] = 3000.0
    path.write_text(json.dumps(state), encoding="utf-8")
    store.set_role("lead", "lead")
    store.mark_thread_seen("builder", "task-1", task.id)
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1200.0, monotonic=0.0)
    notices = [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"


def test_invalid_state_identity_never_grants_a_reminder(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    path = draft.with_suffix(".unsent.json")
    state = json.loads(path.read_text(encoding="utf-8"))
    state["task_id"] = "another-task"
    path.write_text(json.dumps(state), encoding="utf-8")
    warnings, candidates = unsent_drafts.ReminderScan(store, "builder").scan(
        current_id=None, wall=1200.0, monotonic=0.0
    )
    assert warnings and candidates == []
    assert json.loads(path.read_text(encoding="utf-8"))["task_id"] == "another-task"
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1


@pytest.mark.parametrize("corruption", ["version-type", "hash", "state", "attempt", "time", "owner"])
def test_invalid_state_fields_remain_unknown(tmp_path, corruption):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    path = draft.with_suffix(".unsent.json")
    state = json.loads(path.read_text(encoding="utf-8"))
    digest, row = next(iter(state["contents"].items()))
    if corruption == "version-type":
        state["version"] = True
    elif corruption == "hash":
        row["sha256"] = "0" * 64
    elif corruption == "state":
        row["state"] = "invalid"
    elif corruption == "attempt":
        row["attempt"] = "not-an-attempt"
    elif corruption == "time":
        row["first_seen"] = "not-a-time"
    else:
        row.update(state="offered", attempt="aaaaaaaaaaaa", owner={"pid": True, "start": None, "id": None})
    path.write_text(json.dumps(state), encoding="utf-8")
    assert unsent_drafts.discover(store, "builder", draft, now=1200.0) is None
    assert json.loads(path.read_text(encoding="utf-8")) == state


@pytest.mark.parametrize("unreadable", ["state", "closure"])
def test_unreadable_evidence_offers_no_command_and_notifies(tmp_path, monkeypatch, unreadable):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    target = (
        draft.with_suffix(".unsent.json") if unreadable == "state" else store.state_dir / "builder.threadstate.json"
    )
    actual = reply_transport.os.open

    def injected(path, flags, *args, **kwargs):
        if str(path) == str(target):
            raise PermissionError("injected unreadable evidence")
        return actual(path, flags, *args, **kwargs)

    monkeypatch.setattr(reply_transport.os, "open", injected)
    warnings, candidates = unsent_drafts.ReminderScan(store, "builder").scan(
        current_id=None, wall=1200.0, monotonic=0.0
    )
    assert warnings and not candidates and draft.exists()
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1


def test_healthy_task_notice_is_not_repeated_after_message_damage(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1
    assert reply_transport.stray_draft_notified_path(draft).is_file()
    unrelated = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")

    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1


def test_healthy_unknown_draft_notice_is_not_repeated_after_message_damage(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    orphan = store.send(sender="lead", recipient="builder", kind="message", body="work")
    draft = reply_transport.reply_draft_path(store, "builder", orphan.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("unsent", encoding="utf-8")
    scan = unsent_drafts.ReminderScan(store, "builder")
    scan.scan(current_id=None, wall=1000.0, monotonic=0.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == orphan.id]) == 1
    assert reply_transport.stray_draft_notified_path(draft).is_file()
    unrelated = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")

    scan.scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == orphan.id]) == 1


@pytest.mark.parametrize("task_notice", [True, False])
def test_healthy_reconciliation_restores_missing_notice_marker(tmp_path, task_notice):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    kind = "task" if task_notice else "message"
    meta = {"request_id": "task-1"} if task_notice else {}
    message = store.send(sender="lead", recipient="builder", kind=kind, body="work", meta=meta)
    draft = reply_transport.reply_draft_path(store, "builder", message.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    digest = None
    if task_notice:
        store.mark_thread_seen("builder", "task-1", message.id)
        digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]

    def send():
        if digest is not None:
            return unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
        return unsent_drafts.notify_unknown(store, "builder", draft)

    assert send()
    marker = reply_transport.stray_draft_notified_path(draft)
    marker.unlink()
    assert send() and marker.is_file()
    other = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (other.id + ".json")).write_text("{not json", encoding="utf-8")
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == message.id]) == 1


def test_confirmed_state_prevents_duplicate_if_marker_write_failed(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    marker = reply_transport.stray_draft_notified_path(draft)
    real_write = unsent_drafts._atomic_write_text

    def fail_marker(path, value):
        if path == marker:
            raise OSError("injected marker failure")
        return real_write(path, value)

    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", fail_marker)
    assert not unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    assert not marker.exists()
    unrelated = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")
    loop._report_stray_reply_drafts(store, "builder", {"id": "another"})
    assert not marker.exists()
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1
    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", real_write)
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1
    assert marker.read_text(encoding="utf-8") == f"sha256:{digest}\n"


def test_corrupt_state_does_not_hide_notice_when_snapshot_is_broken(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    state = draft.with_suffix(".unsent.json")
    state.write_text("{not json", encoding="utf-8")
    unrelated = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")

    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1
    assert state.read_text(encoding="utf-8") == "{not json"


def test_out_of_range_state_does_not_hide_notice_when_snapshot_is_broken(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    state = draft.with_suffix(".unsent.json")
    data = json.loads(state.read_text(encoding="utf-8"))
    digest = next(iter(data["contents"]))
    data["contents"][digest]["first_seen"] = 10**400
    state.write_text(json.dumps(data), encoding="utf-8")
    unrelated = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")

    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1


def test_old_notice_marker_does_not_hide_rewritten_task_draft(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    prove(store, "builder", draft, "rewritten")
    other = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (other.id + ".json")).write_text("{not json", encoding="utf-8")

    scan = unsent_drafts.ReminderScan(store, "builder")
    scan.scan(current_id=None, wall=1001.0, monotonic=1.0)
    scan.scan(current_id=None, wall=1002.0, monotonic=2.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 2


def test_old_notice_marker_does_not_hide_rewritten_unknown_draft(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    orphan = store.send(sender="lead", recipient="builder", kind="message", body="work")
    draft = reply_transport.reply_draft_path(store, "builder", orphan.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("first", encoding="utf-8")
    loop._report_stray_reply_drafts(store, "builder", {"id": "another"})
    draft.write_text("second", encoding="utf-8")
    other = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (other.id + ".json")).write_text("{not json", encoding="utf-8")

    scan = unsent_drafts.ReminderScan(store, "builder")
    scan.scan(current_id=None, wall=1000.0, monotonic=0.0)
    scan.scan(current_id=None, wall=1001.0, monotonic=1.0)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == orphan.id]) == 2


def test_legacy_notice_marker_stays_conservative_when_snapshot_is_broken(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    orphan = store.send(sender="lead", recipient="builder", kind="message", body="work")
    draft = reply_transport.reply_draft_path(store, "builder", orphan.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("unsent", encoding="utf-8")
    reply_transport.stray_draft_notified_path(draft).write_text("2026-01-01T00:00:00Z", encoding="utf-8")
    other = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (other.id + ".json")).write_text("{not json", encoding="utf-8")

    assert unsent_drafts.notify_unknown(store, "builder", draft)
    assert not [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == orphan.id]


def test_unrelated_invalid_message_still_reports_orphan_once(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder", "other"])
    store.set_role("lead", "lead")
    store.set_operator_facing("lead")
    orphan = store.send(sender="lead", recipient="builder", kind="message", body="work")
    draft = reply_transport.reply_draft_path(store, "builder", orphan.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("unsent", encoding="utf-8")
    unrelated = store.send(sender="lead", recipient="other", kind="message", body="unrelated")
    (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")

    scan = unsent_drafts.ReminderScan(store, "builder")
    warnings, candidates = scan.scan(current_id=None, wall=1000.0, monotonic=0.0)
    loop._report_stray_reply_drafts(store, "builder", {"id": "another"})
    warnings_after, _ = scan.scan(current_id=None, wall=1001.0, monotonic=1.0)

    assert warnings == warnings_after == [f"stray_reply_draft:{orphan.id}"]
    assert not candidates and draft.exists()
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == orphan.id]) == 1
    assert reply_transport.stray_draft_notified_path(draft).is_file()
    assert not draft.with_suffix(".unsent.json").exists()


def test_invalid_snapshot_during_notice_uses_marker_without_recording_success(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    state_before = draft.with_suffix(".unsent.json").read_bytes()
    unrelated = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    real_eligible = unsent_drafts.eligible_task

    def damage_after_check(*args):
        result = real_eligible(*args)
        (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")
        return result

    monkeypatch.setattr(unsent_drafts, "eligible_task", damage_after_check)
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1
    assert reply_transport.stray_draft_notified_path(draft).is_file()
    assert draft.with_suffix(".unsent.json").read_bytes() == state_before


def test_snapshot_breaks_after_notice_lands_marker_prevents_second_notice(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    state_before = draft.with_suffix(".unsent.json").read_bytes()
    unrelated = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    send_notice = loop._notify_stray_reply_draft

    def send_then_damage(*args, **kwargs):
        result = send_notice(*args, **kwargs)
        (store.messages_dir / (unrelated.id + ".json")).write_text("{not json", encoding="utf-8")
        return result

    monkeypatch.setattr(loop, "_notify_stray_reply_draft", send_then_damage)
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1
    assert reply_transport.stray_draft_notified_path(draft).is_file()
    assert draft.with_suffix(".unsent.json").read_bytes() == state_before


def test_invalid_snapshot_failed_notice_keeps_marker_absent_for_retry(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    orphan = store.send(sender="lead", recipient="builder", kind="message", body="work")
    draft = reply_transport.reply_draft_path(store, "builder", orphan.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("unsent", encoding="utf-8")
    bad = store.send(sender="lead", recipient="builder", kind="message", body="unrelated")
    (store.messages_dir / (bad.id + ".json")).write_text("{not json", encoding="utf-8")
    send_notice = loop._notify_stray_reply_draft
    monkeypatch.setattr(loop, "_notify_stray_reply_draft", lambda *args, **kwargs: False)
    assert not unsent_drafts.notify_unknown(store, "builder", draft)
    assert not reply_transport.stray_draft_notified_path(draft).exists()
    monkeypatch.setattr(loop, "_notify_stray_reply_draft", send_notice)
    assert unsent_drafts.notify_unknown(store, "builder", draft)
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == orphan.id]) == 1


def test_notice_landed_before_state_write_is_not_sent_twice(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    state = unsent_drafts.discover(store, "builder", draft, now=1000.0)
    real_write = unsent_drafts._atomic_write_text

    def fail(*args, **kwargs):
        raise OSError("injected crash before notice marker")

    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", fail)
    assert not unsent_drafts.notify(store, "builder", draft, state["sha256"], "unresolved")
    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", real_write)
    assert unsent_drafts.notify(store, "builder", draft, state["sha256"], "unresolved")
    notices = [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]
    assert len(notices) == 1


def test_confirmed_notice_does_not_rewrite_state_on_every_scan(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")

    def fail(*args, **kwargs):
        raise OSError("no redundant write expected")

    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", fail)
    assert unsent_drafts.notify(store, "builder", draft, digest, "unresolved")
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1


def test_offered_attempt_does_not_count_when_failed_or_rewritten(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "first")
    state = unsent_drafts.discover(store, "builder", draft, now=1000.0)
    digest = state["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    assert not unsent_drafts.offer(store, "builder", draft, digest, "bbbbbbbbbbbb")
    assert (
        unsent_drafts.finish(store, "builder", draft, digest, "aaaaaaaaaaaa", delivered=False, clean=False)
        == "discovered"
    )
    assert unsent_drafts.offer(store, "builder", draft, digest, "bbbbbbbbbbbb")
    prove(store, "builder", draft, "second")
    assert unsent_drafts.discover(store, "builder", draft, now=1100.0)["state"] == "discovered"
    assert unsent_drafts.finish(store, "builder", draft, digest, "bbbbbbbbbbbb", delivered=True, clean=True) is None
    prove(store, "builder", draft, "first")
    assert unsent_drafts.discover(store, "builder", draft, now=1200.0)["state"] == "discovered"


def test_interrupted_owner_releases_offer_without_counting_as_ignored(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "first")
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    monkeypatch.setattr(unsent_drafts, "_owner_identity_gone", lambda *args: False)
    assert unsent_drafts.reconcile(store, "builder", draft, digest) == "offered"
    assert not unsent_drafts.offer(store, "builder", draft, digest, "bbbbbbbbbbbb")
    monkeypatch.setattr(unsent_drafts, "_owner_identity_gone", lambda *args: True)
    assert unsent_drafts.reconcile(store, "builder", draft, digest) == "discovered"
    assert unsent_drafts.offer(store, "builder", draft, digest, "bbbbbbbbbbbb")


def test_rewrite_during_old_terminal_check_is_not_marked_superseded(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "first")
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")

    def terminal(*args):
        draft.write_text("second", encoding="utf-8")
        return True

    monkeypatch.setattr(unsent_drafts, "_terminal_answer", terminal)
    unsent_drafts.finish(store, "builder", draft, digest, "aaaaaaaaaaaa", delivered=True, clean=True)
    assert draft in reply_transport.stray_reply_drafts(store, "builder")


def test_failed_stray_notice_remains_retryable(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    draft = reply_transport.reply_draft_path(store, "builder", "20260101-010101-010101-ABCD")
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")

    def fail(**kwargs):
        raise OSError("injected notice failure")

    monkeypatch.setattr(store, "send", fail)
    loop._report_stray_reply_drafts(store, "builder", {"id": "other"})
    assert not reply_transport.stray_draft_notified_path(draft).exists()


def test_restart_after_shown_write_without_clean_proof_keeps_the_chance(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    actual = unsent_drafts._atomic_write_text
    calls = []

    def interrupted(path, payload):
        calls.append(True)
        if len(calls) == 2:
            raise OSError("injected interruption")
        return actual(path, payload)

    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", interrupted)
    assert unsent_drafts.finish(store, "builder", draft, digest, "aaaaaaaaaaaa", delivered=True, clean=True) is None
    monkeypatch.setattr(unsent_drafts, "_atomic_write_text", actual)
    monkeypatch.setattr(unsent_drafts, "_owner_identity_gone", lambda *args: True)
    assert unsent_drafts.reconcile(store, "builder", draft, digest) == "discovered"


def test_real_drive_rechecks_rescind_before_rendering(tmp_path):
    from agenttalk.wrapper import run, session, unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    store.send(sender="lead", recipient="builder", kind="rescind", body="stop", meta={"request_id": "task-1"})
    prompts = []

    def fake_spawn(argv, stdin):
        prompts.append(stdin)
        return [
            json.dumps(event)
            for event in [
                {"type": "thread.started", "thread_id": "t-1"},
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
                {"type": "turn.completed"},
            ]
        ]

    drive = run.make_drive(
        store,
        "builder",
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=fake_spawn,
        clock=lambda: 0.0,
        render=False,
        reply_shell="bash",
        draft_reply_shell="bash",
    )
    record = {
        "id": "current",
        "from": "lead",
        "to": "builder",
        "kind": "message",
        "body": "hello",
        "meta": {},
        "unsent_task_draft": {"task_id": task.id, "path": str(draft), "sha256": digest},
    }
    outcome = drive(record)
    assert outcome.ok and not outcome.context_delivered
    assert "== UNSENT TASK DRAFT ==" not in prompts[0]


def test_real_drive_does_not_read_a_foreign_reminder_path(tmp_path, monkeypatch):
    from agenttalk.wrapper import run, session

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    foreign = tmp_path / "outside.md"
    foreign.write_text("not a seat draft", encoding="utf-8")
    actual_hash = reply_transport._draft_hash

    def checked(path):
        if path == foreign:
            pytest.fail("foreign reminder path was read")
        return actual_hash(path)

    monkeypatch.setattr(reply_transport, "_draft_hash", checked)
    prompts = []

    def fake_spawn(argv, stdin):
        prompts.append(stdin)
        return [
            json.dumps(event)
            for event in [
                {"type": "thread.started", "thread_id": "t-1"},
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
                {"type": "turn.completed"},
            ]
        ]

    drive = run.make_drive(
        store,
        "builder",
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=fake_spawn,
        clock=lambda: 0.0,
        render=False,
        reply_shell="bash",
        draft_reply_shell="bash",
    )
    record = {
        "id": "current",
        "from": "lead",
        "to": "builder",
        "kind": "message",
        "body": "hello",
        "meta": {},
        "unsent_task_draft": {"task_id": "anything", "path": str(foreign), "sha256": "0" * 64},
    }
    outcome = drive(record)
    assert outcome.ok and not outcome.context_delivered
    assert "== UNSENT TASK DRAFT ==" not in prompts[0]


@pytest.mark.parametrize("spawned", [True, False])
def test_real_drive_only_confirms_reminder_after_child_starts(tmp_path, spawned):
    from agenttalk.wrapper import run, session, unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    prompts = []

    def fake_spawn(argv, stdin):
        if not spawned:
            raise FileNotFoundError("injected unavailable child")
        prompts.append(stdin)
        return [
            json.dumps(event)
            for event in [
                {"type": "thread.started", "thread_id": "t-1"},
                {"type": "turn.started"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
                {"type": "turn.completed"},
            ]
        ]

    drive = run.make_drive(
        store,
        "builder",
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=fake_spawn,
        clock=lambda: 0.0,
        render=False,
        reply_shell="bash",
        draft_reply_shell="bash",
    )
    record = {
        "id": "current",
        "from": "lead",
        "to": "builder",
        "kind": "message",
        "body": "hello",
        "meta": {},
        "unsent_task_draft": {"task_id": task.id, "path": str(draft), "sha256": digest},
    }
    outcome = drive(record)
    assert outcome.context_delivered is spawned
    if spawned:
        assert outcome.ok and "== UNSENT TASK DRAFT ==" in prompts[0]
    else:
        assert not outcome.ok and not prompts


def test_same_process_restart_does_not_keep_a_dead_wrapper_offer(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    unsent_drafts.register_owner("1" * 32)
    try:
        assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa", owner_id="1" * 32)
        assert unsent_drafts.reconcile(store, "builder", draft, digest) == "offered"
    finally:
        unsent_drafts.unregister_owner("1" * 32)
    assert unsent_drafts.reconcile(store, "builder", draft, digest) == "discovered"


def test_stale_attempt_cannot_finish_a_newer_offer(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    assert unsent_drafts.finish(store, "builder", draft, digest, "bbbbbbbbbbbb", delivered=True, clean=True) is None
    assert unsent_drafts.discover(store, "builder", draft, now=1000.0)["state"] == "offered"


def test_clean_turn_without_delivery_does_not_consume_the_chance(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    assert (
        unsent_drafts.finish(store, "builder", draft, digest, "aaaaaaaaaaaa", delivered=False, clean=True)
        == "discovered"
    )


def _idle_task_draft(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    store.advance_cursor("builder", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    prove(store, "builder", draft, "draft")
    unsent_drafts.discover(store, "builder", draft, now=1000.0)
    return store, task, draft


def test_startup_overdue_draft_notifies_once_and_keeps_health_warning(tmp_path):
    store, task, draft = _idle_task_draft(tmp_path)
    health = []
    loop.run_loop(
        store,
        "builder",
        lambda record: True,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now_iso=lambda: "1970-01-01T00:46:41Z",
        max_polls=2,
        on_health_idle=lambda **kwargs: health.append(kwargs),
    )
    notices = [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"
    assert any(f"unsent_task_draft:{task.id}" in item.get("warnings", []) for item in health)
    assert draft.exists()


def test_startup_checks_ownership_before_touching_reminder_state(tmp_path):
    store, task, draft = _idle_task_draft(tmp_path)
    path = draft.with_suffix(".unsent.json")
    before = path.read_bytes()

    def ownership():
        raise RuntimeError("injected lost ownership")

    with pytest.raises(RuntimeError, match="injected lost ownership"):
        loop.run_loop(
            store,
            "builder",
            lambda record: True,
            pre_commit=ownership,
            now_iso=lambda: "1970-01-01T00:46:41Z",
            clock=lambda: 0.0,
            sleep=lambda _: None,
            max_polls=1,
        )
    assert path.read_bytes() == before
    assert not [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]


def test_idle_deadline_runs_without_optional_health_callback(tmp_path):
    store, task, draft = _idle_task_draft(tmp_path)
    tick = [0.0]

    def sleep(amount):
        tick[0] += amount

    loop.run_loop(
        store,
        "builder",
        lambda record: True,
        clock=lambda: tick[0],
        sleep=sleep,
        now_iso=lambda: "1970-01-01T00:16:40Z",
        max_polls=3,
        idle_interval=901.0,
        max_idle_interval=901.0,
        heartbeat_interval=1.0,
    )
    notices = [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"
    assert draft.exists()


def test_unavailable_wall_clock_gives_unknown_notice_without_ready_command(tmp_path):
    store, task, draft = _idle_task_draft(tmp_path)
    loop.run_loop(
        store,
        "builder",
        lambda record: pytest.fail("no turn expected"),
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now_iso=lambda: "bad clock",
        max_polls=1,
        manage_waiting=False,
    )
    notices = [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"
    assert draft.exists()


def test_expired_offered_state_does_not_stall_when_owner_is_alive(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=2801.0, monotonic=0.0)
    notices = [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"


def test_health_writer_keeps_unsent_task_warning_after_clean_turn(tmp_path):
    from agenttalk.wrapper.health import WrapperHealthWriter

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    store.advance_cursor("builder", task.id)
    store.send(sender="lead", recipient="builder", kind="message", body="write report")
    writer = WrapperHealthWriter(store, "builder", "codex", mode="wrapper-loop", min_interval=0)

    def drive(record):
        reply_transport.reply_draft_path(store, "builder", task.id).write_text("draft", encoding="utf-8")
        return True

    loop.run_loop(
        store, "builder", drive, max_turns=1, clock=lambda: 0.0, sleep=lambda _: None, on_health_idle=writer.idle
    )
    health = store.read_health("builder", ttl_seconds=999999)
    assert f"unsent_task_draft:{task.id}" in health["warnings"]


def test_second_broadcast_copy_does_not_treat_first_seats_answer_as_its_own(tmp_path):
    from agenttalk.wrapper import unsent_drafts

    store = Store(tmp_path)
    store.init(["lead", "builder", "other"])
    store.set_role("lead", "lead")
    meta = {"request_id": "task-broadcast", "broadcast_id": "task-broadcast"}
    first = store.send(sender="lead", recipient="builder", kind="task", body="work", meta=meta)
    second = store.send(sender="lead", recipient="other", kind="task", body="work", meta=meta)
    store.mark_thread_seen("other", "task-broadcast", second.id)
    store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-broadcast", "in_reply_to": first.id, "status": "done"},
    )
    draft = reply_transport.reply_draft_path(store, "other", second.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("other draft", encoding="utf-8")
    assert unsent_drafts.eligible_task(store, "other", draft) is None
    unsent_drafts.ReminderScan(store, "other").scan(current_id=None, wall=1000.0, monotonic=0.0)
    notices = [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == second.id]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"
    assert draft.exists() and not reply_transport.superseded_sidecar_path(draft).exists()


def test_commit_gated_turn_does_not_receive_the_old_draft_reminder(tmp_path):
    from agenttalk.wrapper.obligations import DETECTION_GRADE, DetectionCommitGate, PolicySnapshot

    store, task, draft = _idle_task_draft(tmp_path)
    store.send(sender="lead", recipient="builder", kind="question", body="please answer", meta={"request_id": "q-2"})
    policy = PolicySnapshot.from_mapping(
        {"schema_version": 1, "agents": {"builder": {"grade": DETECTION_GRADE}}}, "builder"
    )
    gate = DetectionCommitGate(store, "builder", policy, fence="wrapper-test")
    records = []

    def drive(record):
        records.append(record)
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS, summary="test")

    loop.run_loop(
        store,
        "builder",
        drive,
        commit_gate=gate,
        wrapper_generation="wrapper-test",
        clock=lambda: 0.0,
        sleep=lambda _: None,
        max_polls=1,
    )
    assert len(records) == 1 and "owed_action" in records[0]
    assert "unsent_task_draft" not in records[0]
    assert draft.exists()


def test_startup_excludes_live_draft_of_the_interrupted_current_head(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("partial", encoding="utf-8")
    records = []

    def fail(record):
        records.append(record)
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS, summary="interrupted", interrupted=True)

    loop.run_loop(store, "builder", fail, clock=lambda: 0.0, sleep=lambda _: None, max_polls=1)
    assert records and records[0]["id"] == task.id
    assert not draft.with_suffix(".unsent.json").exists()
    assert not [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]


@pytest.mark.parametrize("failure", ["blocked", "killed", "spawn"])
def test_failed_turn_preserves_reminder_chance(tmp_path, failure):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    store.send(sender="lead", recipient="builder", kind="message", body="new work")
    seen = []

    def blocked(record):
        seen.append(record)
        return loop.DriveOutcome(
            ok=False,
            context_delivered=failure != "spawn",
            failure_class=loop.CLASS_CONFIG_BLOCKED if failure == "blocked" else loop.CLASS_AMBIGUOUS,
            summary=failure,
            interrupted=failure == "killed",
        )

    loop.run_loop(
        store,
        "builder",
        blocked,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        max_polls=1,
        now_iso=lambda: "1970-01-01T00:16:40Z",
    )
    assert seen and seen[0]["unsent_task_draft"]["task_id"] == task.id
    assert unsent_drafts.discover(store, "builder", draft, now=1000.0)["state"] == "discovered"
    assert not [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]


def test_interrupted_offer_expiring_after_restart_is_unresolved(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    monkeypatch.setattr(unsent_drafts, "_owner_identity_gone", lambda *args: True)
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=2801.0, monotonic=0.0)
    notices = [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"


def test_overdue_check_runs_even_when_cadence_is_due_and_fails(tmp_path):
    store, task, draft = _idle_task_draft(tmp_path)
    calls = []

    def cadence():
        calls.append(True)
        return loop.CadenceResult(ran=True, ok=False, drove_turn=True)

    loop.run_loop(
        store,
        "builder",
        lambda record: pytest.fail("no ordinary turn expected"),
        clock=lambda: 0.0,
        sleep=lambda _: None,
        max_polls=1,
        cadence=cadence,
        now_iso=lambda: "1970-01-01T00:46:41Z",
    )
    assert calls and draft.exists()
    notices = [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "unresolved"


def test_one_shot_turn_does_not_get_a_reminder(tmp_path):
    store, task, draft = _idle_task_draft(tmp_path)
    store.send(sender="lead", recipient="builder", kind="question", body="question", meta={"request_id": "q-once"})
    records = []

    def drive(record):
        records.append(record)
        return True

    loop.run_loop(
        store, "builder", drive, only_request_id="q-once", max_turns=1, clock=lambda: 0.0, sleep=lambda _: None
    )
    assert records and "unsent_task_draft" not in records[0]
    assert draft.exists()


def test_clean_shown_turn_without_answer_notifies_once_across_restart(tmp_path):
    store, task, draft = _idle_task_draft(tmp_path)
    store.send(sender="lead", recipient="builder", kind="message", body="another matter")
    records = []

    def drive(record):
        records.append(record)
        return loop.DriveOutcome(ok=True, context_delivered="unsent_task_draft" in record)

    loop.run_loop(
        store,
        "builder",
        drive,
        max_turns=1,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now_iso=lambda: "1970-01-01T00:16:40Z",
    )
    assert records[0]["unsent_task_draft"]["task_id"] == task.id
    notices = [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "ignored"
    store.send(sender="lead", recipient="builder", kind="message", body="again")
    loop.run_loop(
        store,
        "builder",
        drive,
        max_turns=1,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now_iso=lambda: "1970-01-01T00:16:40Z",
    )
    assert "unsent_task_draft" not in records[-1]
    assert len([m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]) == 1
    assert draft.exists()


def test_ignored_notice_failure_retries_on_restart(tmp_path, monkeypatch):
    store, task, draft = _idle_task_draft(tmp_path)
    store.send(sender="lead", recipient="builder", kind="message", body="another matter")
    actual_send = store.send

    def sometimes_fail(**kwargs):
        if kwargs.get("meta", {}).get("stray_reply_draft") == "true":
            raise OSError("injected send failure")
        return actual_send(**kwargs)

    monkeypatch.setattr(store, "send", sometimes_fail)
    loop.run_loop(
        store,
        "builder",
        lambda record: loop.DriveOutcome(ok=True, context_delivered=True),
        max_turns=1,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now_iso=lambda: "1970-01-01T00:16:40Z",
    )
    assert not [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    monkeypatch.setattr(store, "send", actual_send)
    loop.run_loop(
        store,
        "builder",
        lambda record: True,
        max_polls=1,
        clock=lambda: 0.0,
        sleep=lambda _: None,
        now_iso=lambda: "1970-01-01T00:16:40Z",
    )
    notices = [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    assert len(notices) == 1 and notices[0].meta["srd_reason"] == "ignored"
    assert draft.exists()


def test_same_turn_accepted_and_draft_publishes_the_draft_as_done(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    store.set_role("lead", "lead")
    task = store.send(sender="lead", recipient="builder", kind="task", body="work", meta={"request_id": "task-1"})
    store.mark_thread_seen("builder", "task-1", task.id)

    def drive(record):
        store.send(
            sender="builder",
            recipient="lead",
            kind="task-response",
            body="accepted",
            meta={"request_id": "task-1", "in_reply_to": task.id, "status": "accepted"},
        )
        reply_transport.reply_draft_path(store, "builder", task.id).write_text("draft", encoding="utf-8")
        return True

    loop.run_loop(store, "builder", drive, max_turns=1, clock=lambda: 0.0, sleep=lambda _: None)
    draft = reply_transport.reply_draft_path(store, "builder", task.id)
    assert not draft.exists() and not reply_transport.superseded_sidecar_path(draft).exists()
    assert [(m.body, m.meta.get("status")) for m in store.messages_for("lead") if m.kind == "task-response"] == [
        ("accepted", "accepted"), ("draft", "done")]
    assert not [m for m in store.messages_for("lead") if m.meta.get("stray_reply_draft") == "true"]


def test_terminal_answer_wins_when_superseded_note_write_fails(tmp_path, monkeypatch):
    from agenttalk.wrapper import unsent_drafts

    store, task, draft = _idle_task_draft(tmp_path)
    digest = unsent_drafts.discover(store, "builder", draft, now=1000.0)["sha256"]
    assert unsent_drafts.offer(store, "builder", draft, digest, "aaaaaaaaaaaa")
    store.send(
        sender="builder",
        recipient="lead",
        kind="task-response",
        body="done",
        meta={"request_id": "task-1", "in_reply_to": task.id, "status": "done"},
    )
    actual = reply_transport.write_superseded_note
    monkeypatch.setattr(reply_transport, "write_superseded_note", lambda *args, **kwargs: None)
    assert (
        unsent_drafts.finish(store, "builder", draft, digest, "aaaaaaaaaaaa", delivered=True, clean=True) == "resolved"
    )
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=3000.0, monotonic=0.0)
    assert not [m for m in store.messages_for("lead") if m.meta.get("srd_message_id") == task.id]
    monkeypatch.setattr(reply_transport, "write_superseded_note", actual)
    unsent_drafts.ReminderScan(store, "builder").scan(current_id=None, wall=3001.0, monotonic=0.0)
    assert reply_transport.superseded_sidecar_path(draft).exists()


def test_superseded_sidecar_symlink_is_unknown_not_followed(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "builder"])
    draft = reply_transport.reply_draft_path(store, "builder", "20260101-010101-010101-ABCD")
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")
    other = tmp_path / "other.txt"
    other.write_text("draft-sha256: " + "0" * 64 + "\n", encoding="utf-8")
    try:
        reply_transport.superseded_sidecar_path(draft).symlink_to(other)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {type(exc).__name__}")
    assert draft not in reply_transport.stray_reply_drafts(store, "builder")


def test_stray_scan_does_not_follow_an_unsafe_draft_directory(tmp_path, monkeypatch):
    import stat
    from pathlib import Path
    from types import SimpleNamespace

    store = Store(tmp_path)
    store.init(["lead", "builder"])
    draft = reply_transport.reply_draft_path(store, "builder", "20260101-010101-010101-ABCD")
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text("draft", encoding="utf-8")
    actual = Path.lstat

    def lstat(path):
        if path == draft.parent:
            return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=1024)
        return actual(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert reply_transport.stray_reply_drafts(store, "builder") == []
