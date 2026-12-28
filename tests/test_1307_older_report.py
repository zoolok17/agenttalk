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
from pathlib import Path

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
