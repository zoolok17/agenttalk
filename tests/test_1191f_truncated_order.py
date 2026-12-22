"""A truncated publication-order file is named in diagnostics."""

import json

import pytest

from agenttalk import cli, doctor
from agenttalk.store import Store


@pytest.fixture
def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", kind="question", body="first")
    return store, message


@pytest.mark.parametrize("which", ["anchor", "sidecar"])
@pytest.mark.parametrize("action", ["doctor", "doctor-json", "send", "reply"])
def test_truncated_file_is_named(team, capsys, which, action):
    store, message = team
    path = store._message_publication_order_anchor_path if which == "anchor" else store._message_publication_order_path
    path.write_text('{"schema_version":', encoding="utf-8")
    args = {
        "doctor": ["doctor"],
        "doctor-json": ["doctor", "--json"],
        "send": ["send", "--from", "alpha", "--to", "beta", "-m", "another"],
        "reply": ["reply", "--from", "beta", "--to-id", message.id, "-m", "answer"],
    }[action]
    assert cli.main(["--root", str(store.root), *args]) == 2
    captured = capsys.readouterr()
    if action == "doctor-json":
        rows = json.loads(captured.out)["checks"]
        output = next(row["details"] for row in rows if row["name"] == "publication order")
    else:
        output = captured.out + captured.err
    assert str(path) in output and f"{which} is unreadable" in output
    assert path.read_text(encoding="utf-8") == '{"schema_version":'


@pytest.mark.parametrize("which", ["anchor", "sidecar"])
def test_truncated_file_repaired_at_retry_is_accepted(team, monkeypatch, which):
    store, _ = team
    path = store._message_publication_order_anchor_path if which == "anchor" else store._message_publication_order_path
    original = path.read_bytes()
    path.write_text("{", encoding="utf-8")
    read = store._read_message_publication_order
    calls = []

    def read_then_repair():
        calls.append(1)
        try:
            return read()
        except ValueError as error:
            assert isinstance(error.__cause__, json.JSONDecodeError)
            path.write_bytes(original)
            raise

    monkeypatch.setattr(store, "_read_message_publication_order", read_then_repair)
    assert doctor._check_publication_order(store).status == "ok"
    assert len(calls) == 2 and path.read_bytes() == original
