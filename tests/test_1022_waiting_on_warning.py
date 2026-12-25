"""Warnings for waiting references leave relay obligations and publication intact."""

from pathlib import Path
import hashlib
import json
import os
import random
import subprocess
import sys

import pytest

from agenttalk import cli
from agenttalk import lead_relay as relay
from agenttalk.store import Message, Store


@pytest.fixture
def bus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Store:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    s = Store(tmp_path / "bus")
    s.init(["lead", "reviewer", "builder"])
    s.set_role("lead", "lead")
    for seat in ("lead", "reviewer", "builder"):
        s.write_health(seat, {"state": "running", "agenttalk_version": "0.88.0"})
    return s


def test_unknown_reference_is_warned_and_remains_unresolved(bus, capsys):
    msg = bus.send(sender="builder", recipient="lead", body="waiting", meta={"waiting_on": "missing"})
    assert msg.meta["waiting_on"] == "missing"
    assert "waiting_on value missing was not found in live history" in capsys.readouterr().err
    assert relay.derive(bus.valid_messages(), "lead")[0].state == relay.UNRESOLVED


def test_warning_is_escaped_and_capped(bus, capsys):
    values = ["bad\x1b[31m"] + [f"missing{i}" for i in range(relay.NOTICE_LIMIT + 2)]
    bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": ",".join(values)})
    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert err.count("was not found in live history") == relay.NOTICE_LIMIT
    assert "3 more waiting_on values omitted" in err


def test_failed_lookup_keeps_send_and_reports_uncertainty(bus, monkeypatch, capsys):
    original = relay.live_opener_ids

    def fail(_messages):
        raise RuntimeError("private details")

    monkeypatch.setattr(relay, "live_opener_ids", fail)
    msg = bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": "R"})
    assert msg in bus.valid_messages()
    assert capsys.readouterr().err == "agenttalk: warning: could not check waiting_on against live history.\n"
    monkeypatch.setattr(relay, "live_opener_ids", original)


def test_history_read_failure_after_publication_is_reported(bus, monkeypatch, capsys):
    original = bus.valid_messages
    calls = []

    def fail_second_read():
        calls.append(None)
        if len(calls) == 2:
            raise OSError("private details")
        return original()

    monkeypatch.setattr(bus, "valid_messages", fail_second_read)
    msg = bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": "R"})
    assert msg in original()
    assert capsys.readouterr().err == "agenttalk: warning: could not check waiting_on against live history.\n"


def test_unavailable_stderr_does_not_undo_send(bus, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stderr", None)
    msg = bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": "R"})
    assert msg in bus.valid_messages()
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "destination",
    [
        "closed_pipe",
        "readable",
        pytest.param("dev_full", marks=pytest.mark.skipif(sys.platform != "linux", reason="Linux /dev/full only")),
    ],
)
def test_warning_write_failure_keeps_child_send_success(bus, tmp_path, destination):
    env = {
        "PATH": os.defpath,
        "PYTHONPATH": str(Path(cli.__file__).resolve().parent.parent),
        "LOCALAPPDATA": str(tmp_path / "local"),
        "HOME": str(tmp_path),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "ATK_FAKE_SECRET": "made-up-test-secret",
    }
    if os.name == "nt":
        env.update({"SystemRoot": "C:\\Windows", "SystemDrive": "C:", "ComSpec": "C:\\Windows\\System32\\cmd.exe"})
    if destination == "closed_pipe":
        reader, writer = os.pipe()
        os.close(reader)
        target = os.fdopen(writer, "wb", buffering=0)
    elif destination == "dev_full":
        target = open("/dev/full", "wb", buffering=0)
    else:
        target = (tmp_path / "stderr.txt").open("w+b")
    with target:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "agenttalk",
                "--root",
                str(bus.root),
                "send",
                "--from",
                "builder",
                "--to",
                "lead",
                "-m",
                "child send",
                "--meta",
                "waiting_on=missing",
            ],
            stdout=subprocess.PIPE,
            stderr=target,
            env=env,
            check=False,
            timeout=60,
        )
        if destination == "readable":
            target.seek(0)
            assert target.read().decode() == (
                "agenttalk: warning: waiting_on value missing was not found in live history "
                "(not opened yet, archived, or not a request id); waiting_on asks the recipient for a "
                "later decision on the recipient's own request." + os.linesep
            )
    assert any(message.body == "child send" for message in bus.valid_messages())
    assert result.returncode == 0
    assert b"made-up-test-secret" not in result.stdout


def test_only_nonempty_waiting_references_add_one_history_read(bus, monkeypatch):
    original = bus.valid_messages
    calls = []

    def count():
        calls.append(None)
        return original()

    monkeypatch.setattr(bus, "valid_messages", count)
    bus.send(sender="builder", recipient="lead", body="ordinary")
    ordinary = len(calls)
    calls.clear()
    bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": "A,B"})
    assert len(calls) == ordinary + 1


def test_no_waiting_reference_skips_opener_lookup(bus, monkeypatch):
    original = relay.live_opener_ids
    calls = []

    def count(messages):
        calls.append(None)
        return original(messages)

    monkeypatch.setattr(relay, "live_opener_ids", count)
    for meta in ({}, {"waiting_on": ""}, {"waiting_on": " , "}):
        bus.send(sender="builder", recipient="lead", body="ordinary", meta=meta)
    assert calls == []
    bus.send(sender="builder", recipient="lead", body="waiting", meta={"waiting_on": "R"})
    assert len(calls) == 1


@pytest.mark.parametrize("kind", ["task", "question", "proposal", "review-request"])
def test_warning_matches_derive_for_openers_from_other_seats(bus, capsys, kind):
    bus.send(sender="reviewer", recipient="lead", kind=kind, body="open", meta={"request_id": "R"})
    bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": "R,unknown"})
    err = capsys.readouterr().err
    unresolved = {ob.request_id for ob in relay.derive(bus.valid_messages(), "lead") if ob.state == relay.UNRESOLVED}
    assert unresolved == {"unknown"}
    assert "waiting_on value unknown " in err and "waiting_on value R " not in err


def test_open_and_completed_requests_are_found(bus, capsys):
    bus.send(sender="lead", recipient="reviewer", kind="review-request", body="review", meta={"request_id": "R"})
    declaration = bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": "R"})
    assert capsys.readouterr().err == ""
    bus.send(
        sender="reviewer",
        recipient="lead",
        kind="review-result",
        body="GO",
        meta={"request_id": "R", "status": "approved"},
    )
    (ob,) = relay.derive(bus.valid_messages(), "lead")
    assert (ob.state, ob.declaration_id) == (relay.OWED, declaration.id)
    bus.send(sender="builder", recipient="lead", body="wait again", meta={"waiting_on": "R"})
    assert capsys.readouterr().err == ""
    (ob,) = relay.derive(bus.valid_messages(), "lead")
    assert ob.state == relay.OWED
    relay.publish_handoff(bus, "lead", "builder", result_id=ob.result_id, body="decision")
    assert relay.derive(bus.valid_messages(), "lead")[0].state == relay.CLOSED_FORWARDED


def test_comma_list_reports_each_missing_once(bus, capsys):
    bus.send(sender="lead", recipient="reviewer", kind="question", body="q", meta={"request_id": "R"})
    bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": " R, missing, missing, other "})
    err = capsys.readouterr().err
    assert err.count("waiting_on value missing ") == 1
    assert err.count("waiting_on value other ") == 1
    assert "waiting_on value R " not in err


@pytest.mark.parametrize("kind", ["message", "review-result"])
def test_non_opener_id_is_unresolved_and_warned(bus, capsys, kind):
    meta = {"request_id": "X"}
    if kind == "review-result":
        meta["status"] = "approved"
    bus.send(sender="reviewer", recipient="lead", kind=kind, body="x", meta=meta)
    bus.send(sender="builder", recipient="lead", body="wait", meta={"waiting_on": "X"})
    assert "waiting_on value X " in capsys.readouterr().err
    assert relay.derive(bus.valid_messages(), "lead")[0].state == relay.UNRESOLVED


@pytest.mark.parametrize("command", ["send", "propose", "task", "question"])
def test_cli_publications_warn_without_refusing(bus, capsys, command):
    args = [
        "--root",
        str(bus.root),
        "send" if command == "question" else command,
        *(["--kind", "question"] if command == "question" else []),
        "--from",
        "lead",
        "--to",
        "reviewer",
        "-m",
        "work",
        "--meta",
        "waiting_on=missing",
    ]
    assert cli.main(args) == 0
    assert "waiting_on value missing " in capsys.readouterr().err


def test_quiet_cli_still_warns(bus, capsys):
    assert (
        cli.main(
            [
                "--root",
                str(bus.root),
                "send",
                "--from",
                "builder",
                "--to",
                "lead",
                "-m",
                "x",
                "--quiet",
                "--meta",
                "waiting_on=missing",
            ]
        )
        == 0
    )
    out = capsys.readouterr()
    assert out.out == "" and "waiting_on value missing " in out.err


def test_quiet_cli_reports_lookup_failure(bus, capsys, monkeypatch):
    def fail(_messages):
        raise OSError("private")

    monkeypatch.setattr(relay, "live_opener_ids", fail)
    assert (
        cli.main(
            [
                "--root",
                str(bus.root),
                "send",
                "--from",
                "builder",
                "--to",
                "lead",
                "-m",
                "x",
                "--quiet",
                "--meta",
                "waiting_on=missing",
            ]
        )
        == 0
    )
    out = capsys.readouterr()
    assert out.out == "" and out.err == "agenttalk: warning: could not check waiting_on against live history.\n"


def test_refused_write_does_not_check_history(bus, monkeypatch, capsys):
    def fail(_messages):
        raise AssertionError("warning check must not run")

    monkeypatch.setattr(relay, "live_opener_ids", fail)
    with pytest.raises(ValueError):
        bus.send(sender="builder", recipient="nobody", body="x", meta={"waiting_on": "missing"})
    assert capsys.readouterr().err == ""


def test_reply_warns(bus, capsys):
    bus.send(sender="lead", recipient="builder", kind="question", body="q", meta={"request_id": "R"})
    assert (
        cli.main(
            [
                "--root",
                str(bus.root),
                "reply",
                "--from",
                "builder",
                "--to-request",
                "R",
                "-m",
                "answer",
                "--meta",
                "waiting_on=missing",
            ]
        )
        == 0
    )
    assert "waiting_on value missing " in capsys.readouterr().err


def test_broadcast_warns_per_copy(bus, capsys):
    assert (
        cli.main(
            [
                "--root",
                str(bus.root),
                "broadcast",
                "--from",
                "lead",
                "--all",
                "--kind",
                "question",
                "-m",
                "q",
                "--json",
                "--meta",
                "waiting_on=missing",
            ]
        )
        == 0
    )
    out = capsys.readouterr()
    assert out.out.startswith("(broadcast ")
    assert out.err.count("waiting_on value missing ") == 2


def test_broadcast_adds_one_read_per_copy(bus, monkeypatch, capsys):
    original = Store.valid_messages
    calls = []

    def count(store):
        calls.append(None)
        return original(store)

    monkeypatch.setattr(Store, "valid_messages", count)
    args = ["--root", str(bus.root), "broadcast", "--from", "lead", "--all", "--kind", "question", "-m", "q"]
    assert cli.main(args) == 0
    ordinary = len(calls)
    calls.clear()
    capsys.readouterr()
    assert cli.main([*args, "--meta", "waiting_on=missing"]) == 0
    assert len(calls) == ordinary + 2


def test_broadcast_resume_json_and_warning(bus, capsys):
    bus.send(
        sender="lead",
        recipient="reviewer",
        kind="question",
        body="q",
        meta={
            "request_id": "b-test",
            "broadcast_id": "b-test",
            "audience": "all",
            "audience_resolved": "reviewer,builder",
            "waiting_on": "missing",
        },
    )
    capsys.readouterr()
    assert cli.main(["--root", str(bus.root), "broadcast", "--from", "lead", "--resume", "b-test", "--json"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {"batch_id": "b-test", "delivered": ["builder", "reviewer"], "missed": []}
    assert out.err.count("waiting_on value missing ") == 1


def test_operation_retry_does_not_repeat_warning(bus, capsys):
    meta = {"waiting_on": "missing"}
    intent = Store._operation_intent_identity(operation="terminal", kind="message", recipient="lead", meta=meta)
    digest = Store._operation_digest_for_intent(intent, "work")
    args = {
        "sender": "builder",
        "recipient": "lead",
        "body": "work",
        "kind": "message",
        "meta": meta,
        "operation_nonce": "a" * 32,
        "operation_digest": digest,
    }
    first, created = bus.send_operation(**args)
    assert created and "waiting_on value missing " in capsys.readouterr().err
    second, created = bus.send_operation(**args)
    assert not created and second.id == first.id and capsys.readouterr().err == ""


def test_validation_only_does_not_warn(bus, capsys):
    bus.send(sender="builder", recipient="lead", body="test", meta={"waiting_on": "missing"}, _validate_only=True)
    assert capsys.readouterr().err == ""


def test_seeded_histories_keep_baseline_derivation():
    # The first digest was generated from f5e109a7 and independently compared with this helper on 9,000 derivations.
    # #1122 gave each asker under a request id its own row, which changed 4 of them (maintainers' decision,
    # 2026-12-21). In each, several seats asked under one id: before, no result was reported for the later asker's
    # question; now one is owed to the seat that waits for it. "Lead" is the seat the results are derived for.
    # - history 214, lead "lead", id C: lead asked b, and b's new proposal 000010 counts as its answer.
    # - history 1778, lead "lead", id A: lead asked itself, and its own message 000008 counts as the answer.
    # - history 2024, lead "b", id C: b asked a, and a's review result 000013 is the answer to b's own question.
    # - history 2938, lead "a", id A: a asked lead, and lead's question back, 000010, counts as the answer.
    # #1234 (2026-12-25) changed 2 more, both right (maintainers' decision):
    # - history 755, seat "b", id A: b asked a its own question (000009), and a had never asked b; a's review
    #   request 000014 counts as its answer, so b now owes "lead" that result.
    # - history 1125, seat "b", id B: b asked lead its own question (000012), and lead had never asked b; lead's
    #   task response 000015 is the answer, so b now owes that result.
    # That any non-control message from the asked seat counts as an answer is the older rule, filed as #1165.
    rng = random.Random(1022)  # noqa: S311 - reproducible test histories
    digest = hashlib.sha256()
    for _ in range(3000):
        messages = []
        for i in range(rng.randrange(2, 18)):
            kind = rng.choice(
                ["task", "question", "proposal", "review-request", "message", "review-result", "task-response"]
            )
            meta = {"request_id": rng.choice(["A", "B", "C"])}
            if rng.randrange(4) == 0:
                meta["waiting_on"] = rng.choice(["A", "B", "C", "D"])
            if kind == "review-result":
                meta["status"] = "approved"
            if kind == "task-response":
                meta["status"] = "done"
            messages.append(
                Message(
                    id=f"{i:06}",
                    ts="2026-01-01T00:00:00Z",
                    sender=rng.choice(["lead", "a", "b"]),
                    recipient=rng.choice(["lead", "a", "b"]),
                    kind=kind,
                    meta=meta,
                    body="x",
                )
            )
        for lead in ["lead", "a", "b"]:
            result = [vars(ob) for ob in relay.derive(messages, lead)]
            digest.update(json.dumps(result, sort_keys=True, separators=(",", ":")).encode())
    assert digest.hexdigest() == "615589be314d6c3fa4c008e80531dc03414c598ad2e618d8e53d05f07cf4cd63"
