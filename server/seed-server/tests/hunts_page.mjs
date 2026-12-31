// For test_play_hunts_page.py: what the 3D page does about the foes of its scene and what is drunk there (the bridge, clients/shell/src/hunts.js, loop.js), against the server of that
// test. One line of JSON in for each command, one out for each thing that happens. No time goes by here but by the test's word (`wait`).
import { createInterface } from 'node:readline';
import { createBridge } from '../../../clients/bridge3d/src/bridge.js';
import { createHunts } from '../../../clients/shell/src/hunts.js';
import { createLoop } from '../../../clients/shell/src/loop.js';

let { base, cookie, origin } = JSON.parse(process.argv[2]);
let cut = false;                                              // the network is away
let next = null;                                              // what becomes of the next answer to a `won` or a drink (`of`: '+': to a beginning): 'lost', or 'bare' (its X-Seed-View-Checked is taken away)
let clock = 0;
const going = [];
const out = (line) => process.stdout.write(`${JSON.stringify(line)}\n`);

async function fetchImpl(path, init = {}) {
  if (cut) throw new TypeError('no network');
  const { signal, credentials, cache, redirect, ...rest } = init;
  const asks = /\/(hunts|drinks)/.test(path) ? path.replace(/h_[0-9a-f]+/, 'h').replace('/play/v1/hunts', '').replace('/play/v1/', '') : null;
  const res = await fetch(base + path, { ...rest, signal, headers: { ...init.headers, Cookie: cookie, Origin: origin } });
  const body = await res.arrayBuffer();
  if (asks !== null) out({ asked: asks || '+', status: res.status });
  const headers = new Headers(res.headers);
  if (asks !== null && next && (next.of === '+' ? asks === '' : /won$|drinks$/.test(asks))) {
    const [{ what }] = [next, next = null];
    if (what === 'lost') throw new TypeError('the answer is lost');
    headers.delete('X-Seed-View-Checked');
  }
  return new Response(res.status === 204 ? null : body, { status: res.status, headers });
}
const life = new AbortController();
const bridge = createBridge({ fetchImpl, now: () => clock, sleep: (ms, signal) => new Promise((yes, no) => { const t = setTimeout(yes, Math.max(10, ms / 50)); signal?.addEventListener('abort', () => { clearTimeout(t); no(signal.reason); }); }), logError: (e) => out({ error: String(e) }) });
const hunts = createHunts({ bridge, signal: life.signal, now: () => clock, wait: (ms) => new Promise((yes) => { going.push(() => { clock += ms; yes(); }); out({ wait: ms }); }),
  got: ({ got, left }, last) => out({ got, left, last }), enough: (name) => out({ enough: name }) });
const loop = createLoop({ bridge, here: new Set(), signed: () => bridge.state.status === 'ready' || null, code: () => null, held: () => null, shown: () => [], tell: () => {}, signal: life.signal, now: () => clock,
  wait: (ms) => new Promise((yes) => { going.push(() => { clock += ms; yes(); }); out({ wait: ms }); }) });
bridge.on('state', (s) => out({ status: s.status, money: s.bag?.money ?? null, left: s.hunts?.values().next().value?.left ?? null }));

const does = {
  drank: ({ n }) => { loop.drank((ok) => out({ drunk: n, ok })); }, began: ({ foe }) => hunts.began(foe), beaten: ({ foe }) => hunts.beaten(foe),
  cut() { cut = true; bridge.locate(); bridge.locate(); }, back() { cut = false; }, next: (c) => { next = c; }, read: () => bridge.locate(), base: (c) => { base = c.base; },
  go() { going.shift()?.(); }, connect: () => bridge.connect(), end: () => process.exit(0),
};
createInterface({ input: process.stdin }).on('line', (line) => { const c = JSON.parse(line); does[c.do](c); });
await bridge.connect();
out({ ready: true });
