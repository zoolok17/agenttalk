"""Invalid UTF-8 in one message is reported and quarantined like invalid JSON."""

import json

import pytest

from agenttalk import cli, doctor, web
from agenttalk.store import Store


@pytest.fixture
def damaged(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    question = store.send(sender="alpha", recipient="beta", kind="question", body="hello", meta={"request_id": "q"})
    bad = store.messages_dir / "damaged.json"
    bad.write_bytes(b"\xff\xfe\x80")
    return store, question, bad


def test_scan_names_invalid_encoding_and_keeps_healthy_message(damaged):
    store, question, bad = damaged
    rows, failures = store._scan_messages_with_paths()
    assert [message.id for message, _ in rows] == [question.id]
    assert failures == [(bad, bad.stem, "invalid JSON: invalid UTF-8 encoding")]
    assert store.validated_messages_with_problems()[1][0]["reason"] == "message_json_invalid"


@pytest.mark.parametrize(
    "arguments",
    [
        ["check", "--for", "beta", "--to-request", "q", "--epoch"],
        ["send", "--from", "alpha", "--to", "beta", "--kind", "note", "-m", "new"],
        ["barrier", "bump", "--from", "alpha"],
    ],
    ids=["check-epoch", "send", "barrier-bump"],
)
def test_commands_handle_encoding_damage_like_invalid_json(damaged, arguments, capsys):
    store, _, bad = damaged
    result = cli.main(["--root", str(store.root), *arguments])
    output = capsys.readouterr()
    if arguments[0] == "check":
        # The pending #1140 epoch gate changes both kinds of damage to a refusal.
        bad.write_bytes(b"{")
        assert result == cli.main(["--root", str(store.root), *arguments])
        if result == 3:
            assert bad.name in output.out
    else:
        assert result == 0
    assert "invalid start byte" not in output.err


def test_prune_names_and_quarantines_only_the_damaged_file(damaged, capsys):
    store, question, bad = damaged
    assert cli.main(["--root", str(store.root), "prune", "--invalid", "--dry-run"]) == 0
    assert bad.stem in capsys.readouterr().out and bad.exists()
    assert cli.main(["--root", str(store.root), "prune", "--invalid"]) == 0
    assert bad.stem in capsys.readouterr().out
    assert not bad.exists() and (store.quarantine_dir / bad.name).read_bytes() == b"\xff\xfe\x80"
    assert [message.id for message in store.valid_messages()] == [question.id]


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_doctor_names_damaged_file(damaged, monkeypatch, capsys, json_output):
    store, _, bad = damaged

    def run(root):
        return doctor.Report("test", "test", str(root), checks=[doctor._check_store_hygiene(store)])

    monkeypatch.setattr(doctor, "run", run)
    args = ["--root", str(store.root), "doctor", *(["--json"] if json_output else [])]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    if json_output:
        out = json.loads(out)["checks"][0]["details"]
    assert bad.name in out


def test_dashboard_projection_keeps_healthy_message_and_reports_damage(damaged):
    store, question, bad = damaged
    assert [message.id for message in web._all_messages(store)] == [question.id]
    problems = web.status_payload(store)["invalid_messages"]
    assert any(row["id"] == bad.stem and row["reason"].startswith("invalid JSON:") for row in problems)


def test_dashboard_does_not_hide_a_whole_scan_failure(damaged, monkeypatch):
    store, question, _ = damaged

    def fail(*args, **kwargs):
        raise ValueError("whole scan failed")

    monkeypatch.setattr(store, "_scan_messages_with_paths", fail)
    with pytest.raises(ValueError, match="whole scan failed"):
        web.messages_payload(store)
    with pytest.raises(ValueError, match="whole scan failed"):
        web._find_message(store, question.id)
