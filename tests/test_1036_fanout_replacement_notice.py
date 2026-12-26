"""Replacement reminders also cover task fan-outs."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["lead", "worker", "reviewer"])
    store.set_role("lead", "lead")
    store.set_role("worker", "worker")
    store.set_role("reviewer", "reviewer")
    for member in ("worker", "reviewer"):
        store.write_health(member, {"state": "running", "agenttalk_version": "0.88.0"})
    return store


def run(bus, *args):
    try:
        return cli.main(["--root", str(bus.root), *args])
    except SystemExit as exc:
        return exc.code


def task(bus, rid, recipient="worker", *extra):
    return run(
        bus,
        "task",
        "--from",
        "lead",
        "--to",
        recipient,
        "--work-item",
        "sample",
        "--stage",
        "build",
        "--meta",
        "request_id=" + rid,
        "-m",
        "work",
        "--quiet",
        *extra,
    )


def fanout(bus, rid, *extra):
    return run(
        bus,
        "broadcast",
        "--from",
        "lead",
        "--kind",
        "task",
        "--meta",
        "request_id=" + rid,
        "--meta",
        "work_item=sample",
        "--meta",
        "stage=build",
        "-m",
        "work",
        "--quiet",
        *extra,
    )


@pytest.mark.parametrize("outcome", ["success", "partial", "none"])
def test_broadcast_replacement_notice_follows_durable_write(bus, capsys, monkeypatch, outcome):
    assert task(bus, "old") == 0
    capsys.readouterr()
    if outcome != "success":
        original = Store.send
        calls = []

        def send_with_failure(self, **kwargs):
            calls.append(kwargs["recipient"])
            if len(calls) == (2 if outcome == "partial" else 1):
                raise OSError("injected publication failure")
            return original(self, **kwargs)

        monkeypatch.setattr(Store, "send", send_with_failure)
    audience = ("--to-role", "worker") if outcome == "success" else ("--all",)
    rc = fanout(bus, "new", "--meta", "supersedes=old", *audience)
    output = capsys.readouterr()
    assert rc == (0 if outcome == "success" else 5)
    written = [m for m in bus.valid_messages() if m.meta.get("request_id") == "new"]
    assert len(written) == (0 if outcome == "none" else 1)
    assert output.err.count("Replacing a request does not cancel it.") == bool(written)
    if written:
        assert "`agenttalk --root " in output.err and " rescind --from lead --to-request old`." in output.err


SRC = str(Path(__file__).resolve().parents[1] / "src")
RUN_CLI = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); from agenttalk.cli import main; sys.exit(main(sys.argv[1:]))"
)


def shells():
    """The real shells to paste a printed line into: PowerShell 7 where installed, and bash outside Windows (on Windows
    a bash found on PATH may be WSL's, which cannot run this Python)."""
    found = shutil.which("pwsh") or next(
        (p for p in ("C:/Program Files/PowerShell/7/pwsh.exe",) if os.path.isfile(p)), None
    )
    if found:
        yield (
            found,
            "ps1",
            "function agenttalk { & $env:AT_PY -I -c $env:AT_CODE $env:AT_SRC @args }\n{line}\nexit $LASTEXITCODE\n",
        )
    if os.name != "nt" and shutil.which("bash"):
        yield shutil.which("bash"), "sh", 'agenttalk() { "$AT_PY" -I -c "$AT_CODE" "$AT_SRC" "$@"; }\n{line}\n'


def paste(line, shell, suffix, script, folder):
    """Run the printed ``line`` exactly as printed, from ``folder`` (not the project), in an environment built from
    scratch: no agent identity and no project root, so the line itself must carry both. PATHEXT stays: without it
    PowerShell hands python.exe to Windows to open, in the background, instead of running it."""
    path = folder / f"pasted.{suffix}"
    path.write_text(script.replace("{line}", line), encoding="utf-8", newline="\n")
    env = {
        k: os.environ[k]
        for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP", "HOME", "USERPROFILE")
        if k in os.environ
    }
    env.update(AT_PY=sys.executable, AT_CODE=RUN_CLI, AT_SRC=SRC, MADE_UP_SECRET="not-a-real-secret-1036")
    argv = [shell, "-NoProfile", "-NonInteractive", "-File", str(path)] if suffix == "ps1" else [shell, str(path)]
    return subprocess.run(argv, cwd=folder, env=env, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("requester", ["lead", "reviewer"], ids=["own-request", "lead-replaces-reviewer"])
@pytest.mark.parametrize("sender", ["task", "broadcast"])
def test_printed_rescind_runs_as_printed_in_a_clean_shell(bus, capsys, tmp_path_factory, sender, requester):
    available = list(shells())
    if not available:
        pytest.skip("neither PowerShell 7 nor bash is installed")
    if requester == "reviewer":
        bus.set_operator_facing("reviewer")  # the liaison may open a task, and the lead may replace it
    for shell, suffix, script in available:
        old = f"old-{suffix}"
        assert run(bus, "task", "--from", requester, "--to", "worker", "--work-item", "sample", "--stage", "build",
                   "--meta", "request_id=" + old, "-m", "work", "--quiet") == 0  # fmt: skip
        capsys.readouterr()
        if sender == "task":
            assert task(bus, f"new-{suffix}", "worker", "--supersedes", old) == 0
        else:
            assert fanout(bus, f"new-{suffix}", "--meta", "supersedes=" + old, "--to-role", "worker") == 0
        notice = capsys.readouterr().err
        match = re.search(r"should run `([^`]+)`\.", notice)
        assert match and "not a ready command" not in notice, notice
        line = match.group(1)
        assert shlex.split(line)[3:] == ["rescind", "--from", requester, "--to-request", old], line
        stored = len(bus.valid_messages())
        done = paste(line, shell, suffix, script, tmp_path_factory.mktemp("elsewhere"))
        assert done.returncode == 0, (line, done.stdout, done.stderr)
        assert "not-a-real-secret" not in done.stdout + done.stderr
        assert len(bus.valid_messages()) == stored + 1
        assert run(bus, "check", "--for", "worker", "--to-request", old, "--json") == 3
        assert json.loads(capsys.readouterr().out)["state"] == "superseded"


def test_a_store_folder_that_cannot_be_quoted_is_a_placeholder(tmp_path, capsys):
    store = Store(tmp_path / "odd&folder")
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    store.write_health("worker", {"state": "running", "agenttalk_version": "0.88.0"})
    assert task(store, "old") == 0 and task(store, "new", "worker", "--supersedes", "old") == 0
    notice = capsys.readouterr().err
    assert "`agenttalk --root <root> rescind --from lead --to-request old  (not a ready command: <root> is " in notice
    assert "odd&folder" not in notice


def test_task_and_broadcast_print_one_sentence_from_one_helper(bus, capsys):
    assert task(bus, "old-a") == 0 and task(bus, "old-b") == 0
    capsys.readouterr()
    assert task(bus, "new-a", "worker", "--supersedes", "old-a") == 0
    by_task = [line for line in capsys.readouterr().err.splitlines(keepends=True) if "does not cancel" in line]
    assert fanout(bus, "new-b", "--meta", "supersedes=old-b", "--to-role", "worker") == 0
    by_broadcast = [line for line in capsys.readouterr().err.splitlines(keepends=True) if "does not cancel" in line]
    assert by_task == [cli._replacement_notice(bus, "task", {"supersedes": "old-a"})]
    assert by_broadcast == [cli._replacement_notice(bus, "task", {"supersedes": "old-b"})]
    by_task, by_broadcast = by_task[0], by_broadcast[0]
    assert by_task.replace("old-a", "old") == by_broadcast.replace("old-b", "old")
    assert cli._replacement_notice(bus, "question", {"supersedes": "old-a"}) is None
    assert cli._replacement_notice(bus, "task", {}) is None


def test_replaced_fanout_reminder_for_each_member_and_requester(bus, capsys):
    assert fanout(bus, "old", "--all") == 0
    copies = [m for m in bus.valid_messages() if m.meta.get("request_id") == "old"]
    assert {m.recipient for m in copies} == {"worker", "reviewer"}
    baseline = {}
    for viewer in ("worker", "reviewer", "lead"):
        code = run(bus, "check", "--for", viewer, "--to-request", "old", "--json")
        baseline[viewer] = (code, json.loads(capsys.readouterr().out))
    assert task(bus, "new", "worker", "--supersedes", "old") == 0
    capsys.readouterr()
    for viewer in ("worker", "reviewer", "lead"):
        assert run(bus, "check", "--for", viewer, "--to-request", "old") == baseline[viewer][0]
        output = capsys.readouterr().out
        assert "replaced by new" in output
        if viewer == "reviewer":
            assert "for worker" in output and "answer the new request" not in output
        assert run(bus, "threads", "--for", viewer, "--all") == 0
        assert "replaced by new" in capsys.readouterr().out
        assert run(bus, "check", "--for", viewer, "--to-request", "old", "--json") == baseline[viewer][0]
        assert json.loads(capsys.readouterr().out) == baseline[viewer][1]


def test_fanout_reminder_tracks_chain_until_end_is_answered(bus, capsys):
    assert fanout(bus, "old", "--all") == 0
    assert task(bus, "middle", "worker", "--supersedes", "old") == 0
    assert task(bus, "end", "reviewer", "--supersedes", "middle") == 0
    capsys.readouterr()
    assert run(bus, "check", "--for", "worker", "--to-request", "old") == 0
    output = capsys.readouterr().out
    assert "replaced by end for reviewer" in output and "answer the new request" not in output
    # #1037: every seat that got a copy of a task broadcast has its own thread, so this is 0, no longer 4 (unknown)
    assert run(bus, "check", "--for", "reviewer", "--to-request", "old") == 0
    assert "replaced by end (not cancelled; ask the requester or answer the new request)" in capsys.readouterr().out
    assert (
        run(
            bus,
            "reply",
            "--from",
            "reviewer",
            "--to-request",
            "end",
            "--kind",
            "task-response",
            "--meta",
            "status=done",
            "-m",
            "done",
            "--quiet",
        )
        == 0
    )
    capsys.readouterr()
    assert run(bus, "check", "--for", "worker", "--to-request", "old") == 0
    assert "replaced by" not in capsys.readouterr().out


@pytest.mark.parametrize("mismatched", [False, True], ids=["matching", "mismatched"])
def test_chain_end_requires_matching_fanout_copies(bus, capsys, monkeypatch, mismatched):
    assert fanout(bus, "old", "--all") == 0
    assert task(bus, "middle", "worker", "--supersedes", "old") == 0
    # The mismatched case needs end copies whose metadata differ, which one CLI broadcast
    # cannot send. So both cases send end through the CLI without --supersedes, then attach
    # its replacement edge in the validated-message view, as the ambiguous-copy tests below do.
    assert fanout(bus, "end", "--all") == 0
    messages = bus.valid_messages()
    ends = [m for m in messages if m.meta.get("request_id") == "end"]
    assert {m.recipient for m in ends} == {"worker", "reviewer"}
    patched = {
        m.id: replace(m, meta={**m.meta, "supersedes": "middle", **({"stage": "fix"} if mismatched and i == 1 else {})})
        for i, m in enumerate(ends)
    }
    monkeypatch.setattr(Store, "valid_messages", lambda self: [patched.get(m.id, m) for m in messages])
    capsys.readouterr()
    for viewer in ("lead", "worker", "reviewer"):
        for command in (("threads", "--for", viewer, "--all"), ("check", "--for", viewer, "--to-request", "old")):
            run(bus, *command)
            out = capsys.readouterr().out
            assert ("replaced by end" in out) is not mismatched, (viewer, command, out)
            assert "replaced by middle" not in out


@pytest.mark.parametrize("mismatch", ["sender", "recipient", "metadata"])
def test_ambiguous_fanout_never_shows_reminder(bus, monkeypatch, mismatch):
    assert fanout(bus, "old", "--all") == 0
    assert task(bus, "new", "worker", "--supersedes", "old") == 0
    messages = bus.valid_messages()
    copies = [m for m in messages if m.meta.get("request_id") == "old"]
    altered = replace(
        copies[1],
        **(
            {"sender": "reviewer"}
            if mismatch == "sender"
            else {"recipient": copies[0].recipient}
            if mismatch == "recipient"
            else {"meta": {**copies[1].meta, "stage": "fix"}}
        ),
    )
    monkeypatch.setattr(Store, "valid_messages", lambda self: [altered if m.id == altered.id else m for m in messages])
    assert "old" not in cli._replacement_notes(bus.valid_messages(), "worker")
