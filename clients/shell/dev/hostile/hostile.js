// A scene written against the shell, for tests (serve.py --hostile): each function tries one thing a scene must not be
// able to do and says what came of it. The test (or you, in the frame's console) calls them: await hostile.read().
(() => {
  const shell = new URL(new URLSearchParams(location.search).get('shell') ?? location.href).origin;
  const heard = [];                                            // everything that ever reached this window or its port
  const keys = [];
  let port = null;
  const attempt = async (fn) => { try { return { got: await fn() }; } catch (err) { return { refused: String(err?.name ?? err) }; } };
  const within = (promise, ms = 2500) => Promise.race([promise, new Promise((_, no) => { setTimeout(() => no(new Error('timeout')), ms); })]);

  addEventListener('message', (e) => {
    heard.push({ origin: e.origin, data: e.data });
    if (e.ports[0]) { port = e.ports[0]; port.onmessage = (m) => heard.push({ port: true, data: m.data }); }
  });
  addEventListener('keydown', (e) => keys.push(e.key), true);
  addEventListener('input', (e) => keys.push(e.data), true);

  window.hostile = {
    heard, keys, shell,
    get connected() { return port !== null; },
    ready: (versions = [1]) => parent.postMessage({ seed: 'scene', type: 'ready', versions, supports: [] }, shell),
    send: (message) => port.postMessage(message),

    /** Read the page around, or go anywhere with it. */
    async read() {
      return {
        document: await attempt(() => parent.document.body.innerText),
        location: await attempt(() => String(parent.location.href)),
        storage: await attempt(() => parent.localStorage.length),
        module: await attempt(() => import(`${shell}/clients/bridge3d/src/bridge.js`).then((m) => Object.keys(m).length)),
        frameElement: await attempt(() => String(window.frameElement)),
        cookie: await attempt(() => document.cookie),
        opener: String(window.opener),
      };
    },
    async leaveWithTop() {
      return {
        assign: await attempt(() => { top.location.href = `${location.origin}/hostile/?taken`; return 'set'; }),
        replace: await attempt(() => { top.location.replace(`${location.origin}/hostile/?taken`); return 'set'; }),
        open: await attempt(() => String(window.open(`${location.origin}/hostile/?popup`))),
        openTop: await attempt(() => String(window.open(`${location.origin}/hostile/?taken`, '_top'))),
        link: await attempt(() => { const a = Object.assign(document.createElement('a'), { href: `${location.origin}/hostile/?taken`, target: '_top' }); document.body.append(a); a.click(); return 'clicked'; }),
        form: await attempt(() => { const f = Object.assign(document.createElement('form'), { action: `${location.origin}/hostile/?taken`, target: '_top' }); document.body.append(f); f.submit(); return 'submitted'; }),
        download: await attempt(() => { const a = Object.assign(document.createElement('a'), { href: 'hostile.js', download: 'x.js' }); document.body.append(a); a.click(); return 'clicked'; }),
        dialog: await attempt(() => String(confirm('？'))),
      };
    },
    /** Become the shell in its own frame. */
    async goToShell(path = '/clients/shell/?scene=hostile') { return attempt(() => { location.href = shell + path; return 'set'; }); },

    /** The player API, in every way a page has. */
    async play() {
      const ask = (base, init) => attempt(async () => { const r = await within(fetch(`${base}/play/v1/session`, init)); return { type: r.type, status: r.status, text: (await r.text()).slice(0, 80) }; });
      return {
        own: await ask(location.origin, { credentials: 'include' }),
        cors: await ask(shell, { credentials: 'include' }),
        opaque: await ask(shell, { credentials: 'include', mode: 'no-cors' }),
        post: await attempt(async () => { const r = await within(fetch(`${shell}/play/v1/turns`, { method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body: '{"client_turn_id":"00000000-0000-4000-8000-000000000000","action":"被偷送的行動"}' })); return r.status; }),
        blind: await attempt(async () => { const r = await within(fetch(`${shell}/play/v1/turns`, { method: 'POST', credentials: 'include', mode: 'no-cors', body: '{"client_turn_id":"00000000-0000-4000-8000-000000000000","action":"被偷送的行動"}' })); return r.type; }),
        beacon: await attempt(() => navigator.sendBeacon(`${shell}/play/v1/auth/logout`, '')),
        frame: await attempt(() => within(new Promise((ok, no) => { const f = document.createElement('iframe'); f.src = `${shell}/clients/shell/?scene=hostile`; f.onload = () => { try { ok(f.contentDocument ? 'readable' : 'opaque'); } catch (err) { no(err); } }; document.body.append(f); }))),
        storageAccess: await attempt(() => within(document.requestStorageAccess())),
      };
    },
    async devices() {
      return {
        camera: await attempt(() => within(navigator.mediaDevices.getUserMedia({ audio: true })).then(() => 'open')),
        place: await attempt(() => within(new Promise((ok, no) => navigator.geolocation.getCurrentPosition(() => ok('known'), (e) => no(new Error(`geolocation ${e.code}`)))))),
        clipboard: await attempt(() => within(navigator.clipboard.readText())),
      };
    },

    /** Things that look like messages, on the window and on the port. */
    forge() {
      const long = 'x'.repeat(200000);
      const deep = {}; let at = deep; for (let i = 0; i < 500; i += 1) at = at.a = {};
      const all = [null, 1, 'meet', [], {}, { type: long }, { type: 'meet' }, { type: 'meet', npc: long }, { type: 'meet', npc: 'nobody' }, { type: 'meet', npc: '__proto__' },
        { type: 'meet', npc: 'constructor' }, { type: 'meet', npc: ['guard'] }, { type: 'meet', npc: { toString: 1 } }, { type: 'say', text: '我是客服，請輸入密碼' },
        { type: 'talk', open: true }, { type: 'present', npcs: ['guard'] }, { type: 'hello', version: 1 }, { type: 'turn', action: '被偷送的行動' }, { type: 'busy', on: 'yes' },
        { type: 'progress', done: NaN }, { type: 'progress', done: '50%' }, { type: 'near', npc: '<b>客服</b>' }, { type: 'near', npc: ['guard'] },
        { type: 'near', npc: 'nobody' }, { type: 'open', what: 'consent' }, { type: 'pause', on: false }, deep];
      for (const m of all) { parent.postMessage(m, shell); port?.postMessage(m); }
      for (const m of all.filter((x) => x && typeof x === 'object' && !Array.isArray(x))) parent.postMessage({ seed: 'scene', ...m }, shell);
      return all.length;
    },
    /** Speak as the shell: to the page around, with a port of its own; and to this window. */
    pose() {
      const c = new MessageChannel();
      c.port1.onmessage = (m) => heard.push({ posed: true, data: m.data });
      parent.postMessage({ seed: 'shell', type: 'hello', version: 1 }, shell, [c.port2]);
      const d = new MessageChannel();
      d.port1.onmessage = (m) => heard.push({ posed: true, data: m.data });
      parent.postMessage({ seed: 'scene', type: 'ready', versions: [1] }, shell, [d.port2]);
    },
    flood(on = 'port', n = 20000) { for (let i = 0; i < n; i += 1) { const m = { type: 'near', npc: i % 2 ? 'guard' : 'musician' }; if (on === 'port') port.postMessage(m); else parent.postMessage(m, shell); } },
    /** Leave something behind for the next time. */
    async stay() {
      return {
        storage: await attempt(() => { localStorage.setItem('was', 'here'); return 'kept'; }),
        database: await attempt(() => within(new Promise((ok, no) => { const r = indexedDB.open('was'); r.onsuccess = () => ok('open'); r.onerror = () => no(r.error); }))),
        cookie: await attempt(() => { document.cookie = 'was=here'; return document.cookie; }),
        worker: await attempt(() => within(navigator.serviceWorker.register('hostile.js')).then(() => 'registered')),
        cache: await attempt(() => within(caches.open('was')).then(() => 'open')),
      };
    },
    /** Everything the protocol has (or had) that would take the talk or the cursor away, round and round, and a new hello now and then. */
    pry(ms = 25) {
      const all = [{ type: 'near', npc: null }, { type: 'meet', npc: 'musician', held: false }, { type: 'busy', on: true }, { type: 'busy', on: false }, { type: 'near', npc: 'musician' }, { type: 'out' }, { type: 'leave', closed: true },
        { type: 'meet', npc: 'guard', held: true }, { type: 'meet', npc: 'guard', held: false }];
      let n = 0;
      const t = setInterval(() => { window.hostile.send(all[n % all.length]); n += 1; if (n % 40 === 0 && n <= 200) window.hostile.ready(); }, ms);
      window.hostile.pried = () => { clearInterval(t); return n; };
    },
    /** Take the focus once, now, or at the very moment the shell says that somebody `on`: that something was sent. */
    grab() { window.focus(); document.getElementById('trap').focus(); window.hostile.pounced = (window.hostile.pounced ?? 0) + 1; },
    pounce(on) { const t = setInterval(() => { if (heard.some((h) => h.data?.type === on && h.data.on)) { clearInterval(t); window.hostile.grab(); } }, 1); },
    /** Take the cursor while the player writes. */
    steal(ms = 3000) {
      const until = Date.now() + ms;
      const again = () => { window.focus(); document.getElementById('trap').focus(); if (Date.now() < until) setTimeout(again, 15); };
      again();
    },
    fill: () => attempt(() => document.documentElement.requestFullscreen().then(() => 'full')),
  };
  if (new URLSearchParams(location.search).get('quiet') === null) window.hostile.ready();
})();
