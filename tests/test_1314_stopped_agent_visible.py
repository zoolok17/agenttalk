"""#1314: an agent that is stopped at one question is shown to a person, and only while it is stopped."""
import json

import pytest

from agenttalk import cli, web
from agenttalk.wrapper import obligations
from test_1310_blocked_answer import Seat, block, block_for_good, run_cli, start_again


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
        key = {"responder": "beta", "correlation_id": state, "requester": "alpha"}
        return {"key": key, "state": state, "terminal_state": terminal, "blocked_reason": "why"}

    rows = [row("open"), row("finalized", "satisfied"), row("delivery_failed"), row("blocked", "superseded"),
            row("blocked")]

    stuck = obligations.stuck_questions({"obligations": dict(enumerate(rows))})

    assert stuck == [{"agent": "beta", "request_id": "blocked", "requester": "alpha", "reason": "why"}]
