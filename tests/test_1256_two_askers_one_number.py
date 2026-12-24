"""Two askers sharing a number remain separate in the operator dashboard."""

import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest

from agenttalk import cli, intents, web
from agenttalk.store import Store

RID = "esc-1"


@pytest.fixture
def dashboard(tmp_path):
    store = Store(tmp_path)
    store.init(["alice", "bob", "liaison"])
    store.set_role("liaison", "lead")
    store.set_operator_facing("liaison")
    for asker, question in (("alice", "Which colour?"), ("bob", "Delete the folder?")):
        assert cli.main(["--root", str(tmp_path), "escalate", "--from", asker,
                         "--meta", f"request_id={RID}", "-m", question]) == 0
    questions = {m.sender: m for m in store.valid_messages() if m.kind == "question"}
    server, thread, base = web.serve_in_thread(store, host="127.0.0.1", port=0, enable_actions=True)
    try:
        yield store, questions, base
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def get_json(base, path):
    with urllib.request.urlopen(base + path, timeout=5) as response:  # noqa: S310  # nosemgrep
        assert response.status == 200
        return json.load(response)


def cards(base):
    return {item["answer_escalation"]["question_id"]: item
            for item in get_json(base, "/api/attention")["items"] if item.get("answer_escalation")}


def queue(base, question, body):
    token = get_json(base, "/api/session")["csrf_token"]
    data = json.dumps({"kind": "answer_escalation", "payload": {
        "to_request": RID, "question_id": question.id, "body": body}}).encode()
    request = urllib.request.Request(  # noqa: S310  # nosemgrep
        base + "/api/intent", data=data, method="POST", headers={
        "Content-Type": "application/json", "X-CSRF-Token": token, "Origin": base})
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310  # nosemgrep
        assert response.status == 202
        return json.load(response)["intent_id"]


def drain(store):
    return intents.drain_intents(store, pid=123, max_per_tick=1)


def answers(store):
    return [m for m in store.valid_messages() if (m.meta or {}).get("operator_answer") == "true"]


def test_two_askers_have_two_question_cards(dashboard):
    _, questions, base = dashboard
    shown = cards(base)
    assert set(shown) == {questions["alice"].id, questions["bob"].id}
    assert shown[questions["alice"].id]["prompt_excerpt"] == "Which colour?"
    assert shown[questions["bob"].id]["prompt_excerpt"] == "Delete the folder?"
    assert len({card["id"] for card in shown.values()}) == 2


def test_each_answer_reaches_its_own_asker(dashboard):
    store, questions, base = dashboard
    for asker, text in (("bob", "no"), ("alice", "blue")):
        queue(base, questions[asker], text)
        assert drain(store)["applied"] == 1
    assert {(m.recipient, m.meta["in_reply_to"], m.body) for m in answers(store)} == {
        ("alice", questions["alice"].id, "blue"), ("bob", questions["bob"].id, "no")}


def test_other_card_still_works_after_first_answer(dashboard):
    store, questions, base = dashboard
    queue(base, questions["alice"], "blue")
    assert drain(store)["applied"] == 1
    assert set(cards(base)) == {questions["bob"].id}
    queue(base, questions["bob"], "no")
    assert drain(store)["applied"] == 1
    assert [(m.recipient, m.body) for m in answers(store)] == [("alice", "blue"), ("bob", "no")]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is required to check the visible card")
def test_refused_queued_answer_is_shown_on_its_card(dashboard):
    store, questions, base = dashboard
    first, second = questions["alice"], questions["bob"]
    intent_id = queue(base, first, "blue")
    store.set_operator_facing("bob")
    result = drain(store)
    assert result["denied"] == 1
    store.set_operator_facing("liaison")
    shown = cards(base)
    intent_data = get_json(base, "/api/intents")
    row = next(row for row in intent_data["items"] if row["intent_id"] == intent_id)
    assert row["state"] == "denied" and row["error"]
    assert not answers(store)
    node = shutil.which("node")
    assert node, "Node is required to check the visible card"
    source = (Path(web.__file__).parent / "web_static" / "console.js").read_text(encoding="utf-8")
    composer = source[source.index("  function answerDraftNotice("):source.index("  function attentionActions(")]
    script = """
var queuedAnswers={}, answerComposerState={}, answerDraftRequests={}, answerErrors={}, answerPrompts={},
 answerDiscardAsked={}, intentsData=DATA, actionSession={pending:false}, attentionData=null, leadChatData=null;
function el(tag,cls,text){return {tag:tag,text:text,value:'',children:[],
 appendChild:function(x){this.children.push(x);}};}
var document={createElement:function(tag){return el(tag);}};
function on(){} function isArray(x){return Array.isArray(x);} function renderActiveView(){}
function contains(n,s){return !!(n.text && n.text.includes(s)) || n.children.some(function(x){return contains(x,s);});}
""".replace("DATA", json.dumps(intent_data)) + composer + """
queuedAnswers[QID]=IID;
var first=attentionAnswerComposer(FIRST), second=attentionAnswerComposer(SECOND);
if(!contains(first,ERROR)) throw Error('refusal absent from its card');
if(contains(second,ERROR)) throw Error('refusal appeared on other card');
""".replace("QID", json.dumps(first.id)).replace("IID", json.dumps(intent_id)).replace(
        "FIRST", json.dumps(shown[first.id])).replace("SECOND", json.dumps(shown[second.id])).replace(
        "ERROR", json.dumps(row["error"]))
    env = {"PROBE_SECRET": "made-up-secret"}
    if os.name == "nt":
        env["SystemRoot"] = "C:\\Windows"
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, env=env, check=False)
    assert proc.returncode == 0, proc.stderr
