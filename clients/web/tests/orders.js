// The five ways in which the server says what became of a sentence: the answer to the send, to its cancellation, the turn
// read by itself, the list of the turns, and the stream. In every story each of them does not come at all, or a later one
// comes before an earlier one, which then says how things were. For both clients (`page`: moments.js).
import assert from 'node:assert/strict';
import { settle } from './play-api.js';
import { WORDS } from './moments.js';

const KINDS = { send: 'POST /turns', cancel: 'DELETE /turns/', turn: /^GET \/turns\/t_\d+$/, list: /^GET \/turns$/, stream: /^GET \/turns\/t_\d+\/events$/ };
const NAMES = Object.keys(KINDS);
export const ORDERS = [{ name: 'as they come', held: [] }, ...NAMES.map((x) => ({ name: `${x} never comes`, held: [x], never: true })),
  ...NAMES.flatMap((x) => NAMES.filter((y) => y !== x).map((y) => ({ name: `${y} before ${x}`, held: [x, y] })))];

/** What happens. `more`: the same words are sent again as soon as the page lets them, while the first turn is not over yet. `lost`: the answer to the send does not come. `running`: it is at work at once, so a cancellation only asks. */
export const STORIES = {
  'cancelled, its answer lost': { lost: true, cancel: true },
  'cancelled, its answer lost, at work already': { lost: true, cancel: true, running: true },
  'cancelled while it is taken': { cancel: true, running: true },
  'cancelled, and signed in again': { cancel: true, running: true, again: true },
  'cancelled, and done all the same': { lost: true, cancel: true, running: true, done: true },
  'cancelled, done all the same, and said again before that is known': { lost: true, cancel: true, running: true, done: true, more: true },
  'cancelled, and said again before that is known': { lost: true, cancel: true, running: true, more: true },
  'its answer lost': { lost: true, running: true },
  'the turn of before stands after all': { lost: true, running: true, stands: true },
};

export async function inOrder(page, story, { name, held, never = false }) {
  const { api, time } = page; const { lost, cancel, running = false, again, done, stands, more } = STORIES[story];
  const where = `${story} / ${name}`;
  const mine = () => api.turnsOf('p_a').filter((x) => x.action === page.action); const others = () => mine().filter((x) => x.id !== 't_1');
  const over = (x) => ['committed', 'voided'].includes(x.status);
  const told = () => { for (const s of api.streams) if (mine().some((x) => x.id === s.turnId && over(x))) s.now(); };
  api.atOnce = running;
  const rules = held.map((x) => api.rule(KINDS[x], { hold: true, times: never ? 99 : 1 }));
  if (lost && !held.includes('send')) api.rule('POST /turns', { after: 'network' });
  /** The server goes on: what it was asked to drop is dropped, what is done is done. */
  let slow = Boolean(stands); let wait = Boolean(more); let first = null;                                 // (what only repeats a turn that stands is at work long enough to be dropped)
  const works = () => { for (const x of others()) if (!over(x)) { if (wait || (slow && !x.cancelRequested)) continue; if (more && x !== first) { api.commit(x.id, '第二次的回答。'); continue; } if (x.cancelRequested && !done) api.void(x.id, 'cancelled'); else if (x.cancelRequested || !cancel) api.commit(x.id, '第二次的回答。'); } told(); };

  await page.say(); await settle(60);
  if (cancel) { await time.pass(500); await page.cancel(); }
  let typed = false;
  if (more) { for (let i = 0; i < 40 && page.sending(); i += 1) await time.pass(200); assert.equal(page.sending(), false, where); assert.equal(page.input(), '', where); first = others()[0] ?? null;
    typed = !!page.blocked?.();           // when the bridge is busy the new typing never leaves the input
    const posts = api.posts().length;
    await page.say(); await time.pass(1500);
    assert.equal(api.posts().length, posts, where); assert.ok(api.turnsOf('p_a').filter((x) => !over(x)).length <= 1, where); wait = false; }
  if (again) { api.signIn('p_a'); page.look(); await settle(60); }
  if (stands) { assert.equal(api.posts().length, 1, where); api.commit('t_1', '第一次的回答。', { corrected: { code: 'corrected', message: '' } }); page.look(); await settle(60); }
  await time.pass(4500);
  for (const r of never ? [] : rules.toReversed()) { r.release(); await time.pass(300); works(); await time.pass(1200); }        // (the later one first)
  // ── thirty seconds later at most they can go on, whatever did not come
  for (let i = 0; i < 12; i += 1) { works(); await time.pass(2500); }
  slow = false;
  if (cancel || others().every(over)) assert.equal(page.sending(), false, `${where}: they still wait: ${page.text()}`);
  const asked = () => api.requests.filter((r) => r.line.startsWith('DELETE /turns/') && [200, 202, 409].includes(r.status));
  if (cancel && others().length) assert.ok((more ? [first].filter(Boolean) : others()).every((x) => x.cancelRequested || x.status === 'voided'), `${where}: it was never cancelled: ${others().map((x) => x.status)}; asked ${asked().length} times`);
  // ── what never came does come in the end; everything is over, and what the page says is so
  rules.forEach((r) => r.stop()); api.releaseAll();
  for (let i = 0; i < 4; i += 1) { works(); page.look(); await time.pass(9000); }
  await time.pass(70000); page.look(); await time.pass(3000);
  const now = mine().filter((x) => x.status === 'committed');
  assert.ok(now.length <= 1, `${where}: done ${now.length} times: ${now.map((x) => x.id)}`);
  assert.equal(page.sending(), false, `${where}: no end: ${page.text()}`);
  const says = `${page.text()}\n${page.told()}`;
  assert.doesNotMatch(says, /排隊中|等待回覆|還在寫/, `${where}: it says that something is under way`);
  for (const x of now) assert.ok(says.includes(x.narration), `${where}: the answer is not there: ${says}`);
  if (now.length) { assert.equal(page.input(), typed ? WORDS : '', `${where}: done, and still in the input`); assert.doesNotMatch(page.text(), /已取消|未送出|不確定/, where); }
  else assert.ok(page.input() === WORDS || page.again(), `${where}: not done, and the words are gone`);
  // ── and to go somewhere else changes nothing of that
  const before = page.text(); page.travel(); await settle(80);
  if (now.length && before) assert.doesNotMatch(page.text(), /已取消|未送出/, `${where}: said otherwise later`);
  // ── the same words are another turn now, one
  const n = mine().length; await page.say(); await time.pass(3000); works();
  await time.pass(3000);
  assert.ok(mine().length <= n + 1, where);
}
