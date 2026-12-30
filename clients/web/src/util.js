// Small helpers with no DOM dependency.

/** A random UUID v4 (client_turn_id, client_message_id). randomUUID needs a secure context; fall back if absent. */
export function uuid4(cryptoObj = globalThis.crypto) {
  if (typeof cryptoObj?.randomUUID === 'function') return cryptoObj.randomUUID();
  const b = cryptoObj.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const hex = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/**
 * `fn`, one run at a time. A call while it runs makes one more run after it, so what the call asks about is never
 * answered from before the call. The promise resolves when the last run is over; `running` is that promise, or null.
 */
export function oneMore(fn) {
  let running = null;
  let again = false;
  return {
    get running() { return running; },
    call() {
      again = true;
      running ??= (async () => {
        await null;
        try { while (again) { again = false; await fn(); } } finally { running = null; }
      })();
      return running;
    },
  };
}

/**
 * Calls that come together (a browser says `focus` and `visibilitychange` for one return to the page) as one, `ms` after
 * the first. A later call is a new one.
 */
export function together(fn, ms = 50) {
  let timer = null;
  return () => { timer ??= setTimeout(() => { timer = null; fn(); }, ms); };
}

/** Resolve after `ms`; reject with the signal's reason if it aborts first. */
export function sleep(ms, signal = null) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(signal.reason ?? new DOMException('Aborted', 'AbortError')); return; }
    const timer = setTimeout(() => { signal?.removeEventListener('abort', onAbort); resolve(); }, ms);
    function onAbort() { clearTimeout(timer); reject(signal.reason ?? new DOMException('Aborted', 'AbortError')); }
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}
