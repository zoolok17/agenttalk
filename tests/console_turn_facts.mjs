// Run the same table as the command tests through both pages, without a browser.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';

const model = createRequire(import.meta.url)('../src/agenttalk/web_static/console2-model.js');
const source = file => readFileSync(new URL('../src/agenttalk/web_static/' + file, import.meta.url), 'utf8');
const classic = source('console.js');
const next = source('console2.js');
const node = () => ({
  children: [],
  setAttribute(key, value) { this[key] = value; },
  appendChild(child) { this.children.push(child); },
});
const scope = { document: { createElement: node }, avatarNode: node };
function load(code, name) {
  const start = code.indexOf('  function ' + name + '(');
  assert.ok(start >= 0);
  runInNewContext(code.slice(start, code.indexOf('\n  }', start) + 4), scope);
}
for (const name of ['el', 'titled', 'appendTurn']) load(classic, name);
assert.ok(classic.includes('appendTurn(card, a)'));
assert.ok(classic.includes('appendTurn(hInfo, a)'));
load(next, 'rosterRow');
const ctx = { nowMs: Date.now(), recent: [], teamIds: [], known: [], project: 'test', tz: 'utc' };
const plain = model.agentView({ name: 'alpha' }, ctx);
for (const [, state, text] of JSON.parse(readFileSync(0, 'utf8'))) {
  const agent = { name: 'alpha', turn_facts: { state, text } };
  const card = node();
  scope.appendTurn(card, agent);
  assert.equal(card.children[0].textContent, text);
  assert.equal(card.children[0].title, text);
  const view = model.agentView(agent, ctx);
  assert.equal(view.state, plain.state);
  assert.equal(view.candidate, plain.candidate);
  const row = scope.rosterRow(view);
  assert.equal(row.children[1].children[2].textContent, text);
  assert.ok(row.title.includes(text));
}
