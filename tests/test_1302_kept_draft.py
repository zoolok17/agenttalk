"""#1302: a saved report is kept when its turn is run again."""

import pytest

from agenttalk import reply_transport
from agenttalk.store import Store
from agenttalk.wrapper import draft_proof, loop, prompt

OLD = "OLD REPORT\n"
EARLY = "EARLY REPLY"


def _draft(store, record):
    return reply_transport.reply_draft_path(store, "beta", record.id)


def _setup(tmp_path, kind="task"):
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    record = store.send(sender="alpha", recipient="beta", kind=kind, body="go", meta={"request_id": "r-1"})
    return store, record


def _serve(store, drive):
    """Run the wrapper, starting it again each time it is stopped."""
    for _ in range(4):
        try:
            loop.run_loop(store, "beta", drive, clock=lambda: 0.0, sleep=lambda _: None, max_polls=4,
                          interruption_redrive_seconds=0.0)
            return
        except KeyboardInterrupt:
            pass
    raise AssertionError("the wrapper never finished")


def _kept(store, record):
    folder = _draft(store, record).parent
    return {p.name[len(record.id):]: p.read_text(encoding="utf-8") for p in folder.glob(record.id + ".*.md")
            if not p.name.endswith(".superseded.md")}


@pytest.mark.parametrize("earlier", [False, True], ids=["no-reply", "earlier-reply"])
@pytest.mark.parametrize("second", ["nothing", "same", "other"])
@pytest.mark.parametrize("cut", ["stopped", "failed"])
@pytest.mark.parametrize("kind", ["task", "question", "message"])
def test_1302_the_first_report_is_kept(tmp_path, monkeypatch, kind, cut, second, earlier):
    store, record = _setup(tmp_path, kind)
    turns = []

    def drive(turn):
        turns.append(turn)
        if len(turns) > 1:
            if second != "nothing":
                _draft(store, record).write_text(OLD if second == "same" else "NEW REPORT\n", encoding="utf-8")
            return loop.DriveOutcome(ok=True)
        if earlier:
            store.send(sender="beta", recipient="alpha", kind="task-response" if kind == "task" else "message",
                       body=EARLY, meta={"request_id": "r-1", "in_reply_to": record.id})
        _draft(store, record).write_text(OLD, encoding="utf-8")
        return loop.DriveOutcome(ok=cut == "stopped", failure_class=None if cut == "stopped" else loop.CLASS_INFRA)

    real = loop._deliver_reply_draft

    def stop_once(*args, **kwargs):
        monkeypatch.setattr(loop, "_deliver_reply_draft", real)
        raise KeyboardInterrupt

    if cut == "stopped":
        monkeypatch.setattr(loop, "_deliver_reply_draft", stop_once)
    _serve(store, drive)

    if earlier and kind != "task" and len(turns) == 1:
        return  # the earlier reply answers a question or message: the turn is never run again
    assert len(turns) == 2
    assert _kept(store, record) == {".earlier.md": OLD}
    path = str(_draft(store, record).with_suffix(".earlier.md"))
    assert turns[1].get("earlier_draft") == path
    assert path in prompt.assemble_turn_prompt(turns[1], rules="", rejoin=None, lessons=None,
                                               sender_is_lead=False, seat="beta")
    sent = [m.body for m in store.valid_messages() if m.sender == "beta" and m.body.strip() != EARLY]
    assert OLD.strip() not in [b.strip() for b in sent] or second == "same"  # nothing is sent by itself
    assert store.cursor("beta") >= record.id


def test_1302_two_kept_reports_do_not_overwrite_each_other(tmp_path):
    store, record = _setup(tmp_path)
    turns = []

    def drive(turn):
        turns.append(turn)
        if len(turns) <= 2:
            _draft(store, record).write_text(f"report {len(turns)}\n", encoding="utf-8")
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA)
        return loop.DriveOutcome(ok=True)

    _serve(store, drive)
    assert _kept(store, record) == {".earlier.md": "report 1\n", ".earlier-2.md": "report 2\n"}
    # each is announced once, to the turn that follows it
    assert [t.get("earlier_draft", "").rsplit(".", 2)[-2:] for t in turns[1:]] == [
        ["earlier", "md"], ["earlier-2", "md"]]


def test_1302_a_second_interrupted_report_does_not_replace_the_first(tmp_path):
    store, record = _setup(tmp_path)
    turns = []

    def drive(turn):
        turns.append(turn)
        if len(turns) <= 2:
            _draft(store, record).write_text(f"report {len(turns)}\n", encoding="utf-8")
            raise KeyboardInterrupt
        return loop.DriveOutcome(ok=True)

    _serve(store, drive)
    assert sorted(_kept(store, record).values()) == ["report 1\n", "report 2\n"]


def test_1302_a_second_watchdog_draft_does_not_replace_the_first(tmp_path):
    store, record = _setup(tmp_path, "question")
    turns = []

    def drive(turn):
        turns.append(turn)
        _draft(store, record).write_text(f"report {len(turns)}\n", encoding="utf-8")
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_AMBIGUOUS, interrupted=True,
                                 interruption_kind="turn_watchdog")

    loop.run_loop(store, "beta", drive, clock=lambda: 0.0, sleep=lambda _: None, max_polls=3, k_poison=0,
                  k_escalate=0, k_interrupted=0, interruption_redrive_seconds=0.0)
    assert len(turns) == 3
    assert _kept(store, record) == {".interrupted.md": "report 2\n", ".interrupted.earlier.md": "report 1\n"}


def test_1302_unproven_bytes_are_kept_but_not_named(tmp_path):
    """#1076: only a turn that ended well proves a draft; anything else is not offered back to the seat."""
    store, record = _setup(tmp_path)
    turns = []

    def drive(turn):
        turns.append(turn)
        if len(turns) == 1:
            _draft(store, record).write_text(OLD, encoding="utf-8")
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_POISON)
        return loop.DriveOutcome(ok=True)

    _serve(store, drive)
    assert _kept(store, record) == {".earlier.md": OLD}
    assert "earlier_draft" not in turns[1]


@pytest.mark.parametrize("delete_refused", [False, True], ids=["delete-allowed", "delete-refused"])
def test_1302_a_refused_rename_never_costs_the_new_answer(tmp_path, monkeypatch, capsys, delete_refused):
    """Keeping the old report is a service. When it cannot be renamed, the turn runs as it did before #1302."""
    store, record = _setup(tmp_path)
    live = _draft(store, record)
    turns = []
    rename, unlink = type(live).rename, type(live).unlink

    def refuse_rename(self, target):
        if self == live:
            raise PermissionError("the disk says no")
        return rename(self, target)

    def refuse_unlink(self, *args, **kwargs):
        if self == live and len(turns) == 1:
            raise PermissionError("the disk says no")
        return unlink(self, *args, **kwargs)

    def drive(turn):
        turns.append(turn)
        if len(turns) == 1:
            live.write_text(OLD, encoding="utf-8")
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA)
        if "reply_draft" in turn:
            live.write_text("NEW ANSWER\n", encoding="utf-8")
        return loop.DriveOutcome(ok=True)

    monkeypatch.setattr(type(live), "rename", refuse_rename)
    if delete_refused:
        monkeypatch.setattr(type(live), "unlink", refuse_unlink)
    _serve(store, drive)

    sent = [m.body.strip() for m in store.valid_messages() if m.sender == "beta"]
    assert OLD.strip() not in sent and "earlier_draft" not in turns[1]
    if delete_refused:
        assert "reply_draft" not in turns[1]                    # as before #1302: the old file is in the way
    else:
        assert sent == ["NEW ANSWER"]
    assert f"could not keep the earlier draft {live}" in capsys.readouterr().err


@pytest.mark.parametrize("cuts", [1, 2], ids=["one-stop", "two-stops"])
def test_1302_a_stop_between_the_rename_and_the_turn_does_not_lose_the_notice(tmp_path, monkeypatch, cuts):
    store, record = _setup(tmp_path)
    turns, stopped = [], []
    real = loop._with_reply_draft

    def stop_after_the_rename(*args):
        decorated = real(*args)
        if _draft(store, record).with_suffix(".earlier.md").is_file() and len(stopped) < cuts:
            stopped.append(1)
            raise KeyboardInterrupt
        return decorated

    def drive(turn):
        turns.append(turn)
        if len(turns) == 1:
            _draft(store, record).write_text(OLD, encoding="utf-8")
            return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA)
        return loop.DriveOutcome(ok=True)

    monkeypatch.setattr(loop, "_with_reply_draft", stop_after_the_rename)
    _serve(store, drive)

    assert len(stopped) == cuts and len(turns) == 2
    assert turns[1].get("earlier_draft") == str(_draft(store, record).with_suffix(".earlier.md"))


def test_1302_the_proof_of_a_kept_report_outlives_another_turns_proof(tmp_path):
    store, record = _setup(tmp_path)
    live = _draft(store, record)
    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_text(OLD, encoding="utf-8")
    digest = reply_transport._draft_hash(live)
    draft_proof.record(store, "beta", {live.name: digest})
    reply_transport.keep_earlier_draft(live)

    other = live.with_name("20260101-000000-000000-AAAA.md")
    other.write_text("another\n", encoding="utf-8")
    draft_proof.record(store, "beta", {other.name: reply_transport._draft_hash(other)})

    assert draft_proof.offerable(store, "beta", live, digest)
