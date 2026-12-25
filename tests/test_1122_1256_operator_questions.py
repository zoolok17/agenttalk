"""#1122 with #1256: several askers and several questions under one request id, answered one question at a time.

The maintainers' decision for the merge: ``--to-id`` names THE QUESTION being answered; any open one is accepted and
the answer is linked to it. From #1122 stay one row per asker, the refusal of a bare request id when several agents
asked, and ``asker=``. After one question is answered, the others stay open and listed: in the sync hint and on the
dashboard. Each case runs through ``relay operator-answer`` and through the dashboard answer box.
"""

from __future__ import annotations

import json
import re
import shlex

import pytest

from agenttalk import cli, intents, web
from agenttalk.store import Store

RID = "esc-1122-1256"


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "liaison"])
    store.set_role("liaison", "lead")
    store.set_operator_facing("liaison")
    return store


def ask(bus, sender, body):
    return bus.send(sender=sender, recipient="liaison", kind="question", subject="Decision", body=body,
                    meta={"request_id": RID, "needs_operator": "true"})  # fmt: skip


def by_relay(bus, question, capsys):
    args = ["relay", "operator-answer", "--from", "liaison", "--to-request", RID, "--to-id", question.id]
    code = cli.main(["--root", str(bus.root), *args, "-m", f"answer to {question.body}", "--quiet"])
    return code, capsys.readouterr().err


def by_dashboard(bus, question, capsys):
    payload = {"to_request": RID, "question_id": question.id, "body": f"answer to {question.body}"}
    queued = bus.write_intent("answer_escalation", payload, origin={"source": "web-console"})
    try:
        plan = intents.build_plan(bus, "liaison", queued)
    except intents.IntentDenied as denied:
        return 2, str(denied)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
    return (0 if summary["applied"] == 1 else 2), json.dumps(summary)


WAYS = {"relay": by_relay, "dashboard": by_dashboard}


def hinted(bus, capsys):
    """The question ids that the sync hints name, one per asker row that still waits for the operator."""
    capsys.readouterr()
    assert cli.main(["--root", str(bus.root), "sync", "--for", "liaison", "--json"]) == 0
    rows = [row for row in json.loads(capsys.readouterr().out)["threads"] if row["request_id"] == RID]
    hints = [row["hint"] for row in rows if "OPERATOR INPUT NEEDED" in (row.get("hint") or "")]
    return sorted(re.search(r"--to-id (\S+)", hint).group(1) for hint in hints)


def listed(bus):
    """The question ids that the dashboard lists as open operator questions."""
    return sorted(row["question_id"] for row in web._web_needs_operator(bus, "liaison"))


CASES = {
    # who asks, in order; then the order in which the questions are answered (indexes into the asked list)
    "one-asker-two-questions": (["alice", "alice"], [0, 1]),
    "one-asker-two-questions-later-first": (["alice", "alice"], [1, 0]),
    "two-askers-one-each": (["alice", "bob"], [1, 0]),
    "two-askers-two-each": (["alice", "bob", "alice", "bob"], [0, 3, 2, 1]),
}


@pytest.mark.parametrize("way", sorted(WAYS))
@pytest.mark.parametrize("case", sorted(CASES))
def test_each_question_is_answered_on_its_own_and_the_others_stay_open_and_listed(bus, capsys, case, way):
    askers, order = CASES[case]
    asked = [ask(bus, sender, f"question {n}") for n, sender in enumerate(askers)]
    open_ = list(asked)

    def earliest_per_asker():
        return sorted(next(q for q in open_ if q.sender == who).id for who in {q.sender for q in open_})

    assert listed(bus) == sorted(q.id for q in open_)
    assert hinted(bus, capsys) == earliest_per_asker()
    for n in order:
        question = asked[n]
        code, said = WAYS[way](bus, question, capsys)
        assert code == 0, said
        answer = bus.valid_messages()[-1]
        assert answer.meta.get("operator_answer") == "true"
        assert (answer.recipient, answer.meta["in_reply_to"]) == (question.sender, question.id)
        open_.remove(question)
        assert listed(bus) == sorted(q.id for q in open_)  # the others stay open, on the dashboard
        assert hinted(bus, capsys) == earliest_per_asker()  # and in the sync hint
    assert WAYS[way](bus, asked[order[0]], capsys)[0] == 2  # an answered question takes no second answer


def test_a_bare_request_id_is_still_refused_while_several_agents_asked(bus, capsys):
    ask(bus, "alice", "question 0")
    ask(bus, "bob", "question 1")
    code = cli.main(["--root", str(bus.root), "relay", "operator-answer", "--from", "liaison", "--to-request", RID,
                     "-m", "which one?", "--quiet"])  # fmt: skip
    assert code == 2 and "agents asked the operator" in capsys.readouterr().err
    assert not any((m.meta or {}).get("operator_answer") for m in bus.valid_messages())


# The maintainers' second decision: a bare request id after the asker asked again stays refused, with three conditions.


def by_bare_number(bus, capsys):
    """``relay operator-answer`` with the request id alone: the exit code, what it said, and the last message."""
    capsys.readouterr()
    code = cli.main(["--root", str(bus.root), "relay", "operator-answer", "--from", "liaison", "--to-request", RID,
                     "-m", "bare answer", "--quiet"])  # fmt: skip
    return code, capsys.readouterr().err, bus.valid_messages()[-1]


def asked_again(bus, capsys):
    """Alice's first question answered by the request id alone, then two more questions of hers: both are open."""
    first = ask(bus, "alice", "question 0")
    assert by_bare_number(bus, capsys)[0] == 0
    return first, [ask(bus, "alice", "question 1"), ask(bus, "alice", "question 2")]


def test_the_refusal_of_a_bare_number_prints_the_complete_command_and_that_command_works(bus, capsys):
    _, (later, last) = asked_again(bus, capsys)
    code, said, newest = by_bare_number(bus, capsys)
    assert code == 2 and newest.id == last.id  # nothing was sent
    commands = [f"agenttalk relay operator-answer --to-request {RID} --to-id {q.id}" for q in (later, last)]
    assert said == (f"agenttalk relay operator-answer: --to-request {RID}: 2 operator questions are open under this "
                    "number, so name the one you answer, in place of the number alone:"
                    + "".join(f"\n  {command}" for command in commands) + "\n")  # fmt: skip
    copied = shlex.split(said.splitlines()[1])  # copied as it stands (#1319)
    assert copied[:3] == ["agenttalk", "relay", "operator-answer"]
    assert cli.main(["--root", str(bus.root), *copied[1:], "--from", "liaison", "-m", "copied", "--quiet"]) == 0
    answer = bus.valid_messages()[-1]
    assert (answer.recipient, answer.meta["in_reply_to"], answer.body) == ("alice", later.id, "copied")
    assert listed(bus) == [last.id]


def by_card(bus, item, capsys):
    """The dashboard answer box of one card: it sends that card's question id."""
    question = next(m for m in bus.valid_messages() if m.id == item["question_id"])
    return by_dashboard(bus, question, capsys)


def by_chat(bus, item, capsys):
    """The lead chat's answer to one of its open decisions: it sends that decision's question id."""
    message, _, problem = web._send_authenticated_lead_chat_answer(
        bus, request_id=item["request_id"], body="chat answer", question_id=item["question_id"]
    )
    return (0, "") if message is not None else (2, json.dumps(problem))


@pytest.mark.parametrize("way", ["card", "chat"])
def test_the_card_and_the_chat_answer_every_question_without_meeting_the_refusal(bus, capsys, monkeypatch, way):
    """The card and the chat name the question for every question they show, so the bare-number refusal is never
    met there, also after the asker asked again."""
    monkeypatch.setattr(bus, "lead_chat_identities", lambda: ("liaison", "alice"))  # the chat shows the lead's asks
    monkeypatch.setattr(bus, "lead_chat_request_id", lambda **kwargs: "chat-id")
    monkeypatch.setattr(bus, "lead_chat_liveness", lambda **kwargs: {"available": True})
    _, open_ = asked_again(bus, capsys)
    assert by_bare_number(bus, capsys)[0] == 2  # the refusal is there to be met
    shown = (web._web_needs_operator(bus, "liaison") if way == "card"
             else web._lead_chat_pending_decisions(bus, "liaison", "alice"))  # fmt: skip
    assert sorted(item["question_id"] for item in shown) == sorted(q.id for q in open_)
    for item in shown:
        code, said = (by_card if way == "card" else by_chat)(bus, item, capsys)
        assert code == 0, said
        answer = bus.valid_messages()[-1]
        assert (answer.recipient, answer.meta["in_reply_to"]) == ("alice", item["question_id"])
    assert listed(bus) == []


def test_a_bare_number_for_the_first_and_only_question_still_works(bus, capsys):
    first = ask(bus, "alice", "question 0")
    code, said, answer = by_bare_number(bus, capsys)
    assert (code, said) == (0, "")
    assert (answer.recipient, answer.meta["in_reply_to"], answer.body) == ("alice", first.id, "bare answer")
    assert listed(bus) == [] and hinted(bus, capsys) == []
