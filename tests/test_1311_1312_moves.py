"""#1311 and #1312: a move that is refused leaves nothing behind, and `reset` does all of it or nothing."""

from __future__ import annotations

import errno
import json
import os
import re
import sys
from pathlib import Path

import pytest

from agenttalk import checkpoint, cli, doctor
from agenttalk import store as store_module
from agenttalk.store import Store
from agenttalk.wrapper import recv_api

HOW = ["imitated", pytest.param("held", marks=pytest.mark.skipif(
    sys.platform != "win32", reason="only Windows refuses to rename a file that is open"))]
MODES = [[], ["--archive"]]


@pytest.fixture(params=HOW)
def hold(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """``hold(file)`` keeps the file as another program would; the returned call lets it go again."""
    def take(file: Path):
        if request.param == "held":
            handle = open(file, "rb")
            request.addfinalizer(handle.close)
            return handle.close
        patch = pytest.MonkeyPatch()
        request.addfinalizer(patch.undo)
        real_rename, real_unlink = os.rename, os.unlink

        def rename(source, target, *args, **kwargs):     # the file itself, and every folder above it
            if Path(source) == file or Path(source) in file.parents:
                raise PermissionError(errno.EACCES, "refused [by the test]", str(source))
            return real_rename(source, target, *args, **kwargs)

        def unlink(path, *args, **kwargs):
            if Path(path) == file:
                raise PermissionError(errno.EACCES, "refused [by the test]", str(path))
            return real_unlink(path, *args, **kwargs)

        patch.setattr(store_module.os, "rename", rename)
        patch.setattr(store_module.os, "unlink", unlink)
        return patch.undo

    return take


def _run(root: Path, *argv: str) -> int:
    if argv[:1] == ("reset",):  # #1215: these resets go on after the list of open work, with its mark
        lines, ids, _ = cli._reset_open_work(Store(root))  # the mark covers the lines and the open messages' ids
        argv = (*argv, "--seen-list", cli._reset_mark(lines, ids))
    try:
        return cli.main(["--root", str(root), *argv])
    except SystemExit as exc:
        return int(exc.code or 0)


def _team(root: Path) -> tuple[Store, str]:
    """A store with an open question in the middle of other messages, and something in every folder reset touches."""
    store = Store(root)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    store.send(sender="alpha", recipient="beta", kind="message", body="one")
    asked = store.send(sender="alpha", recipient="beta", kind="question", body="open?", meta={"request_id": "q-1"}).id
    store.send(sender="alpha", recipient="beta", kind="message", body="three")
    checkpoint.save_checkpoint(store, "alpha", {"agent": "alpha", "session_id": "s"})
    (store.sessions_dir / "transcript-old.md").write_text("old", encoding="utf-8")
    return store, asked


def _checks(root: Path, name: str) -> list:
    """The doctor checks of this name. The whole run's verdict also depends on what the machine has installed."""
    return [check for check in doctor.run(root).checks if check.name == name]


def _content(store: Store) -> dict[str, bytes]:
    paths = [*store.messages_dir.glob("*"), *store.state_dir.glob("*.cursor"), *(store.dir / "checkpoints").glob("*"),
             *store.sessions_dir.glob("*"), store.config_path, store.dir / "reset-index.json"]  # #1215: the list too
    return {p.relative_to(store.dir).as_posix(): p.read_bytes() for p in paths if p.is_file()}


def _asides(store: Store) -> list[str]:
    return sorted(p.name for p in store.dir.glob("*.reset-*"))


def _copies(store: Store, mid: str) -> list[str]:
    return [p.relative_to(store.dir).as_posix() for p in store.dir.rglob(f"{mid}.json")]


@pytest.mark.parametrize("folder", ["messages", "state", "checkpoints", "sessions"])
@pytest.mark.parametrize("mode", MODES, ids=["plain", "archive"])
def test_a_reset_that_is_refused_changes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], hold, mode: list[str], folder: str,
) -> None:
    if folder == "sessions" and not mode:
        pytest.skip("a plain reset leaves the transcripts alone")
    store, asked = _team(tmp_path)
    file = {"messages": store.messages_dir / f"{asked}.json", "state": store.state_dir / "beta.cursor",
            "checkpoints": store.dir / "checkpoints" / "alpha.json",
            "sessions": store.sessions_dir / "transcript-old.md"}[folder]
    before = _content(store)
    release = hold(file)

    for _ in range(2):
        assert _run(tmp_path, "reset", *mode) == 2
        said = capsys.readouterr().err
        assert "nothing was changed" in said and str(file) in said and "run the same command again" in said
        assert _content(store) == before and not _asides(store) and not list(store.dir.glob("archived/*/*"))

    release()
    assert _run(tmp_path, "reset", *mode) == 0
    assert len(_copies(store, asked)) == 1 and not _asides(store)  # #1215: a plain reset keeps it too


class _Killed(BaseException):
    """The program is gone at this point."""


def _reset_and_die_at(store: Store, step: int, archive: bool) -> bool:
    """Run a reset that stops before its ``step``-th change. False when it has fewer steps than that."""
    seen = [0]

    def counted(real, matches):
        def call(*args, **kwargs):
            if matches(*args):
                if seen[0] == step:
                    raise _Killed
                seen[0] += 1
            return real(*args, **kwargs)
        return call

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store_module.os, "rename", counted(
            os.rename, lambda source, target: Path(source).parent == store.dir
            and Path(source).name.split(".reset-")[0] in store_module._RESET_FOLDERS))   # not the lock files
        patch.setattr(store_module.shutil, "rmtree", counted(store_module.shutil.rmtree, lambda *args: True))
        patch.setattr(store_module, "_atomic_write_text", counted(
            store_module._atomic_write_text, lambda path, *args: Path(path) == store.config_path))
        try:
            store.reset(archive=archive)
        except _Killed:
            return True
    return False


@pytest.mark.parametrize("second", MODES, ids=["then-plain", "then-archive"])
@pytest.mark.parametrize("first", MODES, ids=["plain", "archive"])
def test_a_reset_stopped_at_any_step_is_finished_by_the_next_one(
    tmp_path: Path, first: list[str], second: list[str],
) -> None:
    step = 0
    while True:
        store, asked = _team(tmp_path / str(step))
        old = store.load_config()["session_id"]
        if not _reset_and_die_at(store, step, bool(first)):
            break
        if first:
            assert len(_copies(store, asked)) == 1, step            # somewhere, whatever the step

        assert _run(store.root, "reset", *second) == 0

        assert not _asides(store), step
        assert store.all_messages() == [] and store.load_config()["session_id"] != old
        archived = [c.split("/")[0] for c in _copies(store, asked)]
        assert archived == ["archived"], step                       # #1215: no reset deletes anything
        if first and step > 0:      # asked to keep it: the whole old session is kept, not only what had been moved
            assert [p.name for p in store.dir.glob("archived/*/checkpoints/alpha.json")], step
            assert [p.name for p in store.dir.glob("archived/*/sessions/transcript-old.md")], step
        step += 1
    assert step == (9 if first else 7)


def test_a_wrapper_start_finishes_a_stopped_reset(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store, asked = _team(tmp_path)
    old = store.load_config()["session_id"]
    assert _reset_and_die_at(store, 1, True) and _asides(store) == [f"messages.reset-keep.{old}"]
    advice = _checks(tmp_path, "reset")[0].fix
    assert advice.startswith("Close the program") and "`agenttalk wrap`" in advice
    assert "ends the session that runs now" in advice
    with pytest.raises(ValueError, match="cut short.*`agenttalk wrap`: it finishes the reset"):   # nothing gets in
        store.send(sender="alpha", recipient="beta", kind="message", body="between")

    store.finish_stopped_reset()

    assert "a stopped reset is now finished" in capsys.readouterr().err
    assert _copies(store, asked) == [f"archived/{old}/messages/{asked}.json"] and not _asides(store)
    assert store.load_config()["session_id"] != old
    store.send(sender="alpha", recipient="beta", kind="message", body="after")
    assert _checks(tmp_path, "reset") == []


def test_wrap_asks_for_the_stopped_reset_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _team(tmp_path)

    def stuck(self) -> None:
        raise PermissionError(errno.EACCES, "refused [by the test]")

    monkeypatch.setattr(Store, "finish_stopped_reset", stuck)
    # Neither a loop nor a real program may start, also when the line under test is gone.
    monkeypatch.setattr("agenttalk.wrapper.loop.run_loop", lambda *args, **kwargs: 0)

    assert _run(tmp_path, "wrap", "--for", "beta", "--cli", "claude", "--loop", "--", "no-such-program-1312") == 2
    assert "a stopped reset cannot be finished yet" in capsys.readouterr().err


def _damaged_request(store: Store) -> Path:
    path = store.intents_active_dir / "broken-request.json"
    path.parent.mkdir(parents=True)
    path.write_text("{half written", encoding="utf-8")
    return path


def test_a_held_damaged_request_is_not_copied_and_is_named_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], hold,
) -> None:
    store, _ = _team(tmp_path)
    request = _damaged_request(store)
    sink = store.control_audit_dir / "intents-invalid"
    release = hold(request)

    for _ in range(4):
        assert _run(tmp_path, "supervise", "--drain-intents") == 0
    output = capsys.readouterr()

    assert request.exists() and list(sink.iterdir()) == [] and '"quarantined_invalid": 0' in output.out
    assert output.err.count("cannot move the damaged request file") == 1
    assert str(request) in output.err and "another program holds it" in output.err
    assert doctor._check_invalid_requests(store) is None

    release()
    assert _run(tmp_path, "supervise", "--drain-intents") == 0
    assert '"quarantined_invalid": 1' in capsys.readouterr().out and not request.exists()
    assert not list((store.control_audit_dir / "intents-refused").iterdir())
    check = doctor._check_invalid_requests(store)
    assert check.status == "warn" and check.details.startswith("1 damaged dashboard request file")
    assert _checks(tmp_path, "invalid_requests")[0].details.startswith("1 damaged dashboard request file")


def test_prune_leaves_no_copy_of_a_held_file(tmp_path: Path, hold) -> None:
    store, _ = _team(tmp_path)
    bad = store.messages_dir / "20260101-000000-000000-bad1.json"
    bad.write_text("{not json", encoding="utf-8")
    release = hold(bad)

    for _ in range(3):
        assert _run(tmp_path, "prune", "--invalid") == 2
        assert bad.exists() and list(store.quarantine_dir.iterdir()) == []

    release()
    assert _run(tmp_path, "prune", "--invalid") == 0
    assert [p.name for p in store.quarantine_dir.iterdir()] == [bad.name] and not bad.exists()


def test_dead_letter_purge_leaves_no_copy_of_a_held_file(tmp_path: Path, hold) -> None:
    store, _ = _team(tmp_path)
    record = recv_api.next_record(store, "beta")
    payload = store.dead_letter("beta", record, reason="r", failure_class="c", at="2026-01-01T00:00:00Z")
    assert _run(tmp_path, "dead-letter", "resolve", "--agent", "beta", "--id", payload.stem,
                "--reason", "r", "--from", "lead") == 0
    before = sorted(p.name for p in payload.parent.iterdir())
    release = hold(payload)

    for _ in range(3):
        assert _run(tmp_path, "dead-letter", "purge", "--resolved", "--from", "lead") != 0
        assert sorted(p.name for p in payload.parent.iterdir()) == before
        assert not [p for p in (store.dir / "dead-letter-archive").rglob("*") if p.is_file()]

    release()
    assert _run(tmp_path, "dead-letter", "purge", "--resolved", "--from", "lead") == 0
    archived = [p for p in (store.dir / "dead-letter-archive").rglob("*.json") if p.name == payload.name]
    assert len(archived) == 1 and not payload.exists()
    assert json.loads(archived[0].read_text(encoding="utf-8"))["body"] == "one"


def _refuse_renames(monkeypatch: pytest.MonkeyPatch, refused) -> None:
    real = os.rename

    def rename(source, target, *args, **kwargs):
        if refused(Path(source), Path(target)):
            raise PermissionError(errno.EACCES, "refused [by the test]", str(source))
        return real(source, target, *args, **kwargs)

    monkeypatch.setattr(store_module.os, "rename", rename)


@pytest.mark.parametrize("again", [[], ["--archive"], None], ids=["plain", "archive", "agent-start"])
@pytest.mark.parametrize("first", MODES, ids=["was-plain", "was-archive"])
def test_a_refused_reset_whose_undo_is_refused_deletes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], first: list[str],
    again: list[str] | None,
) -> None:
    store, asked = _team(tmp_path)
    old = store.load_config()["session_id"]
    with monkeypatch.context() as patch:     # checkpoints cannot be renamed, and then messages cannot go back
        _refuse_renames(patch, lambda source, target: source.name == "checkpoints"
                        or (source.name.startswith("messages.reset-") and target.name == "messages"))
        assert _run(tmp_path, "reset", *first) == 2
    said = capsys.readouterr().err
    left = _asides(store)
    assert [name.split(".")[0] for name in left] == ["messages"]          # the undo went on to state
    assert "could not be put back" in said and left[0] in said and "Nothing was deleted" in said
    assert "start an agent" in said and "nothing was changed" not in said and "[WinError" not in said
    assert store.load_config()["session_id"] == old and (store.state_dir / "beta.cursor").exists()

    if again is None:
        store.finish_stopped_reset()
    else:
        assert _run(tmp_path, "reset", *again) == 0

    assert not _asides(store) and _copies(store, asked) == [f"archived/{old}/messages/{asked}.json"]


def test_finishing_keeps_everything_also_when_it_is_cut_short_itself(tmp_path: Path) -> None:
    store, asked = _team(tmp_path)
    old = store.load_config()["session_id"]
    assert _reset_and_die_at(store, 1, False)                            # a plain reset, one folder renamed
    with pytest.MonkeyPatch.context() as patch:                          # the finishing run dies after its new session
        patch.setattr(Store, "_reset_dispose", lambda self, **kwargs: (_ for _ in ()).throw(_Killed()))
        with pytest.raises(_Killed):
            store.finish_stopped_reset()
    assert store.load_config()["session_id"] != old

    store.finish_stopped_reset()

    assert _copies(store, asked) == [f"archived/{old}/messages/{asked}.json"] and not _asides(store)
    assert (store.dir / "archived" / old / "checkpoints" / "alpha.json").is_file()   # renamed by the finishing run


def test_a_finish_that_cannot_change_the_mark_says_what_lies_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    store, asked = _team(tmp_path)
    assert _reset_and_die_at(store, 1, False)
    _refuse_renames(monkeypatch, lambda source, target: source.name.startswith("messages.reset-drop."))

    assert _run(tmp_path, "reset") == 2

    said = capsys.readouterr().err
    assert "could not be put back" in said and _asides(store)[0] in said
    assert len(_copies(store, asked)) == 1


@pytest.mark.parametrize("mode", MODES, ids=["plain", "archive"])
def test_a_reset_that_cannot_clear_away_everything_says_partly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: list[str],
) -> None:
    store, _ = _team(tmp_path)
    old = store.load_config()["session_id"]
    _refuse_renames(monkeypatch, lambda source, target: source.name.startswith("messages.reset-"))

    assert _run(tmp_path, "reset", *mode) == 1  # #1381: done, but not all of it archived

    said = capsys.readouterr()
    assert "only partly archived" in said.out and "nothing was deleted" in said.out and _asides(store)[0] in said.out
    assert _asides(store) == [f"messages.reset-{'keep' if mode else 'drop'}.{old}"]
    assert "start an agent with `agenttalk wrap`: it finishes the reset" in said.err


def _refused_and_not_undone(store: Store, patch: pytest.MonkeyPatch, folder: str, archive: bool) -> bool:
    """Run a reset in which ``folder`` cannot be renamed and nothing already renamed can go back."""
    _refuse_renames(patch, lambda source, target: (source.parent == store.dir and source.name == folder)
                    or (".reset-" in source.name and target.name in store_module._RESET_FOLDERS))
    try:
        store.reset(archive=archive)
    except store_module.ResetRefused:
        return True
    return False


@pytest.mark.parametrize("then", ["start", "reset", "reset-archive", "init-start"])
@pytest.mark.parametrize("archive", [False, True], ids=["plain", "archive"])
@pytest.mark.parametrize("sid", ["present", "missing", "null"])
def test_only_an_asked_and_saved_reset_deletes(tmp_path: Path, sid: str, archive: bool, then: str) -> None:
    """One table: every place a reset can stop or be refused, then each way of going on."""
    stops = [("stopped", step) for step in range(12)] + [
        ("refused", folder) for folder in store_module._RESET_FOLDERS[:4 if archive else 3]]
    lost, ran = [], 0
    for number, (how, where) in enumerate(stops):
        store, asked = _team(tmp_path / str(number))
        cfg = store.load_config()
        if sid != "present":
            cfg.pop("session_id")
            if sid == "null":
                cfg["session_id"] = None
            store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
        if how == "stopped":
            if not _reset_and_die_at(store, where, archive):
                continue
        else:
            with pytest.MonkeyPatch.context() as patch:
                assert _refused_and_not_undone(store, patch, where, archive)
        ran += 1
        saved = bool(store.load_config().get("replaced_session_id"))  # a new session was saved
        still_live = (store.messages_dir / f"{asked}.json").exists()      # a new plain reset may delete that one
        deletion_asked = (not archive and saved) or (then == "reset" and still_live)

        if then == "init-start":
            assert _run(store.root, "init", "--agents", "alpha,beta,lead", "--force") == 0
        if then.startswith("reset"):
            assert _run(store.root, "reset", *(["--archive"] if then == "reset-archive" else [])) == 0
        else:
            store.finish_stopped_reset()

        if not deletion_asked and not _copies(store, asked):
            lost.append((how, where))
        assert not _asides(store), (how, where)
    assert ran >= 7 and not lost, lost


@pytest.mark.parametrize("error, words", [
    (OSError(errno.ENOSPC, "No space left on device"), "No space left on device"),
    (PermissionError(errno.EACCES, "Permission denied"), "Permission denied"),
    (OSError(errno.EBUSY, "Device or resource busy"), "This file is in use"),
])
def test_a_refusal_says_in_use_only_when_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: OSError, words: str,
) -> None:
    store, _ = _team(tmp_path)
    real = os.rename

    def rename(source, target, *args, **kwargs):
        if Path(source) == store.state_dir:
            raise error
        return real(source, target, *args, **kwargs)

    monkeypatch.setattr(store_module.os, "rename", rename)
    assert _run(tmp_path, "reset") == 2
    said = capsys.readouterr().err
    assert words in said and ("in use" in said) == (error.errno == errno.EBUSY) and "nothing was changed" in said


@pytest.mark.parametrize("refused", [False, True], ids=["moved", "not-moved"])
def test_a_finishing_run_says_kept_only_after_it_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], refused: bool,
) -> None:
    store, _ = _team(tmp_path)
    old = store.load_config()["session_id"]
    assert _reset_and_die_at(store, 1, True)
    if refused:
        _refuse_renames(monkeypatch, lambda source, target: target.parent.name == old)

    store.finish_stopped_reset()

    said = capsys.readouterr().err
    assert ("is still there" in said) == refused
    assert ("a stopped reset is now finished" in said) == (not refused)
    assert bool(_asides(store)) == refused


def test_a_plain_reset_without_a_session_id_still_keeps_everything(tmp_path: Path) -> None:
    store, asked = _team(tmp_path)
    cfg = store.load_config()
    cfg.pop("session_id")
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")

    store.reset()

    (copy,) = _copies(store, asked)  # #1215: kept under a new name for the session
    assert copy.startswith("archived/") and not _asides(store)


@pytest.mark.parametrize("aside", [None, "state", "checkpoints"], ids=["control", "state-aside", "checkpoints-aside"])
def test_a_reset_that_finishes_a_stopped_one_leaves_old_request_numbers_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, aside: str | None,
) -> None:
    store, asked = _team(tmp_path)
    old = store.load_config()["session_id"]
    if aside:  # one folder cannot be renamed, and the one renamed just before it cannot go back
        stuck, mode = {"state": ("checkpoints", []), "checkpoints": ("sessions", ["--archive"])}[aside]
        with monkeypatch.context() as patch:
            _refuse_renames(patch, lambda source, target: source.name == stuck
                            or (source.name.startswith(f"{aside}.reset-") and target.name == aside))
            assert _run(tmp_path, "reset", *mode) == 2
        assert [name.split(".")[0] for name in _asides(store)] == [aside]

    assert _run(tmp_path, "reset") == 0

    store.send(sender="alpha", recipient="beta", kind="question", body="again", meta={"request_id": "q-1"})
    index = json.loads((store.dir / "reset-index.json").read_text(encoding="utf-8"))
    assert [session for session, rids in index.items() if "q-1" in rids] == [old] and index[old]["q-1"] == [asked]


def _listed(store: Store) -> dict:
    index = json.loads((store.dir / "reset-index.json").read_text(encoding="utf-8"))
    return {session: {rid: sorted(ids) for rid, ids in rids.items()} for session, rids in index.items()}


def _on_disk(store: Store) -> dict:
    """What the list has to say: every archived message with a request number, by session."""
    found: dict = {}
    for file in sorted(store.dir.glob("archived/*/messages*/*.json")):
        message = json.loads(file.read_text(encoding="utf-8"))
        rids = found.setdefault(file.parts[-3], {})
        if rid := message["meta"].get("request_id"):
            rids.setdefault(rid, []).append(file.stem)
    return found


def _stop_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: Store, aside: str) -> None:
    """One folder cannot be renamed, and the one renamed just before it cannot go back."""
    stuck, mode = {"state": ("checkpoints", []), "checkpoints": ("sessions", ["--archive"]),
                   "messages": ("state", [])}[aside]
    with monkeypatch.context() as patch:
        _refuse_renames(patch, lambda source, target: source.name == stuck
                        or (source.name.startswith(f"{aside}.reset-") and target.name == aside))
        assert _run(tmp_path, "reset", *mode) == 2
    assert [name.split(".")[0] for name in _asides(store)] == [aside]


def _withdraw(tmp_path: Path, store: Store) -> str:
    sent = store.send(sender="alpha", recipient="beta", kind="task", body="mid", meta={"request_id": "q-mid"}).id
    assert _run(tmp_path, "rescind", "--from", "alpha", "--to-request", "q-mid", "-m", "cancelled") == 0
    return sent


def _repeat(store: Store) -> str:
    """What the sender of the withdrawn number is told."""
    with pytest.raises(ValueError) as refused:
        store.send(sender="alpha", recipient="beta", kind="task", body="again", meta={"request_id": "q-mid"})
    return re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+Z", "<time>", str(refused.value))  # when it was withdrawn


def _finish(tmp_path: Path, store: Store, how: str) -> None:
    if how == "start":
        store.finish_stopped_reset()
    else:
        assert _run(tmp_path, "reset", *(["--archive"] if how == "archive" else [])) == 0
    assert not _asides(store)
    store.send(sender="alpha", recipient="beta", kind="question", body="again", meta={"request_id": "q-1"})


@pytest.mark.parametrize("how", ["reset", "archive", "start"])
@pytest.mark.parametrize("aside", ["state", "checkpoints"])
def test_a_finished_reset_lists_what_was_withdrawn_since_it_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, aside: str, how: str,
) -> None:
    plain, _ = _team(tmp_path / "uninterrupted")
    _withdraw(plain.root, plain)
    assert _run(plain.root, "reset") == 0
    store, _ = _team(tmp_path / "stopped")
    old = store.load_config()["session_id"]
    _stop_reset(store.root, monkeypatch, store, aside)
    _withdraw(store.root, store)

    _finish(store.root, store, how)

    # `q-1` was sent again after the reset: that file is live, not archived
    assert _listed(store)[old] == _on_disk(store)[old] and len(_listed(store)[old]["q-mid"]) == 2
    assert _repeat(store) == _repeat(plain)


@pytest.mark.parametrize("how", ["reset", "start"])
def test_a_finish_with_the_messages_aside_keeps_the_saved_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str,
) -> None:
    store, asked = _team(tmp_path)
    old = store.load_config()["session_id"]
    _stop_reset(tmp_path, monkeypatch, store, "messages")

    _finish(tmp_path, store, how)

    assert _listed(store)[old] == {"q-1": [asked]}


@pytest.mark.parametrize("how", ["reset", "archive", "start"])
@pytest.mark.parametrize("kind", ["task", "task-response"])
def test_a_task_in_the_new_messages_folder_can_be_repeated_or_answered_after_recovery(
    tmp_path: Path, how: str, kind: str,
) -> None:
    store, asked = _team(tmp_path)
    old = store.load_config()["session_id"]
    assert _reset_and_die_at(store, 4, True)  # all four folders moved, just before saving the new session
    assert store.load_config()["session_id"] == old and store.messages_dir.is_dir()
    assert _copies(store, asked) == [f"messages.reset-keep.{old}/{asked}.json"]
    store.send(sender="alpha", recipient="beta", kind="task", body="new", meta={"request_id": "q-new"})

    _finish(tmp_path, store, how)

    if kind == "task":
        store.send(sender="alpha", recipient="beta", kind="task", body="again", meta={"request_id": "q-new"})
    else:
        store.send(sender="beta", recipient="alpha", kind="task-response", body="done",
                   meta={"request_id": "q-new", "status": "done", "verdict": "done"})
    assert _listed(store) == _on_disk(store)


@pytest.mark.parametrize("trouble", ["refused-again", "killed", "stops-twice"])
def test_a_finish_that_is_itself_stopped_keeps_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trouble: str,
) -> None:
    store, _ = _team(tmp_path)
    old = store.load_config()["session_id"]
    _stop_reset(tmp_path, monkeypatch, store, "state")
    _withdraw(tmp_path, store)

    if trouble == "stops-twice":  # the finishing succeeds, and the reset after it stops too
        store.finish_stopped_reset()
        checkpoint.save_checkpoint(store, "alpha", {"agent": "alpha", "session_id": "s"})  # a folder to refuse
        _stop_reset(tmp_path, monkeypatch, store, "state")
    else:
        with monkeypatch.context() as patch:
            if trouble == "refused-again":  # messages goes aside, checkpoints does not, and messages cannot go back
                _refuse_renames(patch, lambda source, target: source.name == "checkpoints"
                                or (source.name.startswith("messages.reset-") and target.name == "messages"))
                with pytest.raises(store_module.ResetRefused):
                    store.finish_stopped_reset()
            else:  # the computer goes off after the list is written, before a folder moves
                real = os.rename

                def off(source, target):
                    if Path(source).parent == store.dir and Path(source).name in store_module._RESET_FOLDERS:
                        raise _Killed
                    return real(source, target)

                patch.setattr(store_module.os, "rename", off)
                with pytest.raises(_Killed):
                    store.finish_stopped_reset()
    _finish(tmp_path, store, "start")

    assert _listed(store)[old] == _on_disk(store)[old] and len(_listed(store)[old]["q-mid"]) == 2
    assert "request q-mid" in _repeat(store) and "<time>" in _repeat(store)


def test_a_file_that_cannot_be_read_at_the_finish_stays_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, asked = _team(tmp_path)
    old = store.load_config()["session_id"]
    _stop_reset(tmp_path, monkeypatch, store, "state")
    (store.messages_dir / f"{asked}.json").write_text("{half", encoding="utf-8")

    store.finish_stopped_reset()

    assert _listed(store)[old] == {"q-1": [asked]}
    with pytest.raises(ValueError, match="Cannot read the archived files of request q-1"):
        store.send(sender="alpha", recipient="beta", kind="question", body="again", meta={"request_id": "q-1"})


def test_a_damaged_list_does_not_stop_the_finishing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _ = _team(tmp_path)
    _stop_reset(tmp_path, monkeypatch, store, "state")
    (store.dir / "reset-index.json").write_text("{half", encoding="utf-8")

    store.finish_stopped_reset()

    assert not _asides(store) and (store.dir / "reset-index.json").read_text(encoding="utf-8") == "{half"
    with pytest.raises(ValueError, match="reset-index.json"):
        store.send(sender="alpha", recipient="beta", kind="question", body="again", meta={"request_id": "q-new"})


@pytest.mark.parametrize("sid", ["missing", "null"])
def test_a_stopped_reset_without_a_session_number_keeps_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sid: str,
) -> None:
    store, asked = _team(tmp_path)
    cfg = store.load_config()
    cfg.pop("session_id")
    if sid == "null":
        cfg["session_id"] = None
    store.config_path.write_text(json.dumps(cfg), encoding="utf-8")
    _stop_reset(tmp_path, monkeypatch, store, "state")

    _finish(tmp_path, store, "reset")

    assert [rids["q-1"] for rids in _listed(store).values() if "q-1" in rids] == [[asked]]
