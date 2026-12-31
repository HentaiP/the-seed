// The picture of the scene goes out while one plays: that is said, with one button; nothing is loaded until it is pressed, and
// what is back by itself goes on.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readMessage } from '../src/protocol.js';
import { input, meet, open, pass, read } from './page.js';

const canvas = (width = 900, height = 600) => ({ getBoundingClientRect: () => ({ width, height }) });
const lose = async (p, c = canvas()) => { p.on('webglcontextlost', { target: c }); await pass(); return c; };
const walking = async (more = {}) => { const p = await open({ supports: { progress: true }, ...more }); p.link.progress(1); await pass(); await p.door(); return p; };
const door = (p) => [p.$('door').hidden ? null : p.$('door').dataset.code, p.$('door').querySelectorAll('.trouble').map((x) => x.textContent).join()];
/** How often the frame was sent to the scene's address, from now on. */
const loads = (p) => { let n = 0; const set = p.iframe.setAttribute.bind(p.iframe); p.iframe.setAttribute = (k, v) => { if (k === 'src') n += 1; set(k, v); }; return () => n; };
/** The scene's page is there again, and built. */
const built = async (p) => { p.load(); await pass(120); p.link.progress(0.5); await pass(); p.link.progress(1); await pass(160); };

test('it goes out: that is said, the scene stands still, and nothing is loaded by itself, however often it happens', async () => {
  const p = await walking({ dark: () => true }), n = loads(p);
  for (let i = 0; i < 12; i += 1) { await lose(p); p.link.failed(); await pass(200); }
  assert.equal(n(), 0); assert.deepEqual(door(p), ['dark', '畫面中斷。重新載入後回到原地。']);
  assert.deepEqual([...p.$('door').querySelectorAll('button'), ...p.$('door').querySelectorAll('a')].map((b) => b.textContent), ['重新載入', '文字版']);
  assert.deepEqual([p.sceneSaid('pause').at(-1), p.document.body.dataset.state], [[true], 'door']);
});

test('pressed: it is loaded once, and they are in again as soon as it is there, with the talk and what they were writing', async () => {
  const p = await walking({ dark: () => true }), n = loads(p); await meet(p); input(p).write('還沒送出'); await lose(p);
  await p.press('door', '重新載入'); assert.equal(n(), 1); assert.match(p.$('door').textContent, /載入中/); assert.equal(p.document.body.dataset.state, 'door');
  assert.match(read('../shell.css'), /\[data-state="door"\] \.talk \{ visibility: hidden; \}/);           // (the talk is open still, and not over the words of the door)
  await built(p); assert.deepEqual([n(), p.document.body.dataset.state, input(p).value], [1, 'talk', '還沒送出']); assert.deepEqual(p.sceneSaid('pause').at(-1), [false]);
});

test('it is back by itself: they go on where they were, and nothing is loaded', async () => {
  const p = await walking(), n = loads(p), c = await lose(p); assert.equal(door(p)[0], 'dark');
  p.on('webglcontextrestored', { target: c }); await pass();
  assert.deepEqual([n(), door(p)[0], p.document.body.dataset.state], [0, null, 'walk']); assert.deepEqual(p.sceneSaid('pause').at(-1), [false]);
});

test('still nothing can be drawn: it says that it cannot be built, and the next try is the player’s too', async () => {
  const p = await walking({ dark: () => true }), n = loads(p); await lose(p); await p.press('door', '重新載入');
  for (let i = 1; i < 6; i += 1) { p.load(); await pass(120); p.link.failed(); await pass(200); assert.deepEqual([n(), door(p)], [i, ['failed', '場景載入失敗，請稍後重試。']]); await p.press('door', '重試'); }
  await built(p); assert.equal(p.document.body.dataset.state, 'walk');
});

test('where they begin then is said as the scene has it: not that they will be where they are when it did not keep it', async () => {
  for (const [dark, carries, said] of [[null, false, '重新載入後回到起點。'], [() => undefined, true, '重新載入後回到起點，本層進度可能重置。'], [() => 'yes', false, '重新載入後回到起點。'], [() => true, true, '重新載入後回到原地。'], [() => 'fight', true, '重新載入後，戰鬥要重打。']]) {
    const p = await walking({ dark }); p.link.carries(carries); await pass(); await lose(p); assert.equal(door(p)[1], `畫面中斷。${said}`);
  }
  const p = await open({ supports: { progress: true } }); await lose(p); assert.equal(door(p)[1], '畫面中斷。');           // (nobody has gone in yet)
});

test('the kit asks the scene once each way; a small canvas is not the picture; a scene that fails at it is told all the same; and a shell that comes later hears it', async () => {
  const asked = [], p = await walking({ dark: (on) => { asked.push(on); return on; } });
  await lose(p, canvas(90, 60)); assert.deepEqual([asked, door(p)[0]], [[], null]);
  const c = await lose(p); p.on('webglcontextrestored', { target: c }); await pass(); assert.deepEqual(asked, [true, false]);
  p.dark = () => { throw new Error('no room'); }; assert.throws(() => p.on('webglcontextlost', { target: c }), /no room/); await pass(); assert.deepEqual(door(p), ['dark', '畫面中斷。重新載入後回到起點。']);
  const late = await open({ kit: false, supports: { progress: true }, dark: () => true }); late.load(); late.on('webglcontextlost', { target: canvas() }); await pass(120); assert.equal(door(late)[0], 'dark');
});

test('what a scene says of it: on or off, and whether it kept the place; nothing else', () => {
  assert.deepEqual(readMessage({ type: 'dark', on: true, text: '別的' }, new Set()), { type: 'dark', on: true, kept: false });
  assert.deepEqual(readMessage({ type: 'dark', on: true, kept: '別的' }, new Set()), { type: 'dark', on: true, kept: false });
  assert.deepEqual(readMessage({ type: 'dark', on: true, kept: 'fight' }, new Set()), { type: 'dark', on: true, kept: 'fight' });
  assert.deepEqual(readMessage({ type: 'dark', on: true, kept: true }, new Set()), { type: 'dark', on: true, kept: true });
  assert.deepEqual(readMessage({ type: 'failed', why: '別的' }, new Set()), { type: 'failed' });
  for (const on of ['yes', 1, null, undefined]) assert.equal(readMessage({ type: 'dark', on }, new Set()), null);
});
