// One sentence of the player's, from the press to its end, and everything that can happen to it at each moment in which the
// page waits for something. For both clients: `page` drives one (its own moments.test.js), here is what is tried and what has
// to be so whatever happened. Time is made here: it goes by when it is told to, also while a phone sleeps.
import assert from 'node:assert/strict';
import { LAST_TURN, playApi, settle } from './play-api.js';

/** The clock and the timers of a page. `pass(ms)`: awake, one timer after another. `sleep(ms)`: nothing runs, then all that is due. */
export function makeTime() {
  const kept = { setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout, setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval }, { now } = Date;
  let at = 1.8e12; let made = 0; let waiting = [];
  const put = (fn, ms, every, args) => { made += 1; waiting.push({ id: made, at: at + Math.max(0, Number(ms) || 0), fn: () => fn(...args), every }); return made; };
  const drop = (id) => { waiting = waiting.filter((x) => x.id !== id); };
  Object.assign(globalThis, { setTimeout: (fn, ms, ...a) => put(fn, ms, null, a), clearTimeout: drop, setInterval: (fn, ms, ...a) => put(fn, ms, Math.max(1, ms), a), clearInterval: drop });
  Date.now = () => at;
  async function due(until) {
    for (let n = 0; n < 4000; n += 1) {
      await settle(12);
      const next = waiting.filter((x) => x.at <= until).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!next) return;
      at = Math.max(at, next.at);
      if (next.every) next.at = at + next.every; else drop(next.id);
      next.fn();
    }
    throw new Error('time: no end of timers');
  }
  return { async pass(ms) { const to = at + ms; await due(to); at = Math.max(at, to); await settle(12); }, async sleep(ms) { at += ms; await due(at); }, end() { Object.assign(globalThis, kept); Date.now = now; } };
}

export const WORDS = '往前走';
const REOPENING = [503, 'server_busy', { details: { reason: 'maintenance' }, retry_after: 5 }];
/** (The server asks somebody else first whether the player may play: it has not looked at the turn yet.) */
const NOT_LOOKED = [503, 'server_busy', { retry_after: 2 }];
/** (Whoever asks: another look of the page may be the first.) */
const hold = (lost) => ({ hold: true, times: lost ? 2 : 50, ...(lost ? { before: 'network' } : {}) });

/** In which moment the page waits, and how it comes to that. `again`: something was sent before; `held(api, lost)`: what does not answer. */
export const MOMENTS = {
  'the turn of before is asked about': { held: (api, lost) => api.rule('GET /turns/t_1', hold(lost)) },
  'who is signed in is looked at': { held: (api, lost) => api.rule('GET /session', hold(lost)), first: (page) => page.look() },
  'it is on its way': { held: (api, lost) => api.rule('POST /turns', { hold: true, ...(lost ? { after: 'network' } : {}) }) },
  'it was refused, and goes again in a moment': { sent: { before: LAST_TURN } },
  'its answer was lost, and it goes again in a moment': { sent: { after: 'network' } },
  'refused, and it is asked where the player is': { sent: { before: REOPENING }, held: (api, lost) => api.rule('GET /me', hold(lost)) },
  'its answer was lost, and it is asked where the player is': { sent: { after: 'network' }, held: (api, lost) => api.rule('GET /me', hold(lost)) },
  'the turn of before is asked about once more': { held: (api, lost) => api.rule('GET /turns/t_1', hold(lost)), first: (page) => page.look() },
  'its answer was lost, then it was refused without a look at it': { sent: { after: 'network' }, then: { before: NOT_LOOKED } },
  'it was taken, and its answer is awaited': {},
  'the sign-in is another one, and is read again': { sent: { before: [403, 'csrf_failed'] }, held: (api, lost) => api.rule('GET /session', hold(lost)), at_once: true },
};
export const EVENTS = ['cancelled', 'two minutes go by', 'the phone sleeps', 'the answer is lost', 'the turn of before stands after all', 'cancelled, and the turn of before stands after all', 'cancelled, and nobody hears it at first', 'cancelled, and done all the same', 'cancelled, and pressed again at once', 'cancelled, and pressed again once that is over'];

/**
 * `page`: { api, time, say(), cancel(), look(), input(), sending(), text(), told(), travel(), dispose() } of a client that is signed in and shows
 * the turn t_1 of these very words, voided for no reason of theirs. `sending()`: whether the player has to wait.
 */
export async function through(page, moment, happens) {
  const { api, time } = page; const { held, first, sent, then, at_once: atOnce } = MOMENTS[moment];
  const mine = () => api.turnsOf('p_a').filter((x) => x.action === page.action);
  const others = () => mine().filter((x) => x.id !== 't_1');
  const alive = () => others().filter((x) => ['queued', 'running'].includes(x.status) && !x.cancelRequested);
  const lost = happens === 'the answer is lost';
  /** The server says at once what has ended. */
  const told = () => { for (const s of api.streams) if (!['queued', 'running'].includes(mine().find((x) => x.id === s.turnId)?.status ?? 'running')) s.now(); };
  const corrected = () => api.commit('t_1', '你回到村子。', { corrected: { code: 'corrected', message: '' } });
  if (sent) api.rule('POST /turns', sent);
  if (happens.endsWith('all the same')) api.atOnce = true;        // (at work already when it is cancelled)
  let waits = !sent || atOnce ? held?.(api, lost) : null;
  first?.(page); await settle(20);
  await page.say(); await settle(60);
  if (then) { api.rule('POST /turns', then); await time.pass(1500); }
  if (sent && !atOnce && held) { waits = held(api, lost); await time.pass(5500); }
  // ── it happens
  if (happens.endsWith('at first')) api.rule('DELETE /turns/', { before: 'network' });
  if (happens.startsWith('cancelled') && page.sending()) await page.cancel();
  if (happens.endsWith('at first')) { waits?.release(); await settle(60); }           // (what was on its way is answered at once)
  if (happens === 'two minutes go by') await time.pass(125000);
  if (happens === 'the phone sleeps') await time.sleep(180000);
  if (happens.endsWith('stands after all')) { corrected(); page.look(); await settle(60); }
  if (happens.includes('pressed again')) { if (happens.endsWith('over')) { await time.pass(4000); told(); await settle(60); } if (!page.sending()) await page.say(); await settle(60); }
  if (lost) { if (waits) waits.release(); else { api.rule('POST /turns', { after: 'network' }); await time.pass(5500); } }
  await time.pass(4000);
  told(); await settle(60);
  // ── what the page says now is so
  const checking = moment.startsWith('the turn of before') || happens.endsWith('stands after all');
  if (checking) assert.equal(api.posts().length, 1, 'no repeat of a doubtful turn');
  const where = `${moment} / ${happens}`;
  const says = page.text();
  if (/已取消|未送出/.test(says) && !/不確定/.test(says)) assert.deepEqual(alive().map((x) => x.id), [], `${where}: said not to have been sent: ${says.slice(-200)}`);
  if (others().length && others().every((x) => x.status === 'voided') && !page.sending()) assert.doesNotMatch(says, /不確定/, `${where}: it is known what became of it`);
  const again = happens.includes('pressed again');              // (they want it after all: it may be under way, or done)
  if (again) await time.pass(4000);
  else if (happens.startsWith('cancelled') || happens.includes('minutes') || happens.includes('sleeps')) {
    assert.ok(!page.sending() || alive().length + others().filter((x) => x.cancelRequested).length > 0, `${where}: they still wait, and for nothing`);
    if (!page.sending() && !others().length && !checking && !page.again()) assert.equal(page.input(), WORDS, `${where}: the words are not back`);
  }
  // ── everything goes on: what was held is answered, late; the server ends what it has
  for (let i = 0; i < 6; i += 1) {
    waits?.release(); api.releaseAll(); await time.pass(9000); page.look(); await settle(40);
    for (const x of others()) if (['queued', 'running'].includes(x.status)) { if (x.cancelRequested && !happens.endsWith('all the same')) api.void(x.id, 'cancelled'); else if (x.cancelRequested || i > 1) api.commit(x.id, '好。'); }
    told();
    await settle(60);
  }
  await time.pass(130000); page.look(); await settle(80);
  // ── the end
  const done = mine().filter((x) => x.status === 'committed');
  assert.ok(done.length <= 1, `${where}: done ${done.length} times: ${done.map((x) => x.id)}`);
  if (happens === 'cancelled' || happens.endsWith('at first')) assert.deepEqual(done.map((x) => x.id), [], `${where}: it was cancelled, and done`);
  assert.equal(page.sending(), false, `${where}: the page never came to an end`);
  if (done.length) assert.equal(page.input(), '', `${where}: done, and still in the input as if it were not`);
  else assert.ok(page.input() === WORDS || page.again() || (checking && page.input() === '' && api.posts().length === 1), `${where}: not done, and the words are gone`);
  assert.equal(new Set(api.posts().map((r) => r.body.client_turn_id)).size <= (again ? 3 : 2), true);
}

/** A server with the player p_a. */
export const server = () => { const api = playApi({ ids: true }); api.signIn('p_a'); return api; };
