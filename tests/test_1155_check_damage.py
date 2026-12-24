"""Plain checks must not call a request current when history is damaged."""

import json
import os
import re

import pytest

from agenttalk import signing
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
    assert output.index("agenttalk barrier bump") < output.index("run agenttalk prune --invalid")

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
    "close that program and look again with agenttalk doctor.",
    "repair",
    "When agenttalk doctor lists no invalid message file, nothing else is needed.",
    "first set a new reset marker",
    "agenttalk barrier bump",
    "If that fails, stop here.",
    "If it worked, run agenttalk prune --invalid",
    "ask again for work that is still wanted",
]
NO_SKIP = ["newest good reset marker", "needs no new marker"]  # #1271 round 2: never a way around the new marker
# the maintainers' wording wishes: not "done" after half a repair, the clean-up not read as following the failure,
# and "look again" says with what
OLD_WORDING = ["Then nothing else is needed", "stop here; then", "look again. "]


def assert_steps(text):
    """The moved project first, then a file held open and the repair, and only then, always, a new marker before the
    damaged files are set aside. Each step on its own line, and nothing that lets a reader skip the new marker."""
    found = [text.find(step) for step in STEPS]
    assert -1 not in found and found == sorted(found), (found, text)
    assert [line[:3] for line in text.splitlines() if line[:1].isdigit()] == ["1. ", "2. ", "3. "], text
    assert not any(words in text for words in NO_SKIP + OLD_WORDING), text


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


@pytest.mark.parametrize("newer_good_marker", [False, True], ids=["no-other-marker", "a-newer-good-marker"])
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_check_gives_the_steps_in_the_safe_order(tmp_path, capsys, as_json, newer_good_marker):
    store = team(tmp_path)
    if newer_good_marker:
        damaged = store.messages_dir / f"{bump(tmp_path, capsys)}.json"
        bump(tmp_path, capsys)
        damaged.write_bytes(damaged.read_bytes()[:20])
    else:
        (store.messages_dir / "20261224-000000-000000-Bad0.json").write_bytes(b"\xff\xfe")

    code, result = checked(tmp_path, capsys, as_json)

    assert code == 3
    if as_json:
        assert set(result) == {"request_id", "state", "rescind", "files", "advice"}  # no latest_good_barrier
        assert result["state"] == "unreadable"
        result = result["advice"]
    assert_steps(result)


# --- #1271 round 2: follow the printed steps; the old order stays stopped ------------------------------------------


def epoch_check(tmp_path, capsys, rid="old"):
    capsys.readouterr()
    code = main(["--root", str(tmp_path), "check", "--epoch", "--for", "bob", "--to-request", rid])
    capsys.readouterr()
    return code


def follow_step_3(tmp_path, capsys, text):
    """Run the commands of step 3 as printed, in their order, and check the old order after each one."""
    [line] = [line for line in text.splitlines() if line.startswith("3. ")]
    commands = re.findall(r"agenttalk (barrier bump --from <agent>|prune --invalid)(?! --dry-run)", line)
    assert commands == ["barrier bump --from <agent>", "prune --invalid"], line
    for command in commands:
        capsys.readouterr()
        assert main(["--root", str(tmp_path), *command.replace("<agent>", "alice").split()]) == 0
        assert epoch_check(tmp_path, capsys) == 3


def an_old_order_behind_a_marker(tmp_path, capsys, monkeypatch):
    """alice's order "old" was sent after marker b0 and before marker b1, so b1 stopped it. Messages are signed."""
    monkeypatch.setenv("AGENTTALK_HMAC_KEY_FILE", str(tmp_path.parent / f"{tmp_path.name}.key"))
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.set_role("alice", "lead")
    signing.init_key(store.project_id())
    b0 = bump(tmp_path, capsys)
    store.send(sender="alice", recipient="bob", kind="question", body="old work", meta={"request_id": "old"})
    b1 = bump(tmp_path, capsys)
    assert epoch_check(tmp_path, capsys) == 3
    return store, store.messages_dir / f"{b0}.json", store.messages_dir / f"{b1}.json"


def test_an_older_marker_restored_with_a_newer_file_date_does_not_bring_the_old_order_back(
    tmp_path, capsys, monkeypatch
):
    store, older, newer = an_old_order_behind_a_marker(tmp_path, capsys, monkeypatch)
    newer.write_bytes(newer.read_bytes()[:20])  # the marker that stopped the order is damaged
    later = newer.stat().st_mtime + 3600
    os.utime(older, (later, later))  # the older marker came back from a backup: its file date is now the newest

    code, text = checked_old(tmp_path, capsys)
    assert code == 3
    assert_steps(text)
    follow_step_3(tmp_path, capsys, text)
    assert not newer.exists() and older.exists()


def test_two_kinds_of_damage_where_the_plain_check_lists_one_do_not_bring_the_old_order_back(
    tmp_path, capsys, monkeypatch
):
    store, _older, newer = an_old_order_behind_a_marker(tmp_path, capsys, monkeypatch)
    unreadable = store.messages_dir / "20261224-000000-000000-Bad0.json"
    unreadable.write_bytes(b"\xff\xfe")
    data = json.loads(newer.read_bytes())
    data["body"] = "damaged"  # still a marker, but its signature no longer matches
    newer.write_text(json.dumps(data), encoding="utf-8")

    capsys.readouterr()
    assert main(["--root", str(tmp_path), "check", "--for", "bob", "--to-request", "old", "--json"]) == 3
    plain = json.loads(capsys.readouterr().out)
    assert plain["files"] == [str(unreadable)]  # the plain check lists only the unreadable file
    capsys.readouterr()
    assert main(["--root", str(tmp_path), "check", "--epoch", "--for", "bob", "--to-request", "old", "--json"]) == 3
    epoch = json.loads(capsys.readouterr().out)
    assert sorted(epoch["files"]) == sorted([str(unreadable), str(newer)])  # --epoch lists the damaged marker too

    assert_steps(plain["advice"])
    follow_step_3(tmp_path, capsys, plain["advice"])
    assert not newer.exists() and not unreadable.exists()


def checked_old(tmp_path, capsys):
    capsys.readouterr()
    code = main(["--root", str(tmp_path), "check", "--epoch", "--for", "bob", "--to-request", "old"])
    return code, capsys.readouterr().out
