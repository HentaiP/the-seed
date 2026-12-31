// Loaded again, the scene begins where the player was: four whole numbers of its own, kept in this tab, for the same player in the same zone, and nothing else of what it says.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { createBack, createLife, isBack } from '../src/back.js';
import { readMessage } from '../src/protocol.js';
import { readScene } from '../src/scenes.js';
import { event } from '../../web/tests/mini-dom.js';
import { SHELL, input, list, meet, open, pass } from './page.js';

const PAGE = `${SHELL}/clients/shell/?scene=one`;
const AREAS = { quay: { zone: 'z-1', place: '舊碼頭', query: 'part=quay', npcs: { guard: { name: '守門人' } } }, mill: { zone: 'z-2', place: '磨坊', query: 'part=mill', npcs: { miller: { name: '磨坊主' } } } };
const scenes = () => { const all = list({ areas: AREAS }); for (const k of ['zone', 'place', 'npcs']) delete all.scenes.one[k]; return all; };
const world = () => playApi({ ids: true, zones: { 'z-1': '廣場', 'z-2': '小徑' } });
const tab = () => { const kept = new Map(); return { kept, getItem: (k) => kept.get(k) ?? null, setItem: (k, v) => { kept.set(k, String(v)); }, removeItem: (k) => { kept.delete(k); } }; };
const KEY = 'seed.shell.back.one';
const src = (p) => new URL(p.iframe.getAttribute('src'));
const visit = async (store, { api = world(), door = true, ...more } = {}) => { const p = await open({ api, scenes: scenes(), page: PAGE, supports: { areas: true }, npcs: ['guard', 'miller'], tab: store, ...more }); if (door) { p.link.area('quay'); await p.door(); } return p; };

test('what a scene may have kept: four whole numbers, and nothing that is no number', () => {
  for (const at of [[0, 0, 0, 0], [3, -185205, 225781, 255], [1e8, -1e8, 0, 0]]) { assert.ok(isBack(at)); assert.deepEqual(readMessage({ type: 'back', at, more: 'x' }, new Set()), { type: 'back', at }); }
  for (const at of [null, '1_2_3_4', [1, 2, 3], [1, 2, 3, 4, 5], [1, 2, 3, 0.5], [1, 2, 3, '4'], [1, 2, 3, NaN], [1, 2, 3, 1e9], [1, 2, 3, null], { length: 4 }]) assert.equal(readMessage({ type: 'back', at }, new Set()), null, JSON.stringify(at));
});

test('loaded again: the scene begins there at once, of that zone, and the page is not asked for twice', async () => {
  const store = tab();
  const p = await visit(store);
  assert.equal(src(p).searchParams.has('back'), false);
  p.link.area('mill'); await pass(200); p.link.back([4, 100, -200, 64], true); await pass();
  assert.deepEqual(JSON.parse(store.kept.get(KEY)), { at: [4, 100, -200, 64], zone: 'z-2', who: 'p_a' });
  const again = world(); again.signIn('p_a'); again.player('p_a').zone = 'z-2';
  const q = await visit(store, { api: again, door: false });
  assert.deepEqual([src(q).searchParams.get('part'), src(q).searchParams.get('back')], ['mill', '4_100_-200_64']);
  assert.equal(q.toScene.filter(({ data }) => data.type === 'hello').length, 1);
  assert.equal(q.srcs.length, 1);
});

test('somebody else, or a character that is elsewhere by now: at the beginning of where theirs is', async () => {
  const store = tab();
  const p = await visit(store);
  p.link.back([4, 100, -200, 64], true); await pass();
  const other = world(); other.signIn('p_b'); other.player('p_b').zone = 'z-1';
  const q = await visit(store, { api: other, who: 'p_b', door: false });
  assert.deepEqual([src(q).searchParams.get('part'), src(q).searchParams.get('back')], ['quay', null]);
  assert.ok(q.srcs.length && q.srcs.every((x) => !/back=/.test(x)), q.srcs.join(' '));       // (not for a moment either)
  const moved = world(); moved.signIn('p_a'); moved.player('p_a').zone = 'z-2';
  const r = await visit(store, { api: moved, door: false });
  assert.deepEqual([src(r).searchParams.get('part'), src(r).searchParams.get('back')], ['mill', null]);
});

test('before the door, and of a scene that says something else, nothing is kept; what is no longer whole is as nothing', async () => {
  const store = tab();
  const p = await visit(store, { door: false });
  p.link.back([4, 100, -200, 64], true); await pass();
  assert.equal(store.kept.has(KEY), false);
  for (const was of ['{', 'null', '[]', '{"at":[1,2,3],"zone":"z-1","who":null}', '{"at":[1,2,3,"&x="],"zone":"z-1","who":null}', '{"at":[1,2,3,4],"zone":7,"who":null}']) { const s = tab(); s.setItem('k', was); assert.equal(createBack({ storage: s, key: 'k' }).any, false, was); }
  assert.equal(createBack({ key: 'k' }).of('z-1'), null);
});

test('the kit says it at once when told to, else at most once in two seconds, and not twice the same', async () => {
  const p = await visit(tab());
  p.link.back([1, 0, 0, 0], true); await pass();
  const at = () => JSON.parse(p.window.sessionStorage.getItem(KEY)).at;
  assert.deepEqual(at(), [1, 0, 0, 0]);
  p.link.back([1, 5, 0, 0]); await pass(); assert.deepEqual(at(), [1, 0, 0, 0]);
  p.link.back([1, 6, 0, 0], true); await pass(); assert.deepEqual(at(), [1, 6, 0, 0]);
});

test('no address of the scene has a place in it before it is known whose it is: nobody signed in, one zone, a zone in the address, a server that says nothing', async () => {
  const kept = (zone) => { const s = tab(); s.setItem(KEY, JSON.stringify({ at: [4, 100, -200, 64], zone, who: 'p_a' })); return s; };
  const all = (p) => p.srcs.map((x) => new URL(x).searchParams.get('back'));
  const out = await visit(kept('z-1'), { who: null, door: false });
  assert.deepEqual(all(out), [null]);
  const single = { scenes: list(), supports: {}, npcs: ['guard'], door: false }, zone = readScene(list(), 'one', PAGE).areas.values().next().value.zone;
  const [mine, theirs] = [playApi({ ids: true }), playApi({ ids: true })];
  mine.signIn('p_a'); theirs.signIn('p_b');
  assert.deepEqual(all(await visit(kept(zone), { api: mine, ...single })), ['4_100_-200_64']);
  assert.deepEqual(all(await visit(kept(zone), { api: theirs, who: 'p_b', ...single })), [null]);
  const other = world(); other.signIn('p_b');
  assert.deepEqual(all(await visit(kept('z-2'), { api: other, who: 'p_b', page: `${PAGE}&area=mill`, door: false })), [null]);
  // The server does not answer: nothing is loaded at first, and after a while the scene, at its beginning
  const dead = world(); dead.fetch = () => new Promise(() => {});
  const p = await visit(kept('z-2'), { api: dead, slow: true, door: false });
  assert.deepEqual(p.srcs, []);
  p.held.filter(([ms]) => ms === 3000).forEach(([, f]) => f()); await pass();
  assert.deepEqual([all(p), new URL(p.srcs[0]).searchParams.get('part')], [[null], 'quay']);
});

const places = (p) => p.srcs.map((x) => new URL(x).searchParams.get('back'));
test('words kept of whoever was here last do not say who is here: until the server does, nobody\'s place is given', async () => {
  const store = tab(), p = await visit(store);
  p.link.back([4, 100, -200, 64], true); await pass();
  await meet(p); input(p).write('打到一半'); p.window.dispatchEvent(event('pagehide'));
  assert.ok([...store.kept.values()].some((x) => x.includes('打到一半') && x.includes('p_a')), [...store.kept].join(' '));
  const copy = () => { const s = tab(); for (const [k, v] of store.kept) s.setItem(k, v); return s; };
  const other = world(); other.signIn('p_b');
  assert.deepEqual(places(await visit(copy(), { api: other, who: 'p_b', door: false })), [null]);
  const dead = world(); dead.fetch = () => new Promise(() => {});
  assert.deepEqual(places(await visit(copy(), { api: dead, slow: true, door: false })), []);
  assert.deepEqual(places(await visit(copy(), { door: false })), ['4_100_-200_64']);        // (it is them)
});

test('signed out, or somebody else signs in, while the scene is there: the one that is built again has no place of the one before', async () => {
  // In another window, on a page that was loaded with their place in the address
  const store = tab(), first = await visit(store); first.link.back([4, 100, -200, 64], true); await pass();
  const q = await visit(store, { door: false }); assert.deepEqual(places(q), ['4_100_-200_64']); await q.door();
  q.api.signIn('p_b'); q.window.dispatchEvent(event('focus')); q.document.dispatchEvent(event('visibilitychange')); await pass(400);
  assert.deepEqual(places(q).slice(1).filter((x) => x !== null), []); assert.ok(q.srcs.length > 1, 'built again');
  // By the button: the bridge says it is over before it is
  const p = await visit(tab());
  p.link.back([4, 100, -200, 64], true); await pass();
  const before = p.srcs.length;
  p.$('btn-menu').click(); await pass();
  for (let i = 0; i < 2; i += 1) { p.$('menu').querySelectorAll('button').find((b) => b.textContent.startsWith('登出'))?.click(); await pass(300); }
  assert.ok(p.srcs.length > before, 'built again');
  assert.ok(p.srcs.slice(before).every((x) => !/back=/.test(x)), p.srcs.join(' '));
  // ... and in again on the same page: they are where they were
  p.api.signIn('p_a'); p.window.dispatchEvent(event('focus')); p.document.dispatchEvent(event('visibilitychange')); await pass(400);
  assert.equal(places(p).at(-1), '4_100_-200_64', places(p).join());
});

test('nobody in particular: of a guest, and of who has no character yet, nothing is kept and nothing given', async () => {
  const bare = () => { const api = world(); api.signIn('p_c', { character: false }); return api; };
  for (const more of [{ who: null }, { api: bare(), who: null }]) {
    const store = tab(), p = await visit(store, { ...more, door: false });
    p.link.area('quay'); await p.press('door', '先逛逛'); await pass(200);
    p.link.back([4, 100, -200, 64], true); await pass();
    assert.equal(store.kept.has(KEY), false);
    store.setItem(KEY, JSON.stringify({ at: [4, 100, -200, 64], zone: 'z-1', who: null }));
    assert.ok(places(await visit(store, { ...more, door: false })).every((x) => x === null));
  }
});

test('the server answers after the scene was loaded without: then it is loaded once more, with their place; at the first load it is one', async () => {
  const kept = (zone) => { const s = tab(); s.setItem(KEY, JSON.stringify({ at: [4, 100, -200, 64], zone, who: 'p_a' })); return s; };
  for (const [page, zone] of [[PAGE, 'z-2'], [`${PAGE}&area=mill`, 'z-2']]) {
    const api = world(); api.signIn('p_a'); api.player('p_a').zone = zone;
    let go; const ready = new Promise((r) => { go = r; }), { fetch } = api;
    api.fetch = async (...a) => { await ready; return fetch(...a); };
    const p = await visit(kept(zone), { api, slow: true, page, door: false });
    p.held.filter(([ms]) => ms === 3000).forEach(([, f]) => f()); await pass();
    assert.deepEqual(places(p), [null]);
    go(); await pass(300);
    assert.deepEqual(places(p), [null, '4_100_-200_64'], page);
  }
  const moved = world(); moved.signIn('p_a'); moved.player('p_a').zone = 'z-2';
  assert.deepEqual(places(await visit(kept('z-1'), { api: moved, door: false })), [null]);
});

test('kept of a zone their character is not in any more, and that zone in the address: at its beginning', async () => {
  const s = tab(); s.setItem(KEY, JSON.stringify({ at: [4, 100, -200, 64], zone: 'z-2', who: 'p_a' }));
  assert.deepEqual(places(await visit(s, { page: `${PAGE}&area=mill`, door: false })), [null]);
});

test('character generation: position and life belong to one character even without drafts', async () => {
  const store = tab(), api = world(); api.generations = true;
  const p = await visit(store, { api });
  p.link.back([4, 100, -200, 64], true); p.link.life(44); await pass();
  const saved = async () => {
    const params = src(await visit(store, { api, door: false })).searchParams;
    return [params.get('back'), params.get('life')];
  };
  assert.deepEqual(await saved(), ['4_100_-200_64', '44']);
  api.reset('p_a');
  assert.deepEqual(await saved(), [null, null]);
});

test('their character was reset and made anew: the place of the one before is forgotten', async () => {
  const store = tab(), p = await visit(store);
  p.link.back([4, 100, -200, 64], true); await pass();
  p.api.reset('p_a', { again: true }); p.window.dispatchEvent(event('focus')); p.document.dispatchEvent(event('visibilitychange')); await pass(400);
  assert.equal(store.kept.has(KEY), false);
  assert.ok(places(p).every((x) => x === null), places(p).join());
});

test('the scene reports a percentage, not HUD visibility, strings or an out-of-range life', () => {
  for (const value of [0, 44.75, 100]) assert.deepEqual(readMessage({ type: 'life', value, extra: 1 }, new Set()), { type: 'life', value });
  for (const value of [-1, NaN, Infinity, null, '44', true, 101]) assert.equal(readMessage({ type: 'life', value }, new Set()), null);
});

test('a refresh restores the last loss, never a higher opening claim or page parameter, only to its owner', async () => {
  const store = tab(), p = await visit(store);
  p.link.life?.(44); await pass();
  const q = await visit(store, { page: PAGE + '&life=100' });
  assert.equal(src(q).searchParams.get('life'), '44');
  q.link.life?.(100); await pass();
  const r = await visit(store);
  assert.equal(src(r).searchParams.get('life'), '44');
  const other = world(); other.signIn('p_b');
  const s = await visit(store, { who: 'p_b', api: other, door: false });
  assert.ok(s.srcs.length && s.srcs.every((x) => !/life=/.test(x)));
  r.link.life?.(0); await pass();
  const down = src(await visit(store, { door: false })).searchParams;
  assert.deepEqual([down.get('life'), down.get('down')], ['0', 'here']);
});

test('where a fight has server HP it wins in both directions, even without a saved position', async () => {
  const store = tab(), p = await visit(store);
  p.link.life?.(44); await pass();
  for (const hp of [70, 140]) {
    const api = world(); api.signIn('p_a').fight = { hp, hp_max: 200, moves: [] };
    const q = await visit(store, { api, door: false });
    assert.equal(src(q).searchParams.get('life'), String(hp / 2));
  }
});

test('the departure ceiling survives an edited tab record; a lower value still counts', () => {
  const storage = tab(), key = 'life';
  const history = { state: { other: 7 }, replaceState(next) { this.state = next; } };
  const read = () => createLife({ storage, history, key, now: () => 0 });
  const first = read();
  first.hears({ value: 44 }, 'p_a'); first.leave();
  assert.equal(history.state.other, 7);
  for (const value of [100, -1, '44', 33]) {
    storage.setItem(key, JSON.stringify({ who: 'p_a', value }));
    assert.equal(read().of('p_a'), value === 33 ? 33 : 44);
    assert.equal(read().of('p_b'), null);
  }
  read().forget(); assert.equal(read().any, false);
});

test('labelled healing counts regardless of size, but cannot wake a player or replay a night', async () => {
  let time = 0;
  const storage = tab(), key = 'life';
  const life = createLife({ storage, key, now: () => time });
  life.begin(44, 'p_a', 1);
  const say = (value, cause, night = 1) => life.hears({ value, cause }, 'p_a', night);
  time += 100;
  say(100, 'inn'); assert.equal(life.of('p_a'), 44);
  say(100, 'heal'); assert.equal(life.of('p_a'), 100); say(44);
  say(46, 'heal'); assert.equal(life.of('p_a'), 46);
  say(0); say(100, 'heal'); assert.equal(life.of('p_a'), 0);
  life.fell('p_a'); say(30, 'revive'); assert.equal(life.of('p_a'), 30);
  say(100, 'inn', 2); assert.equal(life.of('p_a'), 100);
  say(20); say(100, 'inn', 2); assert.equal(life.of('p_a'), 20);
  const store = tab(), p = await visit(store, { now: () => time });
  p.link.life(44); await pass();
  time += 100; p.link.life(45, 'heal'); await pass();
  assert.equal(src(await visit(store, { door: false })).searchParams.get('life'), '45');
});

test('a drink confirmed after hiding survives eviction without pagehide', async () => {
  const api = world();
  const me = api.signIn('p_a');
  me.loop = { potion: { name: '回復藥水', left: 2, heals: 200 }, hand: '', rest: null, learned: [] };
  const p = await open({ api, supports: { loop: true }, loop: { wait: () => pass(5) } });
  await p.door();
  const { history, sessionStorage: storage } = p.window, key = 'seed.shell.life.one';
  history.replaceState = function (s) { this.state = structuredClone(s); };
  const busy = api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
  const healed = 44 + 200 / 615 * 100;
  p.link.life(44); p.link.drank(1); await pass();
  p.link.life(healed, 'heal'); await pass();
  p.document.visibilityState = 'hidden'; p.document.dispatchEvent({ type: 'visibilitychange' });
  const { who } = JSON.parse(storage.getItem(key));
  assert.equal(createLife({ storage, history, key }).of(who), 44);
  busy.stop(); await pass(200);
  assert.equal(me.loop.potion.left, 1);
  assert.equal(createLife({ storage, history, key }).of(who), healed);
});

test('departure and repeated snapshots preserve outstanding healing; only the damage is lost', () => {
  const storage = tab(), read = () => createLife({ storage, key: 'life' });
  const life = read(), total = 44 + 200 / 615 * 100;
  life.begin(44, 'p');
  life.drank('p', 200, false);
  for (const [value, cause] of [[60, 'heal'], [60], [60, 'heal'], [60]]) {
    life.hears({ value, cause }, 'p');
    life.leave();
    assert.equal(read().of('p'), total);
  }
  life.hears({ value: 50 }, 'p');
  assert.equal(read().of('p'), total - 10);
  life.hears({ value: 0 }, 'p');
  assert.equal(read().of('p'), 0);
});

test('an unlabelled snapshot can be the first report of a drink', () => {
  for (const delay of [false, true]) {
    const life = createLife({ storage: tab(), key: 'life' });
    life.begin(44, 'p');
    if (delay) life.waitForDrink('p');
    else life.drank('p', 200, false);
    life.hears({ value: 60 }, 'p');
    life.hears({ value: 50 }, 'p');
    if (delay) life.drank('p', 200, true);
    assert.equal(life.of('p'), 44 + 200 / 615 * 100 - 10);
  }
});

test('healing, injury and regeneration settle identically on either side of confirmation', () => {
  for (const delay of [false, true]) {
    const life = createLife({ storage: tab(), key: 'life' });
    life.begin(44, 'p');
    if (delay) life.waitForDrink('p');
    else life.drank('p', 200, false);
    life.hears({ value: 44 + 200 / 615 * 100, cause: 'heal' }, 'p');
    life.hears({ value: 60 }, 'p');
    for (const value of [61, 62, 63, 64]) life.hears({ value, cause: 'heal' }, 'p');
    if (delay) life.drank('p', 200, true);
    assert.equal(life.of('p'), 64);
  }
});

test('a partial heal before injury leaves its exact unpaid fraction', () => {
  const life = createLife({ storage: tab(), key: 'life' });
  life.begin(45, 'p');
  life.waitForDrink('p');
  life.hears({ value: 61, cause: 'heal' }, 'p');
  life.hears({ value: 50 }, 'p');
  life.drank('p', 100, true);
  assert.equal(life.of('p'), 50 + (100 / 615 * 100 - 16));
  life.hears({ value: 61, cause: 'heal' }, 'p');
  assert.equal(life.of('p'), 61);
});

test('natural steps after an early heal still count when the answer is slow', () => {
  const life = createLife({ storage: tab(), key: 'life' });
  life.begin(45, 'p', 1);
  life.waitForDrink('p');
  for (const value of [61, 62, 63, 64]) life.hears({ value, cause: 'heal' }, 'p', 1);
  assert.equal(life.of('p'), 45);
  life.drank('p', 100, true);
  assert.equal(life.of('p'), 64);
});

test('a confirmed bottle survives reloading at any stage, including rounded reports', () => {
  for (const early of [false, true]) for (const [start, mid, end] of [[80, 90, 100], [44, 60, 77], [44, 60, 76]]) {
    const storage = tab(), read = () => createLife({ storage, key: 'life' });
    const life = read();
    life.begin(start, 'p');
    if (early) life.waitForDrink('p');
    else life.drank('p', 200, false);
    life.hears({ value: mid, cause: 'heal' }, 'p');
    if (early) life.drank('p', 200, true);
    assert.equal(read().of('p'), Math.min(100, start + 200 / 615 * 100));
    life.hears({ value: end, cause: 'heal' }, 'p');
    assert.equal(read().of('p'), Math.max(end, Math.min(100, start + 200 / 615 * 100)));
  }
});

test('10,000 drink sequences: reload follows receipts and damage, not animation frames', () => {
  let seed = 97531;
  function pick(n) {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return Math.floor(seed / 4294967296 * n);
  }
  for (let i = 0; i < 10000; ++i) {
    const storage = tab(), history = { state: {}, replaceState(s) { this.state = s; } };
    const read = () => createLife({ storage, history, key: 'life' });
    const life = read();
    let shown = 1 + pick(99), saved = shown;
    life.begin(shown, 'p');
    for (let j = 0; j < 4 && shown; ++j) {
      const heals = [80, 100, 200][pick(3)], confirm = pick(7);
      const receipt = Math.min(100, saved + heals / 615 * 100);
      let damage = 0, gained = 0;
      const balance = saved - shown;
      if (confirm) life.waitForDrink('p');
      for (let k = 0; k < 7; ++k) {
        if (k === confirm) life.drank('p', heals, confirm !== 0);
        const before = shown;
        switch (pick(6)) {
          case 0: shown = Math.max(0, shown - 1 - pick(20)); break;
          case 1: case 2: shown = Math.min(100, shown + 1 + pick(15)); break;
          case 3: shown = Math.min(100, shown + pick(100) / 100); break;
          // Otherwise repeat the last report, including on departure.
        }
        damage += Math.max(0, before - shown);
        gained += Math.max(0, shown - before);
        life.hears({ value: shown, cause: shown > before ? 'heal' : undefined }, 'p');
        if (pick(2)) life.leave();
        if (!shown) {
          if (k < confirm) life.drank('p', heals, true);
          assert.equal(read().of('p'), 0);
          break;
        }
        if (k < confirm) {
          saved = Math.min(saved, shown + Math.max(0, balance - gained));
        } else {
          saved = Math.max(shown, receipt - damage);
        }
        const got = read().of('p');
        assert.ok(Math.abs(got - saved) < 1e-9, JSON.stringify({ i, j, k, shown, saved, confirm, got }));
      }
      if (shown && pick(2)) {
        life.begin(saved, 'p');
        shown = saved;
      }
    }
  }
});
