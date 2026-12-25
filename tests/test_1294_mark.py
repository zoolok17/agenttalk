"""#1294: the mark names the file it belongs to, and only that file is finished, whatever older copy lies beside it."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from agenttalk import store as store_module
from agenttalk.store import Store
from agenttalk.wrapper import recv_api
from test_1294_setaside_busy import SEATS, _fault, _Run

OLDER = ["none", "same", "other", "other-no-record"]
STOPS = ["before-mark", "marked", "moved", "recorded", "position-saved"]


class _Killed(BaseException):
    """The program is gone at this point: nothing in it may catch this and tidy up."""


def _sink(run: _Run) -> Path:
    return run.store.dead_letter_dir / "beta"


def _older_copy(run: _Run, older: str) -> dict[str, bytes]:
    """What an earlier version left: a copy under the message's own name, with or without its record."""
    if older == "none":
        return {}
    data = (run.store.messages_dir / f"{run.mid}.json").read_bytes()
    if older != "same":
        data = json.dumps({**json.loads(data), "from": "lead", "body": "older"}).encode()
    left = {f"{run.mid}.json": data}
    if older != "other-no-record":
        left[f"{run.mid}.deadletter.json"] = b'{"older": "record"}'
    _sink(run).mkdir(parents=True)
    for name, content in left.items():
        (_sink(run) / name).write_bytes(content)
    return left


def _kill_at(patch: pytest.MonkeyPatch, stop: str) -> None:
    def die(real, matches):
        def call(*args, **kwargs):
            if matches(*args):
                raise _Killed
            return real(*args, **kwargs)
        return call

    def is_mark(path, *rest) -> bool:
        return str(path).endswith(".unfinished")

    if stop == "before-mark":
        patch.setattr(Path, "write_text", die(Path.write_text, is_mark))
    elif stop == "marked":
        patch.setattr(store_module.os, "rename",
                      die(os.rename, lambda source, *rest: Path(source).parent.name == "messages"))
    elif stop == "moved":
        patch.setattr(store_module, "_atomic_write_text",
                      die(store_module._atomic_write_text, lambda path, *rest: str(path).endswith(".deadletter.json")))
    elif stop == "recorded":
        patch.setattr(Store, "set_cursor", die(Store.set_cursor, lambda *args: True))
    else:
        patch.setattr(Path, "unlink", die(Path.unlink, is_mark))


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("stop", STOPS)
@pytest.mark.parametrize("older", OLDER)
def test_the_next_start_finishes_the_file_the_mark_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, older: str, stop: str, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    later = run.store.send(sender="alpha", recipient="beta", kind="message", body="next").id
    message = (run.store.messages_dir / f"{run.mid}.json").read_bytes()
    left = _older_copy(run, older)
    with monkeypatch.context() as killed:
        _kill_at(killed, stop)
        with pytest.raises(_Killed):
            run.wrap()
    handed: list[tuple[str, str]] = []
    real = Store.dead_letter

    def spy(self, agent, record, **kwargs):
        handed.append((record["from"], record["body"]))
        return real(self, agent, record, **kwargs)

    monkeypatch.setattr(Store, "dead_letter", spy)

    run.wrap()

    sink = _sink(run)
    assert set(handed) <= {("alpha", "do it")}                                   # never the older copy's content
    new = [p for p in sink.glob("*.json") if p.name not in left and not p.name.endswith(".deadletter.json")]
    assert len(new) == 1 and new[0].read_bytes() == message
    assert (new[0].name == f"{run.mid}.json") == (older == "none")
    record = json.loads((sink / f"{new[0].stem}.deadletter.json").read_text(encoding="utf-8"))
    assert record["from"] == "alpha" and record["payload_path"] == str(new[0])
    assert {name: (sink / name).read_bytes() for name in left} == left            # the older files as they were
    assert len(list(sink.glob("*.deadletter.json"))) == 1 + (f"{run.mid}.deadletter.json" in left)
    assert not list(sink.glob("*.unfinished")) and not (run.store.messages_dir / f"{run.mid}.json").exists()
    assert run.store.cursor("beta") >= later and recv_api.next_record(run.store, "beta") is None


def _cut_beside_an_older_copy(run: _Run) -> tuple[Path, str]:
    """An older copy, the current message moved to its second name, and no record yet."""
    _older_copy(run, "other")
    name = f"{run.mid}.2026-12-24T10-00-00.000001Z.json"
    mark = _sink(run) / f"{run.mid}.unfinished"
    os.replace(run.store.messages_dir / f"{run.mid}.json", _sink(run) / name)
    return mark, name


BAD = {
    "empty": lambda mid, name, sink: "",
    "damaged": lambda mid, name, sink: name[:-3],
    "another-id": lambda mid, name, sink: "20260101-000000-000000-abcd.json",
    "a-record": lambda mid, name, sink: f"{mid}.deadletter.json",
    "a-path": lambda mid, name, sink: str(sink / name),
    "a-way-out": lambda mid, name, sink: f"..{os.sep}beta{os.sep}{name}",
    "not-text": lambda mid, name, sink: b"\xff\xfe",
}


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("bad", BAD)
def test_a_mark_that_names_no_file_of_this_message_is_reported_and_stays(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], seat: str, bad: str,
) -> None:
    run = _Run(tmp_path, seat)
    later = run.store.send(sender="alpha", recipient="beta", kind="message", body="next").id
    mark, name = _cut_beside_an_older_copy(run)
    content = BAD[bad](run.mid, name, _sink(run))
    mark.write_bytes(content if isinstance(content, bytes) else content.encode())
    before = {p.name: p.read_bytes() for p in _sink(run).iterdir()}

    run.wrap()

    assert f"cannot finish with {mark}" in capsys.readouterr().err and run.notices == []
    assert {p.name: p.read_bytes() for p in _sink(run).iterdir()} == before
    assert run.store.cursor("beta") >= later
    with pytest.raises(OSError, match="does not name"):
        run.store.dead_letter("beta", {"id": run.mid}, reason="r", failure_class="c", at="2026-12-24T00:00:00Z")


@pytest.mark.parametrize("seat", SEATS)
def test_a_bad_mark_is_written_again_while_the_message_is_in_the_inbox(tmp_path: Path, seat: str) -> None:
    run = _Run(tmp_path, seat)
    _sink(run).mkdir(parents=True)
    (_sink(run) / f"{run.mid}.unfinished").write_bytes(b"")

    run.wrap()

    run.assert_set_aside_once()
    assert not list(_sink(run).glob("*.unfinished"))


@pytest.mark.parametrize("seat", SEATS)
def test_a_disk_that_refuses_the_mark_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str,
) -> None:
    run = _Run(tmp_path, seat)
    real = Path.write_text

    def full(path, *args, **kwargs):
        if path.name.endswith(".unfinished"):
            raise OSError(errno.ENOSPC, "No space left")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(Path, "write_text", full)
        run.wrap()
        assert run.first_in_line() and not list(_sink(run).glob("*.json"))

    run.wrap()

    run.assert_set_aside_once()


def test_a_record_that_keeps_failing_is_reported_with_the_file_the_message_is_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    run = _Run(tmp_path, "gate")
    left = _older_copy(run, "other")
    _fault(monkeypatch, "sidecar", times=10_000)
    with pytest.raises(OSError):
        run.wrap()
    capsys.readouterr()

    run.wrap()

    new = next(p for p in _sink(run).glob("*.json") if p.name not in left)
    assert f"cannot finish with {new}" in capsys.readouterr().err


def test_a_record_left_without_its_copy_is_not_taken_over(tmp_path: Path) -> None:
    run = _Run(tmp_path, "gate")
    _sink(run).mkdir(parents=True)
    stale = _sink(run) / f"{run.mid}.deadletter.json"
    stale.write_bytes(b'{"older": "record"}')

    moved_to = run.store.dead_letter("beta", {"id": run.mid}, reason="r", failure_class="c", at="2026-12-24T00:00:00Z")

    assert moved_to.name != f"{run.mid}.json" and moved_to.is_file() and stale.read_bytes() == b'{"older": "record"}'
    assert (_sink(run) / f"{moved_to.stem}.deadletter.json").is_file()


def test_without_a_mark_an_older_copy_is_not_taken_for_the_message(tmp_path: Path) -> None:
    run = _Run(tmp_path, "gate")
    _older_copy(run, "other")
    (run.store.messages_dir / f"{run.mid}.json").unlink()

    with pytest.raises(FileNotFoundError, match="neither in messages/ nor the sink"):
        run.store.dead_letter("beta", {"id": run.mid}, reason="r", failure_class="c", at="2026-12-24T00:00:00Z")

    assert run.store.cursor("beta") < run.mid
