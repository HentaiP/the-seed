// The player API in memory, at the level of fetch(), for the tests of the clients. It follows seed-server's rules:
// the browser's one cookie decides whose request it is, a write needs that session's CSRF value, a client_turn_id is
// compared within one player (202 for a new turn, 200 for one sent again), another player's turn is a 404, and a
// turn's stream replays what follows Last-Event-ID. What a test controls: answers that are lost or held, streams event
// by event, and what the server decides about a turn. Every request is recorded with the player and token it carried.
//
// `ids: true` is a newer server (RFC-0004 §2.15 to §2.17):
//   - `/session` and `/me` give a `view`: of one sign-in and of the character it has now. Signing in again, another player,
//     a character made or made anew change it; the 201 of a character made says the one after it. A request that names
//     another one (X-Seed-View) is refused with 409 view_changed before anything else is done with it;
//   - a turn says its client_turn_id, and a committed one its passages (`passages: null` when commit() says so);
//   - `/npcs` lists who spoke to the player in the zone they are in (and `api.known`: whom everyone knows of);
//   - `/world` says `here`: the zone the player is in, with its own hour and weather (`api.hours`).
//   - `/session` says what it `accepts` beyond an older one: the zone a turn is for (another one: 409 zone_changed) and the
//     version of the notice an answer is to (409 consent_changed), and where a move begins (409 zone_changed). `api.accepts = null` is a server before that;
//   - an answer to a request that named a view says that it was compared (X-Seed-View-Checked).
// Without it all of that is absent, and `/npcs` is no path.

const JSON_HEADERS = { 'Content-Type': 'application/json; charset=utf-8' };
const abortError = (signal) => signal.reason ?? new DOMException('Aborted', 'AbortError');

/** Let everything that can happen now happen. */
export const settle = async (n = 40) => { for (let i = 0; i < n; i += 1) await new Promise((r) => setImmediate(r)); };

const LINE = /^(.+?)：「(.*)」$/su;

/** What the engine records of a text put together this way: it knows, it does not read it off the text (this does). */
export function passagesOf(text) {
  const body = text.split('\n\n你可以：')[0];
  const out = [];
  for (const paragraph of body.split('\n\n')) {
    const line = paragraph.match(LINE);
    if (line) out.push({ kind: 'line', name: line[1], text: line[2] });
    else if (out.at(-1)?.kind === 'narration') out.at(-1).text += `\n\n${paragraph}`;
    else out.push({ kind: 'narration', text: paragraph });
  }
  return out;
}

/** seed-server while a model call of the player's turn before has not returned (§2.9 `details.reason`). */
export const LAST_TURN = [503, 'server_busy', { message: '你上一個回合的模型呼叫還沒結束，請稍後再送。', details: { reason: 'last_turn' } }];

export function playApi({ zones = { 'z-1': '廣場', 'z-2': '小徑' }, ids = false } = {}) {
  const [firstZone] = Object.keys(zones);
  const players = new Map();
  const sessions = new Map();
  const turns = new Map();
  const rules = [];                                 // { match, times, before, after, hold }
  let cookie = null;
  let made = 0;

  const api = {
    requests: [],                                   // { line, player, csrf, view, body, signal, lastEventId, status }
    streams: [],                                    // the streams opened: { turnId, signal, send, drop, end, opened }
    down: false,
    announcements: [],
    accepts: ids ? ['turn_zone', 'consent_version', 'travel_from'] : null,
    direct: new Set(),                              // zones open to everyone, ahead of their own way
    shut: new Set(),                                // zones nobody may travel to
    near: new Set(), unseen: new Set(),             // one step away, as the world says; and where nobody was yet
    known: {},                                      // zone → names of the NPCs an author marked as known to everyone
    hours: {},                                      // zone → { period, weather }
    unplaced: 0,                                    // so many `/world` to come leave `here` out: the server cannot say for a moment where the player is
    unchecked: false,                               // something on the way takes X-Seed-View away, and what the server says of it
    quietCreation: false,                           // the 201 of a character made does not say the view (an early newer server)

    /** Sign in (as another tab would): the browser's cookie is this player's new session from now on. */
    signIn(id, { character = true } = {}) {
      if (!players.has(id)) {
        players.set(id, { id, character, made: character ? 1 : 0, met: {}, zone: firstZone, version: 3, seq: 0, opening: null, consent: null,
          support: [], byClient: new Map() });
      }
      made += 1;
      cookie = `s${made}`;
      sessions.set(cookie, { player: id, csrf: `csrf-${made}-${id}` });
      return players.get(id);
    },
    signOut() { sessions.delete(cookie); cookie = null; },
    /** The character was reset by an operator; with `again`, and made anew: nothing of the one before is left. */
    reset(id, { again = true } = {}) {
      const p = players.get(id);
      for (const t of api.turnsOf(id)) turns.delete(t.id);
      p.byClient.clear();
      Object.assign(p, { character: again, made: again ? p.made + 1 : 0, met: {}, zone: firstZone, version: 0, seq: 0, opening: null });
    },
    /** The records of the turns were removed; the character is as it was. */
    wipe(id) { for (const t of api.turnsOf(id)) turns.delete(t.id); },
    /** The view a request has to name now. */
    view: () => viewOf(cookie, players.get(sessions.get(cookie)?.player)),
    player: (id) => players.get(id),
    turn: (id) => turns.get(id),
    turnsOf: (id) => [...turns.values()].filter((t) => t.player === id),

    /**
     * What happens to the next requests whose `METHOD /path` starts with `match` (or fits it, a RegExp): `before` fails them before the
     * server reads them, `first()` is what happens by the time they are read, `after` once it has acted (the answer is lost), `hold` keeps the answer until release(). stop() ends the rule.
     * 'network' is a lost connection; [status, code, extra] an error the server gives.
     */
    rule(match, { times = 1, first = null, before = null, after = null, hold = false } = {}) {
      const r = { match, times, first, before, after, hold, held: [], stop() { r.times = 0; r.release(); }, release() { r.hold = false; r.held.splice(0).forEach((go) => go()); } };
      rules.push(r);
      return r;
    },

    releaseAll() { for (const r of rules) r.release(); },

    commit(id, narration = '好。', more = {}) {
      const t = turns.get(id);
      const p = players.get(t.player);
      p.version += 1;
      if (p.opening === t.zone) p.opening = null;
      if (more.fight !== undefined) p.fight = more.fight;
      Object.assign(t, { status: 'committed', narration, suggestions: ['再問一次'], error: undefined,
        state: { state_version: p.version, location: { zone: t.zone, label: zones[t.zone] }, quests: [], flags: [], ...(more.fight === undefined ? {} : { fight: more.fight }) },
        passages: passagesOf(narration), ...more });
      const met = p.met[t.zone] ??= new Set();
      for (const x of t.passages ?? []) if (x.kind === 'line') met.add(x.name);
      return t;
    },
    void(id, code = 'internal') { return Object.assign(turns.get(id), { status: 'voided', error: { code, message: '' } }); },
    run(id) { turns.get(id).status = 'running'; },
    /** A turn this page did not send. */
    otherTab(player, action, status = 'running') { return newTurn(players.get(player), `other-${turns.size}`, action, status); },

    count: (start) => api.requests.filter((r) => r.line.startsWith(start)).length,
    posts: () => api.requests.filter((r) => r.line === 'POST /turns'),
    passing: null,                                  // called for every POST /turns: time goes by
    atOnce: false,                                  // a new turn does not wait in the queue
    fetch: (url, init) => { if (init?.method === 'POST' && String(url).endsWith('/turns')) api.passing?.(); return answer(new URL(url, 'http://test').pathname.replace('/play/v1', ''), new URL(url, 'http://test').searchParams, init); },
  };

  function newTurn(p, cid, action, status) {
    p.seq += 1;
    const t = { id: `t_${turns.size + 1}`, seq: p.seq, status, action, player: p.id, zone: p.zone, cid };
    turns.set(t.id, t);
    p.byClient.set(cid, t);
    return t;
  }
  const generation = (p) => api.generations ? { character_generation: p.made.toString(16).padStart(32, '0') } : {};
  const viewOf = (sid, p) => (p ? `v_${sid}_${p.made || 'none'}` : null);
  const activeOf = (p) => api.turnsOf(p.id).find((t) => t.status === 'queued' || t.status === 'running') ?? null;
  function shown(t) {
    const { id, seq, status, action, narration, passages, state, suggestions, error, corrected, unconfirmed, trade, no_trade, made_up } = t;
    const out = { id, seq, status, action, ...(ids ? { client_turn_id: t.cid } : {}) };
    if (status === 'queued') out.position = 0;
    if (status === 'committed') Object.assign(out, { narration, ...(ids ? { passages } : {}), state, suggestions }, corrected ? { corrected } : {}, unconfirmed ? { unconfirmed } : {}, trade ? { trade } : no_trade ? { no_trade } : {}, made_up ? { made_up } : {});
    if (status === 'voided') out.error = error;
    return out;
  }
  function meOf(p) {
    const other = Object.keys(zones).filter((z) => z !== p.zone && !api.shut.has(z));
    const me = { ...(ids ? { view: api.view() } : {}), player_id: p.id, character: { name: p.name ?? `旅人${p.id}`, appearance: '' }, location: { zone: p.zone, label: zones[p.zone] },
      quests: [], flags: p.flags ?? [], state_version: p.version, active_turn: activeOf(p)?.id ?? null,
      opening: p.opening ? { zone_name: zones[p.opening], intro: '', quests: ['找到水車'], suggestions: ['往前走'], ...p.nowThere } : null,
      travel: { current: p.zone, destinations: other.map((z) => ({ zone_id: z, name: zones[z], visited: !api.unseen.has(z), ...(api.direct.has(z) ? { direct: true } : {}), ...(api.near.has(z) ? { near: true } : {}) })) } };
    if (p.bag) me.bag = p.bag;                          // (a world that keeps count of what a player has)
    if (p.consent) me.consent = p.consent;
    if (p.fight) me.fight = p.fight;
    if (p.loop) me.loop = p.loop;                       // (`play.loop`)
    if (p.hunts) me.hunts = p.hunts;                    // (`play.hunts`, in a zone with foes; `huntsIn`: they are of that one alone)
    return me;
  }

  /** What the server does with one request: [status, body]. */
  function act(method, path, query, body, p, session) {
    const fail = (status, code, extra = {}) => [status, { error: { code, message: '', ...extra } }];
    if (!p) return fail(401, 'unauthenticated');
    if (p.banned) return fail(403, 'not_member');
    if (path === '/session') return [200, { session: { ...(api.accepts ? { accepts: api.accepts } : {}), ...(ids ? { view: api.view() } : {}),
      ...generation(p), ...(api.presence ? { presence: api.presence } : {}), player_id: p.id, csrf: session.csrf, display_name: p.id, has_character: Boolean(p.character) } }];
    if (method !== 'GET' && api.requests.at(-1).csrf !== session.csrf) return fail(403, 'csrf_failed');
    if (path === '/world') {
      const here = p.character ? { zone: p.zone, period: 'dawn', weather: 'clear', ...api.hours[p.zone] } : null;
      return [200, { world: { world_id: 'w', clock: { day: 0, period: 'dawn' }, weather: 'clear' }, ...(ids && !(here && api.unplaced > 0 && api.unplaced--) ? { here } : {}) }];
    }
    if (path === '/auth/logout') { api.signOut(); return [204, null]; }
    if (path === '/character' && method === 'POST') {
      if (p.character) return fail(409, 'character_exists');
      Object.assign(p, { character: true, made: p.made + 1, name: body.name });
      return [201, { character: { name: body.name, appearance: body.appearance ?? '', created_at: '2026-01-01T00:00:00Z' }, ...(ids && !api.quietCreation ? { view: api.view(), ...generation(p) } : {}) }];
    }
    if (path === '/support/messages' && method === 'GET') return [200, { items: p.support, next: null }];
    if (path === '/support/messages' && method === 'POST') {
      const message = { id: 'm_1', text: body.text, status: 'pending' };
      p.support.push(message);
      return [202, { message }];
    }
    if (path === '/announcements') return [200, { items: api.announcements, next: 'c_1' }];
    if (path === '/me/consent') {
      if (!p.character && body.collect) return fail(404, 'no_character');
      if (!p.consent) return fail(404, 'not_found');
      if ('version' in body && !api.accepts) return fail(400, 'bad_request');
      if ('version' in body && body.version !== p.consent.current_version) return fail(409, 'consent_changed');
      p.consent = { ...p.consent, state: body.collect ? 'granted' : 'declined', version: p.consent.current_version };
      return [200, p.character ? { me: meOf(p) } : { me: null, consent: p.consent }];
    }
    if (!p.character) return fail(method === 'GET' ? 404 : 409, 'no_character');
    if (path === '/me') return [200, { me: meOf(p) }];
    if (path === '/npcs' && ids) {
      const names = [...new Set([...p.met[p.zone] ?? [], ...api.known[p.zone] ?? []])].sort();
      return [200, { zone: p.zone, npcs: names.map((name) => ({ name })) }];
    }
    if (path === '/travel') {
      if ('from_zone' in body && !api.accepts?.includes('travel_from')) return fail(400, 'bad_request');
      if (activeOf(p)) return fail(409, 'turn_in_progress', { details: { turn_id: activeOf(p).id } });
      if ('from_zone' in body && body.from_zone !== p.zone) return fail(409, 'zone_changed');
      if (!zones[body.zone_id] || body.zone_id === p.zone || api.shut.has(body.zone_id)) return fail(422, 'invalid_destination');
      Object.assign(p, { zone: body.zone_id, version: p.version + 1, opening: body.zone_id });
      return [200, { me: meOf(p) }];
    }
    if (/^\/(drinks|fell|learned)/.test(path) && p.loop) {
      const { loop } = p;
      if (path === '/fell') { if (loop.rest?.night === body.night) loop.rest.left = 0; } else if (path === '/learned') { if (!loop.learned.includes(body.what)) { if (loop.learned.length >= 24) return fail(422, 'too_many'); loop.learned.push(body.what); } } else if (!p.drinks?.has(body.id)) {
        if (!loop.potion?.left) return fail(409, 'no_drink');
        (p.drinks ??= new Set()).add(body.id);
        loop.potion.left -= 1;
        p.version += 1;
      }
      return [200, { me: meOf(p) }];
    }
    if (path.startsWith('/hunts') && p.hunts) {
      const [, , id, won] = path.split('/');
      const foe = p.hunts.find((x) => x.foe === (won ? p.hunting?.[id]?.foe : body.foe));
      if (!won) {
        if (!foe || (p.huntsIn ?? p.zone) !== p.zone) return fail(422, 'no_such_foe');
        if (!foe.left) return fail(409, 'hunt_enough');
        p.hunting = { ...p.hunting, [`h_${made += 1}`]: { foe: foe.foe } };
        return [201, { hunt: { id: `h_${made}`, foe: foe.foe } }];
      }
      const one = p.hunting?.[id];
      if (!one) return fail(404, 'hunt_gone');
      if (one.got === undefined) { one.got = foe.left ? '5 Shell、野豬皮 1 張' : ''; if (foe.left) { foe.left -= 1; p.version += 1; } }
      return [200, { hunt: { id, foe: one.foe, got: one.got }, me: meOf(p) }];
    }
    if (path === '/turns' && method === 'GET') {
      const items = api.turnsOf(p.id).sort((a, b) => b.seq - a.seq).slice(0, Number(query.get('limit') ?? 20));
      return [200, { items: items.map(shown), next: null }];
    }
    if (path === '/turns') {
      if ('staging' in body && !api.accepts?.includes('turn_staging')) return fail(400, 'bad_request');       // (an older server: before it looks for the id)
      const known = p.byClient.get(body.client_turn_id);
      if (known) return known.action === body.action ? [200, { turn: shown(known) }] : fail(409, 'idempotency_conflict');
      if (activeOf(p)) return fail(409, 'turn_in_progress', { details: { turn_id: activeOf(p).id } });
      if ('zone' in body && !api.accepts) return fail(400, 'bad_request');
      if ('zone' in body && body.zone !== p.zone) return fail(409, 'zone_changed');
      const { action: _, ...accepted } = shown(newTurn(p, body.client_turn_id, body.action, 'queued'));
      if (api.atOnce) api.run(accepted.id);
      return [202, { turn: accepted }];                   // a new turn does not repeat the words it was sent with
    }
    const id = path.match(/^\/turns\/(\w+)$/)?.[1];
    if (!id) return fail(404, 'not_found');
    const t = turns.get(id);
    if (!t || t.player !== p.id) return fail(404, 'turn_not_found');
    if (method === 'GET') return [200, { turn: shown(t) }];
    if (t.status === 'committed') return fail(409, 'turn_already_committed');
    if (t.status === 'voided') return fail(409, 'turn_finished');
    if (t.status === 'queued') { api.void(id, 'cancelled').unstarted = true; return [200, { turn: shown(t) }]; }
    t.cancelRequested = true;
    return [202, { turn: shown(t) }];
  }

  async function answer(path, query, init) {
    const { method = 'GET', headers = {}, signal } = init;
    const session = sessions.get(cookie) ?? null;
    const p = session ? players.get(session.player) : null;
    const body = init.body ? JSON.parse(init.body) : null;
    const request = { line: `${method} ${path}`, player: p?.id ?? null, csrf: headers['X-Seed-CSRF'] ?? null, body, signal,
      lastEventId: headers['Last-Event-ID'] ?? null, status: null };
    if (signal?.aborted) throw abortError(signal);              // never leaves the browser
    request.view = api.unchecked ? null : headers['X-Seed-View'] ?? null;
    const checked = ids && request.view !== null && p && !p.banned ? { 'X-Seed-View-Checked': '1' } : {};
    request.named = 'X-Seed-View' in headers;
    api.requests.push(request);
    const rule = rules.find((r) => r.times > 0 && (typeof r.match === 'string' ? request.line.startsWith(r.match) : r.match.test(request.line)));
    if (rule) rule.times -= 1;
    const failure = (f) => {
      if (f === 'network') throw new TypeError('Failed to fetch');
      return reply(f[0], { error: { code: f[1], message: '', ...f[2] } });
    };
    const reply = (status, data) => { request.status = status; return data === null ? new Response(null, { status, headers: checked }) : new Response(JSON.stringify(data), { status, headers: { ...JSON_HEADERS, ...checked } }); };
    if (api.down) throw new TypeError('Failed to fetch');
    rule?.first?.();
    if (rule?.before) {
      if (rule.hold) await held(rule, signal);
      return failure(rule.before);
    }
    let out;
    if (ids && p && !p.banned && request.view !== null && request.view !== api.view()) out = reply(409, { error: { code: 'view_changed', message: '' } });
    else if (path === '/support/messages/m_1/events') out = openStream('m_1', signal, request.lastEventId, checked);
    else if (path.endsWith('/events')) {
      const t = turns.get(path.split('/')[2]);
      if (!p) out = reply(401, { error: { code: 'unauthenticated', message: '' } });
      else if (!t || t.player !== p.id) out = reply(404, { error: { code: 'turn_not_found', message: '' } });
      else { request.status = 200; out = openStream(t.id, signal, request.lastEventId, checked); }
    } else {
      out = reply(...act(method, path, query, body, p, session));
    }
    if (rule?.hold) await held(rule, signal);
    if (signal?.aborted) throw abortError(signal);
    if (rule?.after) return failure(rule.after);
    return out;
  }

  /** Until it is let go; or given up, as a browser does. */
  const held = (rule, signal) => new Promise((go, no) => { rule.held.push(go); signal?.addEventListener('abort', () => no(abortError(signal)), { once: true }); });
  /** A stream the test feeds: what was sent is read by the client before the connection drops or ends. */
  function openStream(turnId, signal, lastEventId, checked) {
    const queue = [];
    let wake = null;
    const push = (item) => { queue.push(item); wake?.(); wake = null; };
    const stream = { turnId, signal, lastEventId: lastEventId === null ? null : Number(lastEventId), cancelled: false,
      send: (id, event, data = {}) => push(`id: ${id}\nevent: ${event}\ndata: ${JSON.stringify(data)}\n\n`),
      drop: () => push(new Error('connection lost')), end: () => push(null),
      /** What seed-server sends for the turn as it is now, after Last-Event-ID; `upTo` cuts the text there. */
      now(pieces = 1) {
        const t = turns.get(turnId);
        const events = t.unstarted ? [] : [[1001, 'started', {}]];
        if (t.status === 'committed') {
          const size = Math.ceil(t.narration.length / pieces);
          for (let i = 0; i < pieces; i += 1) events.push([1003 + i, 'narration', { segment: i, text: t.narration.slice(i * size, (i + 1) * size) }]);
          events.push([1003 + pieces, 'committed', { narration: t.narration, ...(ids ? { passages: t.passages } : {}), state: t.state, suggestions: t.suggestions, ...(t.unconfirmed ? { unconfirmed: t.unconfirmed } : {}), ...(t.trade ? { trade: t.trade } : t.no_trade ? { no_trade: true } : {}), ...(t.made_up ? { made_up: t.made_up } : {}) }]);
        } else if (t.status === 'voided') events.push([1003, 'voided', { error: t.error }]);
        for (const e of events) if (e[0] > (stream.lastEventId ?? 0)) stream.send(...e);
        if (t.status === 'committed' || t.status === 'voided') stream.end();
      } };
    api.streams.push(stream);
    return new Response(new ReadableStream({
      async pull(c) {
        while (!queue.length) await new Promise((r) => { wake = r; });
        const item = queue.shift();
        if (item === null) c.close();
        else if (item instanceof Error) c.error(item);
        else c.enqueue(new TextEncoder().encode(item));
      },
      cancel() { stream.cancelled = true; push(null); },
    }, { highWaterMark: 0 }), { headers: { 'Content-Type': 'text/event-stream', ...checked } });
  }

  return api;
}

// One origin's Web Locks, shared by any number of test windows. Record calls synchronously, grant FIFO.
export function originLocks() {
  const lines = new Map(), names = [];
  return { names, request(name, { signal }, write) {
    names.push(name);
    const result = (lines.get(name) ?? Promise.resolve()).then(() => { signal.throwIfAborted(); return write(); });
    lines.set(name, result.catch(() => {}));
    return result;
  } };
}
