"""#1122 with #1256: several askers and several questions under one request id, answered one question at a time.

The maintainers' decision for the merge: ``--to-id`` names THE QUESTION being answered; any open one is accepted and
the answer is linked to it. From #1122 stay one row per asker, the refusal of a bare request id when several agents
asked, and ``asker=``. After one question is answered, the others stay open and listed: in the sync hint and on the
dashboard. Each case runs through ``relay operator-answer`` and through the dashboard answer box.
"""

from __future__ import annotations

import json
import re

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
