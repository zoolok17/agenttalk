"""#1257: a refused reply or send no longer stops an agent whose answers are checked.

The stand-in model runs the real CLI in process, and its turn is classified the way wrap's drive classifies a bus
command (run.classify_bus_execution). A command refused before anything was saved under this turn's operation number
is an ordinary failed turn: it is recorded, the agent gets the existing second (recovery) turn, told which command was
refused and why, and the question stays unread until it is answered or the existing bound gives up on it. A saved
operation, a damaged one and one that may already have landed keep their existing handling. A send that failed for
another reason with nothing saved is an ordinary failed turn too (#1285), only without a refusal to tell of. A turn
with no failed send (a model or provider outage) keeps its existing handling.

The agent is told why with a fixed text per known kind of refusal, never the command's own output: that output can quote
what the agent typed (a malformed --meta value comes back word for word).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path

import pytest

from agenttalk import cli
from agenttalk.store import Store
from agenttalk.wrapper import loop, obligations, run
from agenttalk.wrapper.obligations import (
    DETECTION_GRADE,
    DetectionCommitGate,
    DispatchRefused,
    PolicySnapshot,
    operation_payload_digest,
)

QUESTION = "What is 19 * 21?"
ANSWER = "399"
SECRET = "the-answer-is-399"  # what a careless agent put in a --meta value; the CLI's error quotes it
KIND = {"request": "unknown_request", "recipient": "unknown_recipient", "empty": "empty_body", "meta": "malformed_meta"}


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.init(["alpha", "beta", "lead"])
    store.set_operator_facing("lead")
    return store


def _gate(store: Store, fence: str = "wrapper-1") -> DetectionCommitGate:
    store.write_waiting(
        "beta", {"mode": "wrapper-loop", "wrapper_generation": fence, "wait_token": fence, "pid": os.getpid()}
    )
    policy = PolicySnapshot.from_mapping({"schema_version": 1, "agents": {"beta": {"grade": DETECTION_GRADE}}}, "beta")
    return DetectionCommitGate(store, "beta", policy, fence=fence)


def _question(store: Store):
    return store.send(sender="alpha", recipient="beta", kind="question", body=QUESTION, meta={"request_id": "q-1"})


def _cli(root: Path, args: list[str]) -> tuple[int, str]:
    """Run the real CLI in process, as a model's shell command would, and return its exit code and error text."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        try:
            code = cli.main(["--root", str(root), *args])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 2
    return code, err.getvalue()


def _outcome(args: list[str], code: int, text: str) -> loop.DriveOutcome:
    """What wrap's drive reports for a turn whose only tool call was this agenttalk command."""
    bus = run.classify_bus_execution("agenttalk " + " ".join(args), text, code)
    if bus["kind"] == run.BUS_KIND_OK_OR_NO_SIGNAL:
        return loop.DriveOutcome(ok=True, bus_action_attempted=True)
    return loop.DriveOutcome(
        ok=False,
        failure_class=loop.CLASS_AMBIGUOUS,
        summary=bus["summary"],
        bus_action_attempted=True,
        bus_action_infra=bus["kind"] == run.BUS_KIND_UNKNOWN_FAILURE,
        bus_action_rejected=bus["kind"] == run.BUS_KIND_SEMANTIC_FAILURE,
        # the refusal wrap's drive found in the command's real exit status and output, as its own field
        **({"bus_refusal": bus["refusal"]} if "refusal" in bus else {}),
    )


def _mistake(kind: str, draft: Path, owed: dict | None) -> list[str]:
    """The refused command for one kind of mistake; the draft holds the answer, or nothing for `empty`."""
    draft.write_text("" if kind == "empty" else ANSWER, encoding="utf-8")
    if kind == "request":
        return ["reply", "--from", "beta", "--to-request", "q-typo", "--file", str(draft)]
    if kind == "recipient":
        return ["send", "--from", "beta", "--to", "nobody", "--file", str(draft)]
    bad_meta = ["--meta", SECRET] if kind == "meta" else []
    if owed is not None:  # empty or meta: the exact operation the wrapper gave, with an empty draft or a bad --meta
        return [*owed["argv"][3:], *bad_meta]
    return ["reply", "--from", "beta", "--to-request", "q-1", "--file", str(draft), *bad_meta]


def _correct(draft: Path, owed: dict | None) -> list[str]:
    draft.write_text(ANSWER, encoding="utf-8")
    if owed is not None:
        return list(owed["argv"][3:])
    return ["reply", "--from", "beta", "--to-request", "q-1", "--file", str(draft)]


def _model(root: Path, kind: str, *, correct_on: int | None):
    """A stand-in model: every turn makes the mistake, except turn `correct_on`, which answers correctly."""
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        owed = record.get("owed_action")
        draft = Path(owed["draft_path"]) if owed else root / f"answer-{len(seen)}.txt"
        args = _correct(draft, owed) if len(seen) == correct_on else _mistake(kind, draft, owed)
        code, text = _cli(root, args)
        return _outcome(args, code, text)

    return drive, seen


def _replies(store: Store, inbound_id: str) -> list:
    return [m for m in store.valid_messages() if m.sender == "beta" and (m.meta or {}).get("in_reply_to") == inbound_id]


def _run(store: Store, drive, gate: DetectionCommitGate | None, *, one_shot: bool, max_polls: int = 6) -> int:
    return loop.run_loop(
        store,
        "beta",
        drive,
        commit_gate=gate,
        clock=lambda: 0.0,
        sleep=lambda _delay: None,
        max_polls=max_polls,
        **({"only_request_id": "q-1"} if one_shot else {}),
    )


MISTAKES = ["request", "recipient", "empty", "meta"]
MODES = [pytest.param(False, id="continuous"), pytest.param(True, id="one-shot")]


@pytest.mark.parametrize("kind", MISTAKES)
def test_the_mistakes_are_refused_before_anything_is_saved(tmp_path: Path, kind: str) -> None:
    """The three commands really are refused and classified as wrap classifies them; nothing is published."""
    store = _store(tmp_path)
    _question(store)
    args = _mistake(kind, tmp_path / "draft.txt", None)

    code, text = _cli(tmp_path, args)

    assert code != 0 and text
    assert (SECRET in text) == (kind == "meta")  # the --meta error really quotes what was typed
    assert not (_outcome(args, code, text)).ok
    assert [m.sender for m in store.valid_messages()] == ["alpha"]


@pytest.mark.parametrize("one_shot", MODES)
@pytest.mark.parametrize("kind", MISTAKES)
def test_a_checked_seat_gets_a_second_turn_after_a_refused_command_and_can_correct_it(
    tmp_path: Path, kind: str, one_shot: bool
) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    drive, seen = _model(tmp_path, kind, correct_on=2)

    turns = _run(store, drive, gate, one_shot=one_shot)

    assert len(seen) == 2  # the wrapper did not stop after the first turn
    assert turns == 1
    assert seen[1]["owed_action"]["purpose"] == "recovery"
    told = seen[1]["owed_action"]["previous_attempt_refused"]
    assert told["command"] in {"reply", "send"}
    reason = obligations.REFUSED_WRITE_REASONS[KIND[kind]]
    assert told == {"command": told["command"], "kind": KIND[kind], "reason": reason}
    assert QUESTION not in json.dumps(told) and ANSWER not in json.dumps(told)  # nothing from the message itself
    assert SECRET not in gate.path.read_text(encoding="utf-8")  # nor kept on the record
    assert [m.body for m in _replies(store, inbound.id)] == [ANSWER]
    if not one_shot:  # a run for one request does not move the agent's reading position
        assert store.cursor("beta") == inbound.id
    first = json.loads(gate.path.read_text(encoding="utf-8"))
    rows = next(iter(first["obligations"].values()))["reservations"]
    assert sorted(r["state"] for r in rows.values())[-1] == "uncaptured_infra"  # the failed first turn is recorded
    assert "ACTION_ATTEMPT_INFRA" in [t["transition"] for t in first["transitions"]]


@pytest.mark.parametrize("one_shot", MODES)
@pytest.mark.parametrize("kind", MISTAKES)
def test_a_checked_seat_that_keeps_failing_reaches_the_existing_bound_and_the_question_is_not_lost(
    tmp_path: Path, kind: str, one_shot: bool
) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    drive, seen = _model(tmp_path, kind, correct_on=None)

    _run(store, drive, gate, one_shot=one_shot)

    assert len(seen) == 2  # the existing limit: two paid turns
    assert _replies(store, inbound.id) == []
    status = gate.delivery_status("q-1", "alpha")
    assert status is not None and status["state"] == "delivery_failed"  # given up on in the open, not answered
    assert any(m.id == inbound.id for m in store.valid_messages())


@pytest.mark.parametrize("kind", MISTAKES)
def test_an_unchecked_seat_keeps_its_retry_and_can_correct_it(tmp_path: Path, kind: str) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    drive, seen = _model(tmp_path, kind, correct_on=2)

    _run(store, drive, None, one_shot=False)

    assert len(seen) >= 2
    assert [m.body for m in _replies(store, inbound.id)] == [ANSWER]


def test_after_a_restart_the_new_wrapper_gives_the_second_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    drive, seen = _model(tmp_path, "meta", correct_on=2)
    gate = _gate(store, "wrapper-1")
    _run(store, drive, gate, one_shot=False, max_polls=1)
    assert len(seen) == 1 and _replies(store, inbound.id) == []
    ledger = json.loads(gate.path.read_text(encoding="utf-8"))
    rows = [r for a in ledger["obligations"].values() for r in a["reservations"].values() if "refused" in r]
    assert [r["refused"] for r in rows] == [{"command": "reply", "kind": "malformed_meta"}]  # only these two are kept
    rows[0]["refused"]["reason"] = SECRET  # even text that got onto the record somehow is never shown
    gate.path.write_text(json.dumps(ledger), encoding="utf-8")
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")

    _run(store, drive, _gate(store, "wrapper-2"), one_shot=False)

    assert len(seen) == 2
    assert seen[1]["owed_action"]["previous_attempt_refused"] == {
        "command": "reply",
        "kind": "malformed_meta",
        "reason": obligations.REFUSED_WRITE_REASONS["malformed_meta"],
    }
    assert [m.body for m in _replies(store, inbound.id)] == [ANSWER]


@pytest.mark.parametrize("field", ["command", "kind"])
@pytest.mark.parametrize("damage", [[], {}], ids=["list", "mapping"])
def test_a_damaged_refusal_note_is_dropped_and_the_restart_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, damage
) -> None:
    """A note whose verb or kind is not text (a list, a mapping) is dropped, as master ignores such a field: the
    restart neither stops with an error nor shows the note, and the second turn answers."""
    store = _store(tmp_path)
    inbound = _question(store)
    drive, seen = _model(tmp_path, "meta", correct_on=2)
    gate = _gate(store, "wrapper-1")
    _run(store, drive, gate, one_shot=False, max_polls=1)
    ledger = json.loads(gate.path.read_text(encoding="utf-8"))
    [row] = [r for a in ledger["obligations"].values() for r in a["reservations"].values() if "refused" in r]
    row["refused"][field] = damage
    gate.path.write_text(json.dumps(ledger), encoding="utf-8")
    monkeypatch.setattr("agenttalk.wrapper.obligations._process_liveness", lambda _pid: "dead")

    _run(store, drive, _gate(store, "wrapper-2"), one_shot=False)

    assert len(seen) == 2
    assert "previous_attempt_refused" not in seen[1]["owed_action"]
    assert [m.body for m in _replies(store, inbound.id)] == [ANSWER]


# ------------------------------------------------ what this change must leave alone


def _captured(store: Store, owed: dict, body: str) -> None:
    """Save the operation exactly as the CLI does before it publishes (its marker), without publishing it."""
    draft = Path(owed["draft_path"])
    draft.write_text(body, encoding="utf-8")
    nonce = owed["terminal_operation_nonce"]
    ledger = json.loads((store.state_dir / "owed-action" / "ledger.json").read_text(encoding="utf-8"))
    row = next(r for a in ledger["obligations"].values() for n, r in a["reservations"].items() if n == nonce)
    intent = row["operation_intent"]
    digest = operation_payload_digest(
        operation=intent["operation"],
        body=body,
        kind=intent["kind"],
        recipient=intent["recipient"],
        in_reply_to=intent.get("in_reply_to"),
        request_id=intent.get("request_id"),
        broadcast_id=intent.get("broadcast_id"),
        origin_request_id=intent.get("origin_request_id"),
        origin_inbound_id=intent.get("origin_inbound_id"),
        origin_obligation_key_digest=intent.get("origin_obligation_key_digest"),
        expected_roster_revision=intent.get("expected_roster_revision"),
    )
    store.record_operation_intent(
        sender="beta", operation_nonce=nonce, operation_digest=digest, body=body, operation_intent=intent
    )


INFRA = loop.DriveOutcome(
    ok=False,
    failure_class=loop.CLASS_AMBIGUOUS,
    summary="bus_write_failed_unknown",
    bus_action_attempted=True,
    bus_action_infra=True,
)


def test_a_complete_saved_operation_is_still_sent_by_the_wrapper_without_a_second_model_turn(tmp_path: Path) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        _captured(store, record["owed_action"], ANSWER)
        return INFRA

    _run(store, drive, gate, one_shot=False)

    assert len(seen) == 1
    assert [m.body for m in _replies(store, inbound.id)] == [ANSWER]


def test_a_damaged_saved_operation_stays_blocked_and_is_not_sent(tmp_path: Path) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)

    def drive(record: dict) -> loop.DriveOutcome:
        owed = record["owed_action"]
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        marker = store._operation_intent_path("beta", owed["terminal_operation_nonce"])
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("{ torn", encoding="utf-8")
        return INFRA

    with pytest.raises(DispatchRefused, match="not durably reserved"):
        _run(store, drive, gate, one_shot=False)

    assert _replies(store, inbound.id) == []
    assert store.cursor("beta") != inbound.id


def test_a_saved_operation_whose_draft_went_missing_stays_blocked(tmp_path: Path) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)

    def drive(record: dict) -> loop.DriveOutcome:
        owed = record["owed_action"]
        _captured(store, owed, ANSWER)
        Path(owed["draft_path"]).unlink()
        return INFRA

    with pytest.raises(DispatchRefused, match="not durably reserved"):
        _run(store, drive, gate, one_shot=False)

    assert _replies(store, inbound.id) == []


def test_a_send_that_landed_although_the_turn_failed_is_not_sent_again(tmp_path: Path) -> None:
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        owed = record["owed_action"]
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        assert _cli(tmp_path, list(owed["argv"][3:]))[0] == 0
        Path(owed["draft_path"]).write_text("changed afterwards", encoding="utf-8")
        return INFRA

    _run(store, drive, gate, one_shot=False)

    assert len(seen) == 1
    assert [m.body for m in _replies(store, inbound.id)] == [ANSWER]
    assert store.cursor("beta") == inbound.id


@pytest.mark.parametrize(
    "summary",
    [
        pytest.param("model provider overloaded (status code: 529)", id="provider-outage"),
        pytest.param(
            "bus_write_failed_unknown; command=agenttalk reply --from beta --to-request q-1; exit_status=2; "
            "error=agenttalk reply: empty body (use -m TEXT); remediation=retry",
            id="refusal-text-without-a-bus-write",
        ),
    ],
)
def test_an_infrastructure_failure_without_a_refused_bus_write_keeps_the_old_handling(
    tmp_path: Path, summary: str
) -> None:
    """No bus write was made, so nothing was refused: the turn keeps master's captured-operation handling, which stops
    on the missing operation instead of spending the second turn and failing the delivery (#1285, until #1260)."""
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        return loop.DriveOutcome(ok=False, failure_class=loop.CLASS_INFRA, summary=summary, bus_action_attempted=False)

    with pytest.raises(DispatchRefused):
        _run(store, drive, gate, one_shot=False)

    assert len(seen) == 1
    assert _replies(store, inbound.id) == []
    status = gate.delivery_status("q-1", "alpha")
    assert status is None or status["state"] != "delivery_failed"
    assert store.cursor("beta") < inbound.id  # the question is still waiting
    ledger = json.loads(gate.path.read_text(encoding="utf-8"))
    assert not any("refused" in r for a in ledger["obligations"].values() for r in a["reservations"].values())


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(OSError(28, "No space left on device"), id="disk-full"),
        pytest.param(
            OSError(28, "No space left on device", "agenttalk reply: empty body (use -m TEXT)"),
            id="disk-full-refusal-words",
        ),
        pytest.param(
            OSError(
                28, "No space left on device", "x; exit_status=2; error=agenttalk: --meta expects key=value, got x"
            ),
            id="disk-full-fake-summary-fields",
        ),
    ],
)
def test_an_attempted_bus_write_that_fails_for_an_unknown_reason_passes_no_refusal_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    """The agent ran the right command, but the store could not save it (here: the disk is full, before the operation
    was recorded). Wrap's drive classifies that as an unknown failure, not as a refused command: nothing proves the
    agent made a mistake, so the next turn is told of no refusal, also when the error happens to contain the words of a
    known refusal. Nothing was saved, so it is an ordinary failed turn (#1285)."""
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    seen: list[dict] = []

    def no_space(*_args, **_kwargs):
        raise error

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        owed = record["owed_action"]
        Path(owed["draft_path"]).write_text(ANSWER, encoding="utf-8")
        args = list(owed["argv"][3:])
        with monkeypatch.context() as patched:
            patched.setattr(Store, "send_operation", no_space)
            patched.setattr(Store, "send", no_space)
            code, text = _cli(tmp_path, args)
        assert code != 0 and "No space left on device" in text
        assert not store._operation_intent_path("beta", owed["terminal_operation_nonce"]).exists()
        outcome = _outcome(args, code, text)
        assert outcome.bus_action_infra  # an unknown failure of an attempted bus write
        return outcome

    _run(store, drive, gate, one_shot=False)

    assert len(seen) == 2 and "previous_attempt_refused" not in seen[1]["owed_action"]
    assert _replies(store, inbound.id) == []
    assert gate.delivery_status("q-1", "alpha")["state"] == "delivery_failed"
    assert store.cursor("beta") >= inbound.id
    ledger = json.loads(gate.path.read_text(encoding="utf-8"))
    assert not any("refused" in r for a in ledger["obligations"].values() for r in a["reservations"].values())


FAKE_FIELDS = "; exit_status=2; error=agenttalk: --meta expects key=value, got x; remediation=x"


@pytest.mark.parametrize(
    ("code", "text"),
    [
        pytest.param(1, "agenttalk: --meta expects key=value, got 'x'", id="refusal-text-but-exit-status-1"),
        pytest.param(1, "agenttalk: store unavailable" + FAKE_FIELDS, id="exit-1-with-fake-status-in-the-output"),
        pytest.param(2, "agenttalk: store unavailable" + FAKE_FIELDS, id="exit-2-with-fake-fields-in-the-output"),
        pytest.param(
            2, "warning: slow disk\nagenttalk: --meta expects key=value, got 'x'", id="refusal-not-at-the-start"
        ),
    ],
)
def test_only_the_real_exit_status_and_the_start_of_the_real_output_identify_a_refusal(
    tmp_path: Path, code: int, text: str
) -> None:
    """Wrap's drive knows the command's real exit status and output; the summary it builds from them is plain text
    that the output can imitate. A refusal counts only when the real exit status is 2 and the real output starts with
    the CLI's refusal text, so text inside the output can fake neither."""
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        outcome = _outcome(list(record["owed_action"]["argv"][3:]), code, text)
        assert outcome.bus_action_infra  # an unknown failure of an attempted bus write
        return outcome

    _run(store, drive, gate, one_shot=False)

    assert len(seen) == 2 and "previous_attempt_refused" not in seen[1]["owed_action"]
    assert _replies(store, inbound.id) == []
    assert gate.delivery_status("q-1", "alpha")["state"] == "delivery_failed"
    assert store.cursor("beta") >= inbound.id
    ledger = json.loads(gate.path.read_text(encoding="utf-8"))
    assert not any("refused" in r for a in ledger["obligations"].values() for r in a["reservations"].values())


def _codex_drive(tmp_path: Path, *commands: tuple[int, str]) -> loop.DriveOutcome:
    """Run wrap's real drive on a Codex turn whose tool calls were these reply commands (exit status, output)."""
    from agenttalk.wrapper import session

    items = [
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "exit_code": code,
                "status": "failed",
                "command": "agenttalk reply --from beta --to-request q-1 --file a.txt",
                "aggregated_output": output,
            },
        }
        for code, output in commands
    ]
    stream = [
        json.dumps(o)
        for o in [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "turn.started"},
            *items,
            {"type": "turn.completed"},
        ]
    ]
    drive = run.make_drive(
        _store(tmp_path),
        "beta",
        "codex",
        session.SessionState(cli="codex"),
        ["codex"],
        spawn=lambda _argv, _stdin: stream,
        clock=lambda: 0.0,
        render=False,
    )
    return drive(
        {
            "from": "alpha",
            "kind": "message",
            "body": "x",
            "correlation_id": None,
            "request_id": None,
            "broadcast_id": None,
        }
    )


@pytest.mark.parametrize(
    ("code", "output", "expected"),
    [
        pytest.param(2, "agenttalk: --meta expects key=value, got 'x'\n", "malformed_meta", id="real-refusal"),
        pytest.param(1, "agenttalk: store unavailable" + FAKE_FIELDS, None, id="exit-1-fake-fields"),
        pytest.param(2, "agenttalk: store unavailable" + FAKE_FIELDS, None, id="exit-2-fake-fields"),
    ],
)
def test_wraps_drive_reports_the_refusal_from_the_real_exit_status_and_output(
    tmp_path: Path, code: int, output: str, expected: str | None
) -> None:
    out = _codex_drive(tmp_path, (code, output))

    assert out.ok is False and out.bus_action_attempted and out.bus_action_infra
    assert out.bus_refusal == ({"command": "reply", "kind": expected} if expected else None)


def test_wraps_drive_reports_no_refusal_when_something_else_failed_the_turn(tmp_path: Path) -> None:
    """The refused reply was followed by a command the sandbox denied: the turn failed as a configuration block, so
    it is not a refused write's turn."""
    out = _codex_drive(tmp_path, (2, "agenttalk: --meta expects key=value, got 'x'\n"), (1, "Access is denied"))

    assert out.failure_class == loop.CLASS_CONFIG_BLOCKED
    assert out.bus_refusal is None


def test_a_real_permission_hold_is_still_a_configuration_block_not_a_refused_send(tmp_path: Path) -> None:
    command = "agenttalk reply --from beta --to-request q-1 --file a.txt"
    denied = "Permission denied: the sandbox blocked running python"
    bus = run.classify_bus_execution(command, denied, 126)
    assert bus["kind"] == run.BUS_KIND_CONFIG_BLOCKED  # wrap's drive reports this as a configuration block
    store = _store(tmp_path)
    inbound = _question(store)
    gate = _gate(store)
    seen: list[dict] = []

    def drive(record: dict) -> loop.DriveOutcome:
        seen.append(record)
        return loop.DriveOutcome(
            ok=False, failure_class=loop.CLASS_CONFIG_BLOCKED, summary=bus["summary"], bus_action_attempted=True
        )

    _run(store, drive, gate, one_shot=False)

    ledger = json.loads(gate.path.read_text(encoding="utf-8"))
    rows = [r for a in ledger["obligations"].values() for r in a["reservations"].values()]
    assert rows and not any(r.get("state") == "uncaptured_infra" or "refused" in r for r in rows)
    assert all("previous_attempt_refused" not in r["owed_action"] for r in seen)
    assert _replies(store, inbound.id) == []
