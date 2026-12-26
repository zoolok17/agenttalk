"""#1165: a question stays open until the asked member answers it. A proposal, a question or other new work sent back
under the same request id is not an answer; a message, a note or a typed response with a final status is."""

import pytest

from agenttalk import lead_relay, threads
from agenttalk.store import Store

RID = "q-1165"
SENT_BACK = [("question", None), ("proposal", None), ("review-request", None), ("task", None)]
# Typed responses that promise more: the task was taken on, the review waits for information; or with no status.
NOT_FINAL = [
    ("task-response", "accepted"),
    ("review-result", "needs-info"),
    ("review-result", None),
    ("proposal-response", None),
    ("task-response", None),
]
ANSWERS = [
    ("message", None),
    ("note", None),
    ("review-result", "approved"),
    ("proposal-response", "accepted"),
    ("task-response", "done"),
]


def setup_bus(tmp_path):
    bus = Store(tmp_path)
    bus.init(["alice", "bob", "carol", "dave"])
    return bus


def send(bus, sender, recipient, kind, **meta):
    return bus.send(sender=sender, recipient=recipient, kind=kind, body="x", meta={"request_id": RID, **meta})


def ask(bus, sender, how):
    """One question to carol, or one to carol and dave as a group."""
    group = {"broadcast_id": RID} if how == "group" else {}
    for recipient in ["carol", "dave"] if group else ["carol"]:
        send(bus, sender, recipient, "question", **group)


def states(bus, asker):
    """How carol and the asker see the asker's question, when everything that was sent has been read."""
    messages = bus.valid_messages()
    return [
        row.state
        for seat in ("carol", asker)
        for row in threads.derive_threads(messages, agent=seat, cursor=messages[-1].id)
        if row.request_id == RID and row.opener_sender == asker
    ]


@pytest.fixture(params=["one-asker", "asked-first", "asked-second"])
def asked(request, tmp_path):
    """``ask(how)`` puts alice's question on the bus, alone or beside one of bob."""
    bus = setup_bus(tmp_path)

    def put(how):
        for sender in {"one-asker": ["alice"], "asked-first": ["alice", "bob"]}.get(request.param, ["bob", "alice"]):
            ask(bus, sender, how)
        return bus, request.param != "one-asker"

    return put


@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind, status", SENT_BACK + NOT_FINAL)
def test_what_is_sent_back_does_not_close_the_question(asked, kind, status, how):
    bus, two = asked(how)
    send(bus, "carol", "alice", kind, **({"status": status} if status else {}))
    # one agent asked back by one other: the move is now the asker's, so that the two do not wait for each other
    handed = kind == "question" and how == "direct"
    assert states(bus, "alice") == (["open-outbound", "owed-inbound"] if handed else ["owed-inbound", "open-outbound"])
    assert threads.terminal_responses(bus.valid_messages(), "alice") == {}
    send(bus, "alice", "carol", "message")  # what alice says to it changes nothing, or answers the question asked back
    assert states(bus, "alice") == ["owed-inbound", "open-outbound"]
    answer = send(bus, "carol", "alice", "message")
    if how == "group":
        assert states(bus, "alice") == ["closed", "open-outbound"]  # dave has not answered yet
        answer = send(bus, "dave", "alice", "message")
    assert states(bus, "alice") == ["closed", "closed"]
    assert threads.terminal_responses(bus.valid_messages(), "alice")[RID][1].id == answer.id
    if two:
        assert states(bus, "bob") == ["owed-inbound", "open-outbound"]


def seen_by(bus, asker, cursor):
    """How the asker sees its question when it has read everything up to ``cursor``."""
    return [
        row.state
        for row in threads.derive_threads(bus.valid_messages(), agent=asker, cursor=cursor)
        if row.request_id == RID and row.opener_sender == asker
    ]


@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind, status", SENT_BACK + NOT_FINAL)
def test_the_asker_reads_what_was_sent_back_before_it_waits_again(asked, kind, status, how):
    """What came back is no answer, but until the asker has read it, its line says that something landed (fix round)."""
    bus, _two = asked(how)
    read = bus.valid_messages()[-1].id
    back = send(bus, "carol", "alice", kind, **({"status": status} if status else {}))
    assert seen_by(bus, "alice", read) == ["reply-waiting"]
    # a two-agent question back is for the asker to answer; anything else leaves the asker waiting
    handed = kind == "question" and how == "direct"
    assert seen_by(bus, "alice", back.id) == ["owed-inbound" if handed else "open-outbound"]


@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind", ["question", "proposal"])
def test_sync_tells_the_asker_to_read_what_was_sent_back(tmp_path, capsys, kind, how):
    from agenttalk import cli

    bus = setup_bus(tmp_path)
    ask(bus, "alice", how)
    send(bus, "carol", "alice", kind)
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "sync", "--for", "alice"]) == 0
    assert "a reply landed" in capsys.readouterr().out


@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind, status", ANSWERS)
def test_every_answering_kind_still_closes_the_question(asked, kind, status, how):
    bus, _two = asked(how)
    send(bus, "carol", "alice", kind, **({"status": status} if status else {}))
    if how == "group":
        send(bus, "dave", "alice", "message")
    assert states(bus, "alice") == ["closed", "closed"]


@pytest.mark.parametrize("how", ["direct", "group"])
@pytest.mark.parametrize("kind, status", SENT_BACK + NOT_FINAL)
def test_what_is_sent_after_the_answer_does_not_open_the_question_again(tmp_path, kind, status, how):
    bus = setup_bus(tmp_path)
    ask(bus, "alice", how)
    answer = send(bus, "carol", "alice", "message")
    if how == "group":
        answer = send(bus, "dave", "alice", "message")
    send(bus, "carol", "alice", kind, **({"status": status} if status else {}))
    assert states(bus, "alice") == ["closed", "closed"]
    assert threads.terminal_responses(bus.valid_messages(), "alice")[RID][1].id == answer.id


def test_a_member_who_only_accepted_is_not_counted_beside_real_answers(tmp_path):
    """A group question is complete when everyone answered; before, the acceptance completed it."""
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "group")
    send(bus, "dave", "alice", "message")
    send(bus, "carol", "alice", "task-response", status="accepted")
    messages = bus.valid_messages()
    [row] = threads.derive_threads(messages, agent="alice", cursor=messages[-1].id)
    assert (row.state, row.responded, row.pending) == ("open-outbound", ["dave"], ["carol"])
    done = send(bus, "carol", "alice", "task-response", status="done")
    assert states(bus, "alice") == ["closed", "closed"]
    assert threads.terminal_responses(bus.valid_messages(), "alice")[RID][1].id == done.id


@pytest.mark.parametrize("kind", ["question", "proposal"])
def test_the_lead_owes_no_result_until_the_question_is_answered(tmp_path, kind):
    bus = setup_bus(tmp_path)
    ask(bus, "alice", "direct")
    bus.send(sender="dave", recipient="alice", body="waiting", meta={"waiting_on": RID})
    send(bus, "carol", "alice", kind)
    assert lead_relay.derive(bus.valid_messages(), "alice") == []
    answer = send(bus, "carol", "alice", "message")
    [owed] = lead_relay.derive(bus.valid_messages(), "alice")
    assert (owed.state, owed.result_id, owed.seat) == (lead_relay.OWED, answer.id, "dave")


@pytest.mark.parametrize("kind", ["question", "proposal"])
def test_an_operator_question_stays_pending_when_the_liaison_asks_back(tmp_path, kind):
    bus = setup_bus(tmp_path)
    send(bus, "alice", "carol", "question", needs_operator="true")
    send(bus, "carol", "alice", kind)
    assert [row.operator_state for row in threads.pending_operator_questions(bus, bus.valid_messages())] == ["pending"]
    send(bus, "carol", "alice", "message")
    assert threads.pending_operator_questions(bus, bus.valid_messages()) == []


# ------------------------------------------------- a close by hand that failed closed nothing (fix round 3)


def _group_of_three(root, admitted: bool):
    from test_owed_action_detection import _GroupOfThree  # the gated group question to beta, gamma and lead

    three = _GroupOfThree(root)
    if admitted:
        three.gates["beta"].admit_or_finalize(three.records["beta"])
    return three


def _close(three) -> list[str]:
    return ["--root", str(three.root), "ack", "--for", "beta", "--to-request", "b-back"]


def _close_that_fails_after_its_record(three, monkeypatch) -> None:
    """ack writes the gate's record, then cannot mark the thread closed: it exits 2 and says nothing was closed."""
    from agenttalk import cli

    with monkeypatch.context() as failing:
        failing.setattr(Store, "_write_threadstate", lambda *args: (_ for _ in ()).throw(PermissionError(13, "in use")))
        assert cli.main(_close(three)) == 2
    assert not three.store.thread_closed("beta", "b-back")


@pytest.mark.parametrize("admitted", [False, True], ids=["not-admitted", "admitted"])
def test_a_failed_close_by_hand_does_not_finish_the_turn(tmp_path, monkeypatch, admitted):
    """#1165: the record of a close counts only once the thread is closed. Before, the record of the failed run finished
    beta's turn as closed by hand, although ack had said nothing was closed; the next run of ack does finish it."""
    from agenttalk import cli
    from agenttalk.wrapper.obligations import ResolverState

    three = _group_of_three(tmp_path, admitted)
    _close_that_fails_after_its_record(three, monkeypatch)
    assert three.state("beta") != ResolverState.SATISFIED
    assert cli.main(_close(three)) == 0
    assert three.state("beta") == ResolverState.SATISFIED


@pytest.mark.parametrize("admitted", [False, True], ids=["not-admitted", "admitted"])
def test_after_a_failed_close_by_hand_an_answer_counts_as_with_no_close(tmp_path, monkeypatch, admitted):
    """#1165, the reviewer's case: the close fails, beta answers, beta and gamma finish before any retry. Nothing was
    closed, so the result is the one without any close: beta's turn ends on its own answer, which counts. Before, the
    turn ended on the failed close, and the answer counted only as a message after that close."""
    from test_owed_action_detection import _ledger

    from agenttalk.wrapper.obligations import ResolverState

    seen = {}
    for attempted in (False, True):
        three = _group_of_three(tmp_path / ("attempted" if attempted else "none"), admitted)
        if attempted:
            _close_that_fails_after_its_record(three, monkeypatch)
        inbound = three.records["beta"]["id"]
        sent = three.store.send(
            sender="beta",
            recipient="alpha",
            kind="message",
            body="the answer",
            meta={"request_id": "b-back", "in_reply_to": inbound},
        )
        beta = three.state("beta")
        if beta == ResolverState.SATISFIED:
            three.finalize("beta")
        three.answer("gamma")
        three.finalize("gamma")
        ledger = _ledger(three.gates["beta"])
        turn = (
            ledger["obligations"][ledger["inbound_index"][inbound]]
            if admitted
            else ledger["no_admission_claims"].get(inbound, {})
        )
        seen[attempted] = (three.group()["state"], beta, turn.get("terminal_evidence_id") == sent.id)
    assert seen[True] == seen[False]
    if not admitted:  # an admitted turn is answered through its dispatch, so the plain message finishes only this one
        assert seen[True] == ("policy_satisfied", ResolverState.SATISFIED, True)


def test_a_close_by_hand_run_again_after_the_group_closed_undoes_nothing(tmp_path, monkeypatch):
    """#1165, the reviewer's second case: the group closed on beta's and gamma's answers; ack run again then closes
    beta's thread and leaves the group as it is."""
    from agenttalk import cli

    three = _group_of_three(tmp_path, admitted=False)
    _close_that_fails_after_its_record(three, monkeypatch)
    three.store.send(
        sender="beta",
        recipient="alpha",
        kind="message",
        body="the answer",
        meta={"request_id": "b-back", "in_reply_to": three.records["beta"]["id"]},
    )
    three.finalize("beta")
    three.answer("gamma")
    three.finalize("gamma")
    assert three.group()["state"] == "policy_satisfied"
    assert cli.main(_close(three)) == 0
    assert three.store.thread_closed("beta", "b-back")
    assert three.group()["state"] == "policy_satisfied"


# ------------------------------------ a close by hand whose thread state cannot be read decides nothing (fix round 4)

STATE_DAMAGE = ["torn", "empty", "not-utf8", "locked"]


def _beta_state_damaged(three, damage, monkeypatch):
    """Beta's thread-state file cannot be read whole for a while: half written, emptied, not UTF-8, or held open."""
    from pathlib import Path

    path = three.store.state_dir / "beta.threadstate.json"
    if damage == "locked":
        read_text = Path.read_text

        def refuse(self, *args, **kwargs):
            if self == path:
                raise PermissionError(13, "in use")
            return read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", refuse)
    else:
        path.write_bytes({"torn": b'{"b-back": {"clo', "empty": b"", "not-utf8": b"\xff\xfe"}[damage])


@pytest.mark.parametrize("damage", STATE_DAMAGE)
@pytest.mark.parametrize("admitted", [False, True], ids=["not-admitted", "admitted"])
def test_a_close_by_hand_whose_thread_state_cannot_be_read_finishes_nothing(tmp_path, monkeypatch, admitted, damage):
    """#1165, the reviewer's case: beta says "on it", closes the thread by hand, and then its thread state cannot be
    read whole while beta and gamma finish. That close succeeded, so it must not be read as no close; the turn waits
    until the state can be read, then ends on the close, and "on it" never counts as beta's answer. Before, the
    unreadable state read as an open thread, and the turn ended on "on it" for good."""
    from test_owed_action_detection import _ledger

    from agenttalk import cli
    from agenttalk.wrapper.obligations import GateError, ResolverState, requester_terminal_for

    three = _group_of_three(tmp_path, admitted)
    inbound = three.records["beta"]["id"]
    three.store.send(
        sender="beta",
        recipient="alpha",
        kind="message",
        body="on it",
        meta={"request_id": "b-back", "in_reply_to": inbound},
    )
    assert cli.main(_close(three)) == 0
    path = three.store.state_dir / "beta.threadstate.json"
    whole = path.read_bytes()
    with monkeypatch.context() as patch:
        _beta_state_damaged(three, damage, patch)
        gate, record = three.gates["beta"], three.records["beta"]
        resolution = gate.resolve(record)
        assert resolution.state == ResolverState.INDETERMINATE
        with pytest.raises(GateError):
            gate.finalize(record, resolution, expected_revision=resolution.ledger_revision)
        three.answer("gamma")
        three.finalize("gamma")
        assert three.group()["state"] == "open"
    path.write_bytes(whole)
    three.finalize("beta")
    ledger = _ledger(three.gates["beta"])
    turn = (
        ledger["obligations"][ledger["inbound_index"][inbound]] if admitted else ledger["no_admission_claims"][inbound]
    )
    assert turn["terminal_evidence_id"] == inbound  # ended on the close by hand
    assert three.group()["state"] == "open"
    assert requester_terminal_for(three.store, "b-back", "alpha") is None


@pytest.mark.parametrize("damage", ["torn", "empty", "not-utf8"])
def test_a_thread_state_that_cannot_be_read_still_reads_as_no_scoped_state(tmp_path, damage):
    """Every other reader keeps the old rule: such a file reads as an empty state and never raises (invalid UTF-8 used
    to raise). Only the gate's check of a close by hand tells it apart from an open thread."""
    store = Store(tmp_path)
    store.init(["beta"])
    store.close_thread("beta", "b-back")
    path = store.state_dir / "beta.threadstate.json"
    path.write_bytes({"torn": b'{"b-back": {"clo', "empty": b"", "not-utf8": b"\xff\xfe"}[damage])
    assert store.read_threadstate("beta") == {}
    assert store.thread_closed("beta", "b-back") is False
    assert store.thread_closed_or_unknown("beta", "b-back") is None
    path.unlink()
    assert store.thread_closed_or_unknown("beta", "b-back") is False  # no file is a fresh agent: nothing closed


# ------------------------------------------- a close that waits names the agent and its thread-state file (round 5)

SHOWN_FILE = ".agenttalk/state/beta.threadstate.json"


def test_a_close_that_waits_names_the_agent_and_its_thread_state_file(tmp_path):
    """#1165: while a close by hand cannot be decided, the gate's reason says whose thread state and which file."""
    from agenttalk import cli
    from agenttalk.wrapper.obligations import ResolverState

    three = _group_of_three(tmp_path, admitted=False)
    assert cli.main(_close(three)) == 0
    (three.store.state_dir / "beta.threadstate.json").write_bytes(b'{"b-back": {"clo')
    resolution = three.gates["beta"].resolve(three.records["beta"])
    assert resolution.state == ResolverState.INDETERMINATE
    assert "beta" in resolution.reason and SHOWN_FILE in resolution.reason


@pytest.mark.parametrize("damage", ["torn", "empty", "not-utf8", "healthy"])
def test_doctor_names_a_thread_state_file_that_cannot_be_read_whole(tmp_path, monkeypatch, capsys, damage):
    """#1165: agenttalk doctor gives one line naming the agent and the file, and leaves the file as it is."""
    from agenttalk import cli

    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    store = Store(tmp_path)
    store.init(["alpha", "beta"])
    store.close_thread("beta", "b-back")
    path = store.state_dir / "beta.threadstate.json"
    if damage != "healthy":
        path.write_bytes({"torn": b'{"b-back": {"clo', "empty": b"", "not-utf8": b"\xff\xfe"}[damage])
    before = path.read_bytes()
    cli.main(["--root", str(tmp_path), "doctor"])
    lines = [line for line in capsys.readouterr().out.splitlines() if SHOWN_FILE in line]
    assert path.read_bytes() == before
    if damage == "healthy":
        assert lines == []
    else:
        assert len(lines) == 1 and "beta" in lines[0]


# ------------------------------------------------- a damaged record file of the wrapper (fix round 4)

LEDGER_FILE = ".agenttalk/state/owed-action/ledger.json"
LEDGER_DAMAGE = {"torn": b'{"schema": "owed', "not-an-object": b"[]"}


def _damaged_ledger(tmp_path, damage):
    store = setup_bus(tmp_path)
    send(store, "alice", "carol", "question")
    path = tmp_path / LEDGER_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(LEDGER_DAMAGE[damage])
    return store, path


@pytest.mark.parametrize("damage", LEDGER_DAMAGE)
def test_a_close_by_hand_names_a_damaged_record_file_and_doctor(tmp_path, capsys, damage):
    """Running ack again never helps while the file is damaged: it says so, names the file and points to doctor."""
    from agenttalk import cli

    store, path = _damaged_ledger(tmp_path, damage)
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "ack", "--for", "carol", "--to-request", RID]) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert f"the record file {LEDGER_FILE} is damaged" in err
    assert "nothing was closed" in err and "agenttalk doctor" in err
    assert "Run the same command again" not in err
    assert not store.thread_closed("carol", RID)
    assert path.read_bytes() == LEDGER_DAMAGE[damage]


@pytest.mark.parametrize("damage", LEDGER_DAMAGE)
def test_doctor_names_a_damaged_record_file(tmp_path, monkeypatch, capsys, damage):
    from agenttalk import cli

    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    _store, path = _damaged_ledger(tmp_path, damage)
    capsys.readouterr()
    cli.main(["--root", str(tmp_path), "doctor"])
    [line] = [line for line in capsys.readouterr().out.splitlines() if "wrapped_commit_gate" in line]
    assert line.lstrip().startswith("[warn]") and LEDGER_FILE in line and "damaged" in line
    assert path.read_bytes() == LEDGER_DAMAGE[damage]


def test_a_busy_record_file_still_says_to_run_the_close_again(tmp_path, monkeypatch, capsys):
    from agenttalk import cli
    from agenttalk.wrapper import obligations

    store = setup_bus(tmp_path)
    send(store, "alice", "carol", "question")

    def busy(*args, **kwargs):
        raise obligations.LedgerContended(obligations.LEDGER_REPLAY_CONTENDED)

    monkeypatch.setattr(obligations.DetectionCommitGate, "_load", busy)
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "ack", "--for", "carol", "--to-request", RID]) == 2
    err = capsys.readouterr().err
    assert "Run the same command again" in err and "damaged" not in err


ANCHOR_FILE = ".agenttalk/state/owed-action/epoch-anchor.json"


def _anchor_damage(anchor: bytes, damage: str) -> bytes:
    import json

    if damage == "torn":
        return b'{"store_epo'
    if damage == "not-an-object":
        return b"[]"
    values = json.loads(anchor)
    values["revision"] = "many" if damage == "not-a-number" else values["revision"] + 5  # "ahead": rolled back
    return json.dumps(values).encode()


def _good_ledger_damaged_anchor(tmp_path, capsys, damage):
    """A whole ledger written by a first close by hand, then only its epoch anchor damaged."""
    from agenttalk import cli

    store = setup_bus(tmp_path)
    store.send(sender="alice", recipient="carol", kind="question", body="x", meta={"request_id": "q-first"})
    assert cli.main(["--root", str(tmp_path), "ack", "--for", "carol", "--to-request", "q-first"]) == 0
    send(store, "alice", "carol", "question")
    anchor = tmp_path / ANCHOR_FILE
    ledger_before = (tmp_path / LEDGER_FILE).read_bytes()
    anchor.write_bytes(_anchor_damage(anchor.read_bytes(), damage))
    capsys.readouterr()
    return store, ledger_before


ANCHOR_CASES = ["torn", "not-an-object", "not-a-number", "ahead"]


def _names_the_right_files(text: str, damage: str) -> bool:
    if damage == "ahead":  # both files are whole, but they do not agree
        return f"the record files {LEDGER_FILE} and {ANCHOR_FILE} do not agree" in text
    return f"the record file {ANCHOR_FILE} is damaged" in text and f"{LEDGER_FILE} is damaged" not in text


@pytest.mark.parametrize("damage", ANCHOR_CASES)
def test_a_close_by_hand_names_a_damaged_epoch_anchor_not_the_ledger(tmp_path, capsys, damage):
    from agenttalk import cli

    store, ledger_before = _good_ledger_damaged_anchor(tmp_path, capsys, damage)
    assert cli.main(["--root", str(tmp_path), "ack", "--for", "carol", "--to-request", RID]) == 2
    err = " ".join(capsys.readouterr().err.split())
    assert _names_the_right_files(err, damage), err
    assert "nothing was closed" in err and "agenttalk doctor" in err and "Run the same command again" not in err
    assert not store.thread_closed("carol", RID)
    assert (tmp_path / LEDGER_FILE).read_bytes() == ledger_before


@pytest.mark.parametrize("damage", ANCHOR_CASES)
def test_doctor_names_a_damaged_epoch_anchor_not_the_ledger(tmp_path, monkeypatch, capsys, damage):
    from agenttalk import cli

    monkeypatch.delenv("AGENTTALK_ROOT", raising=False)
    _good_ledger_damaged_anchor(tmp_path, capsys, damage)
    cli.main(["--root", str(tmp_path), "doctor"])
    [line] = [line for line in capsys.readouterr().out.splitlines() if "wrapped_commit_gate" in line]
    assert line.lstrip().startswith("[warn]") and _names_the_right_files(line, damage), line
