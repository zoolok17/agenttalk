"""#1234: a question is asked back only when its sender received the asker's own question before; an operator question
answered through a clarification has no card left."""

import json

import pytest

from agenttalk import attention, cli, threads
from agenttalk.store import Store

RID = "q-reused"


def run(store, *args):
    return cli.main(["--root", str(store.root), *args])


def ask(store, sender, recipient, body="question", **meta):
    return store.send(sender=sender, recipient=recipient, kind="question", body=body, meta={"request_id": RID, **meta})


def rows(store, agent):
    return sorted(
        (t.opener_sender, t.state)
        for t in threads.derive_threads(store.valid_messages(), agent=agent, cursor="\uffff")
        if t.request_id == RID
    )


# --- the issue's story: Carol asks Dave, Alice asks Carol, under one number -------------------------------------------


@pytest.mark.parametrize("carol_first", [True, False], ids=["carol-asks-first", "alice-asks-first"])
def test_another_askers_question_is_not_a_question_asked_back(tmp_path, capsys, carol_first):
    """Alice never received Carol's question, so hers is a new question that Carol owes, in either order."""
    store = Store(tmp_path)
    store.init(["alice", "carol", "dave"])
    for sender, recipient in [("carol", "dave"), ("alice", "carol")][:: 1 if carol_first else -1]:
        ask(store, sender, recipient)
    assert rows(store, "carol") == [("alice", "owed-inbound"), ("carol", "open-outbound")]
    assert rows(store, "alice") == [("alice", "open-outbound")]
    capsys.readouterr()
    assert run(store, "sync", "--for", "carol", "--json") == 0
    synced = [(r["peer"], r["state"]) for r in json.loads(capsys.readouterr().out)["threads"] if r["request_id"] == RID]
    assert sorted(synced) == [("alice", "owed-inbound"), ("dave", "open-outbound")]
    # Carol withdraws her own question: Alice's is still waiting, and nothing tells Alice it has an answer
    assert run(store, "rescind", "--from", "carol", "--to-request", RID, "-m", "withdrawn", "--quiet") == 0
    assert rows(store, "carol") == [("alice", "owed-inbound"), ("carol", "closed-superseded")]
    assert RID not in threads.terminal_responses(store.valid_messages(), "alice")
    capsys.readouterr()
    assert run(store, "check", "--for", "alice", "--to-request", RID, "--json") == 0
    assert json.loads(capsys.readouterr().out)["state"] == "current"
    # Carol answers Alice: only then is Alice's question finished
    assert run(store, "reply", "--from", "carol", "--to-request", RID, "-m", "answer", "--quiet") == 0
    assert store.valid_messages()[-1].recipient == "alice"
    assert RID in threads.terminal_responses(store.valid_messages(), "alice")


def test_a_real_question_asked_back_stays_in_the_earlier_exchange_beside_another_asker(tmp_path):
    """Three agents: Dave received Carol's question, so his question to Carol is asked back and stays in Carol's
    exchange; Alice did not, so hers is new."""
    store = Store(tmp_path)
    store.init(["alice", "carol", "dave"])
    ask(store, "carol", "dave")
    ask(store, "dave", "carol", "which one?")
    ask(store, "alice", "carol")
    assert [s for s, _ in rows(store, "carol")] == ["alice", "carol"]
    assert ("alice", "owed-inbound") in rows(store, "carol")
    assert [s for s, _ in rows(store, "dave")] == ["carol"]
    assert rows(store, "alice") == [("alice", "open-outbound")]


# --- one asker: the same as ca4806f8 ----------------------------------------------------------------------------------
# Alice asks Bob: d is a direct question, g a group question to Bob and Carol, re a direct question after g. Bob answers
# one question by its id, or answers by number. Columns: exit code, the question the answer is linked to, the questions
# sync suggests to Bob before and after, Bob's and Alice's rows after, whether Alice's request has a result before and
# after Carol answers her copy, and Alice's rows at the end. Each row was run on
# ca4806f8c866f2b4db52b5c1909d45c48f24e2ae and copied here by hand.

D_DONE, G_DONE, G_OPEN = [("direct", "closed")], [("group", "closed")], [("group", "open-outbound")]
ONE_ASKER = [
    ("d", "d", 0, "d", ["d"], D_DONE, D_DONE, [], True, True, D_DONE),
    ("d", "number", 0, "d", ["d"], D_DONE, D_DONE, [], True, True, D_DONE),
    ("g", "g", 0, "g", ["g"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("g", "number", 0, "g", ["g"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("d g", "d", 0, "d", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("d g", "g", 0, "g", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("d g", "number", 0, "d", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("g d", "g", 0, "g", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("g d", "d", 0, "d", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("g d", "number", 0, "d", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("d g re", "d", 0, "d", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("d g re", "g", 0, "g", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
    ("d g re", "re", 0, "re", ["d"], G_DONE, G_OPEN, [], False, True, G_DONE),
]


def suggested(store, capsys, label):
    capsys.readouterr()
    assert run(store, "sync", "--for", "bob", "--json") == 0
    hints = [r.get("hint") or "" for r in json.loads(capsys.readouterr().out)["threads"] if r["request_id"] == RID]
    return sorted(name for id_, name in label.items() for hint in hints if f"--to-id {id_}" in hint)


def kinds(store, agent):
    return sorted(
        ("group" if t.is_broadcast else "direct", t.state)
        for t in threads.derive_threads(store.valid_messages(), agent=agent, cursor="\uffff")
        if t.request_id == RID
    )


@pytest.mark.parametrize(
    "history,answer,code,linked,before,bob,alice,after,result,result_all,alice_all",
    ONE_ASKER,
    ids=[f"{row[0]}-by-{'number' if row[1] == 'number' else 'id-' + row[1]}" for row in ONE_ASKER],
)
def test_one_asker_histories_behave_as_before(
    tmp_path, capsys, history, answer, code, linked, before, bob, alice, after, result, result_all, alice_all
):
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    sent = {}
    for step in history.split():
        if step == "g":
            sent["g"] = ask(store, "alice", "bob", "group", broadcast_id="b-1").id
            sent["gc"] = ask(store, "alice", "carol", "group", broadcast_id="b-1").id
        else:
            sent[step] = ask(store, "alice", "bob", step).id
    label = {id_: name for name, id_ in sent.items()}
    assert suggested(store, capsys, label) == before
    target = ["--to-request", RID] if answer == "number" else ["--to-id", sent[answer]]
    assert run(store, "reply", "--from", "bob", *target, "-m", "answer", "--quiet") == code
    assert label[store.valid_messages()[-1].meta["in_reply_to"]] == linked
    assert (kinds(store, "bob"), kinds(store, "alice")) == (bob, alice)
    assert suggested(store, capsys, label) == after
    assert (RID in threads.terminal_responses(store.valid_messages(), "alice")) is result
    if "gc" in sent:
        assert run(store, "reply", "--from", "carol", "--to-id", sent["gc"], "-m", "carol answer", "--quiet") == 0
    assert (RID in threads.terminal_responses(store.valid_messages(), "alice")) is result_all
    assert kinds(store, "alice") == alice_all


def test_two_direct_questions_beside_a_group_one_refuse_the_bare_number(tmp_path, capsys):
    """Row "d g re" by number: d and re are two different direct questions of Alice, so since #1319 the number alone is
    refused, nothing is sent, and the refusal names each one (on ca4806f8 the answer went to d)."""
    store = Store(tmp_path)
    store.init(["alice", "bob", "carol"])
    d = ask(store, "alice", "bob", "d")
    ask(store, "alice", "bob", "group", broadcast_id="b-1")
    ask(store, "alice", "carol", "group", broadcast_id="b-1")
    re = ask(store, "alice", "bob", "re")
    count = len(store.valid_messages())
    capsys.readouterr()
    assert run(store, "reply", "--from", "bob", "--to-request", RID, "-m", "answer", "--quiet") == 2
    said = capsys.readouterr().err
    assert len(store.valid_messages()) == count
    assert f"agenttalk reply --to-id {d.id}\n" in said and f"agenttalk reply --to-id {re.id}" in said


# --- the operator's card: an answer that reaches the question through a clarification clears it ----------------------


def test_an_operator_question_answered_through_a_clarification_has_no_card_left(tmp_path):
    """Bob asks for the operator, Alice asks why, Bob explains, Alice answers the explanation by its id."""
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.set_role("alice", "lead")
    store.set_operator_facing("alice")
    question = ask(store, "bob", "alice", "ask", needs_operator="true")
    why = ask(store, "alice", "bob", "why?", in_reply_to=question.id)
    meta = {"request_id": RID, "in_reply_to": why.id}
    explained = store.send(sender="bob", recipient="alice", kind="message", body="because", meta=meta)
    meta = {"request_id": RID, "in_reply_to": explained.id}
    store.send(sender="alice", recipient="bob", kind="message", body="answer", meta=meta)
    messages = store.valid_messages()
    assert [t.state for t in threads.derive_threads(messages, agent="alice", cursor="\uffff")] == ["closed"]
    assert threads.operator_question_status(messages, "alice", question.id) == "answered"
    assert threads.pending_operator_questions(store, messages) == []
    assert attention.operator_question_rows(store, messages, "alice", None) == []


def test_an_answer_linked_to_another_question_of_the_asker_leaves_the_card(tmp_path):
    """Control: the chain stops at the first question of the asker it reaches, so an answer to Bob's later operator
    question does not clear the earlier one."""
    store = Store(tmp_path)
    store.init(["alice", "bob"])
    store.set_role("alice", "lead")
    store.set_operator_facing("alice")
    first = ask(store, "bob", "alice", "first", needs_operator="true")
    second = ask(store, "bob", "alice", "second", needs_operator="true")
    meta = {"request_id": RID, "in_reply_to": second.id}
    store.send(sender="alice", recipient="bob", kind="message", body="answer to second", meta=meta)
    messages = store.valid_messages()
    assert threads.operator_question_status(messages, "alice", first.id) == "open"
    assert threads.operator_question_status(messages, "alice", second.id) == "answered"
