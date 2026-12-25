"""#1314: an agent that is stopped at one question is shown to a person, and only while it is stopped."""
import json
import os

import pytest

from agenttalk import attention as A, cli, web
from agenttalk.wrapper import loop, obligations
from test_1310_blocked_answer import Seat, block, block_for_good, half_saved, refuse_listing, run_cli, start_again


@pytest.fixture
def seat(tmp_path, monkeypatch):
    seat = Seat(tmp_path, monkeypatch)
    policy = tmp_path / "policy.json"
    policy.write_text('{"schema_version":1,"agents":{"beta":{"grade":"detection"}}}', encoding="utf-8")
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(policy))
    return seat


def output(seat, capsys, *args) -> str:
    capsys.readouterr()
    cli.main(["--root", str(seat.root), *args])
    return capsys.readouterr().out


def cards(seat) -> list[dict]:
    items = cli._collect_attention_items(seat.store, for_agent="lead", roster=["alpha", "beta", "lead"])
    return [item for item in items if item["source"] == "stuck_question"]


def gate_status(seat, capsys) -> dict:
    return json.loads(output(seat, capsys, "commit-gate", "--for", "beta", "--json", "status"))


def test_attention_names_the_agent_the_question_the_asker_the_reason_and_the_folder(seat, capsys):
    block(seat)

    text = output(seat, capsys, "attention")

    assert "beta is stopped at question q-1 from alpha" in text
    assert "not proven" in text and "quarantine" in text
    assert "nothing needs the operator" not in text


def test_the_dashboard_and_the_overview_show_the_same_card(seat, capsys):
    block(seat)

    wire = web.build_attention(web.RootDescriptor(seat.store, "team"))["items"]
    card = next(item for item in wire if item["source_label"] == "STOPPED")

    assert (card["agent"], card["severity"]) == ("beta", "high")
    assert "quarantine" in card["detail"]
    assert "beta is stopped at question q-1 from alpha" in " ".join(output(seat, capsys, "overview").split())


def test_one_card_per_question_however_often_the_agent_starts_and_no_message(seat, capsys):
    block_for_good(seat)
    before = [message.id for message in seat.store.valid_messages()]
    first = cards(seat)

    seat.start()
    seat.start()
    seat.patch.undo()

    assert [card["item_id"] for card in cards(seat)] == [card["item_id"] for card in first]
    assert len(first) == 1
    output(seat, capsys, "attention")
    assert [message.id for message in seat.store.valid_messages()] == before


def test_the_card_cannot_be_dismissed(seat, capsys):
    block(seat)

    code = run_cli(seat.root, ["attention", "dismiss", cards(seat)[0]["item_id"], "--from", "lead",
                               "--reason", "seen"])

    assert code != 0
    assert len(cards(seat)) == 1


def test_commit_gate_counts_the_stuck_question(seat, capsys):
    block(seat)

    status = gate_status(seat, capsys)

    assert status["open_obligations"] == 1
    assert [(q["request_id"], q["requester"]) for q in status["stuck_questions"]] == [("q-1", "alpha")]
    other = json.loads(output(seat, capsys, "commit-gate", "--for", "alpha", "--json", "status"))
    assert other["stuck_questions"] == []
    text = output(seat, capsys, "commit-gate", "--for", "beta", "status")
    assert "stopped at question q-1 from alpha" in text and "quarantine" in text


def test_doctor_warns_and_names_the_question(seat, capsys):
    block(seat)

    report = json.loads(output(seat, capsys, "doctor", "--json"))
    check = next(row for row in report["checks"] if row["name"] == "wrapped_commit_gate")

    assert check["status"] == "warn"
    assert "stopped at question q-1 from alpha" in check["details"] and "quarantine" in check["details"]


@pytest.mark.parametrize("release", [
    lambda seat: run_cli(seat.root, ["rescind", "--from", "alpha", "--to-request", "q-1"]),   # withdrawn
    lambda seat: run_cli(seat.root, seat.argv),                                              # answered
], ids=["withdrawn", "answered"])
def test_everything_goes_away_when_the_question_is_released(seat, capsys, release):
    block(seat)

    assert release(seat) == 0
    seat.start()

    assert cards(seat) == []
    status = gate_status(seat, capsys)
    assert (status["open_obligations"], status["stuck_questions"]) == (0, [])


def test_everything_goes_away_when_the_answer_is_reported_as_not_delivered(seat, capsys):
    block_for_good(seat)
    assert len(cards(seat)) == 1

    start_again(seat)

    assert seat.admission()["state"] == "delivery_failed"
    assert cards(seat) == []


def test_a_ledger_that_cannot_be_read_is_said_and_not_shown_as_all_clear(seat, capsys):
    block(seat)
    (seat.store.state_dir / "owed-action" / "ledger.json").write_text("{", encoding="utf-8")

    assert "attention source unavailable: stuck_question" in output(seat, capsys, "attention")


def test_a_store_without_a_ledger_has_no_card(tmp_path, monkeypatch, capsys):
    seat = Seat(tmp_path, monkeypatch)

    assert cards(seat) == []
    assert "nothing needs the operator" in output(seat, capsys, "attention")
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", "")
    assert gate_status(seat, capsys)["stuck_questions"] == []


def test_only_a_blocked_question_that_never_ended_is_stuck():
    def row(state, terminal=None):
        key = {"responder": "beta", "correlation_id": state, "requester": "alpha", "inbound_id": f"m-{state}"}
        return {"key": key, "state": state, "terminal_state": terminal, "blocked_reason": "why"}

    rows = [row("open"), row("finalized", "satisfied"), row("delivery_failed"), row("blocked", "superseded"),
            row("blocked")]

    class NothingRead:
        def cursor(self, agent):
            return ""

    stuck = obligations.stuck_questions({"obligations": dict(enumerate(rows))}, NothingRead())

    assert stuck == [{"agent": "beta", "request_id": "blocked", "requester": "alpha", "inbound_id": "m-blocked",
                      "reason": "why"}]


def postpone(seat, capsys) -> str:
    """The lead postpones the one card; nothing needs attention afterwards."""
    item = cards(seat)[0]["item_id"]
    assert run_cli(seat.root, ["attention", "defer", "--item", item, "--until", "2999-01-01T00:00:00Z",
                               "--reason", "later", "--from", "lead"]) == 0
    assert "nothing needs the operator" in output(seat, capsys, "attention")
    return item


def stopped_cards_on_the_dashboard(seat) -> list[str]:
    wire = web.build_attention(web.RootDescriptor(seat.store, "team"))["items"]
    return [item["title"] for item in wire if item["source_label"] == "STOPPED"]


@pytest.mark.parametrize("asker", ["alpha", "lead"], ids=["same-asker", "another-asker"])
def test_a_postponed_card_does_not_hide_a_new_question_under_the_same_number(seat, capsys, asker):
    block(seat)
    postpone(seat, capsys)
    assert run_cli(seat.root, seat.argv) == 0    # the first question gets its answer
    seat.start()
    assert cards(seat) == []

    seat.store.send(sender=asker, recipient="beta", kind="question", body="Report again?",
                    meta={"request_id": "q-1"})
    seat.start(lambda seat: (half_saved(seat), refuse_listing(seat, seat.store.dir / "quarantine")))
    seat.patch.undo()

    stopped = f"beta is stopped at question q-1 from {asker}"
    assert gate_status(seat, capsys)["open_obligations"] == 1
    assert stopped in output(seat, capsys, "attention")
    assert stopped in " ".join(output(seat, capsys, "overview").split())
    assert stopped_cards_on_the_dashboard(seat) == [stopped]


def test_a_postponed_card_stays_postponed_for_the_same_question_over_new_starts(seat, capsys):
    block_for_good(seat)
    seat.patch.undo()
    item = postpone(seat, capsys)
    seat.patch.setattr(obligations, "_process_liveness", lambda pid: obligations.PROC_DEAD)
    seat.patch.setattr(obligations, "MAX_OPERATION_INFRA_ATTEMPTS", 2)
    refuse_listing(seat, seat.store.dir / "quarantine")    # the obstacle is still there

    seat.start()    # a new program start looks again, tries again, and blocks the same question again
    seat.start()
    seat.patch.undo()

    assert [card["item_id"] for card in cards(seat)] == [item]
    assert "nothing needs the operator" in output(seat, capsys, "attention")
    assert stopped_cards_on_the_dashboard(seat) == []
    assert gate_status(seat, capsys)["open_obligations"] == 1


def test_a_postponed_card_shows_again_when_the_same_question_has_another_reason(seat, capsys):
    block(seat)
    postpone(seat, capsys)
    path = seat.store.state_dir / "owed-action" / "ledger.json"
    ledger = json.loads(path.read_text(encoding="utf-8"))
    next(iter(ledger["obligations"].values()))["blocked_reason"] = "something else is wrong"
    path.write_text(json.dumps(ledger), encoding="utf-8")

    assert "something else is wrong" in output(seat, capsys, "attention")


def test_two_stuck_questions_under_one_number_are_two_cards():
    rows = [{"agent": "beta", "request_id": "q-1", "requester": asker, "inbound_id": message, "reason": "why"}
            for asker, message in (("alpha", "m-1"), ("lead", "m-2"))]

    items = A.stuck_question_items(rows)

    assert len({item["item_id"] for item in items}) == len({item["dedupe_key"] for item in items}) == 2


def test_the_card_goes_once_the_agent_has_moved_past_the_question(seat, capsys, monkeypatch):
    block(seat)
    assert len(cards(seat)) == 1
    monkeypatch.delenv("AGENTTALK_COMMIT_GATE_POLICY", raising=False)

    def run_without_the_gate():
        seat.store.write_waiting("beta", {"mode": "wrapper-loop", "wrapper_generation": "x", "wait_token": "x",
                                          "pid": os.getpid()})
        loop.run_loop(seat.store, "beta", lambda record: loop.DriveOutcome(ok=True), clock=lambda: 0.0,
                      sleep=lambda _seconds: None, max_polls=10)

    run_without_the_gate()

    assert seat.store.cursor("beta") >= seat.question.id
    assert cards(seat) == []
    assert "stopped at question" not in output(seat, capsys, "doctor")
    monkeypatch.setenv("AGENTTALK_COMMIT_GATE_POLICY", str(seat.root / "policy.json"))
    assert gate_status(seat, capsys)["stuck_questions"] == []
    before = [message.id for message in seat.store.valid_messages()]
    seat.start(lambda seat: pytest.fail("the model was called for a question already handled"))
    assert cards(seat) == []
    assert [message.id for message in seat.store.valid_messages()] == before


def test_one_damaged_position_file_hides_no_card(seat, capsys, monkeypatch):
    block(seat)
    real = obligations.DetectionCommitGate._load

    def with_a_second_stopped_agent(gate, *args, **kwargs):
        ledger = real(gate, *args, **kwargs)
        (row,) = ledger["obligations"].values()
        key = {**row["key"], "responder": "alpha", "requester": "lead", "correlation_id": "q-2"}
        ledger["obligations"]["second"] = {**row, "key": key}
        return ledger

    monkeypatch.setattr(obligations.DetectionCommitGate, "_load", with_a_second_stopped_agent)
    commands = (["doctor"], ["commit-gate", "--for", "alpha", "status"], ["commit-gate", "--for", "beta", "status"])
    before = [run_cli(seat.root, command) for command in commands]

    (seat.store.state_dir / "beta.cursor").write_bytes(b"\xff\xfe not text")

    assert sorted(card["title"] for card in cards(seat)) == [
        "alpha is stopped at question q-2 from lead", "beta is stopped at question q-1 from alpha"]
    assert [run_cli(seat.root, command) for command in commands] == before
    assert "stopped at question q-1" in output(seat, capsys, "doctor")
