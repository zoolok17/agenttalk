'use strict';
/*
 * agenttalk Team Console — vanilla-JS single-page app (v0.68.1, READ-ONLY).
 *
 * Zero dependencies. CSP-safe under `script-src 'self'`: every node is built
 * via document.createElement / createElementNS + textContent. No raw-HTML
 * assignment, no dynamic code, no full-page reload, no inline handlers — all
 * events wired with addEventListener. Message bodies and all bus-derived
 * strings (subjects, names, tasks, meta) are UNTRUSTED and always land in
 * textContent.
 *
 * Codes to the frozen wire contract in docs/DashboardDesign/BUILD-SPEC.md
 * (§3 /api/state additive fields, §4 /api/attention + /api/thread/<rid>).
 * Class names follow the .tc-* / .status-<key> / .kind-<key> convention the
 * spec suggests; the lead reconciles any drift with Owner B's console.css.
 */
(function () {
  // A prototype-less lookup table: copies own keys onto a null-prototype object
  // so a lookup by UNTRUSTED wire data (severity/kind/source) can never resolve
  // to an inherited Object member (constructor, __proto__, …) and yield a
  // garbage value. Function-declaration hoisted, so callable from var inits.
  function nullMap(src) {
    var m = Object.create(null);
    for (var k in src) {
      if (Object.prototype.hasOwnProperty.call(src, k)) m[k] = src[k];
    }
    return m;
  }

  // ------------------------------------------------------------ constants
  // The data poll. The server rebuilds its picture of the bus every few seconds, and on a large
  // store a rebuild can take ~15 s, so asking every 2 s mostly got "old data" answers (#359).
  // ATTENTION_STALE_MS / STATE_STALE_MS below follow it (4 missed polls = a real outage).
  var POLL_MS = 10000;
  // Last-good data kept on screen under a root error is shown calmly for this long; after that
  // the banner is a warning (the data stays on screen).
  var KEPT_WARN_MS = 60000;
  var CLOCK_MS = 1000;  // relative-age recompute + wall clock tick
  // How long a successful /api/attention payload stays "fresh" for the team-health
  // verdict (v0.76.0). fetchAttention polls every POLL_MS; a few missed polls
  // (outage) ages the data out -> the verdict shows "queue status unknown", never a
  // false green all-clear.
  var ATTENTION_STALE_MS = 4 * POLL_MS;
  var STATE_STALE_MS = 4 * POLL_MS;   // same freshness window for /api/state (agent health)

  var ACCENTS = ['blue', 'green', 'rust', 'violet', 'azure'];
  var THEMES = ['light', 'dark'];
  var DENSITIES = ['comfortable', 'compact'];
  var PREF_KEYS = { theme: 'tc.theme', accent: 'tc.accent', density: 'tc.density' };

  var VIEWS = ['overview', 'flow', 'attention', 'gates', 'risk-register', 'ownership',
    'lead-chat', 'learning', 'onboarding', 'sessions', 'agent'];
  var VIEW_LABELS = nullMap({
    overview: 'Overview', flow: 'Flow', attention: 'Attention',
    gates: 'Gates', 'risk-register': 'Risk register', ownership: 'Ownership',
    'lead-chat': 'Lead chat', learning: 'Learning', onboarding: 'Onboarding',
    sessions: 'Sessions', agent: 'Agent',
  });

  // Graph geometry (frozen: §7 / prototype). 640x480 canvas, nodes on a
  // circle radius 178 around center (320,240), node i at angle -90 + i*36 deg.
  var GRAPH_W = 640, GRAPH_H = 480, GRAPH_CX = 320, GRAPH_CY = 240, GRAPH_R = 178;
  var SVG_NS = 'http://www.w3.org/2000/svg';

  // Attention severity → left-bar CSS color token (feeds --sev-color). The chip
  // and source-tag colors are owned by the CSS .sev-<level> / .src-<source> rules.
  // Null-prototype maps (P3): the key is UNTRUSTED wire data, so a severity like
  // "constructor" must miss cleanly (fall back to the default) rather than hit an
  // inherited Object property and produce a garbage className.
  var SEV_COLOR = nullMap({ high: 'danger', med: 'warn', low: 'gray' });
  var SEV_LABEL = nullMap({ high: 'HIGH', med: 'MED', low: 'LOW' });
  // Plain-language hover text for a zero-context viewer (v0.76.0). Keyed by the
  // UNTRUSTED wire severity/source, so null-proto (a bad key misses -> no tooltip).
  var SEV_DESC = nullMap({
    high: 'Needs a human soon', med: 'Should be looked at', low: 'Informational',
  });
  var SRC_DESC = nullMap({
    escalation: 'An agent is asking you a question',
    gate: 'A release/quality step is blocked pending a decision',
    deadletter: 'A message failed repeatedly and was set aside — a human should look',
    stuck: 'An agent appears stuck and may need a human',
    supervisor: 'The automation itself needs attention',
  });
  var ROLE_ALIAS = nullMap({
    developer: 'dev', dev: 'dev',
    reviewer: 'rev', rev: 'rev',
    tester: 'test', test: 'test',
    documentation: 'docs', docs: 'docs',
    architect: 'arch', arch: 'arch',
    infrastructure: 'infra', infra: 'infra',
    lead: 'lead',
    scout: 'scout',
  });
  // Legacy fallback for old /api/state payloads. Current servers resolve
  // avatars backend-side and send agent.avatar.file / root.operator.avatar.file.
  var LEGACY_AVATAR_FALLBACK = nullMap({
    'claude:arch': 'claude-arch.png',
    'claude:dev': 'claude-dev.png',
    'claude:docs': 'claude-docs.png',
    'claude:lead': 'claude-lead.png',
    'claude:rev': 'claude-rev.png',
    'codex:dev': 'codex-dev.png',
    'codex:infra': 'codex-infra.png',
    'codex:rev': 'codex-rev.png',
    'codex:scout': 'codex-scout.png',
    'codex:test': 'codex-test.png',
  });
  var SHAPED_AVATAR_FAMILY = nullMap({
    'hexagon': true,
    'oval-muted': true,
    'oval-vivid': true,
    'rounded-square': true,
    'star': true,
    'triangle': true,
  });

  // ------------------------------------------------------------ client state
  function initialRootId() {
    if (typeof window === 'undefined' || !window.location ||
      typeof URLSearchParams === 'undefined') return '';
    try {
      return new URLSearchParams(window.location.search).get('root') || '';
    } catch (e) {
      return '';
    }
  }

  var state = {
    view: 'overview',
    selectedAgent: null,   // agent name
    sessionRid: null,      // thread request_id
    sessionQuestion: null, // the chosen asker's question id, when one number has several askers (#1145)
    filter: 'active',      // active run by default; all history remains opt-in
    selectedRootId: initialRootId(),
    now: null,             // server-derived wall time; never the browser clock
  };
  var serverClock = null;  // { epochMs, receivedAt } anchored by /api/state.generated_at
  var rootGeneration = 0;
  // Prefs (persisted). Loaded/validated below.
  var prefs = { theme: 'light', accent: 'blue', density: 'comfortable' };

  // Latest fetched payloads.
  var lastState = null;               // /api/state
  var attentionData = null;           // /api/attention (per open)
  var leadChatData = null;            // /api/lead-chat (operator<->lead bodies)
  var learningData = null;            // /api/learning (lessons + exposure telemetry)
  var onboardingData = null;          // /api/onboarding (project analysis runs)
  var gatesData = null;               // /api/gates (gate & evidence wall)
  var riskRegisterData = null;        // /api/risk-register (attention queue relabel)
  var ownershipData = null;           // /api/ownership (domain ownership registry)
  var leadChatPayloadHash = null;      // unchanged-payload guard for lead-chat
  var intentsData = null;             // /api/intents (body-free queue state)
  var attentionPending = null;
  var leadChatPending = null;
  var learningPending = null;
  var onboardingPending = null;
  var gatesPending = null;
  var riskRegisterPending = null;
  var ownershipPending = null;
  var intentsPending = null;
  var sessionPending = null;
  var statePending = false;           // /api/state in-flight guard (P2-4)
  var stateSeq = 0;                   // request sequence id (issued)
  var stateCommitted = 0;             // newest committed sequence id (stale-drop)
  var threadCache = {};               // rootKey(label,rid) -> /api/thread payload (200 only)
  var threadNotFound = {};            // rootKey -> true (transient; cleared/re-validated each poll)
  var threadPending = {};             // rootKey -> bool (fetch in flight)
  var threadAgain = {};               // pendingKey -> true: a forced refresh asked while one was in flight
  var threadSeq = 0;                  // request numbers: an answer older than the one shown is dropped
  var threadShownSeq = {};            // rootKey -> number of the request whose answer is on screen
  var intentsShownSig = '';           // what the "Queued writes" card currently shows
  var freshFeedIds = {};              // msg id -> true (animate-in one cycle)
  var seenFeedIds = {};               // msg id -> true (to detect fresh)
  var actionSession = { enabled: false, token: null, pending: false, error: '' };
  var queuedAnswers = {};             // question id -> queued intent id
  var composerState = {
    mode: 'send',
    target: '',
    audienceKind: 'all',
    audienceValue: '',
    kind: 'message',
    subject: '',
    body: '',
  };
  var answerComposerState = {};       // question id -> body text
  var answerDraftRequests = {};       // question id -> request id
  var answerPrompts = {};             // question id -> displayed text
  var answerErrors = {};              // question id -> refusal text
  var leadChatComposerState = { body: '' };
  var secondaryOpen = {};             // disclosure choices survive data re-renders
  var archivedState = {
    root: '',
    open: false,
    loading: false,
    stale: false,
    error: '',
    count: null,
    nextCursor: null,
    items: [],
  };

  // ------------------------------------------------------------ tiny helpers
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  // Attach a plain-language hover tooltip (C0 legibility, v0.76.0). No-op for an
  // empty title so callers can pass a maybe-undefined desc unconditionally. The
  // precise agenttalk term always stays visible; the tooltip only ADDS meaning.
  function titled(n, title) {
    if (n && title) n.setAttribute('title', String(title));
    return n;
  }
  // Shared narrow-viewport tracker for responsiveSecondary. A per-call
  // MediaQueryList 'change' listener used to leak (review rq-2968d93df2bc,
  // round 1): every rendered panel registered its own listener that was
  // never unregistered, so a long session accumulated one per panel. A pure
  // "read a shared flag at creation time" fix (round 2) closed the leak but
  // broke the ORIGINAL live-node contract: an already-displayed panel only
  // picked up a viewport crossing on the NEXT successful /api/state poll,
  // and fetchState keeps last-good state on a failed poll - during an
  // outage a crossing could go unreflected indefinitely.
  //
  // Fix: ONE shared listener (still just one, still no leak) that, on a
  // real change, ALSO walks the LIVE DOM for every currently-mounted
  // .tc-secondary-panel and updates its open state directly - no per-panel
  // registry to grow/leak (querySelectorAll always reflects only what is
  // CURRENTLY attached), no dependency on the next render/poll.
  var _narrowPanelMq = (typeof window !== 'undefined' && window.matchMedia)
    ? window.matchMedia('(max-width: 560px)') : null;
  var isNarrowViewport = !!(_narrowPanelMq && _narrowPanelMq.matches);
  function _applyNarrowToLiveSecondaryPanels(narrow) {
    if (typeof document === 'undefined' || typeof document.querySelectorAll !== 'function') return;
    var panels = document.querySelectorAll('.tc-secondary-panel');
    for (var i = 0; i < panels.length; i++) {
      var panel = panels[i];
      var label = panel.getAttribute && panel.getAttribute('data-secondary-label');
      panel.open = !narrow || secondaryOpen[label] === true;
    }
  }
  if (_narrowPanelMq) {
    var _onNarrowPanelMqChange = function (e) {
      isNarrowViewport = !!e.matches;
      _applyNarrowToLiveSecondaryPanels(isNarrowViewport);
    };
    if (typeof _narrowPanelMq.addEventListener === 'function') {
      _narrowPanelMq.addEventListener('change', _onNarrowPanelMqChange);
    } else if (typeof _narrowPanelMq.addListener === 'function') {
      _narrowPanelMq.addListener(_onNarrowPanelMqChange); // legacy Safari
    }
  }
  function responsiveSecondary(label, content) {
    var details = el('details', 'tc-secondary-panel');
    details.setAttribute('data-secondary-label', label);
    details.open = !isNarrowViewport || secondaryOpen[label] === true;
    details.appendChild(el('summary', 'tc-secondary-summary', label));
    details.appendChild(content);
    on(details, 'toggle', function () {
      if (isNarrowViewport) secondaryOpen[label] = !!details.open;
    });
    return details;
  }
  function svgEl(tag, attrs) {
    var n = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (var k in attrs) {
        if (Object.prototype.hasOwnProperty.call(attrs, k)) {
          n.setAttribute(k, String(attrs[k]));
        }
      }
    }
    return n;
  }
  function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); }
  function isArray(x) { return Object.prototype.toString.call(x) === '[object Array]'; }
  function on(node, ev, fn) { node.addEventListener(ev, fn); return node; }
  function monotonicNow() {
    // performance.now is elapsed-time only: client wall-clock skew cannot enter
    // server ages, freshness, or the displayed clock - PREFER it. But a frozen
    // constant (the old `: 0` fallback) is fail-OPEN: every later
    // (monotonicNow() - receivedAt) delta would then be permanently 0, so
    // attentionFresh/stateFresh could never age out even after polling stops
    // (#207 residual, low confidence but fail-open is the worse direction).
    // Date.now is not perfectly monotonic, but only feeds this fallback when
    // performance.now itself is unavailable everywhere in this session, so
    // every delta still compares two Date.now-based samples consistently.
    return (typeof performance !== 'undefined' && performance &&
      typeof performance.now === 'function') ? performance.now() : Date.now();
  }
  function serverNowAt(receivedAt) {
    if (!serverClock) return null;
    return serverClock.epochMs + Math.max(0, receivedAt - serverClock.receivedAt);
  }
  function serverNow() { return serverNowAt(monotonicNow()); }
  function defineTiming(value, key, timing) {
    try {
      Object.defineProperty(value, key, { value: timing, configurable: true });
    } catch (e) { value[key] = timing; }
  }
  function stampPayloadTiming(value, receivedAt, serverAt) {
    if (!value || typeof value !== 'object') return;
    defineTiming(value, '_receivedAt', receivedAt);
    if (typeof serverAt === 'number' && isFinite(serverAt)) {
      defineTiming(value, '_serverAt', serverAt);
    }
    var keys = Object.keys(value);
    for (var i = 0; i < keys.length; i++) {
      stampPayloadTiming(value[keys[i]], receivedAt, serverAt);
    }
  }
  function stampStatePayload(data) {
    var receivedAt = monotonicNow();
    var generatedAt = data ? Date.parse(data.generated_at) : NaN;
    if (isFinite(generatedAt)) {
      serverClock = { epochMs: generatedAt, receivedAt: receivedAt };
      state.now = generatedAt;
    } else {
      serverClock = null;
      state.now = null;
    }
    stampPayloadTiming(data, receivedAt, isFinite(generatedAt) ? generatedAt : null);
    return data;
  }
  function stampAuxPayload(data) {
    var receivedAt = monotonicNow();
    var generatedAt = data ? Date.parse(data.generated_at) : NaN;
    var serverAt = isFinite(generatedAt) ? generatedAt : serverNowAt(receivedAt);
    stampPayloadTiming(data, receivedAt, serverAt);
    return data;
  }
  var LEAD_CHAT_VOLATILE_KEYS = nullMap({
    age_seconds: true,
    heartbeat_age_seconds: true,
  });
  function stableHash(value) {
    var s = String(value || '');
    var h = 2166136261;
    for (var i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return h >>> 0;
  }
  function leadChatPayloadIdentity(value) {
    if (isArray(value)) {
      var arr = [];
      for (var i = 0; i < value.length; i++) arr.push(leadChatPayloadIdentity(value[i]));
      return arr;
    }
    if (value && typeof value === 'object') {
      var out = {};
      var keys = Object.keys(value).sort();
      for (var j = 0; j < keys.length; j++) {
        var key = keys[j];
        if (LEAD_CHAT_VOLATILE_KEYS[key]) continue;
        out[key] = leadChatPayloadIdentity(value[key]);
      }
      return out;
    }
    return value;
  }
  function leadChatPayloadFingerprint(data) {
    return stableHash(JSON.stringify(leadChatPayloadIdentity(data)));
  }
  function option(value, text) {
    var o = el('option', null, text);
    o.value = value;
    return o;
  }
  function formField(label, control) {
    var wrap = el('label', 'tc-action-field');
    wrap.appendChild(el('span', 'tc-action-label', label));
    wrap.appendChild(control);
    return wrap;
  }
  function selectPersistedValue(control, value) {
    var found = false;
    for (var i = 0; i < control.options.length; i++) {
      if (control.options[i].value === value) {
        found = true;
        break;
      }
    }
    if (found) {
      control.value = value;
    } else if (control.options.length) {
      control.selectedIndex = 0;
    } else {
      control.value = '';
    }
    return control.value;
  }
  function isEditableControl(node) {
    if (!node || node === document.body) return false;
    var tag = String(node.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || node.isContentEditable;
  }
  function closestActionComposer(node) {
    if (!node) return null;
    if (node.closest) return node.closest(
      '.tc-action-card, .tc-action-form, .tc-attn-answer, .tc-attn-answer-form, '
      + '.tc-lead-composer, .tc-lead-decision-form'
    );
    while (node) {
      if (node.classList && (
        node.classList.contains('tc-action-card')
        || node.classList.contains('tc-action-form')
        || node.classList.contains('tc-attn-answer')
        || node.classList.contains('tc-attn-answer-form')
        || node.classList.contains('tc-lead-composer')
        || node.classList.contains('tc-lead-decision-form')
      )) return node;
      node = node.parentNode;
    }
    return null;
  }
  function isEditingAction() {
    if (!actionSession.enabled) return false;
    var active = document.activeElement;
    return isEditableControl(active) && !!closestActionComposer(active);
  }
  var drawSkipped = false, drawnAsOf = null;
  function renderActiveViewFromPoll() {
    if (!isEditingAction()) renderActiveView();
  }

  // Relative-age formatter (matches the prototype _fmt: s / m / h with a
  // second component under an hour). Recomputed each clock tick from ts so
  // counters feel live between polls.
  function fmtAge(sec) {
    if (sec === undefined || sec === null || isNaN(sec)) return '';
    sec = Math.max(0, Math.floor(sec));
    if (sec < 60) return sec + 's';
    if (sec < 3600) {
      var m = Math.floor(sec / 60), s = sec % 60;
      return (m < 10 && s) ? (m + 'm ' + s + 's') : (m + 'm');
    }
    var h = Math.floor(sec / 3600), mm = Math.floor((sec % 3600) / 60);
    return mm ? (h + 'h ' + mm + 'm') : (h + 'h');
  }
  // Age of a wire item. Prefer the server-computed age and advance it only by
  // monotonic elapsed time since THAT payload was received. If the wire carries
  // only `ts`, compare it with the /api/state `generated_at` clock anchor. The
  // browser wall clock is deliberately absent from both paths (#207).
  function liveAge(item) {
    var elapsed = item && typeof item._receivedAt === 'number'
      ? Math.max(0, monotonicNow() - item._receivedAt) / 1000 : 0;
    if (item && typeof item.age_seconds === 'number') {
      return item.age_seconds + elapsed;
    }
    if (item && item.ts) {
      var t = Date.parse(item.ts);
      var now = item && typeof item._serverAt === 'number'
        ? item._serverAt + elapsed * 1000 : serverNow();
      if (!isNaN(t) && typeof now === 'number') return (now - t) / 1000;
    }
    return null;
  }

  // A relative-age span that the 1 Hz clock ticker updates IN PLACE (B2a) —
  // NOT via a DOM rebuild, which would destroy inner-scroll and text selection
  // in the transcript/feed every second. The node is tagged with the raw inputs
  // (`data-age-ts` / `data-age-sec` plus its server/monotonic receipt anchors)
  // and formatting opts so `updateAges` can recompute without re-rendering.
  //   opts.suffix   — appended after the formatted age (e.g. ' ago')
  //   opts.prefix   — prepended before it (e.g. 'since ')
  //   opts.nullText — shown when age is null / noHb (e.g. 'no hb', 'missing')
  //   opts.noHb     — force the nullText branch (unknown health, no heartbeat)
  function ageEl(cls, item, opts) {
    var n = el('span', cls);
    opts = opts || {};
    n.setAttribute('data-tc-age', '1');
    if (item && item.ts) n.setAttribute('data-age-ts', String(item.ts));
    if (item && typeof item.age_seconds === 'number') {
      n.setAttribute('data-age-sec', String(item.age_seconds));
    }
    if (item && typeof item._receivedAt === 'number') {
      n.setAttribute('data-age-received', String(item._receivedAt));
    }
    if (item && typeof item._serverAt === 'number') {
      n.setAttribute('data-age-server', String(item._serverAt));
    }
    if (opts.suffix) n.setAttribute('data-age-suffix', opts.suffix);
    if (opts.prefix) n.setAttribute('data-age-prefix', opts.prefix);
    if (opts.nullText) n.setAttribute('data-age-null', opts.nullText);
    if (opts.noHb) n.setAttribute('data-age-nohb', '1');
    if (opts.heartbeat) n.setAttribute('data-age-heartbeat', '1');
    n.textContent = ageText(n);
    // Absolute wall-clock time on hover (v0.76.0): relative ages ("5m", "2h ago")
    // need interpretation; the tooltip lets a viewer judge "has this been stuck
    // long enough to worry?" without mental math. Static (the event time doesn't
    // change); skipped for a no-heartbeat/unknown node.
    titled(n, absTimeTitle(item, opts));
    return n;
  }
  // The absolute UTC time an age refers to, for the hover tooltip. A direct wire
  // `ts` is authoritative; an age-only item is derived from the server-time
  // anchor captured with that payload. Never derive it from browser wall time.
  function absTimeTitle(item, opts) {
    opts = opts || {};
    var meaning = opts.title || '';   // optional plain-language prefix (e.g. heartbeat)
    if (opts.noHb) return meaning;    // no time to show, but still explain the field
    var ms = null;
    if (item && item.ts) {
      var t = Date.parse(item.ts);
      if (!isNaN(t)) ms = t;
    }
    if (ms === null && item && typeof item.age_seconds === 'number' &&
      typeof item._serverAt === 'number') {
      ms = item._serverAt - item.age_seconds * 1000;
    }
    if (ms === null) return meaning;
    var abs;
    try { abs = new Date(ms).toISOString(); } catch (e) { abs = ''; }
    if (!abs) return meaning;
    return meaning ? (meaning + ' · ' + abs) : abs;
  }
  // Format the current text for a tagged age node from its data-* inputs + the
  // trusted payload timing. Shared by `ageEl` (initial render) and
  // `updateAges` (tick).
  function ageText(n) {
    var pfx = n.getAttribute('data-age-prefix') || '';
    var sfx = n.getAttribute('data-age-suffix') || '';
    var nullText = n.getAttribute('data-age-null');
    if (n.getAttribute('data-age-nohb') === '1') return nullText || '';
    if (n.getAttribute('data-age-heartbeat') === '1' && pollingStatus().label === 'Stale') return asOfTime(pageAsOf(), false) ? 'as of ' + asOfTime(pageAsOf(), false) : nullText || '';
    var item = {};
    var ts = n.getAttribute('data-age-ts');
    if (ts) item.ts = ts;
    var sec = n.getAttribute('data-age-sec');
    if (sec !== null && sec !== '') item.age_seconds = Number(sec);
    var received = n.getAttribute('data-age-received');
    if (received !== null && received !== '') item._receivedAt = Number(received);
    var server = n.getAttribute('data-age-server');
    if (server !== null && server !== '') item._serverAt = Number(server);
    var age = liveAge(item);
    if (age === null) return nullText || '';
    return pfx + fmtAge(age) + sfx;
  }
  // The 1 Hz in-place age refresh (B2a): recompute every tagged node from the
  // updated `state.now`. No renderActiveView, so inner scroll + selection live.
  function updateAges() {
    var nodes = document.querySelectorAll('[data-tc-age]');
    for (var i = 0; i < nodes.length; i++) nodes[i].textContent = ageText(nodes[i]);
  }

  // Snapshot/restore inner-scroller offsets across a data re-render (B2b):
  // #main.scrollTop alone is not enough — the transcript scrolls inside a nested
  // .tc-transcript-body (max-height; overflow:auto) and the rail inside .tc-feed,
  // so those would jump to top every poll. Capture before clear(), restore after.
  var INNER_SCROLLERS = ['.tc-transcript-body', '.tc-feed'];
  function snapshotScroll(root) {
    var out = {};
    for (var i = 0; i < INNER_SCROLLERS.length; i++) {
      var sel = INNER_SCROLLERS[i];
      var n = root.querySelector(sel);
      if (n) out[sel] = n.scrollTop;
    }
    return out;
  }
  function restoreScroll(root, snap) {
    for (var sel in snap) {
      if (!Object.prototype.hasOwnProperty.call(snap, sel)) continue;
      var n = root.querySelector(sel);
      if (n) n.scrollTop = snap[sel];
    }
  }

  // ------------------------------------------------------------ vocab tables
  // health.state -> { label, key (raw state), cls (status-<state>), color
  // (semantic color token: ok/info/warn/attn/danger/violet/teal/gray), grp }.
  // The CSS owns semantic→color; the CLASS carries the RAW state (status-<state>),
  // and `color` feeds the card left-bar CSS custom properties (--status-color etc).
  // States without a dedicated CSS rule (errored_*) map to the nearest defined key.
  var UNWRAPPED_LIVE_STALE_AFTER_SECONDS = 120;
  function stateInfo(st) {
    switch (st) {
      case 'working_turn': return { label: 'Working', key: 'working_turn', color: 'ok', grp: 'work', pulse: true, desc: 'Actively taking a turn right now' };
      case 'working_silent': return { label: 'Working · quiet', key: 'working_silent', color: 'info', grp: 'work', desc: 'Running, but not sending messages right now (normal while it thinks)' };
      case 'idle_waiting': return { label: 'Idle · waiting', key: 'idle_waiting', color: 'warn', grp: 'idle', desc: 'Healthy — waiting for its next message (this is normal, not a problem)' };
      case 'stuck_suspected': return { label: 'Stuck?', key: 'stuck_suspected', color: 'attn', grp: 'attn', desc: 'No progress for a while — may need a human' };
      case 'rate_limited_or_outage': return { label: 'Rate-limited', key: 'rate_limited_or_outage', color: 'danger', grp: 'attn', desc: 'Paused because it hit an AI usage limit or an outage' };
      case 'degraded_output': return { label: 'Degraded', key: 'degraded_output', color: 'danger', grp: 'attn', desc: 'Producing low-quality output — may need a human' };
      case 'crashed_or_exited': return { label: 'Exited', key: 'crashed_or_exited', color: 'gray', grp: 'attn', desc: 'The process has stopped' };
      case 'errored_recoverable': return { label: 'Errored', key: 'errored_recoverable', color: 'attn', grp: 'attn', desc: 'Hit an error it may recover from' };
      case 'errored_poison': return { label: 'Errored', key: 'errored_recoverable', color: 'attn', grp: 'attn', desc: 'This message is failing in a way that retrying won’t fix — it will be set aside for a human' };
      case 'errored_fatal':
      case 'errored_ambiguous': return { label: 'Errored', key: 'errored_fatal', color: 'danger', grp: 'attn', desc: 'Hit an error and needs a human' };
      default: return { label: 'Unknown', key: 'unknown', color: 'gray', grp: 'unknown', noHb: true, desc: 'Not reporting in — may be offline' };
    }
  }
  function freshHeartbeat(agent) {
    var age = Number(agent && agent.last_seen_age_seconds);
    if (!Number.isFinite(age) || age < 0) return false;
    // PR #129 connector round-2 finding (P2, console.js:905): last_seen_age_seconds
    // is a SNAPSHOT from the agent's last successful /api/state poll - if
    // state polling then fails, this stayed frozen at that value forever,
    // so an agent could sit in the default "Active" run long after crossing
    // the freshness boundary. Advance it by the elapsed monotonic time
    // since that snapshot was received, same pattern as liveAge().
    var elapsed = agent && typeof agent._receivedAt === 'number'
      ? Math.max(0, monotonicNow() - agent._receivedAt) / 1000 : 0;
    return (age + elapsed) <= UNWRAPPED_LIVE_STALE_AFTER_SECONDS;
  }
  // #105: agent.health above is the WRAPPER'S OWN self-report - it cannot
  // notice its own CLI child dying, so it can (and does) keep reporting a
  // healthy-looking state after the child is gone. agent.cli_child_verdict
  // is the supervisor's independently-verified strict verdict (present only
  // for auto_restart-managed agents), one of 20+ states the planner emits.
  //
  // round-2 review finding: hand-listing 3 "bad" verdict states here missed
  // six more that ALSO mean the child/wrapper is gone (the CLI_CHILD_*
  // family plus WRAPPER_MISSING), which fell through to the self-report and
  // rendered healthy - the exact bug this fix exists to close. Fixed with
  // an ALLOWLIST of the only two states that confirm the child healthy,
  // mirroring supervisor.CLI_CHILD_HEALTHY_STATES exactly: every other
  // verdict, known or not-yet-invented, defaults to NOT confirmed healthy -
  // never a fall-through to the self-report. Kept as two severities purely
  // for operator legibility (gone vs. merely-not-confirmed); the safety
  // property (never healthy-colored) does not depend on that split.
  var CLI_CHILD_HEALTHY_STATES = { HEALTHY_IDLE: 1, HEALTHY_WORKING: 1 };
  // Mirrors supervisor.cli_child_verdict_is_gone() - the SAME generalized
  // predicate _plan_one's own _result() closure uses internally, matched by
  // family (the CLI_CHILD_ prefix) rather than a hand-copied enumeration.
  var CLI_CHILD_GONE_NAMED_STATES = { TURN_FAILED: 1, WRAPPER_MISSING: 1, STUCK_OR_DEAD: 1 };
  function cliChildVerdictIsGone(state) {
    return state.indexOf('CLI_CHILD_') === 0 || !!CLI_CHILD_GONE_NAMED_STATES[state];
  }
  // Mirrors supervisor.cli_child_verdict_is_launching() - DISPLAY-ONLY,
  // never consulted for anything but this chip's SEVERITY (never its
  // label - see below). CLI_CHILD_STARTING is the same lifecycle moment as
  // LAUNCHING (a normal, expected transient during agent boot), so it must
  // not display more alarmingly than LAUNCHING just because it happens to
  // fall inside cliChildVerdictIsGone()'s family match.
  function cliChildVerdictIsLaunching(state) {
    return state === 'CLI_CHILD_STARTING';
  }
  // A seat parked on a provider usage limit (agent.usage_limit_park, set by the server only when
  // no current working/stuck evidence contradicts it): alive and waiting, and it needs a person
  // when no reset time is known or its wrapper stopped answering. Never "down", never
  // "Rate-limited" red, and never "config blocked".
  function parkTime(epochSeconds) {
    if (typeof epochSeconds !== 'number' || !isFinite(epochSeconds) || epochSeconds <= 0) return '';
    // A finite, positive number is not necessarily a date Date can show (#311 connector
    // 4174800514): one far enough in the future overflows Date's own range and toISOString
    // throws RangeError - guarded the same way every other toISOString call in this file is.
    try { return new Date(epochSeconds * 1000).toISOString().slice(0, 16).replace('T', ' ') + ' UTC'; }
    catch (e) { return ''; }
  }
  function parkedStateInfo(park) {
    var key = 'usage_limit_parked';
    if (park.kind === 'overloaded' || park.kind === 'throttled' || park.kind === 'sign_in' || park.kind === 'outage') {
      // A wait for the provider (overloaded, connection or server error, or an error that looks like a usage limit but
      // could not be confirmed): its own words, the same attention tone and style key, and only the park's own next try.
      var busy = park.kind === 'overloaded';
      var what = park.kind === 'sign_in' ? 'a new sign-in (sign in again)' : busy ? 'an overloaded AI provider' : park.kind === 'outage' ? 'an AI provider that could not be reached or answered with a server error' : 'a possible usage limit that could not be confirmed';
      if (park.state === 'stale') {
        return { label: 'Waiting · not responding', key: key, color: 'attn', grp: 'attn',
          desc: 'Waiting on ' + what + ', but its wrapper has not refreshed that status lately — it may need a restart' };
      }
      var next = parkTime(park.next_try_epoch);
      // Only the park's own saved next try: the delay after it changes (15, 30, then 60 minutes), so no
      // schedule is attached to it.
      return { label: park.kind === 'sign_in' ? 'Waiting · sign in again' : busy ? 'Waiting · provider busy' : park.kind === 'outage' ? 'Waiting · connection or server error' : 'Waiting · possible limit', key: key, color: 'attn', grp: 'attn',
        desc: 'Waiting on ' + what + '; it tries again ' + (next ? 'at ' + next : 'shortly') };
    }
    if (park.state === 'stale') {
      return { label: 'Parked · not responding', key: key, color: 'attn', grp: 'attn',
        desc: 'Waiting on an AI usage limit, but its wrapper has not refreshed that status lately — it may need a restart' };
    }
    var when = park.wake_epoch ? parkTime(park.reset_epoch) : '';
    return { label: 'Parked · usage limit', key: key, color: 'attn', grp: 'attn',
      desc: when ? 'Waiting on an AI usage limit; it tries again shortly after ' + when
        : 'Waiting on an AI usage limit; it tries again each time it is started' };
  }
  function agentStateInfo(agent) {
    var verdictState = agent && agent.cli_child_verdict && typeof agent.cli_child_verdict === 'object'
      ? agent.cli_child_verdict.state : null;
    if (typeof verdictState === 'string' && !CLI_CHILD_HEALTHY_STATES[verdictState]) {
      var gone = cliChildVerdictIsGone(verdictState);
      // round-3 review MAJOR: the gone tier is matched by FAMILY (the
      // CLI_CHILD_ prefix _plan_one's own bookkeeping depends on, never
      // carved up here), so it necessarily includes states that are not
      // literally dead - CLI_CHILD_STARTING (every normal launch),
      // CLI_CHILD_STALL_SUSPECT, CLI_CHILD_NO_PROGRESS. A chip reading
      // "Dead" for those overclaims doom the CLI's plain state-name output
      // never did. Label fix ONLY - color/severity is unchanged (still the
      // strongest, most visible signal that this is NOT confirmed healthy).
      //
      // round-4 review: doctor.py downgrades CLI_CHILD_STARTING to "warn"
      // (same as LAUNCHING) via the SAME launching helper - this surface
      // must match that severity, so `severe` (not `gone`) drives color/key.
      // The LABEL still comes from `gone` alone and stays 'Not confirmed
      // alive' for CLI_CHILD_STARTING - only the severity/color moves.
      //
      // round-5 review: the tooltip was left branching on `gone`, so a
      // CLI_CHILD_STARTING chip had a mild colour + honest label but a
      // hover flatly asserting "the child or its wrapper is gone" during
      // every normal launch - the exact overclaim the label fix removed,
      // one layer down. `desc` now branches on `severe` too, so colour/
      // key/tooltip all agree; the genuinely-gone family keeps the gone
      // wording.
      var severe = gone && !cliChildVerdictIsLaunching(verdictState);
      return {
        label: gone ? 'Not confirmed alive' : 'Not confirmed healthy',
        key: 'cli_child_' + (severe ? 'gone' : 'unconfirmed'),
        color: severe ? 'danger' : 'attn',
        grp: 'attn',
        desc: 'The supervisor’s verdict for this agent’s CLI child is "' + verdictState +
          '" — ' + (severe ? 'the child or its wrapper is gone.' : 'not confirmed healthy.') +
          ' The wrapper’s own self-report below is not proof of life.',
        rawHealthState: ((agent && agent.health) || {}).state
      };
    }
    // The server decided once whether a park is what to show (usage_park.park_view: an adverse
    // supervisor verdict, then current working or stuck health, then the park). The adverse-verdict
    // rule is already applied by the block above; the guard below only REFUSES a payload that
    // contradicts the second rule (current working or stuck health), it never adds a park.
    var park = agent && agent.usage_limit_park;
    var ownHealth = (agent && agent.health) || {};
    var currentWork = ownHealth.stale !== true && (ownHealth.state === 'working_turn'
      || ownHealth.state === 'working_silent' || ownHealth.state === 'stuck_suspected');
    if (park && typeof park === 'object' && park.present === true && !currentWork
        && (park.state === 'parked' || park.state === 'stale')) return parkedStateInfo(park);
    var raw = ((agent && agent.health) || {}).state;
    if (raw === 'rate_limited_or_outage') {
      var specific = rateLimitStateInfo(ownHealth);
      if (specific) return specific;
    }
    var info = stateInfo(raw);
    if (info.key === 'unknown' && freshHeartbeat(agent) && agent && agent.wrapped !== true) {
      return { label: 'Active', key: 'unwrapped_live', color: 'teal', grp: 'work', heartbeatOnly: true, desc: 'Alive and checking in, but not running under the supervisor' };
    }
    return info;
  }
  // #305: a STRUCTURED rate-limit/throttle/overload reason gets its own, more specific
  // label than the generic "Rate-limited" below - never for the legacy text-matched or
  // unclassified reasons (adapter_rate_limit, adapter_retryable_error, lock_contention, an
  // older record with no reason_code at all), which keep today's generic wording.
  function rateLimitStateInfo(health) {
    var reason = health && health.reason_code;
    if (reason === 'usage_limit_rejected') {
      return { label: 'Usage limit', key: 'rate_limited_or_outage', color: 'danger', grp: 'attn',
        desc: 'Paused because the provider refused a request: its AI usage allowance is used up' };
    }
    if (reason === 'throttled') {
      return { label: 'Throttled', key: 'rate_limited_or_outage', color: 'danger', grp: 'attn',
        desc: 'Paused because the provider is briefly throttling requests (HTTP 429)' };
    }
    if (reason === 'overloaded') {
      return { label: 'Overloaded', key: 'rate_limited_or_outage', color: 'danger', grp: 'attn',
        desc: 'Paused because the provider is overloaded right now (HTTP 529), not out of allowance' };
    }
    return null;
  }
  function stateInfoFrom(value) {
    return value && typeof value === 'object' && value.key ? value : stateInfo(value);
  }
  // status-<state> class carrying the raw health state (CSS owns the color).
  function statusClass(st) { return 'status-' + stateInfoFrom(st).key; }
  // Representative raw health-state for a health group (work/idle/attn/unknown),
  // used to color legend/stat/filter dots via the .status-<state> CSS rules.
  function groupState(grp) {
    return grp === 'work' ? 'working_turn'
      : grp === 'idle' ? 'idle_waiting'
      : grp === 'attn' ? 'stuck_suspected'
      : 'unknown';
  }

  // kind -> { label, cls (kind-<kind>) }. The CSS owns kind→color via the raw
  // kind key; kinds without a dedicated rule fall back to the neutral .kind-note.
  var KNOWN_KINDS = nullMap({
    'review-request': 1, 'review-result': 1, 'proposal': 1, 'proposal-response': 1,
    'question': 1, 'note': 1, 'message': 1, 'reply': 1, 'wake': 1, 'end': 1,
    'escalate': 1, 'broadcast': 1, 'gate': 1,
  });
  // Plain-English gloss for each message kind (C0 legibility, v0.76.0).
  var KIND_DESC = nullMap({
    'review-request': 'Asking a teammate to review some work',
    'review-result': 'A review verdict came back',
    'proposal': 'Proposing a plan for the team to agree on',
    'proposal-response': 'A reply to a proposal (accept / reject / counter)',
    'question': 'Asking a teammate a question',
    'note': 'An FYI note (no reply expected)',
    'message': 'A general message',
    'reply': 'A reply to an earlier message',
    'wake': 'A nudge to pick up queued work',
    'end': 'A request to stand down',
    'escalate': 'Raising something to a human',
    'broadcast': 'The same message sent to several teammates',
    'gate': 'A release/quality gate check',
  });
  function kindInfo(kind) {
    var k = kind || 'message';
    // Null-proto lookup (P3): an untrusted kind like "constructor" misses and
    // falls back to the neutral .kind-note rather than a garbage className.
    return { label: k, cls: 'kind-' + (KNOWN_KINDS[k] ? k : 'note'), desc: KIND_DESC[k] || '' };
  }

  // Thread verdict/status -> chip class. `verdict` (§3b) maps to the CSS
  // .tstatus-<verdict> family: approved/GO -> go, HOLD/rejected -> hold,
  // countered -> countered, broadcast "x/y replied" -> replied, else neutral.
  function verdictInfo(verdict) {
    if (!verdict) return null;
    var v = String(verdict);
    var lc = v.toLowerCase();
    if (lc === 'approved' || lc === 'go' || lc === 'accepted') return { label: v, cls: 'tstatus-go', desc: 'Cleared / approved' };
    if (lc === 'hold' || lc === 'rejected' || lc === 'blocked') return { label: v, cls: 'tstatus-hold', desc: 'Blocked — waiting on a decision or a fix' };
    if (lc === 'countered') return { label: v, cls: 'tstatus-countered', desc: 'Countered with a different proposal' };
    if (lc.indexOf('replied') >= 0) return { label: v, cls: 'tstatus-replied', desc: 'How many recipients have replied' };
    return { label: v, cls: 'tstatus-neutral' };
  }

  // The status chip for a thread row. Show a chip ONLY when the thread carries a
  // real verdict (§3b), or — for a broadcast with an audience — a synthesized
  // "x/y replied" label. A raw FSM state (e.g. "open-outbound") is NEVER a
  // verdict, so there is no fallback to t.state.
  function threadChip(t) {
    if (!t) return null;
    if (t.verdict) return verdictInfo(t.verdict);
    var audience = t.audience || [];
    if (t.is_broadcast && audience.length) {
      var responded = (t.responded || []).length;
      return { label: responded + '/' + audience.length + ' replied', cls: 'tstatus-replied', desc: 'How many recipients have replied so far' };
    }
    return null;
  }

  // Meter threshold color: <60 ok / 60-84 warn / >=85 danger (§7). Returns the
  // .tc-meter-fill state class; caller applies the 2% minimum width. The CSS has
  // no gray meter, so an unknown/None value renders as .is-ok (empty, min-width).
  function meterClass(pct) {
    if (pct === null || pct === undefined || isNaN(pct)) return 'is-ok';
    if (pct >= 85) return 'is-danger';
    if (pct >= 60) return 'is-warn';
    return 'is-ok';
  }
  function meterWidth(pct) {
    if (pct === null || pct === undefined || isNaN(pct)) return '0%';
    return Math.max(2, pct) + '%';
  }

  // CLI badge: claude | codex (else infer from an agent-name prefix).
  function cliInfo(cli, name) {
    var c = cli;
    if (!c && name) c = String(name).split('-')[0];
    if (c === 'claude') return { label: 'CLAUDE', cls: 'cli-claude' };
    if (c === 'codex') return { label: 'CODEX', cls: 'cli-codex' };
    return null;
  }

  // ------------------------------------------------------------ prefs
  function loadPrefs() {
    try {
      var t = localStorage.getItem(PREF_KEYS.theme);
      var a = localStorage.getItem(PREF_KEYS.accent);
      var d = localStorage.getItem(PREF_KEYS.density);
      if (THEMES.indexOf(t) >= 0) prefs.theme = t;
      if (ACCENTS.indexOf(a) >= 0) prefs.accent = a;
      if (DENSITIES.indexOf(d) >= 0) prefs.density = d;
    } catch (e) { /* localStorage unavailable — keep defaults */ }
  }
  function savePref(key, value) {
    try { localStorage.setItem(PREF_KEYS[key], value); } catch (e) { /* ignore */ }
  }
  // Apply prefs by setting data-* attributes on #app (CSP-safe: no inline
  // <style>, no style= attr; the CSS defines the var sets per attribute).
  function applyPrefs() {
    var app = document.getElementById('app');
    if (!app) return;
    app.setAttribute('data-theme', prefs.theme);
    app.setAttribute('data-accent', prefs.accent);
    app.setAttribute('data-density', prefs.density);
  }

  // ------------------------------------------------------------ root helpers
  function roots() { return (lastState && lastState.roots) || []; }
  function rootById(projectId) {
    var rs = roots();
    for (var i = 0; i < rs.length; i++) {
      if (rs[i].project_id === projectId) return rs[i];
    }
    return null;
  }
  function currentRoot() {
    var rs = roots();
    if (!rs.length) return null;
    return rootById(state.selectedRootId) || rs[0];
  }
  function agentsOf(root) { return (root && root.agents) || []; }
  function findAgent(root, name) {
    var as = agentsOf(root);
    for (var i = 0; i < as.length; i++) if (as[i].name === name) return as[i];
    return null;
  }
  // Selected root's label (drives the root-scoped /api/thread fetch, P2-5).
  function currentRootLabel() {
    var r = currentRoot();
    return (r && r.label) || '';
  }
  function currentRootId() {
    var r = currentRoot();
    return (r && r.project_id) || state.selectedRootId || '';
  }
  function rootUrl(path, projectId) {
    var rootId = projectId === undefined ? currentRootId() : projectId;
    if (!rootId) return path;
    return path + (path.indexOf('?') === -1 ? '?' : '&') +
      'root=' + encodeURIComponent(rootId);
  }
  function rootRequestKey(projectId, generation) {
    return projectId + '@' + generation;
  }
  function rootPayloadMatches(data, projectId, generation) {
    if (projectId !== currentRootId() || generation !== rootGeneration) return false;
    var info = data && data.root_info;
    var responseId = (info && info.project_id) ||
      (data && data.target_root_project_id) || '';
    return !!responseId && responseId === projectId;
  }
  function updateProjectUrl(mode) {
    if (typeof window === 'undefined' || !window.location || !window.history ||
      typeof URLSearchParams === 'undefined') return;
    try {
      var params = new URLSearchParams(window.location.search || '');
      var projectId = currentRootId();
      if (projectId) params.set('root', projectId);
      else params.delete('root');
      var query = params.toString();
      var next = (window.location.pathname || '/') + (query ? '?' + query : '') +
        (window.location.hash || '');
      var method = mode === 'push' ? 'pushState' : 'replaceState';
      if (typeof window.history[method] !== 'function') return;
      window.history[method]({ projectId: projectId }, '', next);
    } catch (e) { /* history may be unavailable in embedded browsers */ }
  }
  function updateDocumentTitle() {
    var root = currentRoot();
    var project = (root && root.label) || 'agenttalk';
    var view = VIEW_LABELS[state.view] || 'Console';
    document.title = (pollingStatus().label === 'Stale' ? 'Stale · ' : '') + project + ' - ' + view + ' - agenttalk';
  }
  function clearRootContext() {
    if (state.view === 'agent') state.view = 'overview';
    state.selectedAgent = null;
    state.sessionRid = null;
    state.sessionQuestion = null;
    attentionData = null;
    leadChatData = null;
    leadChatPayloadHash = null;
    learningData = null;
    onboardingData = null;
    gatesData = null;
    riskRegisterData = null;
    ownershipData = null;
    intentsData = null;
    threadCache = {};
    threadNotFound = {};
    threadPending = {};
    threadAgain = {};
    threadShownSeq = {};
    intentsShownSig = '';
    queuedAnswers = {};
    seenFeedIds = {};
    freshFeedIds = {};
    archivedState.root = '';
    archivedState.open = false;
    archivedState.loading = false;
    archivedState.stale = false;
    archivedState.error = '';
    archivedState.count = null;
    archivedState.nextCursor = null;
    archivedState.items = [];
    actionSession.enabled = false;
    actionSession.token = null;
    actionSession.pending = false;
    actionSession.error = '';
    composerState.mode = 'send';
    composerState.target = '';
    composerState.audienceKind = 'all';
    composerState.audienceValue = '';
    composerState.kind = 'message';
    composerState.subject = '';
    composerState.body = '';
    answerComposerState = {};
    answerDraftRequests = {};
    answerPrompts = {};
    answerErrors = {};
    answerDiscardAsked = {};
    leadChatComposerState.body = '';
  }
  function applyProjectSelection(projectId, historyMode) {
    if (!projectId || !rootById(projectId) || projectId === state.selectedRootId) {
      return false;
    }
    state.selectedRootId = projectId;
    rootGeneration += 1;
    clearRootContext();
    if (historyMode !== null) updateProjectUrl(historyMode || 'replace');
    updateDocumentTitle();
    return true;
  }
  function reconcileProjectSelection() {
    var rs = roots();
    if (!rs.length) return false;
    if (rootById(state.selectedRootId)) {
      updateProjectUrl('replace');
      updateDocumentTitle();
      return false;
    }
    return applyProjectSelection(rs[0].project_id, 'replace');
  }
  function selectProject(projectId) {
    if (!applyProjectSelection(projectId, 'push')) return;
    renderChrome();
    renderActiveView();
    fetchRootPayloads();
  }
  function restoreProjectFromHistory() {
    var projectId = initialRootId();
    var rs = roots();
    if (!rs.length) {
      state.selectedRootId = projectId;
      return;
    }
    var historyMode = null;
    if (!rootById(projectId)) {
      projectId = rs[0].project_id;
      historyMode = 'replace';
    }
    if (!applyProjectSelection(projectId, historyMode)) {
      if (historyMode) updateProjectUrl(historyMode);
      updateDocumentTitle();
      return;
    }
    renderChrome();
    renderActiveView();
    fetchRootPayloads();
  }
  // Thread cache key: project id + rid (P2-5). Keying by rid ALONE would let a
  // same-request_id thread in another root leak / cross-bleed once cached.
  function threadKey(rid) { return currentRootId() + '|' + rid; }
  function rootClosedCount(root) {
    var c = root && root.counts;
    return c && typeof c.closed_threads === 'number' ? c.closed_threads : 0;
  }
  function syncArchivedRoot(root) {
    var label = (root && root.project_id) || '';
    var count = rootClosedCount(root);
    if (archivedState.root !== label) {
      archivedState.root = label;
      archivedState.open = false;
      archivedState.loading = false;
      archivedState.stale = false;
      archivedState.error = '';
      archivedState.count = count;
      archivedState.nextCursor = null;
      archivedState.items = [];
      return;
    }
    if (archivedState.open && archivedState.count !== null && archivedState.count !== count) {
      archivedState.stale = true;
    }
    archivedState.count = count;
  }

  // Agent bucket counts by health group (work/idle/attn/unknown).
  function agentCounts(root) {
    var c = { work: 0, idle: 0, attn: 0, unknown: 0 };
    var as = agentsOf(root);
    for (var i = 0; i < as.length; i++) {
      c[agentStateInfo(as[i]).grp]++;
    }
    return c;
  }
  function agentInActiveRun(agent) {
    // A supervised seat remains part of the run while recovering/exited; hiding
    // it would conceal exactly the operator-critical failure state. An
    // unsupervised seat is current only while its independent heartbeat is fresh.
    return !!agent && (agent.wrapped === true || freshHeartbeat(agent));
  }
  function activeRunCount(root) {
    var as = agentsOf(root), count = 0;
    for (var i = 0; i < as.length; i++) if (agentInActiveRun(as[i])) count++;
    return count;
  }
  function filterAgents(root) {
    var as = agentsOf(root);
    if (state.filter === 'all') return as.slice();
    var out = [];
    for (var i = 0; i < as.length; i++) {
      var grp = agentStateInfo(as[i]).grp;
      if (state.filter === 'active' && agentInActiveRun(as[i])) out.push(as[i]);
      else if (state.filter === 'working' && grp === 'work') out.push(as[i]);
      else if (state.filter === 'idle' && grp === 'idle') out.push(as[i]);
      else if (state.filter === 'attention' && grp === 'attn') out.push(as[i]);
      else if (state.filter === 'unknown' && grp === 'unknown') out.push(as[i]);
    }
    return out;
  }
  // Sort rank for the overview grid (v0.76.0): attention-needing first, then
  // offline/unknown, then working, then idle — so the top-left card is the one
  // that matters to a viewer.
  function agentAttnRank(a) {
    var grp = agentStateInfo(a).grp;
    return grp === 'attn' ? 0 : grp === 'unknown' ? 1 : grp === 'work' ? 2 : 3;
  }
  function humanQueueCount() {
    // Build round (#273): active_count is the pre-grouping active total -
    // once dead-letter grouping collapses several old messages into one
    // displayed row, items.length (and the legacy `count` field, which is
    // just the number of displayed rows) both undercount. Fall back to
    // `count`/items.length only against an older server that never sent it.
    if (attentionData && typeof attentionData.active_count === 'number') {
      return attentionData.active_count;
    }
    return attentionData && typeof attentionData.count === 'number'
      ? attentionData.count
      : (attentionData && attentionData.items ? attentionData.items.length : 0);
  }
  // ONE plain-language "is the team OK?" verdict for a zero-context viewer
  // (v0.76.0), derived from counts already on hand. Returns { text (full
  // sentence for the overview subtitle), pill (short label for the top-bar
  // pill), tone ('ok' | 'warn' | 'danger' | 'idle') }. Never color-only — every
  // caller renders the WORD; tone only adds a color. "needs a human" = the
  // human-action queue (escalations/gate holds/dead letters/stuck); "needs
  // attention" = agent health group; "offline" = not reporting in.
  // Is the human-attention queue KNOWN (loaded + fresh)? attentionData is null
  // until the first successful fetch and is retained (not blanked) on a failed
  // poll, so a bare count can't tell "confirmed empty" from "never loaded / stale
  // during an outage". A stamped _receivedAt (set on each successful fetchAttention,
  // which polls every POLL_MS) ages out during an outage -> unknown. An unstamped
  // non-null payload (e.g. a test harness) is treated as known.
  // PURE (testable without module state): an attention payload counts as KNOWN — safe
  // to drive a confirmed verdict or a cleared "0" badge — only if it exists, carries NO
  // collection errors, and is within the freshness window. An error-as-data 200
  // (count=0, items=[], errors=[...]) is a COLLECTION FAILURE, not a confirmed-empty
  // queue, so it must read as unknown and never paint a green all-clear (codex P1).
  function attentionKnownFrom(data, now) {
    if (data == null) return false;
    if (Array.isArray(data.errors) && data.errors.length) return false;
    var received = data._receivedAt;
    if (typeof received === 'number' && isFinite(received)) {
      return (monotonicNow() - received) <= ATTENTION_STALE_MS;
    }
    // Compatibility for pure test fixtures written before the monotonic stamp.
    var at = data._fetchedAt;
    if (typeof at !== 'number' || !isFinite(at)) return true;
    return (now - at) <= ATTENTION_STALE_MS;
  }
  function attentionFresh() { return attentionKnownFrom(attentionData, state.now); }
  // PR #129 connector round-5 (P1, console.js:4377, judgment call - fixed
  // within the ~30-line budget by reusing stampAuxPayload/_receivedAt
  // exactly as attentionKnownFrom does): the Gates and Risk Register views
  // silently keep rendering their last-good payload through a poll outage,
  // with nothing on the view itself signalling that it stopped updating -
  // only the global topbar tracks /api/state freshness. This is scoped to
  // those two views only; the topbar "Live" indicator is untouched.
  function auxPayloadFresh(data) {
    if (data == null) return false;
    var received = data._receivedAt;
    if (typeof received !== 'number' || !isFinite(received)) return true;
    return (monotonicNow() - received) <= ATTENTION_STALE_MS;
  }
  // Is the agent-health data (from /api/state) KNOWN-fresh? Same rationale as
  // attentionFresh: fetchState stamps _receivedAt (via stampStatePayload) on each
  // successful poll and retains last-good on failure, so a stale lastState means
  // agent health is obsolete and the verdict must NOT assert green from it (v0.76.0
  // trust contract). _fetchedAt below is only the compatibility fallback for pure
  // test fixtures predating the monotonic stamp, same as attentionKnownFrom.
  function stateFresh() {
    if (lastState == null) return false;
    var received = lastState._receivedAt;
    if (typeof received === 'number' && isFinite(received)) {
      return (monotonicNow() - received) <= STATE_STALE_MS;
    }
    // Compatibility for pure test fixtures written before the monotonic stamp.
    var at = lastState._fetchedAt;
    if (typeof at !== 'number' || !isFinite(at)) return true;
    return (state.now - at) <= STATE_STALE_MS;
  }
  // A root that comes back with errors (the server could not build its state this time, e.g. a
  // snapshot that is still rebuilding) keeps showing the last good version of that root, with
  // the error in a banner on top (#359). Any error keeps the data; the text is never chosen by
  // matching the error. Calm while the kept data is recent, a warning once it is old. No root
  // is ever kept without a banner, and a kept root is never a green verdict (teamHealthVerdict).
  var lastGoodRoots = nullMap({});   // project_id -> { root, at } for the last root without errors
  // When the DATA was observed, not when the answer arrived: the server says how old its snapshot
  // was (freshness.snapshot_age_s), so a 10-minute-old picture stays 10 minutes old (and grows)
  // through every later answer, error or not (#372).
  function observedAt(responseAt, fr) {
    var age = fr && typeof fr.snapshot_age_s === 'number' && isFinite(fr.snapshot_age_s) ? fr.snapshot_age_s : null;
    return (typeof responseAt === 'number' && isFinite(responseAt) && age !== null) ? responseAt - age * 1000 : responseAt;
  }
  function copyRoot(r) {
    var c = {};
    for (var k in r) { if (Object.prototype.hasOwnProperty.call(r, k)) c[k] = r[k]; }
    return c;
  }
  function keepLastGoodRoots(data) {
    var rs = (data && isArray(data.roots)) ? data.roots : [];
    var at = data ? Date.parse(data.generated_at) : NaN;
    for (var i = 0; i < rs.length; i++) {
      var r = rs[i];
      var id = r && r.project_id;
      if (!id) continue;
      if (!(r.errors && r.errors.length)) {
        var fr = r.freshness;
        var obs = observedAt(at, fr);
        lastGoodRoots[id] = { root: r, at: obs };
        // Old or failing but healthy data (#361): the server serves it with its age instead of an
        // error. Show it under the same banner a kept root gets, so old numbers never look current.
        if (fr && (fr.stale || (fr.scan_error !== null && fr.scan_error !== undefined))) {
          var shown = copyRoot(r);
          shown._keptErrors = [];
          shown._keptFresh = { rebuilding: fr.rebuilding === true ? true : (fr.rebuilding === false ? false : null),
                               scanError: (fr.scan_error !== null && fr.scan_error !== undefined) ? String(fr.scan_error) : null };
          shown._keptAt = obs;
          rs[i] = shown;
        }
        continue;
      }
      var good = lastGoodRoots[id];
      if (!good) continue;   // nothing earlier to show: the Degraded page, as before
      var kept = copyRoot(good.root);
      kept._keptErrors = r.errors.slice();
      kept._keptAt = good.at;
      rs[i] = kept;
    }
    return data;
  }
  // Words follow facts: progress words come only from `rebuilding`, the out-of-date warning only
  // from the age, failure words only from the errors / scan_error. No activity state is invented.
  function keptRootNote(root) {
    if (!root || !root._keptErrors) return null;
    var at = root._keptAt;
    var when = '';
    var warn = false;
    if (typeof at === 'number' && isFinite(at)) {
      try { when = ' from ' + asOfTime(at, true); }
      catch (e) { when = ''; }
      var now = serverNow();
      warn = typeof now === 'number' && isFinite(now) && (now - at) > KEPT_WARN_MS;
    }
    var fresh = root._keptFresh || null;
    var items = root._keptErrors.slice();
    if (fresh && fresh.scanError !== null) items.push('the last scan failed: ' + fresh.scanError);
    var detail = items.length ? ' (' + items.join('; ') + ')' : '';
    if (!fresh) {   // the server could not build the root: whether a refresh runs is unknown, so
      // say only what is known - the last data, its age and the failure (#372)
      return warn
        ? { warn: true, text: 'The data is out of date' + (when ? ', showing data' + when : '') + detail }
        : { warn: false, text: 'Showing last known data' + when + detail };
    }
    if (warn) {
      return { warn: true, text: 'The data is out of date' + (when ? ', showing data' + when : '') + detail +
        (fresh.rebuilding === true ? ' A refresh is running.' : (fresh.rebuilding === false ? ' No refresh is running.' : '')) };
    }
    return { warn: false, text: (fresh.rebuilding === true ? 'Updating…' + (when ? ' showing data' + when : '')
      : 'Showing old data' + when) + detail };
  }
  // The banner lives in its own slot (#freshbar, between the top bar and the page body), not in
  // the view, so it follows the data whatever the view does: the lead chat skips state redraws and
  // an open answer form suppresses them, and neither may leave a missing or outdated banner. It is
  // updated IN PLACE (text, tone, role) from every poll (renderChrome) and every clock tick, so a
  // calm banner turns into a warning with no new response, and the editor, its draft and the
  // scroll position are never touched.
  var freshSig = '';
  function pageAsOf() {
    var root = currentRoot(), good = root && lastGoodRoots[root.project_id];
    return drawSkipped ? drawnAsOf : (root && typeof root._keptAt === 'number' ? root._keptAt : good && good.at);
  }
  function asOfTime(at, seconds) {
    if (typeof at !== 'number' || !isFinite(at)) return '';
    try {
      var iso = new Date(at).toISOString(), now = new Date(serverNow()).toISOString();
      return (iso.slice(0, 10) !== now.slice(0, 10) ? iso.slice(0, 10) + ' ' : '') + iso.slice(11, seconds ? 19 : 16) + ' UTC';
    } catch (e) { return ''; }
  }
  function renderFreshness() {
    var stale = pollingStatus().label === 'Stale', at = asOfTime(pageAsOf(), true);
    if (document.body) document.body.setAttribute('data-tc-stale', stale ? '1' : '0');
    var slot = document.getElementById('freshbar');
    if (!slot) return;
    var note = keptRootNote(currentRoot());
    if (stale && !note) note = { warn: true, text: drawSkipped && stateFresh()
      ? 'Connection back. New data appears when you leave the answer box' + (at ? '; until then this is as of ' + at : '') + '.'
      : (at ? 'Connection lost. Showing the team as of ' + at + '. Reconnecting…' : 'Connection lost. Waiting for team data. Reconnecting…') };
    if (!note) {
      freshSig = '';
      clear(slot);
      return;
    }
    var banner = slot.firstChild;
    if (!banner) {
      banner = el('div', 'tc-fresh-banner');
      slot.appendChild(banner);
      freshSig = '';
    }
    var sig = (note.warn ? 'warn|' : 'calm|') + note.text;
    if (sig === freshSig) return;
    freshSig = sig;
    banner.className = 'tc-fresh-banner' + (note.warn ? ' is-warn' : '');
    banner.setAttribute('role', note.warn ? 'alert' : 'status');
    banner.textContent = note.text;
  }
  // "Refresh live data": the same read-only GETs the poll makes, on demand, plus the live feeds of
  // the view on screen. A click during a feed's request gives one more request when it ends (#370).
  var clicked = false;
  function refreshNow() {
    clicked = true;
    fetchState();
    fetchAttention();
    // Each view lists the live feeds it draws from; the button asks for all of them. Overview,
    // flow and agent are fed by /api/state alone. Sessions also shows the open transcript
    // (refreshed by every state answer, one request at a time). The Sessions archive is not live
    // data: it loads when it is opened and is left alone here.
    switch (state.view) {
      case 'lead-chat': fetchLeadChat(); fetchIntents(); break;
      case 'sessions': fetchIntents(); break;
      case 'gates': fetchGates(); break;
      case 'risk-register': fetchRiskRegister(); break;
      case 'ownership': fetchOwnership(); break;
      case 'learning': fetchLearning(); break;
      case 'onboarding': fetchOnboarding(); break;
      default: break;
    }
    clicked = false;
  }
  function serverClockText() {
    var now = serverNow();
    if (pollingStatus().label === 'Stale') return asOfTime(pageAsOf(), true) ? 'as of ' + asOfTime(pageAsOf(), true) : 'Server time unavailable';
    if (typeof now !== 'number' || !isFinite(now)) return 'Server time unavailable';
    try { return new Date(now).toISOString().slice(11, 19) + ' UTC'; }
    catch (e) { return 'Server time unavailable'; }
  }
  function pollingStatus() {
    if (!lastState) {
      return { label: 'Connecting', tone: 'waiting', title: 'Waiting for the first server snapshot' };
    }
    if (!stateFresh() || drawSkipped) {
      return { label: 'Stale', tone: 'stale', title: 'The last successful server snapshot is stale' };
    }
    // A server that answers can still hand out old data. Never "Current" above a banner that says so (#1365).
    var note = keptRootNote(currentRoot());
    if (note) {
      return { label: note.warn ? 'Stale' : 'Last known', tone: note.warn ? 'stale' : 'waiting', title: note.text };
    }
    return { label: 'Current', tone: 'current', title: 'The latest server snapshot is current' };
  }
  function teamHealthVerdict(root) {
    var c = agentCounts(root);
    var attnKnown = attentionFresh();
    // A degraded root (server couldn't scan state) must not let a green pill sit
    // beside the "Degraded" main view (codex P1b). Same predicate renderActiveView uses.
    var degraded = !!(root && ((root.errors && root.errors.length) || root._keptErrors));
    var note = keptRootNote(root);
    var verdict = teamHealthVerdictFrom(agentsOf(root).length, stateFresh(), attnKnown,
      attnKnown ? humanQueueCount() : null, c.attn, c.unknown, degraded, !!note && !note.warn);
    if (note && verdict.tone !== 'danger' && (note.warn || stateFresh())) {
      return note.warn
        ? { text: 'The dashboard can’t read the team’s status right now', pill: 'Status unavailable', tone: 'warn' }
        : { text: 'Showing the last known team status', pill: 'Last known', tone: 'idle' };
    }
    return verdict;
  }
  // PURE verdict (testable). Green "nothing needs you" requires BOTH freshness buckets:
  // stateKnown (agent health) AND attnKnown (the human queue). Either being unknown
  // (loading / failed / stale) must never render as a confirmed all-clear — an outage
  // would otherwise leave a false green on screen (C0 trust contract).
  function teamHealthVerdictFrom(n, stateKnown, attnKnown, q, attnCount, unknownCount, rootDegraded, keptCalm) {
    // A KNOWN, non-empty human queue is CONFIRMED urgent work from a SEPARATE feed
    // (/api/attention). It must NEVER be masked by a stale agent-state feed or a
    // degraded root — surface it as danger FIRST and append a status caveat so BOTH
    // facts show (codex P2). attnKnown is false for an errored/stale/loading attention
    // payload, so this fires only on a trustworthy non-empty queue.
    if (attnKnown && q > 0) {
      var humanPill = (q === 1 ? '1 needs' : q + ' need') + ' a human';
      var hparts = [n + ' agent' + (n === 1 ? '' : 's'), humanPill];
      if (stateKnown && !rootDegraded) {
        if (attnCount > 0) hparts.push(attnCount + (attnCount === 1 ? ' needs' : ' need') + ' attention');
        if (unknownCount > 0) hparts.push(unknownCount + ' offline');
      } else {
        hparts.push(!stateKnown ? 'agent status stale' : (keptCalm ? 'last known status' : 'status unavailable'));
      }
      return { text: hparts.join(' · '), pill: humanPill, tone: 'danger' };
    }
    // Freshness gates the rest: with no fresh agent-health data we can assert nothing —
    // not "healthy", and not even "no agents" (a cold start or a stale zero-agent payload
    // must never read as a CONFIRMED empty team, codex P1a). Show reconnecting (had data,
    // now stale) / connecting (never loaded yet).
    if (!stateKnown) {
      return n
        ? { text: n + ' agents · status stale (reconnecting…)', pill: 'Reconnecting…', tone: 'idle' }
        : { text: 'Connecting… (status not loaded yet)', pill: 'Connecting…', tone: 'idle' };
    }
    // A degraded root (the server's state scan errored) must never paint a green
    // all-clear next to the "Degraded" main view (codex P1b) — neutral/warn instead.
    if (rootDegraded) {
      return { text: 'The dashboard can’t read the team’s status right now', pill: 'Status unavailable', tone: 'warn' };
    }
    if (!n) return { text: 'No agents running yet', pill: 'No agents', tone: 'idle' };
    if (attnKnown && q === 0 && attnCount === 0 && unknownCount === 0) {
      return n === 1
        ? { text: 'Your agent is healthy — nothing needs you', pill: 'Healthy', tone: 'ok' }
        : { text: 'All ' + n + ' agents healthy — nothing needs you', pill: 'Healthy', tone: 'ok' };
    }
    // Known but not all-clear, and not an urgent human queue (handled above): itemize
    // what we DO know (agent-health attention / offline / unknown queue).
    var parts = [n + ' agent' + (n === 1 ? '' : 's')];
    if (attnCount > 0) parts.push(attnCount + (attnCount === 1 ? ' needs' : ' need') + ' attention');
    if (unknownCount > 0) parts.push(unknownCount + ' offline');
    if (!attnKnown) parts.push('queue status unknown');
    var pill = (attnCount > 0) ? (attnCount + (attnCount === 1 ? ' needs' : ' need') + ' attention')
      : (!attnKnown ? 'Checking…' : 'Some offline');
    var tone = (attnCount > 0) ? 'warn' : (!attnKnown ? 'idle' : 'warn');
    return { text: parts.join(' · '), pill: pill, tone: tone };
  }
  // The verdict currently painted (set by renderTopbar). The 1 Hz clockTick compares
  // the freshly-computed verdict to this and refreshes the health summary in place when
  // it changes — so a green pill/subtitle FLIPS to "reconnecting…" once a poll outage
  // ages the data past the freshness window, even though no data poll rendered (v0.76.0).
  var lastHealthSig = null;
  function healthSig(v) { return (v.tone || '') + '|' + (v.pill || '') + '|' + (v.text || ''); }
  function subtitleTextFor(verdict) {
    return verdict.text;
  }
  function refreshHealthIfChanged() {
    var root = currentRoot();
    var v = root ? teamHealthVerdict(root) : { tone: '', pill: '', text: '' };
    if (healthSig(v) === lastHealthSig) return;
    renderChrome();   // re-renders topbar pill + sidebar badge (no scrollable content); resets lastHealthSig
    if (state.view === 'overview' && root) {
      var sub = document.querySelector('#main .tc-subtitle');
      if (sub) { sub.className = 'tc-subtitle is-' + v.tone; sub.textContent = subtitleTextFor(v); }
    }
  }

  // ------------------------------------------------------------ shared bits
  function statusDot(st, extraCls) {
    var info = stateInfoFrom(st);
    var cls = 'tc-dot ' + statusClass(info) + (info.pulse ? ' is-pulsing' : '');
    if (extraCls) cls += ' ' + extraCls;
    return el('span', cls);
  }
  function statusChip(st) {
    var info = stateInfoFrom(st);
    // #105: when a strict CLI-child verdict overrode the self-reported
    // health, surface that raw state as a demoted secondary detail in the
    // tooltip rather than dropping it silently.
    var desc = info.desc;
    if (info.rawHealthState) {
      desc = desc + ' (wrapper self-reports: ' + info.rawHealthState + ')';
    }
    return titled(el('span', 'tc-chip ' + statusClass(info), info.label), desc);
  }
  function kindChip(kind) {
    var info = kindInfo(kind);
    return titled(el('span', 'tc-chip ' + info.cls, info.label), info.desc);
  }
  function cliBadge(cli, name) {
    var info = cliInfo(cli, name);
    if (!info) return null;
    return titled(el('span', 'tc-chip ' + info.cls, info.label),
      'Which AI powers this agent (Claude or Codex)');
  }
  // Prettify a lowercase model/CLI alias for display: 'sonnet' -> 'Sonnet'.
  // Robust to ANY string (null/empty -> ''; already-cased or multi-word values
  // are left readable — we only touch the first character).
  function prettyAlias(s) {
    var str = String(s === undefined || s === null ? '' : s).trim();
    if (!str) return '';
    return str.charAt(0).toUpperCase() + str.slice(1);
  }
  function normalizedRole(role) {
    if (!role) return '';
    var key = String(role).toLowerCase().trim();
    return ROLE_ALIAS[key] || '';
  }
  function cliFamily(agent) {
    if (agent && (agent.cli === 'claude' || agent.cli === 'codex')) return agent.cli;
    var name = agent && agent.name ? String(agent.name) : '';
    var prefix = name.split('-', 1)[0];
    return (prefix === 'claude' || prefix === 'codex') ? prefix : '';
  }
  function avatarFile(agent) {
    var backendFile = safeAvatarFile(agent && agent.avatar && agent.avatar.file);
    if (backendFile) return backendFile;
    var role = normalizedRole(agent && agent.role);
    var family = cliFamily(agent);
    if (!role || !family) return '';
    return LEGACY_AVATAR_FALLBACK[family + ':' + role] || '';
  }
  function safeAvatarFile(file) {
    if (typeof file !== 'string' || !file) return '';
    if (file.indexOf('/') !== -1 || file.indexOf('\\') !== -1) return '';
    if (file.indexOf('..') !== -1 || file.indexOf(':') !== -1) return '';
    return file;
  }
  function avatarShape(agent) {
    var shape = agent && agent.avatar && agent.avatar.shape;
    if (typeof shape !== 'string' || !shape) return '';
    return SHAPED_AVATAR_FAMILY[shape] ? shape : '';
  }
  function operatorFallbackAvatar(avatarCls) {
    var cls = avatarCls || 'tc-operator-avatar';
    if (cls.indexOf('tc-operator-avatar') === -1) cls = 'tc-operator-avatar ' + cls;
    return el('span', cls, 'yo');
  }
  function agentAvatar(agent, avatarCls, fallbackDotCls, opts) {
    opts = opts || {};
    var file = avatarFile(agent);
    if (!file) return null;
    var info = agentStateInfo(agent);
    var cls = 'tc-avatar ' + (avatarCls || '');
    if (avatarShape(agent)) cls += ' tc-avatar-shaped';
    var wrap = el('span', cls);
    var img = document.createElement('img');
    img.src = '/static/avatars/' + file;
    img.alt = '';
    img.loading = 'lazy';
    img.decoding = 'async';
    on(img, 'error', function () {
      var repl = opts.operator ? operatorFallbackAvatar(avatarCls) : statusDot(info, fallbackDotCls);
      if (wrap.parentNode) wrap.parentNode.replaceChild(repl, wrap);
    });
    wrap.appendChild(img);
    if (!opts.hideStatus) wrap.appendChild(statusDot(info, 'tc-avatar-badge'));
    return wrap;
  }
  function avatarOrDot(agent, avatarCls, dotCls) {
    return agentAvatar(agent, avatarCls, dotCls) || statusDot(agentStateInfo(agent), dotCls);
  }
  // A rate/ctx mini-meter (label + value + track/fill). .tc-meter-head lays out
  // its two spans as a space-between row; the fill state comes from meterClass.
  function miniMeter(label, pct, title) {
    var wrap = titled(el('div', 'tc-meter'), title);
    var head = el('div', 'tc-meter-head');
    head.appendChild(el('span', null, label));
    head.appendChild(el('span', null, pct === null || pct === undefined ? '—' : (Math.round(pct) + '%')));
    wrap.appendChild(head);
    var track = el('div', 'tc-meter-track');
    var fill = el('div', 'tc-meter-fill ' + meterClass(pct));
    fill.style.width = meterWidth(pct);
    track.appendChild(fill);
    wrap.appendChild(track);
    return wrap;
  }

  function capNum(obj, key) {
    if (!obj || typeof obj !== 'object') return null;
    var v = obj[key];
    return (typeof v === 'number') ? v : null;
  }

  // Read legacy flat percents, preferring the richer additive objects when present.
  function capPct(agent, key) {
    var cap = agent.capacity;
    if (!cap) return null;
    if (key === 'rate_used_pct') {
      var rate = capNum(cap.primary, 'used_pct');
      if (rate !== null) return rate;
    }
    if (key === 'context_used_pct') {
      var ctx = capNum(cap.context, 'used_pct');
      if (ctx !== null) return ctx;
    }
    var v = cap[key];
    return (typeof v === 'number') ? v : null;
  }

  function capProvider(cap, agent) {
    var src = cap && typeof cap.source === 'string' ? cap.source : '';
    if (src.indexOf('claude') === 0) return 'claude';
    if (src.indexOf('codex') === 0) return 'codex';
    return (agent && (agent.cli === 'claude' || agent.cli === 'codex')) ? agent.cli : 'unknown';
  }

  function capProviderBadge(cap, agent) {
    var provider = capProvider(cap, agent);
    var cls = provider === 'claude' ? 'cli-claude' : (provider === 'codex' ? 'cli-codex' : '');
    return el('span', 'tc-chip ' + cls, provider.toUpperCase());
  }

  function capConfidenceChip(conf) {
    var c = (conf === 'fresh' || conf === 'stale' || conf === 'unknown') ? conf : 'unknown';
    return el('span', 'tc-chip tc-cap-confidence is-' + c, c);
  }

  function capWindow(cap, key, legacyPct) {
    if (cap && cap[key] && typeof cap[key] === 'object') return cap[key];
    if (legacyPct !== null && legacyPct !== undefined) {
      return { label: key === 'primary' ? '5h' : 'weekly', used_pct: legacyPct };
    }
    return null;
  }

  function resetText(win) {
    if (!win || typeof win !== 'object') return '—';
    var secs = capNum(win, 'reset_in_seconds');
    if (secs !== null) {
      if (secs <= 0) return 'resets now';
      var mins = Math.ceil(secs / 60);
      if (mins < 60) return 'resets in ' + mins + 'm';
      var h = Math.floor(mins / 60);
      var m = mins % 60;
      return 'resets in ' + h + 'h' + (m ? ' ' + m + 'm' : '');
    }
    var at = capNum(win, 'resets_at');
    if (at !== null) {
      try { return 'resets at ' + new Date(at * 1000).toISOString().slice(11, 16) + ' UTC'; }
      catch (e) { return '—'; }
    }
    return '—';
  }

  function contextNote(ctx, fallbackPct) {
    var pct = capNum(ctx, 'used_pct');
    if (pct === null) pct = fallbackPct;
    var parts = [];
    var tokens = capNum(ctx, 'tokens');
    var size = capNum(ctx, 'window_size');
    if (tokens !== null && size !== null) parts.push(Math.round(tokens) + ' / ' + Math.round(size) + ' tokens');
    else if (tokens !== null) parts.push(Math.round(tokens) + ' tokens');
    if (pct !== null && pct >= 85) parts.push('compaction risk');
    if (!parts.length) return pct !== null && pct >= 85 ? 'Compaction risk - avoid heavy context' : 'Context budget';
    return parts.join(' · ');
  }

  // ------------------------------------------------------------ navigation
  function go(view, opts) {
    state.view = view;
    if (opts && 'selectedAgent' in opts) state.selectedAgent = opts.selectedAgent;
    if (opts && 'sessionRid' in opts) {
      state.sessionRid = opts.sessionRid;
      state.sessionQuestion = opts.sessionQuestion || null;
    }
    // Attention/thread data is view-scoped; refetch on entry.
    if (view === 'attention') fetchAttention();
    if (view === 'lead-chat') fetchLeadChat();
    if (view === 'learning') fetchLearning();
    if (view === 'onboarding') fetchOnboarding();
    if (view === 'gates') fetchGates();
    if (view === 'risk-register') fetchRiskRegister();
    if (view === 'ownership') fetchOwnership();
    if (view === 'sessions' && state.sessionRid) fetchThread(state.sessionRid);
    renderActiveView();
    renderChrome();
  }
  function openAgent(name) { go('agent', { selectedAgent: name }); }
  function openThread(rid, qid) { go('sessions', { sessionRid: rid, sessionQuestion: qid }); }

  // ------------------------------------------------------------ chrome (top bar + sidebar)
  function renderChrome() {
    updateDocumentTitle();
    renderTopbar();
    renderSidebar();
    renderFreshness();
  }

  function renderTopbar() {
    var bar = document.getElementById('topbar');
    if (!bar) return;
    clear(bar);

    // Wordmark: gradient square + "agenttalk" / "TEAM CONSOLE".
    var brand = el('div', 'tc-brand');
    brand.appendChild(el('span', 'tc-brand-mark'));
    var brandText = el('div', 'tc-brand-text');
    brandText.appendChild(el('span', 'tc-wordmark', 'agenttalk'));
    brandText.appendChild(el('span', 'tc-wordmark-sub', 'Team Console'));
    brand.appendChild(brandText);
    bar.appendChild(brand);

    var root = currentRoot();

    var project = el('div', 'tc-project-context');
    project.appendChild(el('span', 'tc-project-caption', 'Project'));
    var rs = roots();
    if (rs.length > 1) {
      var select = el('select', 'tc-project-select');
      select.setAttribute('aria-label', 'Current Agenttalk project');
      for (var i = 0; i < rs.length; i++) {
        var option = el('option', '', rs[i].label || ('root ' + (i + 1)));
        option.value = rs[i].project_id || '';
        select.appendChild(option);
      }
      select.value = currentRootId();
      on(select, 'change', function () { selectProject(select.value); });
      project.appendChild(select);
    } else {
      project.appendChild(el(
        'span', 'tc-project-name', (root && root.label) || 'Loading project'
      ));
    }
    var projectPath = el(
      'span', 'tc-project-path tc-mono', (root && root.path) || 'Resolving root'
    );
    if (root && root.path) {
      projectPath.setAttribute('title', root.path);
      projectPath.setAttribute('aria-label', 'Project root ' + root.path);
    }
    project.appendChild(projectPath);
    bar.appendChild(project);

    bar.appendChild(el('div', 'tc-spacer'));

    // Poll freshness + server clock (recomputed each tick). "Current" describes
    // the last successful server snapshot; it is never inferred from a client
    // clock or from the mere absence of an error.
    var poll = pollingStatus();
    var live = el('div', 'tc-live is-' + poll.tone);
    live.appendChild(el('span', 'tc-live-dot'));
    titled(live, poll.title);
    live.appendChild(el('span', 'tc-live-label', poll.label));
    var clock = el('span', 'tc-clock', serverClockText());
    titled(clock, pollingStatus().label === 'Stale' ? 'Time of the last data the page received, not the present time' : 'Server-provided UTC time; advanced only by monotonic elapsed time');
    live.appendChild(clock);
    bar.appendChild(live);

    var refreshBtn = el('button', 'tc-pref-btn', 'Refresh live data');
    titled(refreshBtn, 'Fetch the latest team data now instead of waiting for the next update. '
      + 'This does not refresh the Archived list in Sessions.');
    on(refreshBtn, 'click', refreshNow);
    bar.appendChild(refreshBtn);

    // Overall team-health pill (v0.76.0): the green "Live" dot only means the page
    // is polling — this shows the TRUE team status (word + color, not color alone),
    // glanceable from every view. Full sentence on hover.
    var verdict = teamHealthVerdict(root);
    lastHealthSig = healthSig(verdict);   // record what's painted, for the clockTick freshness refresh
    var pill = el('div', 'tc-health-pill is-' + verdict.tone);
    pill.appendChild(el('span', 'tc-health-dot'));
    pill.appendChild(el('span', 'tc-health-label', verdict.pill));
    titled(pill, verdict.text);
    bar.appendChild(pill);

    bar.appendChild(el('div', 'tc-divider'));

    // Prefs controls (theme / accent / density) — read-only nav, not a write.
    bar.appendChild(prefsControls());

    // Plain link to the console v2 preview (a fixed path, no data in it).
    var v2Link = el('a', 'tc-pref-btn tc-v2-link', 'New console');
    v2Link.setAttribute('href', '/v2');
    v2Link.setAttribute('title', 'Open the console v2 preview');
    bar.appendChild(v2Link);

    // Operator chip.
    var op = el('div', 'tc-operator');
    var operator = (root && root.operator) || {};
    var operatorAvatar = agentAvatar({
      principal: operator.principal || 'operator',
      name: operator.principal || 'operator',
      avatar: operator.avatar,
    }, 'tc-operator-avatar', null, { operator: true, hideStatus: true });
    op.appendChild(operatorAvatar || operatorFallbackAvatar('tc-operator-avatar'));
    var opText = el('div', 'tc-operator-text');
    opText.appendChild(el('span', 'tc-operator-name', operator.label || 'you'));
    opText.appendChild(el('span', 'tc-operator-role', operator.role_label || 'operator'));
    op.appendChild(opText);
    bar.appendChild(op);
  }

  function prefsControls() {
    var wrap = el('div', 'tc-prefs');
    // Theme toggle.
    var themeBtn = el('button', 'tc-pref-btn', prefs.theme === 'dark' ? 'Dark' : 'Light');
    themeBtn.setAttribute('title', 'Toggle theme');
    on(themeBtn, 'click', function () {
      prefs.theme = prefs.theme === 'dark' ? 'light' : 'dark';
      savePref('theme', prefs.theme);
      applyPrefs();
      themeBtn.textContent = prefs.theme === 'dark' ? 'Dark' : 'Light';
    });
    wrap.appendChild(themeBtn);
    // Density toggle.
    var densBtn = el('button', 'tc-pref-btn', prefs.density === 'compact' ? 'Compact' : 'Comfy');
    densBtn.setAttribute('title', 'Toggle density');
    on(densBtn, 'click', function () {
      prefs.density = prefs.density === 'compact' ? 'comfortable' : 'compact';
      savePref('density', prefs.density);
      applyPrefs();
      densBtn.textContent = prefs.density === 'compact' ? 'Compact' : 'Comfy';
    });
    wrap.appendChild(densBtn);
    // Accent swatches.
    var acc = el('div', 'tc-accents');
    for (var i = 0; i < ACCENTS.length; i++) {
      (function (name) {
        var sw = el('button', 'tc-accent-sw accent-' + name + (prefs.accent === name ? ' is-active' : ''));
        sw.setAttribute('title', 'Accent: ' + name);
        on(sw, 'click', function () {
          prefs.accent = name;
          savePref('accent', name);
          applyPrefs();
          renderTopbar();
        });
        acc.appendChild(sw);
      })(ACCENTS[i]);
    }
    wrap.appendChild(acc);
    return wrap;
  }

  function renderSidebar() {
    var side = document.getElementById('sidebar');
    if (!side) return;
    clear(side);

    side.appendChild(el('div', 'tc-nav-label', 'Views'));

    var root = currentRoot();
    var attnCount = humanQueueCount();
    var leadPendingCount = leadChatData && isArray(leadChatData.pending_decisions)
      ? leadChatData.pending_decisions.length
      : 0;
    var learningCount = learningData && learningData.counts
      ? (learningData.counts.active || 0)
      : 0;
    var onboardingCount = onboardingData && onboardingData.counts
      ? (onboardingData.counts.active || 0)
      : 0;

    var nav = el('nav', 'tc-nav');
    // "overview" nav stays active while an agent-detail is open.
    var items = [
      { key: 'overview', label: 'Team overview', icon: navIconGrid, activeWith: 'agent' },
      { key: 'flow', label: 'Conversations', icon: navIconChat },
      // clearWhenZero (v0.76.0): show a subtle green "0" so "nothing waiting on you"
      // is visible in the always-on sidebar, not only after opening the queue view.
      { key: 'attention', label: 'Human queue', icon: navIconAlert, badge: attnCount,
        clearWhenZero: true, title: 'Things that need a human decision (escalations, blocked gates, stuck agents, failed messages)' },
      { key: 'gates', label: 'Gates', icon: navIconFile,
        title: 'Every gate by scope: red, green, or waived, with its evidence' },
      { key: 'risk-register', label: 'Risk register', icon: navIconAlert,
        title: 'The human queue, reframed as a client-legible risk log (severity, age, owner)' },
      { key: 'ownership', label: 'Ownership', icon: navIconFile,
        title: 'Which agent/team owns which part of the codebase, and shared-path sign-off' },
      { key: 'lead-chat', label: 'Lead chat', icon: navIconChat, badge: leadPendingCount },
      { key: 'learning', label: 'Learning', icon: navIconFile, badge: learningCount },
      { key: 'onboarding', label: 'Onboarding', icon: navIconFile, badge: onboardingCount },
      { key: 'sessions', label: 'Sessions', icon: navIconFile },
    ];
    for (var i = 0; i < items.length; i++) {
      (function (it) {
        var active = state.view === it.key || (it.activeWith && state.view === it.activeWith);
        var row = titled(el('button', 'tc-nav-item' + (active ? ' is-active' : '')), it.title);
        row.appendChild(it.icon());
        row.appendChild(el('span', 'tc-nav-item-label', it.label));
        if (it.badge) row.appendChild(el('span', 'tc-nav-badge', it.badge));
        // green "0" ONLY when the queue is confirmed fresh-empty — never on unknown/
        // stale attention, which must not read as a false all-clear (v0.76.0).
        else if (it.clearWhenZero && attentionFresh()) row.appendChild(el('span', 'tc-nav-badge is-clear', '0'));
        on(row, 'click', function () { go(it.key, { selectedAgent: null }); });
        nav.appendChild(row);
      })(items[i]);
    }
    side.appendChild(nav);

    side.appendChild(el('div', 'tc-spacer'));

    // Status legend (live counts from the current root). The dot color comes
    // from the .status-<state>.tc-legend-dot CSS rules (raw representative state).
    var legend = el('div', 'tc-legend');
    legend.appendChild(el('div', 'tc-legend-label', 'Status legend'));
    var c = agentCounts(root);
    // Plain-language meaning per row (v0.76.0) — the legend doubles as a glossary,
    // and kills the biggest false alarm: amber "Idle · waiting" is NORMAL, not broken.
    var rows = [
      { label: 'Working', grp: 'work', count: c.work, desc: 'Actively taking a turn' },
      { label: 'Idle · waiting', grp: 'idle', count: c.idle, desc: 'Healthy — waiting for a message (normal, not a problem)' },
      { label: 'Health attention', grp: 'attn', count: c.attn, desc: 'May need a human — stuck, rate-limited, errored, or exited' },
      { label: 'Unknown / offline', grp: 'unknown', count: c.unknown, desc: 'Not reporting in — may be offline' },
    ];
    var legendRows = el('div', 'tc-legend-rows');
    for (var j = 0; j < rows.length; j++) {
      var lr = titled(el('div', 'tc-legend-row'), rows[j].desc);
      lr.appendChild(el('span', 'tc-legend-dot status-' + groupState(rows[j].grp)));
      lr.appendChild(el('span', 'tc-legend-text', rows[j].label));
      lr.appendChild(el('span', 'tc-legend-count', rows[j].count));
      legendRows.appendChild(lr);
    }
    legend.appendChild(legendRows);
    side.appendChild(responsiveSecondary('Status legend', legend));
  }

  // ------------------------------------------------------------ view router
  function renderActiveView() {
    var main = document.getElementById('main');
    if (!main) return;
    // Preserve scroll across the data re-render (B2b): #main AND every inner
    // scroller (transcript body / activity feed), else they jump to top on poll.
    var scrollTop = main.scrollTop;
    var innerScroll = snapshotScroll(main);
    clear(main);

    var root = currentRoot();
    if (!root) {
      main.appendChild(emptyState('Loading…', 'Fetching team state from the bus.'));
      return;
    }
    // Degraded root: show its error line, do not crash (§7 / invariant 7).
    if (root.errors && root.errors.length) {
      main.appendChild(viewHead(root.label || 'root', null));
      main.appendChild(el('div', 'tc-root-error', 'Degraded: ' + root.errors.join('; ')));
      if (state.view !== 'attention') return;
    }

    switch (state.view) {
      case 'overview': renderOverview(main, root); break;
      case 'flow': renderFlow(main, root); break;
      case 'attention': renderAttention(main, root); break;
      case 'gates': renderGates(main, root); break;
      case 'risk-register': renderRiskRegister(main, root); break;
      case 'ownership': renderOwnership(main, root); break;
      case 'lead-chat': renderLeadChat(main, root); break;
      case 'learning': renderLearning(main, root); break;
      case 'onboarding': renderOnboarding(main, root); break;
      case 'sessions': renderSessions(main, root); break;
      case 'agent': renderAgentDetail(main, root); break;
      default: renderOverview(main, root);
    }
    main.scrollTop = scrollTop;
    restoreScroll(main, innerScroll);
  }

  // ------------------------------------------------------------ VIEW 1: overview
  function renderOverview(main, root) {
    var counts = agentCounts(root);
    var all = agentsOf(root);

    // Header row: title + subtitle + filter chips.
    var header = el('div', 'tc-view-head');
    var titleBox = el('div');
    titleBox.appendChild(el('h1', 'tc-h1', "Who's doing what"));
    // One plain-language, color-coded health verdict — the 5-second "is the team
    // OK?" answer (v0.76.0), replacing the four jargon count-clauses (the raw
    // numbers still live in the stat tiles + sidebar legend below).
    var verdict = teamHealthVerdict(root);
    titleBox.appendChild(el('p', 'tc-subtitle is-' + verdict.tone, subtitleTextFor(verdict)));
    header.appendChild(titleBox);
    header.appendChild(el('div', 'tc-spacer'));
    header.appendChild(filterChips(root, counts));
    main.appendChild(header);

    // Stat tiles (4).
    var tiles = el('div', 'tc-stats');
    var tileDefs = [
      { label: 'Working', grp: 'work', value: counts.work },
      { label: 'Idle', grp: 'idle', value: counts.idle },
      { label: 'Health attention', grp: 'attn', value: counts.attn },
      { label: 'Unknown', grp: 'unknown', value: counts.unknown },
    ];
    for (var i = 0; i < tileDefs.length; i++) {
      var tile = el('div', 'tc-card tc-stat');
      var th = el('div', 'tc-stat-head');
      th.appendChild(el('span', 'tc-stat-dot status-' + groupState(tileDefs[i].grp)));
      th.appendChild(el('span', 'tc-stat-label', tileDefs[i].label));
      tile.appendChild(th);
      tile.appendChild(el('div', 'tc-stat-value', tileDefs[i].value));
      tiles.appendChild(tile);
    }
    main.appendChild(responsiveSecondary('Team totals', tiles));

    // Two-column body: agent grid + live-activity rail.
    var body = el('div', 'tc-overview-body');
    var grid = el('div', 'tc-agent-grid');
    // Attention-first (v0.76.0): float agents that need a human/attention (and
    // then offline) to the top-left where the eye lands, so the first card a
    // viewer sees is the one that matters. Stable within a rank (ES2019 sort).
    var shown = filterAgents(root).slice().sort(function (x, y) {
      return agentAttnRank(x) - agentAttnRank(y);
    });
    if (!shown.length) {
      // Distinguish "team hasn't started" from "filter hid everything" (v0.76.0):
      // the old copy always implied a broken filter even with zero agents.
      if (!all.length) {
        if (!stateFresh()) {
          // Stale / never-loaded state: we can't CONFIRM the team is empty, so the
          // agent grid must mirror the topbar's "Connecting…" verdict rather than
          // assert a false "No agents running yet" (codex P1 r5 — the grid empty state
          // is a SECOND render path the top-bar verdict fix didn't cover).
          grid.appendChild(emptyState('Connecting…',
            'Waiting for current team status — the last update is stale.'));
        } else {
          grid.appendChild(emptyState('No agents running yet',
            'Agents will appear here as soon as the team starts.'));
        }
      } else {
        grid.appendChild(emptyState('No agents match this filter',
          'Clear the filter to see all ' + all.length + ' agents.'));
      }
    } else {
      for (var g = 0; g < shown.length; g++) grid.appendChild(agentCard(root, shown[g]));
    }
    body.appendChild(grid);
    body.appendChild(responsiveSecondary('Recent activity', activityRail(root)));
    main.appendChild(body);
  }

  function filterChips(root, counts) {
    var wrap = el('div', 'tc-filters');
    var defs = [
      { key: 'active', label: 'Active run', count: activeRunCount(root) },
      { key: 'all', label: 'All roster', count: agentsOf(root).length },
      { key: 'working', label: 'Working', count: counts.work },
      { key: 'idle', label: 'Idle', count: counts.idle },
      { key: 'attention', label: 'Health attention', count: counts.attn },
      { key: 'unknown', label: 'Unknown', count: counts.unknown },
    ];
    for (var i = 0; i < defs.length; i++) {
      (function (d) {
        var chip = el('button', 'tc-filter' + (state.filter === d.key ? ' is-active' : ''));
        chip.appendChild(el('span', null, d.label));
        chip.appendChild(el('span', 'tc-filter-count', d.count));
        on(chip, 'click', function () { state.filter = d.key; renderActiveView(); });
        wrap.appendChild(chip);
      })(defs[i]);
    }
    return wrap;
  }

  // Agent Card (clickable -> Agent Detail).
  function appendTurn(node, agent) {
    var text = agent.turn_facts && agent.turn_facts.text;
    if (typeof text === 'string') node.appendChild(titled(el('div', 'tc-agent-role', text), text));
  }

  function heartbeatAge(a) { return { ts: a.last_seen, age_seconds: a.last_seen_age_seconds, _receivedAt: a._receivedAt, _serverAt: a._serverAt }; }
  function agentCard(root, a) {
    var info = agentStateInfo(a);
    var card = el('div', 'tc-agent-card');
    // Left status bar: CSS reads --status-color for the inset shadow.
    card.style.setProperty('--status-color', 'var(--' + info.color + ')');

    // Row 1: dot + name + CLI badge + spacer + wrapped icon.
    var r1 = el('div', 'tc-agent-row');
    r1.appendChild(avatarOrDot(a, 'tc-agent-avatar', null));
    r1.appendChild(el('span', 'tc-agent-name', a.name));
    var badge = cliBadge(a.cli, a.name);
    if (badge) r1.appendChild(badge);
    r1.appendChild(el('span', 'tc-spacer'));
    if (a.wrapped) r1.appendChild(wrappedIcon());
    card.appendChild(r1);

    // Row 2: role · group.
    var roleParts = [];
    if (a.role) roleParts.push(a.role);
    if (a.groups && a.groups.length) roleParts.push(a.groups.join(', '));
    else if (a.group) roleParts.push(a.group);
    card.appendChild(el('div', 'tc-agent-role', roleParts.join(' · ')));
    if (a.cursor_error) card.appendChild(el('div', 'tc-agent-role', 'Read position unknown; messages shown as unread.'));

    // Runtime identity (v0.75.1): "<CLI> · <Model>" + a small effort chip.
    // Omitted entirely when the model is unknown (absent-not-null), matching
    // the card's existing conventions.
    var runtime = agentCardRuntime(a);
    if (runtime) card.appendChild(runtime);

    // Row 3: current task (untrusted -> textContent).
    card.appendChild(el('div', 'tc-agent-task', a.task || ''));

    // Row 4: status chip + spacer + heartbeat age ("no hb" if unknown).
    var r4 = el('div', 'tc-agent-status-row');
    r4.appendChild(statusChip(info));
    r4.appendChild(el('span', 'tc-spacer'));
    r4.appendChild(ageEl('tc-agent-hb',
      heartbeatAge(a),
      { heartbeat: true, nullText: 'no hb', noHb: info.noHb,
        title: "Last check-in (heartbeat) — how long since this agent reported it's alive; \"no hb\" = it hasn't" }));
    card.appendChild(r4);
    appendTurn(card, a);

    // Row 5: RATE + CTX mini-meters (v0.76.0: hover explains what each gauge means).
    var meters = el('div', 'tc-agent-meters');
    meters.appendChild(miniMeter('RATE', capPct(a, 'rate_used_pct'),
      'AI usage budget used — red means the agent is near its rate limit and may pause'));
    meters.appendChild(miniMeter('CTX', capPct(a, 'context_used_pct'),
      'Context window filled — red means the agent is running low on room and may compact'));
    card.appendChild(meters);

    on(card, 'click', function () { openAgent(a.name); });
    return card;
  }

  // Overview-card runtime identity: "<CLI> · <Model>" plus a small
  // reasoning-effort chip. model / reasoning_effort are UNTRUSTED wire data and
  // land in textContent via el() (XSS-safe). Returns null when the model is
  // unknown (absent-not-null) so the caller omits the whole row.
  function agentCardRuntime(a) {
    if (!a || !a.model) return null;
    var row = el('div', 'tc-agent-runtime');
    var family = cliFamily(a);
    var label = (family ? prettyAlias(family) + ' · ' : '') + prettyAlias(a.model);
    row.appendChild(el('span', 'tc-agent-runtime-model', label));
    if (a.reasoning_effort) {
      row.appendChild(el('span', 'tc-chip tc-agent-effort', a.reasoning_effort));
    }
    return row;
  }

  // Live-activity rail (recent messages from root.recent). Newest on top;
  // fresh arrivals animate in one cycle (.tc-feed-item.is-fresh -> fadeInUp).
  function activityRail(root) {
    var rail = el('div', 'tc-rail');
    var card = el('div', 'tc-card tc-card-clip');
    var head = el('div', 'tc-card-head');
    head.appendChild(el('span', 'tc-rail-live-dot'));
    head.appendChild(el('span', 'tc-card-title', 'Live activity'));
    head.appendChild(el('span', 'tc-spacer'));
    var recent = root.recent || [];
    // De-jargon the caption + show freshness (v0.76.0): "last message 2m ago"
    // answers "is anything happening right now?" at a glance. "bus messages" was
    // internal vocabulary a stakeholder can't map to real work.
    var sub = el('span', 'tc-rail-sub', "who's messaging whom");
    if (recent.length) {
      sub.appendChild(el('span', null, ' · last '));
      sub.appendChild(ageEl('tc-rail-lastage', recent[0], { suffix: ' ago' }));
    }
    head.appendChild(sub);
    card.appendChild(head);

    var body = el('div', 'tc-feed');
    if (!recent.length) {
      body.appendChild(el('p', 'tc-recent-empty', 'No messages yet.'));
    } else {
      for (var i = 0; i < recent.length; i++) {
        var m = recent[i];
        var fresh = m.id && freshFeedIds[m.id];
        var item = el('div', 'tc-feed-item' + (fresh ? ' is-fresh' : ''));
        var top = el('div', 'tc-feed-row1');
        top.appendChild(el('span', 'tc-feed-from', m.from || '?'));
        top.appendChild(arrowIcon());
        top.appendChild(el('span', 'tc-feed-to', m.to || '?'));
        top.appendChild(el('span', 'tc-spacer'));
        top.appendChild(ageEl('tc-feed-age', m));
        item.appendChild(top);
        var bot = el('div', 'tc-feed-row2');
        bot.appendChild(kindChip(m.kind));
        bot.appendChild(el('span', 'tc-feed-subject', m.subject || '—'));
        item.appendChild(bot);
        body.appendChild(item);
      }
    }
    card.appendChild(body);
    rail.appendChild(card);
    return rail;
  }

  // ------------------------------------------------------------ VIEW 2: flow
  function renderFlow(main, root) {
    main.appendChild(viewHead("Who's talking to whom",
      'Message flow across the team · line weight = volume · dashed = active review'));

    var body = el('div', 'tc-flow-body');

    // Left: relationship graph card (fixed 640x480 canvas, scrolls in card).
    var graphCard = el('div', 'tc-card tc-graph-card');
    graphCard.appendChild(buildGraph(root));
    graphCard.appendChild(flowLegend(root));
    body.appendChild(responsiveSecondary('Relationship graph', graphCard));

    // Right: Active-threads list.
    var listCard = el('div', 'tc-card tc-card-clip tc-priority-primary');
    var listHead = el('div', 'tc-card-head');
    listHead.appendChild(el('span', 'tc-card-title', 'Active threads'));
    listCard.appendChild(listHead);
    var threads = root.threads || [];
    var listBody = el('div', 'tc-thread-list');
    if (!threads.length) {
      listBody.appendChild(el('p', 'tc-recent-empty', 'No active threads.'));
    } else {
      for (var i = 0; i < threads.length; i++) {
        listBody.appendChild(threadRow(threads[i]));
      }
    }
    listCard.appendChild(listBody);
    body.appendChild(listCard);

    main.appendChild(body);
  }

  // Compute node positions on the circle. Step is count-derived so any team
  // size lays out evenly (a 10-agent team is still exactly 36 deg).
  function nodePositions(agents) {
    var pos = {};
    var step = agents.length ? 360 / agents.length : 36;
    for (var i = 0; i < agents.length; i++) {
      var ang = (-90 + i * step) * Math.PI / 180;
      pos[agents[i].name] = {
        x: Math.round(GRAPH_CX + GRAPH_R * Math.cos(ang)),
        y: Math.round(GRAPH_CY + GRAPH_R * Math.sin(ang)),
      };
    }
    return pos;
  }

  // Which agent pairs have an active_review thread connecting them (dashed edge).
  // A thread's two fixed endpoints are `opener` and `opener_peer` (perspective-
  // independent); mark the pair hot only when BOTH are present.
  function activeReviewPairs(root) {
    var pairs = {};
    var threads = root.threads || [];
    for (var i = 0; i < threads.length; i++) {
      var t = threads[i];
      if (!t.active_review) continue;
      var a = t.opener, b = t.opener_peer;
      if (a && b) {
        pairs[a + '|' + b] = true;
        pairs[b + '|' + a] = true;
      }
    }
    return pairs;
  }

  function graphEdgeWidth(count) {
    var w = (typeof count === 'number' && count > 0) ? count : 1;
    // Log-scale busy pairs so volume still reads, but never turns into a blob.
    return Math.max(1, Math.min(6, 1 + Math.log(w + 1) * 1.2));
  }
  function graphEdgePoints(p1, p2) {
    var dx = p2.x - p1.x;
    var dy = p2.y - p1.y;
    var len = Math.sqrt(dx * dx + dy * dy);
    if (!len) return { x1: p1.x, y1: p1.y, x2: p2.x, y2: p2.y };
    var ux = dx / len;
    var uy = dy / len;
    var start = Math.min(14, len / 3);
    var end = Math.min(26, len / 3);
    return {
      x1: Math.round(p1.x + ux * start),
      y1: Math.round(p1.y + uy * start),
      x2: Math.round(p2.x - ux * end),
      y2: Math.round(p2.y - uy * end),
    };
  }
  function agentColor(name) {
    var h = stableHash(name);
    var hue = h % 360;
    var sat = 66 + ((h >>> 9) % 3) * 6;
    var baseLight = prefs.theme === 'dark' ? 63 : 39;
    var light = baseLight + ((h >>> 17) % 3) * 4;
    return 'hsl(' + hue + ', ' + sat + '%, ' + light + '%)';
  }
  function agentMarkerId(name) {
    return 'tc-arrow-' + stableHash(name).toString(36);
  }
  function graphAgentNames(root) {
    var names = {};
    var edges = root.edges || [];
    for (var e = 0; e < edges.length; e++) {
      if (edges[e].from) names[edges[e].from] = true;
      if (edges[e].to) names[edges[e].to] = true;
    }
    return Object.keys(names).sort();
  }
  function flowLegend(root) {
    var legend = el('div', 'tc-legend tc-flow-legend');
    legend.appendChild(el('div', 'tc-legend-label', 'Participant colors'));
    var rows = el('div', 'tc-flow-legend-rows');
    var names = graphAgentNames(root);
    if (!names.length) {
      rows.appendChild(el('div', 'tc-recent-empty', 'No participants yet.'));
    } else {
      for (var i = 0; i < names.length; i++) {
        var row = el('div', 'tc-legend-row tc-flow-legend-row');
        var sw = el('span', 'tc-flow-swatch');
        sw.style.background = agentColor(names[i]);
        row.appendChild(sw);
        row.appendChild(el('span', 'tc-legend-text', names[i]));
        rows.appendChild(row);
      }
    }
    legend.appendChild(rows);
    return legend;
  }

  function buildGraph(root) {
    var agents = agentsOf(root);
    var pos = nodePositions(agents);
    var pairs = activeReviewPairs(root);

    var canvas = el('div', 'tc-graph');
    canvas.style.width = GRAPH_W + 'px';
    canvas.style.height = GRAPH_H + 'px';

    // SVG edges layer.
    var svg = svgEl('svg', { width: GRAPH_W, height: GRAPH_H, viewBox: '0 0 ' + GRAPH_W + ' ' + GRAPH_H });
    var edges = root.edges || [];
    var senders = {};
    for (var se = 0; se < edges.length; se++) if (edges[se].from) senders[edges[se].from] = true;
    var defs = svgEl('defs');
    var senderNames = Object.keys(senders).sort();
    for (var si = 0; si < senderNames.length; si++) {
      var sender = senderNames[si];
      var marker = svgEl('marker', {
        id: agentMarkerId(sender),
        viewBox: '0 0 10 10',
        refX: 8.5,
        refY: 5,
        markerWidth: 5.5,
        markerHeight: 5.5,
        orient: 'auto',
      });
      marker.appendChild(svgEl('path', {
        d: 'M 0 0 L 10 5 L 0 10 z',
        fill: agentColor(sender),
      }));
      defs.appendChild(marker);
    }
    svg.appendChild(defs);
    for (var e = 0; e < edges.length; e++) {
      var edge = edges[e];
      var p1 = pos[edge.from], p2 = pos[edge.to];
      if (!p1 || !p2) continue;   // an edge endpoint not in the roster — skip
      var w = (typeof edge.count === 'number' ? edge.count : (edge.weight || 1));
      var hot = pairs[edge.from + '|' + edge.to] === true;
      var ep = graphEdgePoints(p1, p2);
      var line = svgEl('line', {
        x1: ep.x1, y1: ep.y1, x2: ep.x2, y2: ep.y2,
        'stroke-width': graphEdgeWidth(w),
      });
      line.setAttribute('class', 'tc-edge' + (hot ? ' is-active' : ''));
      line.style.stroke = agentColor(edge.from);
      line.setAttribute('marker-end', 'url(#' + agentMarkerId(edge.from) + ')');
      var title = svgEl('title');
      title.textContent = (edge.from || '?') + ' -> ' + (edge.to || '?') + ', count ' + w;
      line.appendChild(title);
      svg.appendChild(line);
    }
    canvas.appendChild(svg);

    // HTML nodes layer.
    var nodes = el('div', 'tc-graph-nodes');
    for (var i = 0; i < agents.length; i++) {
      (function (a) {
        var p = pos[a.name];
        var st = (a.health || {}).state;
        var node = el('div', 'tc-node');
        node.style.left = p.x + 'px';
        node.style.top = p.y + 'px';
        node.appendChild(avatarOrDot(a, 'tc-node-avatar', 'tc-node-dot'));
        node.appendChild(el('span', 'tc-node-pill', a.name));
        on(node, 'click', function () { openAgent(a.name); });
        nodes.appendChild(node);
      })(agents[i]);
    }
    canvas.appendChild(nodes);
    return canvas;
  }

  // A thread row (clickable -> Sessions). kind chip + status chip + subject +
  // participants + age.
  function threadRow(t) {
    var row = el('div', 'tc-thread-row');
    var top = el('div', 'tc-thread-row-head');
    top.appendChild(kindChip(t.opener_kind || t.kind));
    top.appendChild(el('span', 'tc-spacer'));
    var vi = threadChip(t);
    if (vi) top.appendChild(titled(el('span', 'tc-chip ' + vi.cls, vi.label), vi.desc));
    row.appendChild(top);
    row.appendChild(el('div', 'tc-thread-subject', t.subject || t.request_id || ''));
    var bot = el('div', 'tc-thread-meta');
    bot.appendChild(el('span', 'tc-thread-parts', threadParts(t)));
    bot.appendChild(el('span', 'tc-spacer'));
    bot.appendChild(ageEl('tc-thread-age', t));
    row.appendChild(bot);
    on(row, 'click', function () { openThread(t.request_id, t.question_id); });  // this row's asker (#1145)
    return row;
  }
  // "a ⇄ b" from the thread's two fixed endpoints. opener_peer may be absent
  // (single-party / broadcast) — then show just the opener, never a blank side.
  function threadParts(t) {
    var a = t.opener || '';
    return a + (t.opener_peer ? ' ⇄ ' + t.opener_peer : '');
  }

  // ------------------------------------------------------------ VIEW 3: attention
  function renderAttention(main, root) {
    var wrap = el('div', 'tc-attention');

    var header = viewHead('Human attention queue',
      'Ranked human-needed queue — escalations, gate holds, stuck agents, dead letters');
    header.appendChild(el('div', 'tc-spacer'));

    var items = (attentionData && attentionData.items) || [];
    var errs = (attentionData && isArray(attentionData.errors)) ? attentionData.errors : [];
    var fresh = attentionFresh();   // false when null, error-as-data, or aged-out stale
    var stale = !!attentionData && !errs.length && !fresh;   // aged-out last-known, no errors
    // Build round (#273): active_count (pre-grouping) is the true "N open"
    // figure - the displayed row count (`count`/items.length) undercounts
    // once dead-letter grouping collapses several old messages into one row.
    var count = attentionData && typeof attentionData.active_count === 'number'
      ? attentionData.active_count
      : (attentionData && typeof attentionData.count === 'number' ? attentionData.count : items.length);
    // Never assert a current "N open" from an untrustworthy payload: error-as-data is
    // "status unknown"; a STALE payload is qualified — "status stale" when empty, or
    // "N open · stale" when we're showing last-known cards. Only a FRESH payload claims
    // an unqualified "N open".
    var countLabel = errs.length ? 'status unknown'
      : stale ? (items.length ? (count + ' open · stale') : 'status stale')
      : (count + ' open');
    header.appendChild(el('span', 'tc-attn-count', countLabel));
    wrap.appendChild(header);

    if (!attentionData) {
      wrap.appendChild(el('p', 'tc-recent-empty', 'Loading attention queue…'));
    } else if (errs.length) {
      // Collection failed (codex P1): the queue could NOT be built, so don't claim
      // "All clear" — say plainly that the list is unavailable right now.
      wrap.appendChild(attentionError(errs));
    } else if (!items.length) {
      // Fresh + empty is a genuine all-clear; STALE + empty must NOT claim "All clear"
      // — the topbar verdict already gates on staleness and this view must match it.
      wrap.appendChild(fresh ? attentionEmpty() : attentionStale());
    } else {
      // Non-empty: preserve the last-known cards, but if the feed is STALE, qualify them
      // as last-known/out-of-date (codex r5b P1 — don't present obsolete items as current
      // authority, and don't show an unqualified "N open").
      if (stale) wrap.appendChild(attentionStaleBanner());
      var list = el('div', 'tc-attn-list');
      var cards = items.map(function (item) { return list.appendChild(attentionCard(item)); });
      var first = cards.filter(function (c, i) { return items[i].source === 'escalation' && !items[i].notice; })[0];
      if (attentionData.summary_line) {
        var top = el(first ? 'button' : 'p', first ? 'tc-btn' : 'tc-recent-empty',
          attentionData.summary_line + (first ? ' Go to the first question.' : ''));
        if (first) on(top, 'click', function () { first.scrollIntoView(); });
        wrap.appendChild(top);
      }
      wrap.appendChild(list);
    }
    answerOrphans(wrap, items);
    main.appendChild(wrap);
  }

  function attentionCard(item) {
    var card = el('div', 'tc-attn-card');
    // Severity left bar: CSS reads --sev-color for the inset shadow.
    card.style.setProperty('--sev-color', 'var(--' + (SEV_COLOR[item.severity] || 'gray') + ')');

    // Body block. Source tag + severity chip carry the RAW source/severity key;
    // the CSS .src-<source> / .sev-<level> rules own the color.
    var body = el('div', 'tc-attn-body');
    var tagRow = el('div', 'tc-attn-tagrow');
    tagRow.appendChild(titled(el('span', 'tc-src src-' + item.source, item.source_label || (item.source || '').toUpperCase()), SRC_DESC[item.source]));
    tagRow.appendChild(titled(el('span', 'tc-chip sev-' + item.severity, SEV_LABEL[item.severity] || (item.severity || '').toUpperCase()), SEV_DESC[item.severity]));
    tagRow.appendChild(el('span', 'tc-spacer'));
    // F8 (build round #273, fix round 1): the same riskCard-style branch -
    // an item flagged age_unknown must read as "age unknown", both at first
    // render AND on the 1 Hz ticker (ageEl's noHb sets a DOM attribute
    // updateAges() re-checks every tick, so this holds up over time too).
    tagRow.appendChild(item.age_unknown
      ? ageEl('tc-attn-age', item, { noHb: true, nullText: 'age unknown' })
      : ageEl('tc-attn-age', item, { suffix: ' ago' }));
    body.appendChild(tagRow);
    body.appendChild(el('div', 'tc-attn-title', item.title || ''));
    var detailRow = el('div', 'tc-attn-detailrow');
    if (item.agent) detailRow.appendChild(el('span', 'tc-attn-agent', item.agent));
    detailRow.appendChild(el('span', 'tc-attn-detail', item.detail || ''));
    body.appendChild(detailRow);
    // Build round (#273): a CONTEXT label only - never a reason this HOLD was
    // moved, demoted, or uncounted (it never is). See docs/DESIGN-attention-
    // history.md §1/§2.
    if (item.supervisor_state) {
      body.appendChild(el('div', 'tc-attn-detail tc-attn-supervisor-state', item.supervisor_state));
    }
    // Dead-letter grouping is WEB-DISPLAY-ONLY (build round #273, fix round
    // 1): an explicit typed `group` marker, never a string sharing the id/
    // dedupe_key namespace. Still active, counted, full-severity - grouping
    // only compresses the display. F5/F6: each member/command line renders
    // on its own, full ids and complete commands, never joined/truncated.
    var group = item.group;
    if (group && group.kind === 'dead_letter_group') {
      var groupNote = group.member_count + ' old failed messages from ' +
        (group.agent || 'this agent') +
        (group.more_count ? ' (' + group.more_count + ' more not shown)' : '');
      body.appendChild(el('div', 'tc-attn-detail tc-attn-group', groupNote));
      (Array.isArray(group.members) ? group.members : []).forEach(function (m) {
        body.appendChild(el('code', 'tc-attn-detail tc-attn-cli',
          'item_id: ' + m.item_id + ' · message_id: ' + m.message_id));
      });
      // Scope cut (fix round 3, withdraws fix round 2's F10 --root
      // approach): the project folder is PROSE, its own line above the
      // commands - it may ellipsize at the bound; the commands themselves
      // never take --root and are never truncated.
      if (group.project_folder_line) {
        body.appendChild(el('div', 'tc-attn-detail', group.project_folder_line));
      }
      (Array.isArray(group.cli_instructions) ? group.cli_instructions : []).forEach(function (line) {
        body.appendChild(el('code', 'tc-attn-detail tc-attn-cli', line));
      });
    } else if (group && group.kind === 'dead_letter_overflow') {
      body.appendChild(el('div', 'tc-attn-detail tc-attn-group',
        group.member_count + ' old failed messages across ' +
        group.agent_count + ' more agents, active and counted but not shown as individual groups'));
      if (group.project_folder_line) {
        body.appendChild(el('div', 'tc-attn-detail', group.project_folder_line));
      }
      (Array.isArray(group.cli_instructions) ? group.cli_instructions : []).forEach(function (line) {
        body.appendChild(el('code', 'tc-attn-detail tc-attn-cli', line));
      });
    }
    if (item.recommendation && !(actionSession.enabled && item.answerable)) {
      body.appendChild(el('div', 'tc-attn-detail', item.recommendation));
    }
    var restartRequest = item.restart_request;
    if (restartRequest && typeof restartRequest === 'object'
        && restartRequest.state === 'blocked_by_process_tree_hold'
        && restartRequest.pending_progress === false) {
      var blockedRestartText =
        'A restart request is blocked by this refusal and is not pending progress.';
      if (typeof item.recommendation !== 'string'
          || !item.recommendation.includes(blockedRestartText)) {
        body.appendChild(el(
          'div', 'tc-attn-detail tc-attn-restart', blockedRestartText));
      }
    }
    if (item.configured_launch && Array.isArray(item.configured_launch.argv)) {
      body.appendChild(el('div', 'tc-attn-detail', 'Configured detached launch'));
      var launchArgv = el(
        'code', 'tc-attn-detail', JSON.stringify(item.configured_launch.argv));
      launchArgv.setAttribute('aria-label', 'Configured detached launch argv');
      body.appendChild(launchArgv);
      if (item.configured_launch.cwd) {
        body.appendChild(el(
          'div', 'tc-attn-detail', 'Working directory: ' + item.configured_launch.cwd));
      }
      if (item.configured_launch.environment) {
        body.appendChild(el(
          'code', 'tc-attn-detail',
          'Launch environment guidance (child value not verified): ' +
            JSON.stringify(item.configured_launch.environment)));
      }
      if (item.configured_launch.environment_note) {
        body.appendChild(el(
          'div', 'tc-attn-detail', item.configured_launch.environment_note));
      }
    } else if (item.configured_launch_unavailable) {
      body.appendChild(el(
        'div', 'tc-attn-detail',
        'Configured detached launch unavailable: ' + item.configured_launch_unavailable));
    }
    if (Array.isArray(item.operator_argv)) {
      var remedyArgv = el(
        'code', 'tc-attn-detail', JSON.stringify(item.operator_argv));
      remedyArgv.setAttribute('aria-label', 'Currently admitted remedy argv');
      body.appendChild(remedyArgv);
    }
    if (item.operator_command) {
      var command = el('code', 'tc-attn-detail', item.operator_command);
      command.setAttribute('aria-label', 'Operator command');
      body.appendChild(command);
    }
    if (actionSession.enabled && item.answerable) {
      body.appendChild(attentionAnswerComposer(item));
    }
    card.appendChild(body);

    // Right block: action buttons. Disposition actions render
    // DISABLED with a CLI hint; only Inspect works (client navigation).
    var right = el('div', 'tc-attn-actions');
    var actions = attentionActions(item);
    for (var i = 0; i < actions.length; i++) {
      var act = actions[i];
      if (act.kind === 'inspect') {
        var ib = el('button', 'tc-btn', act.label);
        (function (agent) {
          on(ib, 'click', function () { if (agent) openAgent(agent); });
        })(item.agent);
        if (!item.agent) ib.disabled = true;
        right.appendChild(ib);
      } else {
        var b = el('button', 'tc-btn ' + (act.primary ? 'tc-btn-primary' : ''), act.label);
        b.disabled = true;
        b.setAttribute('title', 'run via the agenttalk CLI');
        right.appendChild(b);
      }
    }
    card.appendChild(right);
    return card;
  }

  function answerDraftNotice(box, requestId, questionId) {
    Object.keys(answerComposerState).forEach(function (oldId) {
      if (oldId < questionId && answerDraftRequests[oldId] === requestId && answerComposerState[oldId] &&
          !answerQuestionOpen(oldId)) {
        if (answerErrors[oldId]) box.appendChild(el('div', 'tc-attn-detail', answerErrors[oldId]));
        box.appendChild(el('div', 'tc-attn-detail', 'Written for an earlier question (copy or discard): ' + answerComposerState[oldId]));
        answerDiscardButton(box, oldId);
      }
    });
  }

  // #1256: a draft is "earlier" only when its question is open in neither feed that can hold it, the Attention queue
  // and the Lead chat's decisions, and BOTH are complete: loaded, and the Attention queue without errors, the Lead
  // chat without a failed read (its "lead_unavailable" only says the lead is offline; its decisions were read). A
  // missing card in this view is no proof. While a feed is unknown the draft counts as open: it is kept on its own
  // card and never offered for discarding.
  function answerQuestionOpen(questionId) {
    var attention = attentionData && isArray(attentionData.items) &&
      !(isArray(attentionData.errors) && attentionData.errors.length) ? attentionData.items : null;
    var decisions = leadChatData && isArray(leadChatData.pending_decisions) &&
      (!leadChatData.error || leadChatData.error === 'lead_unavailable') ? leadChatData.pending_decisions : null;
    if (!attention || !decisions) return true;
    return attention.some(function (item) { return (item.answer_escalation || {}).question_id === questionId; }) ||
      decisions.some(function (item) { return item.question_id === questionId; });
  }

  function answerOrphans(box, items) {
    ((intentsData && intentsData.items) || []).forEach(function (intent) {
      if (typeof intent.unsent_answer !== 'string') return;
      var refused = el('div', 'tc-attn-card');
      refused.appendChild(el('div', 'tc-attn-title', 'Answer not sent; answer again'));
      refused.appendChild(el('div', 'tc-attn-detail', intent.unsent_answer));
      box.appendChild(refused);
    });
    Object.keys(answerDraftRequests).forEach(function (oldId) {
      var requestId = answerDraftRequests[oldId];
      var visible = items.some(function (item) {
        var action = item.answer_escalation || item;
        var id = action.question_id || '';
        return (action.to_request || action.request_id) === requestId && (id === oldId || id > oldId);
      });
      if (visible || !answerComposerState[oldId] || answerQuestionOpen(oldId)) return;
      var orphan = el('div', 'tc-attn-card');
      orphan.appendChild(el('div', 'tc-attn-title', 'Written for an earlier question'));
      if (answerPrompts[oldId]) orphan.appendChild(el('div', 'tc-attn-question-text', answerPrompts[oldId]));
      orphan.appendChild(el('div', 'tc-attn-detail', answerComposerState[oldId]));
      if (answerErrors[oldId]) orphan.appendChild(el('div', 'tc-attn-detail', answerErrors[oldId]));
      answerDiscardButton(orphan, oldId);
      box.appendChild(orphan);
    });
  }

  // #1256: a card missing from both lists is no proof that its question is closed (the card was put off, another
  // agent became the operator's contact). The text stays shown for copying, and the first Discard only asks again.
  var answerDiscardAsked = {};        // question id -> the page asked once more
  function answerDiscardButton(box, oldId) {
    if (!answerDiscardAsked[oldId]) {
      var discard = el('button', 'tc-btn', 'Discard earlier draft');
      on(discard, 'click', function () { answerDiscardAsked[oldId] = true; renderActiveView(); });
      box.appendChild(discard);
      return;
    }
    box.appendChild(el('div', 'tc-attn-detail', 'This question may still be open. Discard the text?'));
    var yes = el('button', 'tc-btn', 'Discard the text');
    on(yes, 'click', function () {
      delete answerComposerState[oldId]; delete answerDraftRequests[oldId];
      delete answerPrompts[oldId]; delete answerErrors[oldId]; delete answerDiscardAsked[oldId];
      renderActiveView();
    });
    var keep = el('button', 'tc-btn', 'Keep it');
    on(keep, 'click', function () { delete answerDiscardAsked[oldId]; renderActiveView(); });
    box.appendChild(yes);
    box.appendChild(keep);
  }

  function answerQueueError(questionId) {
    var id = queuedAnswers[questionId];
    var items = (intentsData && intentsData.items) || [];
    for (var i = 0; i < items.length; i++) {
      if (id && items[i].intent_id === id && (items[i].state === 'denied' || items[i].state === 'failed')) {
        delete queuedAnswers[questionId];
        answerErrors[questionId] = items[i].error || 'This question changed; refresh the card.';
      } else if (id && items[i].intent_id === id && items[i].state === 'applied') {
        delete queuedAnswers[questionId];
        delete answerComposerState[questionId];
        delete answerDraftRequests[questionId];
        delete answerPrompts[questionId];
        delete answerErrors[questionId];
      }
    }
    return answerErrors[questionId] || '';
  }

  function attentionAnswerComposer(item) {
    var action = item.answer_escalation || {};
    var toRequest = action.to_request || '';
    var questionId = action.question_id || '';
    var box = el('div', 'tc-attn-answer');
    var meta = el('div', 'tc-attn-answer-meta');
    var requester = action.requester || '';
    if (requester) meta.appendChild(el('span', 'tc-attn-agent', 'requester ' + requester));
    var priority = item.priority && item.priority !== 'unknown' ? item.priority : '';
    if (priority) meta.appendChild(el('span', 'tc-chip', 'priority ' + priority));
    var recommendation = item.recommendation || '';
    if (recommendation) meta.appendChild(el('span', 'tc-attn-detail', recommendation));
    box.appendChild(meta);
    if (item.prompt_excerpt) {
      var prompt = el('div', 'tc-attn-question');
      prompt.appendChild(el('div', 'tc-attn-question-label', 'Question'));
      prompt.appendChild(el('div', 'tc-attn-question-text', item.prompt_excerpt));
      box.appendChild(prompt);
    }
    var opts = item.options || [];
    if (opts.length) {
      var optWrap = el('div', 'tc-attn-options');
      for (var i = 0; i < opts.length; i++) optWrap.appendChild(el('span', 'tc-chip', opts[i]));
      box.appendChild(optWrap);
    }
    var form = el('div', 'tc-attn-answer-form');
    answerDraftNotice(form, toRequest, questionId);
    var error = answerQueueError(questionId);
    if (error) form.appendChild(el('div', 'tc-attn-detail', error));
    var textarea = document.createElement('textarea');
    textarea.rows = 3;
    textarea.placeholder = 'Write the operator answer';
    var send = el('button', 'tc-btn tc-btn-primary', queuedAnswers[questionId] ? 'Queued' : 'Queue answer');
    if (questionId && Object.prototype.hasOwnProperty.call(answerComposerState, questionId)) {
      textarea.value = answerComposerState[questionId];
    }
    function updateAnswerButton() {
      send.disabled = !toRequest || !questionId || !item.prompt_excerpt || queuedAnswers[questionId] || actionSession.pending || !textarea.value.trim();
    }
    on(textarea, 'input', function () {
      if (questionId) { answerComposerState[questionId] = textarea.value; answerDraftRequests[questionId] = toRequest; answerPrompts[questionId] = item.prompt_excerpt; }
      updateAnswerButton();
    });
    on(send, 'click', function () {
      var body = textarea.value.trim();
      if (!body || !toRequest || !questionId || !item.prompt_excerpt) return;
      postIntent({ kind: 'answer_escalation', payload: { to_request: toRequest, question_id: questionId, body: body } },
        false, function (response) {
          queuedAnswers[questionId] = response && response.intent_id || true;
          delete answerErrors[questionId];
          fetchAttention();
        }, function (message) { answerErrors[questionId] = message; });
      send.disabled = true;
    });
    updateAnswerButton();
    form.appendChild(textarea);
    form.appendChild(send);
    box.appendChild(form);
    return box;
  }

  // Action set per source (read-only release: disposition actions disabled).
  function attentionActions(item) {
    // F1 (build round #273, fix round 1): an aggregate card (a dead-letter
    // group or the overflow row) stands for several raw items at once - a
    // local defer/Later here would act as a disposition of every member it
    // represents, not just the one id it carries. CLI instructions only.
    if (item.group) return [];
    switch (item.source) {
      case 'escalation':
        return [{ label: 'Answer', primary: true }, { label: 'Reassign' }, { label: 'Defer' }];
      case 'gate':
        return [{ label: 'View evidence', primary: true }, { label: 'Defer' }];
      case 'stuck':
        return [{ label: 'Restart with context', primary: true }, { label: 'Inspect', kind: 'inspect' }];
      case 'deadletter':
        return [{ label: 'Inspect', kind: 'inspect' }, { label: 'Requeue' }, { label: 'Resolve', primary: true }];
      case 'supervisor':
        return [{ label: 'Arm', primary: true }, { label: 'Dismiss' }];
      default:
        return [{ label: 'Inspect', kind: 'inspect' }];
    }
  }

  function attentionEmpty() {
    var card = el('div', 'tc-empty');
    var badge = el('div', 'tc-empty-badge');
    badge.appendChild(checkIcon());
    card.appendChild(badge);
    card.appendChild(el('div', 'tc-empty-title', 'All clear'));
    card.appendChild(el('div', 'tc-empty-text', 'Nothing is waiting on you right now.'));
    return card;
  }

  // Slim banner above a NON-empty but STALE queue: the cards are last-known and may already
  // be resolved, so they must not read as current authority (codex r5b P1).
  function attentionStaleBanner() {
    var b = el('div', 'tc-attn-stale-banner');
    b.appendChild(el('span', null,
      'Showing the last-known queue — the feed is out of date, so these may already be resolved. Reconnecting…'));
    return b;
  }

  // Shown when the attention payload is STALE (aged-out, no errors): last-good data may
  // be out of date, so this is NOT a confirmed "All clear" either (same trust contract).
  function attentionStale() {
    var card = el('div', 'tc-empty is-error');
    card.appendChild(el('div', 'tc-empty-title', 'Queue status is out of date'));
    card.appendChild(el('div', 'tc-empty-text',
      'The last update from the bus is stale, so this may not be current — reconnecting…'));
    return card;
  }

  // Shown when /api/attention returns an error-as-data payload (200 with errors): the
  // queue couldn't be built, so this is NOT an all-clear — no green check (codex P1).
  function attentionError(errs) {
    var card = el('div', 'tc-empty is-error');
    card.appendChild(el('div', 'tc-empty-title', 'Can’t read the human queue right now'));
    card.appendChild(el('div', 'tc-empty-text',
      'The dashboard hit an error building this list, so it can’t tell you what’s waiting. '
      + 'This is a dashboard problem, not an all-clear. (' + (errs || []).join('; ') + ')'));
    return card;
  }

  // ------------------------------------------------------------ VIEW 3b: gates
  // Gate & Evidence Wall, read side (docs/PROPOSAL-console-client-sellability.md
  // #1). Wire contract: /api/gates -> {verdict, required_gates, gates: [{name,
  // status, severity, scope, blocks, reason, updated_at, updated_by, evidence,
  // waiver}], count, errors?}.
  var GATE_STATUS_LABEL = nullMap({
    green: 'GREEN', red: 'RED', waived: 'WAIVED', unknown: 'UNKNOWN', skipped: 'SKIPPED',
    waived_expired: 'WAIVED (EXPIRED)',
  });
  // A waiver that no longer covers the gate (gates._gate_verdict: status stays
  // "waived" but reason="waiver expired or invalid") must NOT read as the
  // calm purple "WAIVED" state (review rq-a7038d8175f2 finding 2). PR #129
  // connector finding: `blocks` alone under-detects this - _gate_verdict
  // only sets blocks=true for severity=blocker; an expired warn/info waiver
  // stays blocks=false. The server now derives `waiver_expired`
  // severity-independently; prefer it, with `blocks` as a fallback for an
  // older payload shape.
  function gateWaiverExpired(gate) {
    return 'waiver_expired' in gate ? gate.waiver_expired : gate.blocks;
  }

  function gateVisualState(gate) {
    if (gate.status === 'waived' && gateWaiverExpired(gate)) return 'waived_expired';
    // PR #129 connector round-2 finding (P1, console.js:2281): a missing
    // required gate is status=unknown/blocks=true, and a skipped blocker
    // is status=skipped/blocks=true - both used to render with the neutral
    // gray unknown/skipped color, understating a real HOLD contributor.
    // Anything still blocking (and not already red or the waived-expired
    // case above) reuses the existing danger-red treatment.
    if (gate.blocks && gate.status !== 'red') return 'red';
    return gate.status || 'unknown';
  }

  // PR #129 connector round-5 (reviewer-3 F-3 + connector P2, console.js:2339):
  // the chip TEXT must come from gate.status, not the visual/class value -
  // gateVisualState forces a blocking unknown/skipped gate into the red
  // CLASS for color, but a "RED" label on it falsely claims a run actually
  // FAILED rather than never ran / was skipped. waived_expired is the one
  // real status+text override (a bare "WAIVED" reads calm once the waiver
  // stopped covering the gate), so it is kept here too.
  function gateStatusLabel(gate) {
    if (gate.status === 'waived' && gateWaiverExpired(gate)) {
      return GATE_STATUS_LABEL.waived_expired;
    }
    return GATE_STATUS_LABEL[gate.status] || (gate.status || '').toUpperCase();
  }

  function renderGates(main, root) {
    var wrap = el('div', 'tc-gates');
    var header = viewHead('Gate & evidence wall',
      'Every gate, by scope — red, green, or waived, with the evidence behind it');
    header.appendChild(el('div', 'tc-spacer'));

    var data = gatesData;
    var errs = (data && isArray(data.errors)) ? data.errors : [];
    if (data && !errs.length) {
      // #711: a GO with no gate assessed is "nothing checked", not a green GO. The server decides
      // (build_gates.nothing_checked); anything but a real true on a GO (missing, a string, a HOLD)
      // shows the verdict as before.
      var nothingChecked = data.verdict === 'GO' && data.nothing_checked === true;  // never over a HOLD
      var verdictChip = el('span', 'tc-chip tc-gate-verdict gate-' +
        (nothingChecked ? 'unknown gate-nothing-checked' : (data.verdict === 'GO' ? 'green' : 'red')),
        nothingChecked ? 'NOTHING CHECKED' : (data.verdict || 'HOLD'));
      if (nothingChecked) titled(verdictChip, 'Nothing checked (0 applicable gates)');
      header.appendChild(verdictChip);
      // How many gates were assessed, as visible text beside the verdict (#711): the server's count
      // (build_gates.count, the same word #733 uses: applicable gates), never a count of rows. A count
      // that is missing or not a finite whole number >= 0 (Infinity and NaN included) shows nothing
      // rather than a made-up number, and NOTHING CHECKED already says it. The server also says whether
      // the count is known (gate_count_known): when the gate state could not be read the one row is a
      // read-error diagnostic, not a gate, so no count is shown; only a real true shows one.
      var gateCount = data.count;
      if (!nothingChecked && data.gate_count_known === true && Number.isInteger(gateCount) && gateCount >= 0) {
        header.appendChild(el('span', 'tc-gate-count',
          gateCount + ' applicable gate' + (gateCount === 1 ? '' : 's')));
      }
      if (!auxPayloadFresh(data)) {
        header.appendChild(titled(
          el('span', 'tc-chip tc-cap-confidence is-stale', 'STALE'),
          'A poll to refresh this view has been failing - this may not reflect the current gate state'));
      }
    }
    wrap.appendChild(header);

    var gatesList = (data && isArray(data.gates)) ? data.gates : [];
    if (!data) {
      wrap.appendChild(el('p', 'tc-recent-empty', 'Loading gates…'));
    } else if (errs.length) {
      wrap.appendChild(genericErrorState(
        'Can’t read gate state right now',
        'The dashboard hit an error building this list. (' + errs.join('; ') + ')'));
    } else if (!gatesList.length) {
      wrap.appendChild(emptyState('No gates recorded',
        'This project has not recorded any assurance gates yet.'));
    } else {
      var list = el('div', 'tc-gate-list');
      for (var i = 0; i < gatesList.length; i++) list.appendChild(gateCard(gatesList[i]));
      wrap.appendChild(list);
    }
    main.appendChild(wrap);
  }

  function gateCard(gate) {
    var visual = gateVisualState(gate);
    var card = el('div', 'tc-card tc-gate-card gate-' + visual);
    var head = el('div', 'tc-gate-head');
    head.appendChild(el('span', 'tc-gate-name', gate.name || ''));
    head.appendChild(titled(el('span', 'tc-chip gate-' + visual,
      gateStatusLabel(gate)),
      gate.blocks ? 'This gate is blocking' : 'Not currently blocking'));
    head.appendChild(el('span', 'tc-gate-scope', gate.scope || 'global'));
    head.appendChild(el('span', 'tc-gate-severity', gate.severity || ''));
    card.appendChild(head);

    if (gate.reason) card.appendChild(el('div', 'tc-gate-reason', gate.reason));

    if (gate.waiver) {
      var w = gate.waiver;
      var expired = visual === 'waived_expired';
      var waiverBox = el('div', 'tc-gate-waiver' + (expired ? ' is-expired' : ''));
      // PR #129 connector round-2 finding (console.js:2336): the API
      // intentionally sends waiver_expired=true with blocks=false for an
      // expired ADVISORY (warn/info) waiver - the unconditional "— blocking"
      // suffix contradicted the chip tooltip right next to it ("not
      // currently blocking"). Only say "blocking" when it actually is.
      waiverBox.appendChild(el('div', 'tc-gate-waiver-title',
        expired ? ('Waiver expired' + (gate.blocks ? ' — blocking' : '')) : 'Waived'));
      waiverBox.appendChild(el('div', 'tc-gate-waiver-line',
        (w.operator ? w.operator + ' — ' : '') + (w.reason || '')));
      if (w.expires) waiverBox.appendChild(el('div', 'tc-gate-waiver-line', 'Expires ' + w.expires));
      card.appendChild(waiverBox);
    }

    var evidence = isArray(gate.evidence) ? gate.evidence : [];
    // F-3 (review rq-1a23fd25053d): the truncation notice must render even
    // when EVERY entry was lost (evidence.length === 0 but
    // evidence_truncated > 0) - it used to sit inside `if (evidence.length)`
    // and so could never appear in exactly that case.
    if (evidence.length || gate.evidence_truncated) {
      var evBox = el('div', 'tc-gate-evidence');
      if (evidence.length) evBox.appendChild(el('div', 'tc-gate-evidence-title', 'Evidence'));
      for (var i = 0; i < evidence.length; i++) {
        var e = evidence[i];
        var line = (e.source || 'evidence') + (e.by ? ' by ' + e.by : '') + (e.at ? ' at ' + e.at : '');
        var row = el('div', 'tc-gate-evidence-row', line);
        evBox.appendChild(row);
        if (isArray(e.refs) && e.refs.length) {
          var refsLine = e.refs.join(', ');
          if (e.refs_truncated) {
            refsLine += ' (+' + e.refs_truncated + ' more ref' +
              (e.refs_truncated === 1 ? '' : 's') + ' not shown)';
          }
          evBox.appendChild(el('div', 'tc-gate-evidence-refs', refsLine));
        }
        // PR #129 connector finding: the API forwards every OTHER
        // evidence_details field too (coverage_percent, pr_url, ...) - this
        // used to only ever render source/by/at/refs, hiding the actual
        // proof a gate relied on even though it was present in the payload.
        var extraKeys = Object.keys(e).filter(function (k) {
          return k !== 'source' && k !== 'refs' && k !== 'at' && k !== 'by' &&
            k !== 'refs_truncated';
        }).sort();
        for (var j = 0; j < extraKeys.length; j++) {
          var k = extraKeys[j];
          evBox.appendChild(el('div', 'tc-gate-evidence-row', k + ': ' + e[k]));
        }
      }
      if (gate.evidence_truncated) {
        evBox.appendChild(el('div', 'tc-gate-evidence-refs',
          gate.evidence_truncated + ' older evidence entr' +
          (gate.evidence_truncated === 1 ? 'y' : 'ies') + ' not shown.'));
      }
      card.appendChild(evBox);
    }
    if (gate.updated_at) {
      card.appendChild(el('div', 'tc-gate-updated',
        'Updated ' + gate.updated_at + (gate.updated_by ? ' by ' + gate.updated_by : '')));
    }
    return card;
  }

  // ------------------------------------------------------------ VIEW 3c: risk register
  // Risk Register relabel (docs/PROPOSAL-console-client-sellability.md #6): the
  // SAME ranked queue /api/attention shows, resorted by severity/age and given
  // client-legible category labels + an owner column. Reuses the .tc-attn-*
  // card layout/CSS wholesale — this IS the human queue, relabeled, not a new
  // visual language.
  function renderRiskRegister(main, root) {
    var wrap = el('div', 'tc-attention tc-risk-register');
    var header = viewHead('Risk register',
      'Open risks — severity, age, and owner, sorted the way a risk log is sorted');
    header.appendChild(el('div', 'tc-spacer'));

    var data = riskRegisterData;
    var errs = (data && isArray(data.errors)) ? data.errors : [];
    var items = (data && isArray(data.items)) ? data.items : [];
    var count = data && typeof data.count === 'number' ? data.count : items.length;
    var truncatedCount = data && typeof data.truncated === 'number' ? data.truncated : 0;
    var partial = !!(data && data.partial);
    // PR #129 connector round-2 finding (console.js:2399): the API's
    // `count` is only how many items are RETURNED after the cap; the true
    // open total is count + truncated (e.g. 700 open, 500 shown, 200 more).
    // Labeling only `count` as "open" understated the real number.
    var totalOpen = count + truncatedCount;
    var countLabel = totalOpen + ' open' + (partial ? ' · incomplete' : '') +
      (truncatedCount ? ' (showing ' + count + ')' : '');
    header.appendChild(el('span', 'tc-attn-count', errs.length ? 'status unknown' : countLabel));
    if (data && !errs.length && !auxPayloadFresh(data)) {
      header.appendChild(titled(
        el('span', 'tc-chip tc-cap-confidence is-stale', 'STALE'),
        'A poll to refresh this view has been failing - this may not reflect the current risk register'));
    }
    wrap.appendChild(header);

    if (!data) {
      wrap.appendChild(el('p', 'tc-recent-empty', 'Loading risk register…'));
    } else if (errs.length) {
      wrap.appendChild(genericErrorState(
        'Can’t read the risk register right now',
        'The dashboard hit an error building this list. (' + errs.join('; ') + ')'));
    } else {
      // B-1 (review rq-093f956dd595): a register whose contract is "each
      // open item" must say so out loud when it could NOT enumerate
      // everything - showing the items it DID get without this banner would
      // read as a confident, complete list, indistinguishable from a
      // genuine all-clear.
      if (partial) wrap.appendChild(riskRegisterPartialBanner(data));
      if (!items.length) {
        wrap.appendChild(partial
          ? genericErrorState('Risk register is incomplete',
              'No risks could be read from the sources below - this is NOT a confirmed all-clear.')
          : emptyState('No open risks', 'Nothing is waiting on you right now.'));
      } else {
        var list = el('div', 'tc-attn-list');
        for (var i = 0; i < items.length; i++) list.appendChild(riskCard(items[i]));
        wrap.appendChild(list);
        if (typeof data.truncated === 'number' && data.truncated > 0) {
          wrap.appendChild(el('p', 'tc-recent-empty',
            data.truncated + ' more open risk(s) not shown (list capped).'));
        }
      }
    }
    main.appendChild(wrap);
  }

  // "Some of this list could not be read" banner - distinct from
  // attentionError/genericErrorState because the register is NOT empty here;
  // it's a confirmed-incomplete list, not a confirmed-failed one.
  function riskRegisterPartialBanner(data) {
    var sources = isArray(data.degraded_sources) ? data.degraded_sources : [];
    var b = el('div', 'tc-attn-stale-banner');
    b.appendChild(el('span', null,
      'This list is INCOMPLETE - some sources could not be read, so open risks may be missing.'
      + (sources.length ? ' (' + sources.join('; ') + ')' : '')));
    return b;
  }

  function riskCard(item) {
    var card = el('div', 'tc-attn-card');
    card.style.setProperty('--sev-color', 'var(--' + (SEV_COLOR[item.severity] || 'gray') + ')');

    var body = el('div', 'tc-attn-body');
    var tagRow = el('div', 'tc-attn-tagrow');
    tagRow.appendChild(el('span', 'tc-src src-' + item.category, item.category_label || 'Other'));
    tagRow.appendChild(titled(el('span', 'tc-chip sev-' + item.severity,
      SEV_LABEL[item.severity] || (item.severity || '').toUpperCase()), SEV_DESC[item.severity]));
    tagRow.appendChild(el('span', 'tc-spacer'));
    // L-2: an item flagged age_unknown must read as "age unknown", never as
    // "0s ago" (which looks freshly-created, the opposite of the truth).
    tagRow.appendChild(item.age_unknown
      ? ageEl('tc-attn-age', item, { noHb: true, nullText: 'age unknown' })
      : ageEl('tc-attn-age', item, { suffix: ' ago' }));
    body.appendChild(tagRow);
    body.appendChild(el('div', 'tc-attn-title', item.title || ''));
    var detailRow = el('div', 'tc-attn-detailrow');
    if (item.owner) detailRow.appendChild(el('span', 'tc-attn-agent', item.owner));
    detailRow.appendChild(el('span', 'tc-attn-detail', item.detail || ''));
    body.appendChild(detailRow);
    card.appendChild(body);
    return card;
  }

  // ------------------------------------------------------------ VIEW 3d: ownership
  // Ownership & Accountability Map (docs/PROPOSAL-console-client-sellability.md
  // #7): the full domain registry, not just the thin per-agent slice on the
  // agent detail card.
  function renderOwnership(main, root) {
    var wrap = el('div', 'tc-ownership');
    var header = viewHead('Ownership & accountability map',
      'Which agent or team owns which part of the codebase, and where shared sign-off is required');
    header.appendChild(el('div', 'tc-spacer'));

    var data = ownershipData;
    var errs = (data && isArray(data.errors)) ? data.errors : [];
    var domainsList = (data && isArray(data.domains)) ? data.domains : [];
    header.appendChild(el('span', 'tc-attn-count',
      errs.length ? 'status unknown' : domainsList.length + ' domains'));
    wrap.appendChild(header);

    if (!data) {
      wrap.appendChild(el('p', 'tc-recent-empty', 'Loading ownership map…'));
    } else if (errs.length) {
      wrap.appendChild(genericErrorState(
        'Can’t read the ownership registry right now',
        'The dashboard hit an error reading it. (' + errs.join('; ') + ')'));
    } else if (!domainsList.length) {
      wrap.appendChild(emptyState('No domains declared',
        'This project has not declared any domain ownership yet.'));
    } else {
      var list = el('div', 'tc-domain-list');
      for (var i = 0; i < domainsList.length; i++) list.appendChild(domainCard(domainsList[i]));
      wrap.appendChild(list);
    }

    var sharedList = (data && isArray(data.shared_paths)) ? data.shared_paths : [];
    if (sharedList.length) {
      wrap.appendChild(el('h2', 'tc-h2', 'Shared paths requiring sign-off'));
      var sharedBox = el('div', 'tc-domain-list');
      for (var j = 0; j < sharedList.length; j++) sharedBox.appendChild(sharedPathCard(sharedList[j]));
      wrap.appendChild(sharedBox);
    }
    main.appendChild(wrap);
  }

  function domainCard(d) {
    var card = el('div', 'tc-card tc-domain-card');
    var head = el('div', 'tc-gate-head');
    head.appendChild(el('span', 'tc-gate-name', d.title || d.id || ''));
    card.appendChild(head);
    if (d.description) card.appendChild(el('div', 'tc-gate-reason', d.description));
    card.appendChild(el('div', 'tc-domain-line', 'Owners: ' + refsetText(d.owners)));
    if (d.reviewers && d.reviewers.length) {
      card.appendChild(el('div', 'tc-domain-line', 'Reviewers: ' + refsetText(d.reviewers)));
    }
    if (d.curators && d.curators.length) {
      card.appendChild(el('div', 'tc-domain-line', 'Curators: ' + refsetText(d.curators)));
    }
    if (d.owned_globs && d.owned_globs.length) {
      card.appendChild(el('div', 'tc-domain-globs', d.owned_globs.join(', ')));
    }
    // PR #129 connector round-2 (web.py:2763 / reviewer-3 F-5): the API now
    // reports when a glob still exceeded the transport cap and was cut - a
    // truncated glob no longer matches its original pattern, so this must
    // not stay a silent, invisible difference.
    if (d.owned_globs_truncated) {
      card.appendChild(el('div', 'tc-gate-reason',
        d.owned_globs_truncated + ' glob(s) exceeded the length limit and were cut - ' +
        'they may no longer match the intended path.'));
    }
    return card;
  }

  function sharedPathCard(s) {
    var card = el('div', 'tc-card tc-domain-card');
    var head = el('div', 'tc-gate-head');
    head.appendChild(el('span', 'tc-gate-name', s.glob || ''));
    head.appendChild(el('span', 'tc-gate-scope', s.category || ''));
    card.appendChild(head);
    card.appendChild(el('div', 'tc-domain-line', 'Requires: ' + (s.requires || '')));
    var approvers = refsetText(s.default_approvers);
    var reviewers = refsetText(s.default_reviewers);
    if (approvers) card.appendChild(el('div', 'tc-domain-line', 'Default approvers: ' + approvers));
    if (reviewers) card.appendChild(el('div', 'tc-domain-line', 'Default reviewers: ' + reviewers));
    if (s.description) card.appendChild(el('div', 'tc-gate-reason', s.description));
    if (s.glob_truncated) {
      card.appendChild(el('div', 'tc-gate-reason',
        'This glob exceeded the length limit and was cut - it may no longer match ' +
        'the intended path.'));
    }
    return card;
  }

  function refsetText(names) {
    return (isArray(names) && names.length) ? names.join(', ') : 'none';
  }

  // Shared error-as-data empty state (§4c/e/d): mirrors attentionError's "this
  // is a dashboard problem, not an all-clear" contract for the new read views.
  function genericErrorState(title, text) {
    var card = el('div', 'tc-empty is-error');
    card.appendChild(el('div', 'tc-empty-title', title));
    card.appendChild(el('div', 'tc-empty-text', text));
    return card;
  }

  // ------------------------------------------------------------ VIEW 4: lead chat
  function renderLeadChat(main, root) {
    var data = leadChatData;
    var wrap = el('div', 'tc-lead-chat');
    var head = el('div', 'tc-view-head');
    var title = el('div');
    title.appendChild(el('h1', 'tc-h1', 'Lead chat'));
    title.appendChild(el('p', 'tc-subtitle', leadChatSubtitle(data, root)));
    head.appendChild(title);
    head.appendChild(el('div', 'tc-spacer'));
    head.appendChild(leadChatStatusChip(data));
    wrap.appendChild(head);

    var layout = el('div', 'tc-lead-layout');
    layout.appendChild(leadChatTranscript(data, root));
    layout.appendChild(leadChatSide(data));
    wrap.appendChild(layout);
    main.appendChild(wrap);
  }

  function leadChatSubtitle(data, root) {
    if (!data) return 'Loading operator to lead channel';
    if (data.operator && data.lead && data.request_id) {
      return data.operator + ' -> ' + data.lead + ' · ' + data.request_id;
    }
    var label = (root && root.label) || data.root || currentRootLabel() || 'root';
    return label + ' · ' + (data.detail || data.error || 'lead chat unavailable');
  }

  function leadChatStatusChip(data) {
    if (!data) return el('span', 'tc-chip status-unknown', 'loading');
    var status = data.status || 'unavailable';
    var cls = 'status-unknown';
    var label = 'unavailable';
    if (status === 'idle') {
      cls = 'status-idle_waiting';
      label = 'lead idle';
    } else if (status === 'live') {
      cls = 'status-working_turn';
      label = 'lead live';
    } else if (data.available) {
      cls = 'status-working_silent';
      label = 'lead available';
    }
    return el('span', 'tc-chip ' + cls, label);
  }

  function leadChatTranscript(data, root) {
    var card = el('div', 'tc-card tc-lead-panel tc-lead-transcript-card');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Direct channel'));
    head.appendChild(el('span', 'tc-spacer'));
    var count = data && isArray(data.messages) ? data.messages.length : 0;
    head.appendChild(el('span', 'tc-chip', count + ' messages'));
    card.appendChild(head);

    var body = el('div', 'tc-lead-transcript-body');
    if (!data) {
      body.appendChild(transcriptEmpty('Loading chat', ''));
    } else if (!isArray(data.messages) || !data.messages.length) {
      body.appendChild(transcriptEmpty('No messages yet', 'Send the first note to the lead.'));
    } else {
      for (var i = 0; i < data.messages.length; i++) {
        body.appendChild(leadChatMessage(data.messages[i], data.operator, root));
      }
    }
    card.appendChild(body);
    card.appendChild(leadChatComposer(data));
    return card;
  }

  function leadChatMessage(m, operator, root) {
    var mine = m.from === operator;
    var row = el('div', 'tc-msg-row tc-lead-msg-row ' + (mine ? 'is-right' : 'is-left'));
    var av;
    if (mine) {
      av = agentAvatar({
        principal: operator || 'operator',
        name: operator || 'operator',
        avatar: root && root.operator && root.operator.avatar,
      }, 'tc-lead-msg-avatar tc-operator-avatar', null, { operator: true, hideStatus: true }) ||
        operatorFallbackAvatar('tc-lead-msg-avatar tc-operator-avatar');
    } else {
      var agents = root && isArray(root.agents) ? root.agents : [];
      var agentObj = null;
      for (var i = 0; i < agents.length; i++) {
        if (agents[i] && agents[i].name === m.from) {
          agentObj = agents[i];
          break;
        }
      }
      av = avatarOrDot(agentObj || { name: m.from }, 'tc-lead-msg-avatar', 'tc-lead-msg-dot');
    }
    var bubble = el('div', 'tc-bubble ' + (mine ? 'is-right' : 'is-left'));
    var bh = el('div', 'tc-bubble-head');
    bh.appendChild(el('span', 'tc-bubble-from', mine ? 'operator' : (m.from || 'lead')));
    bh.appendChild(kindChip(m.kind || 'message'));
    bh.appendChild(el('span', 'tc-spacer'));
    bh.appendChild(ageEl('tc-bubble-age', m));
    bubble.appendChild(bh);
    bubble.appendChild(el('div', 'tc-bubble-body', m.body || ''));
    if (mine) {
      row.appendChild(bubble);
      row.appendChild(av);
    } else {
      row.appendChild(av);
      row.appendChild(bubble);
    }
    return row;
  }

  function leadChatComposer(data) {
    var form = el('div', 'tc-lead-composer');
    var textarea = document.createElement('textarea');
    textarea.rows = 4;
    textarea.placeholder = data && data.available ? 'Message the lead' : 'Lead is unavailable';
    textarea.value = leadChatComposerState.body;
    var send = el('button', 'tc-btn tc-btn-primary', actionSession.pending ? 'Queueing' : 'Send');
    var hint = el('span', 'tc-action-status',
      actionSession.error || leadChatUnavailableText(data));
    function updateButton() {
      send.disabled = !actionSession.enabled || actionSession.pending
        || !(data && data.available) || !textarea.value.trim();
    }
    on(textarea, 'input', function () {
      leadChatComposerState.body = textarea.value;
      updateButton();
    });
    on(send, 'click', function () {
      var body = textarea.value.trim();
      if (!body) return;
      postLeadChat({ body: body }, false, function () {
        leadChatComposerState.body = '';
        fetchLeadChat();
      });
      send.disabled = true;
    });
    updateButton();
    form.appendChild(textarea);
    var footer = el('div', 'tc-action-footer');
    footer.appendChild(hint);
    footer.appendChild(el('span', 'tc-spacer'));
    footer.appendChild(send);
    form.appendChild(footer);
    return form;
  }

  function leadChatUnavailableText(data) {
    if (!actionSession.enabled) return 'actions off';
    if (!data) return 'loading';
    if (data.available) return '';
    return data.detail || data.error || 'lead unavailable';
  }

  function leadChatSide(data) {
    var side = el('div', 'tc-lead-side tc-priority-primary');
    side.appendChild(leadChatDecisionsCard(data));
    var secondary = el('div', 'tc-lead-secondary');
    secondary.appendChild(leadChatLivenessCard(data));
    secondary.appendChild(intentSummaryStrip());
    side.appendChild(responsiveSecondary('Lead status and queued actions', secondary));
    return side;
  }

  function leadChatLivenessCard(data) {
    var card = el('div', 'tc-card tc-lead-status-card');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Lead status'));
    head.appendChild(el('span', 'tc-spacer'));
    head.appendChild(leadChatStatusChip(data));
    card.appendChild(head);
    var rows = el('div', 'tc-lead-status-rows');
    var lead = data && data.lead ? data.lead : 'unresolved';
    rows.appendChild(leadChatStatusRow('Lead', lead));
    var stateValue = data && data.liveness && data.liveness.state
      ? data.liveness.state
      : (data && data.status) || 'unknown';
    rows.appendChild(leadChatStatusRow('State', stateValue));
    if (data && data.liveness && data.liveness.reason) {
      rows.appendChild(leadChatStatusRow('Reason', lastState && !stateFresh()
        ? data.liveness.reason.replace('lead heartbeat is fresh', 'lead heartbeat was fresh') : data.liveness.reason));
    } else if (data && data.detail) {
      rows.appendChild(leadChatStatusRow('Reason', data.detail));
    }
    card.appendChild(rows);
    return card;
  }

  function leadChatStatusRow(k, v) {
    var row = el('div', 'tc-lead-status-row');
    row.appendChild(el('span', 'tc-lead-status-key', k));
    row.appendChild(el('span', 'tc-lead-status-value', v || ''));
    return row;
  }

  function leadChatDecisionsCard(data) {
    var card = el('div', 'tc-card tc-lead-decisions-card');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Pending decisions'));
    head.appendChild(el('span', 'tc-spacer'));
    var items = data && isArray(data.pending_decisions) ? data.pending_decisions : [];
    head.appendChild(el('span', 'tc-chip', items.length + ' open'));
    card.appendChild(head);
    if (!data) {
      card.appendChild(el('p', 'tc-recent-empty', 'Loading decisions...'));
    } else if (!items.length) {
      card.appendChild(el('p', 'tc-recent-empty', 'No lead escalations are waiting.'));
    } else {
      var list = el('div', 'tc-lead-decision-list');
      for (var i = 0; i < items.length; i++) list.appendChild(leadChatDecision(items[i]));
      card.appendChild(list);
    }
    answerOrphans(card, items);
    return card;
  }

  function leadChatDecision(item) {
    var box = el('div', 'tc-lead-decision');
    var top = el('div', 'tc-lead-decision-top');
    top.appendChild(el('span', 'tc-attn-agent', item.sender || 'lead'));
    if (item.priority) top.appendChild(el('span', 'tc-chip', 'priority ' + item.priority));
    top.appendChild(el('span', 'tc-spacer'));
    top.appendChild(ageEl('tc-attn-age', item, { suffix: ' ago' }));
    box.appendChild(top);
    box.appendChild(el('div', 'tc-attn-title', item.decision || item.subject || 'Decision needed'));
    if (item.prompt_excerpt) box.appendChild(el('div', 'tc-attn-question-text', item.prompt_excerpt));
    if (item.recommendation) {
      box.appendChild(el('div', 'tc-attn-detail', item.recommendation));
    }
    box.appendChild(leadChatDecisionForm(item));
    return box;
  }

  function leadChatDecisionForm(item) {
    var toRequest = item.request_id || '';
    var questionId = item.question_id || '';
    var form = el('div', 'tc-lead-decision-form');
    answerDraftNotice(form, toRequest, questionId);
    var error = answerQueueError(questionId);
    if (error) form.appendChild(el('div', 'tc-attn-detail', error));
    var opts = isArray(item.options) ? item.options : [];
    if (opts.length) {
      var optWrap = el('div', 'tc-attn-options');
      for (var i = 0; i < opts.length; i++) {
        (function (label) {
          var b = el('button', 'tc-btn', label);
          on(b, 'click', function () {
            answerComposerState[questionId] = label;
            answerDraftRequests[questionId] = toRequest;
            answerPrompts[questionId] = item.prompt_excerpt;
            renderActiveView();
          });
          optWrap.appendChild(b);
        })(opts[i]);
      }
      form.appendChild(optWrap);
    }
    var textarea = document.createElement('textarea');
    textarea.rows = 3;
    textarea.placeholder = 'Answer the lead';
    if (questionId && Object.prototype.hasOwnProperty.call(answerComposerState, questionId)) {
      textarea.value = answerComposerState[questionId];
    }
    var send = el('button', 'tc-btn tc-btn-primary',
      queuedAnswers[questionId] ? 'Queued' : 'Queue answer');
    function updateAnswerButton() {
      send.disabled = !actionSession.enabled || actionSession.pending
        || queuedAnswers[questionId] || !toRequest || !questionId || !item.prompt_excerpt || !textarea.value.trim();
    }
    on(textarea, 'input', function () {
      if (questionId) { answerComposerState[questionId] = textarea.value; answerDraftRequests[questionId] = toRequest; answerPrompts[questionId] = item.prompt_excerpt; }
      updateAnswerButton();
    });
    on(send, 'click', function () {
      var body = textarea.value.trim();
      if (!body || !toRequest || !questionId || !item.prompt_excerpt) return;
      postLeadChat({ to_request: toRequest, question_id: questionId, body: body }, false, function () {
        delete answerComposerState[questionId];
        delete answerDraftRequests[questionId];
        delete answerPrompts[questionId];
        delete answerErrors[questionId];
        fetchLeadChat();
        fetchAttention();
      }, function (message) { answerErrors[questionId] = message; });
      send.disabled = true;
    });
    updateAnswerButton();
    form.appendChild(textarea);
    form.appendChild(send);
    return form;
  }

  function intentSummaryStrip() {
    intentsShownSig = intentsSignature();
    var card = el('div', 'tc-card tc-intents-card');
    var head = el('div', 'tc-intents-head');
    head.appendChild(el('div', 'tc-card-title', 'Queued writes'));
    head.appendChild(el('span', 'tc-chip', (intentsData && intentsData.target_root_label) || currentRootLabel() || 'root 0'));
    card.appendChild(head);
    var items = (intentsData && intentsData.items) || [];
    if (!items.length) {
      card.appendChild(el('div', 'tc-recent-empty', 'No queued intents.'));
      return card;
    }
    var list = el('div', 'tc-intents-list');
    for (var i = 0; i < Math.min(items.length, 8); i++) {
      var it = items[i];
      var row = el('div', 'tc-intent-row');
      row.appendChild(kindChip(it.kind || 'message'));
      row.appendChild(el('span', 'tc-intent-state state-' + (it.state || 'unknown'), it.state || 'unknown'));
      row.appendChild(el('span', 'tc-intent-id', it.intent_id || ''));
      if (it.queued_stale) row.appendChild(el('span', 'tc-chip status-stuck_suspected', 'stale'));
      if (it.code) row.appendChild(el('span', 'tc-intent-code', it.code));
      if (typeof it.unsent_answer === 'string') {
        row.appendChild(el('div', 'tc-attn-detail', 'Answer not sent; answer again:'));
        row.appendChild(el('div', 'tc-attn-detail', it.unsent_answer));
      }
      list.appendChild(row);
    }
    card.appendChild(list);
    return card;
  }

  // ------------------------------------------------------------ VIEW 5: learning
  function renderLearning(main, root) {
    var data = learningData;
    var wrap = el('div', 'tc-learning');
    var head = viewHead('Learning',
      'Accepted lessons, curation provenance, and wrapper exposure telemetry');
    head.appendChild(el('div', 'tc-spacer'));
    if (data && data.counts) {
      head.appendChild(el('span', 'tc-chip', (data.counts.active || 0) + ' active'));
      head.appendChild(el('span', 'tc-chip', (data.counts.exposures || 0) + ' exposures'));
    }
    wrap.appendChild(head);

    if (!data) {
      wrap.appendChild(el('p', 'tc-recent-empty', 'Loading learning ledger...'));
      main.appendChild(wrap);
      return;
    }
    if (data.error) {
      wrap.appendChild(emptyState('Learning unavailable', data.detail || data.error));
      main.appendChild(wrap);
      return;
    }

    wrap.appendChild(responsiveSecondary('Learning totals', learningSummary(data)));
    var body = el('div', 'tc-learning-layout');
    body.appendChild(learningLessons(data));
    var side = el('div', 'tc-learning-side tc-priority-primary');
    side.appendChild(learningProblemsPanel(data));
    side.appendChild(responsiveSecondary('Recent surfaced lessons', learningExposurePanel(data)));
    body.appendChild(side);
    wrap.appendChild(body);
    main.appendChild(wrap);
  }

  function learningSummary(data) {
    var counts = data.counts || {};
    var grid = el('div', 'tc-learning-stats');
    var defs = [
      ['Active', counts.active || 0],
      ['Proposed', counts.proposed || 0],
      ['Accepted', counts.accepted || 0],
      ['Review due', counts.review_due || 0],
      ['Stale', counts.stale || 0],
    ];
    for (var i = 0; i < defs.length; i++) {
      var tile = el('div', 'tc-card tc-learning-stat');
      tile.appendChild(el('div', 'tc-stat-label', defs[i][0]));
      tile.appendChild(el('div', 'tc-stat-value', defs[i][1]));
      grid.appendChild(tile);
    }
    return grid;
  }

  function learningLessons(data) {
    var card = el('div', 'tc-card tc-learning-lessons');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Accepted lessons'));
    head.appendChild(el('span', 'tc-spacer'));
    var lessons = data.items || data.lessons || [];
    head.appendChild(el('span', 'tc-chip', lessons.length + ' lessons'));
    card.appendChild(head);
    var list = el('div', 'tc-learning-list');
    if (!lessons.length) {
      list.appendChild(transcriptEmpty('No accepted lessons yet',
        'Accepted active lessons will appear here. Proposed or stale lessons are not mixed into this default view.'));
    } else {
      for (var i = 0; i < lessons.length; i++) list.appendChild(learningLessonCard(lessons[i]));
    }
    card.appendChild(list);
    return card;
  }

  function learningLessonCard(item) {
    var card = el('div', 'tc-learning-card');
    var top = el('div', 'tc-learning-card-head');
    top.appendChild(el('span', 'tc-chip status-' + learningStatusClass(item), item.status || 'unknown'));
    if (item.active) top.appendChild(el('span', 'tc-chip status-working_turn', 'active'));
    if (item.review_due) top.appendChild(el('span', 'tc-chip sev-med', 'review due'));
    if (item.hard_stale) top.appendChild(el('span', 'tc-chip sev-high', 'stale'));
    top.appendChild(el('span', 'tc-spacer'));
    top.appendChild(el('span', 'tc-learning-key', (item.domain_id || '-') + '/' + (item.key || '-')));
    card.appendChild(top);
    card.appendChild(el('div', 'tc-learning-trigger', item.trigger || 'Lesson'));
    card.appendChild(el('div', 'tc-learning-body', item.body || ''));
    var meta = el('div', 'tc-learning-meta');
    meta.appendChild(el('span', null, 'captured by ' + (item.author || 'unknown')));
    if (item.curator) meta.appendChild(el('span', null, 'curated by ' + item.curator));
    if (item.owner) meta.appendChild(el('span', null, 'owner ' + item.owner));
    if (item.scope) meta.appendChild(el('span', null, 'scope ' + item.scope));
    card.appendChild(meta);
    if (item.evidence_ref) {
      card.appendChild(el('div', 'tc-learning-evidence', 'evidence: ' + item.evidence_ref));
    }
    if (item.applies_to && item.applies_to.length) {
      var tags = el('div', 'tc-learning-tags');
      for (var i = 0; i < item.applies_to.length; i++) tags.appendChild(el('span', 'tc-chip', item.applies_to[i]));
      card.appendChild(tags);
    }
    card.appendChild(learningExposureSummary(item.exposure || {}));
    return card;
  }

  function learningStatusClass(item) {
    if (item.status === 'accepted') return 'idle_waiting';
    if (item.status === 'proposed') return 'working_silent';
    if (item.status === 'retired') return 'unknown';
    return 'unknown';
  }

  function learningExposureSummary(exposure) {
    var box = el('div', 'tc-learning-exposure');
    var count = exposure.count || 0;
    box.appendChild(el('span', 'tc-learning-exposure-count',
      count ? ('surfaced ' + count + ' time' + (count === 1 ? '' : 's')) : 'not surfaced yet'));
    if (count) {
      var agents = exposure.agents || [];
      var names = [];
      for (var i = 0; i < agents.length; i++) names.push(agents[i].agent + ' x' + agents[i].count);
      if (names.length) box.appendChild(el('span', 'tc-learning-exposure-agents', names.join(', ')));
      if (exposure.last_request_id) {
        var btn = el('button', 'tc-link-btn', 'Open last thread');
        on(btn, 'click', function () { openThread(exposure.last_request_id); });
        box.appendChild(btn);
      }
    }
    return box;
  }

  function learningExposurePanel(data) {
    var card = el('div', 'tc-card tc-learning-panel');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Recent surfaced lessons'));
    head.appendChild(el('span', 'tc-spacer'));
    head.appendChild(el('span', 'tc-chip', 'surfaced, not proven applied'));
    card.appendChild(head);
    var rows = el('div', 'tc-learning-exposure-list');
    var items = data.recent_exposures || [];
    if (!items.length) {
      rows.appendChild(el('div', 'tc-recent-empty', 'No wrapper lesson exposures recorded yet.'));
    } else {
      for (var i = 0; i < items.length; i++) rows.appendChild(learningExposureRow(items[i]));
    }
    card.appendChild(rows);
    return card;
  }

  function learningExposureRow(item) {
    var row = el('div', 'tc-learning-exposure-row');
    var head = el('div', 'tc-learning-exposure-head');
    head.appendChild(el('span', 'tc-learning-key', (item.domain_id || '-') + '/' + (item.key || '-')));
    head.appendChild(el('span', 'tc-spacer'));
    head.appendChild(ageEl('tc-bubble-age', { ts: item.exposed_at }, { suffix: ' ago' }));
    row.appendChild(head);
    var meta = el('div', 'tc-learning-meta');
    meta.appendChild(el('span', null, 'to ' + (item.agent || 'unknown')));
    if (item.context_scope) meta.appendChild(el('span', null, 'context ' + item.context_scope));
    if (item.request_id) meta.appendChild(el('span', null, 'request ' + item.request_id));
    row.appendChild(meta);
    if (item.evidence_ref) row.appendChild(el('div', 'tc-learning-evidence', 'lesson evidence: ' + item.evidence_ref));
    return row;
  }

  function learningProblemsPanel(data) {
    var card = el('div', 'tc-card tc-learning-panel');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Ledger health'));
    card.appendChild(head);
    var problems = [];
    var p = data.problems || {};
    var kp = p.knowledge || [];
    var ep = p.exposures || [];
    for (var i = 0; i < kp.length; i++) problems.push('knowledge line ' + kp[i].line + ': ' + kp[i].error);
    for (var j = 0; j < ep.length; j++) problems.push('exposure line ' + ep[j].line + ': ' + ep[j].error);
    if (!problems.length) {
      card.appendChild(el('div', 'tc-recent-empty', data.note || 'Learning ledger is readable.'));
    } else {
      var list = el('div', 'tc-learning-problems');
      for (var k = 0; k < problems.length; k++) list.appendChild(el('div', 'tc-learning-problem', problems[k]));
      card.appendChild(list);
    }
    return card;
  }

  // ------------------------------------------------------------ VIEW 5b: onboarding
  function renderOnboarding(main, root) {
    var data = onboardingData;
    var wrap = el('div', 'tc-onboarding');
    var head = viewHead('Onboarding',
      'Project analysis runs, codebase claims, doc drift, and open unknowns');
    head.appendChild(el('div', 'tc-spacer'));
    if (data && data.counts) {
      head.appendChild(el('span', 'tc-chip', (data.counts.active || 0) + ' active'));
      if (data.counts.human_needed) {
        head.appendChild(el('span', 'tc-chip sev-high', data.counts.human_needed + ' human-needed'));
      }
    }
    var refresh = el('button', 'tc-pref-btn', 'Refresh');
    refresh.setAttribute('title', 'Refresh onboarding runs');
    on(refresh, 'click', fetchOnboarding);
    head.appendChild(refresh);
    wrap.appendChild(head);

    if (!data) {
      wrap.appendChild(el('p', 'tc-recent-empty', 'Loading onboarding runs...'));
      main.appendChild(wrap);
      return;
    }
    if (data.error) {
      wrap.appendChild(emptyState('Onboarding unavailable', data.detail || data.error));
      main.appendChild(wrap);
      return;
    }

    wrap.appendChild(responsiveSecondary('Onboarding totals', onboardingSummary(data)));
    var body = el('div', 'tc-onboarding-layout');
    body.appendChild(onboardingRuns(data));
    var side = el('div', 'tc-onboarding-side tc-priority-primary');
    side.appendChild(onboardingBlockersPanel(data));
    side.appendChild(responsiveSecondary('Ledger health', onboardingProblemsPanel(data)));
    body.appendChild(side);
    wrap.appendChild(body);
    main.appendChild(wrap);
  }

  function onboardingSummary(data) {
    var counts = data.counts || {};
    var grid = el('div', 'tc-onboarding-stats');
    var defs = [
      ['Runs', counts.total || 0],
      ['Segments accepted', (counts.accepted_segments || 0) + ' / ' + (counts.segments || 0)],
      ['Claims confirmed', (counts.confirmed_claims || 0) + ' / ' + (counts.claims || 0)],
      ['Human needed', counts.human_needed || 0],
      ['Open drift', counts.open_drift || 0],
    ];
    for (var i = 0; i < defs.length; i++) {
      var tile = el('div', 'tc-card tc-onboarding-stat');
      tile.appendChild(el('div', 'tc-stat-label', defs[i][0]));
      tile.appendChild(el('div', 'tc-stat-value', defs[i][1]));
      grid.appendChild(tile);
    }
    return grid;
  }

  function onboardingRuns(data) {
    var card = el('div', 'tc-card tc-onboarding-runs');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Analysis runs'));
    head.appendChild(el('span', 'tc-spacer'));
    head.appendChild(el('span', 'tc-chip', (data.runs || []).length + ' shown'));
    card.appendChild(head);
    var list = el('div', 'tc-onboarding-list');
    var runs = data.runs || [];
    if (!runs.length) {
      list.appendChild(transcriptEmpty('No onboarding runs yet',
        'Create one with agenttalk onboarding create before the team starts reading a codebase.'));
    } else {
      for (var i = 0; i < runs.length; i++) list.appendChild(onboardingRunCard(runs[i]));
    }
    card.appendChild(list);
    return card;
  }

  function onboardingRunCard(run) {
    var card = el('div', 'tc-onboarding-card');
    var top = el('div', 'tc-onboarding-card-head');
    top.appendChild(el('span', 'tc-chip ' + onboardingStateClass(run.state), run.state || 'unknown'));
    if (run.blocked) top.appendChild(el('span', 'tc-chip sev-high', 'blocked'));
    top.appendChild(el('span', 'tc-spacer'));
    top.appendChild(el('span', 'tc-onboarding-key', run.id || ''));
    card.appendChild(top);
    card.appendChild(el('div', 'tc-onboarding-title', run.title || run.id || 'Onboarding run'));
    if (run.objective) card.appendChild(el('div', 'tc-onboarding-body', run.objective));
    var meta = el('div', 'tc-onboarding-meta');
    if (run.lead) meta.appendChild(el('span', null, 'lead ' + run.lead));
    if (run.base_ref) meta.appendChild(el('span', null, 'base ' + run.base_ref));
    if (run.updated_at) meta.appendChild(ageEl('tc-bubble-age', { ts: run.updated_at }, { suffix: ' ago' }));
    card.appendChild(meta);
    card.appendChild(onboardingCountStrip(run.counts || {}));
    var records = run.records || {};
    card.appendChild(onboardingRecordSection('Segments', records.segment || []));
    card.appendChild(onboardingRecordSection('Claims', records.claim || []));
    card.appendChild(onboardingRecordSection('Drift', records.drift || []));
    card.appendChild(onboardingRecordSection('Unknowns', records.unknown || []));
    return card;
  }

  function onboardingCountStrip(counts) {
    var strip = el('div', 'tc-onboarding-counts');
    var defs = [
      ['segments', (counts.accepted_segments || 0) + '/' + (counts.segments || 0)],
      ['claims', (counts.confirmed_claims || 0) + '/' + (counts.claims || 0)],
      ['drift', counts.open_drift || 0],
      ['unknowns', counts.open_unknowns || 0],
    ];
    for (var i = 0; i < defs.length; i++) {
      strip.appendChild(el('span', 'tc-chip', defs[i][0] + ' ' + defs[i][1]));
    }
    if (counts.human_needed) strip.appendChild(el('span', 'tc-chip sev-high', 'human ' + counts.human_needed));
    return strip;
  }

  function onboardingRecordSection(title, rows) {
    var box = el('div', 'tc-onboarding-section');
    var head = el('div', 'tc-onboarding-section-head');
    head.appendChild(el('span', null, title));
    head.appendChild(el('span', 'tc-chip', rows.length));
    box.appendChild(head);
    if (!rows.length) return box;
    var max = Math.min(rows.length, 6);
    for (var i = 0; i < max; i++) box.appendChild(onboardingRecordRow(rows[i]));
    if (rows.length > max) box.appendChild(el('div', 'tc-onboarding-more', '+' + (rows.length - max) + ' more'));
    return box;
  }

  function onboardingRecordRow(row) {
    var item = el('div', 'tc-onboarding-row');
    var top = el('div', 'tc-onboarding-row-head');
    top.appendChild(el('span', 'tc-chip ' + onboardingStatusClass(row.status, row.blocking), row.status || 'unknown'));
    top.appendChild(el('span', 'tc-onboarding-key', row.key || ''));
    top.appendChild(el('span', 'tc-spacer'));
    if (row.confidence) top.appendChild(el('span', 'tc-chip', row.confidence));
    item.appendChild(top);
    item.appendChild(el('div', 'tc-onboarding-body', row.summary || ''));
    var meta = el('div', 'tc-onboarding-meta');
    if (row.segment) meta.appendChild(el('span', null, 'segment ' + row.segment));
    if (row.owner) meta.appendChild(el('span', null, 'owner ' + row.owner));
    if (row.actor) meta.appendChild(el('span', null, 'by ' + row.actor));
    if (row.source) meta.appendChild(el('span', null, 'source ' + row.source));
    item.appendChild(meta);
    if (row.paths && row.paths.length) {
      item.appendChild(el('div', 'tc-onboarding-evidence', 'paths: ' + row.paths.join(', ')));
    }
    if (row.refs && row.refs.length) {
      item.appendChild(el('div', 'tc-onboarding-evidence', 'refs: ' + row.refs.join(', ')));
    }
    return item;
  }

  function onboardingBlockersPanel(data) {
    var card = el('div', 'tc-card tc-onboarding-panel');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Human-needed blockers'));
    card.appendChild(head);
    var rows = [];
    var runs = data.runs || [];
    var kinds = ['claim', 'drift', 'segment', 'unknown'];
    for (var i = 0; i < runs.length; i++) {
      var records = runs[i].records || {};
      for (var k = 0; k < kinds.length; k++) {
        var items = records[kinds[k]] || [];
        for (var j = 0; j < items.length; j++) {
          if (items[j].blocking || (kinds[k] === 'claim' && items[j].status === 'needs-human')) {
            rows.push({ run: runs[i], row: items[j], kind: kinds[k] });
          }
        }
      }
    }
    var list = el('div', 'tc-onboarding-problems');
    if (!rows.length) {
      list.appendChild(el('div', 'tc-recent-empty', 'No human-needed blockers recorded.'));
    } else {
      for (var k = 0; k < rows.length; k++) {
        var line = el('div', 'tc-onboarding-problem');
        line.appendChild(el('div', 'tc-onboarding-key', rows[k].run.id + ' / ' + rows[k].kind + ' / ' + rows[k].row.key));
        line.appendChild(el('div', null, rows[k].row.summary || ''));
        list.appendChild(line);
      }
    }
    card.appendChild(list);
    return card;
  }

  function onboardingProblemsPanel(data) {
    var card = el('div', 'tc-card tc-onboarding-panel');
    var head = el('div', 'tc-lead-panel-head');
    head.appendChild(el('div', 'tc-card-title', 'Ledger health'));
    card.appendChild(head);
    var problems = [];
    var runs = data.runs || [];
    for (var i = 0; i < runs.length; i++) {
      var ps = runs[i].problems || [];
      for (var j = 0; j < ps.length; j++) {
        problems.push((runs[i].id || 'run') + ' line ' + ps[j].line + ': ' + ps[j].error);
      }
    }
    var top = data.problems || [];
    for (var k = 0; k < top.length; k++) {
      var rows = top[k].problems || [];
      for (var m = 0; m < rows.length; m++) {
        problems.push((top[k].run_id || 'run') + ' line ' + rows[m].line + ': ' + rows[m].error);
      }
    }
    if (!problems.length) {
      card.appendChild(el('div', 'tc-recent-empty', data.note || 'Onboarding ledger is readable.'));
    } else {
      var list = el('div', 'tc-onboarding-problems');
      for (var n = 0; n < problems.length; n++) list.appendChild(el('div', 'tc-onboarding-problem', problems[n]));
      card.appendChild(list);
    }
    return card;
  }

  function onboardingStateClass(stateName) {
    if (stateName === 'ready-for-work' || stateName === 'closed') return 'status-working_turn';
    if (stateName === 'blocked') return 'sev-high';
    if (stateName === 'abandoned' || stateName === 'superseded') return 'status-unknown';
    return 'status-idle_waiting';
  }

  function onboardingStatusClass(status, blocking) {
    if (blocking || status === 'blocked' || status === 'conflicted' || status === 'needs-human') return 'sev-high';
    if (status === 'accepted' || status === 'confirmed' || status === 'resolved' || status === 'answered') return 'status-working_turn';
    if (status === 'open' || status === 'triaged' || status === 'rework') return 'status-idle_waiting';
    return 'status-unknown';
  }

  function actionComposer(root) {
    var card = el('div', 'tc-card tc-action-card');
    var head = el('div', 'tc-action-head');
    head.appendChild(el('div', 'tc-card-title', 'Compose'));
    head.appendChild(el('span', 'tc-chip ' + (actionSession.enabled ? 'status-working_turn' : 'status-unknown'),
      actionSession.enabled ? 'actions on' : 'actions off'));
    card.appendChild(head);

    var form = el('div', 'tc-action-form');
    var mode = document.createElement('select');
    mode.appendChild(option('send', 'Send'));
    mode.appendChild(option('reply', 'Reply'));
    mode.appendChild(option('propose', 'Propose'));
    mode.appendChild(option('broadcast', 'Broadcast'));
    form.appendChild(formField('Mode', mode));

    var target = document.createElement('select');
    var as = agentsOf(root);
    for (var i = 0; i < as.length; i++) target.appendChild(option(as[i].name, as[i].name));
    form.appendChild(formField('Target', target));

    var audienceKind = document.createElement('select');
    audienceKind.appendChild(option('all', 'All'));
    audienceKind.appendChild(option('group', 'Group'));
    audienceKind.appendChild(option('role', 'Role'));
    form.appendChild(formField('Audience', audienceKind));

    var audienceValue = document.createElement('input');
    audienceValue.type = 'text';
    form.appendChild(formField('Audience value', audienceValue));

    var kind = document.createElement('select');
    kind.appendChild(option('message', 'Message'));
    kind.appendChild(option('note', 'Note'));
    kind.appendChild(option('question', 'Question'));
    form.appendChild(formField('Kind', kind));

    var subject = document.createElement('input');
    subject.type = 'text';
    form.appendChild(formField('Subject', subject));

    var body = document.createElement('textarea');
    body.rows = 4;
    form.appendChild(formField('Body', body));

    if (actionSession.enabled) {
      composerState.mode = selectPersistedValue(mode, composerState.mode);
      composerState.target = selectPersistedValue(target, composerState.target);
      composerState.audienceKind = selectPersistedValue(audienceKind, composerState.audienceKind);
      audienceValue.value = composerState.audienceValue;
      composerState.kind = selectPersistedValue(kind, composerState.kind);
      subject.value = composerState.subject;
      body.value = composerState.body;
      on(mode, 'change', function () { composerState.mode = mode.value; });
      on(target, 'change', function () { composerState.target = target.value; });
      on(audienceKind, 'change', function () { composerState.audienceKind = audienceKind.value; });
      on(audienceValue, 'input', function () { composerState.audienceValue = audienceValue.value; });
      on(kind, 'change', function () { composerState.kind = kind.value; });
      on(subject, 'input', function () { composerState.subject = subject.value; });
      on(body, 'input', function () { composerState.body = body.value; });
    }

    var footer = el('div', 'tc-action-footer');
    var status = el('span', 'tc-action-status', actionSession.error || '');
    var send = el('button', 'tc-btn tc-btn-primary', 'Queue');
    send.disabled = !actionSession.enabled || actionSession.pending;
    on(send, 'click', function () {
      var payload;
      var m = mode.value;
      if (m === 'reply') {
        if (!state.sessionRid) {
          actionSession.error = 'Select a thread first.';
          renderActiveView();
          return;
        }
        payload = { to_request: state.sessionRid, body: body.value, reply_kind: 'message' };
        if (state.sessionQuestion) payload.to_id = state.sessionQuestion;  // answers this row's asker
      } else if (m === 'broadcast') {
        payload = { audience: { kind: audienceKind.value }, subject: subject.value,
          body: body.value, message_kind: kind.value };
        if (audienceKind.value !== 'all') payload.audience.value = audienceValue.value;
      } else if (m === 'propose') {
        payload = { target: target.value, subject: subject.value, body: body.value };
      } else {
        payload = { target: target.value, subject: subject.value, body: body.value,
          message_kind: kind.value };
      }
      postIntent({ kind: m, payload: payload }, false);
    });
    footer.appendChild(status);
    footer.appendChild(el('span', 'tc-spacer'));
    footer.appendChild(send);
    form.appendChild(footer);
    card.appendChild(form);
    return card;
  }

  // ------------------------------------------------------------ VIEW 6: sessions
  function renderSessions(main, root) {
    main.appendChild(viewHead('Sessions', 'Full transcripts of message threads on the bus'));
    syncArchivedRoot(root);

    var body = el('div', 'tc-sessions-body');

    var left = el('div', 'tc-session-left');
    var actions = el('div', 'tc-session-actions');
    actions.appendChild(actionComposer(root));
    actions.appendChild(intentSummaryStrip());
    left.appendChild(responsiveSecondary('Compose and queued actions', actions));
    left.appendChild(activeThreadsCard(root));
    left.appendChild(archivedThreadsCard(root));
    body.appendChild(left);

    // Right: transcript.
    body.appendChild(transcriptCard());
    main.appendChild(body);
  }

  function activeThreadsCard(root) {
    var listCard = el('div', 'tc-card tc-card-clip tc-priority-primary');
    var head = el('div', 'tc-session-list-title tc-session-section-head');
    head.appendChild(el('span', null, 'Active'));
    head.appendChild(el('span', 'tc-spacer'));
    var threads = root.threads || [];
    head.appendChild(el('span', 'tc-chip', threads.length + ' open'));
    listCard.appendChild(head);
    if (!threads.length) {
      listCard.appendChild(el('p', 'tc-recent-empty', 'No threads.'));
    } else {
      for (var i = 0; i < threads.length; i++) {
        listCard.appendChild(sessionListRow(threads[i]));
      }
    }
    return listCard;
  }

  function archivedThreadsCard(root) {
    var card = el('div', 'tc-card tc-card-clip tc-archive-card');
    var count = rootClosedCount(root);
    var head = el('button', 'tc-session-list-title tc-session-section-head tc-archive-toggle');
    head.appendChild(el('span', null, archivedState.open ? 'Archived' : 'Archived'));
    head.appendChild(el('span', 'tc-session-subtle', 'Current session'));
    head.appendChild(el('span', 'tc-spacer'));
    head.appendChild(el('span', 'tc-chip', count + ' closed'));
    on(head, 'click', function () {
      archivedState.open = !archivedState.open;
      if (archivedState.open && !archivedState.items.length && !archivedState.loading) {
        fetchArchivedThreads(true);
      } else {
        renderActiveView();
      }
    });
    card.appendChild(head);
    if (!archivedState.open) return card;
    if (archivedState.stale) {
      var stale = el('div', 'tc-archive-stale');
      stale.appendChild(el('span', null, 'Archived list changed.'));
      var refresh = el('button', 'tc-btn', 'Refresh');
      on(refresh, 'click', function (ev) {
        ev.stopPropagation();
        fetchArchivedThreads(true);
      });
      stale.appendChild(refresh);
      card.appendChild(stale);
    }
    if (archivedState.error) {
      card.appendChild(el('p', 'tc-recent-empty', archivedState.error));
    }
    if (archivedState.loading && !archivedState.items.length) {
      card.appendChild(el('p', 'tc-recent-empty', 'Loading archived threads...'));
    } else if (!archivedState.items.length && !archivedState.error) {
      card.appendChild(el('p', 'tc-recent-empty', 'No archived threads in this session.'));
    } else {
      for (var i = 0; i < archivedState.items.length; i++) {
        card.appendChild(sessionListRow(archivedState.items[i]));
      }
    }
    if (archivedState.nextCursor) {
      var more = el('button', 'tc-archive-more', archivedState.loading ? 'Loading...' : 'Load more');
      more.disabled = archivedState.loading;
      on(more, 'click', function (ev) {
        ev.stopPropagation();
        fetchArchivedThreads(false);
      });
      card.appendChild(more);
    }
    return card;
  }

  function terminalChip(t) {
    if (!t || (t.state !== 'closed' && t.state !== 'closed-superseded')) return null;
    if (t.state === 'closed-superseded') return { label: 'superseded', cls: 'tstatus-hold' };
    return { label: 'closed', cls: 'tstatus-neutral' };
  }

  function sessionListRow(t) {
    var sel = state.sessionRid === t.request_id && state.sessionQuestion === (t.question_id || null);
    var row = el('div', 'tc-session-row' + (sel ? ' is-selected' : ''));
    var top = el('div', 'tc-session-row-head');
    top.appendChild(kindChip(t.opener_kind || t.kind));
    top.appendChild(el('span', 'tc-spacer'));
    var vi = threadChip(t) || terminalChip(t);
    if (vi) top.appendChild(titled(el('span', 'tc-chip ' + vi.cls, vi.label), vi.desc));
    row.appendChild(top);
    row.appendChild(el('div', 'tc-session-subject', t.subject || t.request_id || ''));
    row.appendChild(el('div', 'tc-session-parts', threadParts(t)));
    on(row, 'click', function () { openThread(t.request_id, t.question_id); });
    return row;
  }

  function transcriptCard() {
    var card = el('div', 'tc-card tc-transcript-card');
    var rid = state.sessionRid;

    if (!rid) {
      card.appendChild(transcriptEmpty('Select a thread', 'Pick a thread on the left to read its transcript.'));
      return card;
    }
    var key = threadKey(rid);
    var data = threadCache[key];
    if (!data && threadNotFound[key]) {
      // Real "no transcript" empty state — do NOT fall back to another thread.
      // Re-fetchable: the poll clears this marker so new replies appear (P2-2).
      card.appendChild(transcriptEmpty('No transcript', 'This thread has no messages on the bus.'));
      return card;
    }
    if (!data) {
      // Fetch in flight (or not yet requested) — for the SELECTED root (P2-5).
      card.appendChild(transcriptEmpty(lastState && !stateFresh() ? 'Connection lost' : 'Loading transcript…', ''));
      fetchThread(rid);
      return card;
    }

    // Header: subject + "id · a ⇄ b" + status chip.
    var head = el('div', 'tc-transcript-head');
    var hbox = el('div', 'tc-transcript-head-text');
    hbox.appendChild(el('div', 'tc-transcript-title', data.subject || rid));
    var parts = (data.participants || []).join(' ⇄ ');
    hbox.appendChild(el('div', 'tc-transcript-meta', data.request_id + (parts ? (' · ' + parts) : '')));
    head.appendChild(hbox);
    // Verdict chip from the matching thread, if we have it.
    var t = findThreadMeta(rid);
    var vi = threadChip(t);
    if (vi) head.appendChild(titled(el('span', 'tc-chip ' + vi.cls, vi.label), vi.desc));
    card.appendChild(head);

    // Body: bubbles + system-event separators.
    var bodyWrap = el('div', 'tc-transcript-body');
    var msgs = data.messages || [];
    var firstParticipant = (data.participants && data.participants[0]) || (msgs[0] && msgs[0].from);
    if (!msgs.length) {
      bodyWrap.appendChild(transcriptEmpty('No transcript', 'This thread has no messages on the bus.'));
    } else {
      for (var i = 0; i < msgs.length; i++) {
        bodyWrap.appendChild(transcriptEntry(msgs[i], firstParticipant));
      }
    }
    card.appendChild(bodyWrap);
    return card;
  }

  function findThreadMeta(rid) {
    var root = currentRoot();
    var threads = (root && root.threads) || [];
    for (var i = 0; i < threads.length; i++) if (threads[i].request_id === rid) return threads[i];
    if (archivedState.root === currentRootId()) {
      var archived = archivedState.items || [];
      for (var j = 0; j < archived.length; j++) if (archived[j].request_id === rid) return archived[j];
    }
    return null;
  }

  function transcriptEntry(m, firstParticipant) {
    var kind = m.kind;
    // System events (wake / end) render as centered separators, not bubbles.
    if (kind === 'wake' || kind === 'end') {
      var sep = el('div', 'tc-sysevent');
      sep.appendChild(el('span', 'tc-sysevent-rule'));
      sep.appendChild(kindChip(kind));
      sep.appendChild(el('span', 'tc-sysevent-from', m.from || ''));
      sep.appendChild(el('span', 'tc-sysevent-rule'));
      return sep;
    }
    // Bubble aligned by sender: first participant = left, others = right.
    var left = m.from === firstParticipant;
    var row = el('div', 'tc-msg-row');
    var bubble = el('div', 'tc-bubble ' + (left ? 'is-left' : 'is-right'));

    var bh = el('div', 'tc-bubble-head');
    var badge = cliBadge(m.cli, m.from);
    if (badge) bh.appendChild(badge);
    bh.appendChild(el('span', 'tc-bubble-from', m.from || ''));
    bh.appendChild(kindChip(kind));
    bh.appendChild(el('span', 'tc-spacer'));
    bh.appendChild(ageEl('tc-bubble-age', m));
    bubble.appendChild(bh);

    // Body: RAW untrusted text rendered pre-wrap via textContent (never parsed).
    bubble.appendChild(el('div', 'tc-bubble-body', m.body || ''));

    // Optional safe meta_line footer (server-whitelisted keys).
    if (m.meta_line) bubble.appendChild(el('div', 'tc-bubble-meta', m.meta_line));

    row.appendChild(bubble);
    return row;
  }

  function transcriptEmpty(title, sub) {
    var box = el('div', 'tc-transcript-empty');
    box.appendChild(el('div', 'tc-empty-title', title));
    if (sub) box.appendChild(el('div', 'tc-empty-text', sub));
    return box;
  }

  // ------------------------------------------------------------ VIEW 5: agent detail
  function renderAgentDetail(main, root) {
    var a = findAgent(root, state.selectedAgent);

    // Back button.
    var back = el('button', 'tc-back');
    back.appendChild(backIcon());
    back.appendChild(el('span', null, 'Back to overview'));
    on(back, 'click', function () { go('overview', { selectedAgent: null }); });
    main.appendChild(back);

    if (!a) {
      main.appendChild(emptyState('Agent not found', 'This agent is no longer in the current root.'));
      return;
    }

    var info = agentStateInfo(a);

    // Header card.
    var headerCard = el('div', 'tc-detail-header');
    var bigDot = agentAvatar(a, 'tc-detail-avatar', 'tc-detail-bigdot');
    if (!bigDot) {
      bigDot = statusDot(info, 'tc-detail-bigdot');
      // Soft ring color: CSS reads --status-soft on the bigdot.
      bigDot.style.setProperty('--status-soft', 'var(--' + info.color + '-soft)');
    }
    headerCard.appendChild(bigDot);
    var hInfo = el('div', 'tc-detail-head-text');
    var nameRow = el('div', 'tc-detail-name-row');
    nameRow.appendChild(el('span', 'tc-detail-name', a.name));
    var badge = cliBadge(a.cli, a.name);
    if (badge) nameRow.appendChild(badge);
    hInfo.appendChild(nameRow);
    var metaRow = el('div', 'tc-detail-sub');
    metaRow.appendChild(statusChip(info));
    var roleParts = [];
    if (a.role) roleParts.push(a.role);
    if (a.groups && a.groups.length) roleParts.push(a.groups.join(', '));
    else if (a.group) roleParts.push(a.group);
    if (roleParts.length) {
      metaRow.appendChild(el('span', null, '·'));
      metaRow.appendChild(el('span', null, roleParts.join(' · ')));
    }
    var since = liveAge(heartbeatAge(a));
    if (since !== null && !info.noHb) {
      metaRow.appendChild(el('span', null, '·'));
      metaRow.appendChild(ageEl(null,
        heartbeatAge(a),
        { heartbeat: true, prefix: 'since ' }));
    }
    hInfo.appendChild(metaRow);
    appendTurn(hInfo, a);
    headerCard.appendChild(hInfo);
    headerCard.appendChild(el('div', 'tc-spacer'));

    // Header actions: Restart (only when stuck; disabled read-only) + Open transcript.
    var actions = el('div', 'tc-detail-actions');
    if (info.key === 'stuck_suspected') {
      var rb = el('button', 'tc-btn tc-btn-primary tc-btn-lg', 'Restart with context');
      rb.disabled = true;
      rb.setAttribute('title', 'run via the agenttalk CLI');
      actions.appendChild(rb);
    }
    var ot = el('button', 'tc-btn tc-btn-lg', 'Open transcript');
    (function () {
      var rid = firstThreadForAgent(root, a.name);
      on(ot, 'click', function () { if (rid) openThread(rid); else go('sessions', { sessionRid: null }); });
    })();
    actions.appendChild(ot);
    headerCard.appendChild(actions);
    main.appendChild(headerCard);

    // Two columns.
    var cols = el('div', 'tc-detail-body');
    cols.appendChild(detailLeftCol(root, a));
    cols.appendChild(detailRightCol(root, a));
    main.appendChild(cols);
  }

  function detailLeftCol(root, a) {
    var col = el('div', 'tc-detail-col');

    // Current work card.
    var work = detailCard('Current work');
    work.appendChild(el('div', 'tc-work-task', a.task || 'No current work line.'));
    var tags = el('div', 'tc-work-tags');
    var meta = threadMetaForAgent(root, a.name);
    if (meta && meta.mission) tags.appendChild(el('span', 'tc-tag', 'mission · ' + meta.mission));
    if (meta && meta.wp_id) tags.appendChild(el('span', 'tc-tag', meta.wp_id));
    if (meta && meta.peer) tags.appendChild(el('span', 'tc-tag', 'peer · ' + meta.peer));
    if (tags.firstChild) work.appendChild(tags);
    col.appendChild(work);

    // Health timeline card (or "building history…" placeholder).
    var tl = detailCard('Health timeline · last 30m');
    var timeline = a.health_timeline;
    if (isArray(timeline) && timeline.length) {
      var bar = el('div', 'tc-timeline');
      var total = 0, i;
      for (i = 0; i < timeline.length; i++) total += (timeline[i].seconds || 0);
      var seenStates = {};
      for (i = 0; i < timeline.length; i++) {
        var seg = timeline[i];
        var segInfo = stateInfo(seg.state);
        var flex = total > 0 ? (seg.seconds || 0) / total : 1 / timeline.length;
        var segEl = el('div', 'tc-timeline-seg ' + statusClass(seg.state));
        segEl.style.flex = String(flex);
        segEl.setAttribute('title', segInfo.label + ' · ~' + Math.round((seg.seconds || 0) / 60) + 'm');
        bar.appendChild(segEl);
        seenStates[seg.state] = true;
      }
      tl.appendChild(bar);
      var legend = el('div', 'tc-timeline-legend');
      for (var s in seenStates) {
        if (Object.prototype.hasOwnProperty.call(seenStates, s)) {
          var lrow = el('div', 'tc-timeline-legend-item');
          lrow.appendChild(el('span', 'tc-timeline-legend-swatch ' + statusClass(s)));
          lrow.appendChild(el('span', 'tc-timeline-legend-label', stateInfo(s).label));
          legend.appendChild(lrow);
        }
      }
      tl.appendChild(legend);
    } else {
      tl.appendChild(el('div', 'tc-timeline-placeholder', 'building history…'));
    }
    col.appendChild(tl);

    // Recent messages card.
    var recentCard = detailCardBordered('Recent messages');
    var msgs = recentForAgent(root, a.name);
    if (!msgs.length) {
      recentCard.appendChild(el('div', 'tc-recent-empty', 'No recent traffic on the bus.'));
    } else {
      var mlist = el('div', 'tc-recent-list');
      for (var m = 0; m < msgs.length; m++) {
        var msg = msgs[m];
        var mrow = el('div', 'tc-recent-row');
        mrow.appendChild(kindChip(msg.kind));
        var dir = (msg.from === a.name) ? ('→ ' + (msg.to || '?')) : ('← ' + (msg.from || '?'));
        mrow.appendChild(el('span', 'tc-recent-dir', dir));
        mrow.appendChild(el('span', 'tc-recent-subject', msg.subject || '—'));
        mrow.appendChild(ageEl('tc-recent-age', msg));
        mlist.appendChild(mrow);
      }
      recentCard.appendChild(mlist);
    }
    col.appendChild(recentCard);
    return col;
  }

  function detailRightCol(root, a) {
    var col = el('div', 'tc-detail-col');

    // Capacity card: provider budgets + context headroom.
    var cap = detailCard('Capacity');
    cap.appendChild(capacitySummary(a));
    var capData = a.capacity || {};
    var rate = capPct(a, 'rate_used_pct');
    var primary = capWindow(capData, 'primary', rate);
    var secondary = capWindow(capData, 'secondary', null);
    if (primary) {
      cap.appendChild(capacityWindowRow('5-hour rate limit', primary,
        rate !== null && rate >= 85 ? 'Near cap - steer long work elsewhere' : resetText(primary)));
    }
    if (secondary) {
      cap.appendChild(capacityWindowRow('Weekly rate limit', secondary, resetText(secondary)));
    }
    if (!primary && !secondary) {
      cap.appendChild(el('div', 'tc-cap-empty', capData.reason || 'budget unknown'));
    }
    var ctx = capPct(a, 'context_used_pct');
    cap.appendChild(bigMeter('Context window', ctx, contextNote(capData.context, ctx)));
    // Conversation size (#475): which figure it is is always said; a warning is advice only.
    var cvText = conversationSizeText(a.conversation_size);
    if (cvText) {
      cap.appendChild(el('div', a.conversation_size.warn ? 'tc-cap-meta tc-cap-warn' : 'tc-cap-meta', cvText));
    }
    col.appendChild(cap);

    // Supervisor card.
    var sup = detailCard('Supervisor');
    var supRows = el('div', 'tc-sup-rows');
    var cliI = cliInfo(a.cli, a.name);
    supRows.appendChild(supRow('CLI', cliI ? cliI.label : '—', cliI ? ('tc-chip ' + cliI.cls) : 'tc-chip'));
    var mode = a.wrapped ? 'wrapped · loop' : 'manual listen';
    supRows.appendChild(supRow('Mode', mode, 'tc-chip'));
    // Skill (v0.75.1): the agent's role/function, READ-ONLY. Role is UNTRUSTED
    // wire data -> supRow -> el() (textContent). Em-dash when absent.
    supRows.appendChild(supRow('Skill', a.role ? a.role : '—', 'tc-chip'));
    var info = agentStateInfo(a);
    // Heartbeat age is a live-ticked chip (B2a): build the row with an ageEl
    // chip so the 1 Hz ticker advances it without a DOM rebuild.
    var hbRow = el('div', 'tc-sup-row');
    hbRow.appendChild(el('span', 'tc-sup-key', 'Heartbeat'));
    hbRow.appendChild(ageEl('tc-chip ' + statusClass(info),
      heartbeatAge(a),
      { heartbeat: true, suffix: ' ago', nullText: 'missing', noHb: info.noHb }));
    supRows.appendChild(hbRow);
    if (a.wrapped !== undefined) {
      var restartable = a.restartable !== undefined ? a.restartable : a.wrapped;
      supRows.appendChild(supRow('Restartable', restartable ? 'yes' : 'no',
        'tc-chip ' + (restartable ? 'tc-sup-restartable-yes' : 'tc-sup-restartable-no')));
    }
    // v0.75.0 runtime ergonomics: Model / Effort / Runtime rows. All values are
    // UNTRUSTED wire data rendered via supRow -> el() (textContent) -> XSS-safe.
    var runtimeRows = supRuntimeRows(a);
    for (var rri = 0; rri < runtimeRows.length; rri++) supRows.appendChild(runtimeRows[rri]);
    sup.appendChild(supRows);
    col.appendChild(sup);

    // Owned domains card (only when the agent owns ≥1).
    if (isArray(a.owned_domains) && a.owned_domains.length) {
      var dom = detailCard('Owned domains');
      var domList = el('div', 'tc-domains');
      for (var i = 0; i < a.owned_domains.length; i++) {
        var d = a.owned_domains[i];
        var dEl = el('div');
        dEl.appendChild(el('div', 'tc-domain-title', d.name || ''));
        var globs = isArray(d.globs) ? d.globs.join(', ') : (d.globs || '');
        dEl.appendChild(el('div', 'tc-domain-glob', globs));
        domList.appendChild(dEl);
      }
      dom.appendChild(domList);
      col.appendChild(dom);
    }
    return col;
  }

  function supRow(k, v, chipCls) {
    var row = el('div', 'tc-sup-row');
    row.appendChild(el('span', 'tc-sup-key', k));
    row.appendChild(el('span', chipCls, v));
    return row;
  }

  // v0.75.0: the Model / Effort / Runtime Supervisor-card rows. Returns an array
  // of rows so it is unit-testable in isolation. Values (model, effort, runtime
  // state + reset_reason) are UNTRUSTED wire data and land in textContent via
  // supRow -> el(). Shows an em-dash when a field is absent.
  function supRuntimeRows(a) {
    var rows = [];
    rows.push(supRow('Model', (a && a.model) ? a.model : '—', 'tc-chip'));
    rows.push(supRow('Effort', (a && a.reasoning_effort) ? a.reasoning_effort : '—', 'tc-chip'));
    var rt = a && a.runtime;
    var rtText = '—';
    if (rt && rt.state) {
      rtText = rt.state;
      if (rt.reset_reason) rtText += ' · ' + rt.reset_reason;
    }
    rows.push(supRow('Runtime', rtText, 'tc-chip'));
    // #475: a start-fresh request, shown only while one exists or has been handled
    // (so agents without one keep the three rows above). Closed wire fields, textContent.
    var fr = a && a.fresh_request;
    if (fr && fr.state) {
      var frText = fr.state;
      if (fr.requested_by) frText += ' · by ' + fr.requested_by;
      rows.push(supRow('Fresh start', frText, 'tc-chip'));
    }
    return rows;
  }

  // The one line for an agent's conversation size (#475); null when there is nothing to show.
  // The turn counter is cumulative (a fresh start does not reset it), and the line says so.
  function conversationSizeText(cv) {
    if (!cv || typeof cv.value !== 'number' || !isFinite(cv.value)) return null;
    var tokens = cv.basis === 'context_tokens';
    if (cv.scope === 'saved') {  // the saved reading may be out of date: say so, with its time
      return 'Conversation: ' + cv.value.toLocaleString('en-US') + ' tokens (saved reading, may be out of date; read ' +
        cv.at + ')';
    }
    var own = cv.scope === 'conversation';
    var text = 'Conversation: ' + cv.value.toLocaleString('en-US') +
      (own ? ' tokens in this conversation' : tokens ? ' tokens of context' : ' turns in total');
    if (own) {  // the wrapper's own reading: the share only when the stream stated the window
      text += ' (' + (typeof cv.percent === 'number' ? cv.percent + '% of ' + Number(cv.window).toLocaleString('en-US') + ', ' : '') +
        'read ' + cv.at + ')';
    }
    if (cv.warn === true) {
      text += ' - over ' + Number(cv.limit).toLocaleString('en-US') + ': ' +
        (tokens ? 'every turn re-sends it' : 'may count earlier conversations');
    }
    return text;
  }

  function capacitySummary(agent) {
    var cap = agent.capacity || {};
    var wrap = el('div', 'tc-cap-summary');
    var badges = el('div', 'tc-cap-badges');
    badges.appendChild(capProviderBadge(cap, agent));
    badges.appendChild(capConfidenceChip(cap.confidence));
    if (cap.plan_type) badges.appendChild(el('span', 'tc-chip', cap.plan_type));
    wrap.appendChild(badges);
    var meta = [];
    if (cap.limit_id) meta.push(cap.limit_id);
    if (cap.rate_limit_reached_type) meta.push(cap.rate_limit_reached_type);
    if (cap.confidence === 'stale') meta.push('stale budget');
    else if (cap.confidence === 'unknown') meta.push(cap.reason || 'budget unknown');
    wrap.appendChild(el('div', 'tc-cap-meta', meta.join(' · ') || 'provider budget'));
    return wrap;
  }

  function capacityWindowRow(label, win, note) {
    var shownLabel = label;
    if (win && win.label && win.label !== '5h' && label !== 'Weekly rate limit') shownLabel += ' · ' + win.label;
    var pct = capNum(win, 'used_pct');
    return bigMeter(shownLabel, pct, note);
  }

  // Capacity meter block (7px track). Reuses .tc-meter-fill for the fill+state.
  function bigMeter(label, pct, note) {
    var wrap = el('div', 'tc-cap-block');
    var head = el('div', 'tc-cap-head');
    head.appendChild(el('span', 'tc-cap-label', label));
    head.appendChild(el('span', 'tc-cap-value', pct === null || pct === undefined ? '—' : (Math.round(pct) + '%')));
    wrap.appendChild(head);
    var track = el('div', 'tc-cap-track');
    var fill = el('div', 'tc-meter-fill ' + meterClass(pct));
    fill.style.width = meterWidth(pct);
    track.appendChild(fill);
    wrap.appendChild(track);
    wrap.appendChild(el('div', 'tc-cap-note', note));
    return wrap;
  }
  // Padded detail card with a section-label title (Current work / Capacity / …).
  function detailCard(title) {
    var card = el('div', 'tc-card tc-detail-card');
    card.appendChild(el('div', 'tc-section-label', title));
    return card;
  }
  // Clipped detail card whose title sits in a bordered head (list-style cards).
  function detailCardBordered(title) {
    var card = el('div', 'tc-card tc-card-clip');
    var head = el('div', 'tc-detail-card-head');
    head.appendChild(el('div', 'tc-section-label', title));
    card.appendChild(head);
    return card;
  }

  // --- agent-detail data derivations (all envelope-derived, textContent) ---

  // The newest open thread where this agent is the opener or next_owner, used
  // for the current-work tags (mission / wp / peer).
  function threadMetaForAgent(root, name) {
    var threads = (root && root.threads) || [];
    var best = null;
    for (var i = 0; i < threads.length; i++) {
      var t = threads[i];
      var owner = t.next_owner;
      var involved = t.opener === name ||
        owner === name ||
        (isArray(owner) && owner.indexOf(name) >= 0);
      if (!involved) continue;
      if (!best) best = t;   // threads are newest-first on the wire
    }
    if (!best) return null;
    // The peer is the OTHER of the thread's two fixed endpoints. Falls back to
    // omitting the tag (falsy) when there is no distinct peer.
    var peer = (name === best.opener) ? best.opener_peer : best.opener;
    if (!peer) peer = null;
    return { mission: best.mission, wp_id: best.wp_id, peer: peer };
  }

  function firstThreadForAgent(root, name) {
    var threads = (root && root.threads) || [];
    for (var i = 0; i < threads.length; i++) {
      var t = threads[i];
      var owner = t.next_owner;
      if (t.opener === name || owner === name ||
        (isArray(owner) && owner.indexOf(name) >= 0)) return t.request_id;
    }
    return threads.length ? threads[0].request_id : null;
  }

  // Recent messages involving this agent (from root.recent — envelope only).
  function recentForAgent(root, name) {
    var recent = (root && root.recent) || [];
    var out = [];
    for (var i = 0; i < recent.length && out.length < 5; i++) {
      var m = recent[i];
      if (m.from === name || m.to === name) out.push(m);
    }
    return out;
  }

  // ------------------------------------------------------------ shared empty state
  function emptyState(title, sub) {
    var box = el('div', 'tc-empty');
    var badge = el('div', 'tc-empty-badge');
    badge.appendChild(checkIcon());
    box.appendChild(badge);
    box.appendChild(el('div', 'tc-empty-title', title));
    if (sub) box.appendChild(el('div', 'tc-empty-text', sub));
    return box;
  }

  // Stacked view header (h1 over subtitle) inside a .tc-view-head.
  function viewHead(title, sub) {
    var head = el('div', 'tc-view-head');
    var box = el('div');
    box.appendChild(el('h1', 'tc-h1', title));
    if (sub) box.appendChild(el('p', 'tc-subtitle', sub));
    head.appendChild(box);
    return head;
  }

  // ------------------------------------------------------------ icons (SVG)
  function iconPath(d, sw) {
    var svg = svgEl('svg', { width: 17, height: 17, viewBox: '0 0 24 24', fill: 'none',
      stroke: 'currentColor', 'stroke-width': sw || 1.9, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
    svg.setAttribute('class', 'tc-icon');
    var parts = isArray(d) ? d : [d];
    for (var i = 0; i < parts.length; i++) svg.appendChild(svgEl('path', { d: parts[i] }));
    return svg;
  }
  function navIconGrid() { return iconPath(['M3 3h7v7H3z', 'M14 3h7v7h-7z', 'M14 14h7v7h-7z', 'M3 14h7v7H3z']); }
  function navIconChat() { return iconPath('M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z'); }
  function navIconAlert() { return iconPath(['M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z', 'M12 9v4', 'M12 17h.01']); }
  function navIconFile() { return iconPath(['M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8l-6-6z', 'M14 2v6h6', 'M9 13h6', 'M9 17h6']); }
  function wrappedIcon() {
    var svg = iconPath('M4 8V6a2 2 0 0 1 2-2h2M16 4h2a2 2 0 0 1 2 2v2M20 16v2a2 2 0 0 1-2 2h-2M8 20H6a2 2 0 0 1-2-2v-2', 2);
    svg.setAttribute('width', '13'); svg.setAttribute('height', '13');
    svg.setAttribute('class', 'tc-icon tc-agent-wrapped');
    // SVG-native tooltip (v0.76.0): a <title> child, since an inline SVG ignores
    // the HTML title attribute. Explains the otherwise-mysterious bracket icon.
    var t = document.createElementNS(SVG_NS, 'title');
    t.textContent = 'Supervised — auto-managed (launched & restarted) by the supervisor';
    svg.appendChild(t);
    return svg;
  }
  function arrowIcon() {
    var svg = iconPath('M5 12h14M13 6l6 6-6 6', 2.2);
    svg.setAttribute('width', '12'); svg.setAttribute('height', '12');
    svg.setAttribute('class', 'tc-icon tc-feed-arrow');
    return svg;
  }
  function backIcon() {
    var svg = iconPath('M19 12H5M11 18l-6-6 6-6', 2);
    svg.setAttribute('width', '15'); svg.setAttribute('height', '15');
    svg.setAttribute('class', 'tc-icon');
    return svg;
  }
  function checkIcon() {
    var svg = iconPath('M20 6L9 17l-5-5', 2.2);
    svg.setAttribute('width', '22'); svg.setAttribute('height', '22');
    svg.setAttribute('class', 'tc-icon');
    return svg;
  }

  // ------------------------------------------------------------ data fetching
  function fetchSession(cb) {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (sessionPending === requestKey) return;
    sessionPending = requestKey;
    fetch(rootUrl('/api/session', projectId), { cache: 'no-store' }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (sessionPending === requestKey) sessionPending = null;
      if (!rootPayloadMatches(data, projectId, generation)) return;
      stampAuxPayload(data);
      if (data && data.csrf_token) {
        actionSession.enabled = true;
        actionSession.token = data.csrf_token;
      } else {
        actionSession.enabled = false;
        actionSession.token = null;
      }
      if (cb) cb();
      if (state.view === 'sessions' || state.view === 'lead-chat') renderActiveViewFromPoll();
    }).catch(function () {
      if (sessionPending === requestKey) sessionPending = null;
      if (projectId !== currentRootId() || generation !== rootGeneration) return;
      actionSession.enabled = false;
      actionSession.token = null;
      if (cb) cb();
    });
  }

  function fetchIntents() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (intentsPending === requestKey) return null;
    intentsPending = requestKey;
    return fetch(rootUrl('/api/intents', projectId)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (intentsPending === requestKey) intentsPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      var previousIntents = intentsSignature();
      stampAuxPayload(data);
      intentsData = data;
      refreshIntentsCard();
      if (state.view === 'attention' && previousIntents !== intentsSignature() &&
          (data.items || []).some(function (item) { return typeof item.unsent_answer === 'string'; })) {
        renderActiveViewFromPoll();
      }
      var deniedAnswer = false;
      Object.keys(queuedAnswers).forEach(function (questionId) {
        if (answerQueueError(questionId)) deniedAnswer = true;
      });
      if (deniedAnswer && (state.view === 'attention' || state.view === 'lead-chat')) renderActiveView();
    }).catch(function () {
      if (intentsPending === requestKey) intentsPending = null;
    });
  }

  // Lead chat and Sessions both draw the "Queued writes" card from /api/intents. When that feed
  // answers, only that card is replaced, in place, and only if what it shows changed: the editor,
  // its draft and the scroll position are never touched, so the open answer form needs no guard.
  // If the card is not on screen yet (the view was not drawn), the view is drawn as usual.
  function intentsSignature() {
    return JSON.stringify([(intentsData && intentsData.target_root_label) || '',
      (intentsData && intentsData.items) || []]);
  }
  function refreshIntentsCard() {
    if (state.view !== 'sessions' && state.view !== 'lead-chat') return;
    var sig = intentsSignature();
    if (sig === intentsShownSig) return;
    var main = document.getElementById('main');
    var old = main && main.querySelector ? main.querySelector('.tc-intents-card') : null;
    if (!old || !old.parentNode) { renderActiveViewFromPoll(); return; }
    old.parentNode.replaceChild(intentSummaryStrip(), old);
  }

  function postIntent(envelope, retried, onQueued, onRejected) {
    if (!actionSession.enabled || !actionSession.token || actionSession.pending) return;
    var projectId = currentRootId();
    var generation = rootGeneration;
    actionSession.pending = true;
    actionSession.error = '';
    fetch(rootUrl('/api/intent', projectId), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': actionSession.token,
      },
      body: JSON.stringify(envelope),
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        return { status: r.status, ok: r.ok, data: data };
      });
    }).then(function (res) {
      if (projectId !== currentRootId() || generation !== rootGeneration) return;
      actionSession.pending = false;
      if (res.status === 403 && res.data && res.data.error === 'bad_csrf' && !retried) {
        fetchSession(function () { postIntent(envelope, true, onQueued, onRejected); });
        return;
      }
      if (!res.ok) {
        actionSession.error = (res.data && (res.data.detail || res.data.error)) || 'intent rejected';
        if (onRejected) onRejected(actionSession.error);
      } else {
        if (!rootPayloadMatches(res.data, projectId, generation)) {
          actionSession.error = 'project response mismatch';
          renderActiveView();
          return;
        }
        actionSession.error = 'Queued ' + (res.data.intent_id || 'intent');
        if (onQueued) onQueued(res.data);
        fetchIntents();
        fetchAttention();
      }
      if (state.view === 'sessions' || state.view === 'attention'
        || state.view === 'lead-chat') renderActiveView();
    }).catch(function () {
      if (projectId !== currentRootId() || generation !== rootGeneration) return;
      actionSession.pending = false;
      actionSession.error = 'network error';
      if (state.view === 'sessions' || state.view === 'attention'
        || state.view === 'lead-chat') renderActiveView();
    });
  }

  function postLeadChat(payload, retried, onQueued, onRejected) {
    if (!actionSession.enabled || !actionSession.token || actionSession.pending) return;
    var projectId = currentRootId();
    var generation = rootGeneration;
    actionSession.pending = true;
    actionSession.error = '';
    fetch(rootUrl('/api/lead-chat', projectId), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': actionSession.token,
      },
      body: JSON.stringify(payload),
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (data) {
        return { status: r.status, ok: r.ok, data: data };
      });
    }).then(function (res) {
      if (projectId !== currentRootId() || generation !== rootGeneration) return;
      actionSession.pending = false;
      if (res.status === 403 && res.data && res.data.error === 'bad_csrf' && !retried) {
        fetchSession(function () { postLeadChat(payload, true, onQueued, onRejected); });
        return;
      }
      if (!res.ok) {
        actionSession.error = (res.data && (res.data.detail || res.data.error))
          || 'lead chat rejected';
        if (onRejected) onRejected(actionSession.error);
      } else {
        if (!rootPayloadMatches(res.data, projectId, generation)) {
          actionSession.error = 'project response mismatch';
          renderActiveView();
          return;
        }
        actionSession.error = res.data && res.data.message_id
          ? 'Sent ' + res.data.message_id
          : 'Queued ' + (res.data.intent_id || 'lead chat');
        if (onQueued) onQueued(res.data);
        if (res.data && res.data.intent_id) fetchIntents();
        fetchLeadChat();
        fetchAttention();
      }
      if (state.view === 'lead-chat' || state.view === 'attention') renderActiveView();
    }).catch(function () {
      if (projectId !== currentRootId() || generation !== rootGeneration) return;
      actionSession.pending = false;
      actionSession.error = 'network error';
      if (state.view === 'lead-chat') renderActiveView();
    });
  }

  function fetchState() {
    // In-flight guard (P2-4): only one /api/state at a time. If a scan takes
    // slow, stacked requests could commit out of arrival order and move the
    // console backwards; the guard + the per-response sequence check below
    // (drop anything older than the newest committed) prevent that.
    if (statePending) return null;
    statePending = true;
    var seq = ++stateSeq;
    return fetch('/api/state').then(function (r) {
      // r.ok guard (P3): on a non-2xx, keep the last-good lastState rather than
      // blanking the view to an error object / "Loading…".
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      statePending = false;
      if (!data) return;                       // non-ok — keep last-good
      if (seq < stateCommitted) return;        // stale response — drop (P2-4)
      stateCommitted = seq;
      var previousAsOf = pageAsOf(), wasStale = pollingStatus().label === 'Stale';
      stampStatePayload(data);
      keepLastGoodRoots(data);
      if (state.view !== 'lead-chat' && isEditingAction() && wasStale) { drawSkipped = true; drawnAsOf = previousAsOf; }
      var hadState = !!lastState;
      lastState = data;
      var projectChanged = reconcileProjectSelection();
      updateFreshFeed(data);
      if (!hadState || projectChanged) fetchRootPayloads();
      // Refetch the open transcript so new replies land (P2-2): force past the
      // cache; the fetch caches only 200s and re-validates a prior 404.
      if (state.view === 'sessions' && state.sessionRid) {
        fetchThread(state.sessionRid, true);
      }
      if (state.view === 'lead-chat' || !isEditingAction()) { drawSkipped = false; drawnAsOf = null; }
      if (state.view !== 'lead-chat') renderActiveViewFromPoll();
      renderChrome();
    }).catch(function () { statePending = false; /* transient — retry next tick */ });
  }

  // Track which recent-feed ids are newly-arrived, so the rail can animate them
  // in exactly once (mirrors the prototype's fresh-item behavior on real data).
  function updateFreshFeed(data) {
    freshFeedIds = {};
    var rs = data.roots || [];
    var root = null;
    for (var ri = 0; ri < rs.length; ri++) {
      if (rs[ri].project_id === state.selectedRootId) {
        root = rs[ri];
        break;
      }
    }
    if (!root) root = rs[0];
    var recent = (root && root.recent) || [];
    var nextSeen = {};
    for (var i = 0; i < recent.length; i++) {
      var id = recent[i].id;
      if (!id) continue;
      nextSeen[id] = true;
      if (!seenFeedIds[id] && Object.keys(seenFeedIds).length) freshFeedIds[id] = true;
    }
    seenFeedIds = nextSeen;
  }

  function fetchAttention() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (attentionPending === requestKey) return null;
    attentionPending = requestKey;
    return fetch(rootUrl('/api/attention', projectId)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (attentionPending === requestKey) attentionPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      stampAuxPayload(data);   // monotonic freshness + server-time anchor (#207)
      attentionData = data;
      renderSidebar();  // count badge
      if (state.view === 'attention') renderActiveViewFromPoll();
    }).catch(function () {
      if (attentionPending === requestKey) attentionPending = null;
    });
  }

  function fetchLeadChat() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (leadChatPending === requestKey) return null;
    leadChatPending = requestKey;
    return fetch(rootUrl('/api/lead-chat', projectId)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (leadChatPending === requestKey) leadChatPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      stampAuxPayload(data);
      var nextHash = leadChatPayloadFingerprint(data);
      var changed = leadChatPayloadHash !== nextHash;
      leadChatPayloadHash = nextHash;
      leadChatData = data;
      renderSidebar();
      if (changed && state.view === 'lead-chat') renderActiveViewFromPoll();
    }).catch(function () {
      if (leadChatPending === requestKey) leadChatPending = null;
    });
  }

  function fetchLearning() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (learningPending === requestKey) return;
    var url = rootUrl('/api/learning?status=active&limit=100', projectId);
    learningPending = requestKey;
    return fetch(url).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (learningPending === requestKey) learningPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      stampAuxPayload(data);
      learningData = data;
      renderSidebar();
      if (state.view === 'learning') renderActiveViewFromPoll();
    }).catch(function () {
      if (learningPending === requestKey) learningPending = null;
    });
  }

  function fetchOnboarding() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (onboardingPending === requestKey) return;
    var url = rootUrl('/api/onboarding?limit=50', projectId);
    onboardingPending = requestKey;
    return fetch(url).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (onboardingPending === requestKey) onboardingPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      stampAuxPayload(data);
      onboardingData = data;
      renderSidebar();
      if (state.view === 'onboarding') renderActiveViewFromPoll();
    }).catch(function () {
      if (onboardingPending === requestKey) onboardingPending = null;
    });
  }

  function fetchGates() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (gatesPending === requestKey) return;
    gatesPending = requestKey;
    // PR #129 connector round-5 (console.js:4387): startEndpointPoll's `run`
    // does `Promise.resolve(request).then(scheduleNext, scheduleNext)` -
    // without this `return`, `request` is undefined and the NEXT poll is
    // scheduled immediately instead of after this fetch settles.
    return fetch(rootUrl('/api/gates', projectId)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (gatesPending === requestKey) gatesPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      // PR #129 connector round-5 (P1, console.js:4377, judgment call): a
      // failing poll keeps this last-good payload forever with no
      // _receivedAt to age it out - stamp it like every other polled
      // payload so auxPayloadFresh() below can tell a live gate list from
      // one an outage froze indefinitely.
      stampAuxPayload(data);
      gatesData = data;
      renderSidebar();
      if (state.view === 'gates') renderActiveViewFromPoll();
    }).catch(function () {
      if (gatesPending === requestKey) gatesPending = null;
    });
  }

  function fetchRiskRegister() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (riskRegisterPending === requestKey) return;
    riskRegisterPending = requestKey;
    // PR #129 connector round-5 (console.js:4387): same missing-return as
    // fetchGates - startEndpointPoll needs this promise back to wait for it.
    return fetch(rootUrl('/api/risk-register', projectId)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (riskRegisterPending === requestKey) riskRegisterPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      // PR #129 connector finding: unlike every other payload with relative
      // ages, this fetch skipped stampAuxPayload, so risk items never got
      // _receivedAt and the 1s updateAges loop kept reconstructing the same
      // (zero-elapsed) age - every displayed age froze at fetch time.
      stampAuxPayload(data);
      riskRegisterData = data;
      renderSidebar();
      if (state.view === 'risk-register') renderActiveViewFromPoll();
    }).catch(function () {
      if (riskRegisterPending === requestKey) riskRegisterPending = null;
    });
  }

  function fetchOwnership() {
    var projectId = currentRootId();
    var generation = rootGeneration;
    var requestKey = rootRequestKey(projectId, generation);
    if (ownershipPending === requestKey) return;
    ownershipPending = requestKey;
    return fetch(rootUrl('/api/ownership', projectId)).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (ownershipPending === requestKey) ownershipPending = null;
      if (!data || !rootPayloadMatches(data, projectId, generation)) return;
      ownershipData = data;
      renderSidebar();
      if (state.view === 'ownership') renderActiveViewFromPoll();
    }).catch(function () {
      if (ownershipPending === requestKey) ownershipPending = null;
    });
  }

  function fetchArchivedThreads(reset) {
    if (archivedState.loading) return;
    var projectId = currentRootId();
    var generation = rootGeneration;
    if (!projectId) return;
    archivedState.loading = true;
    archivedState.error = '';
    if (reset) {
      archivedState.items = [];
      archivedState.nextCursor = null;
      archivedState.stale = false;
    }
    if (state.view === 'sessions') renderActiveView();
    var url = rootUrl('/api/threads?state=closed&limit=50', projectId);
    if (!reset && archivedState.nextCursor) {
      url += '&cursor=' + encodeURIComponent(archivedState.nextCursor);
    }
    fetch(url, { cache: 'no-store' }).then(function (r) {
      return r.json().then(function (data) { return { ok: r.ok, data: data }; });
    }).then(function (res) {
      if (archivedState.root !== projectId || generation !== rootGeneration) return;
      archivedState.loading = false;
      var data = res.data || {};
      if (!res.ok || data.error || !rootPayloadMatches(data, projectId, generation)) {
        archivedState.error = data.detail || data.error || 'archived threads unavailable';
        archivedState.items = reset ? [] : archivedState.items;
        archivedState.nextCursor = null;
      } else {
        stampAuxPayload(data);
        var items = data.items || [];
        archivedState.items = reset ? items : archivedState.items.concat(items);
        archivedState.nextCursor = data.next_cursor || null;
        archivedState.count = typeof data.total_count === 'number' ? data.total_count : archivedState.count;
        archivedState.stale = false;
      }
      if (state.view === 'sessions') renderActiveView();
    }).catch(function () {
      if (archivedState.root !== projectId || generation !== rootGeneration) return;
      archivedState.loading = false;
      archivedState.error = 'archived threads unavailable';
      if (state.view === 'sessions') renderActiveView();
    });
  }

  // Fetch the SELECTED root's transcript (P2-5): pass ?root=<project_id> and key the
  // cache by root+rid so a same-request_id thread in another root can't bleed.
  // Only successful 200 payloads are cached (P2-2); a 404 sets a transient
  // not-found marker that the data poll re-validates, so new replies appear.
  // `force` (used by the poll refresh and "Refresh now") bypasses the cache only, never the
  // in-flight guard: a forced call while a request is out marks it "ask again when it lands"
  // instead of starting a second one, so requests cannot stack, and every request carries a
  // number so an answer older than the one already on screen is dropped.
  function fetchThread(rid, force) {
    if (!rid) return;
    var projectId = currentRootId();
    var generation = rootGeneration;
    var key = threadKey(rid);  // single source of truth (matches transcriptCard read)
    var pendingKey = key + '@' + generation;
    if (threadPending[pendingKey]) {
      if (force) threadAgain[pendingKey] = true;
      return;
    }
    if (!force && threadCache[key]) return;
    threadPending[pendingKey] = true;
    var seq = ++threadSeq;
    function landed() {
      delete threadPending[pendingKey];
      if (threadAgain[pendingKey]) {
        delete threadAgain[pendingKey];
        fetchThread(rid, true);
      }
    }
    var url = rootUrl('/api/thread/' + encodeURIComponent(rid), projectId);
    fetch(url).then(function (r) {
      if (r.status === 404) return { __notfound: true };
      if (!r.ok) return { __error: true };
      return r.json();
    }).then(function (data) {
      landed();
      if (projectId !== currentRootId() || generation !== rootGeneration) return;
      if (seq < (threadShownSeq[key] || 0)) return;   // older than the answer on screen: drop it
      if (!data || data.__notfound) {
        // 404 -> transient not-found; never cached as a permanent transcript.
        delete threadCache[key];
        threadNotFound[key] = true;
      } else if (data.__error) {
        // Non-404 error: keep any last-good payload; do NOT cache the error.
        return;
      } else if (!rootPayloadMatches(data, projectId, generation)) {
        return;
      } else {
        stampAuxPayload(data);
        threadCache[key] = data;
        delete threadNotFound[key];
      }
      threadShownSeq[key] = seq;
      if (state.view === 'sessions' && state.sessionRid === rid) renderActiveViewFromPoll();
    }).catch(function () {
      landed();
    });
  }

  function fetchRootPayloads() {
    fetchSession();
    fetchIntents();
    fetchAttention();
    fetchLeadChat();
    fetchLearning();
    fetchOnboarding();
    fetchGates();
    fetchRiskRegister();
    fetchOwnership();
  }

  // ------------------------------------------------------------ loops
  function clockTick() {
    state.now = serverNow();
    // Recompute server clock + relative ages without a network round-trip.
    var clock = document.querySelector('#topbar .tc-clock');
    if (clock) { clock.textContent = serverClockText(); titled(clock, pollingStatus().label === 'Stale' ? 'Time of the last data the page received, not the present time' : 'Server-provided UTC time; advanced only by monotonic elapsed time'); }
    updateDocumentTitle();
    var live = document.querySelector('#topbar .tc-live');
    if (live) {
      var poll = pollingStatus();
      live.className = 'tc-live is-' + poll.tone;
      live.setAttribute('title', poll.title);
      var label = live.querySelector ? live.querySelector('.tc-live-label') : null;
      if (label) label.textContent = poll.label;
    }
    // Advance age counters IN PLACE (B2a) — NEVER rebuild the DOM here, or the
    // transcript inner-scroll and any in-progress text selection are destroyed
    // every second. Only the DATA poll re-renders the view.
    updateAges();
    var emptyTitle = document.querySelector('#main .tc-attention .tc-empty-title');
    if (state.view === 'attention' && emptyTitle && emptyTitle.textContent === 'All clear' && !attentionFresh())
      renderActiveViewFromPoll();
    renderFreshness();   // a calm banner turns into a warning with no new response (#359)
    var leadReason = document.querySelector('.tc-lead-status-card .tc-lead-status-row:last-child .tc-lead-status-value');
    if (leadReason && leadReason.previousElementSibling && leadReason.previousElementSibling.textContent === 'Reason' && leadChatData && leadChatData.liveness && leadChatData.liveness.reason) leadReason.textContent = lastState && !stateFresh() ? leadChatData.liveness.reason.replace('lead heartbeat is fresh', 'lead heartbeat was fresh') : leadChatData.liveness.reason;
    var loading = document.querySelector('.tc-transcript-card .tc-empty-title');
    if (loading && (loading.textContent === 'Loading transcript…' || loading.textContent === 'Connection lost')) loading.textContent = lastState && !stateFresh() ? 'Connection lost' : 'Loading transcript…';
    // Flip the team-health summary when a poll outage ages state/attention past the
    // freshness window (v0.76.0): re-renders only the chrome (topbar/sidebar) + patches
    // the overview subtitle in place — never the scrollable grid/feed — and only when
    // the verdict actually changed.
    refreshHealthIfChanged();
  }

  // One request at a time for each feed and project, whoever starts it. Nobody waits for one that a project switch
  // replaced. /api/state covers every project, so it is never keyed by one.
  function tracked(fetcher, anyProject) {
    var flight = null;
    function screen() { return anyProject ? '' : rootRequestKey(currentRootId(), rootGeneration); }
    function call() {
      if (flight && flight.key === screen()) { flight.again = flight.again || clicked; return flight.done; }
      if (flight) flight.release();
      var mine = flight = { key: screen(), again: false };
      mine.done = new Promise(function (release) {
        function end() {
          if (flight === mine) flight = null;
          release(mine.again && mine.key === screen() ? call() : null);
        }
        mine.release = release;
        new Promise(function (resolve) { resolve(fetcher()); }).then(end, end);
      });
      return mine.done;
    }
    return call;
  }
  fetchState = tracked(fetchState, true);
  fetchAttention = tracked(fetchAttention);
  fetchLeadChat = tracked(fetchLeadChat);
  fetchIntents = tracked(fetchIntents);
  fetchGates = tracked(fetchGates);
  fetchRiskRegister = tracked(fetchRiskRegister);
  fetchLearning = tracked(fetchLearning);
  fetchOnboarding = tracked(fetchOnboarding);
  fetchOwnership = tracked(fetchOwnership);

  function startEndpointPoll(fetcher) {
    // One independent completion-driven loop per endpoint. A 9-second scan
    // therefore produces one request, then waits POLL_MS before the next; it
    // never queues four interval ticks behind the slow request (#207).
    function scheduleNext() { setTimeout(run, POLL_MS); }
    function run() {
      var request;
      try { request = fetcher(); }
      catch (e) { scheduleNext(); return; }
      Promise.resolve(request).then(scheduleNext, scheduleNext);
    }
    run();
  }

  // ------------------------------------------------------------ boot
  function boot() {
    loadPrefs();
    applyPrefs();
    renderChrome();
    // Fetch attention at boot AND poll it (P2-3), regardless of the initial
    // view: the sidebar count badge is the open-attention count and must be
    // current from the start, not blank until the Attention view is opened.
    startEndpointPoll(fetchState);
    startEndpointPoll(fetchAttention);
    startEndpointPoll(fetchLeadChat);
    startEndpointPoll(fetchIntents);
    // PR #129 connector round-2 finding (P1, console.js:4521): Gates and
    // Risk Register were fetched only on boot/root-entry or on navigating
    // to the view, then never again while it stayed open - CI could turn a
    // gate red, or a new dead letter/blocker could appear, and an operator
    // watching the screen would keep seeing the stale all-clear/count
    // indefinitely (displayed ages still advancing, making it LOOK live).
    // Same completion-driven loop as the other high-cadence feeds (#207 -
    // never queues a poll behind a slow request).
    startEndpointPoll(fetchGates);
    startEndpointPoll(fetchRiskRegister);
    // These payloads are view support, not high-cadence telemetry.
    fetchSession();
    fetchLearning();
    fetchOnboarding();
    setInterval(clockTick, CLOCK_MS);
  }

  if (typeof window !== 'undefined' && window.addEventListener) {
    window.addEventListener('popstate', restoreProjectFromHistory);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
