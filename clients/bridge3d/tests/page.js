// A page with the bridge on it, signed in to the player API in memory, for the tests of this module.
import { afterEach } from 'node:test';
import { EVENTS, createBridge } from '../src/bridge.js';
import { playApi, settle } from '../../web/tests/play-api.js';

export const REPLY = '他抬起頭。\n\n守門人：「門還開著。」\n\n你可以：再問一次／離開';

const open = [];
afterEach(() => { for (const bridge of open.splice(0)) bridge.close(); });     // a failed test leaves nothing running

/** A page with the bridge, signed in as `who`. Naps end at once unless `w.holdNaps`; the announcements' never do, nor what says that a turn takes long (`w.late`). */
export function page({ who = 'p_a', api = playApi({ ids: true }), npcNames = ['守門人', '鐵匠'], ...options } = {}) {
  const w = { api, log: [], naps: [], held: [], late: [], holdNaps: false, errors: [] };
  if (who) api.signIn(who);
  let n = 0;
  const sleep = (ms, signal) => new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(signal.reason); return; }
    signal?.addEventListener('abort', () => reject(signal.reason), { once: true });
    if (ms === 60000) { w.nextAnnouncements = resolve; return; }
    if (ms === 20001 || ms === 45001) { w.late.push([ms, resolve]); return; }
    w.naps.push(ms);
    if (w.holdNaps) w.held.push(resolve); else setImmediate(resolve);
  });
  w.wake = () => w.held.splice(0).forEach((go) => go());
  w.bridge = createBridge({ fetchImpl: api.fetch, npcNames, newId: () => `id${++n}`, sleep, recheckDelays: [5000, 20000, 59000], slowMs: [20001, 45001],
    logError: (e) => w.errors.push(e), ...options });
  open.push(w.bridge);
  for (const type of EVENTS) w.bridge.on(type, (e) => w.log.push([type, e]));
  w.of = (type) => w.log.filter(([t]) => t === type).map(([, e]) => e);
  return w;
}

/** Commit the newest turn and let its stream say so. */
export async function finish({ api }, text = REPLY, pieces = 2) {
  const stream = api.streams.at(-1);                            // (none where the turn is only asked for)
  api.commit(stream?.turnId ?? api.turnsOf('p_a').sort((a, b) => b.seq - a.seq)[0].id, text);
  stream?.now(pieces);
  await settle();
}
