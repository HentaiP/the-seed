import { ACT_MS } from '../src/talk.js';

// The globals of a browser page that the shell's code uses, put in place for one test and taken away after it.
const NAMES = ['document', 'window', 'fetch', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'requestAnimationFrame', 'cancelAnimationFrame', 'location'];
const kept = Object.fromEntries(NAMES.map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));

let n = 0;                                                     // (of all pages: one that is gone may still clear a wait of its own)

export function setGlobal(k, value) { Object.defineProperty(globalThis, k, { value, configurable: true, writable: true }); }

/** With `p.real` time is as it is (a server is asked). Else: `p.slow` holds the waits of half a second and more (`p.held`); those of 9 s and more never end by themselves. */
export function useGlobals(p, more) {
  p.held ??= [];
  p.beats = [];
  p.beat = () => p.beats.splice(0).forEach((go) => go());
  const cancelled = new Set();
  for (const [k, v] of Object.entries({ ...more,
    requestAnimationFrame: (fn) => { p.frame = fn; return 1; }, cancelAnimationFrame: () => { p.frame = null; },
    clearTimeout: (id) => cancelled.add(id), setInterval: (fn, ms) => { p[ms > 60000 ? 'minutes' : 'tick'] = fn; return 1; }, clearInterval: () => { p.tick = null; },
    setTimeout: (fn, ms = 0) => {
      n += 1; const id = `t${n}`; const go = () => { if (!cancelled.has(id)) fn(); };
      if (ms === ACT_MS) p.beats.push(go);                      // one of the things a character does while they think: `p.beat()`
      else if (ms >= 9000 || (p.slow && ms >= 500)) p.held.push([ms, go]); else setImmediate(go);
      return id;
    } })) if (!p.real || !/^(set|clear)(Timeout|Interval)$/.test(k)) setGlobal(k, v);
  p.wake = async () => { p.slow = false; for (const [ms, go] of p.held.splice(0)) if (ms < 9000) go(); for (let i = 0; i < 80; i += 1) await new Promise((r) => setImmediate(r)); };
}

export function restoreGlobals() {
  for (const k of NAMES) if (kept[k]) Object.defineProperty(globalThis, k, kept[k]); else delete globalThis[k];
}
