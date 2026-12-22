"""Plain checks must not call a request current when history is damaged."""

import json

import pytest

from agenttalk.cli import main
from agenttalk.store import Store


@pytest.mark.parametrize("damage_target", ["withdrawal", "unrelated"])
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_plain_check_refuses_damaged_history_and_recovers(tmp_path, capsys, damage_target, as_json):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.send(sender="alice", recipient="bob", kind="question", body="work", meta={"request_id": "q"})
    if damage_target == "withdrawal":
        assert main(["--root", str(tmp_path), "rescind", "--from", "alice", "--to-request", "q"]) == 0
        withdrawn = next(m for m in store.valid_messages() if m.kind == "rescind")
        damaged = store.messages_dir / f"{withdrawn.id}.json"
    else:
        damaged = store.messages_dir / "unrelated.json"
    damaged.write_bytes(b"\xff\xfe")
    capsys.readouterr()

    args = ["--root", str(tmp_path), "check", "--for", "bob", "--to-request", "q"]
    assert main(args + (["--json"] if as_json else [])) == 3
    output = capsys.readouterr().out
    if as_json:
        response = json.loads(output)
        assert response["state"] == "unreadable"
        assert str(damaged) in response["files"]
        output = response["advice"]
    else:
        assert damaged.name in output
    assert "agenttalk doctor" in output
    assert "agenttalk prune --invalid" in output
    assert output.index("agenttalk barrier bump") < output.index("then agenttalk prune --invalid")

    assert (
        main(["--root", str(tmp_path), "send", "--from", "alice", "--to", "bob", "--kind", "note", "-m", "still works"])
        == 0
    )
    assert main(args) == 3
    assert main(["--root", str(tmp_path), "prune", "--invalid"]) == 0
    assert not damaged.exists()
    assert (store.quarantine_dir / damaged.name).exists()
    assert main(args) == 0


@pytest.mark.parametrize("contents", [b"{", b"{}", b"null"], ids=["truncated", "object", "null"])
def test_plain_check_refuses_invalid_file_shapes_even_for_unknown_request(tmp_path, capsys, contents):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    damaged = store.messages_dir / "bad.json"
    damaged.write_bytes(contents)

    assert main(["--root", str(tmp_path), "check", "--for", "bob", "--to-request", "unknown", "--json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "unreadable"
    assert result["files"] == [str(damaged)]
