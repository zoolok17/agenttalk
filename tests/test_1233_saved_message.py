"""#1233: a failed guard release must identify a message that already landed."""

import errno
import json
import os

import pytest

from agenttalk import cli, store as store_mod, web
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
def test_partial_group_send_names_only_saved_copy(tmp_path, monkeypatch, capsys, json_output):
    store = Store(tmp_path)
    store.init(["lead", "beta", "gamma"])
    original = store_mod._release_file_lock

    def fail_after_first_copy(fd):
        target = store.dir / ".message-publication.generation"
        same = target.exists() and os.path.samestat(os.fstat(fd), target.stat())
        published = [json.loads(p.read_text(encoding="utf-8")) for p in store.messages_dir.glob("*.json")]
        original(fd)
        if same and any(m.get("body") == "group payload" for m in published):
            raise OSError(errno.EIO, "injected release failure")

    monkeypatch.setattr(store_mod, "_release_file_lock", fail_after_first_copy)
    command = ["--root", str(tmp_path), "broadcast", "--from", "lead", "--all", "-m", "group payload"]
    assert cli.main(command + (["--json"] if json_output else [])) != 0
    out, err = capsys.readouterr()
    saved = [m for m in store.valid_messages() if m.body == "group payload"]
    assert len(saved) == 1
    assert saved[0].id in (out + err) and saved[0].recipient in (out + err)
    assert "some" in (out + err).lower() and "missing" in (out + err).lower()
    if json_output:
        result = json.loads(out)
        assert set(result) == {"batch_id", "delivered", "missed"}
        assert result["delivered"] == [saved[0].recipient]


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
