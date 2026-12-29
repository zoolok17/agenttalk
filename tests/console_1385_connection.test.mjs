import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const source = readFileSync(new URL('../src/agenttalk/web_static/console.js', import.meta.url), 'utf8');
function extract(name) {
  const start = source.indexOf('  function ' + name + '(');
  assert.notEqual(start, -1, name);
  const end = source.indexOf('\n  function ', start + 1);
  assert.notEqual(end, -1, name);
  return source.slice(start, end);
}

function render(fresh, rowKey = 'Reason') {
  return new Function('fresh', 'rowKey', `
    function el(tag, cls, text) { return {text: text || '', children: [], appendChild(n) { this.children.push(n); }}; }
    let activeFresh = fresh;
    function stateFresh() { return activeFresh; }
    function leadChatStatusChip() { return el('span'); }
    function leadChatStatusRow(k, v) { return el('div', '', k + ': ' + v); }
    function transcriptEmpty(title) { return el('div', '', title); }
    function threadKey(rid) { return rid; }
    function fetchThread() {}
    const lastState = {}, state = { sessionRid: 'one' }, threadCache = {}, threadNotFound = {};
    const leadChatData = {lead: 'lead', liveness: {state: 'live', reason: 'lead heartbeat is fresh'}};
    const leadNode = {textContent: rowKey === 'Reason' ? leadChatData.liveness.reason : 'stuck_suspected', previousElementSibling: {textContent: rowKey}}, loading = {textContent: 'Loading transcript…'};
    const document = {querySelector(s) { return s.startsWith('.tc-lead-status-card') ? leadNode : s.startsWith('.tc-transcript-card') ? loading : null; }};
    function serverNow() { return 0; } function updateDocumentTitle() {} function updateAges() {}
    function renderFreshness() {} function refreshHealthIfChanged() {}
    ${extract('leadChatLivenessCard')}
    ${extract('transcriptCard')}
    ${extract('clockTick')}
    return { lead: leadChatLivenessCard(leadChatData), transcript: transcriptCard(), leadNode, loading,
      tick(value) { activeFresh = value; clockTick(); } };
  `)(fresh, rowKey);
}
const text = node => [node.text, ...node.children.map(text)].join(' ');

test('lead heartbeat uses past tense only after the connection goes stale', () => {
  assert.match(text(render(true).lead), /lead heartbeat is fresh/);
  assert.match(text(render(false).lead), /lead heartbeat was fresh/);
});

test('an unopened transcript reports a lost connection', () => {
  assert.match(text(render(true).transcript), /Loading transcript/);
  assert.match(text(render(false).transcript), /Connection lost/);
});

test('open views update in place on loss and recovery', () => {
  const view = render(true);
  view.tick(false);
  assert.equal(view.leadNode.textContent, 'lead heartbeat was fresh');
  assert.equal(view.loading.textContent, 'Connection lost');
  view.tick(true);
  assert.equal(view.leadNode.textContent, 'lead heartbeat is fresh');
  assert.equal(view.loading.textContent, 'Loading transcript…');
});

test('a status card without a Reason row keeps its State through clock ticks', () => {
  const view = render(true, 'State');
  view.tick(false);
  assert.equal(view.leadNode.textContent, 'stuck_suspected');
  view.tick(true);
  assert.equal(view.leadNode.textContent, 'stuck_suspected');
});
