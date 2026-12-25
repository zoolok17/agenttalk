"""The dashboard must preserve the identity of each operator question."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agenttalk import cli, intents, web
from agenttalk.store import Store

RID = "esc-dashboard-1256"


@pytest.mark.parametrize("disposition", ["defer", "answered-elsewhere"])
def test_later_card_keeps_its_id_after_first_card_is_disposed_and_answered(bus, capsys, disposition):
    first = ask(bus, "Same subject and text")
    second = ask(bus, "Same subject and text")
    old_id = f"needs_operator:{RID}"
    second_id = f"{old_id}:{second.id}"
    until = ["--until", "2099-01-01T00:00:00Z"] if disposition == "defer" else []
    assert (
        cli.main(
            [
                "--root",
                str(bus.root),
                "attention",
                disposition,
                "--from",
                "liaison",
                "--item",
                old_id,
                "--reason",
                "Handled",
                *until,
            ]
        )
        == 0
    )
    capsys.readouterr()
    finish(bus, first)
    assert cli.main(["--root", str(bus.root), "attention", "--json"]) == 0
    cli_items = json.loads(capsys.readouterr().out)["items"]
    assert second_id in [item["item_id"] for item in cli_items]
    page = web.build_attention(web.RootDescriptor(store=bus, label="trial"), [], actions_enabled=True)
    cards = [item for item in page["items"] if item.get("answer_escalation")]
    assert [(card["id"], card["answer_escalation"]["question_id"]) for card in cards] == [(second_id, second.id)]


@pytest.mark.parametrize("answered_index", [0, 1], ids=["first-answered", "second-answered"])
def test_compact_preserves_the_open_question_group_and_both_views(bus, capsys, answered_index):
    old = bus.send(sender="worker", recipient="liaison", kind="note", body="old unrelated message")
    first = ask(bus, "First question")
    second = ask(bus, "Second question")
    answered = finish(bus, [first, second][answered_index])
    tail = bus.send(sender="worker", recipient="liaison", kind="note", body="tail")
    for actor in ("worker", "liaison"):
        bus.advance_cursor(actor, tail.id)
    assert cli.main(["--root", str(bus.root), "compact", "--keep-count", "0", "--keep-age-days", "0", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["reason"]
    assert result["components"]["thread"] == first.id
    assert old.id in result["archived_ids"]
    assert not ({first.id, second.id, answered.id} & set(result["archived_ids"]))
    assert {first.id, second.id, answered.id} <= {m.id for m in bus.valid_messages()}
    remaining = [first, second][1 - answered_index]
    assert cli.main(["--root", str(bus.root), "attention", "--json"]) == 0
    cli_items = json.loads(capsys.readouterr().out)["items"]
    assert remaining.id in [item.get("question_id") for item in cli_items]
    page = web.build_attention(web.RootDescriptor(store=bus, label="trial"), [], actions_enabled=True)
    assert remaining.id in [
        item["answer_escalation"]["question_id"] for item in page["items"] if item.get("answer_escalation")
    ]


def test_cli_and_dashboard_share_question_card_ids(bus, capsys):
    first = ask(bus, "First question")
    second = ask(bus, "Second question")
    assert cli.main(["--root", str(bus.root), "attention", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)["items"]
    cli_ids = {item["item_id"] for item in rows if item["source"] == "needs_operator"}
    page = web.build_attention(web.RootDescriptor(store=bus, label="trial"), [], actions_enabled=True)
    dashboard = {
        item["answer_escalation"]["question_id"]: item["id"] for item in page["items"] if item.get("answer_escalation")
    }
    assert dashboard == {first.id: f"needs_operator:{RID}", second.id: f"needs_operator:{RID}:{second.id}"}
    assert cli_ids == set(dashboard.values())


def test_second_question_can_be_answered_while_first_is_open(bus):
    first = ask(bus, "First question")
    second = ask(bus, "Second question")
    queued = bus.write_intent("answer_escalation", {"to_request": RID, "question_id": second.id, "body": "no"})
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    assert intents.drain_intents(bus, pid=123, max_per_tick=1)["applied"] == 1
    answer = next(m for m in bus.valid_messages() if (m.meta or {}).get("operator_answer"))
    assert answer.meta["in_reply_to"] == second.id
    assert [r["question_id"] for r in web._web_needs_operator(bus, "liaison")] == [first.id]


def test_old_refused_answer_is_shown_with_its_text(bus):
    ask(bus, "Question")
    rec = bus.write_intent(
        "answer_escalation", {"to_request": RID, "body": "My old answer"}, origin={"source": "web-console"}
    )
    plan = intents.build_plan(bus, "liaison", rec)
    bus.update_intent(rec["intent_id"], lambda row: row.update({"plan": plan}))
    assert intents.drain_intents(bus, pid=123, max_per_tick=1)["denied"] == 1
    page = web.build_intents([web.RootDescriptor(store=bus, label="trial")])
    row = next(row for row in page["items"] if row["intent_id"] == rec["intent_id"])
    assert row["code"] == "question_required"
    assert row["unsent_answer"] == "My old answer"
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to exercise the isolated dashboard rendering")
    source = (Path(__file__).parents[1] / "src/agenttalk/web_static/console.js").read_text(encoding="utf-8")
    render = source[source.index("  function answerOrphans(") : source.index("  function answerQueueError(")]
    script = (
        """
var intentsData={items:[{unsent_answer:'My old answer'}]}, answerDraftRequests={};
function el(tag,cls,text){return {text:text,children:[],appendChild:function(x){this.children.push(x);}};}
"""
        + render
        + """
var box=el('div'); answerOrphans(box,[]);
var texts=box.children[0].children.map(x=>x.text);
if (!texts.includes('My old answer') || !texts.some(x=>x.includes('not sent'))) throw Error('answer hidden');
"""
    )
    env = {"SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def bus(tmp_path):
    store = Store(tmp_path)
    store.init(["worker", "liaison"])
    store.set_role("liaison", "lead")
    store.set_operator_facing("liaison")
    return store


def ask(bus, body, *, marked="true"):
    return bus.send(
        sender="worker",
        recipient="liaison",
        kind="question",
        subject="Decision",
        body=body,
        meta={"request_id": RID, "needs_operator": marked},
    )


def finish(bus, message):
    return bus.send(
        sender="liaison",
        recipient="worker",
        kind="message",
        body="answered",
        meta={"request_id": RID, "in_reply_to": message.id},
    )


def test_each_question_has_its_own_complete_card(bus):
    first = ask(bus, "Which colour?")
    second = ask(bus, "Delete the folder?")
    rows = web._web_needs_operator(bus, "liaison")
    assert [(r["question_id"], r["prompt_excerpt"]) for r in rows] == [
        (first.id, "Which colour?"),
        (second.id, "Delete the folder?"),
    ]
    cards = web.build_attention(web.RootDescriptor(store=bus, label="trial"), [], actions_enabled=True)
    cards = [item for item in cards["items"] if item["source"] == "escalation"]
    assert len(cards) == 2
    assert len({item["id"] for item in cards}) == 2
    assert {item["answer_escalation"]["question_id"] for item in cards} == {first.id, second.id}


def test_card_subject_body_and_options_all_come_from_same_question(bus):
    first = bus.send(
        sender="worker",
        recipient="liaison",
        kind="question",
        subject="Colour",
        body="Which colour?",
        meta={
            "request_id": RID,
            "needs_operator": "true",
            "attention": {"decision": "Choose colour", "options": ["blue"]},
        },
    )
    second = bus.send(
        sender="worker",
        recipient="liaison",
        kind="question",
        subject="Delete",
        body="Delete the folder?",
        meta={
            "request_id": RID,
            "needs_operator": "true",
            "attention": {"decision": "Choose deletion", "options": ["no"]},
        },
    )
    page = web.build_attention(web.RootDescriptor(store=bus, label="trial"), [], actions_enabled=True)
    cards = {item["answer_escalation"]["question_id"]: item for item in page["items"] if item.get("answer_escalation")}
    assert "Choose colour" in cards[first.id]["title"]
    assert cards[first.id]["prompt_excerpt"] == "Which colour?"
    assert cards[first.id]["options"] == ["blue"]
    assert "Choose deletion" in cards[second.id]["title"]
    assert cards[second.id]["prompt_excerpt"] == "Delete the folder?"
    assert cards[second.id]["options"] == ["no"]


@pytest.mark.parametrize("answered", [False, True])
def test_card_question_survives_queued_answer_and_rejects_new_question(bus, answered):
    first = ask(bus, "Which colour?")
    second = ask(bus, "Delete the folder?")
    payload = {"to_request": RID, "question_id": first.id, "body": "blue"}
    assert not intents.validate_intent("answer_escalation", payload)
    queued = bus.write_intent("answer_escalation", payload)
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    if answered:
        finish(bus, first)
    (bus.messages_dir / (first.id + ".json")).write_text("{", encoding="utf-8")
    summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
    assert summary["denied"] == 1
    assert not any((m.meta or {}).get("operator_answer") for m in bus.valid_messages())
    assert second.id != first.id


def test_boolean_marked_question_has_its_own_text(bus):
    question = ask(bus, "Boolean question", marked=True)
    rows = web._web_needs_operator(bus, "liaison")
    assert [(r["question_id"], r["prompt_excerpt"]) for r in rows] == [(question.id, "Boolean question")]


def test_empty_question_card_has_no_answer_action(bus):
    ask(bus, "")
    cards = web.build_attention(web.RootDescriptor(store=bus, label="trial"), [], actions_enabled=True)
    cards = [item for item in cards["items"] if item["source"] == "escalation"]
    assert cards and all(not item.get("answerable") for item in cards)


def test_lead_chat_rejects_a_settled_card(bus, monkeypatch):
    first = ask(bus, "Which colour?")
    ask(bus, "Delete the folder?")
    finish(bus, first)
    monkeypatch.setattr(bus, "lead_chat_identities", lambda: ("liaison", "worker"))
    monkeypatch.setattr(bus, "lead_chat_request_id", lambda **kwargs: "chat-id")
    monkeypatch.setattr(bus, "lead_chat_liveness", lambda **kwargs: {"available": True})
    message, _, problem = web._send_authenticated_lead_chat_answer(
        bus, request_id=RID, body="blue", question_id=first.id
    )
    assert message is None
    assert problem["error"] == "operator_question_changed"
    assert "question changed" in problem["detail"]


def test_queued_answer_for_withdrawn_question_is_refused(bus):
    first = ask(bus, "Choose")
    queued = bus.write_intent("answer_escalation", {"to_request": RID, "question_id": first.id, "body": "yes"})
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    bus.send(sender="worker", recipient="liaison", kind="rescind", body="withdrawn", meta={"request_id": RID})
    summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
    assert summary["denied"] == 1
    assert not any((m.meta or {}).get("operator_answer") for m in bus.valid_messages())


def test_old_web_intent_without_question_id_cannot_answer_a_later_question(bus):
    first = ask(bus, "Which colour?")
    ask(bus, "Delete the folder?")
    queued = bus.write_intent(
        "answer_escalation", {"to_request": RID, "body": "blue"}, origin={"source": "web-console"}
    )
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    (bus.messages_dir / (first.id + ".json")).write_text("{", encoding="utf-8")
    summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
    assert summary["denied"] == 1
    assert not any((m.meta or {}).get("operator_answer") for m in bus.valid_messages())


def test_frozen_dashboard_answer_cannot_change_to_another_question(bus):
    first = ask(bus, "Which colour?")
    second = ask(bus, "Delete the folder?")
    queued = bus.write_intent(
        "answer_escalation",
        {"to_request": RID, "question_id": first.id, "body": "blue"},
        origin={"source": "web-console"},
    )
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    finish(bus, first)
    bus.update_intent(queued["intent_id"], lambda row: row["payload"].update({"question_id": second.id}))
    summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
    assert summary["denied"] == 1
    assert not any((m.meta or {}).get("operator_answer") for m in bus.valid_messages())


def test_queued_dashboard_answer_keeps_its_question_on_delivery(bus):
    first = ask(bus, "Which colour?")
    queued = bus.write_intent(
        "answer_escalation",
        {"to_request": RID, "question_id": first.id, "body": "blue"},
        origin={"source": "web-console"},
    )
    plan = intents.build_plan(bus, "liaison", queued)
    bus.update_intent(queued["intent_id"], lambda row: row.update({"plan": plan}))
    summary = intents.drain_intents(bus, pid=123, max_per_tick=1)
    assert summary["applied"] == 1
    answer = next(m for m in bus.valid_messages() if (m.meta or {}).get("operator_answer") == "true")
    assert answer.meta["in_reply_to"] == first.id and answer.body == "blue"


def test_attention_drafts_and_queue_belong_to_the_question():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to exercise the isolated composer")
    source = (Path(__file__).parents[1] / "src/agenttalk/web_static/console.js").read_text(encoding="utf-8")
    start = source.find("  function answerDraftNotice(box, requestId, questionId) {")
    if start < 0:
        start = source.index("  function attentionAnswerComposer(item) {")
    end = source.index("  function attentionActions(item) {", start)
    composer = source[start:end]
    script = (
        """
var queuedAnswers = {}, answerComposerState = {}, answerDraftRequests = {}, answerErrors = {}, answerPrompts = {},
    intentsData = null, actionSession = {pending:false}, attentionData = null, leadChatData = null;
function isArray(x){return Array.isArray(x);}
var sent = null, reject = false;
function el(tag, cls, text) { return {tag:tag, text:text, value:'', children:[], handlers:{},
  appendChild:function(x){this.children.push(x);}}; }
var document = {createElement:function(tag){return el(tag);}};
function on(node, event, handler){node.handlers[event]=handler;}
function postIntent(payload, retry, done, denied){
  sent=payload; if(reject) denied('The question changed'); else done({intent_id:'intent1'});
}
function fetchAttention(){}
function renderActiveView(){}
function find(node, tag){if(node.tag===tag)return node;
  for(var x of node.children){var y=find(x,tag); if(y)return y;} return null;}
function contains(node, text){if(node.text && node.text.includes(text))return true;
  return node.children.some(function(x){return contains(x,text);});}
"""
        + composer
        + """
function card(id){return {answer_escalation:{to_request:'esc-shared',question_id:id}, prompt_excerpt:id};}
var invalid=attentionAnswerComposer({answer_escalation:{to_request:'esc-shared'},prompt_excerpt:'question'});
if(!find(invalid,'button').disabled) throw Error('missing question id was answerable');
var first=attentionAnswerComposer(card('q1')), input=find(first,'textarea');
input.value='blue'; input.handlers.input();
var other=attentionAnswerComposer(card('q2'));
if(find(other,'textarea').value) throw Error('draft crossed questions');
var again=attentionAnswerComposer(card('q1'));
if(find(again,'textarea').value!=='blue') throw Error('original draft lost');
find(again,'button').handlers.click();
if(sent.payload.question_id!=='q1' || sent.payload.body!=='blue') throw Error('wrong queued question');
intentsData={items:[{intent_id:'intent1',state:'denied',error:'The question changed'}]};
if(!answerQueueError('q1')) throw Error('queued refusal was lost');
other=attentionAnswerComposer(card('q2'));
var buttons=[]; function collect(n){if(n.tag==='button')buttons.push(n); n.children.forEach(collect);} collect(other);
if(buttons[buttons.length-1].text==='Queued') throw Error('queue mark crossed questions');
input=find(other,'textarea'); input.value='yes'; input.handlers.input(); reject=true;
buttons[buttons.length-1].handlers.click();
attentionData={items:[card('q2')]}; leadChatData={pending_decisions:[]};  // q1 refused: open nowhere; q2 open
other=attentionAnswerComposer(card('q2'));
if(!contains(other,'The question changed')) throw Error('refusal not shown on card');
if(find(other,'textarea').value!=='yes') throw Error('refusal lost the draft');
if(!contains(other,'Written for an earlier question')) throw Error('old draft not offered');
attentionData={items:[]};  // q2 was refused too
var orphans=el('div'); answerOrphans(orphans, []);
if(!contains(orphans,'yes') || !contains(orphans,'The question changed')) throw Error('lost refused orphan draft');
"""
    )
    env = {"SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr


def test_lead_chat_keeps_draft_and_refusal_on_the_correct_question():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to exercise the isolated composer")
    source = (Path(__file__).parents[1] / "src/agenttalk/web_static/console.js").read_text(encoding="utf-8")
    helpers = source[
        source.index("  function answerDraftNotice(") : source.index("  function attentionAnswerComposer(")
    ]
    composer = source[source.index("  function leadChatDecisionForm(") : source.index("  function intentSummaryStrip(")]
    script = (
        """
var queuedAnswers={}, answerComposerState={}, answerDraftRequests={}, answerErrors={}, answerPrompts={},
    intentsData=null, actionSession={enabled:true,pending:false}, sent=null, attentionData=null, leadChatData=null;
function el(tag,cls,text){return {tag:tag,text:text,value:'',children:[],handlers:{},
  appendChild:function(x){this.children.push(x);}};}
var document={createElement:function(tag){return el(tag);}};
function on(node,event,fn){node.handlers[event]=fn;} function isArray(x){return Array.isArray(x);}
function renderActiveView(){} function fetchLeadChat(){} function fetchAttention(){}
function postLeadChat(payload,retry,done,denied){sent=payload; denied('The question changed');}
function find(n,tag){if(n.tag===tag)return n; for(var x of n.children){var y=find(x,tag);if(y)return y;}return null;}
function contains(n,text){return !!(n.text && n.text.includes(text)) ||
  n.children.some(function(x){return contains(x,text);});}
"""
        + helpers
        + composer
        + """
function card(id){return {request_id:'esc-shared',question_id:id,prompt_excerpt:id};}
var first=leadChatDecisionForm(card('q1')), input=find(first,'textarea');
input.value='blue'; input.handlers.input();
var second=leadChatDecisionForm(card('q2'));
if(find(second,'textarea').value) throw Error('draft crossed questions');
first=leadChatDecisionForm(card('q1')); find(first,'button').handlers.click();
if(sent.question_id!=='q1' || sent.body!=='blue') throw Error('wrong question submitted');
first=leadChatDecisionForm(card('q1'));
if(find(first,'textarea').value!=='blue' || !contains(first,'The question changed')) throw Error('refusal lost draft');
"""
    )
    env = {"SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr


def test_a_draft_is_earlier_only_when_its_question_is_open_nowhere():
    """Two questions open: the second card does not offer to discard the first card's half-typed answer, and a draft
    typed in the Attention view is not "earlier" in the Lead chat, nor the other way round. Once the question is open
    in no feed the page has, the draft is offered with Discard."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to exercise the isolated composer")
    source = (Path(__file__).parents[1] / "src/agenttalk/web_static/console.js").read_text(encoding="utf-8")
    helpers = source[source.index("  function answerDraftNotice(") : source.index("  function answerQueueError(")]
    script = (
        """
var answerComposerState={}, answerDraftRequests={}, answerErrors={}, answerPrompts={}, intentsData=null,
    attentionData=null, leadChatData=null;
function el(tag,cls,text){return {tag:tag,text:text,children:[],handlers:{},
  appendChild:function(x){this.children.push(x);}};}
function on(node,event,fn){node.handlers[event]=fn;} function isArray(x){return Array.isArray(x);}
function renderActiveView(){}
function contains(n,text){return !!(n.text && n.text.includes(text)) ||
  n.children.some(function(x){return contains(x,text);});}
function find(n,text){if(n.tag==='button' && n.text===text)return n;
  for(var x of n.children){var y=find(x,text); if(y)return y;} return null;}
"""
        + helpers
        + """
function att(id){return {answer_escalation:{to_request:'esc-shared',question_id:id}};}
function lead(id){return {request_id:'esc-shared',question_id:id};}
var EARLIER='Written for an earlier question';
attentionData={items:[att('q1'),att('q2')]}; leadChatData={pending_decisions:[]};
answerComposerState.q1='half typed'; answerDraftRequests.q1='esc-shared';
var second=el('div'); answerDraftNotice(second,'esc-shared','q2');
if(contains(second,EARLIER)) throw Error('second card offered the open first question draft');
var view=el('div'); answerOrphans(view,[att('q2')]);
if(contains(view,EARLIER)) throw Error('open draft shown as earlier in a view without its card');
var chat=el('div'); answerOrphans(chat,[]);
if(contains(chat,EARLIER)) throw Error('attention draft shown as earlier in the lead chat');
var chatCard=el('div'); leadChatData={pending_decisions:[lead('q2')]}; answerDraftNotice(chatCard,'esc-shared','q2');
if(contains(chatCard,EARLIER)) throw Error('attention draft offered on a lead chat card');
leadChatData={pending_decisions:[lead('q3')]};
answerComposerState.q3='from the chat'; answerDraftRequests.q3='esc-chat';
var attention=el('div'); answerOrphans(attention,[att('q1'),att('q2')]);
if(contains(attention,'from the chat')) throw Error('lead chat draft shown as earlier in attention');
attentionData={items:[att('q2')]};
second=el('div'); answerDraftNotice(second,'esc-shared','q2');
if(!contains(second,EARLIER) || !contains(second,'half typed')) throw Error('closed draft not offered');
find(second,'Discard earlier draft').handlers.click();
second=el('div'); answerDraftNotice(second,'esc-shared','q2');
find(second,'Discard the text').handlers.click();
if('q1' in answerComposerState) throw Error('discard kept the closed draft');
leadChatData={pending_decisions:[]}; view=el('div'); answerOrphans(view,[]);
if(!contains(view,EARLIER) || !contains(view,'from the chat')) throw Error('closed draft without a card not offered');
"""
    )
    env = {"SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr


UNKNOWN_FEEDS = {
    "attention-not-loaded": ("null", "{pending_decisions:[]}"),
    "attention-error": ("{items:[],errors:[{source:'needs_operator',error:'unreadable'}]}", "{pending_decisions:[]}"),
    "lead-chat-not-loaded": ("{items:[]}", "null"),
    "lead-chat-failed": ("{items:[]}", "{pending_decisions:[],error:'lead_chat_unavailable'}"),
}


@pytest.mark.parametrize("feeds", sorted(UNKNOWN_FEEDS))
def test_a_draft_is_not_offered_while_a_feed_that_could_hold_its_question_is_unknown(feeds):
    """While one feed is not loaded or failed, the question of a draft may still be open there: the draft is kept and
    no Discard is offered, neither as a loose card nor on a later card of its request. With both feeds loaded and
    empty, the draft is offered (the Lead chat also counts as loaded when only the lead itself is offline)."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to exercise the isolated composer")
    attention, lead_chat = UNKNOWN_FEEDS[feeds]
    source = (Path(__file__).parents[1] / "src/agenttalk/web_static/console.js").read_text(encoding="utf-8")
    helpers = source[source.index("  function answerDraftNotice(") : source.index("  function answerQueueError(")]
    script = (
        """
var answerComposerState={q1:'half typed'}, answerDraftRequests={q1:'esc-shared'}, answerErrors={}, answerPrompts={},
    intentsData=null, attentionData=null, leadChatData=null;
function el(tag,cls,text){return {tag:tag,text:text,children:[],handlers:{},
  appendChild:function(x){this.children.push(x);}};}
function on(node,event,fn){node.handlers[event]=fn;} function isArray(x){return Array.isArray(x);}
function renderActiveView(){}
function contains(n,text){return !!(n.text && n.text.includes(text)) ||
  n.children.some(function(x){return contains(x,text);});}
"""
        + helpers
        + """
var EARLIER='Written for an earlier question', DISCARD='Discard earlier draft';
function offered(){
  var loose=el('div'); answerOrphans(loose,[]);
  var later=el('div'); answerDraftNotice(later,'esc-shared','q2');
  return [loose,later].map(function(b){return contains(b,EARLIER) || contains(b,DISCARD);});
}
attentionData=ATTENTION; leadChatData=LEAD_CHAT;
var unknown=offered();
if(unknown[0]) throw Error('loose card offered while a feed is unknown');
if(unknown[1]) throw Error('later card offered while a feed is unknown');
if(answerComposerState.q1!=='half typed') throw Error('draft not kept');
attentionData={items:[]}; leadChatData={pending_decisions:[]};
if(!offered().every(Boolean)) throw Error('closed draft not offered with both feeds loaded');
leadChatData={pending_decisions:[],error:'lead_unavailable'};
if(!offered().every(Boolean)) throw Error('an offline lead made the lead chat feed unknown');
""".replace("ATTENTION", attention).replace("LEAD_CHAT", lead_chat)
    )
    env = {"SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("where", ["later-card", "loose-card"])
def test_a_draft_missing_from_both_lists_is_shown_and_discarding_it_is_asked_once_more(where):
    """A card missing from both lists is no proof that its question is closed (the card was put off, another agent
    became the operator's contact). The text stays shown for copying; the first Discard only asks again, Keep it
    keeps the text, and only the second answer discards it."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to exercise the isolated composer")
    source = (Path(__file__).parents[1] / "src/agenttalk/web_static/console.js").read_text(encoding="utf-8")
    helpers = source[source.index("  function answerDraftNotice(") : source.index("  function answerQueueError(")]
    script = (
        """
var answerComposerState={q1:'half typed'}, answerDraftRequests={q1:'esc-shared'}, answerErrors={}, answerPrompts={},
    intentsData=null, attentionData={items:[]}, leadChatData={pending_decisions:[]};
function el(tag,cls,text){return {tag:tag,text:text,children:[],handlers:{},
  appendChild:function(x){this.children.push(x);}};}
function on(node,event,fn){node.handlers[event]=fn;} function isArray(x){return Array.isArray(x);}
function renderActiveView(){}
function contains(n,text){return !!(n.text && n.text.includes(text)) ||
  n.children.some(function(x){return contains(x,text);});}
function find(n,text){if(n.tag==='button' && n.text===text)return n;
  for(var x of n.children){var y=find(x,text); if(y)return y;} return null;}
"""
        + helpers
        + """
function shown(){var b=el('div'); if(WHERE==='later-card') answerDraftNotice(b,'esc-shared','q2');
  else answerOrphans(b,[]); return b;}
var box=shown();
if(!contains(box,'half typed')) throw Error('text not shown for copying');
find(box,'Discard earlier draft').handlers.click();
if(answerComposerState.q1!=='half typed') throw Error('one click discarded the text');
box=shown();
if(!contains(box,'This question may still be open. Discard the text?')) throw Error('not asked once more');
if(!contains(box,'half typed')) throw Error('text hidden while asking');
find(box,'Keep it').handlers.click();
box=shown();
if(answerComposerState.q1!=='half typed' || contains(box,'Discard the text?')) throw Error('keep did not keep');
find(box,'Discard earlier draft').handlers.click();
find(shown(),'Discard the text').handlers.click();
if('q1' in answerComposerState || 'q1' in answerDraftRequests) throw Error('second answer kept the text');
""".replace("WHERE", repr(where))
    )
    env = {"SystemRoot": os.environ.get("SystemRoot", "C:\\Windows")}
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr
