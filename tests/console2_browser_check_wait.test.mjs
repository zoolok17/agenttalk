// Issue #229 / PR #230 delta review (F1-F3): the DevTools startup/page-target waits factored out
// of console2_browser_check.mjs, tested against a stub - no real browser, process or timers
// needed. A fake clock (`now`/`sleep` are both injectable) makes a "90 seconds elapsed, nothing
// ever answered" case run instantly while still exercising the real bounded-retry logic.
// Run: node tests/console2_browser_check_wait.test.mjs   (also run by tests/test_console2_web.py)
import assert from 'node:assert/strict';
import { createRunner } from './console2_harness.mjs';
import {
  FatalExitError, makeDeadline, waitForDeadline, waitForPageTarget,
  parseDevToolsActivePort, browserLaunchArgs, assertOwnEndpoint, NotThisBrowserError,
  startDevToolsSession, PER_REQUEST_CAP_MS, withNoAnswerLimit, NO_ANSWER_MARK, NO_ANSWER_EXIT,
  ISOLATION_SWITCHES, unexpectedTargets, classifyOpenPages, openPagesProblem, redactedOutput, makePrivateProfile,
  stopBrowser, sendBrowserClose, blankPageProblem, phoneStartProblem, finishCode, ISOLATION_EXIT, NO_PERMISSION_EXIT, ENDED_LINE, noStartReason, realBrowserRefusal, REAL_BROWSER_VAR,
  waitForExtraPage, EXTRA_PAGE_URL,
} from './console2_browser_check.mjs';

const { test, run } = createRunner('console2 browser check: deadline/page-target waits');

function fakeClock(startMs = 0) {
  let t = startMs;
  return { now: () => t, sleep: async (ms) => { t += ms; } };
}

// --------------------------------------------------------------------------- waitForDeadline

test('waitForDeadline: retries a thrown error (not-ready-yet) until fn eventually resolves', async () => {
  const clock = fakeClock();
  let calls = 0;
  const result = await waitForDeadline(async () => {
    calls += 1;
    if (calls < 3) throw new Error('ECONNREFUSED (simulated: not up yet)');
    return 'ready';
  }, { deadline: makeDeadline(10000, clock), intervalMs: 1, sleep: clock.sleep });
  assert.equal(result, 'ready');
  assert.equal(calls, 3);
});

test('waitForDeadline: retries while fn resolves undefined ("not yet", not an error)', async () => {
  const clock = fakeClock();
  let calls = 0;
  const result = await waitForDeadline(async () => {
    calls += 1;
    return calls < 4 ? undefined : 42;
  }, { deadline: makeDeadline(10000, clock), intervalMs: 1, sleep: clock.sleep });
  assert.equal(result, 42);
  assert.equal(calls, 4);
});

test('waitForDeadline: bounded - a condition that never resolves still raises, never waits forever', async () => {
  const clock = fakeClock();
  let calls = 0;
  await assert.rejects(
    () => waitForDeadline(async () => { calls += 1; return undefined; }, {
      deadline: makeDeadline(90000, clock), intervalMs: 150, describe: 'the thing', sleep: clock.sleep,
    }),
    /the thing did not happen within the shared budget/,
  );
  assert.ok(calls > 1, 'it actually retried, not just checked once');
  assert.ok(clock.now() >= 90000, 'the fake clock really did advance to the deadline');
});

test('waitForDeadline: checkExited fails FAST and clearly - never waits out the rest of the budget', async () => {
  const clock = fakeClock();
  let calls = 0;
  await assert.rejects(
    () => waitForDeadline(async () => { calls += 1; return undefined; }, {
      deadline: makeDeadline(90000, clock), intervalMs: 150, describe: 'the browser answering',
      checkExited: () => (calls >= 2 ? { code: 1, signal: null } : null), sleep: clock.sleep,
    }),
    /the browser answering: the process exited before it was met/,
  );
  assert.equal(calls, 2, 'stopped at the exit, not after riding out the whole timeout');
  assert.ok(clock.now() < 90000, 'did not wait out the deadline - failed fast instead');
});

test('N1 regression (connector P2): a deadline-expired failure includes accumulated stderr, like the fatal-exit path does', async () => {
  // The browser can stay ALIVE (no exit -> no FatalExitError) while never exposing the DevTools
  // endpoint - exactly the slow-startup path this whole change exists to diagnose. The old,
  // pre-#229 fixed-attempt-budget error always included the accumulated stderr; this path must too.
  const clock = fakeClock();
  await assert.rejects(
    () => waitForDeadline(async () => undefined, {
      deadline: makeDeadline(5000, clock), intervalMs: 150, describe: 'the thing', sleep: clock.sleep,
      getDiagnostics: () => 'stderr:\nheadless dbus noise',
    }),
    /the thing did not happen within the shared budget; stderr:\nheadless dbus noise/,
  );
});

// -------------------------------------------------------- PR #230 delta review, F2: one budget

test('F2 regression: two waits sharing ONE deadline stay bounded by that ONE budget, not doubled', async () => {
  // Reproduces the reviewer's own finding in shape: an OUTER wait (like waitForPageTarget) whose
  // fn is itself ANOTHER wait (like the old json()) that never resolves. On fee53bf each level
  // created its OWN fresh timeoutMs/now pair - the reviewer's fake-clock composition measured
  // 180,050 ms (two independent 90s budgets). Sharing ONE `deadline` object between both levels,
  // as the fix requires, must keep the TOTAL elapsed time within that ONE budget.
  const clock = fakeClock();
  const deadline = makeDeadline(90000, clock);
  const outer = waitForDeadline(
    () => waitForDeadline(async () => undefined, { deadline, sleep: clock.sleep, intervalMs: 150 }),
    { deadline, sleep: clock.sleep, intervalMs: 150 },
  );
  await assert.rejects(() => outer);
  assert.ok(clock.now() < 91000, `expected ~90s total, got ${clock.now()}ms - looks like two independent budgets`);
});

// PR #230 delta review round 2, N1 (connector, major): the retry loop used to RACE each attempt
// against one poll-interval tick so a never-settling `fn()` could not hang the loop. That race was
// exactly the bug - a fast attempt always "won", so the tick's sleep was merely started, never
// actually awaited, and intervalMs throttled nothing (reviewer-1 measured 14,109 real attempts in
// 51ms for an immediate-undefined fn, 5,858 in 50ms for an immediate rejection). The recast drops
// the race: fn is now awaited fully, every time, and the CONTRACT is that fn bounds itself (its own
// AbortSignal.timeout, like makeFetchJson) - so a never-settling raw promise is no longer this
// loop's problem to solve; it is fn's, by actually releasing the resource it is waiting on. Real
// timers here (not the fake clock above) because the eager fake `sleep` mutates its clock the
// instant it is CALLED, independent of whether it is actually awaited - exactly what hid this bug
// from the fake-clock suite in the first place; only real elapsed time proves the pacing is real.
test('N1 pacing (round 2): intervalMs actually paces immediate-undefined attempts, not thousands per tick', async () => {
  let calls = 0;
  const budgetMs = 300;
  const intervalMs = 50;
  await assert.rejects(
    () => waitForDeadline(async () => { calls += 1; return undefined; }, {
      deadline: makeDeadline(budgetMs), intervalMs, describe: 'the thing',
    }),
    /the thing did not happen within the shared budget/,
  );
  const maxExpected = Math.ceil(budgetMs / intervalMs) + 1;
  assert.ok(calls <= maxExpected,
    `expected at most ~${maxExpected} attempts over ${budgetMs}ms at ${intervalMs}ms pacing, got ${calls} - intervalMs is not throttling`);
});

test('N1 pacing (round 2): intervalMs actually paces immediate-rejection attempts too', async () => {
  let calls = 0;
  const budgetMs = 300;
  const intervalMs = 50;
  await assert.rejects(
    () => waitForDeadline(async () => { calls += 1; throw new Error('ECONNREFUSED (simulated)'); }, {
      deadline: makeDeadline(budgetMs), intervalMs, describe: 'the thing',
    }),
    /the thing did not happen within the shared budget/,
  );
  const maxExpected = Math.ceil(budgetMs / intervalMs) + 1;
  assert.ok(calls <= maxExpected,
    `expected at most ~${maxExpected} attempts over ${budgetMs}ms at ${intervalMs}ms pacing, got ${calls} - intervalMs is not throttling`);
});

test('N1 (round 2): the abort wiring a real fn() relies on (makeFetchJson\'s AbortSignal.timeout pattern) actually aborts a never-answering attempt at its cap, rather than hanging', async () => {
  // makeFetchJson bounds every real HTTP attempt via fetch(url, { signal: AbortSignal.timeout(capMs) })
  // - this is what makes "fn must bound itself" a safe contract for waitForDeadline to rely on. Proven
  // here against a stub that never answers unless aborted, exercising the exact same signal wiring.
  const capMs = 30;
  // AbortSignal.timeout()'s own internal timer is unref'd (by design, so a live abort signal never
  // alone keeps a process alive) - unlike a real fetch(), this bare stub holds no other handle, so
  // with nothing else pending Node would exit clean before the timer ever fires. A real fn() never
  // hits this: the pending socket itself keeps the loop alive. A plain ref'd keep-alive reproduces
  // that here, without changing what is actually being proven (the abort itself still fires the cap).
  const keepAlive = setTimeout(() => {}, capMs + 500);
  try {
    const neverAnswers = (signal) => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(new DOMException('This operation was aborted', 'AbortError')));
    });
    const start = Date.now();
    await assert.rejects(
      () => neverAnswers(AbortSignal.timeout(capMs)),
      (err) => err.name === 'AbortError',
    );
    const elapsed = Date.now() - start;
    assert.ok(elapsed < 1000, `expected the abort at ~${capMs}ms to fire promptly, took ${elapsed}ms`);
  } finally {
    clearTimeout(keepAlive);
  }
});

// -------------------------------------------------------- PR #230 delta review, F3: exit propagation

test('F3 regression: a FatalExitError raised inside fn propagates immediately, never swallowed as "not ready yet"', async () => {
  const clock = fakeClock();
  const deadline = makeDeadline(90000, clock);
  let calls = 0;
  await assert.rejects(
    () => waitForDeadline(async () => {
      calls += 1;
      if (calls === 1) return undefined;   // one ordinary "not ready yet" round first
      throw new FatalExitError('the browser', { code: 1, signal: null, stderr: 'dbus noise' });
    }, { deadline, sleep: clock.sleep, intervalMs: 150 }),
    (err) => err instanceof FatalExitError && err.exitInfo.code === 1 && err.exitInfo.stderr === 'dbus noise',
  );
  assert.equal(calls, 2, 'stopped immediately at the fatal exit, never retried further');
  assert.ok(clock.now() < 90000, 'never waited out the full budget for something already fatal');
});

test('F3 regression: a fatal exit from a nested wait (like the old listTargets) propagates through waitForPageTarget too', async () => {
  const clock = fakeClock();
  const deadline = makeDeadline(90000, clock);
  await assert.rejects(
    () => waitForPageTarget(async () => {
      throw new FatalExitError('the DevTools endpoint (/json/list)', { code: 1, signal: null, stderr: 'boom' });
    }, { deadline, sleep: clock.sleep }),
    (err) => err instanceof FatalExitError && err.exitInfo.stderr === 'boom',
  );
  assert.ok(clock.now() < 1000, 'failed on the very first attempt - never retried a fatal exit');
});

// ------------------------------------------------------------------------- waitForPageTarget

test('waitForPageTarget: resolves once a type==="page" target actually appears in the list', async () => {
  const clock = fakeClock();
  let calls = 0;
  const listTargetsOnce = async () => {
    calls += 1;
    if (calls === 1) return [{ type: 'background_page', id: 'bg' }];   // a real, non-page target first
    if (calls === 2) return [];                                        // then briefly empty
    return [{ type: 'background_page', id: 'bg' }, { type: 'page', id: 'the-page', url: 'about:blank', webSocketDebuggerUrl: 'ws://x' }];
  };
  const page = await waitForPageTarget(listTargetsOnce, { deadline: makeDeadline(10000, clock), intervalMs: 1, sleep: clock.sleep });
  assert.deepEqual(page, { type: 'page', id: 'the-page', url: 'about:blank', webSocketDebuggerUrl: 'ws://x' });
  assert.equal(calls, 3);
});

test('waitForPageTarget: a list that never grows a page target still raises, bounded, with a clear message', async () => {
  const clock = fakeClock();
  await assert.rejects(
    () => waitForPageTarget(async () => [{ type: 'background_page', id: 'bg' }],
      { deadline: makeDeadline(90000, clock), intervalMs: 150, sleep: clock.sleep }),
    /the page this check opened \(about:blank\) appearing in \/json\/list did not happen within the shared budget/,
  );
  assert.ok(clock.now() >= 90000);
});

// Laptop B: with a dialog open the browser lists the dialog (500 x 320) as a page too, and the check took the first page
// in the list. The page this check opened itself (about:blank) is the one to take, wherever it is in the list.
test('waitForPageTarget: a dialog listed first is not taken; the page the check opened is', async () => {
  const clock = fakeClock();
  const dialog = { type: 'page', id: 'dialog', url: 'chrome://dialog/', title: 'a dialog', webSocketDebuggerUrl: 'ws://dialog' };
  const own = { type: 'page', id: 'own', url: 'about:blank', webSocketDebuggerUrl: 'ws://own' };
  for (const list of [[dialog, own], [own, dialog], [{ type: 'background_page', id: 'bg' }, dialog, own]]) {
    const found = await waitForPageTarget(async () => list, { deadline: makeDeadline(10000, clock), intervalMs: 1, sleep: clock.sleep });
    assert.equal(found.id, 'own');
  }
});

test('waitForPageTarget: only a dialog in the list is waited out, never taken', async () => {
  const clock = fakeClock();
  const dialog = { type: 'page', id: 'dialog', url: 'chrome://dialog/', webSocketDebuggerUrl: 'ws://dialog' };
  await assert.rejects(
    () => waitForPageTarget(async () => [dialog], { deadline: makeDeadline(5000, clock), intervalMs: 150, sleep: clock.sleep }),
    /the page this check opened \(about:blank\) appearing in \/json\/list did not happen/,
  );
  assert.ok(clock.now() >= 5000);
});

test('waitForPageTarget: two blank pages are a failure before any page is driven; exactly one is taken', async () => {
  const clock = fakeClock();
  const blank = (id) => ({ type: 'page', id, url: 'about:blank', webSocketDebuggerUrl: 'ws://' + id });
  const first = await waitForPageTarget(async () => [blank('a')], { deadline: makeDeadline(10000, clock), intervalMs: 1, sleep: clock.sleep });
  assert.equal(first.id, 'a');
  await assert.rejects(
    () => waitForPageTarget(async () => [blank('a'), blank('b')], { deadline: makeDeadline(10000, clock), intervalMs: 1, sleep: clock.sleep }),
    /2 blank pages are open.*no page is driven/);
});

test('waitForPageTarget: a listTargetsOnce that throws (endpoint transiently unready) is treated as not-yet, not fatal', async () => {
  const clock = fakeClock();
  let calls = 0;
  const page = await waitForPageTarget(async () => {
    calls += 1;
    if (calls === 1) throw new Error('ECONNREFUSED (simulated)');
    return [{ type: 'page', id: 'p', url: 'about:blank' }];
  }, { deadline: makeDeadline(10000, clock), intervalMs: 1, sleep: clock.sleep });
  assert.equal(page.id, 'p');
  assert.equal(calls, 2);
});

const browserPath = '/devtools/browser/12345678-1234-5678-abcd-123456789abc';
const file = `52568\n${browserPath}`;
const info = { port: 52568, browserPath };
const ownVersion = { webSocketDebuggerUrl: `ws://127.0.0.1:52568${browserPath}` };
const page = { type: 'page', id: 'own-page', url: 'about:blank', webSocketDebuggerUrl: 'ws://page' };

test('A1: complete browser files accept LF, CRLF and an optional final newline', () => {
  for (const text of [file, file + '\n', file.replace('\n', '\r\n'), file.replace('\n', '\r\n') + '\r\n']) {
    assert.deepEqual(parseDevToolsActivePort(text), info);
  }
  const upper = browserPath.toUpperCase().replace('/DEVTOOLS/BROWSER/', '/devtools/browser/');
  assert.deepEqual(parseDevToolsActivePort(`52568\n${upper}`), { port: 52568, browserPath: upper });
});

test('A2: every partial browser-file prefix is not ready', () => {
  for (let length = 0; length < file.length; length++) {
    assert.equal(parseDevToolsActivePort(file.slice(0, length)), undefined, `prefix ${length}`);
  }
  assert.equal(parseDevToolsActivePort(undefined), undefined);
});

test('A3: invalid ports, paths and extra lines are not complete files', () => {
  for (const port of ['0', '65536', '012', ' 1', '12a', '-1']) {
    assert.equal(parseDevToolsActivePort(`${port}\n${browserPath}`), undefined);
  }
  for (const path of ['/devtools/browser/not-a-uuid', browserPath + '?x', '/other/' + browserPath, browserPath + '#x']) {
    assert.equal(parseDevToolsActivePort(`52568\n${path}`), undefined);
  }
  assert.equal(parseDevToolsActivePort(file + '\nextra'), undefined);
  assert.equal(parseDevToolsActivePort(file + '\n\n'), undefined);
});

test('A4: launch asks the browser for exactly one fresh port', () => {
  const args = browserLaunchArgs('own profile', ['--headless=new', '--disable-gpu']);
  assert.deepEqual(args.slice(0, 2), ['--headless=new', '--disable-gpu']);
  assert.deepEqual(args.filter((arg) => arg.startsWith('--remote-debugging-port=')), ['--remote-debugging-port=0']);
  assert.ok(args.includes('--user-data-dir=own profile'));
  assert.ok(args.includes('--window-size=1240,780') && args.includes('about:blank'));
});

test('A5: the isolation switches are always in the launch, exactly once, and there is no way to leave them out', () => {
  assert.ok(ISOLATION_SWITCHES.includes('--disable-features=msImplicitSignin') && ISOLATION_SWITCHES.includes('--disable-sync'));
  const args = browserLaunchArgs('p', ['--headless=new', '--disable-sync']);
  for (const flag of ISOLATION_SWITCHES) assert.equal(args.filter((a) => a === flag).length, 1, flag);
  // a third argument (the old "isolate = false") changes nothing
  const stillThere = browserLaunchArgs('p', [], false);
  for (const flag of ISOLATION_SWITCHES) assert.equal(stillThere.filter((a) => a === flag).length, 1, flag);
});

test('A6: only our own page may be open; anything else is named by kind, never by address', () => {
  const own = 'http://127.0.0.1:5000';
  const fine = [
    { type: 'page', url: 'about:blank' }, { type: 'page', url: '' }, { type: 'page', url: `${own}/v2#board` }, { type: 'browser_ui', url: 'chrome://x/' },
  ];
  assert.deepEqual(unexpectedTargets(fine, own), []);
  const bad = [
    { type: 'page', url: 'https://account.example/secret-name' }, { type: 'service_worker', url: 'chrome-extension://abc/sw.js' },
    { type: 'background_page', url: 'chrome-extension://abc/bg.html' }, { type: 'page', url: 'edge://welcome' },
    { type: 'iframe', url: 'https://x.example/' }, { type: 'page', url: 'http://127.0.0.1:5001/' },
    { type: 'page', url: `${own}.evil.example/` }, { type: 'service_worker' },
  ];
  const found = unexpectedTargets([...fine, ...bad], own);
  assert.deepEqual(found, ['page https', 'service_worker chrome-extension', 'background_page chrome-extension',
    'page edge', 'iframe https', 'page http', 'page http', 'service_worker no-url']);
  assert.ok(!found.join(' ').includes('secret-name') && !found.join(' ').includes('abc'));
  assert.deepEqual(unexpectedTargets(undefined, own), []);
});

// Invented data only: a foreign page is found; "could not read", "empty" and "foreign" are three different results with
// three different texts, and only the last one speaks of a foreign page.
test('A7: the open-pages result tells "could not read", "empty" and "foreign page" apart', () => {
  const own = 'http://127.0.0.1:5000';
  const ok = [{ type: 'page', url: `${own}/v2` }, { type: 'browser_ui', url: 'chrome://x/' }];
  assert.deepEqual(classifyOpenPages(ok, own), { result: 'ok', foreign: [] });
  assert.deepEqual(classifyOpenPages([...ok, { type: 'page', url: 'https://other.example/a' }], own),
    { result: 'foreign', foreign: ['page https'] });
  assert.equal(classifyOpenPages([], own).result, 'empty');
  for (const unreadable of [undefined, null, 'text', {}, [null], [{ type: 'page' }], [{ url: 'about:blank' }], [{ type: 1, url: 'x' }]]) {
    assert.equal(classifyOpenPages(unreadable, own).result, 'unreadable', JSON.stringify(unreadable));
  }
  const texts = ['unreadable', 'empty', 'foreign'].map((result) => openPagesProblem('atStart', { result, foreign: ['page https'] }));
  assert.equal(new Set(texts).size, 3);
  assert.deepEqual(texts.map((t) => /foreign page/.test(t)), [false, false, true]);
  assert.ok(!texts[2].includes('other.example'));
  assert.equal(ISOLATION_EXIT, 87);
});

test('A8: a report never carries the browser\'s own text, only how much there was', () => {
  const said = redactedOutput('account-name@example.test signed in');
  assert.ok(!said.includes('account-name') && /\d+ bytes/.test(said));
  assert.match(redactedOutput(''), /^\(0 bytes/);
});

test('A8b: one permission, the value 1 of one variable, decides before anything is made or started', () => {
  assert.equal(REAL_BROWSER_VAR, 'AGENTTALK_TEST_REAL_BROWSER');
  assert.equal(realBrowserRefusal({ [REAL_BROWSER_VAR]: '1' }), undefined);
  for (const env of [{}, { [REAL_BROWSER_VAR]: '0' }, { [REAL_BROWSER_VAR]: 'true' }, { [REAL_BROWSER_VAR]: '' },
    // the two variables only a GitHub leg sets, and CI itself, give no permission
    { AGENTTALK_TEST_GATEWAY_PORTS: '1', AGENTTALK_TEST_BUILD_TOOLS: '1', CI: 'true', GITHUB_ACTIONS: 'true' }, undefined]) {
    const said = realBrowserRefusal(env);
    assert.match(said, /AGENTTALK_TEST_REAL_BROWSER=1/);
    assert.match(said, /sign in/);
  }
  assert.equal(NO_PERMISSION_EXIT, 89);
  assert.equal(ENDED_LINE, 'browser ended: confirmed');
});

test('A9: a start gets a new private folder; one that exists is refused', () => {
  const made = [];
  const fsMod = { mkdirSync: (p, o) => { if (made.includes(p)) throw Object.assign(new Error('x'), { code: 'EEXIST' }); made.push(p); assert.equal(o.mode, 0o700); } };
  makePrivateProfile(fsMod, 'a');
  assert.throws(() => makePrivateProfile(fsMod, 'a'), /already exists/);
  assert.throws(() => makePrivateProfile({ mkdirSync: () => { throw Object.assign(new Error('no'), { code: 'EACCES' }); } }, 'b'), /no/);
});

test('A10: the browser is waited for with a time limit, asked politely first and forced after', async () => {
  const slept = [];
  const sleepFn = async (ms) => { slept.push(ms); };
  const quick = { exited: false, kills: [], kill(sig) { this.kills.push(sig || 'TERM'); this.exited = true; return true; } };
  assert.equal(await stopBrowser(quick, () => quick.exited, { sleepFn }), true);
  assert.deepEqual(quick.kills, ['TERM']);
  const stubborn = { exited: false, kills: [], kill(sig) { this.kills.push(sig || 'TERM'); if (sig === 'SIGKILL') this.exited = true; return true; } };
  assert.equal(await stopBrowser(stubborn, () => stubborn.exited, { sleepFn, graceMs: 300, killMs: 300, stepMs: 100 }), true);
  assert.deepEqual(stubborn.kills, ['TERM', 'SIGKILL']);
  const never = { kills: [], kill(sig) { this.kills.push(sig || 'TERM'); return true; } };
  assert.equal(await stopBrowser(never, () => false, { sleepFn, graceMs: 300, killMs: 300, stepMs: 100 }), false);
  // asked to quit by itself first: no outside kill needed when it goes
  const polite = { exited: false, kills: [], kill(sig) { this.kills.push(sig || 'TERM'); } };
  assert.equal(await stopBrowser(polite, () => polite.exited, { sleepFn, askToQuit: async () => { polite.exited = true; return true; } }), true);
  assert.deepEqual(polite.kills, []);
  // asked, but it did not go: ended from outside; a failing ask does not matter
  const deaf = { exited: false, kills: [], kill(sig) { this.kills.push(sig || 'TERM'); this.exited = true; return true; } };
  assert.equal(await stopBrowser(deaf, () => deaf.exited, { sleepFn, graceMs: 200, stepMs: 100, askToQuit: async () => { throw new Error('no socket'); } }), true);
  assert.deepEqual(deaf.kills, ['TERM']);
  // A start program that handed over to a browser and ended by itself, before it was asked: no confirmation, and nothing
  // is asked or ended (no search for another process)
  const gone = { kill() { throw new Error('must not be called'); } };
  let asked = false;
  assert.equal(await stopBrowser(gone, () => true, { sleepFn, askToQuit: async () => { asked = true; } }), false);
  assert.equal(asked, false);
  // The ask itself fails and the start program ends at that moment, or while it is waited for afterwards: no request and
  // no stop signal went out, so no confirmation (a retry could start a second browser beside a live first one)
  const duringAsk = { exited: false, kills: [], kill(sig) { this.kills.push(sig || 'TERM'); } };
  assert.equal(await stopBrowser(duringAsk, () => duringAsk.exited, { sleepFn, askToQuit: async () => { duringAsk.exited = true; throw new Error('no socket'); } }), false);
  const duringWait = { exited: false, kills: [], kill(sig) { this.kills.push(sig || 'TERM'); } };
  let polls = 0;
  assert.equal(await stopBrowser(duringWait, () => duringWait.exited, { sleepFn: async () => { if (++polls === 2) duringWait.exited = true; }, askToQuit: async () => { throw new Error('no socket'); } }), false);
  assert.deepEqual([duringAsk.kills, duringWait.kills], [[], []]);
  // the request was sent, then it ended: confirmed
  const sent = { exited: false, kills: [], kill() {} };
  assert.equal(await stopBrowser(sent, () => sent.exited, { sleepFn: async () => { sent.exited = true; }, askToQuit: async () => true }), true);
});

// An end counts only when some stop request really went out (the quit request, or a signal that returned true) AND the
// browser then ended; a later failure keeps an earlier success. [name, ask, TERM, KILL, when it ends]
test('A10b: an end is confirmed only after a stop request was really sent, whichever way it went', async () => {
  const cases = [
    ['gone', false, false, false, 'start'], ['opening', 'throw', false, false, 'ask'], ['waiting', 'throw', false, false, 1],
    ['no session', false, false, false, 1], ['sent', true, false, false, 1], ['normal TERM', false, true, false, 3],
    ['normal KILL', false, false, true, 5], ['TERM refused', false, false, false, 3], ['TERM throws', 'throw', 'throw', false, 3],
    ['KILL refused', 'throw', false, false, 5], ['KILL throws', false, false, 'throw', 5], ['sent first', true, false, false, 5],
    ['TERM sent first', false, true, false, 5], ['never', true, true, true, 99],
  ];
  for (const [name, ask, term, kill, when] of cases) {
    let exit = when === 'start', sent = false, polls = 0;
    const attempt = (result) => { if (result === 'throw') throw new Error(name); if (result === true) sent = true; return result; };
    const child = { kill(sig = 'TERM') { return attempt(sig === 'TERM' ? term : kill); } };
    const confirmed = await stopBrowser(child, () => exit, {
      askToQuit: async () => { if (when === 'ask') exit = true; return attempt(ask); },
      sleepFn: async () => { if (++polls === when) exit = true; }, graceMs: 2, killMs: 2, stepMs: 1 });
    assert.equal(confirmed, sent && exit, name);
  }
});

for (const [name, exitBeforeOpen, confirmed, actions] of [
  ['A10c: an exit while the quit connection opens is unconfirmed', true, false, ['close socket']],
  ['A10d: an exit after the quit request is confirmed', false, true, ['Browser.close']],
]) {
  test(name, async () => {
    let exited = false;
    const hasExited = () => exited;
    const seen = [];
    const sock = {
      send(message) { seen.push(JSON.parse(message).method); },
      close() { seen.push('close socket'); },
    };
    const stopped = stopBrowser({}, hasExited, {
      askToQuit: () => sendBrowserClose(sock, hasExited),
      sleepFn: async () => { exited = true; },
    });
    if (exitBeforeOpen) exited = true;
    sock.onopen();
    assert.equal(await stopped, confirmed);
    assert.deepEqual(seen, actions);
  });
}

test('A11: exactly one blank page must be open, and it must be the chosen one, before the first page is driven', () => {
  const page = (id, url) => ({ type: 'page', id, url });
  assert.equal(blankPageProblem([page('a', 'about:blank'), { type: 'browser_ui', id: 'ui', url: '' }], 'a'), undefined);
  assert.match(blankPageProblem([page('a', 'about:blank'), page('b', 'about:blank')], 'a'), /2 blank pages/);
  assert.match(blankPageProblem([page('a', 'about:blank'), page('b', '')], 'a'), /2 blank pages/);
  assert.match(blankPageProblem([], 'a'), /0 blank pages/);
  assert.match(blankPageProblem(undefined, 'a'), /0 blank pages/);
  assert.match(blankPageProblem([page('b', 'about:blank')], 'a'), /not the page this check chose/);
});

test('A12: the 390-pixel case starts only from the mistake it is for', () => {
  const ok = { thread: true, width: 390, tab: 'needs', messages: 30, hidden: true };
  assert.equal(phoneStartProblem(ok), undefined);
  assert.match(phoneStartProblem({ ...ok, thread: false }), /not drawn/);
  assert.match(phoneStartProblem({ ...ok, width: 1240 }), /1240 pixels/);
  assert.match(phoneStartProblem({ ...ok, tab: 'lead' }), /"lead" tab/);
  assert.match(phoneStartProblem({ ...ok, messages: 12 }), /12 messages/);
  assert.match(phoneStartProblem({ ...ok, hidden: false }), /not hidden/);
  assert.match(phoneStartProblem(undefined), /not drawn/);
});

test('A13: a run that reaches its end without the browser confirmed ended exits with an error', () => {
  assert.equal(finishCode(true), 0);
  assert.notEqual(finishCode(false), 0);
});

test('B1/B2: ownership requires the exact parsed browser endpoint', () => {
  assert.doesNotThrow(() => assertOwnEndpoint(ownVersion, info));
  const urls = [
    `ws://127.0.0.1:52568${browserPath.replace('123456789abc', '123456789abd')}`,
    `ws://127.0.0.1:52568/devtools/browser/OTHER?copied=${browserPath}`,
    ownVersion.webSocketDebuggerUrl + '#fragment', ownVersion.webSocketDebuggerUrl + '?x',
    ownVersion.webSocketDebuggerUrl.replace('52568', '52569'),
    ownVersion.webSocketDebuggerUrl.replace('ws:', 'wss:'),
    ownVersion.webSocketDebuggerUrl.replace('127.0.0.1', 'localhost'),
    ownVersion.webSocketDebuggerUrl.replace('127.0.0.1', '[::1]'),
    'not-a-url' + browserPath, '', 12, null,
  ];
  for (const value of [...urls.map((url) => ({ webSocketDebuggerUrl: url })), {}, null, 'bad']) {
    assert.throws(() => assertOwnEndpoint(value, info),
      (error) => error instanceof NotThisBrowserError && /52568.*different program/.test(error.message));
  }
});

function sessionDeps(clock, overrides = {}) {
  return {
    readActivePort: async () => file,
    fetchJson: async (url) => url.endsWith('/json/version') ? ownVersion : [page],
    fetchText: async () => ({ ok: true, status: 200, body: 'activated' }),
    deadline: makeDeadline(90000, clock), sleep: clock.sleep, checkExited: () => null,
    getDiagnostics: () => 'file diagnostic', ...overrides,
  };
}

async function withFakeDate(clock, action) {
  // Also expose the injected clock to an accidentally renewed makeDeadline().
  const realNow = Date.now;
  Date.now = clock.now;
  try { return await action(); } finally { Date.now = realNow; }
}

test('C1: the startup seam shares the discovered base and caps every activation', async () => {
  const clock = fakeClock();
  const texts = [undefined, undefined, file.slice(0, 6), file.slice(0, -1), file];
  const urls = [], actions = [];
  let reads = 0, versions = 0, lists = 0, failAction = false;
  const session = await startDevToolsSession(sessionDeps(clock, {
    readActivePort: async () => { reads++; return texts.shift(); },
    fetchJson: async (url) => {
      urls.push(url);
      if (url.endsWith('/json/version')) {
        if (++versions === 1) throw new Error('not ready');
        return ownVersion;
      }
      return ++lists === 1 ? [] : [page];
    },
    fetchText: async (url, capMs) => {
      actions.push([url, capMs]);
      return failAction ? { ok: false, status: 500, body: 'x' } : { ok: true, status: 200, body: 'ok' };
    },
  }));
  assert.equal(session.base, 'http://127.0.0.1:52568');
  assert.deepEqual(session.info, info);
  assert.deepEqual(session.page, page);
  assert.equal(reads, 5);
  assert.ok(urls.length >= 4 && urls.every((url) => url.startsWith(session.base + '/')));
  await session.activate(page.id);
  await session.activate(page.id);
  assert.deepEqual(actions, Array(2).fill([`${session.base}/json/activate/own-page`, PER_REQUEST_CAP_MS]));
  failAction = true;
  await assert.rejects(() => session.activate(page.id), /could not activate the browser target: http 500 x/);
  assert.equal(actions.at(-1)[1], PER_REQUEST_CAP_MS);
  assert.equal(reads, 5, 'the file is read only until it is complete');
});

test('C2: a wrong browser is fatal before any page request or retry', async () => {
  const clock = fakeClock();
  let pages = 0;
  await assert.rejects(() => startDevToolsSession(sessionDeps(clock, {
    fetchJson: async (url) => {
      if (url.endsWith('/json/version')) return { webSocketDebuggerUrl: 'ws://other' };
      pages++;
      return [page];
    },
  })), NotThisBrowserError);
  assert.equal(clock.now(), 0);
  assert.equal(pages, 0);
});

for (const phase of ['file', 'version']) {
  test(`C3: exit during ${phase} stops on the next round`, async () => {
    const clock = fakeClock();
    await assert.rejects(() => startDevToolsSession(sessionDeps(clock, {
      readActivePort: async () => phase === 'file' ? undefined : file,
      fetchJson: async () => undefined,
      checkExited: () => clock.now() >= 150 ? { code: 7, stderr: 'gone' } : null,
    })), (error) => error instanceof FatalExitError && error.exitInfo.code === 7);
    assert.equal(clock.now(), 150);
  });
}

for (const phase of ['file-spent', 'version', 'page', 'file-zero']) {
  test(`C4: ${phase} ends at the absolute shared deadline`, async () => {
    const clock = fakeClock();
    await withFakeDate(clock, async () => {
      const deps = sessionDeps(clock);
      if (phase === 'file-spent') await clock.sleep(60000);
      deps.readActivePort = async () => {
        if (phase.startsWith('file')) return undefined;
        await clock.sleep(Math.max(0, 60000 - clock.now()));
        return file;
      };
      deps.fetchJson = async (url) => {
        if (phase === 'version') return undefined;
        if (url.endsWith('/json/version')) {
          await clock.sleep(Math.max(0, 80000 - clock.now()));
          return ownVersion;
        }
        return [];
      };
      const description = phase.startsWith('file') ? /DevToolsActivePort/ : phase === 'version' ? /\/json\/version/ : /\/json\/list/;
      await assert.rejects(() => startDevToolsSession(deps), (error) => {
        assert.match(error.message, description);
        assert.match(error.message, /file diagnostic/);
        return true;
      });
      assert.equal(clock.now(), 90000);
    });
  });
}

test('C5: an ordinary file read error is retried', async () => {
  const clock = fakeClock();
  let reads = 0;
  const session = await startDevToolsSession(sessionDeps(clock, {
    readActivePort: async () => {
      if (++reads === 1) throw Object.assign(new Error('read error'), { code: 'EACCES' });
      return file;
    },
  }));
  assert.equal(session.page.id, page.id);
  assert.equal(reads, 2);
  assert.equal(clock.now(), 150);
});

// #944: a start-up step the browser never answers ends with a named error (a fake timer: no real time passes).
test('withNoAnswerLimit: a step that never settles rejects with the marker; one that settles passes through', async () => {
  let fire;
  const timers = { setT: (fn) => { fire = fn; return 1; }, clearT: () => {} };
  const stuck = withNoAnswerLimit(new Promise(() => {}), 1000, 'opening the socket', timers);
  fire();
  await assert.rejects(stuck, (e) => e.noAnswer === true && e.message.startsWith(NO_ANSWER_MARK) && e.message.includes('opening the socket'));
  assert.equal(NO_ANSWER_EXIT, 86);
  assert.equal(await withNoAnswerLimit(Promise.resolve('up'), 1000, 'x', timers), 'up');
  await assert.rejects(withNoAnswerLimit(Promise.reject(new Error('boom')), 1000, 'x', timers), /boom/);
});

test('#1352: the extra page is waited for until the list shows its address, with a time limit', async () => {
  const clock = fakeClock();
  const opts = () => ({ deadline: makeDeadline(1000, clock), sleep: clock.sleep });
  const lists = [[{ type: 'page', url: '' }], [{ type: 'page', url: EXTRA_PAGE_URL }]];
  await waitForExtraPage(async () => lists.shift(), opts());
  assert.equal(lists.length, 0);
  await assert.rejects(waitForExtraPage(async () => [{ type: 'page', url: '' }], opts()),
    (e) => !e.isolation && /extra page showing its address/.test(e.message));
});

run();

test('#229: a killed browser or a spent start budget is "no start"; a crash is not', () => {
  assert.match(noStartReason(new FatalExitError('x', { code: null, signal: 'SIGKILL' }), false), /killed before/);
  assert.match(noStartReason(new Error('x'), true), /not ready within 90 s/);
  assert.equal(noStartReason(new FatalExitError('x', { code: 1, signal: null }), true), undefined);
  assert.equal(noStartReason(new Error('x'), false), undefined);
});
