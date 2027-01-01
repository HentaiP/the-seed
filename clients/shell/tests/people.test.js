// Other players in the scene: what this page says to the server and to the scene, and what neither is ever told.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { event } from '../../web/tests/mini-dom.js';
import { SITS, WAVES, createPeople as createPlaces } from '../kit/scene-people.js';
import { controls } from '../src/controls.js';
import { kindOf, layout } from '../src/hud.js';
import { createPeople, isPlace, readPicture } from '../src/people.js';
import { readMessage } from '../src/protocol.js';
import { SHELL, list, meet, open, pass } from './page.js';

const OFFER = { scenes: ['one'], names: true };
const PASS = { player: 'p_a', csrf: 'c-1', view: 'v-1', offer: OFFER };
const kept = (more = {}) => { const m = new Map(Object.entries(more)); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };

/** Sockets nobody answers but the test. */
function sockets() {
  const all = [];
  const make = (url, protocol) => {
    const s = { url, protocol, sent: [], closed: null, send(x) { s.sent.push(JSON.parse(x)); }, close(code) { s.closed = code; },
      up() { s.onopen?.(); return s; }, say(x) { s.onmessage?.({ data: typeof x === 'string' ? x : JSON.stringify(x) }); return s; }, end(code) { s.onclose?.({ code }); } };
    all.push(s);
    return s;
  };
  return { all, make, get last() { return all.at(-1); } };
}
function alone({ storage = kept({ 'seed.shell.people.p_a': '1' }), pass: session = PASS } = {}) {
  const t = { now: 0, due: [], told: [], net: sockets(), changes: 0, asked: 0 };
  t.people = createPeople({ scene: 'one', storage, tell: (m) => t.told.push(structuredClone(m)), changed: () => { t.changes += 1; }, unsure: () => { t.asked += 1; }, socket: t.net.make, base: () => new URL(SHELL),
    now: () => t.now, random: () => 0.5, later: (fn, ms) => { const x = { fn, at: t.now + ms }; t.due.push(x); return x; }, forget: (x) => { t.due = t.due.filter((y) => y !== x); } });
  t.pass = (ms) => { const end = t.now + ms; for (;;) { const next = t.due.filter((x) => x.at <= end).sort((a, b) => a.at - b.at)[0]; if (!next) break; t.due.splice(t.due.indexOf(next), 1); t.now = Math.max(t.now, next.at); next.fn(); } t.now = end; };
  t.people.update({ pass: session, here: true, visible: true, able: true });
  return t;
}
const B = ['serverCodeB', 300, 0, 0, 64, 1, 40];

test('nothing is asked for before the player turned it on, or where the server or the scene has no part in it', () => {
  for (const [name, more] of [['not turned on', { storage: kept() }], ['no server for it', { pass: { ...PASS, offer: { scenes: ['two'], names: true } } }], ['signed out', { pass: null }]]) {
    const t = alone(more);
    t.people.me([0, 0, 0, 0, 0]);
    t.pass(60000);
    assert.deepEqual([t.net.all.length, t.told], [0, []], name);
  }
  const t = alone({ storage: kept() });
  t.people.on = true;
  assert.equal(t.net.all.length, 1);
  assert.equal(t.net.last.url, 'ws://127.0.0.1:8790/play/v1/presence');
  t.people.on = false;
  assert.equal(t.net.last.closed, 1000);
  assert.deepEqual(t.told.at(-1), { type: 'share', on: false });
});

test('the token goes first, then places, no more than five a second, and only what changed', () => {
  const t = alone();
  t.people.me([1, 0, 0, 0, 1]);
  t.net.last.up();
  assert.deepEqual(t.net.last.sent, [{ scene: 'one', csrf: 'c-1', view: 'v-1', name: false }, [1, 0, 0, 0, 1]]);
  for (let i = 0; i < 100; i += 1) { t.people.me([i, 0, 0, 0, 1]); t.pass(10); }
  assert.ok(t.net.last.sent.length <= 2 + 6, `${t.net.last.sent.length}`);
  t.pass(1000);
  assert.deepEqual(t.net.last.sent.at(-1), [99, 0, 0, 0, 1]);
  const n = t.net.last.sent.length;
  t.people.me([99, 0, 0, 0, 1]); t.pass(5000);
  assert.equal(t.net.last.sent.length, n);
  t.people.me(null);
  assert.equal(t.net.last.sent.at(-1), 0);
});

test('the scene hears numbers of this page: no code of the server, no name, nothing that lasts', () => {
  const t = alone();
  t.net.last.up().say({ tick: 200 }).say({ t: 5, all: 1, p: [[...B, 3]], n: { serverCodeB: '阿樹' } });
  t.people.me([0, 0, 0, 0, 0]);
  assert.deepEqual(t.told, [{ type: 'share', on: true }, { type: 'people', all: true, here: [['p1', 300, 0, 0, 64, 1, 40, 3]], gone: [] }]);
  t.net.last.say({ t: 6, p: [['serverCodeB', 310, 0, 0, 64, 0, 10]] });
  assert.deepEqual(t.told.at(-1).here, [['p1', 310, 0, 0, 64, 0, 10, 3]]);
  assert.equal(t.people.beside, null);                         // (further than a name is read)
  t.net.last.say({ t: 7, p: [['serverCodeB', 200, 0, 0, 64, 0, 10]] });
  assert.equal(t.people.beside, '阿樹');
  t.net.last.say({ t: 8, g: ['serverCodeB'] }).say({ t: 9, p: [[...B, 3]] });
  assert.deepEqual(t.told.at(-1).here[0][0], 'p2');            // the same one again is another number
  assert.doesNotMatch(JSON.stringify(t.told), /serverCode|阿樹/);
});

test('one who has stood there for an hour is shown like anybody else', () => {
  const t = alone();
  t.net.last.up().say({ t: 5, all: 1, p: [['serverCodeB', 300, 0, 0, 64, 0, 3600000, 3]] });
  assert.deepEqual(t.told.at(-1).here, [['p1', 300, 0, 0, 64, 0, 5000, 3]]);
});

test('a block is done once the server says so: not when it says no, says nothing, or is gone', () => {
  const t = alone();
  const ends = [];
  const block = (who) => t.people.block(who, (holds) => ends.push(holds));
  t.net.last.up().say({ tick: 200 }).say({ t: 5, all: 1, p: [[...B, 3], ['serverCodeC', 100, 0, 0, 0, 0, 0, 1]] });
  block('p9');
  assert.deepEqual([ends, t.net.last.sent.length], [[false], 1]);              // (nobody: nothing is asked)
  block('p1'); block('p1');
  assert.deepEqual([t.net.last.sent.slice(1), ends], [[{ block: 'serverCodeB' }], [false]]);
  t.net.last.say({ block: 'serverCodeC', ok: 1 }).say({ block: 'x', ok: 1 }).say({ block: 7 });
  assert.deepEqual([ends, t.people.blocked], [[false], false]);
  t.net.last.say({ block: 'serverCodeB', ok: 0 });
  assert.deepEqual([ends, t.people.blocked], [[false, false], false]);
  block('p1'); t.net.last.say({ block: 'serverCodeB', ok: 1 }).say({ t: 6, g: ['serverCodeB'] });
  assert.deepEqual([ends, t.people.blocked, t.people.list().map((p) => p.who)], [[false, false, true], true, ['p2']]);        // (nor is it among those who just went)
  assert.deepEqual(t.told.filter((m) => m.type === 'people').at(-1), { type: 'people', all: false, here: [], gone: ['p1'] });
  t.people.unblock();
  block('p2'); t.pass(3900); assert.equal(ends.length, 3); t.pass(200);
  assert.deepEqual([ends.at(-1), t.people.blocked, t.people.count], [null, false, 1]);
  t.net.last.say({ block: 'serverCodeC', ok: 1 });             // too late to say it, but it is so
  assert.deepEqual([ends.length, t.people.blocked, t.people.list()], [4, true, []]);
  t.net.last.say({ t: 7, p: [['serverCodeD', 100, 0, 0, 0, 0, 0, 1]] });
  block('p3'); t.pass(4100); block('p3');                      // asked again, for nothing came
  assert.equal(t.net.last.sent.filter((x) => x.block === 'serverCodeD').length, 2);
  t.net.last.end(1006);
  assert.deepEqual(ends.slice(4), [null, null]);
  t.pass(10000);
  assert.equal(ends.length, 6);
});

test('the page is not looked at: the others are gone here, nothing more is said, and all of it comes back', () => {
  const t = alone();
  t.people.me([1, 0, 0, 0, 1]);
  t.net.last.up().say({ t: 5, all: 1, p: [[...B, 3]] });
  t.people.update({ visible: false });
  assert.equal(t.net.last.sent.at(-1), 1);
  assert.deepEqual([t.people.count, t.told.at(-1)], [0, { type: 'people', all: true, here: [], gone: [] }]);
  const [n, told] = [t.net.last.sent.length, t.told.length];
  t.people.me([500, 0, 0, 0, 1]); t.pass(5000); t.net.last.say({ t: 9, p: [[...B, 3]] });
  assert.deepEqual([t.net.last.sent.length, t.told.length], [n, told]);
  t.people.update({ visible: true });
  assert.deepEqual(t.net.last.sent.at(-1), [500, 0, 0, 0, 1]);
  assert.equal(t.net.all.length, 1);
});

test('a connection that breaks is made again, later and later; one that is refused is not, until the session is another', () => {
  const t = alone();
  const waits = [];
  for (let i = 0; i < 6; i += 1) { const at = t.now; t.net.last.end(1006); const n = t.net.all.length; while (t.net.all.length === n) t.pass(100); waits.push(t.now - at); }
  assert.deepEqual(waits, [1000, 2000, 5000, 10000, 30000, 30000]);
  for (const code of [4003, 4009, 4000]) {
    const n = t.net.all.length;
    t.net.last.up().end(code);
    t.pass(200000); t.people.update({}); t.people.update({ visible: false }); t.people.update({ visible: true });
    assert.equal(t.net.all.length, n, String(code));
    t.people.update({ pass: { ...PASS, view: `v-${code}` } });
    assert.equal(t.net.all.length, n + 1);
    assert.equal(t.net.last.up().sent[0].view, `v-${code}`);
  }
  const n = t.net.all.length;
  t.net.last.end(4008); t.pass(60000);
  assert.equal(t.net.all.length, n);
});

test('the network is back: not the rest of a long wait; and what never comes is asked for: is it offered still?', () => {
  const t = alone();
  for (let i = 0; i < 4; i += 1) { t.net.last.end(1006); t.pass(20000); }
  assert.deepEqual([t.net.all.length, t.asked], [5, 2]);         // (from the third on)
  t.net.last.end(1006);
  t.people.hurry(); t.people.hurry();
  t.pass(1000);
  assert.equal(t.net.all.length, 6);
  t.net.last.up().say({ t: 5, all: 1, p: [[...B, 3]] });
  t.people.hurry(); t.pass(60000);
  assert.equal(t.net.all.length, 6);
  const asked = t.asked;
  for (let i = 0; i < 4; i += 1) { t.net.last.up().end(1006); t.pass(40000); }
  assert.equal(t.asked, asked);                                  // one that was there and broke says nothing of that
});

test('a browser that makes no socket at all: they play on, and it is not tried again and again', () => {
  let made = 0;
  const people = createPeople({ scene: 'one', storage: kept({ 'seed.shell.people.p_a': '1' }), tell() {}, base: () => new URL(SHELL), socket() { made += 1; throw new Error('SecurityError'); } });
  people.update({ pass: PASS, here: true, visible: true, able: true });
  people.me([0, 0, 0, 0, 0]); people.update({}); people.hurry();
  assert.deepEqual([made, people.count, people.wave()], [1, 0, false]);
});

test('another page of the same player has it: not taken back and forth between two, only by the one that is looked at anew', () => {
  const t = alone();
  t.net.last.up().end(4001);
  t.pass(200000); t.people.update({});
  assert.equal(t.net.all.length, 1);
  assert.equal(t.people.elsewhere, true);
  t.people.update({ visible: false }); t.people.update({ visible: true });
  assert.equal(t.net.all.length, 2);
});

test('another player on this page, or none: the connection of the one before is closed at once and its people are gone', () => {
  const t = alone();
  t.net.last.up().say({ t: 5, all: 1, p: [[...B, 3]] });
  const [first] = t.net.all;
  t.people.update({ pass: { ...PASS, csrf: 'c-2' } });
  assert.equal(first.closed, 1000);
  assert.equal(t.people.count, 0);
  assert.equal(t.net.last.up().sent[0].csrf, 'c-2');
  t.people.update({ pass: null });
  assert.equal(t.net.last.closed, 1000);
});

test('what the server says is judged field by field, and so is what the scene says of its player', () => {
  for (const bad of ['', 'x', '1', 'null', '[]', '{"t":1.5}', '{"t":"1"}']) assert.equal(readPicture(bad), null, bad);
  assert.deepEqual(readPicture(JSON.stringify({ t: 1, p: [['a', 1, 2, 3, 4, 0, 0, -1]] })).moved, []);
  const odd = readPicture(JSON.stringify({ t: 1, all: true, g: [1, '', 'a'], p: [['a', 1, 2, 3, 4], ['a', 1, 2, 3, 256, 0, 0], ['a', 1, 2, 3, 4, 9, 0], ['a', '1', 2, 3, 4, 0, 0], [5, 1, 2, 3, 4, 0, 0], ['a', 1, 2, 3, 4, 0, 0, 2]], n: { a: '一\u202e二', b: 3 } }));
  assert.deepEqual(odd, { t: 1, all: false, gone: ['a'], moved: [{ who: 'a', place: [1, 2, 3, 4, 0], age: 0, look: 2 }], names: [['a', '一二']] });
  assert.equal(readPicture(JSON.stringify({ t: 1, p: Array.from({ length: 500 }, (_, i) => [`c${i}`, 0, 0, 0, 0, 0, 0, 1]) })).moved.length, 60);
  for (const bad of [undefined, 1, 'x', [], [1, 2, 3, 4], [1, 2, 3, 4, 5, 6], [1.5, 0, 0, 0, 0], [NaN, 0, 0, 0, 0], [0, 0, 0, 256, 0], [0, 0, 0, 0, 8], [1e9, 0, 0, 0, 0], { 0: 1, length: 5 }]) {
    assert.equal(isPlace(bad), false);
    assert.equal(readMessage({ type: 'me', at: bad }, new Set()), null);
  }
  assert.deepEqual(readMessage({ type: 'me', at: [1, 2, 3, 4, 5], name: 'x' }, new Set()), { type: 'me', at: [1, 2, 3, 4, 5], view: null });
});

test('a wave: once for two seconds, and the next one five seconds after; never while they fight or talk, nor from the scene', () => {
  const t = alone();
  const acts = () => t.net.last.sent.filter(Array.isArray).map((x) => x[4]);
  assert.equal(t.people.wave(), false);                        // (nobody would see it)
  t.net.last.up();
  assert.equal(t.people.wave(), false);
  t.people.me([1, 0, 0, 0, 5]); t.pass(200);                   // the scene says so by itself: they stand
  assert.deepEqual(acts(), [0]);
  assert.equal(t.people.wave(), true);
  assert.deepEqual(t.told.filter((m) => m.type === 'wave'), [{ type: 'wave' }]);
  for (let i = 0; i < 100; i += 1) assert.equal(t.people.wave(), false);
  t.pass(1900); assert.deepEqual(acts(), [0, 5]);
  t.people.me([2, 0, 0, 0, 1]); assert.equal(acts().at(-1), 5);          // walks on, waving
  t.pass(400); assert.equal(acts().at(-1), 1);
  t.pass(2500); assert.equal(t.people.wave(), false);
  t.pass(300); assert.equal(t.people.mayWave, true);
  for (const act of [3, 4]) { t.people.me([2, 0, 0, 0, act]); assert.equal(t.people.wave(), false); }
  t.people.me([2, 0, 0, 0, 0]); t.pass(200); t.people.wave(); t.pass(200);
  t.people.me([2, 0, 0, 0, 3]); t.pass(200);                   // attacked in the middle of it
  assert.equal(acts().at(-1), 3);
  t.people.me(null);
  assert.equal(t.people.mayWave, false);
});

test('to sit is asked of the scene, which says so; who sits can wave, and nobody presses it to and fro', () => {
  const t = alone();
  const asked = () => t.told.filter((m) => m.type === 'sit').map((m) => m.on);
  assert.equal(t.people.sit(), false);                         // (the scene has not said where they are)
  t.net.last.up();
  t.people.me([1, 0, 0, 0, 0]);
  assert.equal(t.people.sit(), true);
  for (let i = 0; i < 100; i += 1) assert.equal(t.people.sit(), false);
  assert.deepEqual([asked(), t.people.sits, t.net.last.sent.at(-1)], [[true], false, [1, 0, 0, 0, 0]]);        // where one cannot sit, nothing comes of it
  const changes = t.changes;
  t.pass(1000); t.people.me([1, 0, 0, 0, 6]); t.pass(200);
  assert.deepEqual([t.people.sits, t.changes > changes, t.net.last.sent.at(-1)], [true, true, [1, 0, 0, 0, 6]]);
  assert.equal(t.people.wave(), true); t.pass(200);
  assert.equal(t.net.last.sent.at(-1)[4], 5);
  t.pass(2000); assert.equal(t.net.last.sent.at(-1)[4], 6);    // and sits on
  assert.equal(t.people.sit(), true);
  assert.deepEqual(asked(), [true, false]);
  t.pass(1000);
  for (const act of [3, 4]) { t.people.me([1, 0, 0, 0, act]); assert.deepEqual([t.people.maySit, t.people.sit()], [false, false]); }
  t.people.me([1, 0, 0, 0, 0]); assert.equal(t.people.maySit, true);
  t.people.on = false;
  assert.equal(t.people.sit(), false);                         // (the scene says nothing of them then)
});

test('their character is not where they walk: nothing is said of them, until it is there', () => {
  const t = alone();
  t.net.last.up();
  t.people.update({ there: false });
  t.people.me([5, 0, 0, 0, 0]); t.pass(1000);
  assert.deepEqual(t.net.last.sent.slice(1), []);
  t.people.update({ there: true });
  assert.deepEqual(t.net.last.sent.at(-1), [5, 0, 0, 0, 0]);
  t.people.update({ there: false });
  assert.equal(t.net.last.sent.at(-1), 0);
});

test('each player of this browser is asked for themselves, and what one said is not what another wants', () => {
  const storage = kept({ 'seed.shell.people': '1' });          // (of the prototype: of nobody)
  const t = alone({ storage });
  assert.deepEqual([t.people.asked, t.people.on, t.net.all.length], [false, false, 0]);
  t.people.on = true;
  assert.equal(t.net.all.length, 1);
  t.people.update({ pass: { ...PASS, player: 'p_b', csrf: 'c-2' } });
  assert.deepEqual([t.people.asked, t.people.on, t.net.last.closed], [false, false, 1000]);
  t.people.update({ pass: PASS });
  assert.deepEqual([t.people.asked, t.people.on], [true, true]);
  t.people.update({ pass: null });
  assert.equal(t.people.on, false);
  const blockedStorage = { getItem() { throw new Error('no'); }, setItem() { throw new Error('no'); } };
  const u = alone({ storage: blockedStorage });
  u.people.on = false;
  assert.equal(u.people.asked, true);                          // not again and again on this page
});

test('what was chosen last on any page of this browser holds on all of them, at once and when one is looked at again', () => {
  const storage = kept();
  const [a, b] = [alone({ storage }), alone({ storage })];
  a.people.on = true; a.people.named = true;
  assert.equal(a.net.last.up().sent[0].name, true);
  a.people.me([1, 0, 0, 0, 0]);
  b.people.stored('seed.shell.people.p_a');
  assert.equal(b.net.all.length, 1);
  b.net.last.up(); a.net.last.end(4001);                       // the other page has it now
  b.people.on = false; b.people.named = false;
  const made = a.net.all.length;
  a.people.update({ visible: false }); a.people.update({ visible: true });      // back, and nothing was heard of it
  assert.deepEqual([a.people.on, a.people.named, a.net.all.length, a.told.at(-1)], [false, false, made, { type: 'share', on: false }]);
  // while it is the one that is connected: told at once
  a.people.on = true; a.people.named = true;
  const net = a.net.last.up();
  storage.setItem('seed.shell.people.name.p_a', '0'); a.people.stored('seed.shell.people.name.p_a');
  assert.deepEqual([net.closed, a.net.last.up().sent[0].name], [1000, false]);
  storage.setItem('seed.shell.people.p_a', '0'); a.people.stored('somebody.elses'); assert.equal(a.net.last.closed, null);
  a.people.stored('seed.shell.people.p_a');
  assert.deepEqual([a.net.last.closed, a.people.on], [1000, false]);
  // a storage that is full keeps what it had: here holds what was pressed here, until another page says something
  const full = { ...storage, setItem() { throw new Error('full'); } };
  const c = alone({ storage: full });
  c.people.on = true;
  assert.equal(c.people.on, true);
  c.people.stored('seed.shell.people.p_a');
  assert.equal(c.people.on, false);
  const d = alone({ storage: null });
  d.people.on = true;
  assert.equal(d.net.all.length, 1);
});

test('turned off, gone on, and turned on again: where they were is not said again', () => {
  const t = alone();
  t.net.last.up(); t.people.me([700, 0, 0, 0, 0]);
  t.people.on = false;
  t.people.me([900, 0, 0, 0, 0]);                              // (a scene that says it unasked)
  t.people.on = true;
  t.net.last.up(); t.pass(5000);
  assert.deepEqual(t.net.last.sent.slice(1), []);
  t.people.me([900, 0, 0, 0, 0]);
  assert.deepEqual(t.net.last.sent.slice(1), [[900, 0, 0, 0, 0]]);
});

test('a page nobody looks at says so even when it connects late, and is connected again when somebody does', () => {
  const t = alone();
  t.people.update({ visible: false });
  assert.deepEqual(t.net.last.up().sent.slice(1), [1]);
  t.net.last.end(4002); t.pass(200000);
  assert.equal(t.net.all.length, 1);
  t.people.update({ visible: true });
  assert.equal(t.net.all.length, 2);
  t.net.last.up().end(4002);                                   // it came back in the moment it was let go
  assert.equal(t.net.all.length, 3);
});

test('everybody is listed, on which side of the picture and how far; a name only of who stands beside', () => {
  const t = alone();
  t.net.last.up().say({ tick: 200 });
  t.people.me([0, 0, 0, 0, 0], 0);                             // looks along +z: +x is on the left
  const at = [[0, 500], [500, 500], [500, 0], [500, -500], [0, -500], [-500, -500], [-500, 0], [-500, 500]];
  t.net.last.say({ t: 1, all: 1, p: at.map(([x, z], i) => [`c${i}`, x, 0, z, 0, 0, 0, i]), n: { c0: '阿樹' } });
  const ways = () => t.people.list().sort((a, b) => a.look - b.look).map((p) => p.way);
  assert.deepEqual(ways(), ['前方', '左前方', '左邊', '左後方', '後方', '右後方', '右邊', '右前方']);
  t.people.me([0, 0, 0, 0, 0], 16);
  assert.deepEqual(ways().slice(0, 3), ['後方', '右後方', '右邊']);
  t.people.me([0, 0, 0, 0, 0]);
  assert.deepEqual(new Set(ways()), new Set([null]));
  assert.deepEqual(t.people.list().map((p) => p.name).filter(Boolean), []);
  t.people.me([0, 0, 300, 0, 0]); assert.equal(t.people.list()[0].name, '阿樹');
  t.net.last.say({ t: 2, p: Array.from({ length: 12 }, (_, i) => [`d${i}`, 1000 + i, 0, 0, 0, 0, 0, 1]) });
  assert.equal(t.people.list().length, 20);
  t.net.last.say({ t: 3, g: ['c0'] });
  assert.deepEqual(t.people.list().at(-1), { who: 'p1', look: 0, name: null, metres: null, way: null });
});

test('one who went a moment ago can still be blocked, one of another connection cannot, and the server says whether there is anybody', () => {
  const t = alone();
  t.net.last.up().say({ tick: 200 }).say({ t: 5, all: 1, p: [[...B, 3]] });
  assert.equal(t.people.blocked, false);
  t.net.last.say({ t: 6, g: ['serverCodeB'], n: { serverCodeB: '阿樹' } });
  assert.deepEqual(t.people.list(), [{ who: 'p1', look: 3, name: null, metres: null, way: null }]);
  const ends = [];
  const block = (who) => { t.people.block(who, (holds) => ends.push(holds)); return ends.at(-1); };
  block('p1');
  assert.deepEqual(t.net.last.sent.at(-1), { block: 'serverCodeB' });
  t.net.last.say({ block: 'serverCodeB', ok: 1 });
  assert.deepEqual([ends, t.people.list(), t.people.blocked], [[true], [], true]);
  t.net.last.say({ t: 7, p: [[...B, 3]] }).say({ t: 8, g: ['serverCodeB'] });
  t.pass(61000);
  assert.deepEqual(t.people.list(), []);
  t.net.last.say({ t: 9, p: [[...B, 3]] }).end(1006);
  assert.equal(block('p3'), false);
  t.pass(2000);
  t.net.last.up().say({ tick: 200, blocked: 1 });
  assert.deepEqual([t.people.list(), block('p3')], [[], false]);        // (another connection has other codes)
  assert.equal(t.people.blocked, true);
  t.people.update({ pass: { ...PASS, player: 'p_b' } });
  assert.equal(t.people.blocked, false);
});

// ───────────────────────────────── on the page

const asking = (p) => p.$('log').hidden === false && p.$('log').getAttribute('aria-label') === '讓附近的玩家看到你？';
async function meeting(more = {}, answers = {}) {
  const net = sockets();
  const api = playApi({ ids: true });
  api.presence = { ...OFFER, names: false };
  const p = await open({ api, local: kept(answers), supports: { people: true, wave: true, input: true },
    people: { socket: net.make, later: (fn, ms) => (ms === 4000 ? null : setTimeout(fn, ms)) }, ...more });        // (timers of this page are over at once; not the one for an answer)
  p.net = net;
  await p.door();
  await pass(120);
  return p;
}

test('they are asked once, when they are in: yes is a socket, no and to close it are none, and the next visit does not ask', async () => {
  for (const [answer, sockets, value] of [['好', 1, '1'], ['不要', 0, '0'], ['關閉', 0, '0']]) {
    const local = kept();
    const p = await meeting({ local });
    assert.equal(asking(p), true, answer);
    assert.deepEqual([p.net.all.length, p.sceneSaid('input').at(-1)], [0, [false]]);
    await p.press('log', answer);
    assert.deepEqual([asking(p), p.net.all.length, local.getItem('seed.shell.people.p_a'), p.sceneSaid('input').at(-1)], [false, sockets, value, [true]], answer);
    const again = await meeting({ local });
    assert.deepEqual([asking(again), again.net.all.length], [false, sockets]);
  }
});

test('nobody is asked who is not signed in, where the server does not have it, or in a scene that cannot show it', async () => {
  for (const more of [{ who: null }, { api: playApi({ ids: true }) }, { supports: { input: true } }]) {
    const p = await meeting(more);
    assert.deepEqual([asking(p), p.net.all.length, p.$('btn-wave').hidden], [false, 0, true]);
  }
});

test('the button to wave: there when somebody is, by hand, by the key in the scene and on the page; not in a talk', async () => {
  const p = await meeting({}, { 'seed.shell.people.p_a': '1' });
  const waves = () => p.sceneSaid('wave').length;
  p.net.last.up(); await pass();
  p.link.me({ x: 1, y: 0, z: 0, heading: 0, act: 0 }); await pass();
  assert.equal(p.$('btn-wave').hidden, true);
  p.net.last.say({ t: 1, all: 1, p: [['serverCodeB', 150, 0, 0, 0, 0, 0, 2]] }); await pass();
  assert.deepEqual([p.$('btn-wave').hidden, p.$('btn-wave').getAttribute('aria-disabled')], [false, 'false']);
  p.on('keydown', { code: 'KeyG' }); for (const end = performance.now() + 250; performance.now() < end;) await pass();        // (the timers of this page are over at once)
  assert.deepEqual([waves(), p.net.last.sent.at(-1), p.$('btn-wave').getAttribute('aria-disabled')], [1, [100, 0, 0, 0, 5], 'true']);
  p.$('btn-wave').click(); p.on('keydown', { code: 'KeyG' }); await pass();
  assert.equal(waves(), 1);
  await meet(p);
  assert.equal(p.$('btn-wave').hidden, true);
  p.on('keydown', { code: 'KeyG' }); await pass();
  assert.equal(waves(), 1);
});

test('the button to sit: there without anybody around, by hand, by the key in the scene and on the page; not in a talk', async () => {
  const p = await meeting({ supports: { people: true, wave: true, sit: true, input: true } }, { 'seed.shell.people.p_a': '1' });
  const button = p.$('btn-sit');
  p.net.last.up(); await pass();
  assert.deepEqual([button.hidden, button.getAttribute('aria-disabled')], [false, 'true']);
  p.link.me({ x: 1, y: 0, z: 0, heading: 0, act: 0 }); await pass();
  assert.deepEqual([button.getAttribute('aria-disabled'), button.getAttribute('aria-pressed'), p.$('btn-wave').hidden], ['false', 'false', true]);
  p.on('keydown', { code: 'KeyX' }); await pass();
  assert.deepEqual(p.sceneSaid('sit'), [[true]]);
  p.link.me({ x: 1, y: 0, z: 0, heading: 0, act: SITS }); await pass();
  assert.equal(button.getAttribute('aria-pressed'), 'true');
  for (const end = performance.now() + 1050; performance.now() < end;) await pass();
  button.click(); await pass();
  assert.deepEqual(p.sceneSaid('sit'), [[true], [false]]);
  await meet(p);
  assert.equal(button.hidden, true);
  p.on('keydown', { code: 'KeyX' }); await pass();
  assert.equal(p.sceneSaid('sit').length, 2);
  for (const [supports, answer] of [[{ people: true, wave: true }, '1'], [{ people: true, sit: true }, '0']]) {        // a scene without it, a player without it
    const q = await meeting({ supports }, { 'seed.shell.people.p_a': answer });
    q.link.me({ x: 1, y: 0, z: 0, heading: 0, act: 0 }); q.on('keydown', { code: 'KeyX' }); await pass();
    assert.deepEqual([q.$('btn-sit').hidden, q.raw.filter((m) => m.type === 'sit')], [true, []]);
  }
});

test('what the guide says of the two, and the words of a scene make room for their buttons on a phone on its side', () => {
  const says = (more) => controls({ touch: true, talkKey: 'E', opens: false, ...more }).filter((x) => ['wave', 'sit'].includes(x.id)).map((x) => x.name);
  assert.deepEqual([says({}), says({ waves: true, sits: true })], [[], ['揮手', '坐下']]);
  const words = (w, h, beside) => layout({ w, h, beside }).words.w;
  assert.deepEqual([words(568, 320, 1) - words(568, 320, 2), words(390, 844, 2)], [60, words(390, 844, 0)]);
  assert.ok(words(568, 320, 2) >= 180, String(words(568, 320, 2)));
  assert.deepEqual([[480, 320], [540, 320], [568, 320], [480, 480], [390, 844], [800, 500]].map(([w, h]) => kindOf(w, h)), ['side', 'side', 'side', 'phone', 'phone', 'desk']);        // as the scenes have it
  assert.equal(words(540, 320, 0) - words(540, 320, 2), 120);
});

test('the scene hears nothing of a wave it does not know, and its key is quiet where nothing is shared', async () => {
  const p = await meeting({ supports: { people: true } }, { 'seed.shell.people.p_a': '1' });
  p.net.last.up().say({ t: 1, all: 1, p: [['serverCodeB', 150, 0, 0, 0, 0, 0, 2]] });
  p.link.me({ x: 1, y: 0, z: 0, heading: 0, act: 0 }); await pass();
  assert.equal(p.$('btn-wave').hidden, true);
  assert.deepEqual(p.raw.filter((m) => m.type === 'wave'), []);
  const off = await meeting({}, { 'seed.shell.people.p_a': '0' });
  const { postMessage } = MessagePort.prototype; const heard = [];
  MessagePort.prototype.postMessage = function (m, ...more) { heard.push(m?.type); return postMessage.call(this, m, ...more); };
  try { off.on('keydown', { code: 'KeyG' }); await pass(); } finally { MessagePort.prototype.postMessage = postMessage; }
  assert.deepEqual([off.sceneSaid('wave'), heard.includes('wave')], [[], false]);
});

test('from the menu: everybody by how they look and where, also for who hears it; and what became of a block is said once it is known', async () => {
  const scenes = list({ looks: ['綠披風', '藍圍巾'] });
  const p = await meeting({ scenes }, { 'seed.shell.people.p_a': '1' });
  const openList = async () => { p.$('btn-menu').click(); await pass(); await p.press('menu', '附近玩家'); };
  const rows = () => [...p.$('log').querySelectorAll('.row')].map((x) => x.getAttribute('aria-label'));
  await openList();
  assert.match(p.$('log').textContent, /連線中/);
  await p.press('log', '關閉');
  const spot = (code, x, z, look) => [code, x, 0, z, 0, 0, 0, look];
  p.net.last.up().say({ tick: 200, blocked: 1 }).say({ t: 1, all: 1, p: [spot('B', 200, 600, 2), spot('C', 700, 0, 1), spot('D', 700, 0, 3), spot('E', 40, 0, 0)] });
  p.link.me({ x: 0, y: 0, z: 0, heading: 0, act: 0, view: 0 }); await pass();
  await openList();
  assert.match(p.$('log').textContent, /重新看見擋過的人/);
  assert.deepEqual(rows(), ['綠披風 4，身邊', '綠披風 1，前方 6 公尺', '藍圍巾 2，左邊 7 公尺', '藍圍巾 3，左邊 7 公尺']);
  p.net.last.say({ t: 2, g: ['B'] }); await pass();
  await p.press('log', '綠披風 1前方 6 公尺');                     // (they went meanwhile: the line is still theirs)
  assert.deepEqual(p.net.last.sent.at(-1), { block: 'B' });
  assert.doesNotMatch(p.told.join(), /看不到彼此/);
  p.net.last.say({ block: 'B', ok: 1 }); await pass();
  assert.equal(p.told.at(-1), '你們看不到彼此了。');
  await openList();
  await p.press('log', '綠披風身邊');
  p.net.last.say({ block: 'E', ok: 0 }); await pass();
  assert.equal(p.told.at(-1), '沒有擋成，請再試一次。');
  await openList();
  await p.press('log', '綠披風身邊');
  p.net.last.end(1006); await pass();
  assert.equal(p.told.at(-1), '還不確定有沒有擋成，等一下再看。');
});

test('of those who look alike each keeps their number, and the scene is told whom a line speaks of', async () => {
  const scenes = list({ looks: ['綠披風'] });
  const p = await meeting({ scenes, supports: { people: true, input: true, point: true } }, { 'seed.shell.people.p_a': '1' });
  const openList = async () => { p.$('btn-menu').click(); await pass(); await p.press('menu', '附近玩家'); return [...p.$('log').querySelectorAll('.row')]; };
  p.link.me({ x: 0, y: 0, z: 0, heading: 0, act: 0 });
  p.net.last.up().say({ t: 1, all: 1, p: [['B', 200, 0, 0, 0, 0, 0, 0], ['C', 500, 0, 0, 0, 0, 0, 0]] }); await pass();
  p.link.me({ x: 0, y: 0, z: 0, heading: 0, act: 1 }); await pass();
  assert.deepEqual((await openList()).map((x) => x.getAttribute('aria-label')), ['綠披風 1，2 公尺', '綠披風 2，5 公尺']);
  await p.press('log', '關閉');
  p.net.last.say({ t: 2, p: [['B', 900, 0, 0, 0, 0, 0]] }); await pass();
  const rows = await openList();
  assert.deepEqual(rows.map((x) => x.getAttribute('aria-label')), ['綠披風 2，5 公尺', '綠披風 1，9 公尺']);
  rows[1].dispatchEvent({ type: 'pointerenter' }); await pass();
  rows[0].focus(); await pass();
  await p.press('log', '關閉');
  const said = p.sceneSaid('point').map(([who]) => who);
  assert.deepEqual([said.includes('p1'), said.includes('p2'), said.at(-1)], [true, true, null]);
  const before = await meeting({ scenes }, { 'seed.shell.people.p_a': '1' });          // a scene that does not know of it
  before.net.last.up().say({ t: 1, all: 1, p: [['B', 200, 0, 0, 0, 0, 0, 0]] }); await pass();
  before.$('btn-menu').click(); await pass(); await before.press('menu', '附近玩家');
  before.$('log').querySelector('.row').focus(); await pass();
  assert.deepEqual(before.raw.filter((m) => m.type === 'point'), []);
});

test('the settings say what another page chose, and a press on a line that says something old does nothing but say it anew', async () => {
  const local = kept();
  const p = await meeting({ local });
  await p.press('log', '好');
  p.net.last.up(); await pass();
  p.$('btn-menu').click(); await pass(); await p.press('menu', '設定');
  const line = () => [...p.$('menu').querySelectorAll('.row')].find((x) => x.textContent.startsWith('看見其他玩家')).textContent;
  assert.equal(line(), '看見其他玩家開');
  local.setItem('seed.shell.people.p_a', '0');
  p.window.dispatchEvent({ type: 'storage', key: 'seed.shell.people.p_a' }); await pass();
  assert.deepEqual([line(), p.net.last.closed], ['看見其他玩家關', 1000]);
  await p.press('menu', '看見其他玩家'); assert.equal(line(), '看見其他玩家開');           // (this one is meant)
  p.net.last.up(); await pass();
  const made = p.net.all.length;
  local.setItem('seed.shell.people.p_a', '0');                  // nobody heard of it: the line says something old
  await p.press('menu', '看見其他玩家');
  assert.deepEqual([line(), local.getItem('seed.shell.people.p_a'), p.net.all.length], ['看見其他玩家關', '0', made]);
});

test('without words for how they look: a player, and where; without the way the scene looks: how far', async () => {
  const p = await meeting({}, { 'seed.shell.people.p_a': '1' });
  p.net.last.up().say({ t: 1, all: 1, p: [['B', 500, 0, 0, 0, 0, 0, 2]] });
  p.link.me({ x: 0, y: 0, z: 0, heading: 0, act: 0 }); await pass();
  p.$('btn-menu').click(); await pass(); await p.press('menu', '附近玩家');
  assert.equal(p.$('log').querySelector('.row').getAttribute('aria-label'), '一位玩家，5 公尺');
});

test('asked here, and answered on another page: to close the question changes nothing', async () => {
  const local = kept();
  const p = await meeting({ local });
  local.setItem('seed.shell.people.p_a', '1');
  await p.press('log', '關閉');
  assert.equal(local.getItem('seed.shell.people.p_a'), '1');
});

test('off at the server: the page asks for no socket, the menu has no word of it, and the scene is told nothing new', async () => {
  const net = sockets();
  const p = await open({ local: kept({ 'seed.shell.people.p_a': '1' }), supports: { people: true }, people: { socket: net.make } });
  await p.door();
  await pass(120);
  p.$('btn-menu').click(); await pass();
  assert.doesNotMatch(p.$('menu').textContent, /玩家/);
  await p.press('menu', '設定');
  assert.doesNotMatch(p.$('menu').textContent, /玩家|名字/);
  assert.deepEqual([net.all.length, p.sceneSaid('people'), p.raw.filter((m) => ['share', 'people'].includes(m.type))], [0, [], []]);
});

test('turned on in the menu: a socket, the scene is asked where the player is, and the name of one beside is written here alone', async () => {
  const net = sockets();
  const api = playApi({ ids: true });
  api.presence = OFFER;
  const p = await open({ api, local: kept({ 'seed.shell.people.p_a': '0' }), supports: { people: true }, people: { socket: net.make } });
  await p.door();
  await pass(120);
  assert.equal(net.all.length, 0);
  p.$('btn-menu').click(); await pass();
  await p.press('menu', '設定');
  await p.press('menu', '看見其他玩家');
  assert.equal(net.all.length, 1);
  assert.match(p.$('menu').textContent, /附近的玩家也看得到你/);
  net.last.up();
  await pass();
  p.link.me({ x: 1, y: 0, z: -2, heading: -Math.PI / 2, act: 0 }); await pass();
  assert.deepEqual(net.last.sent.at(-1), [100, 0, -200, 192, 0]);
  net.last.say({ t: 1, all: 1, p: [['serverCodeB', 150, 0, -200, 0, 0, 0, 2]], n: { serverCodeB: '阿樹' } }); await pass();
  assert.deepEqual(p.sceneSaid('people').at(-1)[0], { all: true, here: [['p1', 150, 0, -200, 0, 0, 0, 2]], gone: [] });
  assert.doesNotMatch(JSON.stringify([p.toScene, p.raw, p.said]), /阿樹|serverCode|csrf/);
  p.$('ground').click(); await pass();
  assert.equal(p.$('cue').parentNode.querySelector('.beside')?.textContent, '旁邊是阿樹');
});

// ───────────────────────────────── the scene's side

test('who waves on the spot does so for as long as it was, and then stands', () => {
  let now = 0;
  const places = createPlaces({ delay: 400, clock: () => now });
  places.hear({ here: [['p1', 0, 0, 0, 0, 0, 0, 1]] });
  let waved = 0;
  for (now = 1000; now < 5000; now += 20) {
    if (now === 1000) places.hear({ here: [['p1', 0, 0, 0, 0, WAVES, 0, 1]] });
    if (now === 3000) places.hear({ here: [['p1', 0, 0, 0, 0, 0, 0, 1]] });
    if (places.now()[0].act === WAVES) waved += 20;
  }
  assert.ok(waved >= 1900 && waved <= 2100, String(waved));
  assert.equal(places.now()[0].act, 0);
});

test('who sits does so where they are: never while they are on their way, also when they wave, and for as long as nothing else is heard', () => {
  let now = 0;
  const places = createPlaces({ delay: 400, clock: () => now });
  const seen = [];
  const said = { 0: [0, 1], 200: [80, 1], 400: [160, SITS], 3000: [160, WAVES], 5000: [160, SITS], 7000: [200, 1], 7200: [280, WAVES], 9200: [280, 0] };
  for (; now < 10000; now += 20) {
    if (said[now]) places.hear({ here: [['p1', said[now][0], 0, 0, 0, said[now][1], 0, 1]] });
    const [p] = places.now();
    seen.push({ t: now - 400, ...p });
  }
  const at = (t) => seen.find((p) => p.t === t);
  assert.ok(seen.every((p) => !p.sits || p.x === 1.6), 'nobody slides about sitting');
  assert.ok(seen.every((p) => p.act !== SITS || p.sits));
  assert.deepEqual([300, 420, 2700, 3200, 5200, 6700].map((t) => [at(t).act, at(t).sits]), [[1, false], [SITS, true], [SITS, true], [WAVES, true], [SITS, true], [SITS, true]]);
  assert.deepEqual([at(6900).sits, at(8000).act, at(8000).sits], [false, WAVES, false]);
});

test('between two places they walk evenly, turn the short way, and stand when nothing more is heard', () => {
  let now = 0;
  const places = createPlaces({ delay: 400, clock: () => now });
  const x = [];
  for (; now < 4000; now += 20) {
    if (now % 200 === 0 && now <= 2000) places.hear({ here: [['p1', now / 10 * 3, 0, 0, (250 + now / 200) % 256, now === 2000 ? 0 : 1, 0, 1]] });
    const [p] = places.now();
    if (now >= 700) x.push([now, p.x, p.heading, p.speed]);
  }
  for (let i = 1; i < x.length && x[i][0] <= 2380; i += 1) assert.ok(Math.abs(x[i][1] - x[i - 1][1] - 0.06) < 0.002, `${x[i]} after ${x[i - 1]}`);       // 3 m/s
  for (let i = 1; i < x.length; i += 1) assert.ok(Math.abs(Math.atan2(Math.sin(x[i][2] - x[i - 1][2]), Math.cos(x[i][2] - x[i - 1][2]))) < 0.05);
  assert.deepEqual(x.at(-1).slice(1, 2).concat(x.at(-1)[3]), [6, 0]);
});

test('a long pause is not walked through slowly, a gate is not run through, and one who is gone fades', () => {
  let now = 0;
  const places = createPlaces({ delay: 400, clock: () => now });
  places.hear({ here: [['p1', 0, 0, 0, 0, 0, 0, 1]] });
  now = 10000; places.hear({ here: [['p1', 60, 0, 0, 0, 1, 0, 1]] });
  now = 10100; assert.equal(places.now()[0].x, 0);
  now = 10300; assert.ok(places.now()[0].x > 0.2 && places.now()[0].x < 0.4);
  places.hear({ here: [['p1', 9000, 0, 0, 0, 1, 0, 1]] });
  const seen = [];
  for (; now < 10900; now += 10) { const [p] = places.now(); seen.push(p.x); }
  assert.ok(seen.every((v) => v < 2 || v > 88), 'nobody is in between');
  places.hear({ gone: ['p1'] });
  now += 250; assert.ok(places.now()[0].fresh <= 0.51);
  now += 300; assert.deepEqual([places.now(), places.size], [[], 0]);
});

test('a look that comes while they are asked is no answer', async () => {
  const local = kept(), p = await meeting({ local, scenes: list({ appearance: 'mist' }) });
  assert.equal(asking(p), true);
  const sheet = p.document.head.querySelectorAll('link').find((x) => /looks\//.test(x.getAttribute('href') ?? ''));
  sheet.dispatchEvent(event('load')); await pass();
  assert.deepEqual([asking(p), local.getItem('seed.shell.people.p_a')], [true, null]);
  await p.press('log', '好');
  assert.equal(local.getItem('seed.shell.people.p_a'), '1');
});

test('names and held items are limited to 40 whole code points', () => {
  const name = '李' + '𠮷'.repeat(20);
  const item = '弓' + '𠮷'.repeat(39);
  const picture = readPicture(JSON.stringify({ t: 1, n: { a: name, b: item + '多' }, h: { a: item + '多' } }));
  assert.deepEqual(picture.names, [['a', name], ['b', item]]);
  assert.deepEqual(picture.hands, [['a', item]]);
});

for (const gap of [200, 1, 0]) {
  test(`positions arriving ${gap} ms apart: talking stops motion and a burst does not accelerate a walk`, () => {
    let now = 0;
    const places = createPlaces({ delay: 0, clock: () => now });
    const acts = [0, SITS, 4, 1, 2, WAVES];
    places.hear({ here: acts.map((act) => ['p' + act, 0, 0, 0, 0, 1, 0, 1]) });
    now = gap;
    places.hear({ here: acts.map((act) => ['p' + act, 60, 0, 0, 0, act, 0, 1]) });
    now = Math.max(1, gap) + 100;
    for (const p of places.now()) {
      assert.equal(p.who, 'p' + p.act);
      const still = [0, SITS, 4].includes(p.act);
      assert.ok(Math.abs(p.x - (still ? 0.6 : 0.9)) < 1e-6, `${p.who}: ${p.x}`);
      assert.equal(p.speed, still ? 0 : 3);
    }
  });
}

test('a large diagonal step bounds prediction speed without shortening the reported step', () => {
  let now = 0;
  const places = createPlaces({ delay: 0, clock: () => now });
  places.hear({ here: [['p1', 0, 0, 0, 0, 2, 0, 1]] });
  now = 1;
  places.hear({ here: [['p1', 480, 0, 640, 0, 2, 0, 1]] });
  assert.deepEqual([places.now()[0].x, places.now()[0].z], [4.8, 6.4]);
  now += 100;
  const [p] = places.now();
  assert.ok(Math.hypot(p.x - 4.8, p.z - 6.4) <= 1.000001);
  assert.ok(p.speed <= 10);
});
