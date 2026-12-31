import test from 'node:test';
import assert from 'node:assert/strict';
import { initOpticalVfx } from '../optical-vfx.js';
import { launchSeedDiveLogin } from '../dive-login.js';

function browser({ touch = false, reduced = false } = {}) {
  const nodes = new Set();
  const frames = new Map();
  const colors = [];
  let id = 0;
  const noop = () => {};
  const ctx = { setTransform: noop, clearRect: noop, save: noop, translate: noop, rotate: noop,
    scale: noop, beginPath: noop, moveTo: noop, lineTo: noop, closePath: noop,
    fill() { colors.push(this.fillStyle); }, stroke: noop, restore: noop };
  globalThis.document = Object.assign(new EventTarget(), {
    body: { appendChild(node) { nodes.add(node); } },
    createElement: () => ({ style: {}, setAttribute: noop, classList: { add: noop, toggle: noop, remove: noop },
      remove() { nodes.delete(this); }, getContext: () => ctx }),
    nodeType: 1, closest: () => ({ dataset: { vfxTheme: 'constructor' } })
  });
  globalThis.window = Object.assign(new EventTarget(), {
    innerWidth: 300, innerHeight: 200,
    matchMedia: query => ({ matches: query.includes('coarse') ? touch : reduced })
  });
  globalThis.requestAnimationFrame = fn => { frames.set(id, fn); return id++; };
  globalThis.cancelAnimationFrame = handle => frames.delete(handle);
  function tick() {
    for (const [key, fn] of [...frames]) { frames.delete(key); fn(); }
  }
  function move(x) {
    window.dispatchEvent(Object.assign(new Event('pointermove'), { clientX: x, clientY: 15 }));
  }
  return { nodes, frames, colors, move, tick };
}

test('cursor stops when settled or hidden and wakes on movement', () => {
  const { frames, nodes, tick, move } = browser();
  const vfx = initOpticalVfx();
  assert.equal(frames.size, 0);
  move(1);
  move(70);
  assert.equal(frames.size, 1);
  for (let i = 0; i < 60; i++) tick();
  assert.equal(frames.size, 0);
  assert.equal([...nodes][1].style.transform, 'translate3d(70.0px, 15.0px, 0)');
  move(80);
  assert.equal(frames.size, 1);
  document.dispatchEvent(new Event('mouseleave'));
  assert.equal(frames.size, 0);
  move(90);
  assert.equal(frames.size, 1);
  vfx.dispose();
});

test('dispose removes both effects, pending frames and listeners across remounts', () => {
  const { frames, nodes, move } = browser();
  for (let i = 0; i < 4; i++) {
    const vfx = initOpticalVfx();
    move(7);
    document.dispatchEvent(new Event('pointerdown'));
    assert.equal(frames.size, 2);
    vfx.dispose();
    vfx.dispose();
    vfx.spawnPolygonShatter(10, 20);
    move(20);
    document.dispatchEvent(new Event('pointerdown'));
    assert.equal(nodes.size, 0);
    assert.equal(frames.size, 0);
  }
});

test('touch keeps bursts, with a default palette for inherited keys, but no cursor', () => {
  const { nodes, colors, tick, move, frames } = browser({ touch: true });
  const vfx = initOpticalVfx();
  move(20);
  assert.equal(nodes.size, 1);
  assert.equal(frames.size, 0);
  document.dispatchEvent(new Event('pointerdown'));
  document.dispatchEvent(new Event('pointerdown'));
  assert.equal(frames.size, 1);
  tick();
  assert.equal(colors[0], '#C9A96E');
  for (let i = 0; i < 60; i++) tick();
  assert.equal(frames.size, 0);
  vfx.dispose();
});

test('reduced motion schedules neither effect', () => {
  const { frames, move } = browser({ reduced: true });
  const vfx = initOpticalVfx();
  move(2);
  vfx.spawnPolygonShatter(1, 2);
  assert.equal(frames.size, 0);
  vfx.dispose();
});

test('dive login waits for Enter after IME composition before saving the avatar ID', async (t) => {
  browser();
  const input = new EventTarget();
  const skip = new EventTarget();
  const create = document.createElement;
  const overlay = create('div');
  overlay.querySelector = selector => {
    if (selector === '#seed-dl-id-input') return input;
    if (selector === '.seed-dl-skip') return skip;
    return Object.assign(new EventTarget(), create('div'));
  };
  document.getElementById = () => true;
  document.createElement = () => overlay;
  const saved = [];
  const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: () => null, setItem: (key, value) => saved.push([key, value])
  } });
  t.after(() => {
    if (original) Object.defineProperty(globalThis, 'localStorage', original);
    else delete globalThis.localStorage;
  });
  t.mock.method(globalThis, 'setTimeout', () => 0);
  const result = launchSeedDiveLogin({ allowCustomId: true, muted: true });
  input.value = '旅';
  input.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Enter', isComposing: true }));
  assert.deepEqual(saved, []);
  input.value = '旅人';
  input.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Enter', isComposing: false }));
  assert.deepEqual(saved, [['seed_avatar_id', '旅人']]);
  skip.dispatchEvent(new Event('click'));
  assert.equal((await result).avatarId, '旅人');
});
