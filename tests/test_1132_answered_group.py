"""A direct question must not disappear behind an answered group question."""

import pytest

from agenttalk.store import AnsweredGroupQuestionRefused
from test_1122_question_senders import RID, broadcast, rows, run, setup_bus


def overview(bus, seat):
    return [{key: value for key, value in row.to_dict().items() if key != "age_seconds"} for row in rows(bus, seat)]


@pytest.mark.parametrize("na", [False, True], ids=["answered", "not-applicable"])
def test_answered_member_cannot_be_asked_directly(tmp_path, capsys, na):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    args = ["reply", "--from", "carol", "--to-request", RID, "-m", "answer"]
    if na:
        args.append("--na")
    assert run(bus, *args) == 0
    before_files = sorted(path.name for path in bus.messages_dir.iterdir())
    before_rows = {seat: overview(bus, seat) for seat in ("alice", "carol")}
    assert run(bus, "send", "--from", "alice", "--to", "carol", "--kind", "question",
               "--meta", f"request_id={RID}", "-m", "Another question") == 3
    assert "nothing was published" in capsys.readouterr().err
    assert sorted(path.name for path in bus.messages_dir.iterdir()) == before_files
    assert {seat: overview(bus, seat) for seat in before_rows} == before_rows


def ask(bus, sender="alice", recipient="carol", rid=RID):
    return run(bus, "send", "--from", sender, "--to", recipient, "--kind", "question",
               "--meta", f"request_id={rid}", "-m", "Another question")


def answer(bus, member="carol"):
    return run(bus, "reply", "--from", member, "--to-request", RID, "-m", "answer")


def test_unanswered_member_and_different_asker_are_allowed(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert answer(bus, "bob") == 0
    assert ask(bus) == 0
    assert ask(bus, sender="bob") == 0


def test_asking_back_and_a_new_number_are_allowed(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert answer(bus) == 0
    assert ask(bus, sender="carol", recipient="alice") == 0
    assert ask(bus, rid="q-new") == 0


def test_repeated_group_question_can_reopen_it(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert answer(bus) == 0
    broadcast(bus, "alice")
    assert ask(bus) == 0


def test_escalation_respects_the_same_refusal(tmp_path, capsys):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert answer(bus) == 0
    args = ["escalate", "--from", "alice", "--to", "carol", "--meta", f"request_id={RID}", "-m", "Decide"]
    before = sorted(path.name for path in bus.messages_dir.iterdir())
    assert run(bus, *args) == 3
    assert "new request id" in capsys.readouterr().err
    assert sorted(path.name for path in bus.messages_dir.iterdir()) == before
    args[6] = "request_id=q-new"
    assert run(bus, *args) == 0


def test_wrapper_operation_respects_the_same_refusal(tmp_path):
    bus = setup_bus(tmp_path)
    broadcast(bus, "alice")
    assert answer(bus) == 0

    def operation(rid):
        meta = {"request_id": rid}
        intent = bus._operation_intent_identity(operation="terminal", kind="question", recipient="carol", meta=meta)
        digest = bus._operation_digest_for_intent(intent, "Another question")
        return bus.send_operation(sender="alice", recipient="carol", body="Another question", kind="question",
                                  meta=meta, operation_nonce=("a" if rid == RID else "b") * 32,
                                  operation_digest=digest)

    before = sorted(path.name for path in bus.messages_dir.iterdir())
    with pytest.raises(AnsweredGroupQuestionRefused, match="new request id"):
        operation(RID)
    assert sorted(path.name for path in bus.messages_dir.iterdir()) == before
    assert operation("q-new")[1]
