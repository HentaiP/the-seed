// Whether the player acts in the scene now, and whether they want to hear it: said alike by this shell and by other hosts
// of a scene, understood by a scene in either, and nothing new for a scene or a shell of before.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { TELLS, readMessage, readReady } from '../src/protocol.js';
import { input, meet, open, pass, say } from './page.js';

const NEW = { input: true, audio: true };
const memory = (was = {}) => { const m = new Map(Object.entries(was)); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), all: () => Object.fromEntries(m) }; };
const said = (p) => p.sceneSaid('input').map(([on]) => on);
const heard = (p) => p.sceneSaid('audio').map(([a]) => a);
const menu = async (p) => { p.$('btn-menu').click(); await pass(); };
const row = (p, name) => p.$('menu').querySelectorAll('.item').find((x) => x.textContent.startsWith(name));
const settings = async (p) => { await menu(p); await p.press('menu', '設定'); };
/** The shell is an older one from here on: it says nothing of these two, nor that it does not. */
const older = (p) => {
  let to = null;
  Object.defineProperty(p, 'deliver', { get: () => to && ((e) => {
    const { tells, ...data } = e.data;
    const [port] = e.ports;
    if (!port) { to(e); return; }
    const c = new MessageChannel();
    p.ports.push(c.port1, c.port2, port);
    port.onmessage = (m) => { if (!TELLS.includes(m.data.type)) c.port1.postMessage(m.data); };
    c.port1.onmessage = (m) => port.postMessage(m.data);
    to({ ...e, data, ports: [c.port2] });
  }), set(fn) { to = fn; } });
};

test('the player acts in the scene exactly while nothing of ours is open, each change is said once, and a new page of it hears how it is', async () => {
  const p = await open({ supports: NEW }); assert.deepEqual(said(p), [false]);
  await p.door(); assert.deepEqual(said(p), [false, true]);
  await meet(p); assert.deepEqual(said(p), [false, true, false]); assert.ok(p.iframe.inert);
  await p.press('talk', '離開'); assert.deepEqual(said(p), [false, true, false, true]);
  await menu(p); assert.equal(said(p).at(-1), false);
  await p.press('menu', '設定'); assert.equal(said(p).length, 5);           // from one window to the next nothing changes
  p.load(); await pass(120); assert.deepEqual(said(p), [false]);
  p.shell.keys.check(); p.$('ground').dispatchEvent({ type: 'click' }); await pass(); assert.deepEqual(said(p), [false, true]);
  assert.equal(p.iframe.inert, false);
});

test('a cut scene of theirs takes nothing from the player that we have a say in; a talk goes on taking it meanwhile', async () => {
  const p = await open({ supports: NEW }); await p.door();
  p.link.busy(true); await pass(); assert.equal(said(p).at(-1), true); p.link.busy(false); await pass();
  await meet(p); p.link.busy(true); await pass(); assert.equal(said(p).at(-1), false);
});

test('mute: one switch for the scene and for our own voice, kept in this browser, said at once on every page of the scene', async () => {
  const kept = memory(); const p = await open({ supports: NEW, local: kept }); await p.door(); assert.deepEqual(heard(p), [{ muted: false }]);
  await settings(p); const at = row(p, '靜音'); assert.equal(at.textContent, '靜音關');
  at.click(); await pass(); assert.equal(at.textContent, '靜音開'); assert.deepEqual(heard(p).at(-1), { muted: true });
  p.$('ground').dispatchEvent({ type: 'click' }); await pass();
  p.spoken.length = 0; await meet(p); await say(p, '在嗎'); p.api.commit('t_1', '他抬起頭。\n\n守門人：「門還開著。」'); p.api.streams.at(-1).now(); await pass(200);
  assert.match(p.$('line').textContent, /門還開著/); assert.deepEqual(p.spoken.filter(Boolean), []);
  p.load(); await pass(120); assert.deepEqual(heard(p), [{ muted: true }]);
  const q = await open({ supports: NEW, local: kept }); await q.door(); assert.deepEqual(heard(q), [{ muted: true }]);
  await settings(q); row(q, '靜音').click(); await pass(); assert.deepEqual(heard(q).at(-1), { muted: false }); assert.equal(kept.all()['seed.shell.muted'], '0');
});

test('muted while a line is read aloud: it stops', async () => {
  const p = await open({ supports: NEW, local: memory() }); await p.door(); await settings(p); p.spoken.length = 0; row(p, '靜音').click(); assert.deepEqual(p.spoken, [null]);
});

test('a scene of before hears nothing new, in no word of the hello either; it has no switch, and what another scene was muted by does not silence our voice', async () => {
  const p = await open({ local: memory({ 'seed.shell.muted': '1' }) }); await p.door(); await meet(p); await say(p, '在嗎');
  assert.deepEqual(p.toScene.map(({ data }) => Object.keys(data)), [['seed', 'type', 'version', 'reducedMotion']]);
  assert.ok(p.raw.length > 5); assert.ok(p.raw.every(({ type }) => !TELLS.includes(type)));
  p.api.commit('t_1', '他抬起頭。\n\n守門人：「門還開著。」'); p.api.streams.at(-1).now(); await pass(200); assert.equal(p.spoken.filter(Boolean).length, 1);
  await p.press('talk', '離開'); await settings(p); assert.ok(!row(p, '靜音'));
});

test('a scene that knows one of the two hears of that one', async () => {
  const p = await open({ supports: { audio: true } }); assert.deepEqual(p.toScene[0].data.tells, ['audio']); assert.ok(p.raw.every(({ type }) => type !== 'input'));
});

test('a new scene in a shell of before: it hears of the door and of a talk all the same, never of the sound', async () => {
  const p = await open({ supports: NEW, kit: false }); older(p); p.load(); await pass(200); assert.deepEqual(said(p), [false]);
  await p.door(); await pass(120); assert.deepEqual(said(p), [false, true]);
  await meet(p); await pass(60); assert.deepEqual(said(p), [false, true, false]); assert.ok(input(p));
  await p.press('talk', '離開'); await pass(60); assert.deepEqual(said(p), [false, true, false, true]);
  assert.deepEqual(heard(p), []);
});

test('nobody signed in: they may look around, so they act in it', async () => {
  const p = await open({ supports: NEW, who: null, api: playApi({ ids: true }) }); await p.door(); assert.deepEqual(said(p), [false, true]);
});

test('a scene cannot say either of them, and may name more than there is', () => {
  for (const m of [{ type: 'input', active: true }, { type: 'audio', muted: true }]) assert.equal(readMessage(m, new Set()), null);
  const all = ['near', 'progress', 'acts', 'open', 'guide', 'steps', 'input', 'audio', 'later'];
  assert.deepEqual(readReady({ seed: 'scene', type: 'ready', versions: [1], supports: all }).supports, all);
  assert.equal(readReady({ seed: 'scene', type: 'ready', versions: [1], supports: Array(99).fill('x') }).supports.length, 32);
});
