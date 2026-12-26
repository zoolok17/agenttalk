// Real-browser check for the console v2 stream, driven over the DevTools protocol.
// Usage: node console2_browser_check.mjs <browser-exe> <page-url> <new-profile-dir> [launch-flags-json] [sabotage]
// <new-profile-dir> must NOT exist: this script makes it (private) for this one start and refuses an existing one.
// The browser always starts with the switches of console2_browser_switches.json; there is no way to leave them out.
// Exit codes: 86 the browser never answered a start-up step, 87 the open-pages check failed (foreign page, or the list
// could not be read, or was empty), 89 no permission, 1 any other failure. Whatever the exit code, the LAST output line is
// "browser ended: confirmed" only when the browser this script started has really ended; no such line, no browser known gone.
// mode (the last argument): "scroll" (below), "extra-page" (opens one page that is not ours; the run must end with exit 87
// and say "foreign page") or "phone" (#1121: a 390 px wide window, tap "Lead", measure where the conversation is
// scrolled; prints only that measurement and ends).
// launch-flags-json is a JSON array of the platform-specific launch flags (see
// test_console2_browser.py's _browser_launch_flags, the pure function that picks them - the
// sole caller always supplies it); an empty/omitted array means no headless/GPU/sandbox flags
// at all, useful only for manual debugging with a real, visible browser window.
// sabotage, when the literal string "scroll", installs a MutationObserver that snaps the thread
// back to its bottom on every age redraw - a NEGATIVE CONTROL for the F1 scroll check (dev-4's
// own finding): tests/test_console2_browser.py's own negative-control test asserts this makes
// afterRedraw.top come back wrong, proving the atomic setup+baseline fix below actually waits for
// a redraw AFTER scrollTop is set, not one that already happened before it.
// Prints one JSON object of measurements; tests/test_console2_browser.py asserts on it.
//
// What the DOM stub cannot show and this does: a detached element has no scroll layout (the thread
// must be scrolled after insertion), and a redraw that replaces a focused control drops focus to <body>.
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

// The switches that keep a test browser from signing in to an account, syncing, installing extensions or opening any
// page but ours. ONE list, in console2_browser_switches.json, shared with tests/test_console2_browser.py. Found by
// launching a new empty profile one switch at a time (Edge 16 Dec 2026; Chrome checked too):
//   --disable-features=msImplicitSignin  Edge signs in to the Windows account by itself and then syncs and installs that
//        account's extensions; this is the switch that stops it (without it the new profile had an account and web pages
//        and extension pages opened). --disable-sync alone did NOT stop the sign-in.
//   --disable-component-extensions-with-background-pages  stops the browser's built-in extensions starting their
//        background workers (3 in Edge, 4 in Chrome) - nothing else did.
//   --disable-sync, --disable-extensions, --disable-background-networking, --disable-default-apps  no effect on their own in
//        the launches that were tried once the two above were set; kept as cheap safeguards (no sync, no user extensions,
//        no background network, no default apps).
// An unknown switch or feature name is ignored by the browser, so the list is safe on Chrome and Chromium too.
export const ISOLATION_SWITCHES = JSON.parse(
  fs.readFileSync(new URL('./console2_browser_switches.json', import.meta.url), 'utf8'),
).switches;

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// PR #230 delta review, F2: a single per-HTTP-attempt cap. Every attempt gets the SMALLER of this
// and whatever remains of the shared budget, so one stalled attempt cannot eat the whole thing,
// and several retries stay possible within the overall deadline.
export const PER_REQUEST_CAP_MS = 10000;
// The overall startup budget (DevTools up AND a page target found) - ONE shared elapsed-time
// clock, not two independent ones (see makeDeadline/F2 below).
export const STARTUP_BUDGET_MS = 90000;
// #944: one macOS run stood still for all 240 s with no output; which step it stopped at is not known. These start-up
// steps had no time limit of their own. Now each ends with its own exit code, NO_ANSWER_EXIT, which nothing else uses
// (page text can never produce it), so the test's retry looks at the exit code and not at any text.
export const NO_ANSWER_MARK = 'BROWSER_NO_ANSWER';
export const NO_ANSWER_EXIT = 86;
export const NO_ANSWER_LIMIT_MS = 30000;
export function withNoAnswerLimit(promise, ms, what, { setT = setTimeout, clearT = clearTimeout } = {}) {
  let timer;
  const limit = new Promise((_, reject) => {
    timer = setT(() => reject(Object.assign(
      new Error(`${NO_ANSWER_MARK}: the browser did not answer within ${ms} ms (${what})`), { noAnswer: true })), ms);
  });
  return Promise.race([promise, limit]).finally(() => clearT(timer));
}
// #229: a browser that was killed from outside, or missed the start budget, never started: like a silent one.
export function noStartReason(e, budgetSpent) {
  if (e instanceof FatalExitError) return e.exitInfo.signal === 'SIGKILL' ? 'the browser was killed before it was ready' : undefined;
  return budgetSpent ? `the browser was not ready within ${STARTUP_BUDGET_MS / 1000} s` : undefined;
}
// #315: how long to wait for the page's first draw (thread and watched label) after the fixed settle sleep.
export const FIRST_DRAW_BUDGET_MS = 60000;
// How long a list of open pages that cannot be read yet (or is still empty) is asked for again.
export const OPEN_PAGES_BUDGET_MS = 10000;

// A single overall elapsed-time budget, meant to be created ONCE and threaded through every wait
// composed from it. PR #230 delta review, F2: the previous code gave waitForPageTarget its OWN
// fresh 90s timeout, which internally called json() - ALSO its own fresh 90s timeout - so a
// reviewer's fake-clock composition measured 180,050 ms total: two independent deadlines, each
// blind to how much the OTHER had already spent. A shared `deadline` object fixes that at the
// root - every consumer asks the SAME clock "how much is left", never starts its own.
export function makeDeadline(totalMs, { now = Date.now } = {}) {
  const start = now();
  return {
    remainingMs: () => Math.max(0, totalMs - (now() - start)),
    expired: () => now() - start >= totalMs,
  };
}

// PR #230 delta review, F3: thrown ONLY when `checkExited` reports a real process exit -
// deliberately a DISTINCT class from an ordinary "not ready yet" failure (connection refused, a
// malformed response), so a blanket `catch` elsewhere can tell "the browser is DEAD, stop retrying"
// apart from "try again shortly" and never swallow the former. The previous code's outer
// waitForPageTarget loop caught its inner json() call's own already-correct fatal-exit error with
// the SAME catch-all used for transient failures, discarding the exit code/stderr and just
// retrying blindly until its own timeout - this is what let that information get lost.
export class FatalExitError extends Error {
  constructor(describe, exitInfo) {
    super(`${describe || 'condition'}: the process exited before it was met (${JSON.stringify(exitInfo)})`);
    this.name = 'FatalExitError';
    this.exitInfo = exitInfo;
  }
}

// Retries `fn` until it resolves to a value other than `undefined`, bounded by a SHARED `deadline`
// (a makeDeadline() - never its own fresh timeout, see above).
//
// CONTRACT: `fn(remainingMs)` must bound ITSELF to (at most) the `remainingMs` it is given - e.g.
// via its own AbortSignal.timeout(min(remainingMs, someCap)), like makeFetchJson below. This loop
// does not race attempts against anything; it awaits each one fully, then sleeps one poll interval,
// then repeats. A never-settling `fn` is not this loop's problem to solve - it is `fn`'s, by
// actually releasing whatever resource it is waiting on.
//
// PR #230 delta review round 2, N1 (connector, [major]): an EARLIER version of this loop raced
// each `fn()` attempt against a poll-interval "tick" so a slow-but-alive attempt could still be
// waited on across iterations without re-invoking `fn`. That race meant a FAST attempt (an
// immediate rejection, or an immediate `undefined`) never actually awaited the poll-interval sleep
// at all - `pending` simply won the race every time - so `intervalMs` throttled nothing: a refused
// connection or an empty page-target list could be retried tens of thousands of times per second
// while Chromium was still starting. Racing is unnecessary here in the first place: every real
// attempt in this file is already a single bounded fetch (its own AbortSignal.timeout), so the
// loop only needs to await each attempt fully and then genuinely await its own sleep before trying
// again - never a race, so the sleep can never be skipped.
//
// A FatalExitError is NEVER swallowed as "not ready yet" (F3): it propagates immediately, with its
// exit code/stderr intact, from anywhere inside `fn`. Every dependency is injectable (`sleepFn`)
// so this is unit-testable against a stub with no real browser, process or timers - see
// console2_browser_check_wait.test.mjs.
export async function waitForDeadline(fn, {
  deadline, intervalMs = 150, sleep: sleepFn = sleep, checkExited, describe, getDiagnostics,
} = {}) {
  for (;;) {
    const exitedBefore = checkExited && checkExited();
    if (exitedBefore) throw new FatalExitError(describe, exitedBefore);
    if (deadline.expired()) {
      // Connector P2 (N1, round 1): the browser can stay ALIVE (no exit, so no FatalExitError)
      // while never exposing the DevTools endpoint - exactly the slow-startup path this whole
      // change exists to diagnose. The old fixed-attempt-budget error always included the
      // accumulated stderr; this one must too, not only the (already-covered) fatal-exit path.
      const extra = getDiagnostics && getDiagnostics();
      throw new Error(`${describe || 'condition'} did not happen within the shared budget`
        + (extra ? `; ${extra}` : ''));
    }
    let settled;
    try { settled = { ok: true, value: await fn(deadline.remainingMs()) }; } catch (e) { settled = { ok: false, error: e }; }
    if (!settled.ok) {
      if (settled.error instanceof FatalExitError) throw settled.error;
      // an ordinary failure - not ready yet; fall through to the paced sleep below, then retry
    } else if (settled.value !== undefined) {
      return settled.value;
    }
    await sleepFn(Math.max(0, Math.min(intervalMs, deadline.remainingMs())));
  }
}

// The page this check drives is the one it opened itself: the browser is started on about:blank. Taking "the first page in
// the list" can take something else (a dialog the browser opened, 500 x 320, whose thread then has no height), so the
// page is chosen by that address and nothing else counts until it is there.
export const OWN_PAGE_URL = 'about:blank';

// Issue #229: `/json/list` can answer OK before the browser has created its initial page target
// yet (a startup race, distinct from the DevTools HTTP endpoint merely being up at all) - the
// previous code took the FIRST list response unconditionally and crashed on the missing target
// (`Cannot read properties of undefined (reading 'id')`) rather than waiting for one to exist.
// `listTargetsOnce` must be a SINGLE bounded attempt (never its own retry loop, or F2's nested-
// deadline bug returns) - opts.deadline/opts.checkExited are required, shared with whatever else
// draws from the same overall budget.
export async function waitForPageTarget(listTargetsOnce, opts) {
  const found = await waitForDeadline(async (remainingMs) => {
    const targets = await listTargetsOnce(remainingMs);
    if (!Array.isArray(targets)) return undefined;
    const mine = targets.filter((t) => t.type === 'page' && t.url === OWN_PAGE_URL);
    return mine.length === 0 ? undefined : mine.length === 1 ? mine[0] : mine;   // two or more: stop, below
  }, { intervalMs: 150, describe: 'the page this check opened (about:blank) appearing in /json/list', ...opts });
  // Exactly one match, or nothing is driven: with two blank pages there is no telling which one is ours.
  if (Array.isArray(found)) throw new Error(`${found.length} blank pages are open, so the page this check opened cannot be told apart; no page is driven`);
  return found;
}

// #1352: a new page is listed before it has an address, and a page without one does not count: wait for the address.
export const EXTRA_PAGE_URL = 'http://extra.invalid/';
export async function waitForExtraPage(listTargetsOnce, opts) {
  await waitForDeadline(async (ms) => ((await listTargetsOnce(ms)).some((t) => t.url === EXTRA_PAGE_URL) || undefined),
    { describe: 'the extra page showing its address in /json/list', ...opts });
}

export function browserLaunchArgs(profile, extraFlags) {
  // The isolation switches are always added here, so a manual run without launch flags is safe too; one the caller
  // already gave is not repeated. There is no way to leave them out.
  const isolation = ISOLATION_SWITCHES.filter((flag) => !extraFlags.includes(flag));
  return [...extraFlags, ...isolation, `--user-data-dir=${profile}`,
    '--remote-debugging-port=0', '--window-size=1240,780', OWN_PAGE_URL];
}

// What a test browser may have open: its own window (Chrome lists it as type browser_ui), an empty tab, and the page under
// test (its origin). Anything else - another page, an extension page or worker, an https page, an iframe of someone else -
// is returned as "type scheme" (never the address: it could hold an account name). Needs no internet.
export function unexpectedTargets(targets, ownOrigin) {
  const bad = [];
  for (const t of Array.isArray(targets) ? targets : []) {
    const url = typeof t.url === 'string' ? t.url : '';
    const own = ownOrigin && (url === ownOrigin || url.startsWith(ownOrigin + '/'));
    // A page with no address yet is a tab that has not loaded anything: it shows no account's content.
    if (t.type === 'browser_ui' || own || (t.type === 'page' && (url === 'about:blank' || url === ''))) continue;
    bad.push(`${t.type} ${url.split(':', 1)[0] || 'no-url'}`);
  }
  return bad;
}

// Three different results, never mixed up: the list could not be read at all, the list is empty, or the list
// names a page that is not ours. Only the last one is a foreign page. An entry that is not an object with a text
// `type` and a text `url` also means "could not read" (nothing is guessed from a half-readable list).
export function classifyOpenPages(list, ownOrigin) {
  if (!Array.isArray(list)) return { result: 'unreadable', foreign: [] };
  if (list.some((t) => !t || typeof t !== 'object' || typeof t.type !== 'string' || typeof t.url !== 'string')) {
    return { result: 'unreadable', foreign: [] };
  }
  if (list.length === 0) return { result: 'empty', foreign: [] };
  const foreign = unexpectedTargets(list, ownOrigin);
  return { result: foreign.length ? 'foreign' : 'ok', foreign };
}

// Directly before the first page is driven: exactly one blank page is open and it is the chosen one. Text, or undefined.
export function blankPageProblem(list, chosenId) {
  const blank = (Array.isArray(list) ? list : []).filter((t) => t && t.type === 'page' && (t.url === OWN_PAGE_URL || t.url === ''));
  if (blank.length !== 1) return `${blank.length} blank pages are open before the first page is driven; exactly one is needed`;
  if (blank[0].id !== chosenId) return 'the one blank page open is not the page this check chose; no page is driven';
  return undefined;
}

// 3: the 390-pixel case starts from the mistake it is for: the phone width, the "Needs you" tab, and the conversation
// drawn with its 30 messages while it is hidden. Text (what is missing), or undefined.
export function phoneStartProblem(s) {
  if (!s || !s.thread) return 'the conversation is not drawn yet';
  if (s.width !== 390) return `the window is ${s.width} pixels wide, not 390`;
  if (s.tab !== 'needs') return `the page shows the "${s.tab}" tab, not "Needs you"`;
  if (s.messages !== 30) return `the conversation has ${s.messages} messages, not 30`;
  if (!s.hidden) return 'the conversation is not hidden before the tap';
  return undefined;
}

// 4: the exit code of a run that got as far as its end: an unconfirmed end of the browser is an error too.
export const NOT_ENDED_EXIT = 88;
export function finishCode(browserEnded) { return browserEnded ? 0 : NOT_ENDED_EXIT; }

export const ISOLATION_EXIT = 87;
export const NO_PERMISSION_EXIT = 89;
// The LAST line of the output, printed only when the browser this script started has really ended (its own child, by its
// own handle). A caller that does not see it, for whatever reason, does not know the browser is gone.
export const ENDED_LINE = 'browser ended: confirmed';

// One permission for a real browser start: this variable, set to exactly 1, on purpose (GitHub's hosted test machines set it
// in the workflow). Without it nothing is made and nothing is started.
export const REAL_BROWSER_VAR = 'AGENTTALK_TEST_REAL_BROWSER';
export function realBrowserRefusal(env) {
  if (env && env[REAL_BROWSER_VAR] === '1') return undefined;
  return `not starting a browser: it could sign in to the account of whoever uses this computer; set ${REAL_BROWSER_VAR}=1 to allow it on purpose`;
}

export function openPagesProblem(when, { result, foreign }) {
  if (result === 'unreadable') return `could not read the list of open pages (${when}); the browser is not known to be isolated`;
  if (result === 'empty') return `the list of open pages was empty (${when}); the browser is not known to be isolated`;
  return `foreign page (${when}): ${foreign.join(', ')}`;
}

// The browser's own text can name an account, so a report never carries it: only how much there was.
export function redactedOutput(text) {
  return `(${Buffer.byteLength(String(text || ''), 'utf8')} bytes of browser output withheld; it can name an account)`;
}

// Every start gets a NEW private folder made here; one that already exists is refused, so a folder that holds
// someone's earlier data (or an account's) is never reused.
export function makePrivateProfile(fsMod, profile) {
  try {
    fsMod.mkdirSync(profile, { mode: 0o700 });
  } catch (error) {
    if (error && error.code === 'EEXIST') {
      throw new Error('the profile folder already exists: a test browser always starts in a new, private folder');
    }
    throw error;
  }
}

export async function sendBrowserClose(sock, hasExited) {
  await new Promise((resolve, reject) => { sock.onopen = resolve; sock.onerror = reject; setTimeout(reject, 3000); });
  if (hasExited()) {
    sock.close();
    return false;
  }
  sock.send(JSON.stringify({ id: 1, method: 'Browser.close' }));
  return true;
}

// Ask the browser to quit, wait (bounded) until it really has, and only then let the caller go on, so nothing still
// holds or writes the profile folder. A browser that quits by itself first (`askToQuit`, the DevTools way) saves its
// preferences on the way out, which the caller reads afterwards; only then is it ended from outside. Returns whether it
// ended AFTER it was asked to: a process that had already ended before that may be a start program that handed over to a
// browser that still runs, so that is no confirmation; nor is an end during a failed ask, when no request and no stop
// signal went out. `askToQuit` returns true only when the request really was sent.
export async function stopBrowser(child, hasExited, { askToQuit, sleepFn = sleep, graceMs = 8000, killMs = 3000, stepMs = 100 } = {}) {
  if (hasExited()) return false;
  let sent = false;   // some stop request really went out: the quit request, or a signal that returned true
  if (askToQuit) {
    try { sent = (await askToQuit()) === true || sent; } catch (e) { /* then it is ended from outside below */ }
    for (let waited = 0; waited < graceMs && !hasExited(); waited += stepMs) await sleepFn(stepMs);
    if (hasExited()) return sent;
  }
  try { sent = child.kill() === true || sent; } catch (e) { /* already gone */ }
  for (let waited = 0; waited < graceMs && !hasExited(); waited += stepMs) await sleepFn(stepMs);
  if (hasExited()) return sent;
  try { sent = child.kill('SIGKILL') === true || sent; } catch (e) { /* already gone */ }
  for (let waited = 0; waited < killMs && !hasExited(); waited += stepMs) await sleepFn(stepMs);
  return Boolean(hasExited()) && sent;
}

export function parseDevToolsActivePort(text) {
  if (typeof text !== 'string') return undefined;
  const lines = text.split(/\r?\n/);
  if (lines.at(-1) === '') lines.pop();
  if (lines.length !== 2 || !/^[1-9][0-9]{0,4}$/.test(lines[0]) || Number(lines[0]) > 65535) return undefined;
  if (!/^\/devtools\/browser\/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/.test(lines[1])) return undefined;
  return { port: Number(lines[0]), browserPath: lines[1] };
}

export class NotThisBrowserError extends Error {
  constructor(port) {
    super(`the DevTools endpoint on port ${port} belongs to a different program`);
    this.name = 'NotThisBrowserError';
  }
}

export function assertOwnEndpoint(version, { port, browserPath }) {
  let url;
  try {
    if (!version || typeof version !== 'object' || typeof version.webSocketDebuggerUrl !== 'string') throw new TypeError();
    url = new URL(version.webSocketDebuggerUrl);
  } catch {
    throw new NotThisBrowserError(port);
  }
  if (url.protocol !== 'ws:' || url.hostname !== '127.0.0.1' || url.port !== String(port)
      || url.pathname !== browserPath || url.search !== '' || url.hash !== '') throw new NotThisBrowserError(port);
}

export function makeReadActivePort(fsPromises, profile) {
  return async () => {
    try { return await fsPromises.readFile(join(profile, 'DevToolsActivePort'), 'utf8'); }
    catch (error) { if (error.code === 'ENOENT') return undefined; throw error; }
  };
}

export async function clearActivePort(fsPromises, profile) {
  try { await fsPromises.rm(join(profile, 'DevToolsActivePort'), { force: true }); }
  catch (error) { throw new Error(`could not remove the stale DevToolsActivePort before starting the browser: ${error.message}`); }
}

export function makeFetchJson(fetchImpl) {
  return async (url, remainingMs) => {
    const capMs = Math.max(1, Math.min(remainingMs, PER_REQUEST_CAP_MS));
    const r = await fetchImpl(url, { signal: AbortSignal.timeout(capMs) });
    return r.ok ? await r.json() : undefined;
  };
}

export function makeFetchText(fetchImpl) {
  return async (url, capMs) => {
    const r = await fetchImpl(url, { signal: AbortSignal.timeout(capMs) });
    return { ok: r.ok, status: r.status, body: await r.text() };
  };
}

export async function startDevToolsSession({ readActivePort, fetchJson, fetchText, checkExited, deadline, sleep: sleepFn = sleep, getDiagnostics }) {
  const info = await waitForDeadline(async () => parseDevToolsActivePort(await readActivePort()), {
    deadline, checkExited, sleep: sleepFn, describe: 'the DevToolsActivePort file in the browser profile', getDiagnostics,
  });
  const base = `http://127.0.0.1:${info.port}`;
  const version = await waitForDeadline((ms) => fetchJson(base + '/json/version', ms), {
    deadline, checkExited, sleep: sleepFn, describe: `the DevTools endpoint (${base}/json/version)`, getDiagnostics,
  });
  assertOwnEndpoint(version, info);
  const page = await waitForPageTarget((ms) => fetchJson(base + '/json/list', ms), {
    deadline, checkExited, sleep: sleepFn, getDiagnostics,
  });
  const activate = async (id) => {
    const r = await fetchText(base + '/json/activate/' + id, PER_REQUEST_CAP_MS);
    if (!r.ok) throw new Error(`could not activate the browser target: http ${r.status} ${r.body}`);
  };
  return { base, info, page, activate };
}

// Everything below this line is the check's own entrypoint - spawning a real browser and driving
// it over CDP - guarded so importing the pure helpers above (for a unit test) never also does that.
async function main() {
const [exe, pageUrl, profile, flagsJson, sabotage] = process.argv.slice(2);
const extraFlags = flagsJson ? JSON.parse(flagsJson) : [];

// The page can carry more than one `.c2-age` label at once (one per open card), each on its OWN
// independent clock, and "the first .c2-age" is neither stable (DOM/queue order depends on
// relative age, which the fixture or a real store can change run to run) nor guaranteed to ever
// tick within any bounded wait (an already hour-scale label can go a full simulated hour, sped up
// or not, without its rendered text changing - exactly what stalled a real CI runner). Watch a
// SPECIFIC card instead, selected by its own stable key - card-2, the one
// tests/test_console2_browser.py's fixture keeps as the OLDEST of its two cards (so it is the one
// still open once this check's own R2/R3 key-path steps below defer the other away) and near-zero
// aged (so it stays well clear of hour granularity for the life of one run). Matched by
// data-c2-card's own "team|id" convention regardless of what "team" resolves to, since only the id
// half is ours to fix.
const WATCHED_AGE_SELECTOR = '[data-c2-card$="|card-2"] .c2-age';

const sabotageScrollScript = sabotage === 'scroll'
  ? `window.__sabotageObserver = new MutationObserver(() => { window.__thread.scrollTop = 999999; });
     window.__sabotageObserver.observe(document.querySelector('${WATCHED_AGE_SELECTOR}'), { childList: true, characterData: true, subtree: true });`
  : '';

// The caller names a NEW folder (it must not exist); it is made here, private, for this one start.
const refusal = realBrowserRefusal(process.env);
if (refusal) { process.stderr.write(refusal + '\n'); process.exit(NO_PERMISSION_EXIT); }
makePrivateProfile(fs, profile);
const child = spawn(exe, browserLaunchArgs(profile, extraFlags), { stdio: ['ignore', 'ignore', 'pipe'] });

let childStderr = '';
child.stderr.on('data', (chunk) => { childStderr += chunk.toString(); });
let childExit = null;
child.on('exit', (code, signal) => { childExit = { code, signal }; });
const checkChildExited = () => childExit && { ...childExit, stderr: redactedOutput(childStderr) };

let seq = 0;
const pending = new Map();
const problems = [];
const openTargets = { atStart: [], afterLoad: [] };
let ws;
let browserEnded = false;
let killedBeforeReady = false;   // #229: then it has ended, though nothing asked it to

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) throw new Error('page exception: ' + JSON.stringify(r.exceptionDetails.exception || r.exceptionDetails.text));
  return r.result.value;
}

// F1/F2 need at least one real redraw to have happened (the fake server ages its cards on every
// read, so the page's own poll-and-redraw cycle is what changes the .c2-age label's text) before
// the after-redraw measurements below mean anything. A FIXED sleep before checking once is a race:
// a slower CI runner (macOS in particular) can miss that window entirely, which is a genuine,
// correctly-refused precondition failure, not flakiness to paper over with a longer constant.
// This polls for the actual observed change instead, bounded so a real stall still fails fast and
// with a clear reason - never silently drops through and lets a stale reading pass as if it moved.
// A headless target can drift document.hidden/visibilityState back to backgrounded after enough
// real time with no INPUT event reaching it (observed even with the anti-occlusion launch flags
// and an explicit one-time activation): the stream's OWN F1/F2 waits happen right after a long
// run of real pressKey() calls and so are never exposed to this for long, but a purely passive
// poll loop like this one - exactly what the board's redraw wait is - can sit idle long enough to
// trip it, silently starving F6's OWN correct "pause while hidden" of the visibility it needs.
// keepAliveTargetId (module-scoped, set once `page` is known) is re-activated every iteration -
// a single local DevTools HTTP GET, cheap even at up to ~120 calls over a full 30s timeout.
let keepAliveTargetId = null;
let session;

async function waitForTextChange(selector, previousText, { timeoutMs = 30000, intervalMs = 250 } = {}) {
  const start = Date.now();
  for (;;) {
    if (keepAliveTargetId !== null) await session.activate(keepAliveTargetId).catch(() => {});
    const current = await evaluate(
      `(() => { const a = document.querySelector('${selector}'); return a ? a.textContent : null; })()`,
    );
    if (current !== previousText) return { changed: true, elapsedMs: Date.now() - start, text: current };
    const elapsedMs = Date.now() - start;
    if (elapsedMs >= timeoutMs) {
      const hidden = await evaluate('document.hidden');
      throw new Error(
        `no redraw observed in ${(elapsedMs / 1000).toFixed(1)}s `
        + `(the watched label text stayed "${previousText}", selector "${selector}", docHidden=${hidden})`);
    }
    await sleep(intervalMs);
  }
}

function waitForAgeChange(previousText, opts) { return waitForTextChange(WATCHED_AGE_SELECTOR, previousText, opts); }

// macOS CI follow-up (N4 side-effect): a watched age already at hour/day granularity when a
// redraw wait is about to START cannot be relied on to change again within waitForTextChange's own
// 30s budget (fmtAge only advances "Nh" once a further 60 simulated minutes have passed, which at
// this fixture's 60x acceleration is another 60 REAL seconds). Wasted real time before this point -
// N4's ~30s of redundant activation retries being the exact case that tripped this on CI - could
// push the fixture's accelerated age past that boundary before either redraw check even started.
// Assert the starting granularity up front and fail clearly, rather than let the wait time out
// with a confusing "stayed the same" message that does not explain WHY it could never have moved.
function assertFineGrainedAge(text, pattern, label) {
  const m = pattern.exec(text);
  if (!m) throw new Error(`${label}: could not find its own age token in "${text}"`);
  if (m[1] === 'h' || m[1] === 'd') {
    throw new Error(`${label} is already at hour/day granularity ("${m[0]}" in "${text}") before the `
      + 'redraw wait started - it cannot be relied on to change again within the wait budget');
  }
}

// R1/R2: a synthetic `document.dispatchEvent(new KeyboardEvent(...))` only ever fires JS listeners -
// it never triggers the browser's OWN default actions (Tab moving focus, Enter activating a focused
// button or navigating a focused link). Those defaults are exactly what a focus trap and a
// native-Enter carve-out have to survive, so this drives the real input pipeline over CDP instead.
const KEYS = {
  Tab: { code: 'Tab', keyCode: 9, key: 'Tab' },
  Enter: { code: 'Enter', keyCode: 13, key: 'Enter' },
  Escape: { code: 'Escape', keyCode: 27, key: 'Escape' },
  '?': { code: 'Slash', keyCode: 191, key: '?', shift: true },
  j: { code: 'KeyJ', keyCode: 74, key: 'j' },
  ' ': { code: 'Space', keyCode: 32, key: ' ' },
};

async function pressKey(name, opts = {}) {
  const k = KEYS[name];
  const modifiers = (opts.shift || k.shift) ? 8 : 0;
  const base = {
    modifiers, windowsVirtualKeyCode: k.keyCode, nativeVirtualKeyCode: k.keyCode, code: k.code, key: k.key,
    text: k.key === 'Enter' ? '\r' : undefined, unmodifiedText: k.key === 'Enter' ? '\r' : undefined,
  };
  await send('Input.dispatchKeyEvent', { type: 'keyDown', ...base });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', ...base });
}

try {
  const getDiagnostics = () => {
    let activePort;
    try {
      activePort = 'first 80 bytes: ' + JSON.stringify(fs.readFileSync(join(profile, 'DevToolsActivePort')).subarray(0, 80).toString('utf8'));
    } catch (error) {
      activePort = error.code === 'ENOENT' ? 'file not written' : `could not read file: ${error.message}`;
    }
    return `DevToolsActivePort: ${activePort}; stderr: ${redactedOutput(childStderr)}`;
  };
  // File discovery, version and page readiness all draw from this one budget.
  const startDeadline = makeDeadline(STARTUP_BUDGET_MS);
  session = await withNoAnswerLimit(startDevToolsSession({
    readActivePort: makeReadActivePort(fs.promises, profile), fetchJson: makeFetchJson(fetch),
    fetchText: makeFetchText(fetch), checkExited: checkChildExited,
    deadline: startDeadline, sleep, getDiagnostics,
  }), STARTUP_BUDGET_MS + NO_ANSWER_LIMIT_MS, 'finding the DevTools endpoint').catch((e) => {
    const why = noStartReason(e, startDeadline.expired());
    if (why) { e.noAnswer = true; process.stderr.write(`console2 browser check: no start: ${why}\n`); }
    killedBeforeReady = childExit?.signal === 'SIGKILL';
    throw e;
  });
  const { page } = session;
  keepAliveTargetId = page.id;
  ws = new WebSocket(page.webSocketDebuggerUrl);
  await withNoAnswerLimit(new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; }),
    NO_ANSWER_LIMIT_MS, 'opening the DevTools socket');
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const p = pending.get(msg.id); pending.delete(msg.id);
      if (msg.error) p.reject(new Error(msg.error.message)); else p.resolve(msg.result);
    } else if (msg.method === 'Runtime.exceptionThrown') {
      problems.push('exception: ' + JSON.stringify(msg.params.exceptionDetails.text));
    } else if (msg.method === 'Log.entryAdded' && msg.params.entry.level === 'error') {
      problems.push('log: ' + msg.params.entry.text);
    }
  };
  await withNoAnswerLimit(send('Runtime.enable'), NO_ANSWER_LIMIT_MS, 'the first DevTools command');
  process.stderr.write('console2 browser check: the browser answered\n');
  await withNoAnswerLimit(send('Log.enable'), NO_ANSWER_LIMIT_MS, 'Log.enable');
  await withNoAnswerLimit(send('Page.enable'), NO_ANSWER_LIMIT_MS, 'Page.enable');
  // Only our own page may be open (no account, extension or web page of the browser's own). Looked at twice: right after
  // the start, and after our page has loaded. A list that cannot be read yet or is still empty is asked again for a
  // short, bounded time; a foreign page ends the run at once (exit 87). Three different texts, kinds only, never addresses.
  const ownOrigin = new URL(pageUrl).origin;
  const fetchList = makeFetchJson(fetch);
  const checkOnlyOurPage = async (when, chosenId) => {
    const deadline = makeDeadline(OPEN_PAGES_BUDGET_MS);
    let seen = { result: 'unreadable', foreign: [] };
    let list;
    for (;;) {
      try { list = await fetchList(session.base + '/json/list', deadline.remainingMs() || 1); } catch (e) { list = undefined; }
      seen = classifyOpenPages(list, ownOrigin);
      if (Array.isArray(list)) {
        openTargets[when] = list.filter((t) => t && typeof t.type === 'string')
          .map((t) => `${t.type} ${String(t.url || '').split(':', 1)[0]}`).sort();
      }
      if (seen.result === 'ok' || seen.result === 'foreign' || deadline.expired()) break;
      await sleep(250);
    }
    if (seen.result !== 'ok') throw Object.assign(new Error(openPagesProblem(when, seen)), { isolation: true });
    const blank = chosenId === undefined ? undefined : blankPageProblem(list, chosenId);
    if (blank) throw Object.assign(new Error(blank), { isolation: true });
  };
  await checkOnlyOurPage('atStart', page.id);
  // B8/F6: a headless target starts backgrounded (document.hidden/visibilityState report hidden)
  // unless explicitly brought to the front - activating it here makes the page-visibility checks
  // below exercise the SAME "visible" branch a real, focused browser tab would.
  //
  // N4 (PR #221 delta): /json/activate/<id> is a ONE-SHOT action, not a "wait for the DevTools
  // endpoint to come up" read - it replies text/plain ("Target activated"), never JSON. The
  // original code reused `json()` (built for polling /json/version|/json/list, which genuinely
  // are not up yet right after spawning the process) for this too; every read attempt failed the
  // JSON parse, was swallowed as "not up yet", and retried 200 times at 150ms - about 30 wasted
  // seconds on every browser scenario - while also hiding a genuine activation failure behind the
  // same swallowed catch. A single plain GET, and an explicit post-navigate visibility check that
  // FAILS CLEARLY rather than silently proceeding, replaces it.
  await session.activate(page.id);
  try { await send('Page.setWebLifecycleState', { state: 'active' }); } catch (e) { /* older targets lack this; session.activate above is the primary mechanism */ }
  await send('Page.navigate', { url: pageUrl });
  const stillHidden = await evaluate('document.hidden');
  if (stillHidden) {
    throw new Error('target activation did not make the page visible (document.hidden is still true)');
  }
  await sleep(3500);                                   // first poll, feeds, first draw
  if (sabotage === 'extra-page') {                    // negative control: one more page that is not ours
    // The browser is asked to open a page of a reserved name that never resolves; the check must then say "foreign page".
    await fetch(session.base + '/json/new?' + EXTRA_PAGE_URL, { method: 'PUT' });
    await waitForExtraPage((ms) => fetchList(session.base + '/json/list', ms), { deadline: makeDeadline(OPEN_PAGES_BUDGET_MS) });
  }
  await checkOnlyOurPage('afterLoad');

  if (sabotage === 'phone') {
    // #1121: on a phone the page opens on "Needs you", the conversation is hidden; tapping "Lead" must show it at the
    // newest message. The window is made 390 px wide (the page's own phone rules apply under 1024 px), the real "Lead"
    // button is tapped with real mouse events, and the thread is measured.
    await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 800, deviceScaleFactor: 1, mobile: true });
    // a phone opens the page at its own width: load it again, so the first draw happens while the conversation is hidden
    await send('Page.navigate', { url: pageUrl });
    // Before the tap: 390 pixels wide, on "Needs you", the conversation drawn with its 30 messages and hidden. If that is
    // not so in time, the case fails: it would otherwise pass without the mistake it is for.
    const readState = () => evaluate(`(() => { const t = document.querySelector('.c2-thread'); const a = document.getElementById('app');
      return { thread: !!t, width: innerWidth, tab: a && a.getAttribute('data-c2-tab'),
        messages: t ? t.querySelectorAll('.c2-msg').length : 0, hidden: !!t && t.getClientRects().length === 0 }; })()`);
    let before = await readState();
    const phoneDrawDeadline = makeDeadline(FIRST_DRAW_BUDGET_MS);   // the same time as the desktop case (#315)
    while (phoneStartProblem(before) && !phoneDrawDeadline.expired()) {
      await sleep(Math.min(250, phoneDrawDeadline.remainingMs()));
      const exited = checkChildExited();
      if (exited) throw new FatalExitError('the first draw at 390 pixels', exited);
      before = await readState();
    }
    const notReady = phoneStartProblem(before);
    if (notReady) throw new Error(`the 390-pixel case does not start from the mistake it is for: ${notReady}`);
    const at = await evaluate(`(() => { const b = [...document.querySelectorAll('#c2-tabs button')]
      .find((x) => x.textContent.indexOf('Lead') >= 0); if (!b) return null;
      const r = b.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; })()`);
    if (!at) throw new Error('no "Lead" tab button on the page');
    for (const type of ['mousePressed', 'mouseReleased']) {
      await send('Input.dispatchMouseEvent', { type, x: at.x, y: at.y, button: 'left', clickCount: 1 });
    }
    await sleep(600);
    const phone = await evaluate(`(() => { const t = document.querySelector('.c2-thread');
      const app = document.getElementById('app'); if (!t) return { thread: false };
      const box = t.getBoundingClientRect(); const msgs = [...t.querySelectorAll('.c2-msg')];
      const inView = (m) => { const r = m.getBoundingClientRect(); return r.bottom > box.top + 1 && r.top < box.bottom - 1; };
      return { thread: true, width: innerWidth, tab: app.getAttribute('data-c2-tab'), client: t.clientHeight,
        top: t.scrollTop, height: t.scrollHeight, messages: msgs.length,
        newestInView: msgs.length > 0 && inView(msgs[msgs.length - 1]), oldestInView: msgs.length > 0 && inView(msgs[0]) }; })()`);
    process.stdout.write(JSON.stringify({ phone, problems, openTargets }));
    throw Object.assign(new Error('phone measurement done'), { phoneDone: true });
  }

  const out = {};
  const measure = () => evaluate(`(() => { const t = document.querySelector('.c2-thread');
    return t ? { top: t.scrollTop, height: t.scrollHeight, client: t.clientHeight, connected: t.isConnected } : null; })()`);

  // #315: the fixed sleep above is a head start, NOT a guarantee. On a loaded runner (the same one that
  // runs out of network buffers) the page's first data can arrive later than that, and looking once for
  // the thread and the watched label then fails on a race, not on a real fault. Wait, bounded, until both
  // are drawn; if they never are, fail with the same clear reason as before.
  // Assert the watched age label exists (and so is the intended one - see WATCHED_AGE_SELECTOR
  // above) BEFORE relying on it anywhere below; a wrong or missing selector must fail clearly
  // here, not surface later as a confusing "no redraw observed" timeout.
  // Only ONE thing is retried here: a query that SUCCEEDS and says the label or thread is not drawn yet.
  // A query that fails - the page raised an exception, the browser answered with a protocol error, or
  // the browser did not answer in time - is a real fault and stops the check with its own cause; it is
  // never retried (a later good query would hide it) and never reported as "label not found".
  const firstDrawDeadline = makeDeadline(FIRST_DRAW_BUDGET_MS);
  let watchedLabelText = null;
  for (;;) {
    const exited = checkChildExited();
    if (exited) throw new FatalExitError('the first draw', exited);
    // Each query is bounded by what is left of the budget (at least 2 s), so an unresponsive browser
    // cannot make the "60 s" longer than it says.
    const queryBudgetMs = Math.max(2000, firstDrawDeadline.remainingMs());
    let timer;
    const unanswered = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(
        `the browser did not answer a query within ${queryBudgetMs / 1000}s while waiting for the first draw`)), queryBudgetMs);
    });
    try {
      watchedLabelText = await Promise.race([evaluate(
        `(() => { const a = document.querySelector('${WATCHED_AGE_SELECTOR}'); const t = document.querySelector('.c2-thread');
          return a && t ? a.textContent : null; })()`,
      ), unanswered]);
    } finally {
      clearTimeout(timer);
    }
    if (watchedLabelText !== null) break;
    if (firstDrawDeadline.expired()) {
      throw new Error(`watched age label not found: no element matches "${WATCHED_AGE_SELECTOR}" `
        + `(or the thread is missing) within ${FIRST_DRAW_BUDGET_MS / 1000}s after the page loaded`
        + `; page errors: ${problems.join(' | ') || 'none'}`);
    }
    await sleep(Math.max(0, Math.min(250, firstDrawDeadline.remainingMs())));
  }

  // F1: first draw is scrolled to the end
  out.initial = await measure();

  out.watchedLabelInitialText = watchedLabelText;

  // F2: the rail's avatar <img> is reconciled in place, not torn down, across an ordinary redraw
  // (scoped to #c2-rail: the lead block in the stream has its own, already-reconciled, avatar)
  await evaluate(`(() => { window.__avatar = document.querySelector('#c2-rail .c2-avatar-img'); return !!window.__avatar; })()`);

  // M4b/R2/R3: one key path, run FIRST while focus is still untouched (document.body, from page
  // load) - j selects the first card (the fixture's two escalation cards, oldest first: card-2 then
  // card-1), Enter focuses its first action (Later, since these fixture cards carry no options at all).
  const cardKey = (i) => evaluate(`document.querySelectorAll('.c2-card')[${i}].getAttribute('data-c2-card')`);
  await pressKey('j');
  out.firstCardSelectedAfterJ = await evaluate(
    `(() => { const c = document.querySelector('.c2-card'); return !!c && c.className.indexOf('is-selected') >= 0; })()`,
  );
  const cardAKey = await cardKey(0);
  await pressKey('Enter');
  out.focusAfterEnterOnSelected = await evaluate(`(() => { const a = document.activeElement;
    return { tag: a.tagName, cls: a.className, sameAsFirstCardLater: a === document.querySelector('.c2-card .c2-later') }; })()`);

  // R3: a second j must move focus WITH the selection, onto card B itself - never left behind on
  // card A's Later (which is exactly what let a later Enter act on the wrong, no-longer-highlighted
  // card).
  await pressKey('j');
  const cardBKey = await cardKey(1);
  out.focusAfterSecondJ = await evaluate(`(() => { const a = document.activeElement;
    return { tag: a.tagName, cardKey: a.getAttribute('data-c2-card') }; })()`);
  out.secondJMovedFocusToCardB = out.focusAfterSecondJ.tag === 'ARTICLE' && out.focusAfterSecondJ.cardKey === cardBKey;

  // R2/R3: Enter now opens B (the actually-highlighted card); a second native Enter, with focus
  // natively on B's Later, must defer B specifically - never A, and never be diverted back to
  // "open the selection" again.
  await pressKey('Enter');
  out.focusAfterEnterOnB = await evaluate(`(() => { const a = document.activeElement;
    return { tag: a.tagName, cls: a.className }; })()`);
  await pressKey('Enter');
  await sleep(200);
  out.cardsAfterSecondEnter = await evaluate(`document.querySelectorAll('.c2-card').length`);
  out.remainingCardIsA = (await cardKey(0)) === cardAKey;

  // R2: with a card selected, a native Enter on a focused, unrelated interactive control (a theme
  // button) must activate THAT control, never get diverted to the selection shortcut.
  await pressKey('j');   // select whatever card is left, so nav.selectedId is non-null again
  await evaluate(`(() => { const b = [...document.querySelectorAll('.c2-seg button')]
    .find((x) => x.textContent === 'Paper'); window.__paper = b; b.focus(); return document.activeElement === b; })()`);
  await pressKey('Enter');
  out.themeButtonKeptNativeEnter = await evaluate(
    `document.documentElement.getAttribute('data-theme') === 'paper' && document.activeElement === window.__paper`,
  );

  // R4: closing help restores focus to wherever it was invoked from - here, a focused Later button -
  // not a blanket default to the ? button.
  await evaluate(`(() => { const b = document.querySelector('.c2-later'); window.__r4later = b; b.focus();
    return document.activeElement === b; })()`);
  await pressKey('?');
  out.r4FocusInOverlay = await evaluate(`document.activeElement.className === 'c2-overlay-close'`);
  await pressKey('Escape');
  out.r4FocusRestoredToInvoker = await evaluate('document.activeElement === window.__r4later');
  out.r4InvokerStillConnected = await evaluate('window.__r4later.isConnected');

  // Return focus to a neutral point before the overlay/R1 checks below, exactly like an operator
  // clicking elsewhere on the page - the overlay's own focus management is what is under test next,
  // not whatever the Enter path above happened to leave focused.
  await evaluate(`(() => { document.activeElement.blur(); return true; })()`);

  // M4b: the ? button opens the keyboard overlay and moves focus into it; Escape closes it and
  // returns focus to the button that opened it. Native key events throughout (see KEYS/pressKey).
  // Element.click() does not reliably focus its target the way a real pointer click does, so this
  // focuses it explicitly first - exactly what R4's invoker-capture then needs to see.
  await evaluate(`(() => { const b = document.querySelector('.c2-keybtn'); b.focus(); b.click(); return true; })()`);
  out.overlayOpenAfterClick = await evaluate(`document.getElementById('c2-keymap').className.indexOf('is-open') >= 0`);
  out.focusInOverlayAfterClick = await evaluate(`document.activeElement.className === 'c2-overlay-close'`);

  // R1: Tab and Shift+Tab must never escape the modal overlay - with only one focusable control
  // inside it (Close), both must land right back on it, never on the "Classic view" link beneath.
  const pathBefore = await evaluate('location.pathname');
  await pressKey('Tab');
  out.focusAfterNativeTab = await evaluate(`document.activeElement.className === 'c2-overlay-close'`);
  await pressKey('Tab', { shift: true });
  out.focusAfterNativeShiftTab = await evaluate(`document.activeElement.className === 'c2-overlay-close'`);
  out.backgroundInertWhileOpen = await evaluate(
    `document.getElementById('c2-stream').hasAttribute('inert') && document.getElementById('c2-header').hasAttribute('inert')`,
  );

  // R1: a native Enter on the (correctly still-focused) Close button closes the dialog - it must
  // never reach a link outside it and navigate away.
  await pressKey('Enter');
  out.overlayClosedAfterNativeEnterOnClose = await evaluate(`document.getElementById('c2-keymap').className.indexOf('is-open') < 0`);
  out.pathUnchangedAfterNativeEnter = (await evaluate('location.pathname')) === pathBefore;
  out.backgroundInertRemovedAfterClose = await evaluate(`!document.getElementById('c2-stream').hasAttribute('inert')`);

  // Reopen and close with a native Escape too (both documented ways to close still work).
  await evaluate(`(() => { const b = document.querySelector('.c2-keybtn'); b.focus(); b.click(); return true; })()`);
  await pressKey('Escape');
  out.overlayClosedAfterNativeEscape = await evaluate(`document.getElementById('c2-keymap').className.indexOf('is-open') < 0`);
  out.focusBackOnKeysBtnAfterEscape = await evaluate(`document.activeElement === document.querySelector('.c2-keybtn')`);

  // F1: scroll up, let ordinary redraws happen (the fake server ages its cards on every read) -
  // wait until one is actually observed (see waitForAgeChange) rather than a fixed sleep. The
  // thread capture, the scrollTop=250 write and the age-baseline read are ONE atomic evaluation
  // (dev-4 finding F1): two separate CDP round-trips leave a window where a redraw lands BETWEEN
  // reading the baseline and writing scrollTop - that redraw's own age change already satisfies
  // waitForAgeChange instantly, so a LATER redraw (the one that actually follows our own setup,
  // and so is the one whose effect on scrolling this check exists to prove) is never waited for
  // or observed at all.
  const ageAtScroll = await evaluate(`(() => {
    window.__thread = document.querySelector('.c2-thread');
    window.__thread.scrollTop = 250;
    ${sabotageScrollScript}
    return document.querySelector('${WATCHED_AGE_SELECTOR}').textContent;
  })()`);
  assertFineGrainedAge(ageAtScroll, /\d+([smhd])$/, 'the watched stream card\'s age (F1 scroll baseline)');
  out.firstRedrawWaitMs = (await waitForAgeChange(ageAtScroll)).elapsedMs;
  out.afterRedraw = await measure();
  out.threadKept = await evaluate('window.__thread === document.querySelector(".c2-thread") && window.__thread.isConnected');
  out.redrawHappened = await evaluate(
    `(() => { const a = document.querySelector('${WATCHED_AGE_SELECTOR}'); return a ? a.textContent : null; })()`,
  );
  out.railImageKept = await evaluate('window.__avatar === document.querySelector("#c2-rail .c2-avatar-img") && window.__avatar.isConnected');

  // F2: focus a Later button, let redraws happen, focus must stay put on the same element - again
  // waiting until the redraw is actually observed, bounded, rather than a fixed sleep, and again
  // the setup (focus) and the age-baseline read are ONE atomic evaluation, for the identical
  // reason as F1 above (dev-4 finding F1 applies here too, not only to the scroll baseline).
  const ageBefore = await evaluate(`(() => {
    const b = document.querySelector('.c2-later');
    window.__later = b;
    b.focus();
    return document.querySelector('${WATCHED_AGE_SELECTOR}').textContent;
  })()`);
  assertFineGrainedAge(ageBefore, /\d+([smhd])$/, 'the watched stream card\'s age (F2 focus baseline)');
  const secondRedrawWait = await waitForAgeChange(ageBefore);
  out.secondRedrawWaitMs = secondRedrawWait.elapsedMs;
  out.ageMoved = secondRedrawWait.changed;
  out.focusAfter = await evaluate(`(() => { const a = document.activeElement;
    return { tag: a.tagName, key: a.getAttribute('data-c2-focus'), same: a === window.__later, inStream: document.getElementById('c2-stream').contains(a) }; })()`);

  // F2: deferring the focused card moves focus to a deliberate place inside the stream, never <body>
  await evaluate(`(() => { document.activeElement.click(); return true; })()`);
  await sleep(300);
  out.focusAfterLater = await evaluate(`(() => { const a = document.activeElement;
    return { tag: a.tagName, key: a.getAttribute('data-c2-focus'), inStream: document.getElementById('c2-stream').contains(a) }; })()`);

  // B8: board - keyed cards reconciled in place, retaining focus and scroll, with j/k/Escape.
  // The fixture (test_console2_browser.py) serves two /api/work-board items whose last_work_event_at
  // recedes every read (the same 60x-accelerated `grown` counter as /api/attention above), so the
  // watched card's own meta line changes text on every ordinary redraw - the same proof technique
  // as F1/F2 above, applied to the board instead of the stream.
  //
  // The board specifically needs real visibility (F6's own hidden-tab pause is exactly what would
  // otherwise stall it forever): a headless target has been observed drifting back to backgrounded
  // after enough prior CDP interaction (overlay/keyboard steps above), so re-assert activation
  // right here rather than trust the very first one (top of this script) to still hold this far in.
  await session.activate(page.id);
  if (await evaluate('document.hidden')) {
    throw new Error('the page went hidden again before the board section; target activation did not hold');
  }
  const BOARD_META_SELECTOR = '[data-c2-card="board|board-a"] .c2-board-card-meta';
  await evaluate("location.hash = '#board'");
  for (let i = 0; i < 100; i++) {
    const n = await evaluate("document.querySelectorAll('.c2-board-card').length");
    if (n >= 2) break;
    if (i === 99) {
      throw new Error('board cards never rendered; board.textContent='
        + await evaluate('document.getElementById("c2-board").textContent')
        + ' docHidden=' + await evaluate('document.hidden')
        + ' route=' + await evaluate('location.hash'));
    }
    await sleep(150);
  }
  out.boardShellSwapped = await evaluate(
    `(() => { const b = document.getElementById('c2-board'); const s = document.getElementById('c2-stream');
      return !b.hidden && s.hidden; })()`,
  );

  // j selects the first rendered card; real focus and the selected class land on it together.
  await pressKey('j');
  out.boardFirstSelectedWithFocus = await evaluate(`(() => { const c = document.querySelector('.c2-board-card');
    return !!c && c.className.indexOf('is-selected') >= 0 && document.activeElement === c
      && c.getAttribute('aria-pressed') === 'true'; })()`);

  // A second j must move focus WITH the selection onto the next card, never leave it behind.
  await pressKey('j');
  out.boardSecondJMovedFocus = await evaluate(`(() => { const cards = [...document.querySelectorAll('.c2-board-card')];
    const a = document.activeElement;
    return a.tagName === 'ARTICLE' && a.className.indexOf('is-selected') >= 0 && cards[1] === a; })()`);

  // Scroll the board container, let an ordinary redraw happen (the watched card's own age-derived
  // meta text changes every read), and check the container, the selected card and its focus all
  // survive - the atomic setup+baseline read avoids the same race F1/F2 guard against above.
  const metaAtScroll = await evaluate(`(() => {
    window.__boardEl = document.getElementById('c2-board');
    window.__boardCard = document.activeElement;
    window.__boardEl.scrollTop = 40;
    return document.querySelector('${BOARD_META_SELECTOR}').textContent;
  })()`);
  assertFineGrainedAge(metaAtScroll, /active \d+([smhd]) ago/, 'the watched board card\'s "active" age (scroll baseline)');
  await waitForTextChange(BOARD_META_SELECTOR, metaAtScroll);
  out.boardScrollKept = await evaluate('window.__boardEl.scrollTop') === 40;
  out.boardContainerKept = await evaluate('window.__boardEl === document.getElementById("c2-board") && window.__boardEl.isConnected');
  out.boardFocusKept = await evaluate('document.activeElement === window.__boardCard && window.__boardCard.isConnected');
  out.boardDetailShowsSelection = await evaluate(
    "document.getElementById('c2-board-detail').textContent.indexOf('Select a card') === -1",
  );

  // Escape clears the board selection (never navigates away or reaches the stream underneath).
  await pressKey('Escape');
  out.boardSelectionClearedByEscape = await evaluate(
    "document.querySelectorAll('.c2-board-card.is-selected').length === 0",
  );

  // F4: a card is `role="button" tabindex="0"` on a plain <article> - a real <button> gets
  // automatic Enter/Space activation from the browser itself; an ARIA role alone gets NONE, so
  // this must be wired up by the page's own key handler or native input on a focused, unselected
  // card silently does nothing (dev-4's own finding). Focus is set directly (simulating whatever
  // got it there - Tab order, not just j/k) to isolate activation from selection-and-focus-together.
  await evaluate("(() => { document.querySelector('.c2-board-card').focus(); return true; })()");
  await pressKey('Enter');
  out.boardEnterActivatesFocusedCard = await evaluate(
    "document.querySelector('.c2-board-card').className.indexOf('is-selected') >= 0",
  );
  await pressKey('Escape');
  await evaluate(
    "(() => { const c = [...document.querySelectorAll('.c2-board-card')][1]; c.focus(); return true; })()",
  );
  await pressKey(' ');
  out.boardSpaceActivatesFocusedCard = await evaluate(
    "[...document.querySelectorAll('.c2-board-card')][1].className.indexOf('is-selected') >= 0",
  );

  // N2 (PR #221 delta round 2): still on #board, a native Enter on the (real, server-rendered)
  // Conversation link must actually navigate there - the board's own Enter/Space handler must
  // never suppress a key it did not itself handle, whatever else is focused on this route.
  await evaluate(
    "(() => { const a = document.querySelector('[data-c2-route=\"conversation\"]'); a.focus();"
    + ' return document.activeElement === a; })()',
  );
  await pressKey('Enter');
  await sleep(200);
  out.n2ConversationLinkNavigatesOnEnter = await evaluate("location.hash === '#conversation'");
  // Back to #board for a clean end state, and confirm the help button's native Enter still works too.
  await evaluate("location.hash = '#board'");
  await sleep(200);
  await evaluate("(() => { document.querySelector('.c2-keybtn').focus(); return true; })()");
  await pressKey('Enter');
  out.n2HelpButtonStillOpensOnEnter = await evaluate(
    "document.getElementById('c2-keymap').className.indexOf('is-open') >= 0",
  );
  await pressKey('Escape');

  out.problems = problems;
  out.openTargets = openTargets;
  process.stdout.write(JSON.stringify(out));
} finally {
  try { ws && ws.close(); } catch (e) { /* closing */ }
  // Wait (bounded) until the browser really ended, so nothing still holds the profile folder when the caller reads and
  // deletes it, and only then say so (the last line of the output).
  const hasExited = () => childExit !== null;
  const askToQuit = async () => {
    if (!session) return false;
    const sock = new WebSocket(`ws://127.0.0.1:${session.info.port}${session.info.browserPath}`);
    return sendBrowserClose(sock, hasExited);
  };
  browserEnded = await stopBrowser(child, hasExited, { askToQuit }) || killedBeforeReady;
  if (browserEnded) process.stdout.write(`\n${ENDED_LINE}\n`);
  else process.stderr.write('the test browser is not confirmed ended (it did not end after being asked, or it had ended before)\n');
  process.exitCode = finishCode(browserEnded);   // an error, also for the phone case, when the end is not confirmed
}
process.exit(process.exitCode || 0);
}

if (import.meta.url === pathToFileURL(process.argv[1] || '').href) {
  main().catch((e) => {
    if (e && e.phoneDone) process.exit(process.exitCode || 0);   // the "phone" mode's normal end
    // an open-pages result is one plain line; anything else keeps its stack
    process.stderr.write(`${e && e.isolation ? e.message : (e && e.stack) || e}\n`);
    process.exit(e && e.noAnswer ? NO_ANSWER_EXIT : e && e.isolation ? ISOLATION_EXIT : 1);
  });
}
