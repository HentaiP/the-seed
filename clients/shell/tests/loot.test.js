import assert from 'node:assert/strict';
import { test } from 'node:test';
import { playApi } from '../../web/tests/play-api.js';
import { open, list, pass } from './page.js';
import { createLoot, readLoot } from '../src/loot.js';
import { HIGH, RARE } from '../src/marks.js';

RARE.add('銀鈕釦'); HIGH.set('山豬', 7);                    // (as whoever has a world of their own writes them there)

const bag = { money: 13, currency: '銅錢', items: [{ name: '野豬皮', unit: '張', count: 2 }, { name: '銀鈕釦', unit: '個', count: 1 }] };
test('only what was given, in the units the server uses', () => {
  const read = got => readLoot({ got }, bag, '山豬');
  assert.equal(read('3 銅錢').kind, 'ordinary');
  assert.equal(read('7 銅錢').kind, 'rich');
  assert.equal(read('6 銅錢、野豬皮 2 張').kind, 'rich');
  assert.deepEqual(read('6 銅錢、野豬皮 2 張').rows.map(x => x.text), ['野豬皮 ×2', '6 銅錢']);
  assert.equal(read('銀鈕釦 1 個').kind, 'rare');
  for (const got of ['', '其他', '14 銅錢', '0 銅錢', '野豬皮 3 張', '野豬皮 2 個', '野豬皮 0 張']) assert.equal(read(got), null);
  assert.equal(readLoot({ got: '6 銅錢', left: '野豬皮 1 張' }, bag), null);
});


test('a confirmed receipt goes on the page, never into the scene, and leaves with its owner', async () => {
  const api = playApi({ ids: true });
  const owner = api.signIn('p_a');
  owner.hunts = [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 1 }];
  owner.bag = { ...bag, currency: 'Shell' };
  const p = await open({ api, slow: true, who: 'p_a', supports: { hunts: true }, scenes: list({ foes: { boar: '山豬' } }) });
  await p.door();
  p.link.hunt('boar'); await pass();
  p.link.beaten('boar'); await pass(200);
  assert.equal(p.$('loot').textContent, '');
  for (const [ms, run] of p.held) if (ms > 500 && ms <= 960) run();
  assert.match(p.$('loot').textContent, /野豬皮 ×1/);
  assert.match(p.$('loot').textContent, /5 Shell/);
  assert.match(p.$('loot').textContent, /你在這一帶打夠多山豬了，暫時不掉東西/);
  assert.doesNotMatch(p.$('loot').textContent, /第一次|第一張/);
  assert.ok(!JSON.stringify(p.raw).includes('野豬皮'));
  p.shell.dispose();
  assert.equal(p.$('loot').textContent, '');
});

test('what it left is read with the bag of the same answer: sold or used while its end is still seen, the card is there all the same', async () => {
  const api = playApi({ ids: true }), ends = [];
  const owner = api.signIn('p_a');
  owner.hunts = [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 2 }];
  owner.bag = { ...bag, currency: 'Shell' };
  const p = await open({ api, slow: true, who: 'p_a', supports: { hunts: true }, scenes: list({ foes: { boar: '山豬' } }),
    hunts: { falls: new Map([['山豬', 4000]]), wait: () => new Promise((r) => { ends.push(r); }) } });
  await p.door();
  p.link.hunt('boar'); await pass();
  p.link.beaten('boar'); await pass(200);
  assert.equal(ends.length, 1);
  Object.assign(owner, { bag: { money: 0, currency: 'Shell', items: [] }, version: owner.version + 1 });
  await p.shell.bridge.connect(); await pass(200);
  assert.deepEqual(p.shell.bridge.state.bag.items, []);
  ends[0](); await pass();
  for (const [ms, run] of p.held) if (ms > 500 && ms <= 960) run();
  assert.match(p.$('loot').textContent, /野豬皮 ×1/);
  assert.ok(!p.told.some((x) => x.startsWith('拿到')), p.told.join('｜'));
});

/** The least of a page that the cards need, with a clock of its own. */
function stand(t) {
  const node = () => ({ kids: [], style: { setProperty() {} }, dataset: {}, className: '', append(...k) { for (const x of k) { this.kids.push(x); if (x && typeof x === 'object') x.up = this; } }, remove() { this.up.kids.splice(this.up.kids.indexOf(this), 1); }, replaceWith(x) { x.up = this.up; this.up.kids.splice(this.up.kids.indexOf(this), 1, x); }, setAttribute() {}, addEventListener() {},
    getClientRects() { return this.up.only && this.up.kids.at(-1) !== this ? [] : [1]; } });
  const p = { clock: 0, over: false, heard: {} };
  const kept = Object.fromEntries(['document', 'window', 'performance'].map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  const put = (k, value) => Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });
  t.after(() => { for (const [k, d] of Object.entries(kept)) { if (d) Object.defineProperty(globalThis, k, d); else delete globalThis[k]; } });
  put('document', { hidden: false, addEventListener(k, f) { p.heard[k] = f; }, createElement: node, createElementNS: node, getElementById: () => ({ querySelector: () => ({ cloneNode: node }) }) }); put('window', { addEventListener() {} }); put('performance', { now: () => p.clock });
  t.mock.timers.enable({ apis: ['setInterval', 'setTimeout'] });
  const run = (ms) => { for (let i = 0; i < ms; i += 100) { p.clock += 100; t.mock.timers.tick(100); } };
  const root = node(), life = new AbortController();
  const give = createLoot({ root, signal: life.signal, silent: () => true, covered: () => p.over });
  return Object.assign(p, { root, life, give, run });
}
const text = (node) => (typeof node === 'string' ? node : node.textContent || (node.kids ?? []).map(text).join('｜'));
const loot = { rows: [{ sign: 'coins', text: '3 銅錢', n: 3, unit: '銅錢' }], kind: 'ordinary' };

test('a card only runs out while it can be seen: other tab, a panel over it, or a newer card in the only place', (t) => {
  const p = stand(t), { root, life, give, run } = p, count = () => root.kids.length;

  give(loot, null); run(3700); assert.equal(count(), 1); run(200); assert.equal(count(), 0, 'seen for 3.8 seconds');
  give(loot, null); run(1000); document.hidden = true; run(60000); assert.equal(count(), 1, 'another tab'); document.hidden = false; run(2700); assert.equal(count(), 1); run(300); assert.equal(count(), 0);
  give(loot, null); p.over = true; run(9000); assert.equal(count(), 1, 'a panel over it'); p.over = false; run(3900); assert.equal(count(), 0);
  give(loot, null); run(200); p.clock += 60000; run(1000); assert.equal(count(), 1, 'the page slept');
  run(5000); root.only = true;
  give(loot, '灰狼'); run(200); give(loot, null); run(3900); assert.equal(count(), 1, 'the first of two has its turn');
  assert.equal(root.kids[0].kids.at(-1).className, 'end'); run(6500); assert.equal(count(), 0);
  give(loot, null); life.abort(); assert.equal(count(), 0);
});

test('back from another tab, what is left is counted from then on', (t) => {
  const p = stand(t);
  p.give(loot, null); p.run(3700); t.mock.timers.tick(99);
  document.hidden = true; p.heard.visibilitychange?.();
  p.clock += 60000;                                     // the browser held the timers back meanwhile
  document.hidden = false; p.heard.visibilitychange?.();
  p.clock += 1; t.mock.timers.tick(1);
  assert.equal(p.root.kids.length, 1, 'a tenth of a second was left, and one thousandth went by');
  p.run(200); assert.equal(p.root.kids.length, 0);
});

test('more at once than have their time: nothing is lost, the oldest go into one card', (t) => {
  const { root, give, run } = stand(t);
  root.only = true;
  const hide = { rows: [{ sign: 'hide', text: '野豬皮 ×1', n: 1, name: '野豬皮' }, { sign: 'coins', text: '5 銅錢', n: 5, unit: '銅錢' }], kind: 'rich' };
  give(hide, '灰狼'); for (let i = 0; i < 6; i++) give(loot, i === 2 ? '山豬' : null);
  assert.equal(root.kids.length, 5);
  const all = root.kids.map(text);
  assert.ok(all[0].includes('野豬皮 ×1') && all[0].includes('11 銅錢') && all[0].includes('比平常多！') && all[0].includes('你在這一帶打夠多灰狼了，暫時不掉東西'), all[0]);
  assert.ok(all.join().includes('你在這一帶打夠多山豬了，暫時不掉東西'));
  assert.equal(all.map((x) => Number(/(\d+) 銅錢/.exec(x)[1])).reduce((a, b) => a + b), 23);
  run(3900 * 5 + 2700 * 2); assert.equal(root.kids.length, 0);          // (two of them have a sentence to read)
  root.only = false;
  give(loot, null); run(2000); give(loot, null); give(loot, null); give(loot, null);
  assert.deepEqual(root.kids.map((x) => /(\d+) 銅錢/.exec(text(x))[1]), ['3', '3', '3'], 'it was read already: it just goes');
});

test('a card that says there is nothing more today stays long enough for that sentence, and no other does', (t) => {
  const { root, give, run } = stand(t);
  give(loot, '灰狼'); run(3900);
  assert.equal(root.kids.length, 1, 'still there when an ordinary one is gone');
  assert.match(text(root.kids[0]), /你在這一帶打夠多灰狼了，暫時不掉東西，還是打得倒。別區照常；遊戲裡天亮以後就恢復。/);
  run(3000); assert.equal(root.kids.length, 0);
  give(loot, null); run(3900); assert.equal(root.kids.length, 0);
});
