// Console v2 stream render tests (M3): every kind of needs-you card and every state of it
// (open, deferred, snoozed, locked option, empty evidence), the lead's message, the chat thread
// and the composer, all against the recording DOM. Run: node tests/console2_stream.test.mjs
import assert from 'node:assert/strict';
import { createRunner, texts, walk } from './console2_harness.mjs';
import {
  ATT_ITEM, NOW, agent, busyAgents, busyRecent, env, iso, root,
} from './console2_fixtures.mjs';
import {
  HOSTILE, LEAD, all, app, boot, chips, classOf, header, rail, server, stream,
} from './console2_app.mjs';

const { test, run } = createRunner('console2 stream');
const LATER = 'agenttalk.console2.later';

const calm = () => [root({ project_id: 'proj-a', agents: [agent(LEAD, { since: 3000 })], recent: [env(LEAD, 'x', 'message', 5)] })];
const att = (items) => ({ attention: () => ({ target_root_project_id: 'proj-a', items }) });
const cards = (dom) => classOf(stream(dom), 'c2-card');
const btns = (node) => walk(node).filter((n) => n.tagName === 'BUTTON');
const byText = (node, re) => btns(node).filter((b) => re.test(b.textContent));
const cardText = (card) => texts(card).join(' | ');

// ------------------------------------------------------------ card kinds

test('DECISION: kind, tone, title, evidence, age, locked answer with its CLI hint, and Later', async () => {
  const { dom } = await boot(server({ roots: calm, ...att([ATT_ITEM({ id: 'e1', title: 'Keep the old CSV export?',
    detail: 'rev-3 cold review: FIX \u00b7 two callers still use it', age: 5 * 3600 })]) }));
  const [card] = cards(dom);
  assert.ok(card.className.split(' ').includes('tone-info'));
  assert.equal(classOf(card, 'c2-kind')[0].textContent, 'DECISION');
  assert.equal(classOf(card, 'c2-age')[0].textContent, 'no deadline \u00b7 waiting 5h');
  assert.equal(classOf(card, 'c2-card-title')[0].textContent, 'Keep the old CSV export?');
  assert.equal(classOf(card, 'c2-evidence-text')[0].textContent, 'rev-3 cold review: FIX \u00b7 two callers still use it');
  const [answer] = classOf(card, 'c2-opt');
  assert.equal(answer.textContent, 'Answer \u00b7 CLI only');
  assert.equal(answer.disabled, true);
  assert.equal(answer.getAttribute('aria-disabled'), 'true');
  assert.equal(answer.getAttribute('title'), 'Not available here: CLI only');
  assert.ok(answer.className.split(' ').includes('is-locked'));
  const later = classOf(card, 'c2-later')[0];
  assert.deepEqual([later.textContent, later.disabled], ['Later', false]);
});

test('GATE HOLD, an unknown supervisor kind and OTHER are cards in the warn tone, none dropped', async () => {
  const { dom } = await boot(server({ roots: calm, ...att([
    ATT_ITEM({ id: 'g', source: 'gate', source_label: 'GATE HOLD', title: 'Gate holds', age: 900 }),
    ATT_ITEM({ id: 's', source: 'supervisor', source_label: 'SUPERVISOR HOLD', title: 'Held by supervisor', age: 800 }),
    ATT_ITEM({ id: 'o', source: 'brand_new_source', source_label: '', title: 'Unknown thing', age: 700 }),
  ]) }));
  assert.deepEqual(cards(dom).map((c) => classOf(c, 'c2-kind')[0].textContent), ['GATE HOLD', 'SUPERVISOR HOLD', 'BRAND_NEW_SOURCE']);
  assert.ok(cards(dom).every((c) => c.className.split(' ').includes('tone-warn')));
  assert.ok(all(stream(dom)).includes('Three things need you.'));
});

test('F5 (still open in v2, fix round 2): an eight-letter group renders all five '
  + 'previews, each with both the item_id and the message_id, before the remainder count', async () => {
  const members = Array.from({ length: 5 }, (_, i) => ({
    item_id: `dead_letter:beta:m${i}`, message_id: `m${i}`,
  }));
  const { dom } = await boot(server({ roots: calm, ...att([
    {
      ...ATT_ITEM({ id: 'dead_letter:beta:m0', source: 'deadletter', source_label: 'DEAD LETTER', severity: 'med' }),
      group: {
        kind: 'dead_letter_group', agent: 'beta', member_count: 8, more_count: 3,
        members, project_folder_line: 'Run these from the project folder: D:/proj-a',
        cli_instructions: ['agenttalk dead-letter list --agent beta'],
      },
    },
  ]) }));
  const [card] = cards(dom);
  const notes = classOf(card, 'c2-note').map((n) => n.textContent);
  // Every one of the 5 previews actually renders, each naming BOTH ids.
  members.forEach((m) => {
    assert.ok(notes.some((n) => n.includes(m.item_id) && n.includes(m.message_id)),
      `preview for ${m.item_id} did not render`);
  });
  // The remainder count and the CLI line are present too, each its own line.
  assert.ok(notes.some((n) => n.includes('3 more not shown')));
  // Scope cut (fix round 3): the project folder is its own PROSE line, and
  // no generated command carries --root.
  assert.ok(notes.some((n) => n === 'Run these from the project folder: D:/proj-a'));
  assert.ok(notes.some((n) => n.includes('agenttalk dead-letter list --agent beta')));
  assert.ok(!notes.some((n) => n.includes('--root')), 'no generated command ever carries --root');
  // No Later button on an aggregate card (F1, still true here).
  assert.equal(btns(card).filter((b) => b.className.includes('c2-later')).length, 0);
});

test('LOOKS STUCK: bad tone, fallback evidence, Wait first and live, Restart locked, weaker-evidence note', async () => {
  const { dom } = await boot(server());
  const stuck = cards(dom).find((c) => classOf(c, 'c2-kind')[0].textContent === 'LOOKS STUCK');
  assert.ok(stuck.className.split(' ').includes('tone-bad'));
  assert.equal(classOf(stuck, 'c2-card-title')[0].textContent, 'dev-4 has gone quiet');
  assert.equal(classOf(stuck, 'c2-age')[0].textContent, '14m');
  assert.equal(classOf(stuck, 'c2-evidence-text')[0].textContent, 'Last progress 14m ago \u00b7 no reply sent \u00b7 heartbeat still fresh');
  assert.equal(classOf(stuck, 'c2-note')[0].textContent, 'Weaker evidence: process status isn\u2019t visible yet, so Wait comes first.');
  const [wait, restart] = classOf(stuck, 'c2-opt');
  assert.deepEqual([wait.textContent, wait.disabled, wait.className.includes('is-primary')], ['Wait 10 min', false, true]);
  assert.deepEqual([restart.textContent, restart.disabled], ['Restart with context \u00b7 CLI only', true]);
  assert.equal(restart.getAttribute('title'), 'Not available here: CLI only');
});

test('a served answer option is shown disabled with the read-only reason; the label is visible', async () => {
  const { dom } = await boot(server({ roots: calm, ...att([ATT_ITEM({ id: 'a', answerable: true, options: ['Raise to 54 \u20ac', 'Keep 44 \u20ac'] })]) }));
  const opts = classOf(cards(dom)[0], 'c2-opt');
  assert.deepEqual(opts.map((o) => o.textContent), ['Raise to 54 \u20ac \u00b7 read-only', 'Keep 44 \u20ac \u00b7 read-only']);
  assert.ok(opts.every((o) => o.disabled === true));
  opts[0].click();   // a disabled control fires nothing
  assert.equal(cards(dom).length, 1);
});

test('empty evidence: the card stays, and says "No evidence recorded"', async () => {
  const { dom } = await boot(server({ roots: calm, ...att([ATT_ITEM({ id: 'x', detail: '' })]) }));
  const [card] = cards(dom);
  const ev = classOf(card, 'c2-evidence-text')[0];
  assert.equal(ev.textContent, 'No evidence recorded');
  assert.ok(ev.className.split(' ').includes('is-missing'));
});

test('order: stuck first, then the oldest waiting', async () => {
  const { dom } = await boot(server({ ...att([ATT_ITEM({ id: 'new', title: 'Newer', age: 100 }), ATT_ITEM({ id: 'old', title: 'Older', age: 90000 })]) }));
  assert.deepEqual(cards(dom).map((c) => classOf(c, 'c2-card-title')[0].textContent), ['dev-4 has gone quiet', 'Older', 'Newer']);
});

// ------------------------------------------------------------ Later / deferred

const one = { roots: calm, ...att([ATT_ITEM({ id: 'e1', title: 'Only question', age: 3600 })]) };
const deferredLine = (dom) => classOf(stream(dom), 'c2-deferred')[0];

test('Later defers the card: it leaves the list but stays open, counted and recoverable', async () => {
  const { dom, store } = await boot(server(one));
  assert.equal(cards(dom).length, 1);
  classOf(cards(dom)[0], 'c2-later')[0].click();
  assert.equal(cards(dom).length, 0);
  assert.equal(deferredLine(dom).textContent, '1 deferred \u00b7 still open, not dismissed \u00b7 show');
  assert.ok(all(stream(dom)).includes('Nothing new needs you.'));
  assert.ok(all(stream(dom)).includes('1 item is deferred: still open, not dismissed.'));
  assert.ok(!all(stream(dom)).includes('All quiet.'), 'a deferred item is never "all quiet"');
  const saved = JSON.parse(store.get(LATER));
  assert.deepEqual(Object.keys(saved.deferred['proj-a']), ['e1']);
  assert.equal(typeof saved.deferred['proj-a'].e1, 'number');
});

test('"show" brings every deferred card back, and the store is emptied', async () => {
  const { dom, store } = await boot(server({ roots: calm, ...att([ATT_ITEM({ id: 'a', title: 'A', age: 900 }), ATT_ITEM({ id: 'b', title: 'B', age: 800 })]) }));
  classOf(cards(dom)[0], 'c2-later')[0].click();
  classOf(cards(dom)[0], 'c2-later')[0].click();
  assert.equal(cards(dom).length, 0);
  assert.equal(deferredLine(dom).textContent, '2 deferred \u00b7 still open, not dismissed \u00b7 show');
  deferredLine(dom).click();
  assert.deepEqual(cards(dom).map((c) => classOf(c, 'c2-card-title')[0].textContent), ['A', 'B']);
  assert.equal(deferredLine(dom), undefined);
  assert.deepEqual(Object.keys(JSON.parse(store.get(LATER)).deferred['proj-a'] || {}), []);
});

test('a deferral survives a reload of the page', async () => {
  const first = await boot(server(one));
  classOf(cards(first.dom)[0], 'c2-later')[0].click();
  const { dom } = await boot(server(one), { storage: { [LATER]: first.store.get(LATER) } });
  assert.equal(cards(dom).length, 0);
  assert.equal(deferredLine(dom).textContent, '1 deferred \u00b7 still open, not dismissed \u00b7 show');
});

test('deferring in one team does not defer the same id in another', async () => {
  const two = () => [root({ project_id: 'a', agents: [agent(LEAD)], recent: [env(LEAD, 'x', 'message', 5)] }),
    root({ label: 'second', project_id: 'b', agents: [agent('claude-second-lead')], recent: [env('claude-second-lead', 'x', 'message', 5)] })];
  const srv = server({ roots: two, attention: (id) => ({ target_root_project_id: id, items: [ATT_ITEM({ id: 'same', title: 'Shared id' })] }),
    chat: (id) => ({ target_root_project_id: id, available: true, lead: LEAD, messages: [] }) });
  const { dom } = await boot(srv);
  classOf(cards(dom)[0], 'c2-later')[0].click();
  assert.equal(cards(dom).length, 0);
  chips(dom)[1].click();
  for (let i = 0; i < 12; i++) await new Promise((r) => setTimeout(r, 0));
  assert.equal(cards(dom).length, 1, 'the second team still shows its card');
});

test('the needs badge reflects the server active_count; a Later does not lower it', async () => {
  // F1 (build round #273, fix round 1): a LOCAL defer is "put this off in this
  // browser" - the item is still genuinely active, so the badge (sourced from
  // the server's active_count) must not drop just because one browser put it
  // off. The deferred line is the separate, LOCAL presentation of that choice.
  const { dom } = await boot(server({ roots: calm, ...att([ATT_ITEM({ id: 'a', age: 900 }), ATT_ITEM({ id: 'b', age: 800 })]) }));
  assert.equal(chips(dom)[0].children[2].textContent, '2');
  classOf(cards(dom)[0], 'c2-later')[0].click();
  assert.equal(chips(dom)[0].children[2].textContent, '2');
  assert.equal(deferredLine(dom).textContent, '1 deferred \u00b7 still open, not dismissed \u00b7 show');
});

test('Later still works when storage is unavailable, for this page', async () => {
  const { dom } = await boot(server(one), { storageThrows: true });
  classOf(cards(dom)[0], 'c2-later')[0].click();
  assert.equal(cards(dom).length, 0);
  deferredLine(dom).click();
  assert.equal(cards(dom).length, 1);
});

test('hostile or junk stored state is ignored, never trusted', async () => {
  const junk = [
    'not json', '[]', '"x"', 'null', '{"deferred":[1,2],"snoozed":"x"}',
    '{"deferred":{"proj-a":{"e1":"soon","__proto__":1}},"snoozed":{"proj-a":{"e1":null}}}',
    '{"deferred":{"proj-a":{"e1":' + (NOW - 400 * 86400e3) + '}}}',      // older than 30 days
    '{"deferred":{"__proto__":{"e1":' + NOW + '}}}',
  ];
  for (const raw of junk) {
    const { dom } = await boot(server(one), { storage: { [LATER]: raw } });
    assert.equal(cards(dom).length, 1, raw);
    assert.equal(deferredLine(dom), undefined, raw);
    assert.equal({}.e1, undefined, 'no prototype pollution');
  }
});

test('a card id that is "__proto__" is just an id', async () => {
  const { dom } = await boot(server({ roots: calm, ...att([ATT_ITEM({ id: '__proto__', title: 'Odd id' })]) }));
  classOf(cards(dom)[0], 'c2-later')[0].click();
  assert.equal(cards(dom).length, 0);
  assert.equal(({}).polluted, undefined);
  deferredLine(dom).click();
  assert.equal(cards(dom).length, 1);
});

// ------------------------------------------------------------------ Wait 10 min

test('Wait 10 min hides the stuck card, lists it as waiting, and the card returns when the wait ends', async () => {
  // keep every heartbeat fresh as the clock moves, so only the snooze decides whether the card shows
  const srv = server({ roots: () => [root({ project_id: 'proj-a', operator_facing: LEAD, recent: busyRecent(),
    agents: busyAgents().map((a) => ({ ...a, last_seen: new Date(NOW + srv.clock.perf - 20e3).toISOString() })) })] });
  const { dom, clock, fire, store } = await boot(srv);
  const stuck = () => cards(dom).find((c) => classOf(c, 'c2-kind')[0].textContent === 'LOOKS STUCK');
  // F9 (fix round 2): snoozing ("Wait 10 min") changes what is SHOWN, never
  // what is COUNTED - the badge must read the same before and after.
  const badge = () => chips(dom)[0].children[2].textContent;
  const before = badge();
  byText(stuck(), /^Wait 10 min$/)[0].click();
  assert.equal(stuck(), undefined);
  assert.ok(all(stream(dom)).includes('dev-4 \u00b7 waiting'));
  assert.ok(/Snoozed until \d\d:\d\d/.test(all(stream(dom))));
  assert.deepEqual(Object.keys(JSON.parse(store.get(LATER)).snoozed['proj-a']), ['stuck:codex-agenttalk-developer-4']);
  assert.equal(badge(), before, 'the snoozed stuck incident is still counted, not just still shown');
  clock.perf += 9 * 60e3;
  await fire((ms) => ms < 5000);
  assert.equal(stuck(), undefined, 'still waiting after 9 minutes');
  assert.equal(badge(), before, 'still counted while waiting');
  clock.perf += 2 * 60e3;
  await fire((ms) => ms < 5000);
  assert.ok(stuck(), 'back after 11 minutes');
  assert.equal(badge(), before, 'and still counted once it is back');
});

// ------------------------------------------------------------ lead message and chat

const THREAD = [
  { id: 'c1', from: 'operator', to: LEAD, body: 'Any news?', ts: iso(900) },
  { id: 'c2', from: LEAD, to: 'operator', body: 'Three things need you.', ts: iso(600) },
];
const chatOf = (messages) => ({ chat: () => ({ target_root_project_id: 'proj-a', available: true, operator: 'operator', lead: LEAD, messages }) });

test('the lead\u2019s latest message: a hexagon avatar with the runtime badge, body, who and when', async () => {
  const { dom } = await boot(server({ roots: calm, ...chatOf(THREAD) }));
  const lead = classOf(stream(dom), 'c2-lead')[0];
  const avatar = classOf(lead, 'c2-lead-avatar')[0];
  assert.ok(avatar.className.split(' ').includes('c2-avatar'));
  assert.equal(classOf(avatar, 'c2-avatar-img')[0].getAttribute('src'), '/static/avatars/hexagon-architect.png');
  assert.equal(classOf(avatar, 'c2-avatar-badge')[0].textContent, 'C');
  assert.equal(avatar.getAttribute('title'), LEAD, '06-RULES: the full name is always in the tooltip');
  assert.equal(classOf(lead, 'c2-lead-body')[0].textContent, 'Three things need you.');
  assert.equal(classOf(lead, 'c2-meta')[0].textContent, 'lead \u00b7 10m ago');
});

test('the chat thread: both sides, yours on the right, oldest first', async () => {
  const { dom } = await boot(server({ roots: calm, ...chatOf(THREAD) }));
  const msgs = classOf(stream(dom), 'c2-msg');
  assert.deepEqual(msgs.map((m) => m.className.split(' ')[1]), ['is-you', 'is-lead']);
  assert.deepEqual(msgs.map((m) => classOf(m, 'c2-bubble')[0].textContent), ['Any news?', 'Three things need you.']);
  assert.deepEqual(msgs.map((m) => classOf(m, 'c2-meta')[0].textContent), ['you \u00b7 15m ago', 'lead \u00b7 10m ago']);
  assert.equal(classOf(stream(dom), 'c2-thread')[0].getAttribute('role'), 'log');
});

test('the thread scrolls to the end on the first draw and on a NEW message only', async () => {
  const msgs = THREAD.slice();
  const srv = server({ roots: calm, chat: () => ({ target_root_project_id: 'proj-a', available: true, operator: 'operator', lead: LEAD, messages: msgs.slice() }) });
  const { dom, clock, fire } = await boot(srv);
  const log = () => classOf(stream(dom), 'c2-thread')[0];
  assert.equal(log().scrollTop, log().scrollHeight, 'first draw: at the end');
  log().scrollTop = 40;                              // the operator scrolled up to read
  clock.perf += 120e3;                               // a redraw for an unrelated reason (ages moved)
  await fire((ms) => ms < 5000);
  assert.equal(log().scrollTop, 40, 'kept where it was');
  msgs.push({ id: 'c3', from: LEAD, to: 'operator', body: 'A new one', ts: iso(-100) });
  await fire((ms) => ms < 5000);
  assert.equal(log().scrollTop, log().scrollHeight, 'a new message scrolls to the end');
});

test('chat text is drawn as text: hostile bodies, and no chat at all draws no thread', async () => {
  const { dom } = await boot(server({ roots: calm, ...chatOf([{ id: 'h', from: LEAD, to: 'operator', body: HOSTILE, ts: iso(3) }]) }));
  assert.ok(all(stream(dom)).includes(HOSTILE));
  assert.deepEqual(dom.violations, []);
  const empty = await boot(server({ roots: calm, ...chatOf([]) }));
  assert.equal(classOf(stream(empty.dom), 'c2-chat').length, 0);
});

// -------------------------------------------------------------------- composer

test('the composer: pinned last, disabled, with the reason; nothing can be sent', async () => {
  const { dom } = await boot(server({ roots: calm, ...chatOf(THREAD) }));
  const composer = classOf(stream(dom), 'c2-composer')[0];
  assert.strictEqual(stream(dom).children[stream(dom).children.length - 1], composer, 'last child: it sticks to the bottom');
  const input = classOf(composer, 'c2-composer-input')[0];
  assert.deepEqual([input.tagName, input.disabled, input.getAttribute('placeholder'), input.getAttribute('aria-label')],
    ['INPUT', true, 'Message the lead   ( / )', 'Message the lead']);
  const send = classOf(composer, 'c2-send')[0];
  assert.deepEqual([send.textContent, send.disabled], ['Send', true]);
  send.click();
  assert.equal(classOf(composer, 'c2-composer-reason')[0].textContent, 'Messaging the lead is not available in this read-only view. Use the classic console or the CLI.');
});

test('the composer says the team is offline when it is', async () => {
  const srv = server({ roots: calm, ...chatOf(THREAD) });
  const { dom, fire } = await boot(srv);
  srv.down = true;
  await fire((ms) => ms < 5000);
  assert.equal(classOf(stream(dom), 'c2-composer-reason')[0].textContent, 'Paused \u2014 the lead can\u2019t receive while the team is offline.');
});

// ------------------------------------------------------- what can act, and what cannot

test('the only enabled controls in the stream are Later, Wait 10 min and the deferred line; no GO anywhere', async () => {
  const { dom } = await boot(server({ ...att([ATT_ITEM({ id: 'a', answerable: true, options: ['Keep it', 'Remove it'] }), ATT_ITEM({ id: 'b', detail: '' })]),
    ...{ chat: chatOf(THREAD).chat } }));
  const enabled = btns(stream(dom)).filter((b) => !b.disabled).map((b) => b.textContent);
  assert.ok(enabled.length > 0);
  assert.ok(enabled.every((t) => t === 'Later' || t === 'Wait 10 min' || /deferred/.test(t)), enabled.join(' / '));
  const page = [stream(dom), rail(dom)].flatMap((n) => texts(n));
  assert.ok(!page.some((t) => /\bGO\b/.test(t)));
  const inputs = walk(stream(dom)).filter((n) => ['INPUT', 'TEXTAREA', 'FORM', 'A'].includes(n.tagName));
  assert.ok(inputs.every((n) => n.tagName === 'INPUT' && n.disabled), 'the composer input is the only field, and it is disabled');
});

test('every option and control label from a feed is text, and no element gets a forbidden attribute', async () => {
  const { dom } = await boot(server({ roots: calm, ...att([ATT_ITEM({ id: HOSTILE, title: HOSTILE, detail: HOSTILE, agent: HOSTILE,
    source_label: HOSTILE, source: 'brand_new_source', answerable: true, options: [HOSTILE, HOSTILE + '2'] })]), ...chatOf([{ id: 'h', from: LEAD, to: 'operator', body: HOSTILE, ts: iso(3) }]) }));
  assert.deepEqual(dom.violations, []);
  const html = walk(stream(dom));
  assert.ok(html.some((n) => n.textContent.includes(HOSTILE)));
  for (const n of html) {
    if (n.tagName === 'IMG' && n.getAttribute('src')) {
      assert.match(n.getAttribute('src'), /^\/static\/avatars\/[a-z0-9-]+\.png$/, 'the only allowed src shape');
      assert.equal(n.getAttribute('alt'), '');
    }
    assert.ok(!Object.keys(n.attributes).some((k) => k.startsWith('on') || k === 'style' || k === 'href'
      || (k === 'src' && n.tagName !== 'IMG')));
    assert.ok(/^[a-z0-9 _:-]*$/i.test(n.className), 'fixed class vocabulary: ' + n.className);
  }
});

test('the stream keeps its scroll position across a redraw', async () => {
  const { dom, clock, fire } = await boot(server({ ...att([ATT_ITEM({ id: 'a' })]) }));
  stream(dom).scrollTop = 123;
  clock.perf += 120e3;
  await fire((ms) => ms < 5000);
  assert.equal(stream(dom).scrollTop, 123);
});

test('the busy scenario still reads end to end with the M3 controls', async () => {
  const { dom } = await boot(server({ ...att([ATT_ITEM({ id: 'e1', age: 5 * 3600 })]), ...chatOf(THREAD) }));
  const s = all(stream(dom));
  for (const want of ['Two things need you.', 'LOOKS STUCK', 'DECISION', 'ALSO HAPPENING', 'LEAD CHAT', 'Later']) assert.ok(s.includes(want), want);
  assert.ok(all(rail(dom)).includes('USAGE WINDOWS'));
  assert.equal(app(dom).className, '');
});

// ============================================================ M3 fix round

// ---- F1: the thread is scrolled AFTER it is in the document (a detached element has no scroll layout)

const manyMsgs = (n) => Array.from({ length: n }, (_, i) => ({ id: 'm' + String(i).padStart(3, '0'), from: i % 3 === 0 ? 'operator' : LEAD,
  to: LEAD, body: 'Message number ' + i, ts: iso(3600 - i * 60) }));

test('F1: with 30 messages the first draw is scrolled to the end (the element is attached when it scrolls)', async () => {
  const { dom } = await boot(server({ roots: calm, ...chatOf(manyMsgs(30)) }));
  const log = classOf(stream(dom), 'c2-thread')[0];
  assert.equal(log.isConnected, true);
  assert.equal(log.scrollTop, log.scrollHeight);
  assert.ok(log.scrollTop > 0);
});

test('F1: a scrolled-up thread keeps its position across a normal age redraw, and the node is kept', async () => {
  const { dom, clock, fire } = await boot(server({ roots: calm, ...chatOf(manyMsgs(30)) }));
  const log = () => classOf(stream(dom), 'c2-thread')[0];
  const before = log();
  before.scrollTop = 250;
  clock.perf += 120e3;                       // ages move; no new message
  await fire((ms) => ms < 5000);
  assert.strictEqual(log(), before, 'the thread element itself is kept, not rebuilt');
  assert.equal(log().scrollTop, 250);
});

test('F1: a new message scrolls to the end, an unchanged thread does not', async () => {
  const msgs = manyMsgs(30);
  const srv = server({ roots: calm, chat: () => ({ target_root_project_id: 'proj-a', available: true, operator: 'operator', lead: LEAD, messages: msgs.slice() }) });
  const { dom, clock, fire } = await boot(srv);
  const log = () => classOf(stream(dom), 'c2-thread')[0];
  log().scrollTop = 250;
  await fire((ms) => ms < 5000);
  assert.equal(log().scrollTop, 250);
  msgs.push({ id: 'm999', from: LEAD, to: 'operator', body: 'brand new', ts: iso(-clock.perf / 1000) });
  await fire((ms) => ms < 5000);
  assert.equal(log().children.length, 31);
  assert.equal(log().scrollTop, log().scrollHeight);
});

// ---- #1121: the conversation opens at the newest message when it was hidden at first (another page or tab)

function showRoute(sandbox, windowEvents, hash) {
  sandbox.location.hash = hash;
  (windowEvents.hashchange || []).forEach((fn) => fn());
}

test('#1121: a thread first drawn while its page is hidden (board route) opens at the newest message when shown', async () => {
  const { dom, sandbox, windowEvents } = await boot(server({ roots: calm, ...chatOf(manyMsgs(30)) }), { hash: '#board' });
  const log = classOf(stream(dom), 'c2-thread')[0];
  assert.equal(stream(dom).hidden, true, 'the conversation is behind the board');
  showRoute(sandbox, windowEvents, '#conversation');
  assert.equal(stream(dom).hidden, false);
  assert.equal(log.scrollTop, log.scrollHeight, 'the newest message, not the oldest');
  assert.ok(log.scrollTop > 0);
});

test('#1121: scrolled up, then another page and back: it stays where it was', async () => {
  const { dom, sandbox, windowEvents } = await boot(server({ roots: calm, ...chatOf(manyMsgs(30)) }));
  const log = classOf(stream(dom), 'c2-thread')[0];
  log.scrollTop = 250;
  (log.listeners.scroll || []).forEach((fn) => fn());   // the browser's scroll event
  showRoute(sandbox, windowEvents, '#board');
  showRoute(sandbox, windowEvents, '#conversation');
  assert.equal(log.scrollTop, 250);
});

function hiddenArrival({ scrolledUp }) {
  return async () => {
    const msgs = manyMsgs(30);
    const srv = server({ roots: calm, chat: () => ({ target_root_project_id: 'proj-a', available: true, operator: 'operator', lead: LEAD, messages: msgs.slice() }) });
    const { dom, clock, fire, sandbox, windowEvents } = await boot(srv);
    const log = () => classOf(stream(dom), 'c2-thread')[0];
    const thread = log();
    if (scrolledUp) { thread.scrollTop = 250; (thread.listeners.scroll || []).forEach((fn) => fn()); }
    showRoute(sandbox, windowEvents, '#board');   // the conversation is hidden now
    msgs.push({ id: 'm999', from: LEAD, to: 'operator', body: 'arrived while hidden', ts: iso(-clock.perf / 1000) });
    await fire((ms) => ms < 5000);
    assert.strictEqual(log(), thread);
    assert.equal(log().children.length, 31);
    showRoute(sandbox, windowEvents, '#conversation');
    return log();
  };
}

test('#1121: a message that arrives while the conversation is hidden: someone at the bottom sees it', async () => {
  const log = await hiddenArrival({ scrolledUp: false })();
  assert.equal(log.scrollTop, log.scrollHeight);
});

test('#1121: a message that arrives while the conversation is hidden: someone who had scrolled up stays there', async () => {
  const log = await hiddenArrival({ scrolledUp: true })();
  assert.equal(log.scrollTop, 250);
});

test('#1121: a window width or a tab that shows the thread later (a resize) carries out the wish too', async () => {
  const { dom, windowEvents } = await boot(server({ roots: calm, ...chatOf(manyMsgs(30)) }), { hash: '#board' });
  const log = classOf(stream(dom), 'c2-thread')[0];
  stream(dom).hidden = false;                        // something other than the route shows it
  (windowEvents.resize || []).forEach((fn) => fn());
  assert.equal(log.scrollTop, log.scrollHeight);
});

// The place belongs to each team's conversation, not to the page element they share.
const twoTeamChat = (extra = {}) => {
  const msgs = { 'proj-a': manyMsgs(30), 'proj-b': manyMsgs(30).map((m) => ({ ...m, id: 'b' + m.id })) };
  const srv = server({ roots: () => [
    root({ project_id: 'proj-a', label: 'Alpha', agents: [agent(LEAD, { since: 3000 })], recent: [env(LEAD, 'x', 'message', 5)] }),
    root({ project_id: 'proj-b', label: 'Beta', agents: [agent(LEAD, { since: 3000 })], recent: [env(LEAD, 'x', 'message', 5)] }),
  ], chat: (id) => ({ target_root_project_id: id, available: true, operator: 'operator', lead: LEAD,
    messages: extra.gap && extra.gap() ? [] : msgs[id].slice() }) });
  return { srv, msgs };
};
const scrolledTo = (log, y) => { log.scrollTop = y; (log.listeners.scroll || []).forEach((fn) => fn()); };
const settle = (fire) => fire((ms) => ms < 5000);

test('#1121: each team keeps its own place; a team not seen before opens at its newest message', async () => {
  const { srv } = twoTeamChat();
  const { dom, fire } = await boot(srv);
  const log = () => classOf(stream(dom), 'c2-thread')[0];
  scrolledTo(log(), 250);                       // Alpha, read at 250
  key(dom, '2'); await settle(fire);            // Beta: never seen
  assert.equal(log().scrollTop, log().scrollHeight, 'Beta opens at its newest message, not at Alpha\'s place');
  key(dom, '1'); await settle(fire);
  assert.equal(log().scrollTop, 250, 'Alpha is where it was left');
});

function answerWhileAway({ scrolledUp }) {
  return async () => {
    const { srv, msgs } = twoTeamChat();
    const real = srv.fetch;
    let held = null;
    srv.fetch = (url, init) => (held && url.includes('/api/lead-chat') && url.includes('proj-a')
      ? new Promise((resolve) => { held = () => resolve(real(url, init)); }) : real(url, init));
    const { dom, fire } = await boot(srv);
    const log = () => classOf(stream(dom), 'c2-thread')[0];
    if (scrolledUp) scrolledTo(log(), 250);
    held = true; await settle(fire);              // Alpha's next chat request is on its way, unanswered
    assert.equal(typeof held, 'function');
    key(dom, '2'); await settle(fire);            // Beta is on the screen
    msgs['proj-a'].push({ id: 'm999', from: LEAD, to: 'operator', body: 'Alpha answered while Beta was open', ts: iso(-1) });
    held();                                       // Alpha's answer lands now
    for (let i = 0; i < 12; i++) await new Promise((r) => setTimeout(r, 0));
    key(dom, '1');                                // back at Alpha, whose newest message is new
    for (let i = 0; i < 3; i++) await new Promise((r) => setTimeout(r, 0));
    assert.equal(log().children.length, 31);
    return log();
  };
}

test('#1121: team A answers while team B is open: a reader who had scrolled A up finds it where it was', async () => {
  assert.equal((await answerWhileAway({ scrolledUp: true })()).scrollTop, 250);
});

test('#1121: team A answers while team B is open: a reader who was at the bottom of A is at the bottom', async () => {
  const log = await answerWhileAway({ scrolledUp: false })();
  assert.equal(log.scrollTop, log.scrollHeight);
});

test('#1121: a short fault (no conversation for a moment) and the same messages back: the reader stays where they were', async () => {
  let gap = false;
  const { srv } = twoTeamChat({ gap: () => gap });
  const { dom, fire } = await boot(srv);
  const log = () => classOf(stream(dom), 'c2-thread')[0];
  scrolledTo(log(), 250);
  gap = true; await settle(fire);
  assert.equal(classOf(stream(dom), 'c2-thread').length, 0);
  gap = false; await settle(fire);
  assert.equal(log().scrollTop, 250);
});

test('#1121: a browser tab in the background does not move the reader, and a reader at the bottom is at the end on return', async () => {
  for (const { up, want } of [{ up: true, want: () => 250 }, { up: false, want: (log) => log.scrollHeight }]) {
    const msgs = manyMsgs(30);
    const srv = server({ roots: calm, chat: () => ({ target_root_project_id: 'proj-a', available: true, operator: 'operator', lead: LEAD, messages: msgs.slice() }) });
    const { dom, clock, fire } = await boot(srv);
    const log = classOf(stream(dom), 'c2-thread')[0];
    if (up) scrolledTo(log, 250);
    dom.document.hidden = true;                  // the browser tab is in the background
    msgs.push({ id: 'm999', from: LEAD, to: 'operator', body: 'while away', ts: iso(-clock.perf / 1000) });
    await settle(fire);
    assert.equal(log.children.length, 31);
    if (up) assert.equal(log.scrollTop, 250, 'nothing moves while the tab is in the background');
    dom.document.hidden = false; dom.document.dispatch('visibilitychange', {});
    assert.equal(log.scrollTop, want(log), up ? 'a reader who scrolled up stays' : 'back on the page: the newest message');
  }
});

// The phone as the stylesheet makes it: #app's data-c2-tab hides the conversation on Needs you and the whole
// stream on Team; the scroll lands a fraction of a pixel short of the end, as on a scaled screen.
const phoneChat = async () => {
  const msgs = manyMsgs(30);
  const srv = server({ roots: calm, chat: () => ({ target_root_project_id: 'proj-a', available: true, operator: 'operator', lead: LEAD, messages: msgs.slice() }) });
  const opened = await boot(srv, { narrow: true });
  opened.dom.document.pixelFuzz = 0.5;
  const log = classOf(stream(opened.dom), 'c2-thread')[0];
  assert.equal(log.getClientRects().length, 0, 'on the Needs you tab the conversation has no layout');
  return { ...opened, msgs, log };
};
const atEnd = (log) => log.scrollHeight - log.scrollTop - log.clientHeight <= 4;

test('#1121 phone: the first tap on Lead shows the newest message at once; scrolled up, a poll leaves it there', async () => {
  const { dom, fire, log } = await phoneChat();
  tabBtn(dom, /^Lead/).click();                 // look before any timer runs
  assert.equal(log.getClientRects().length, 1);
  assert.ok(atEnd(log) && log.scrollTop > 0, 'the newest message, not the oldest');
  scrolledTo(log, 250);
  await settle(fire);                           // a poll; the wish must be spent
  assert.equal(log.scrollTop, 250);
});

test('#1121 phone: someone at the end (a scaled screen lands short of it) still sees a message that came while away', async () => {
  const { dom, clock, fire, msgs, log } = await phoneChat();
  tabBtn(dom, /^Lead/).click();
  tabBtn(dom, /^Team/).click();                 // the whole stream is hidden
  msgs.push({ id: 'm999', from: LEAD, to: 'operator', body: 'while away', ts: iso(-clock.perf / 1000) });
  await settle(fire);
  assert.equal(log.children.length, 31);
  tabBtn(dom, /^Lead/).click();
  assert.ok(atEnd(log), 'the newest message');
});

// ---- F2: a routine redraw must not take keyboard focus away from a control in the stream

const focusKey = (dom) => dom.document.activeElement.getAttribute('data-c2-focus');
// items whose age grows with the server's clock, like a real queue
const twoCardsFor = () => {
  const srv = server({ roots: calm, attention: () => ({ target_root_project_id: 'proj-a', items: [
    ATT_ITEM({ id: 'a', title: 'A', age: 900 + srv.clock.perf / 1000 }), ATT_ITEM({ id: 'b', title: 'B', age: 800 + srv.clock.perf / 1000 })] }) });
  return srv;
};

test('F2: focus on a Later button survives an age redraw (same card, same action)', async () => {
  const { dom, clock, fire } = await boot(twoCardsFor());
  const laterA = classOf(cards(dom)[0], 'c2-later')[0];
  laterA.focus();
  assert.strictEqual(dom.document.activeElement, laterA);
  clock.perf += 120e3;                                   // "waiting 15m" -> "waiting 17m": the stream redraws
  await fire((ms) => ms < 5000);
  assert.ok(all(stream(dom)).includes('waiting 17m'), 'the redraw really happened');
  const now = dom.document.activeElement;
  assert.equal(now.tagName, 'BUTTON');
  assert.equal(now.textContent, 'Later');
  assert.equal(now.isConnected, true);
  assert.equal(focusKey(dom), 'proj-a|a|later');
});

test('F2: focus on Wait 10 min survives a feed redraw (a new chat message arrives)', async () => {
  const msgs = THREAD.slice();
  const srv = server({ chat: () => ({ target_root_project_id: 'proj-a', available: true, operator: 'operator', lead: LEAD, messages: msgs.slice() }) });
  const { dom, clock, fire } = await boot(srv);
  const wait = byText(stream(dom), /^Wait 10 min$/)[0];
  wait.focus();
  msgs.push({ id: 'c9', from: LEAD, to: 'operator', body: 'fresh word', ts: iso(-clock.perf / 1000) });
  await fire((ms) => ms < 5000);
  assert.ok(all(stream(dom)).includes('fresh word'));
  assert.equal(focusKey(dom), 'proj-a|stuck:codex-agenttalk-developer-4|wait');
});

test('F2: focus on the deferred "show" button survives an age redraw', async () => {
  const { dom, clock, fire } = await boot(server(one));
  classOf(cards(dom)[0], 'c2-later')[0].click();
  const show = deferredLine(dom);
  show.focus();
  clock.perf += 120e3;
  await fire((ms) => ms < 5000);
  assert.equal(focusKey(dom), 'proj-a|deferred|show');
});

test('F2: the focused button is not replaced at all when only text changed', async () => {
  const { dom, clock, fire } = await boot(twoCardsFor());
  const laterA = classOf(cards(dom)[0], 'c2-later')[0];
  laterA.focus();
  clock.perf += 120e3;
  await fire((ms) => ms < 5000);
  assert.strictEqual(dom.document.activeElement, laterA, 'same element: no flicker, no re-announcement');
});

test('F2: deliberate fallback when the focused card goes away: the next card, then the previous, then the deferred line', async () => {
  const { dom } = await boot(twoCardsFor());
  classOf(cards(dom)[0], 'c2-later')[0].focus();
  classOf(cards(dom)[0], 'c2-later')[0].click();         // Later on card A: it leaves, B slides up
  assert.equal(focusKey(dom), 'proj-a|b|later', 'the next card’s Later');
  classOf(cards(dom)[0], 'c2-later')[0].click();         // Later on the last card
  assert.equal(focusKey(dom), 'proj-a|deferred|show', 'the deferred line, which is where the card went');
  deferredLine(dom).click();                             // show: both come back, the button is gone
  assert.equal(dom.document.activeElement.tagName, 'BUTTON');
  assert.equal(dom.document.activeElement.textContent, 'Later', 'a Later button again, never the page');
});

test('F2: focus outside the stream is never taken by a redraw', async () => {
  const { dom, clock, fire } = await boot(twoCardsFor());
  const paper = walk(dom.document.getElementById('c2-header')).find((n) => n.textContent === 'Paper');
  paper.focus();
  clock.perf += 120e3;
  await fire((ms) => ms < 5000);
  assert.strictEqual(dom.document.activeElement, paper);
});

test('F2: with nothing left to focus the stream itself takes it, not the page', async () => {
  const srv = twoCardsFor();
  const { dom, fire } = await boot(srv);
  classOf(cards(dom)[0], 'c2-later')[0].focus();
  srv.attention = () => ({ target_root_project_id: 'proj-a', items: [] });          // both cards resolved elsewhere
  await fire((ms) => ms < 5000);
  assert.equal(cards(dom).length, 0);
  assert.strictEqual(dom.document.activeElement, stream(dom));
  assert.equal(stream(dom).getAttribute('tabindex'), '-1');
});

// ---- F3: a deferral belongs to the incident it was made for

const HB = (srv) => new Date(NOW + srv.clock.perf - 20e3).toISOString();
const stall = (srv, o) => root({ project_id: 'proj-a', operator_facing: LEAD, recent: [env(LEAD, 'x', 'message', 5)], agents: [
  agent(LEAD, { since: 3000 }),
  { ...agent('codex-agenttalk-developer-4', o), last_seen: HB(srv) }] });
const at = (srv, ageSeconds) => Math.round(ageSeconds - srv.clock.perf / 1000);     // health ages are relative to NOW
const stuckCard = (dom) => cards(dom).find((c) => classOf(c, 'c2-kind')[0].textContent === 'LOOKS STUCK');

test('F3: Later on one stalled turn does not hide a different stalled turn 15 minutes after recovery', async () => {
  let mode = 'stalled';
  const srv = server({ roots: () => [mode === 'stalled' ? stall(srv, { state: 'working_silent', since: at(srv, 1800), progress: at(srv, 840) })
    : (mode === 'idle' ? stall(srv, { state: 'idle_waiting', since: at(srv, 30) })
      : stall(srv, { state: 'working_silent', since: at(srv, 660) }))] });
  const { dom, clock, fire, store } = await boot(srv);
  assert.ok(stuckCard(dom), 'the first stall raises a card');
  classOf(stuckCard(dom), 'c2-later')[0].click();
  assert.equal(stuckCard(dom), undefined);
  assert.equal(deferredLine(dom).textContent, '1 deferred · still open, not dismissed · show');
  assert.deepEqual(Object.keys(JSON.parse(store.get(LATER)).deferred['proj-a']), ['stuck:codex-agenttalk-developer-4']);

  mode = 'idle';                                        // the agent recovers
  clock.perf += 5000;
  await fire((ms) => ms < 5000);
  assert.equal(deferredLine(dom), undefined, 'the deferred line goes with the recovery');
  assert.deepEqual(Object.keys(JSON.parse(store.get(LATER)).deferred['proj-a'] || {}), [], 'and so does the stored deferral');

  clock.perf += 15 * 60e3;                              // 15 minutes later, a different turn goes silent
  mode = 'silent-again';
  await fire((ms) => ms < 5000);
  clock.perf += 2000;
  await fire((ms) => ms < 5000);
  const card = stuckCard(dom);
  assert.ok(card, 'the new stall raises its own card');
  assert.equal(deferredLine(dom), undefined);
  assert.equal(chips(dom)[0].children[2].textContent, '1', 'and it counts in the needs badge');
});

test('F3: a deferral made in an earlier session cannot hide a turn that began after it', async () => {
  const srv = server({ roots: () => [stall(srv, { state: 'working_silent', since: at(srv, 660) })] });
  const oldDeferral = { deferred: { 'proj-a': { 'stuck:codex-agenttalk-developer-4': NOW - 3600e3 } }, snoozed: {} };
  const { dom } = await boot(srv, { storage: { [LATER]: JSON.stringify(oldDeferral) } });
  assert.ok(stuckCard(dom), 'the new turn started after that deferral: it is a new incident');
  assert.equal(deferredLine(dom), undefined);
});

test('F3: the same incident stays deferred, also when the turn is still running past the deferral', async () => {
  const srv = server({ roots: () => [stall(srv, { state: 'working_silent', since: at(srv, 1800), progress: at(srv, 840) })] });
  const fresh = { deferred: { 'proj-a': { 'stuck:codex-agenttalk-developer-4': NOW - 60e3 } }, snoozed: {} };
  const { dom } = await boot(srv, { storage: { [LATER]: JSON.stringify(fresh) } });
  assert.equal(stuckCard(dom), undefined);
  assert.equal(deferredLine(dom).textContent, '1 deferred · still open, not dismissed · show');
});

test('F3: Wait 10 min is per incident too, and recovery clears it', async () => {
  let mode = 'stalled';
  const srv = server({ roots: () => [mode === 'stalled' ? stall(srv, { state: 'working_silent', since: at(srv, 1800), progress: at(srv, 840) })
    : stall(srv, { state: 'idle_waiting', since: at(srv, 30) })] });
  const { dom, clock, fire, store } = await boot(srv);
  byText(stuckCard(dom), /^Wait 10 min$/)[0].click();
  assert.equal(stuckCard(dom), undefined);
  mode = 'idle';
  clock.perf += 5000;
  await fire((ms) => ms < 5000);
  assert.deepEqual(Object.keys(JSON.parse(store.get(LATER)).snoozed['proj-a'] || {}), []);
});

test('F3: an agent that turns "unknown" (a blip in its heartbeat) keeps the deferral: only a verified recovery ends it', async () => {
  let mode = 'stalled';
  const srv = server({ roots: () => [mode === 'blip'
    ? { ...stall(srv, { state: 'working_silent', since: at(srv, 1800), progress: at(srv, 840) }),
        agents: [agent(LEAD, { since: 3000 }), { ...agent('codex-agenttalk-developer-4', { state: 'working_silent', since: at(srv, 1800), progress: at(srv, 840) }), last_seen: new Date(NOW + srv.clock.perf - 900e3).toISOString() }] }
    : stall(srv, { state: 'working_silent', since: at(srv, 1800), progress: at(srv, 840) })] });
  const { dom, clock, fire, store } = await boot(srv);
  classOf(stuckCard(dom), 'c2-later')[0].click();
  mode = 'blip';                                             // heartbeat 15 min old: judged "unknown", not recovered
  clock.perf += 5000;
  await fire((ms) => ms < 5000);
  assert.equal(stuckCard(dom), undefined);
  assert.deepEqual(Object.keys(JSON.parse(store.get(LATER)).deferred['proj-a']), ['stuck:codex-agenttalk-developer-4']);
  mode = 'stalled';                                          // and it is the same incident when the blip ends
  clock.perf += 5000;
  await fire((ms) => ms < 5000);
  assert.equal(stuckCard(dom), undefined);
  assert.equal(deferredLine(dom).textContent, '1 deferred · still open, not dismissed · show');
});

test('F3: a deferral of an ordinary (feed) card is untouched by recovery of an agent', async () => {
  const srv = server({ roots: () => [stall(srv, { state: 'idle_waiting', since: at(srv, 30) })], ...att([ATT_ITEM({ id: 'e1', title: 'Only question', age: 3600 })]) });
  const { dom, fire, clock } = await boot(srv);
  classOf(cards(dom)[0], 'c2-later')[0].click();
  clock.perf += 5000;
  await fire((ms) => ms < 5000);
  assert.equal(deferredLine(dom).textContent, '1 deferred · still open, not dismissed · show');
});

// ---- F4: the composer never points at something this page cannot do

test('F4: the composer says messaging is not available in this read-only view, and points at the working interface', async () => {
  const { dom } = await boot(server({ roots: calm, ...chatOf(THREAD) }));
  const reason = classOf(stream(dom), 'c2-composer-reason')[0].textContent;
  assert.equal(reason, 'Messaging the lead is not available in this read-only view. Use the classic console or the CLI.');
  assert.ok(!/enable-actions/.test(all(stream(dom))), 'no instruction that this page cannot honour');
  const input = classOf(stream(dom), 'c2-composer-input')[0];
  assert.equal(input.disabled, true);
  assert.equal(classOf(stream(dom), 'c2-send')[0].disabled, true);
});

// =============================================================================== M4b: keyboard

const isSelected = (c) => (' ' + c.className + ' ').includes(' is-selected ');
const key = (dom, k, extra) => dom.document.dispatch('keydown', { key: k, target: { tagName: 'BODY' }, ...extra });

test('M4b: j/k move the selection among the open cards, clamped at either end; exactly one is-selected', async () => {
  const { dom } = await boot(twoCardsFor());
  assert.equal(cards(dom).some(isSelected), false, 'nothing selected at first');
  key(dom, 'j');
  assert.deepEqual(cards(dom).map(isSelected), [true, false]);
  key(dom, 'j');
  assert.deepEqual(cards(dom).map(isSelected), [false, true]);
  key(dom, 'j');                                          // clamps: no wraparound
  assert.deepEqual(cards(dom).map(isSelected), [false, true]);
  key(dom, 'k');
  assert.deepEqual(cards(dom).map(isSelected), [true, false]);
  key(dom, 'k');                                          // clamps at the start too
  assert.deepEqual(cards(dom).map(isSelected), [true, false]);
});

test('M4b: k with nothing selected starts from the last card', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'k');
  assert.deepEqual(cards(dom).map(isSelected), [false, true]);
});

test('M4b: j/k/l/Enter/? do nothing while typing in a field, exactly like every other key', async () => {
  const { dom } = await boot(twoCardsFor());
  const before = all(stream(dom));
  dom.document.dispatch('keydown', { key: 'j', target: { tagName: 'INPUT' } });
  dom.document.dispatch('keydown', { key: 'l', target: { tagName: 'TEXTAREA' } });
  dom.document.dispatch('keydown', { key: '?', target: { tagName: 'INPUT' } });
  assert.equal(cards(dom).some(isSelected), false);
  assert.equal(all(stream(dom)), before);
});

test('M4b: the selected card keeps its node identity and its highlight across an ordinary age redraw', async () => {
  const { dom, clock, fire } = await boot(twoCardsFor());
  key(dom, 'j');
  const selected = cards(dom)[0];
  assert.ok(isSelected(selected));
  clock.perf += 120e3;
  await fire((ms) => ms < 5000);
  assert.ok(all(stream(dom)).includes('waiting 17m'), 'the redraw really happened');
  assert.strictEqual(cards(dom)[0], selected, 'same node kept');
  assert.ok(isSelected(cards(dom)[0]), 'still highlighted');
});

test('M4b: losing the selected card (by a click, not "l") drops the stale selection cleanly', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'j');
  assert.deepEqual(cards(dom).map(isSelected), [true, false]);
  classOf(cards(dom)[0], 'c2-later')[0].click();          // card A leaves by a click, not by "l"
  assert.equal(cards(dom).length, 1);
  assert.equal(cards(dom).some(isSelected), false, 'the selection did not silently jump to card B');
  key(dom, 'j');                                          // must start fresh, not from a stale index
  assert.equal(isSelected(cards(dom)[0]), true, 'j after the drop selects the one remaining card');
});

test('M4b: l defers the selected card, like clicking Later, and selection moves to what is now there', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'j');                                          // select card A
  key(dom, 'l');
  assert.equal(cards(dom).length, 1);
  assert.equal(cards(dom)[0].getAttribute('data-c2-card'), 'proj-a|b');
  assert.ok(isSelected(cards(dom)[0]), 'selection followed to the card that is now in its place');
  assert.equal(deferredLine(dom).textContent, '1 deferred · still open, not dismissed · show');
});

test('M4b: l does nothing when no card is selected', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'l');
  assert.equal(cards(dom).length, 2);
});

test('M4b: Enter opens the selected card - focus goes to Later when it has no options at all', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'j');
  key(dom, 'Enter');
  const focused = dom.document.activeElement;
  assert.equal(focused.tagName, 'BUTTON');
  assert.equal(focused.textContent, 'Later');
  assert.equal(focused.getAttribute('data-c2-focus'), 'proj-a|a|later');
});

test('R2: a native Enter on a focused interactive control is never diverted to "open the selection"', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'j');
  key(dom, 'Enter');
  const laterA = dom.document.activeElement;
  assert.equal(laterA.textContent, 'Later', 'focus is now on the card’s own Later button');
  let prevented = false;
  dom.document.dispatch('keydown', { key: 'Enter', target: laterA, preventDefault: () => { prevented = true; } });
  assert.equal(prevented, false, 'the handler must get out of the way: this Enter belongs to the focused button');
  assert.strictEqual(dom.document.activeElement, laterA, 'the handler touches neither the DOM nor focus here - activation is the browser’s job');
});

test('M4b: Enter skips a card’s locked options - there is no key that can reach a locked action', async () => {
  const { dom } = await boot(server({ roots: calm, ...att([
    ATT_ITEM({ id: 'a', answerable: true, options: ['Raise to 54 €', 'Keep 44 €'] }),
  ]) }));
  key(dom, 'j');
  key(dom, 'Enter');
  const focused = dom.document.activeElement;
  assert.equal(focused.textContent, 'Later', 'both options are locked (disabled); focus lands on the one live control');
});

test('M4b: Enter does nothing when no card is selected', async () => {
  const { dom } = await boot(twoCardsFor());
  const before = dom.document.activeElement;
  key(dom, 'Enter');
  assert.equal(dom.document.activeElement, before);
});

test('M4b: Escape clears the selection (and does not touch anything else)', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'j');
  assert.equal(cards(dom).some(isSelected), true);
  key(dom, 'Escape');
  assert.equal(cards(dom).some(isSelected), false);
});

test('M4b: "/" tries to focus the message box, which stays disabled - a browser refuses focus on it', async () => {
  const { dom } = await boot(server({ roots: calm, ...chatOf(THREAD) }));
  const before = dom.document.activeElement;
  key(dom, '/');
  const input = classOf(stream(dom), 'c2-composer-input')[0];
  assert.equal(input.disabled, true, 'never enabled by the keypress');
  assert.equal(dom.document.activeElement, before, 'a disabled control cannot take focus');
});

// =============================================================================== fix round 4

test('R3: j/k move real focus with the selection, onto the card itself - never left on a stale control', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'j');
  const cardA = cards(dom)[0];
  assert.strictEqual(dom.document.activeElement, cardA, 'focus moved onto the newly selected card A');
  key(dom, 'Enter');
  const laterA = dom.document.activeElement;
  assert.equal(laterA.textContent, 'Later');

  key(dom, 'j');   // select card B
  const cardB = cards(dom)[1];
  assert.strictEqual(dom.document.activeElement, cardB, 'focus followed the selection to B, not left on A’s Later');

  key(dom, 'Enter');
  const laterB = dom.document.activeElement;
  assert.equal(laterB.getAttribute('data-c2-focus'), 'proj-a|b|later', 'Enter opened B - the card that is actually highlighted');

  key(dom, 'l');
  assert.equal(cards(dom).length, 1, 'B - the highlighted, focused card - was deferred');
  assert.equal(cards(dom)[0].getAttribute('data-c2-card'), 'proj-a|a', 'A is still on screen, untouched');
});

test('R3: k also moves focus with the selection', async () => {
  const { dom } = await boot(twoCardsFor());
  key(dom, 'k');   // starts from the last card with nothing selected
  const cardB = cards(dom)[1];
  assert.strictEqual(dom.document.activeElement, cardB);
  key(dom, 'k');
  const cardA = cards(dom)[0];
  assert.strictEqual(dom.document.activeElement, cardA);
});

test('R4: closing help restores focus to wherever it was invoked from - here, a focused Later button', async () => {
  const { dom } = await boot(twoCardsFor());
  const laterA = classOf(cards(dom)[0], 'c2-later')[0];
  laterA.focus();
  assert.equal(dom.document.activeElement, laterA);
  key(dom, '?');
  const closeBtn = classOf(dom.document.getElementById('c2-keymap'), 'c2-overlay-close')[0];
  assert.equal(dom.document.activeElement, closeBtn, 'focus moved into the dialog');
  key(dom, 'Escape');
  assert.equal(dom.document.activeElement, laterA, 'back on the Later button, not a blanket default to the ? button');
  assert.equal(laterA.isConnected, true);
});

test('M4b: "1" and "2" switch team by key, exactly like clicking the chip', async () => {
  const twoTeams = () => [
    root({ project_id: 'proj-a', label: 'Alpha', agents: [agent(LEAD, { since: 3000 })], recent: [env(LEAD, 'x', 'message', 5)] }),
    root({ project_id: 'proj-b', label: 'Beta', agents: [agent(LEAD, { since: 3000 })], recent: [env(LEAD, 'x', 'message', 5)] }),
  ];
  const { dom } = await boot(server({ roots: twoTeams }));
  const pressed = () => chips(dom).filter((c) => c.getAttribute('aria-pressed') === 'true').map((c) => c.textContent);
  assert.deepEqual(pressed(), ['Alpha']);
  key(dom, '2');
  assert.deepEqual(pressed(), ['Beta']);
  key(dom, '1');
  assert.deepEqual(pressed(), ['Alpha']);
});

// ------------------------------------------------------------ #298 fix round 1

// A server-only stalled-seat item, shaped like web.py's _derive_stuck_items wire entry.
const serverStuckItem = (agentName, o = {}) => ({
  id: 'stuck:' + agentName, source: 'stuck', source_label: 'STALLED', severity: 'med',
  title: agentName + ' is stalled', agent: agentName,
  detail: o.detail || 'worktree_branch_already_checked_out',
  age_seconds: o.age === undefined ? 20 : o.age, age_unknown: false, human_can_unblock_now: true,
});

test('#298: the matched client-derived card’s existing Later behaviour is unchanged', async () => {
  // dev-4 (busyAgents/busyRecent) is CLIENT-derived "LOOKS STUCK"; flag the SAME agent server-side.
  const DEV4 = 'codex-agenttalk-developer-4';
  const srv = server({ ...att([serverStuckItem(DEV4)]) });
  const { dom } = await boot(srv);
  const stuckCardNode = cards(dom).find((c) => classOf(c, 'c2-kind')[0].textContent === 'LOOKS STUCK');
  assert.ok(stuckCardNode, 'the matched incident still renders the richer client card, not the server one');
  classOf(stuckCardNode, 'c2-later')[0].click();
  assert.ok(!cards(dom).some((c) => classOf(c, 'c2-kind')[0].textContent === 'LOOKS STUCK'));
  assert.equal(classOf(stream(dom), 'c2-deferred').length, 1, 'defers exactly as before this round');
});

test('#298 finding 2: a seat with an open server-kept warning is never also listed '
  + '"ALSO HAPPENING - NOT FOR YOU"', async () => {
  const name = 'alpha';
  const down = agent(name, { state: 'errored_ambiguous', since: 60 });
  down.health.reason_code = 'worktree_branch_already_checked_out';
  const { dom } = await boot(server({
    roots: () => [root({ project_id: 'proj-a', agents: [down], recent: [] })],
    ...att([serverStuckItem(name)]),
  }));
  assert.equal(cards(dom).length, 1, 'shown in the main panel');
  assert.ok(!all(stream(dom)).includes('NOT FOR YOU'), 'and nowhere else');
});

// ------------------------------------------------------------ #298 scope cut

// Both fix rounds patched "when does a saved Later/Wait choice stop hiding a server-only card",
// and a choice saved by an OLDER build (no stuckOrigin tag) still had both recovery defects. The
// lead cut the scope instead of patching the patch: a server-only stalled card is now READ-ONLY -
// no control exists that could ever put a choice on it - and immune to one left over from before
// this existed, or from any other build, exactly like a dead-letter group already is.
test('#298 scope cut: a server-only stalled card has no Later, Wait or Answer control', async () => {
  const name = 'alpha';
  const down = agent(name, { state: 'errored_ambiguous', since: 60 });
  down.health.reason_code = 'worktree_branch_already_checked_out';
  const { dom } = await boot(server({
    roots: () => [root({ project_id: 'proj-a', agents: [down], recent: [] })],
    ...att([serverStuckItem(name)]),
  }));
  const [card] = cards(dom);
  assert.equal(classOf(card, 'c2-kind')[0].textContent, 'STALLED');
  assert.equal(classOf(card, 'c2-later').length, 0, 'no Later button');
  assert.equal(classOf(card, 'c2-opt').length, 0, 'no option button at all - not even a locked Answer');
  assert.ok(!cardText(card).includes('Answer'), 'nothing offers to answer an incident with no question');
});

test('#298 scope cut: keyboard "l" is inert on a server-only card, exactly like a group', async () => {
  const name = 'alpha';
  const down = agent(name, { state: 'errored_ambiguous', since: 60 });
  down.health.reason_code = 'worktree_branch_already_checked_out';
  const { dom } = await boot(server({
    roots: () => [root({ project_id: 'proj-a', agents: [down], recent: [] })],
    ...att([serverStuckItem(name)]),
  }));
  key(dom, 'j');                                          // select the only card
  key(dom, 'l');
  assert.equal(cards(dom).length, 1, 'still open - no Later was applied');
  assert.equal(classOf(stream(dom), 'c2-deferred').length, 0);
});

// kn: persisted-state-fix-test-prior-writer-format - a test that only saves and reloads through
// the NEW code never proves an upgrade is safe; it must seed the exact PREVIOUS storage shape
// (no new field at all) and replay the same failing lifecycle (reload, failure, recovery).
test('#298 scope cut: previous-format storage (a plain master-style stuck: entry, no new '
  + 'fields) never hides a server-only card, including across a reload with attention failing '
  + 'then recovering', async () => {
  const name = 'alpha';
  const down = agent(name, { state: 'errored_ambiguous', since: 60 });
  down.health.reason_code = 'worktree_branch_already_checked_out';
  // Exactly what master's deferCard(team, id) writes: a bare team -> id -> timestamp map, no
  // stuckOrigin, no extra keys - as if saved by a build before this card existed as its own entry.
  const legacy = JSON.stringify({ deferred: { 'proj-a': { ['stuck:' + name]: NOW } }, snoozed: {} });

  // 'alpha' is never client-derived stuck, so master's own cleanup (pruneRecovered, unchanged
  // here) is free to retire this legacy entry on its own ordinary terms - that is fine either
  // way, because what must hold is the CARD, not the storage entry: nothing can ever hide it.
  let failing = true;
  const { dom, clock, fire } = await boot(server({
    roots: () => [root({ project_id: 'proj-a', agents: [down], recent: [] })],
    attention: () => (failing ? { __status: 500 } : { target_root_project_id: 'proj-a',
      items: [serverStuckItem(name)], active_count: 1 }),
  }), { storage: { [LATER]: legacy } });
  assert.equal(cards(dom).length, 0, 'the card itself cannot render while the feed fails (no other evidence of it)');
  assert.equal(classOf(stream(dom), 'c2-deferred').length, 0, 'and the legacy entry never counts as an open deferral either');

  failing = false;
  clock.perf += 2100;
  await fire((ms) => ms < 5000);
  assert.equal(cards(dom).length, 1, 'once readable, the server-only card shows regardless of the legacy entry');
  assert.equal(classOf(stream(dom), 'c2-deferred').length, 0, 'never counted as deferred - a server-only card cannot be');
  assert.equal(classOf(cards(dom)[0], 'c2-later').length, 0, 'and still offers no Later control');
});

test('#298 scope cut: counts, sort and the "not for you" exclusion are unchanged from fix round 2', async () => {
  const name = 'alpha';
  const down = agent(name, { state: 'errored_ambiguous', since: 60 });
  down.health.reason_code = 'worktree_branch_already_checked_out';
  const { dom } = await boot(server({
    roots: () => [root({ project_id: 'proj-a', agents: [down], recent: [] })],
    ...att([ATT_ITEM({ id: 'older', title: 'Older decision', age: 900 }), serverStuckItem(name)]),
  }));
  assert.ok(all(stream(dom)).includes('Two things need you.'));
  assert.ok(all(stream(dom)).includes('Stuck agents first'));
  assert.equal(classOf(cards(dom)[0], 'c2-kind')[0].textContent, 'STALLED', 'stuck-class card sorts first');
  assert.ok(!all(stream(dom)).includes('NOT FOR YOU'));
});

test('#298 finding 3 (kept from fix round 2): a server-only STALLED card sorts ahead of an '
  + 'older DECISION, matching the "Stuck agents first" promise', async () => {
  const name = 'alpha';
  const down = agent(name, { state: 'errored_ambiguous', since: 60 });
  down.health.reason_code = 'worktree_branch_already_checked_out';
  const { dom } = await boot(server({
    roots: () => [root({ project_id: 'proj-a', agents: [down], recent: [] })],
    ...att([ATT_ITEM({ id: 'older', title: 'Older decision', age: 900 }), serverStuckItem(name)]),
  }));
  assert.ok(all(stream(dom)).includes('Stuck agents first'));
  assert.equal(classOf(cards(dom)[0], 'c2-kind')[0].textContent, 'STALLED');
});


// ------------------------------------------------------------ phone layout (WO5 fix round 1)

const tabs = (dom) => dom.document.getElementById('c2-tabs');
const tabBtn = (dom, re) => btns(tabs(dom)).filter((b) => re.test(b.textContent))[0];
const two = () => att([ATT_ITEM({ id: 'p1', title: 'First', age: 7200 }), ATT_ITEM({ id: 'p2', title: 'Second', age: 3600 })]);

test('phone: j, Enter and l never reach a card that the current tab hides; leaving Needs you drops the selection', async () => {
  const { dom } = await boot(server({ roots: calm, ...two() }), { narrow: true });
  assert.equal(cards(dom).length, 2);
  key(dom, 'j');
  assert.equal(classOf(stream(dom), 'is-selected').length, 1, 'on the Needs you tab j selects a card');
  tabBtn(dom, /^Team/).click();
  assert.equal(classOf(stream(dom), 'is-selected').length, 0, 'the selection is dropped when its tab is hidden');
  key(dom, 'j'); key(dom, 'k'); key(dom, 'Enter'); key(dom, 'l');
  assert.equal(classOf(stream(dom), 'is-selected').length, 0, 'j/k must not select a hidden card');
  assert.equal(cards(dom).length, 2, 'l must not put a hidden card aside');
  tabBtn(dom, /^Lead/).click();
  key(dom, 'j'); key(dom, 'l');
  assert.equal(cards(dom).length, 2, 'the Lead tab hides the cards too');
  tabBtn(dom, /^Needs you/).click();
  key(dom, 'j'); key(dom, 'l');
  assert.equal(cards(dom).length, 1, 'back on Needs you the same keys work');
});

test('desktop: j and l act on cards whatever the tab attribute says (no phone rules apply)', async () => {
  const { dom } = await boot(server({ roots: calm, ...two() }));
  tabBtn(dom, /^Team/).click();
  key(dom, 'j'); key(dom, 'l');
  assert.equal(cards(dom).length, 1);
});

test('phone: the outage banner is also in the shared notice strip, with a working Retry', async () => {
  const srv = server({ roots: calm, ...two() });
  const { dom, fire } = await boot(srv, { narrow: true });
  const notice = () => dom.document.getElementById('c2-notice');
  assert.equal(classOf(notice(), 'c2-banner').length, 0, 'no banner while live');
  srv.down = true;
  await fire();
  assert.ok(all(notice()).includes('CAN’T REACH THE CONSOLE SERVER'));
  const retry = classOf(notice(), 'c2-retry');
  assert.equal(retry.length, 1);
  srv.down = false;
  retry[0].click();
  for (let i = 0; i < 12; i++) await new Promise((r) => setTimeout(r, 0));
  assert.equal(classOf(notice(), 'c2-banner').length, 0, 'recovery clears the strip');
});

test('phone: the Needs you tab carries the open-card count with an accessible name, and follows it', async () => {
  const { dom } = await boot(server({ roots: calm, ...two() }), { narrow: true });
  const b = tabBtn(dom, /^Needs you/);
  assert.equal(classOf(b, 'c2-badge')[0].textContent, '2');
  assert.equal(b.getAttribute('aria-label'), 'Needs you, 2 open');
  key(dom, 'j'); key(dom, 'l');
  assert.equal(cards(dom).length, 1, 'one card was put aside');
  const headerCount = () => classOf(chips(dom)[0], 'c2-badge')[0].textContent;
  assert.equal(headerCount(), '2', 'the header still counts the deferred card as open');
  assert.equal(classOf(b, 'c2-badge')[0].textContent, headerCount(), 'the tab badge is the header number');
  assert.equal(b.getAttribute('aria-label'), 'Needs you, 2 open');
  const quiet = await boot(server({ roots: calm }), { narrow: true });
  const q = tabBtn(quiet.dom, /^Needs you/);
  assert.equal(classOf(q, 'c2-badge').length, 0, 'no badge at zero');
  assert.equal(q.getAttribute('aria-label'), null);
});

test('phone: the badge is the header number in a grouped card and in the unknown state', async () => {
  const grouped = att([ATT_ITEM({ id: 'g1', title: 'Eight dead letters', age: 60 })]);
  const g = await boot(server({ roots: calm, attention: () => ({ target_root_project_id: 'proj-a', active_count: 8, items: grouped.attention().items }) }), { narrow: true });
  assert.equal(cards(g.dom).length, 1);
  assert.equal(classOf(chips(g.dom)[0], 'c2-badge')[0].textContent, '8');
  assert.equal(classOf(tabBtn(g.dom, /^Needs you/), 'c2-badge')[0].textContent, '8');
  assert.equal(tabBtn(g.dom, /^Needs you/).getAttribute('aria-label'), 'Needs you, 8 open');
  const unk = await boot(server({ roots: calm, attention: () => ({ target_root_project_id: 'proj-a', active_count: null, items: [] }) }), { narrow: true });
  assert.equal(classOf(chips(unk.dom)[0], 'c2-badge')[0].textContent, '', 'the header shows no number when the count is unknown');
  assert.equal(classOf(tabBtn(unk.dom, /^Needs you/), 'c2-badge').length, 0, 'and so does the tab');
});

test('overlay: every region of the page is inert while the keyboard map is open', async () => {
  const { dom } = await boot(server({ roots: calm, ...two() }), { narrow: true });
  const ids = ['c2-header', 'c2-notice', 'c2-stream', 'c2-rail', 'c2-board', 'c2-board-detail', 'c2-tabs', 'c2-footer'];
  key(dom, '?');
  ids.forEach((id) => assert.notEqual(dom.document.getElementById(id).getAttribute('inert'), null, id + ' must be inert'));
  key(dom, '?');
  ids.forEach((id) => assert.equal(dom.document.getElementById(id).getAttribute('inert'), null, id + ' must be released'));
});

test('phone: the Needs you count follows a team switch', async () => {
  const twoTeams = () => [
    root({ project_id: 'proj-a', label: 'Alpha', agents: [agent(LEAD, { since: 3000 })], recent: [env(LEAD, 'x', 'message', 5)] }),
    root({ project_id: 'proj-b', label: 'Beta', agents: [agent(LEAD, { since: 3000 })], recent: [env(LEAD, 'x', 'message', 5)] }),
  ];
  const items = [ATT_ITEM({ id: 'a1', title: 'A one', age: 60 }), ATT_ITEM({ id: 'a2', title: 'A two', age: 50 })];
  const srv = server({
    roots: twoTeams,
    attention: (id) => ({ target_root_project_id: id, items: id === 'proj-a' ? items : [items[0]] }),
  });
  const { dom, fire } = await boot(srv, { narrow: true });
  await fire();
  const badge = () => classOf(tabBtn(dom, /^Needs you/), 'c2-badge')[0].textContent;
  assert.equal(badge(), '2');
  key(dom, '2');
  await fire();
  assert.equal(badge(), '1', 'team Beta has one open card');
  key(dom, '1');
  assert.equal(badge(), '2');
});

test('phone: a team that cannot be read, or is still loading, is explained on every tab (notice strip)', async () => {
  const cases = [
    ['read error', () => [{ label: 'Alpha', project_id: 'proj-a', errors: ['bad config'] }], /CAN.T READ THIS TEAM/, /could not be read/],
    ['loading', () => [{ label: 'Alpha', project_id: 'proj-a', errors: [] }], /LOADING/, /Waiting for the first snapshot/],
  ];
  for (const [name, roots, kicker, message] of cases) {
    const { dom } = await boot(server({ roots }), { narrow: true });
    const strip = dom.document.getElementById('c2-notice');
    for (const t of [/^Needs you/, /^Team/, /^Lead/]) {
      tabBtn(dom, t).click();
      const banners = classOf(strip, 'c2-banner');
      assert.equal(banners.length, 1, `${name}: the strip must carry the explanation on tab ${t}`);
      assert.match(all(banners[0]), kicker, name);
      assert.match(all(banners[0]), message, name);
      assert.ok(!all(banners[0]).includes('bad config'), 'the error text may carry paths: it is never shown');
    }
  }
  // a healthy team shows no such banner
  const ok = await boot(server({ roots: calm }), { narrow: true });
  assert.equal(classOf(ok.dom.document.getElementById('c2-notice'), 'c2-banner').length, 0);
});

// ---- #267: the line on top

const withLine = (items) => ({ attention: () => ({ target_root_project_id: 'proj-a', items,
  summary_line: 'Questions waiting for an answer: 1. Failed messages: 1. Held agents: 0.' }) });

test('#267: the line on top leads to the first question, past an older failure', async () => {
  const { dom } = await boot(server({ roots: calm, ...withLine([
    ATT_ITEM({ id: 'failed', source: 'dead_letter', source_label: 'DEAD LETTER', title: 'Failed', age: 9000 }),
    ATT_ITEM({ id: 'q', title: 'Ship it?', age: 60 }),
  ]) }));
  const [top] = byText(stream(dom), /Go to the first question/);
  assert.equal(top.textContent,
    'Questions waiting for an answer: 1. Failed messages: 1. Held agents: 0. Go to the first question.');
  top.click();
  assert.equal(classOf(dom.document.activeElement, 'c2-card-title')[0].textContent, 'Ship it?');
});

test('#267: with no question the line is plain text', async () => {
  const { dom } = await boot(server({ roots: calm, ...withLine([
    ATT_ITEM({ id: 'failed', source: 'dead_letter', source_label: 'DEAD LETTER', title: 'Failed', age: 9000 })]) }));
  assert.equal(byText(stream(dom), /Questions waiting/).length, 0);
  assert.ok(all(stream(dom)).includes('Held agents: 0.'));
});

run();
