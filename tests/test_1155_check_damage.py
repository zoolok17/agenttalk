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


# --- #1271: the steps after a damaged file, in the safe order ---------------------------------------------------------

STEPS = [
    "may have been moved or copied",
    "stop here and keep the messages",
    "repair",
    "nothing else is needed",
    "first set a new reset marker",
    "agenttalk barrier bump",
    "then agenttalk prune --invalid",
    "ask again for work that is still wanted",
]


def assert_steps(text):
    """The moved project first, then the repair, and only then a new marker before the damaged files are set aside."""
    found = [text.find(step) for step in STEPS]
    assert -1 not in found and found == sorted(found), (found, text)


def checked(tmp_path, capsys, as_json):
    capsys.readouterr()
    code = main(
        ["--root", str(tmp_path), "check", "--epoch", "--for", "bob", "--to-request", "q"]
        + (["--json"] if as_json else [])
    )
    output = capsys.readouterr().out
    return code, (json.loads(output) if as_json else output)


def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.set_role("alice", "lead")
    store.send(sender="alice", recipient="bob", kind="question", body="work", meta={"request_id": "q"})
    return store


def bump(tmp_path, capsys):
    capsys.readouterr()
    assert main(["--root", str(tmp_path), "barrier", "bump", "--from", "alice", "--json"]) == 0
    return json.loads(capsys.readouterr().out)["epoch"]


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_check_gives_the_steps_in_the_safe_order(tmp_path, capsys, as_json):
    store = team(tmp_path)
    (store.messages_dir / "20261224-000000-000000-Bad0.json").write_bytes(b"\xff\xfe")

    code, result = checked(tmp_path, capsys, as_json)

    assert code == 3
    if as_json:
        assert result["state"] == "unreadable" and result["latest_good_barrier"] is None
        result = result["advice"]
    assert_steps(result)
    assert "newest good reset marker" not in result


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_check_names_the_newest_good_marker_it_already_found(tmp_path, capsys, as_json):
    store = team(tmp_path)
    damaged = store.messages_dir / f"{bump(tmp_path, capsys)}.json"
    good = bump(tmp_path, capsys)
    damaged.write_bytes(damaged.read_bytes()[:20])

    code, result = checked(tmp_path, capsys, as_json)

    assert code == 3
    if as_json:
        assert result["latest_good_barrier"] == good
        result = result["advice"]
    assert_steps(result)
    assert f"The newest good reset marker is {good}" in result
    assert result.index("first set a new reset marker") < result.index(good)
