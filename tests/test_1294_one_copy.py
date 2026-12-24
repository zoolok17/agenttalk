"""#1294: while a failed message cannot be moved, the set-aside folder holds no copy of it, however often."""

from __future__ import annotations

import errno
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from agenttalk import store as store_module
from agenttalk.wrapper import recv_api
from test_1294_setaside_busy import SEATS, _Run


def _sink(run: _Run) -> list[str]:
    return sorted(p.name for p in (run.store.dead_letter_dir / "beta").glob("*.json"))


def _message(run: _Run) -> Path:
    return run.store.messages_dir / f"{run.mid}.json"


def _refuse(patch: pytest.MonkeyPatch, run: _Run, *, rename: int = errno.EACCES) -> list[int]:
    """What a held file does on Windows, on any system: the original can be neither renamed nor deleted."""
    real_rename, real_unlink, tries = os.rename, os.unlink, [0]

    def refused_rename(source, target, *args, **kwargs):
        if Path(source) != _message(run):
            return real_rename(source, target, *args, **kwargs)
        tries[0] += 1
        raise OSError(rename, "refused [by the test]")

    def refused_unlink(path, *args, **kwargs):
        if Path(path) != _message(run):
            return real_unlink(path, *args, **kwargs)
        raise PermissionError(errno.EACCES, "refused [by the test]")

    patch.setattr(store_module.os, "rename", refused_rename)
    patch.setattr(store_module.os, "unlink", refused_unlink)
    return tries


def _assert_one_dead_letter(run: _Run) -> None:
    run.assert_set_aside_once()
    record = json.loads((run.store.dead_letter_dir / "beta" / f"{run.mid}.deadletter.json").read_text("utf-8"))
    assert record["last_reason"] and record["from"] == "alpha"


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("starts", [1, 3], ids=["one-run", "restarts"])
def test_1294_a_refused_move_leaves_no_copy_and_the_later_success_leaves_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], seat: str, starts: int,
) -> None:
    run = _Run(tmp_path, seat)
    with monkeypatch.context() as held:
        tries = _refuse(held, run)
        for _ in range(starts):
            run.wrap()
            assert _sink(run) == [] and run.first_in_line()
    assert tries[0] > 2 and len(run.turns) == 3
    said = capsys.readouterr().err
    assert str(_message(run)) in said and "another program holds it, or the disk refuses" in said
    assert "Close that program or free space; agenttalk tries again by itself." in said
    assert "refused [by the test]" in said and "\\u005b" not in said

    run.wrap()

    _assert_one_dead_letter(run)


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to rename a file that is open")
def test_1294_a_file_really_held_open_leaves_no_copy(tmp_path: Path) -> None:
    run = _Run(tmp_path, "gate")
    holder: list = []
    run.on_warning = lambda: holder.append(open(_message(run), "rb"))
    try:
        run.wrap()
        run.wrap()
        assert holder and _sink(run) == []
    finally:
        for handle in holder:
            handle.close()

    run.wrap()

    _assert_one_dead_letter(run)


@pytest.mark.parametrize("rename", [errno.EACCES, errno.EXDEV], ids=["refused", "two-drives"])
def test_1294_a_copy_that_was_there_before_stays_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rename: int,
) -> None:
    run = _Run(tmp_path, "gate")
    old = run.store.dead_letter_dir / "beta" / f"{run.mid}.json"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"left by an earlier version\r\n")

    with monkeypatch.context() as held:
        tries = _refuse(held, run, rename=rename)
        run.wrap()
        assert tries[0] > 2 and _sink(run) == [old.name]
    run.wrap()

    assert old.read_bytes() == b"left by an earlier version\r\n"
    assert len([n for n in _sink(run) if not n.endswith(".deadletter.json")]) == 2 and not _message(run).exists()


def test_1294_a_store_on_two_drives_still_sets_the_message_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(tmp_path, "gate")
    real = os.rename

    def other_drive(source, target, *args, **kwargs):
        if Path(source) == _message(run):
            raise OSError(errno.EXDEV, "cross-device link")
        return real(source, target, *args, **kwargs)

    monkeypatch.setattr(store_module.os, "rename", other_drive)

    run.wrap()

    _assert_one_dead_letter(run)


def test_1294_a_read_only_message_on_another_drive_leaves_no_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(tmp_path, "gate")
    source, real_rename, real_unlink = _message(run), os.rename, os.unlink
    record = recv_api.next_record(run.store, "beta")

    def other_drive(old, new, *args, **kwargs):
        if Path(old) != source:
            return real_rename(old, new, *args, **kwargs)
        raise OSError(errno.EXDEV, "cross-device link")

    def as_on_windows(path, *args, **kwargs):          # a read-only file is not deleted, the copy of one neither
        if not os.stat(path).st_mode & stat.S_IWRITE:
            raise PermissionError(errno.EACCES, "Access is denied", str(path))
        return real_unlink(path, *args, **kwargs)

    def set_aside() -> Path:
        return run.store.dead_letter("beta", record, reason="r", failure_class="c", at="2026-01-01T00:00:00Z")

    monkeypatch.setattr(store_module.os, "rename", other_drive)
    monkeypatch.setattr(store_module.os, "unlink", as_on_windows)
    os.chmod(source, stat.S_IREAD)
    try:
        for _ in range(3):
            with pytest.raises(PermissionError) as refused:
                set_aside()
            assert str(refused.value.filename) == str(source) and _sink(run) == []
    finally:
        os.chmod(source, stat.S_IREAD | stat.S_IWRITE)

    set_aside()

    assert _sink(run) == [f"{run.mid}.deadletter.json", f"{run.mid}.json"] and not source.exists()
