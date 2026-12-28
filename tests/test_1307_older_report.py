"""#1307: the next try of a checked question never writes over the only copy of an earlier report.

A try that meets the usage allowance is set back and run again under the same reservation, so with the same report
file. A copy of the report is put aside first and the file stays, so that try can still send it; when no copy can be
made, the new try gets another file name. The notice "not delivered" names every report once.

Every case runs twice: with the gate the #1258 tests build, and with the one `agenttalk wrap` builds
(`DetectionCommitGate.from_environment`, the checking rule read from a file).
"""

from __future__ import annotations

import json
import os
import posixpath
from pathlib import Path
from types import SimpleNamespace

import pytest

from agenttalk import cli, reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import obligations
import test_1258_allowance_stop_waits as allowance
from test_1258_allowance_stop_waits import (
    ANSWER,
    SEAT,
    Model,
    Steps,
    T0,
    _earlier_wrappers_are_gone,  # noqa: F401 - the fixture: a restart finds the earlier wrapper gone
    _question,
    _store,
    claude_limit,
    replies,
    serve,
)
from test_usage_park_loop import Crash, Stream


class Writer(Model):
    """More steps. ``report``: write a finished report and meet the limit. ``repeat``: write the first report's text
    again and end without sending. ``big``: write a report over the size bound and meet the limit. ``inline``: send
    the answer with ``-m``, not from the file."""

    def spawn(self, argv, stdin):
        owed = self.current.get("owed_action")
        step = self.steps[min(len(self.turns), len(self.steps) - 1)]
        if owed is None or step not in ("report", "repeat", "big", "inline"):
            return super().spawn(argv, stdin)
        self.turns.append(owed)
        draft, args, sent = Path(owed["draft_path"]), list(owed["argv"][3:]), []
        if step == "report":
            draft.write_bytes(f"report {len(self.turns)}".encode())
        elif step == "repeat":
            draft.write_bytes(b"report 1")
        elif step == "big":
            draft.write_bytes(BIG)
        else:
            at = args.index("--file")
            args[at:at + 2] = ["-m", ANSWER]
            code, text = allowance._cli(self.root, args)
            assert code == 0, text
            sent = self._ran(args, code)
        return Stream(json.dumps(e) for e in self._ended(sent, limited=step in ("report", "big")))

    def _ended(self, items, *, limited):
        if limited and self.provider == "claude":  # every stop states a reset half an hour after the last one
            self.limit = claude_limit(T0 + 1800 * len(self.turns))
        return super()._ended(items, limited=limited)


BIG = b"x" * (1024 * 1024 + 1)


def _reports(store: Store) -> list[str]:
    """The text of every file in the agent's report folder."""
    return sorted(p.read_text(encoding="utf-8") for p in (store.state_dir / "owed-action" / "drafts").rglob("*.*"))


def _served(tmp_path: Path, provider: str, *steps) -> tuple[Store, Writer, str]:
    store = _store(tmp_path)
    inbound = _question(store)
    model = Writer(tmp_path, provider, *steps)
    serve(store, model, Steps(T0), "wrapper-1", polls=60)
    return store, model, inbound.id


@pytest.fixture(autouse=True, params=["given-gate", "wrap-gate"])
def gate(request, tmp_path, monkeypatch):
    if request.param == "given-gate":
        return

    def as_wrap_does(store: Store, fence: str):
        store.write_waiting(SEAT, {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence,
                                   "pid": os.getpid()})
        return obligations.DetectionCommitGate.from_environment(store, SEAT, fence=fence)

    policy = tmp_path / "policy.json"
    rule = {"schema_version": 1, "agents": {SEAT: {"grade": obligations.DETECTION_GRADE}}}
    policy.write_text(json.dumps(rule), encoding="utf-8")
    monkeypatch.setenv(obligations.POLICY_ENV, str(policy))
    monkeypatch.setattr(allowance, "_gate", as_wrap_does)


def _no_copy(monkeypatch, fault: str) -> None:
    """The report cannot be copied: another program holds it, or the disk is full half-way through the copy."""
    if fault == "file-held":
        real = reply_transport._read_bounded_regular

        def held(path, limit):
            raw = real(path, limit)
            return None if path.parent.parent.name == "drafts" and (raw or b"").startswith(b"report") else raw

        monkeypatch.setattr(reply_transport, "_read_bounded_regular", held)
    elif fault == "disk-full":
        class Failing:
            def __init__(self, target, mode):
                self.file = open(target, mode)  # noqa: SIM115

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self.file.close()

            def write(self, data):
                self.file.write(data[:3])
                raise OSError(28, "No space left on device")

        monkeypatch.setattr(obligations, "open", Failing, raising=False)


FAULT = pytest.mark.parametrize("fault", ["copied", "file-held", "disk-full"])
PROVIDER = pytest.mark.parametrize("provider", ["codex", "claude"])


@FAULT
@PROVIDER
def test_the_older_reports_stay_and_the_answer_goes_out_once(tmp_path, monkeypatch, provider, fault):
    _no_copy(monkeypatch, fault)

    store, model, inbound = _served(tmp_path, provider, "report", "report", "answer")

    assert len(model.turns) == 3
    assert replies(store, inbound) == [ANSWER]
    assert _reports(store) == ["report 1", "report 2"]  # the sent file goes, the older reports stay


@FAULT
@PROVIDER
def test_the_notice_names_the_older_reports(tmp_path, monkeypatch, capsys, provider, fault):
    _no_copy(monkeypatch, fault)

    store, model, inbound = _served(tmp_path, provider, "report", "report", "nothing")

    assert replies(store, inbound) == []
    copies = ["report 2"] if fault == "copied" else []  # report 2 is there as itself and as a copy
    assert _reports(store) == sorted(["report 1", "report 2", *copies])
    capsys.readouterr()
    code = cli.main(["--root", str(tmp_path), "wait", "--for", "alpha", "--to-request", "q-1", "--timeout", "1"])
    notice = capsys.readouterr().out
    named = [Path(line.removeprefix("Kept report: ")) for line in notice.splitlines() if line.startswith("Kept ")]
    assert code == 4 and sorted(p.read_text(encoding="utf-8") for p in named) == ["report 1", "report 2"]
    assert Path(model.turns[1]["draft_path"]) in named  # report 2 by its original, not by its copy


@PROVIDER
def test_a_try_that_wrote_nothing_leaves_the_next_one_the_same_file(tmp_path, provider):
    store, model, inbound = _served(tmp_path, provider, "limit", "answer")

    assert model.turns[0]["draft_path"] == model.turns[1]["draft_path"]
    assert replies(store, inbound) == [ANSWER] and _reports(store) == []


@PROVIDER
def test_a_report_that_is_sent_later_goes_out_once_and_its_copy_stays(tmp_path, provider):
    store, model, inbound = _served(tmp_path, provider, "report", "send")

    assert len(model.turns) == 2 and replies(store, inbound) == ["report 1"] and _reports(store) == ["report 1"]


@PROVIDER
def test_repeated_stops_with_nothing_new_make_one_copy(tmp_path, provider):
    store, model, inbound = _served(tmp_path, provider, "report", "limit", "limit", "answer")

    assert len(model.turns) == 4 and replies(store, inbound) == [ANSWER]
    assert _reports(store) == ["report 1"]


def _named(tmp_path: Path, capsys) -> list[Path]:
    capsys.readouterr()
    cli.main(["--root", str(tmp_path), "wait", "--for", "alpha", "--to-request", "q-1", "--timeout", "1"])
    lines = capsys.readouterr().out.splitlines()
    return [Path(line.removeprefix("Kept report: ")) for line in lines if line.startswith("Kept report: ")]


@PROVIDER
def test_an_older_report_survives_an_answer_with_another_text(tmp_path, provider):
    store, model, inbound = _served(tmp_path, provider, "report", "inline")

    assert replies(store, inbound) == [ANSWER]
    assert _reports(store) == ["report 1"]  # the copy; the file goes with the answer, as on the base


@PROVIDER
def test_a_crash_half_way_through_the_copy_leaves_no_part_report(tmp_path, monkeypatch, capsys, provider):
    store = _store(tmp_path)
    _question(store)
    model, clock = Writer(tmp_path, provider, "report", "nothing"), Steps(T0)

    class Dies:
        def __init__(self, target, mode):
            self.file = open(target, mode)  # noqa: SIM115

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.file.close()

        def write(self, data):
            self.file.write(data[:3])
            self.file.flush()
            raise Crash("the wrapper died during the copy")

    with monkeypatch.context() as patched:
        patched.setattr(obligations, "open", Dies, raising=False)
        with pytest.raises(Crash):
            serve(store, model, clock, "wrapper-1", polls=60)
    serve(store, model, clock, "wrapper-2", polls=60)

    assert [p.read_text(encoding="utf-8") for p in _named(tmp_path, capsys)] == ["report 1"]


@PROVIDER
def test_an_original_of_a_later_try_is_named_before_an_earlier_copy(tmp_path, capsys, provider):
    store, model, inbound = _served(tmp_path, provider, "report", "report", "nothing", "repeat")

    named = _named(tmp_path, capsys)

    assert sorted(p.read_text(encoding="utf-8") for p in named) == ["report 1", "report 2"]
    assert Path(model.turns[-1]["draft_path"]) in named


@PROVIDER
def test_a_report_over_the_size_bound_is_not_copied_and_stays(tmp_path, capsys, provider):
    store, model, inbound = _served(tmp_path, provider, "big", "nothing")

    drafts = list((store.state_dir / "owed-action" / "drafts" / SEAT).iterdir())
    assert [p.read_bytes() == BIG for p in drafts] == [True]
    assert model.turns[0]["draft_path"] != model.turns[1]["draft_path"]
    assert _named(tmp_path, capsys) == drafts


@PROVIDER
def test_the_copy_stays_when_an_earlier_number_answers_late(tmp_path, monkeypatch, provider):
    """Try A ends without sending, try B writes a report and is stopped, then A's answer goes out."""
    save = Store._record_operation_intent_locked

    def disk_fills_after_the_save(*args, **kwargs):
        save(*args, **kwargs)
        raise OSError(28, "No space left on device")

    class LateAnswer(Writer):
        def spawn(self, argv, stdin):
            owed = self.current.get("owed_action")
            if owed is None or len(self.turns) != 2:
                return super().spawn(argv, stdin)
            self.turns.append(owed)
            with monkeypatch.context() as patched:  # B's send is prepared and not published
                patched.setattr(Store, "_record_operation_intent_locked", disk_fills_after_the_save)
                assert allowance._cli(self.root, list(owed["argv"][3:]))[0] != 0
            first = self.turns[0]
            Path(first["draft_path"]).write_bytes(b"first answer")
            assert allowance._cli(self.root, list(first["argv"][3:]))[0] == 0
            return Stream(json.dumps(e) for e in self._ended([], limited=False))

    store = _store(tmp_path)
    inbound = _question(store)
    model = LateAnswer(tmp_path, provider, "nothing", "report", "late")
    serve(store, model, Steps(T0), "wrapper-1", polls=25)

    assert replies(store, inbound.id) == ["first answer"]
    assert "report 2" in _reports(store)


@PROVIDER
def test_a_failed_look_at_the_report_does_not_let_the_next_try_write_over_it(tmp_path, monkeypatch, provider):
    put_aside = obligations.DetectionCommitGate._put_report_aside
    failed = []

    def look_fails_once(self, row):
        look = os.lstat

        def lookup(path, *args, **kwargs):
            if not failed and str(path) == row["draft_path"]:
                failed.append(path)
                raise OSError(5, "Input/output error")
            return look(path, *args, **kwargs)

        with monkeypatch.context() as patched:  # on Windows, `lexists` does not go through `lstat`
            patched.setattr(os.path, "lexists", posixpath.lexists)
            patched.setattr(os, "lstat", lookup)
            return put_aside(self, row)

    monkeypatch.setattr(obligations.DetectionCommitGate, "_put_report_aside", look_fails_once)
    store, model, inbound = _served(tmp_path, provider, "report", "answer")

    assert failed and replies(store, inbound) == [ANSWER]
    assert "report 1" in _reports(store)


@pytest.mark.parametrize("taken", ["temporary", "final"])
def test_a_copy_never_writes_over_or_removes_a_file_it_did_not_make(tmp_path, monkeypatch, taken):
    draft = tmp_path / "x.txt"
    draft.write_bytes(b"second")
    earlier = draft.with_suffix(".earlier-00000000.md")
    earlier.write_bytes(b"first")
    part = tmp_path / ".x.txt.00000000.part"
    if taken == "temporary":  # the copy would go through a second name of the earlier report
        os.link(earlier, part)
        earlier = earlier.rename(tmp_path / "x.earlier.md")
    monkeypatch.setattr(obligations.uuid, "uuid4", lambda: SimpleNamespace(hex="0" * 32))
    row = {"draft_path": str(draft)}

    assert obligations.DetectionCommitGate._put_report_aside(None, row)  # no copy: the try gets another file

    assert earlier.read_bytes() == b"first" and draft.read_bytes() == b"second"
    assert part.is_file() == (taken == "temporary")


def test_a_new_name_needs_no_look_at_the_folder(tmp_path, monkeypatch):
    draft = tmp_path / "x.txt"
    draft.write_bytes(b"second")
    older = {draft.with_suffix(".earlier.md"): b"first", draft.with_name("x-2.txt"): b"third"}
    for path, text in older.items():
        path.write_bytes(text)
    monkeypatch.setattr(os.path, "lexists", lambda _: False)  # as after a look that failed

    obligations.DetectionCommitGate._put_report_aside(None, {"draft_path": str(draft)})
    assert b"second" in [p.read_bytes() for p in tmp_path.glob("x.earlier-*.md")]
    draft.write_bytes(BIG)  # no copy can be made, so the try gets another file
    row = {"draft_path": str(draft)}
    assert obligations.DetectionCommitGate._put_report_aside(None, row)

    assert not Path(row["draft_path"]).exists()
    assert {path: path.read_bytes() for path in older} == older


@pytest.mark.parametrize("nonce", ["a" * 32, "-" + "a" * 31])    # both are accepted as the number of a try
def test_a_later_name_is_no_longer_than_the_second_one(tmp_path, monkeypatch, nonce):
    """No hard links on this disk: each stop needs another file, and its name must stay one that Windows takes."""
    draft = tmp_path / ("20261228-000000-000000-ab-d." + nonce + ".txt")
    draft.write_bytes(b"report 0")
    row = {"draft_path": str(draft)}
    monkeypatch.setattr(os, "link", lambda *_a, **_k: (_ for _ in ()).throw(OSError(95, "no hard links")))
    names = []
    for number in range(1, 26):
        assert obligations.DetectionCommitGate._put_report_aside(None, row)
        names.append(Path(row["draft_path"]).name)
        Path(row["draft_path"]).write_bytes(b"report %d" % number)
    assert {len(name) for name in names} == {len(draft.name) + 9} and len(set(names)) == 25, names
    assert all(name.startswith(draft.stem + "-") for name in names)    # the notice finds them by this beginning
