"""#1329: a failure that concerns every question is waited for, so no question is used up.

A sign-in the provider refuses, and a rate-limit message before the model program starts, ended a checked agent's
program. They now take the wait #1258 has. The card for a question stuck after a failed publishing says what frees it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agenttalk import attention, cli, supervisor
from agenttalk.wrapper import loop, session, usage_park
from agenttalk.wrapper import run as wrap_run
from agenttalk.wrapper.obligations import DispatchRefused
from test_1257_refused_send_checked_seat import _gate, _question, _store
from test_usage_park_loop import T0, Clock, Spawner


def _start(store, drive, gate, *, park: bool = True, generation: str | None = None, clock: Clock | None = None,
           **kwargs) -> None:
    clock = clock or Clock(T0)
    loop.run_loop(store, "beta", drive, commit_gate=gate, clock=clock.now, sleep=clock.sleep, now_iso=clock.iso,
                  max_polls=8, usage_limit_park=park, wrapper_generation=generation, **kwargs)


def _answer(root: Path, action: dict) -> loop.DriveOutcome:
    """The model saves its draft and runs the reply command it was given."""
    Path(action["draft_path"]).write_text("Proceed", encoding="utf-8")
    assert cli.main(["--root", str(root), *action["argv"][3:], "--quiet"]) == 0
    return loop.DriveOutcome(ok=True, bus_action_attempted=True)


def _answers(store, question) -> list[str]:
    return [m.body for m in store.valid_messages()
            if m.sender == "beta" and (m.meta or {}).get("request_id") == question.meta["request_id"]]


SIGN_IN = [{"type": "result", "subtype": "authentication_error", "is_error": True, "api_error_status": 401}]
# Made up, no real sample exists: the shape of the real usage-limit refusals on record, with the number 401.
BARE_401 = [{"type": "result", "subtype": "success", "is_error": True, "api_error_status": 401,
             "result": "made-up refusal text"}]
RATE = ["Error: 429 too many requests, rate limit reached"]
REFUSALS = {"claude sign-in": ("claude", SIGN_IN), "claude bare 401": ("claude", BARE_401),
            "claude early limit": ("claude", RATE), "codex early limit": ("codex", RATE)}


class _Failing(Spawner):
    """The model program prints its lines and ends with an error."""

    def __call__(self, argv, stdin):
        step = self.steps[0]
        if isinstance(step[0], str):
            self.calls += 1
            return step
        return super().__call__(argv, stdin)


def _real_drive(store, kind: str, lines: list, *, park: bool = True):
    provider = _Failing(lines)
    state = session.SessionState(cli=kind, **({"claude_session_id": "s"} if kind == "claude" else {}))
    drive = wrap_run.make_drive(store, "beta", kind, state, [kind], spawn=provider, clock=lambda: 0.0, render=False,
                                heartbeat=lambda: None, usage_limit_park=park, agenttalk_preflight=lambda: None)
    return drive, provider


@pytest.mark.parametrize("refusal", REFUSALS)
def test_a_refusal_about_every_question_is_waited_for_and_then_answered_once(tmp_path, capsys, refusal):
    store = _store(tmp_path)
    store.set_operator_facing("lead")
    question = _question(store)
    gate = _gate(store)
    failing, provider = _real_drive(store, *REFUSALS[refusal])
    working = False
    clock = Clock(T0)
    notifier = cli._dead_letter_notifier(store, "beta")

    def drive(record):
        action = record.get("owed_action")
        if action is None:
            return loop.DriveOutcome(ok=True)
        return _answer(tmp_path, action) if working else failing(record)

    def start():
        _start(store, drive, gate, clock=clock,
               on_escalate=lambda info: notifier(info, disposed=False))

    start()
    capsys.readouterr()
    assert cli.main(["--root", str(tmp_path), "attention"]) == 0
    card = capsys.readouterr().out
    told = [m.body for m in store.valid_messages() if m.sender == "beta" and m.recipient == "lead"]

    assert provider.calls == 1 and gate.delivery_status("q-1", "alpha") is None
    assert len(told) == 1 and told[0].startswith("[provider-wait-parked]")
    signed_out = refusal in ("claude sign-in", "claude bare 401")
    assert ("sign in again" in told[0]) is ("sign in again" in card) is signed_out

    working = True
    clock.sleep(4000)
    start()

    assert _answers(store, question) == ["Proceed"]


@pytest.mark.parametrize("refusal", REFUSALS)
def test_with_waiting_off_the_program_ends_and_the_question_stays(tmp_path, refusal):
    store = _store(tmp_path)
    _question(store)
    gate = _gate(store)
    drive, _ = _real_drive(store, *REFUSALS[refusal], park=False)

    with pytest.raises(DispatchRefused):
        _start(store, drive, gate, park=False)

    assert gate.delivery_status("q-1", "alpha") is None


def _refused_status(subtype: str, status: int) -> dict:
    return {"structured_errors": [{"kind": "result", "subtype": subtype, "api_error_status": status}],
            "started": True}


@pytest.mark.parametrize("sig", [
    _refused_status("permission_error", 403),
    _refused_status("success", 403),
    {"started": True, "terminal": True, "terminal_text": "429 too many requests"},
    {"started": False, "discarded_output_tail": {"lines": [{"text": "getaddrinfo ENOTFOUND"}]}},
    {**_refused_status("authentication_error", 401), "watchdog": {"summary": "killed"}},
    {"started": True, "discarded_output_tail": {"lines": [{"text": "Error: 429 too many requests"}]}},
], ids=["no permission", "a 403 that does not say why", "words of an answer", "offline", "a local cause",
        "a limit message after the start"])
def test_nothing_else_is_taken_for_a_refusal(sig):
    assert wrap_run._stopping_fact(sig, loop.CLASS_INFRA) is None


def test_an_unchecked_message_is_handled_as_before(tmp_path):
    store = _store(tmp_path)
    drive, _ = _real_drive(store, "claude", SIGN_IN)

    assert drive(_question(store).to_dict()).limit_fact is None


@pytest.mark.parametrize("reason,says,not_said", [
    ("operation_infra exhaustion: compliance breaker tripped",
     ["agenttalk commit-gate --for beta reset", "alpha withdraws the question and asks it again under a new request id"],
     "start beta again"),
    ("failed-delivery disposition unavailable: OSError",
     ["Put that right and start beta again, or alpha withdraws the question."], "commit-gate"),
], ids=["after a failed publishing", "another reason"])
def test_the_card_for_a_stuck_question_says_what_frees_it(reason, says, not_said):
    card = attention.stuck_question_items(
        [{"agent": "beta", "request_id": "q-1", "requester": "alpha", "inbound_id": "m-1", "reason": reason}])[0]

    assert all(words in card["recommendation"] for words in says) and not_said not in card["recommendation"]


@pytest.mark.parametrize("kind", usage_park.PARK_KINDS)
def test_the_supervisor_report_names_every_kind_of_wait(kind):
    assert supervisor._usage_limit_park_row({"present": True, "kind": kind})["kind"] == kind
