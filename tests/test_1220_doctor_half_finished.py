"""#1220, #1233 (part 1): doctor counts half-finished message files it saw at both of two looks, and changes nothing."""

import json
import os
import uuid

import pytest

from agenttalk import cli, doctor
from agenttalk.store import Store

SECRET = "invented-secret-0000"
HISTORY_FIX = "Before you send again, look at every stored message: agenttalk tail --from-start --timeout 1"


def team(tmp_path):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="example")
    return store


def stage(store, ident):
    """A file as `Store.send` leaves it when it stops before the final rename: the payload is never read."""
    path = store.messages_dir / f".{ident}.{uuid.uuid4().hex}.pending"
    path.write_text(json.dumps({"body": SECRET}), encoding="utf-8")
    return ident, path


def fresh_id(n):
    return f"20261226-1000{n:02d}-000000-Ab{n:02d}"


def files(store):
    return {p: p.read_bytes() for p in store.dir.rglob("*") if p.is_file()}


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(doctor, "_HALF_FINISHED_PAUSE", 0)


def test_a_clean_team_has_nothing_half_finished(tmp_path):
    check = doctor._check_half_finished_sends(team(tmp_path))
    assert (check.status, check.details) == ("ok", "nothing half-finished")


def test_a_file_seen_at_only_one_look_is_a_normal_send(tmp_path, monkeypatch):
    store = team(tmp_path)
    _, path = stage(store, fresh_id(1))
    monkeypatch.setattr(doctor.time, "sleep", lambda seconds: path.unlink())  # the send finished during the pause
    check = doctor._check_half_finished_sends(store)
    assert (check.status, check.details) == ("ok", "nothing half-finished")


def test_a_file_present_at_both_looks_is_counted_with_one_step(tmp_path):
    store = team(tmp_path)
    stage(store, fresh_id(1))
    check = doctor._check_half_finished_sends(store)
    assert check.status == "warn"
    assert check.details.startswith("1 message file(s) stayed half-finished during this check")
    assert fresh_id(1) in check.details
    assert check.fix == HISTORY_FIX
    assert check.data == {"half_finished_count": 1, "half_finished_ids": [fresh_id(1)]}
    assert "lost" not in (check.details + check.fix).lower()


def test_several_files_are_counted_and_the_text_is_cut(tmp_path):
    store = team(tmp_path)
    for n in range(7):
        stage(store, fresh_id(n))
    check = doctor._check_half_finished_sends(store)
    assert check.details.startswith("7 message file(s)") and "and 2 more (doctor --json lists all)" in check.details
    assert check.data["half_finished_ids"] == [fresh_id(n) for n in range(7)]


def test_invalid_names_and_links_are_not_counted(tmp_path):
    store = team(tmp_path)
    folder = store.messages_dir
    for bad in (f".{SECRET}.{uuid.uuid4().hex}.pending", f".{fresh_id(1)}.short.pending", f"{fresh_id(2)}.pending"):
        (folder / bad).write_text("{}", encoding="utf-8")
    (folder / f".{fresh_id(3)}.{uuid.uuid4().hex}.pending").mkdir()
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    try:
        os.symlink(target, folder / f".{fresh_id(4)}.{uuid.uuid4().hex}.pending")
    except OSError:
        pass  # no link right on this machine: the other names still count
    check = doctor._check_half_finished_sends(store)
    assert (check.status, check.details) == ("ok", "nothing half-finished")


def test_a_listing_failure_is_incomplete(tmp_path, monkeypatch):
    store = team(tmp_path)

    def refuse(path):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(doctor.os, "scandir", refuse)
    check = doctor._check_half_finished_sends(store)
    assert check.status == "warn"
    assert check.details == "inspection incomplete (PermissionError); no conclusion about half-finished sends"
    assert check.fix == "Check that the message folder can be read, then run doctor again."


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
def test_a_failure_at_the_second_look_is_incomplete(tmp_path, monkeypatch, error):
    store = team(tmp_path)
    stage(store, fresh_id(1))
    real, looks = os.scandir, []

    def second_fails(path):
        looks.append(path)
        if len(looks) == 2:
            raise error(2, "gone")
        return real(path)

    monkeypatch.setattr(doctor.os, "scandir", second_fails)
    check = doctor._check_half_finished_sends(store)
    assert len(looks) == 2 and check.status == "warn"
    assert check.details.startswith("inspection incomplete")


def test_a_message_folder_absent_at_the_first_look_has_nothing_half_finished(tmp_path):
    store = Store(tmp_path)  # never initialized: no message folder at all
    assert not store.messages_dir.exists()
    check = doctor._check_half_finished_sends(store)
    assert (check.status, check.details) == ("ok", "nothing half-finished")


def test_the_named_command_shows_untracked_and_tracked_stored_messages(tmp_path, capsys):
    store = team(tmp_path)  # one untracked message: alpha to beta
    store.send(sender="alpha", recipient="beta", kind="question", body="tracked?", meta={"request_id": "q1"})
    assert cli.main(["--root", str(tmp_path), "reply", "--from", "beta", "--to-request", "q1", "-m", "yes"]) == 0
    stage(store, fresh_id(1))
    check = doctor._check_half_finished_sends(store)
    assert check.fix == HISTORY_FIX
    capsys.readouterr()
    command = check.fix.split(": ", 1)[1].split()
    assert command[0] == "agenttalk"
    assert cli.main(["--root", str(tmp_path), *command[1:]]) == 0
    shown = capsys.readouterr().out
    stored = store.valid_messages()
    assert len(stored) == 3  # the untracked message, the question and its answer; the staged file is none of them
    assert all(m.id in shown for m in stored)
    assert "example" in shown  # the untracked message's body is listed too


def test_json_and_text_say_the_same_and_show_no_payload(tmp_path, capsys):
    store = team(tmp_path)
    stage(store, fresh_id(1))
    cli.main(["--root", str(tmp_path), "doctor", "--json"])  # other checks decide the exit code here (no Git)
    (row,) = [c for c in json.loads(capsys.readouterr().out)["checks"] if c["name"] == "half-finished sends"]
    cli.main(["--root", str(tmp_path), "doctor"])
    text = capsys.readouterr().out
    assert row["details"] in text and row["fix"] in text
    assert SECRET not in json.dumps(row) and SECRET not in text


def test_the_missing_order_warning_gains_one_sentence_and_no_second_warning(tmp_path):
    store = team(tmp_path)
    ident = store.send(sender="alpha", recipient="beta", body="gone").id
    (store.messages_dir / f"{ident}.json").unlink()
    order = doctor._check_publication_order(store)
    assert order.status == "warn" and order.data["missing_ids"] == [ident]
    assert order.fix == (
        "Check a backup; do not edit the order. It may also be a send that never finished; doctor cannot tell which."
    )
    assert doctor._check_half_finished_sends(store).status == "ok"  # the same number is not warned about twice
    assert len(store.valid_messages()) == 1


def test_the_check_takes_no_lock_and_writes_nothing(tmp_path, monkeypatch):
    store = team(tmp_path)
    stage(store, fresh_id(1))
    before = files(store)

    def no_lock(*args, **kwargs):
        raise AssertionError("doctor took a lock")

    for name in ("_exclusive_lock", "_exclusive_lock_unordered", "_config_lock"):
        monkeypatch.setattr(Store, name, no_lock)
    assert doctor._check_half_finished_sends(store).status == "warn"
    assert files(store) == before
    assert len(store.valid_messages()) == 1  # the staged file is not a stored message
