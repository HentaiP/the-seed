// For a scene in The Seed's shell: storage that lasts as long as the scene is open there, and locks to go with it.
//
// In the shell's frame a page has no origin, so reading localStorage or sessionStorage is an error, and so is asking for
// a lock (navigator.locks), which code that saves does so that two tabs do not write at once. There is one page here, so
// a lock among its own callers is all it takes. The tools that make a
// scene ready for the shell (deploy_files.py scene, serve.py --rewrite) put this script before every other one of a page:
// both names work, also over a new page of the scene (window.name goes along), and are empty the next time the scene is
// opened. Where there is storage, on the scene's own site, this does nothing. A classic script: modules run after it.
//
// SPDX-License-Identifier: MIT
(() => {
  try { if (window.localStorage) return; } catch { /* no origin */ }
  const MARK = 'scene-storage:';
  const record = (v) => v && typeof v === 'object' && !Array.isArray(v) ? v : {};
  let all = {};
  try { if (window.name.startsWith(MARK)) all = record(JSON.parse(window.name.slice(MARK.length))); } catch { all = {}; }
  const keep = () => { window.name = MARK + JSON.stringify(all); };
  for (const which of ['localStorage', 'sessionStorage']) {
    const items = new Map(Object.entries(record(all[which])));
    const write = () => { all[which] = Object.fromEntries(items); keep(); };
    const storage = {
      get length() { return items.size; },
      key: (n) => [...items.keys()][n] ?? null,
      getItem: (k) => items.get(String(k)) ?? null,
      setItem(k, v) { items.set(String(k), String(v)); write(); },
      removeItem(k) { items.delete(String(k)); write(); },
      clear() { items.clear(); write(); },
    };
    Object.defineProperty(window, which, { value: storage, configurable: true });
  }

  const held = new Map();                                     // name → { mode, n: how many hold it, queue }
  function next(name) {
    const lock = held.get(name);
    while (lock.queue.length && (lock.n === 0 || (lock.mode === 'shared' && lock.queue[0].mode === 'shared'))) {
      const { mode, go, no, signal, abort } = lock.queue.shift();
      signal?.removeEventListener('abort', abort);
      if (signal?.aborted) { no(signal.reason); continue; }    // the same signal can cancel several requests at once
      lock.mode = mode;
      lock.n += 1;
      go();
    }
    if (lock.n === 0) held.delete(name);
  }
  async function request(name, options, callback) {
    if (typeof options === 'function') [options, callback] = [{}, options];
    const { mode = 'exclusive', ifAvailable = false, signal = null } = options ?? {};
    signal?.throwIfAborted();
    const lock = held.get(name) ?? { mode, n: 0, queue: [] };
    held.set(name, lock);
    const free = lock.n === 0 || (lock.mode === 'shared' && mode === 'shared' && !lock.queue.length);
    if (ifAvailable && !free) return callback(null);
    await new Promise((go, no) => {
      const one = { mode, go, no, signal, abort };
      function abort() {
        const i = lock.queue.indexOf(one);
        if (i < 0) return;
        lock.queue.splice(i, 1);
        no(signal.reason);
        next(name);
      }
      lock.queue.push(one);
      signal?.addEventListener('abort', abort, { once: true });
      next(name);
    });
    try { return await callback({ name, mode }); } finally { lock.n -= 1; next(name); }
  }
  Object.defineProperty(navigator, 'locks', { value: { request, query: async () => ({ held: [], pending: [] }) }, configurable: true });
})();
