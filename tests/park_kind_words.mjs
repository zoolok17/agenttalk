// Prints what both web consoles say for each park kind named on the command line, as JSON.
// Used by tests/test_1297_outage_words.py, so one table covers the consoles and the Python readers.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { NOW, agent, epochIn } from './console2_fixtures.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const staticDir = path.join(here, '..', 'src', 'agenttalk', 'web_static');
const src = fs.readFileSync(path.join(staticDir, 'console.js'), 'utf8');

function extract(name) {
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('function not found in console.js: ' + name);
  let depth = 0;
  for (let j = src.indexOf('{', start); j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) return src.slice(start, j + 1); }
  }
  throw new Error('unbalanced braces for ' + name);
}
// eslint-disable-next-line no-new-func
const classic = new Function(extract('parkTime') + extract('parkedStateInfo') + 'return parkedStateInfo;')();
const model = createRequire(import.meta.url)('../src/agenttalk/web_static/console2-model.js');

const words = {};
for (const kind of process.argv.slice(2)) {
  const park = { present: true, state: 'parked', fresh: true, window: null, reset_epoch: null, wake_epoch: null,
    message_id: 'm-1', parked_at: null, age_seconds: 12, kind, next_try_epoch: epochIn(900), park_rev: 1 };
  const info = classic(park);
  const view = model.agentView(
    { ...agent('seat', { state: 'rate_limited_or_outage', since: 600 }), usage_limit_park: park },
    { nowMs: NOW, generatedMs: NOW, recent: [], teamIds: [], project: 'p', known: ['p'], tz: 'utc' });
  words[kind] = { label: info.label, desc: info.desc, line: view.line };
}
console.log(JSON.stringify(words));
