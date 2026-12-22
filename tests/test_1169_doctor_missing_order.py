"""Doctor distinguishes an absent ordered payload from a moved one."""

import json
import os
import shutil
from pathlib import Path

import pytest

from agenttalk import cli, doctor
from agenttalk.store import Store
from capacity_class_helpers import directory_link


def inventory(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    "location", ["missing", "live", "compacted", "archive", "pending", "dead", "dead_archive", "quarantine", "sidecar"]
)
@pytest.mark.parametrize("as_json", [False, True])
def test_doctor_reports_only_unaccounted_ordered_messages(tmp_path, capsys, location, as_json):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    source = store.messages_dir / f"{message.id}.json"
    names = {
        "compacted": store.dir / "archived" / "compacted" / f"{message.id}.json.20261221",
        "archive": store.dir / "archived" / "20261221T010101Z" / "messages" / f"{message.id}.json",
        "pending": store.messages_dir / f".{message.id}.nonce.pending",
        "dead": store.dead_letter_dir / "beta" / f"{message.id}.20261221.json",
        "dead_archive": store.dir / "dead-letter-archive" / "20261221" / "beta" / f"{message.id}.json",
        "quarantine": store.quarantine_dir / f"{message.id}.json.20261221",
    }
    if location in names:
        dest = names[location]
        dest.parent.mkdir(parents=True, exist_ok=True)
        source.rename(dest)
    elif location in ("missing", "sidecar"):
        source.unlink()
        if location == "sidecar":
            sidecar = store.dead_letter_dir / "beta" / f"{message.id}.deadletter.json"
            sidecar.parent.mkdir(parents=True, exist_ok=True)
            sidecar.write_text("{}", encoding="utf-8")
    baseline_code = cli.main(["--root", str(tmp_path), "doctor"])  # Warm the existing PowerShell guard.
    capsys.readouterr()
    before = inventory(store.dir)
    code = cli.main(["--root", str(tmp_path), "doctor", *(["--json"] if as_json else [])])
    output = capsys.readouterr().out
    assert inventory(store.dir) == before
    assert code == baseline_code  # unrelated doctor errors must not change the result
    if as_json:
        check = next(c for c in json.loads(output)["checks"] if c["name"] == "publication order")
        assert check["status"] == ("warn" if location in ("missing", "sidecar") else "ok")
        if location in ("missing", "sidecar"):
            assert check["data"]["missing_count"] == 1
            assert check["data"]["missing_ids"] == [message.id]
            assert "backup" in check["fix"].lower() and "order" in check["fix"].lower()
    elif location in ("missing", "sidecar"):
        assert message.id in output and "backup" in output.lower()
        assert "do not edit" in output.lower()
    else:
        assert message.id not in next(line for line in output.splitlines() if "publication order" in line)


@pytest.mark.parametrize("as_json", [False, True])
def test_unreadable_location_is_incomplete_not_missing(tmp_path, monkeypatch, capsys, as_json):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    (store.messages_dir / f"{message.id}.json").unlink()
    archive = store.dir / "archived"
    archive.mkdir(exist_ok=True)
    baseline_code = cli.main(["--root", str(tmp_path), "doctor"])  # Warm the existing PowerShell guard.
    capsys.readouterr()
    before = inventory(store.dir)
    actual_read = doctor._order_location_files

    def unreadable(path):
        if path == archive:
            raise PermissionError("injected unreadable archive")
        return actual_read(path)

    with monkeypatch.context() as patch:
        patch.setattr(doctor, "_order_location_files", unreadable)
        code = cli.main(["--root", str(tmp_path), "doctor", *(["--json"] if as_json else [])])
    output = capsys.readouterr().out
    assert inventory(store.dir) == before
    assert code == baseline_code
    if as_json:
        check = next(c for c in json.loads(output)["checks"] if c["name"] == "publication order")
        assert check["status"] == "warn" and "inspection incomplete" in check["details"].lower()
        assert str(archive) in check["details"] and "injected unreadable archive" in check["details"]
        assert "try again" not in check["details"].lower()
        assert not check["data"].get("missing_ids")
    else:
        assert "inspection incomplete" in output.lower()
        assert str(archive) in output and "injected unreadable archive" in output
        assert "try again" not in output.lower()
        assert message.id not in output


def test_concurrent_move_is_incomplete_and_order_check_takes_no_lock(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    (store.messages_dir / f"{message.id}.json").unlink()
    before = inventory(store.dir)
    read_location = doctor._order_location_files
    reads = 0

    def move_during_check(folder):
        nonlocal reads
        result = read_location(folder)
        if folder == store.messages_dir:
            reads += 1
            if reads == 2:
                result[0][1].append(f"{message.id}.json")
        return result

    def unexpected_lock(*args, **kwargs):
        raise AssertionError("doctor took a publication lock")

    monkeypatch.setattr(doctor, "_order_location_files", move_during_check)
    monkeypatch.setattr(store, "_exclusive_lock_unordered", unexpected_lock)
    check = doctor._check_publication_order(store)
    assert check.status == "warn" and "inspection incomplete" in check.details.lower()
    assert str(store.dir) in check.details and "changed during inspection" in check.details
    assert "try again" in check.details.lower()
    assert inventory(store.dir) == before


def test_missing_order_warning_alone_keeps_success_exit(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    (store.messages_dir / f"{message.id}.json").unlink()
    check = doctor._check_publication_order(store)
    report = doctor.Report("test", "test", str(tmp_path), checks=[check])
    monkeypatch.setattr(doctor, "run", lambda root: report)
    assert cli.main(["--root", str(tmp_path), "doctor"]) == 0
    assert "warn" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("entry", ["root", "directory", "file"])
def test_linked_location_is_incomplete(tmp_path, monkeypatch, entry):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    (store.messages_dir / f"{message.id}.json").unlink()
    archive = store.dir / "archived"
    archive.mkdir(exist_ok=True)
    if entry == "directory":
        (archive / "linked").mkdir()
    elif entry == "file":
        (archive / "linked.json").write_text("{}", encoding="utf-8")
    target = archive if entry == "root" else archive / ("linked" if entry == "directory" else "linked.json")
    target_stat = target.lstat()
    before = inventory(store.dir)

    def is_reparse(info):
        return (info.st_dev, info.st_ino) == (target_stat.st_dev, target_stat.st_ino)

    monkeypatch.setattr(doctor, "_is_reparse_point", is_reparse)
    check = doctor._check_publication_order(store)
    assert check.status == "warn"
    if entry == "root":
        assert check.data["missing_ids"] == [message.id]
    else:
        assert "inspection incomplete" in check.details.lower()
        assert not check.data.get("missing_ids")
    assert inventory(store.dir) == before


def test_linked_archive_does_not_warn_when_live_messages_account_for_order(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.send(sender="alpha", recipient="beta", body="example")
    archive = store.dir / "archived"
    archive.mkdir(exist_ok=True)
    target = archive.lstat()
    monkeypatch.setattr(
        doctor, "_is_reparse_point", lambda info: (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino)
    )
    check = doctor._check_publication_order(store)
    assert check.status == "ok"


def test_unreadable_archive_does_not_hide_messages_found_in_later_location(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    store.quarantine_dir.mkdir(parents=True, exist_ok=True)
    (store.messages_dir / f"{message.id}.json").rename(store.quarantine_dir / f"{message.id}.json")
    archive = store.dir / "archived"
    original = doctor._order_location_files

    def unreadable(folder):
        if folder == archive:
            raise PermissionError("injected unreadable archive")
        return original(folder)

    monkeypatch.setattr(doctor, "_order_location_files", unreadable)
    assert doctor._check_publication_order(store).status == "ok"


@pytest.mark.parametrize("missing", [False, True])
def test_linked_archive_root_is_read_and_real_gaps_are_reported(tmp_path, monkeypatch, missing):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    archived = store.send(sender="alpha", recipient="beta", body="archived")
    second = store.send(sender="alpha", recipient="beta", body="second")
    archive = store.dir / "archived"
    store.compacted_dir.mkdir(parents=True)  # messages are kept in archived/compacted, not at the top of archived/
    (store.messages_dir / f"{archived.id}.json").rename(store.compacted_dir / f"{archived.id}.json")
    if missing:
        (store.messages_dir / f"{second.id}.json").unlink()
    target = archive.lstat()
    monkeypatch.setattr(
        doctor, "_is_reparse_point", lambda info: (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino)
    )
    check = doctor._check_publication_order(store)
    assert check.status == ("warn" if missing else "ok")
    if missing:
        assert check.data["missing_ids"] == [second.id]


@pytest.mark.parametrize("hidden", [False, True])
def test_linked_entry_preserves_neighbors_but_is_not_followed(tmp_path, monkeypatch, hidden):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    visible = store.send(sender="alpha", recipient="beta", body="visible")
    other = store.send(sender="alpha", recipient="beta", body="other")
    archive = store.dir / "archived"
    store.compacted_dir.mkdir(parents=True)  # messages are kept in archived/compacted, not at the top of archived/
    (store.messages_dir / f"{visible.id}.json").rename(store.compacted_dir / f"{visible.id}.json")
    linked = archive / "linked"
    linked.mkdir()
    if hidden:
        (store.messages_dir / f"{other.id}.json").rename(linked / f"{other.id}.json")
    target = linked.lstat()
    monkeypatch.setattr(
        doctor, "_is_reparse_point", lambda info: (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino)
    )
    check = doctor._check_publication_order(store)
    if hidden:
        assert check.status == "warn" and "inspection incomplete" in check.details
        assert str(linked) in check.details and not check.data.get("missing_ids")
    else:
        assert check.status == "ok"


@pytest.mark.parametrize("other_missing", [False, True])
def test_vanished_listed_file_keeps_name_until_recheck(tmp_path, monkeypatch, other_missing):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    moving = store.send(sender="alpha", recipient="beta", body="moving")
    other = store.send(sender="alpha", recipient="beta", body="other")
    moving_path = store.messages_dir / f"{moving.id}.json"
    if other_missing:
        (store.messages_dir / f"{other.id}.json").unlink()
    real_lstat = Path.lstat
    vanished = []

    def lstat(path, *args, **kwargs):
        if path == moving_path and not vanished:
            vanished.append(path)
            path.unlink()
            raise FileNotFoundError("injected move after listing")
        return real_lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", lstat)
        check = doctor._check_publication_order(store)
    assert vanished
    if other_missing:  # the vanished file is nowhere in the two later looks either (#1176)
        assert check.status == "warn" and check.data["missing_ids"] == sorted([moving.id, other.id])
    else:
        assert check.status == "ok"


@pytest.mark.parametrize("location", ["archived", "quarantine"])
def test_linked_location_whose_target_is_away_is_incomplete_not_missing(tmp_path, location):
    store = Store(tmp_path / "team")
    store.init(["alpha", "beta"])
    message = store.send(sender="alpha", recipient="beta", body="example")
    folder, target, away = store.dir / location, tmp_path / "target", tmp_path / "away"
    if folder.exists():
        folder.rmdir()
    kept = target / "compacted" if location == "archived" else target  # where each location keeps messages
    kept.mkdir(parents=True)
    directory_link(folder, target)
    (store.messages_dir / f"{message.id}.json").rename(kept / f"{message.id}.json")
    assert doctor._check_publication_order(store).status == "ok"

    target.rename(away)
    check = doctor._check_publication_order(store)
    assert check.status == "warn" and "inspection incomplete" in check.details
    assert f"link target not available: {folder}" in check.details
    assert not check.data.get("missing_ids")

    away.rename(target)
    assert doctor._check_publication_order(store).status == "ok"


def test_archived_launch_request_cannot_replace_a_missing_message(tmp_path, monkeypatch):
    """The maintainers' case: an archived file of another kind with the message's name is not the message."""
    for name in list(os.environ):
        if name.startswith("AGENTTALK_"):
            monkeypatch.delenv(name)
    store = Store(tmp_path / "team")
    store.init(["alpha", "beta"])
    store.set_role("alpha", "lead")
    message = store.send(sender="alpha", recipient="beta", body="example")
    payload = store.messages_dir / f"{message.id}.json"
    assert doctor._check_publication_order(store).status == "ok"
    payload.unlink()
    missing = doctor._check_publication_order(store)
    assert missing.status == "warn" and missing.data["missing_ids"] == [message.id]

    saved = tmp_path / "snapshot"
    shutil.copytree(store.dir, saved)
    assert (
        cli.main(
            [
                "--root",
                str(store.root),
                "request-launch",
                "--from",
                "alpha",
                "--profile",
                "review",
                "--skill",
                "review-code",
                "--revision",
                "a" * 40,
                "--request-id",
                message.id,
                "-m",
                "check",
            ]
        )
        == 0
    )
    _, archive = store.reset(archive=True)
    shutil.copytree(saved, store.dir, dirs_exist_ok=True)

    marker = archive / "state" / "launch-requests" / payload.name
    assert json.loads(marker.read_bytes())["kind"] == "request-launch"
    assert list(store.dir.rglob(payload.name)) == [marker]
    assert store._find_message("beta", message.id) is None
    with_marker = doctor._check_publication_order(store)
    marker.rename(marker.with_name("other.json"))
    renamed = doctor._check_publication_order(store)
    assert renamed.status == "warn" and renamed.data["missing_ids"] == [message.id]
    assert with_marker.status == "warn", with_marker.details
    assert with_marker.data["missing_ids"] == [message.id]
