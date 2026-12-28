"""#1233: a failed guard release must identify a message that already landed."""

import errno
import json
import os
import re
import shlex

import pytest

from agenttalk import cli, intents, store as store_mod, web
from agenttalk.store import Store


@pytest.mark.parametrize("guard", ["retirement", "message-publication"])
@pytest.mark.parametrize("command", ["send", "task", "reply", "rescind"])
def test_saved_message_is_named_when_publication_guard_release_fails(tmp_path, monkeypatch, capsys, guard, command):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    store.set_operator_facing("lead")
    question = store.send(sender="lead", recipient="beta", kind="question", body="initial", meta={"request_id": "q-1"})
    payload = "saved once for " + command
    commands = {
        "send": ["send", "--from", "lead", "--to", "beta", "-m", payload],
        "task": ["task", "--from", "lead", "--to", "beta", "--force", "-m", payload],
        "reply": ["reply", "--from", "beta", "--to-id", question.id, "-m", payload],
        "rescind": ["rescind", "--from", "lead", "--to-request", "q-1", "-m", payload],
    }
    original = store_mod._release_file_lock
    injected = []

    def fail_after_save(fd):
        target = store.dir / f".{guard}.generation"
        same = target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        published = [json.loads(p.read_text(encoding="utf-8")) for p in store.messages_dir.glob("*.json")]
        landed = [m for m in published if m.get("body") == payload]
        original(fd)
        if same and landed and not injected:
            injected.append(landed[0]["id"])
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_save)
    capsys.readouterr()
    code = cli.main(["--root", str(tmp_path), *commands[command]])
    out, err = capsys.readouterr()
    saved = [m for m in store.valid_messages() if m.body == payload]
    assert len(saved) == 1 and injected == [saved[0].id], (code, out, err, injected)
    assert "do not repeat" in (out + err).lower() and saved[0].id in (out + err), (code, out, err)
    assert "may be missing" not in (out + err).lower()
    assert "agenttalk recv --for" in (out + err)
    assert (
        cli.main(
            [
                "--root",
                str(tmp_path),
                "recv",
                "--for",
                saved[0].recipient,
                "--since",
                "00000000-000000-000000-0000",
                "--include-control",
            ]
        )
        == 0
    )
    assert saved[0].id in capsys.readouterr().out


def test_release_before_publication_and_second_command_do_not_claim_saved(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    original = store_mod._release_file_lock
    replace = store_mod.os.replace
    failed = []

    def fail_before_publication(fd):
        target = store.dir / ".message-publication.generation"
        same = target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        original(fd)
        if same:
            failed.append(True)
            raise OSError(errno.EIO, "injected release failure")

    assert cli.main(["--root", str(tmp_path), "send", "--from", "lead", "--to", "beta", "-m", "first"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(store_mod, "_release_file_lock", fail_before_publication)

    def refuse_message(src, dst):
        if str(src).endswith(".pending"):
            raise OSError(errno.EIO, "before save")
        return replace(src, dst)

    monkeypatch.setattr(store_mod.os, "replace", refuse_message)
    assert cli.main(["--root", str(tmp_path), "send", "--from", "lead", "--to", "beta", "-m", "second"]) != 0
    out, err = capsys.readouterr()
    assert failed
    assert "do not repeat" not in (out + err).lower()
    assert not [m for m in store.valid_messages() if m.body == "second"]


@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize("phase", ["fresh", "resume"])
@pytest.mark.parametrize("fail_last", [False, True])
def test_partial_group_send_names_only_saved_copy(tmp_path, monkeypatch, capsys, json_output, phase, fail_last):
    root = tmp_path / ("team with spaces" if json_output else "team")
    root.mkdir()
    store = Store(root)
    store.init(["lead", "beta", "gamma", "delta"])
    original = store_mod._release_file_lock
    threshold = [1]
    injected = []

    def fail_after_first_copy(fd):
        target = store.dir / ".message-publication.generation"
        same = target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        published = [json.loads(p.read_text(encoding="utf-8")) for p in store.messages_dir.glob("*.json")]
        original(fd)
        copies = [m for m in published if m.get("body") == "group payload"]
        if same and len(copies) == threshold[0] and not injected:
            injected.append(True)
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_first_copy)
    command = ["--root", str(root), "broadcast", "--from", "lead", "--all", "-m", "group payload"]
    if phase == "resume":
        assert cli.main(command) != 0
        capsys.readouterr()
        first = [m for m in store.valid_messages() if m.body == "group payload"]
        assert len(first) == 1
        command = ["--root", str(root), "broadcast", "--from", "lead", "--resume", first[0].meta["broadcast_id"]]
        injected.clear()
    threshold[0] = 3 if fail_last else (2 if phase == "resume" else 1)
    assert cli.main(command + (["--json"] if json_output else [])) != 0
    out, err = capsys.readouterr()
    saved = [m for m in store.valid_messages() if m.body == "group payload"]
    assert len(saved) == threshold[0]
    assert saved[-1].id in (out + err) and saved[-1].recipient in (out + err)
    missing = sorted({"beta", "gamma", "delta"} - {m.recipient for m in saved})
    assert "may be missing" not in (out + err).lower()
    if missing:
        assert "--resume" in err and "rescind" in err
        assert all(name in (out + err) for name in missing)
    else:
        assert "every copy was saved" in err.lower() and "lock" in err.lower()
    if json_output:
        result = json.loads(out)
        assert set(result) == {"batch_id", "delivered", "missed"}
        assert set(result["delivered"]) == {m.recipient for m in saved}
        assert sorted(result["missed"]) == missing
    else:
        delivered_line = re.search(r"^delivered=\[(.*)\]$", out, re.MULTILINE)
        missed_line = re.search(r"^missed=\[(.*)\]$", out, re.MULTILINE)
        assert delivered_line and missed_line
        assert set(filter(None, delivered_line.group(1).split(", "))) == {m.recipient for m in saved}
        assert sorted(filter(None, missed_line.group(1).split(", "))) == missing
    if missing:
        monkeypatch.setattr(store_mod, "_release_file_lock", original)
        printed = re.search(r"`(agenttalk [^`]*--resume [^`]*)`", err)
        assert printed
        printed_args = shlex.split(printed.group(1))[1:]
        assert printed_args[:2] == ["--root", str(root.resolve())]
        assert cli.main(printed_args) == 0
        assert len([m for m in store.valid_messages() if m.body == "group payload"]) == 3


@pytest.mark.parametrize("target", ["--all", "--to-group"])
@pytest.mark.parametrize("fail_last", [False, True])
def test_release_saved_copy_reports_and_recovers_only_missing(tmp_path, monkeypatch, capsys, target, fail_last):
    root = tmp_path / "team with spaces"
    root.mkdir()
    store = Store(root)
    store.init(["lead", "beta", "gamma", "delta"])
    store.set_operator_facing("lead")
    store.set_group("pod", ["beta", "gamma", "delta"])
    original = store_mod._release_file_lock
    injected = []
    threshold = 3 if fail_last else 1

    def fail_after_copy(fd):
        guard = store.dir / ".message-publication.generation"
        same = guard.exists() and os.path.samestat(os.fstat(fd), guard.stat())
        copies = [json.loads(p.read_text(encoding="utf-8")) for p in store.messages_dir.glob("*.json")]
        original(fd)
        if same and len([m for m in copies if m.get("kind") == "release"]) == threshold and not injected:
            injected.append(True)
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_copy)
    audience = [target, "pod"] if target == "--to-group" else [target]
    assert (
        cli.main(["--root", str(root), "release", "--from", "lead", *audience, "--relay-human", "-m", "stand down"])
        != 0
    )
    out, err = capsys.readouterr()
    saved = [m for m in store.valid_messages() if m.kind == "release"]
    delivered = {m.recipient for m in saved}
    missed = {"beta", "gamma", "delta"} - delivered
    assert injected and len(saved) == threshold
    assert f"delivered=[{', '.join(m.recipient for m in saved)}]" in out
    line = re.search(r"^missed=\[(.*)\]$", out, re.MULTILINE)
    assert line and set(filter(None, line.group(1).split(", "))) == missed
    assert saved[-1].id in err and "do not repeat" in err.lower()
    monkeypatch.setattr(store_mod, "_release_file_lock", original)
    commands = [line.strip() for line in err.splitlines() if line.startswith("  agenttalk ")]
    assert len(commands) == len(missed)
    for command in commands:
        args = shlex.split(command)[1:]
        assert args[:2] == ["--root", str(root.resolve())]
        assert cli.main(args) == 0
    assert {m.recipient for m in store.valid_messages() if m.kind == "release"} == {"beta", "gamma", "delta"}


@pytest.mark.parametrize("command", ["end", "rescind"])
@pytest.mark.parametrize("fail_last", [False, True])
def test_other_fanout_reports_saved_and_missing(tmp_path, monkeypatch, capsys, command, fail_last):
    store = Store(tmp_path)
    store.init(["lead", "beta", "gamma", "delta"])
    if command == "rescind":
        for recipient in ("beta", "gamma", "delta"):
            store.send(sender="lead", recipient=recipient, kind="question", body="ask", meta={"request_id": "q-1"})
    original = store_mod._release_file_lock
    threshold = 3 if fail_last else 1
    injected = []

    def fail_after_copy(fd):
        guard = store.dir / ".message-publication.generation"
        same = guard.exists() and os.path.samestat(os.fstat(fd), guard.stat())
        copies = [json.loads(p.read_text(encoding="utf-8")) for p in store.messages_dir.glob("*.json")]
        original(fd)
        if same and len([m for m in copies if m.get("kind") == command]) == threshold and not injected:
            injected.append(True)
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_copy)
    argv = ["end", "--from", "lead"] if command == "end" else ["rescind", "--from", "lead", "--to-request", "q-1"]
    assert cli.main(["--root", str(tmp_path), *argv]) != 0
    out, err = capsys.readouterr()
    saved = [m for m in store.valid_messages() if m.kind == command]
    delivered = {m.recipient for m in saved}
    missed = {"beta", "gamma", "delta"} - delivered
    assert injected and len(saved) == threshold
    combined = out + err
    assert saved[-1].id in combined
    assert f"could not release the generation guard for message publication at {store.dir}" in combined
    delivered_line = re.search(r"delivered=\[(.*)\]", combined)
    missed_line = re.search(r"missed=\[(.*)\]", combined)
    assert delivered_line and set(filter(None, delivered_line.group(1).split(", "))) == delivered
    assert missed_line and set(filter(None, missed_line.group(1).split(", "))) == missed
    assert "do not repeat it" in combined
    if command == "end":
        assert "transcript has not been saved" in combined
        advice = "agenttalk transcript" if fail_last else "run end again to send the missing copies and save it"
        assert advice in combined
    else:
        assert ("run the same rescind again" in combined) == bool(missed)
    monkeypatch.setattr(store_mod, "_release_file_lock", original)
    printed = re.search(r"`(agenttalk recv [^`]*)`", combined)
    assert printed
    monkeypatch.chdir(tmp_path)
    assert cli.main(shlex.split(printed.group(1))[1:]) == 0
    assert saved[-1].id in capsys.readouterr().out


@pytest.mark.parametrize("fail_last", [False, True])
def test_queued_fanout_saved_copy_reports_missing(tmp_path, monkeypatch, capsys, fail_last):
    store = Store(tmp_path)
    store.init(["lead", "beta", "gamma", "delta"])
    store.set_operator_facing("lead")
    store.set_group("pod", ["beta", "gamma", "delta"])
    queued = store.write_intent("broadcast", {"audience": {"kind": "group", "value": "pod"}, "body": "queued"})
    original = store_mod._release_file_lock
    injected = []

    def fail_after_copy(fd):
        guard = store.dir / ".message-publication.generation"
        same = guard.exists() and os.path.samestat(os.fstat(fd), guard.stat())
        copies = [json.loads(p.read_text(encoding="utf-8")) for p in store.messages_dir.glob("*.json")]
        original(fd)
        if same and len([m for m in copies if m.get("body") == "queued"]) == (3 if fail_last else 1) and not injected:
            injected.append(True)
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_copy)
    assert intents.drain_intents(store, pid=123, max_per_tick=1)["failed"] == 1
    result = store.read_intent(queued["intent_id"])
    copies = [m for m in store.valid_messages() if m.body == "queued"]
    assert injected and len(copies) == (3 if fail_last else 1)
    assert copies[-1].id in result["error"]
    assert "could not release the generation guard for message publication at " in result["error"]
    assert result["deliveries"][len(copies) - 1]["state"] == "delivered"
    assert result["deliveries"][len(copies) - 1]["message_id"] == copies[-1].id
    printed = re.search(r"`(agenttalk recv [^`]*)`", result["error"])
    assert printed
    monkeypatch.setattr(store_mod, "_release_file_lock", original)
    monkeypatch.chdir(tmp_path)
    assert cli.main(shlex.split(printed.group(1))[1:]) == 0
    assert copies[-1].id in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["cli", "api"])
def test_saved_operator_answer_is_not_reported_unsent(tmp_path, monkeypatch, capsys, mode):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    store.set_operator_facing("lead")
    store.send(
        sender="beta",
        recipient="lead",
        kind="question",
        body="question",
        meta={"needs_operator": "true", "request_id": "esc-1"},
    )
    original = store_mod._release_file_lock
    injected = []

    def fail_after_save(fd):
        target = store.dir / ".message-publication.generation"
        same = target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        saved = [m for m in store.valid_messages() if m.body == "operator answer"]
        original(fd)
        if same and saved and not injected:
            injected.append(saved[0].id)
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_save)
    if mode == "api":
        result = store.send_operator_answer_atomic(actor="lead", request_id="esc-1", body="operator answer")
        assert not result.ok and result.failed
        assert set(vars(result)) == {"ok", "message", "denial_code", "detail", "failed"}
        text = result.detail
    else:
        assert (
            cli.main(
                [
                    "--root",
                    str(tmp_path),
                    "relay",
                    "operator-answer",
                    "--from",
                    "lead",
                    "--to-request",
                    "esc-1",
                    "-m",
                    "operator answer",
                    "--quiet",
                ]
            )
            != 0
        )
        out, err = capsys.readouterr()
        text = out + err
    assert injected and injected[0] in text
    assert "do not repeat" in text.lower()
    assert "no answer was sent" not in text.lower()


def test_release_failure_does_not_hide_prior_write_error(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    release = store_mod._release_file_lock
    fsync = store_mod._fsync_directory

    def fail_sync(directory):
        if directory == store.messages_dir and list(store.messages_dir.glob("*.json")):
            raise OSError(errno.EIO, "earlier sync failure")
        return fsync(directory)

    def fail_release(fd):
        target = store.dir / ".message-publication.generation"
        same = target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        release(fd)
        if same and list(store.messages_dir.glob("*.json")):
            raise OSError(errno.EIO, "later release failure")

    monkeypatch.setattr(store_mod, "_fsync_directory", fail_sync)
    monkeypatch.setattr(store_mod, "_release_file_lock", fail_release)
    assert cli.main(["--root", str(tmp_path), "send", "--from", "lead", "--to", "beta", "-m", "body"]) != 0
    out, err = capsys.readouterr()
    assert "earlier sync failure" in (out + err)


def test_web_operator_failure_keeps_json_fields_and_names_saved_answer(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["lead", "dev"])
    store.set_role("lead", "lead")
    store.send(
        sender="lead",
        recipient="operator",
        kind="question",
        body="question",
        meta={"needs_operator": "true", "request_id": "esc-1"},
    )
    monkeypatch.setattr(store, "lead_chat_identities", lambda: ("operator", "lead"))
    monkeypatch.setattr(store, "lead_chat_request_id", lambda **_: "lead-chat")
    monkeypatch.setattr(store, "lead_chat_liveness", lambda **_: {"available": True})
    original = store_mod._release_file_lock
    injected = []

    def fail_after_save(fd):
        target = store.dir / ".message-publication.generation"
        same = target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        saved = [m for m in store.valid_messages() if m.body == "web answer"]
        original(fd)
        if same and saved and not injected:
            injected.append(saved[0].id)
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_save)
    message, meta, error = web._send_authenticated_lead_chat_answer(store, request_id="esc-1", body="web answer")
    assert message is None and meta is None
    assert set(error) == {"status", "error", "detail"}
    assert injected and injected[0] in error["detail"]
    assert "do not repeat" in error["detail"].lower()


@pytest.mark.parametrize("inner", ["guard", "exclusive"])
def test_later_lock_inherits_saved_message(tmp_path, monkeypatch, inner):
    store = Store(tmp_path)
    store.init(["lead", "beta"])
    release = store_mod._release_file_lock
    entered = []

    def fail(fd):
        release(fd)
        if entered:
            raise OSError(errno.EIO, "injected release failure")

    with store._exclusive_lock(store.dir / "outer.lock"):
        store_mod.mark_work_saved("saved-id", "beta")
        monkeypatch.setattr(store_mod, "_release_file_lock", fail)
        with pytest.raises(store_mod.LockReleaseError) as error:
            if inner == "guard":
                with store._lock_generation_guard(store.dir / "inner.lock", deadline=store_mod._lock_deadline(1),
                                                  poll=0.01, what="test"):
                    entered.append(True)
            else:
                with store._exclusive_lock(store.dir / "inner.lock"):
                    entered.append(True)
        monkeypatch.setattr(store_mod, "_release_file_lock", release)
        assert error.value.saved_message == ("saved-id", "beta")


def test_close_saved_barrier_advises_safe_retry(tmp_path, monkeypatch, capsys):
    from contextlib import contextmanager
    from agenttalk import close

    store = Store(tmp_path)
    store.init(["lead"])
    record = {"status": close.PUBLISHED, "final": {"verdict": close.VERDICT_GO, "barrier_binding": {}}}
    monkeypatch.setattr(close, "load_close", lambda *_: record)

    @contextmanager
    def transaction(*_):
        yield type("Transaction", (), {"record": record})()

    monkeypatch.setattr(close, "close_transaction", transaction)

    def failed_barrier(*_, **__):
        exc = store_mod.LockReleaseError("do not repeat it")
        exc.saved_message = ("saved-id", "lead")
        exc.base_message = "lock release failed"
        raise exc

    monkeypatch.setattr(cli, "_ensure_close_release_barrier", failed_barrier)
    assert cli.main(["--root", str(tmp_path), "close", "publish", "--id", "rel", "--from", "lead",
                     "--verdict", "go", "--bump-barrier"]) == 2
    err = capsys.readouterr().err.lower()
    assert "saved-id" in err and "was saved" in err and "safe" in err and "same publish command" in err
    assert "do not repeat" not in err
