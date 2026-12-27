"""#162: the reply-refusals sink (module, CLI, doctor + status surfacing).

A SEPARATE sink from the poison-inbound `Store.dead_letter()` path - see
`reply_refusals.py`'s own module docstring. Covers the sink functions
directly, the `reply-refusal list/show/resolve` CLI verbs (incl. the
liaison/sole-lead authority gate on resolve, mirroring `dead-letter
resolve`), doctor's `_check_reply_refused`, and `status`'s summary line -
all resolved-aware (a resolved entry drops out of the default list/WARN/
summary, same convention as dead-letter's own resolved-awareness).
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_1227_busy_files import held

from agenttalk import cli, doctor, health as hm, reply_refusals
from agenttalk.store import Store


def _store(tmp_path: Path) -> Store:
    s = Store(tmp_path)
    s.init(["alpha", "beta"])
    return s


def _run(root: Path, *argv: str) -> int:
    return cli.main(["--root", str(root), *argv])


def _seed(s: Store, *, agent: str = "beta", mid: str = "20990101-000000-000000-RFSD",
          reason: str = "OSError: publication lock timeout") -> str:
    reply_refusals.record_reply_refusal(
        s, agent=agent, original_message_id=mid, original_from="alpha",
        intended_kind="message", reason=reason,
        draft_path=str(s.dir / "reply-drafts" / agent / f"{mid}.refused.md"),
        correlation={"request_id": "q-162"}, at=hm.now_iso(),
    )
    return mid


# --------------------------------------------------------------- sink module

def test_record_list_read_round_trip(tmp_path: Path) -> None:
    s = _store(tmp_path)
    mid = _seed(s)
    items = reply_refusals.list_reply_refusals(s)
    assert len(items) == 1
    assert items[0]["original_message_id"] == mid
    assert items[0]["_agent"] == "beta"
    record = reply_refusals.read_reply_refusal(s, "beta", mid)
    assert record is not None
    assert record["reason"] == "OSError: publication lock timeout"
    assert record["correlation"] == {"request_id": "q-162"}
    assert reply_refusals.reply_refusal_count(s) == 1
    assert not reply_refusals.is_resolved(s, "beta", mid)


def test_list_filters_by_agent(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.init(["alpha", "beta", "gamma"])
    _seed(s, agent="beta", mid="20990101-000000-000000-AAAA")
    _seed(s, agent="gamma", mid="20990101-000000-000000-BBBB")
    assert len(reply_refusals.list_reply_refusals(s, "beta")) == 1
    assert len(reply_refusals.list_reply_refusals(s, "gamma")) == 1
    assert len(reply_refusals.list_reply_refusals(s)) == 2


def test_record_collision_gets_a_distinct_timestamped_sibling(tmp_path: Path) -> None:
    # A second refusal on the SAME original_message_id (a retried draft) must
    # not silently overwrite the first - collision-safe, same convention
    # Store.dead_letter() uses for its own payload collisions.
    s = _store(tmp_path)
    mid = "20990101-000000-000000-RFSD"
    p1 = reply_refusals.record_reply_refusal(
        s, agent="beta", original_message_id=mid, original_from="alpha",
        intended_kind="message", reason="first", draft_path="d1",
        correlation={}, at="2026-09-16T00:00:00Z")
    p2 = reply_refusals.record_reply_refusal(
        s, agent="beta", original_message_id=mid, original_from="alpha",
        intended_kind="message", reason="second", draft_path="d2",
        correlation={}, at="2026-09-16T00:00:01Z")
    assert p1 != p2
    assert p1.exists() and p2.exists()


def test_resolve_requires_non_empty_reason(tmp_path: Path) -> None:
    s = _store(tmp_path)
    mid = _seed(s)
    try:
        reply_refusals.resolve_reply_refusal(
            s, "beta", mid, reason="   ", sender="alpha", at=hm.now_iso())
        raised = False
    except ValueError:
        raised = True
    assert raised
    assert not reply_refusals.is_resolved(s, "beta", mid)


def test_resolve_unknown_record_raises(tmp_path: Path) -> None:
    s = _store(tmp_path)
    try:
        reply_refusals.resolve_reply_refusal(
            s, "beta", "20990101-000000-000000-NONE", reason="x",
            sender="alpha", at=hm.now_iso())
        raised = False
    except FileNotFoundError:
        raised = True
    assert raised


# --------------------------------------------------------------------- CLI

def test_cli_list_show_empty(tmp_path: Path) -> None:
    _store(tmp_path)
    assert _run(tmp_path, "reply-refusal", "list") == 0
    rc = _run(tmp_path, "reply-refusal", "show", "--agent", "beta", "--id", "nope")
    assert rc == 2


def test_cli_list_and_show_populated(tmp_path: Path, capsys) -> None:
    s = _store(tmp_path)
    mid = _seed(s)
    assert _run(tmp_path, "reply-refusal", "list") == 0
    out = capsys.readouterr().out
    assert "beta/" + mid in out
    assert _run(tmp_path, "reply-refusal", "show", "--agent", "beta", "--id", mid) == 0
    out = capsys.readouterr().out
    assert "publication lock timeout" in out
    # #162 review ask: show prints a ready-to-run re-publish recipe.
    assert f"agenttalk reply --from beta --to-id {mid}" in out


def test_cli_resolve_requires_liaison_authority(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    mid = _seed(s)
    rc = _run(tmp_path, "reply-refusal", "resolve", "--from", "beta",
              "--agent", "beta", "--id", mid, "--reason", "not authorized")
    assert rc == 2
    assert not reply_refusals.is_resolved(s, "beta", mid)


def test_cli_resolve_requires_reason(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    mid = _seed(s)
    rc = _run(tmp_path, "reply-refusal", "resolve", "--from", "alpha",
              "--agent", "beta", "--id", mid, "--reason", "   ")
    assert rc == 2
    assert not reply_refusals.is_resolved(s, "beta", mid)


def test_cli_resolve_hides_from_default_list(tmp_path: Path, capsys) -> None:
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    mid = _seed(s)
    rc = _run(tmp_path, "reply-refusal", "resolve", "--from", "alpha",
              "--agent", "beta", "--id", mid, "--reason", "requeued by hand")
    assert rc == 0
    assert reply_refusals.is_resolved(s, "beta", mid)
    _run(tmp_path, "reply-refusal", "list")
    assert "none" in capsys.readouterr().out
    _run(tmp_path, "reply-refusal", "list", "--all")
    assert ("beta/" + mid) in capsys.readouterr().out


# ------------------------------------------------------------ doctor + status

def test_doctor_check_absent_when_none(tmp_path: Path) -> None:
    s = _store(tmp_path)
    assert doctor._check_reply_refused(s) is None


def test_doctor_check_warns_when_routable(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    mid = _seed(s)
    check = doctor._check_reply_refused(s)
    assert check is not None
    assert check.status == "warn"
    assert check.details.startswith("1 answer(s) not confirmed as sent. The saved copies are available for review.")
    assert mid in check.details


def test_doctor_check_errors_loud_when_unroutable(tmp_path: Path) -> None:
    # No operator_facing liaison and no sole lead configured at all.
    s = _store(tmp_path)
    _seed(s)
    check = doctor._check_reply_refused(s)
    assert check is not None
    assert check.status == "error"
    assert check.details.startswith("1 answer(s) not confirmed as sent. The saved copies are available for review.")
    assert "No liaison or sole lead" in check.details


def test_doctor_check_errors_when_only_target_is_the_sender(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.set_role("beta", "lead")
    _seed(s, agent="beta")
    check = doctor._check_reply_refused(s)
    assert check is not None
    assert check.status == "error"
    assert check.details.startswith("1 answer(s) not confirmed as sent. The saved copies are available for review.")
    assert "beta cannot notify itself" in check.details


def test_doctor_check_clears_once_resolved(tmp_path: Path) -> None:
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    mid = _seed(s)
    assert doctor._check_reply_refused(s) is not None
    reply_refusals.resolve_reply_refusal(
        s, "beta", mid, reason="handled", sender="alpha", at=hm.now_iso())
    assert doctor._check_reply_refused(s) is None


def test_status_summary_line_and_json(tmp_path: Path, capsys) -> None:
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    _seed(s)
    assert _run(tmp_path, "status") == 0
    out = capsys.readouterr().out
    assert "reply-refused: 1 answer(s) not confirmed as sent" in out
    assert "agenttalk reply-refusal list" in out
    assert _run(tmp_path, "status", "--json") == 0
    import json
    payload = json.loads(capsys.readouterr().out)
    assert payload["reply_refused_count"] == 1


def test_status_summary_line_absent_when_resolved(tmp_path: Path, capsys) -> None:
    s = _store(tmp_path)
    s.set_role("alpha", "lead")
    mid = _seed(s)
    reply_refusals.resolve_reply_refusal(
        s, "beta", mid, reason="handled", sender="alpha", at=hm.now_iso())
    assert _run(tmp_path, "status") == 0
    assert "reply-refused" not in capsys.readouterr().out


# ---------------------------------------------------------------- #1377: the printed command, run as printed


def _printed_show(tmp_path, capsys, kind):
    """A saved answer to one open request of `kind`, and what `reply-refusal show` prints for it."""
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    msg = store.send(sender="lead", recipient="worker", kind=kind, body="work", meta={"request_id": "trial"})
    draft = tmp_path / "answer.md"
    draft.write_text("finished", encoding="utf-8")
    reply_refusals.record_reply_refusal(
        store, agent="worker", original_message_id=msg.id, original_from="lead",
        intended_kind="task-response" if kind == "task" else "message", reason="r", draft_path=str(draft),
        correlation={"request_id": "trial"}, at="2099-01-01T00:00:00Z")
    assert _run(tmp_path, "reply-refusal", "show", "--agent", "worker", "--id", msg.id) == 0
    return store, msg, draft, capsys.readouterr().out.splitlines()


def _as_printed(root, shell, command):
    """Run one printed `agenttalk ...` line in a shell; `agenttalk` there is this checkout."""
    if shell == "pwsh":
        exe = shutil.which("pwsh")
        if exe is None:
            pytest.skip("PowerShell 7 is not installed")
        script = f"function agenttalk {{ & '{sys.executable}' -m agenttalk @args }}; {command}; exit $LASTEXITCODE"
        argv = [exe, "-NoProfile", "-NonInteractive", "-Command", script]
    else:
        argv = [sys.executable, "-m", "agenttalk", *shlex.split(command)[1:]]
    env = {**os.environ, "AGENTTALK_ROOT": str(root),
           "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    return subprocess.run(argv, env=env, cwd=root, capture_output=True, text=True, timeout=120)


def _filled(lines, draft):
    """The printed reply command with the saved file filled in, as the note beside it asks."""
    command, = [ln for ln in lines if ln.startswith("agenttalk reply ")]
    return command.split("  (not a ready command")[0].replace("<f>", f"'{draft.as_posix()}'")


@pytest.mark.parametrize("shell", ["python", "pwsh"])
@pytest.mark.parametrize("kind", ["task", "question"])
def test_the_printed_commands_close_the_request(tmp_path, capsys, shell, kind):
    store, msg, draft, lines = _printed_show(tmp_path, capsys, kind)
    look, = [ln for ln in lines if ln.startswith("First look at request trial: ")]
    threads = look.split(": ", 1)[1]
    before = _as_printed(tmp_path, shell, threads)
    assert before.returncode == 0 and "[OWED-INBOUND ] trial" in before.stdout, before.stderr
    assert ("Change the status when the work is not finished." in lines) == (kind == "task")

    sent = _as_printed(tmp_path, shell, _filled(lines, draft))

    assert sent.returncode == 0, sent.stderr
    answer, = store.messages_for("lead")
    assert (answer.kind, answer.meta.get("status")) == (
        ("task-response", "done") if kind == "task" else ("message", None))
    asker = _as_printed(tmp_path, shell, "agenttalk threads --for lead --all").stdout
    assert "[REPLY-WAITING] trial" in asker and "open-outbound=0" in asker, asker  # answered, not yet read
    assert "[closed       ] trial" in _as_printed(tmp_path, shell, threads).stdout


@pytest.mark.parametrize("shell", ["python", "pwsh"])
def test_the_printed_commands_for_a_withdrawn_task_publish_nothing(tmp_path, capsys, shell):
    store, msg, draft, lines = _printed_show(tmp_path, capsys, "task")
    assert _run(tmp_path, "rescind", "--from", "lead", "--to-request", "trial", "-m", "not needed") == 0
    look, = [ln for ln in lines if ln.startswith("First look at request trial: ")]
    assert "[SUPERSEDED   ] trial" in _as_printed(tmp_path, shell, look.split(": ", 1)[1]).stdout

    sent = _as_printed(tmp_path, shell, _filled(lines, draft))

    assert sent.returncode != 0 and "nothing was published" in sent.stderr
    assert store.messages_for("lead") == []


HIDDEN = ("A file that another program holds can hide an answer from this list. "
          "If delivery was not confirmed, ask {who} before you send.")
UNNUMBERED = ("This message has no request number, so no list shows it. "
              "Ask {who} whether message {mid} still needs an answer.")
WANTED = "Send this text only when the request has no answer yet and still wants one."


def _show_changed_record(tmp_path, capsys, kind, **change):
    """What `show` prints after the saved record was changed; a value of ... removes the field."""
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    msg = store.send(sender="lead", recipient="worker", kind=kind, body="work", meta={"request_id": "trial"})
    path = reply_refusals.record_reply_refusal(
        store, agent="worker", original_message_id=msg.id, original_from="lead", intended_kind="message",
        reason="r", draft_path=str(tmp_path / "a.md"), correlation={"request_id": "trial"}, at="2099-01-01T00:00:00Z")
    record = {**json.loads(path.read_text(encoding="utf-8")), **change}
    path.write_text(json.dumps({k: v for k, v in record.items() if v is not ...}), encoding="utf-8")
    assert _run(tmp_path, "reply-refusal", "show", "--agent", "worker", "--id", msg.id) == 0
    return msg, capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("correlation", [{}, "trial", ["trial"], ..., {"request_id": ""}, {"request_id": 7}],
                         ids=["none", "string", "list", "missing", "empty", "number"])
def test_without_a_request_number_the_sender_is_named_instead_of_a_list(tmp_path, capsys, correlation):
    msg, lines = _show_changed_record(tmp_path, capsys, "question", correlation=correlation)
    at = lines.index(UNNUMBERED.format(who="lead", mid=msg.id))
    assert lines[at + 1] == WANTED and lines[at + 2].startswith("agenttalk reply --from worker ")
    assert not [ln for ln in lines if ln.startswith(("First look", "A file that"))]


@pytest.mark.parametrize("sender", ["", ...], ids=["empty", "missing"])
@pytest.mark.parametrize("correlation", [{}, {"request_id": "trial"}], ids=["unnumbered", "numbered"])
def test_a_missing_sender_is_called_the_sender(tmp_path, capsys, sender, correlation):
    msg, lines = _show_changed_record(tmp_path, capsys, "question", original_from=sender, correlation=correlation)
    expected = HIDDEN.format(who="the sender") if correlation else UNNUMBERED.format(who="the sender", mid=msg.id)
    assert expected in lines


def test_a_held_answer_leaves_the_task_listed_as_owed_and_the_text_says_so(tmp_path, capsys):
    store = Store(tmp_path)
    store.init(["lead", "worker"])
    store.set_role("lead", "lead")
    msg = store.send(sender="lead", recipient="worker", kind="task", body="work", meta={"request_id": "trial"})
    stored = store.send(sender="worker", recipient="lead", kind="task-response", body="finished",
                        meta={"in_reply_to": msg.id, "request_id": "trial", "status": "done"})
    reply_refusals.record_reply_refusal(
        store, agent="worker", original_message_id=msg.id, original_from="lead", intended_kind="task-response",
        reason="r", draft_path=str(tmp_path / "a.md"), correlation={"request_id": "trial"}, at="2099-01-01T00:00:00Z")
    path, = store.messages_dir.glob(f"*{stored.id}*")
    with held(store, path):
        assert _run(tmp_path, "reply-refusal", "show", "--agent", "worker", "--id", msg.id) == 0
        shown = capsys.readouterr().out.splitlines()
        assert _run(tmp_path, "threads", "--for", "worker", "--all") == 0
        listed = capsys.readouterr().out
    assert "[OWED-INBOUND ] trial" in listed
    at = shown.index("First look at request trial: agenttalk threads --for worker --all")
    assert shown[at + 1:at + 3] == [WANTED, HIDDEN.format(who="lead")]
