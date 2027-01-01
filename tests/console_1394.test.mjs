import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import { NOW, CONN_OK, ATT_ITEM, attention, root } from './console2_fixtures.mjs';

const M = createRequire(import.meta.url)('../src/agenttalk/web_static/console2-model.js');
const warning = ATT_ITEM({ id: 'source_error:messages', source: 'supervisor', severity: 'med',
  title: 'Messages could not be read; this list may be incomplete.', human_can_unblock_now: false });
const cards = [ATT_ITEM({ id: 'dead_letter:beta:lost', source: 'deadletter' }),
  ATT_ITEM({ id: 'stuck:beta', source: 'stuck' }), ATT_ITEM({ id: 'gate_hold:release:ci', source: 'gate' }), warning];
function view(team) {
  return M.buildTeamView({ root: team, attention: attention(cards), chat: null, nowMs: NOW,
    generatedMs: NOW, conn: CONN_OK, ui: {}, tz: 'utc', canAct: false });
}

test('degraded team shows error and cards, then recovers without losing cards', () => {
  const degraded = view({ label: 'team', project_id: 'p', errors: ['unreadable settings'] });
  assert.equal(degraded.mode, 'error');
  assert.deepEqual(degraded.needs.open.map(c => c.id), ['source_error:messages', 'stuck:beta',
    'dead_letter:beta:lost', 'gate_hold:release:ci']);
  const recovered = view(root({ label: 'team', project_id: 'p', agents: [] }));
  assert.notEqual(recovered.mode, 'error');
  assert.deepEqual(recovered.needs.open.map(c => c.id), degraded.needs.open.map(c => c.id));
});

test('team read error describes the cards actually shown', () => {
  const team = { label: 'team', project_id: 'p', errors: ['unreadable settings'] };
  const make = (feed, ui = {}) => M.buildTeamView({ root: team, attention: feed, chat: null, nowMs: NOW,
    generatedMs: NOW, conn: CONN_OK, ui, tz: 'utc', canAct: false });
  const withCards = make(attention(cards));
  assert.ok(withCards.needs.open.length > 0);
  assert.equal(withCards.greeting.sub, 'Some of its data could not be read. What could be read is shown below.');
  for (const withoutCards of [make(null), make(attention([])),
    make(attention([cards[0]]), { deferred: { [cards[0].id]: true } })]) {
    assert.equal(withoutCards.needs.open.length, 0);
    assert.equal(withoutCards.greeting.sub, 'Its data could not be read, so nothing is shown for it.');
  }
});

const source = fs.readFileSync(new URL('../src/agenttalk/web_static/console.js', import.meta.url), 'utf8');
function extract(name) {
  const start = source.indexOf('function ' + name + '(');
  assert.ok(start >= 0, name);
  const open = source.indexOf('{', start); let depth = 0;
  for (let i = open; i < source.length; i++) {
    if (source[i] === '{') depth++;
    if (source[i] === '}' && --depth === 0) return source.slice(start, i + 1);
  }
  throw new Error('unterminated ' + name);
}
const classic = new Function(`
  let current = {label:'team', errors:['settings unavailable']};
  const state = {view:'attention', now:0};
  let attentionData = {items:[]}; let title = {textContent:'All clear'}; let polls = 0;
  const main = {scrollTop:0, children:[], appendChild(x) {this.children.push(x)}};
  const document = {getElementById: () => main, querySelector(s) {
    return s.indexOf('empty-title') >= 0 ? title : null;
  }};
  function snapshotScroll(){return {}} function restoreScroll(){} function clear(n){n.children=[]}
  function emptyState(){return 'loading'} function viewHead(){return 'head'}
  function el(tag,cls,text){return text} function currentRoot(){return current}
  function renderAttention(n){n.appendChild('failed'); n.appendChild('release')}
  function renderOverview(){} function renderFlow(){} function renderGates(){} function renderRiskRegister(){}
  function renderOwnership(){} function renderLeadChat(){} function renderLearning(){} function renderOnboarding(){}
  function renderSessions(){} function renderAgentDetail(){}
  function serverNow(){return 300000} function serverClockText(){return ''} function pollingStatus(){return {}}
  function updateAges(){} function renderFreshness(){} function refreshHealthIfChanged(){}
  function updateDocumentTitle(){}
  function attentionFresh(){return state.now < 100000}
  function renderActiveViewFromPoll(){polls++; title.textContent='Queue status is out of date'}
  ${extract('renderActiveView')}
  ${extract('clockTick')}
  return { renderActiveView, clockTick, main, setRoot(r){current=r}, getTitle(){return title.textContent},
    getPolls(){return polls} };
`)();

test('classic degraded team shows its error and cards, then clears the error on recovery', () => {
  classic.renderActiveView();
  assert.ok(classic.main.children.some(x => String(x).includes('settings unavailable')));
  assert.ok(classic.main.children.includes('failed') && classic.main.children.includes('release'));
  classic.setRoot({ label:'team', errors:[] }); classic.renderActiveView();
  assert.ok(!classic.main.children.some(x => String(x).includes('settings unavailable')));
  assert.ok(classic.main.children.includes('failed') && classic.main.children.includes('release'));
});

test('classic empty attention becomes stale on clock tick without a response', () => {
  classic.clockTick();
  assert.equal(classic.getPolls(), 1);
  assert.match(classic.getTitle(), /out of date/i);
});


test('whole-read and team errors never present an all-clear view', () => {
  for (const team of [root({ label: 'team', project_id: 'p', agents: [] }),
    { label: 'team', project_id: 'p', errors: ['unreadable settings'] }]) {
    const failed = M.buildTeamView({ root: team, attention: attention([], { ok: false }), chat: null, nowMs: NOW,
      generatedMs: NOW, conn: CONN_OK, ui: {}, tz: 'utc', canAct: false });
    assert.equal(failed.needs.available, false);
    assert.ok(['error', 'needs-unavailable', 'offline'].includes(failed.mode));
    assert.doesNotMatch(JSON.stringify(failed.greeting), /all clear/i);
  }
});
