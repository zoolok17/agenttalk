import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { NOW, CONN_OK, attention, root } from './console2_fixtures.mjs';

const model = createRequire(import.meta.url)('../src/agenttalk/web_static/console2-model.js');
const source = fs.readFileSync(new URL('../src/agenttalk/web_static/console.js', import.meta.url), 'utf8');
const begin = source.indexOf('function renderAttention('), open = source.indexOf('{', begin);
let depth = 0, end = open;
for (; end < source.length; end++) { if (source[end] === '{') depth++; if (source[end] === '}' && --depth === 0) break; }
const render = source.slice(begin, end + 1);

const payloadScript = `
import json, sys
from pathlib import Path
from unittest.mock import patch
from agenttalk import web
from agenttalk.store import Store
store = Store(Path(sys.argv[1]))
store.init(['alpha', 'beta', 'gamma'])
store.set_operator_facing('alpha')
store.write_config_blocked_hold('beta', summary='repair')
store.write_config_blocked_hold('gamma', summary='repair')
original = Path.read_text
def read(path, *args, **kwargs):
    if sys.argv[2] == 'locked' and path == store.config_blocked_hold_path('beta'):
        raise PermissionError('hold locked')
    return original(path, *args, **kwargs)
with patch.object(Path, 'read_text', read):
    print(json.dumps(web.build_attention(web.RootDescriptor(store, 'team'), agents=[])))
`;

for (const state of ['locked', 'readable']) test(`both pages keep the ${state} hold and other cards`, () => {
  const title = state === 'locked' ? 'beta: hold could not be read' : 'config-blocked hold: beta';
  const folder = fs.mkdtempSync(join(tmpdir(), 'page1398-'));
  const payload = JSON.parse(execFileSync(process.env.HOLD_1398_PY || 'python', ['-c', payloadScript, folder, state], { encoding: 'utf8' }));
  const cards = payload.items;
  assert.ok(cards.some(c => c.title === title));
  const view = model.buildTeamView({ root: root({ agents: [] }), attention: attention(cards), chat: null,
    nowMs: NOW, generatedMs: NOW, conn: CONN_OK, ui: {}, tz: 'utc', canAct: false });
  assert.ok(view.needs.open.some(c => c.title === title));
  assert.ok(view.needs.open.some(c => c.title === 'config-blocked hold: gamma'));
  assert.doesNotMatch(JSON.stringify(view.greeting), /nothing needs you|all clear/i);
  if (state === 'locked') {
    const path = cards.find(c => c.title === title).detail;
    assert.ok(path.includes('config-blocked-hold') && path.includes('beta.json'), path);
    assert.ok(view.needs.open.find(c => c.title === title).evidence.includes(path));
    const longPath = 'C:/' + 'long-directory/'.repeat(50) + 'beta.json';
    const extended = { ...cards.find(c => c.title === title), detail: longPath };
    const longView = model.buildTeamView({ root: root({ agents: [] }), attention: attention([extended]), chat: null,
      nowMs: NOW, generatedMs: NOW, conn: CONN_OK, ui: {}, tz: 'utc', canAct: false });
    assert.ok(longView.needs.open[0].evidence.includes(longPath));
    const single = model.buildTeamView({ root: root({ agents: [] }), attention: attention(cards.filter(c => c.title === title)), chat: null,
      nowMs: NOW, generatedMs: NOW, conn: CONN_OK, ui: {}, tz: 'utc', canAct: false });
    assert.ok(single.needs.open.some(c => c.title === title));
    assert.doesNotMatch(JSON.stringify(single.greeting), /nothing needs you|all clear/i);
  }
  const classic = new Function('attentionData', `
    const isArray = Array.isArray;
    function el(tag, cls, text) { return { text: text || '', children: [], appendChild(x) { this.children.push(x); return x; } }; }
    function viewHead() { return el('div'); } function attentionFresh() { return true; }
    function attentionCard(item) { return el('div', '', item.title + ' ' + item.detail); } function answerOrphans() {}
    function attentionError() {} function attentionEmpty() {} function attentionStale() {} function attentionStaleBanner() {}
    function on() {} ${render}
    const main = el('div'); renderAttention(main, {}); return JSON.stringify(main);
  `)({ items: cards, count: cards.length });
  assert.ok(classic.includes(title) && classic.includes('config-blocked hold: gamma'));
  if (state === 'locked') assert.ok(classic.includes('config-blocked-hold') && classic.includes('beta.json'));
  assert.doesNotMatch(classic, /all clear|nothing needs you/i);
});
