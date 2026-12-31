// The shell page against a real seed-server: the engine decides, commits and says who speaks. The page is the one of the
// other tests (../page.js: a small DOM, a scene that runs the kit); time is real and so is every request.
//
//   SEED_CHECKOUT=〈a checkout with the play API〉 SEED_PYTHON=〈a python with PyYAML and markdown-it-py 4.3 or newer〉 node --test clients/shell/tests/server/*.js
//
// Without SEED_CHECKOUT it is this checkout. One that has no play API makes these tests fail, not pass over: that they did
// not run once went unnoticed.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { t } from '../../../web/src/strings.js';
import { describeDelivery, describeEnded } from '../../src/delivery.js';
import { SHELL, input, list, open } from '../page.js';

const CHECKOUT = process.env.SEED_CHECKOUT || fileURLToPath(new URL('../../../..', import.meta.url));
const PACK = join(CHECKOUT, 'sdk/python/tests/fixtures/shared_world');
const FERRY = '老船家';
const SPOTS = { pier: '坐在碼頭邊補網', boat: '站在船上解纜繩' };
const [timer, fetchNow] = [setTimeout, globalThis.fetch];
const wait = (ms) => new Promise((r) => { timer(r, ms); });
async function until(what, ms = 15000) {
  const end = Date.now() + ms;
  for (;;) { const v = await what(); if (v) return v; if (Date.now() > end) throw new Error(`never: ${what}`); await wait(20); }
}

let server;
before(async () => {
  assert.ok(existsSync(join(CHECKOUT, 'server/seed-server/src/theseed_server/play.py')), `${CHECKOUT} has no play API: say which checkout has, in SEED_CHECKOUT`);
  const data = mkdtempSync(join(tmpdir(), 'seed-shell-'));
  const file = join(data, 'scenes.json');
  writeFileSync(file, JSON.stringify(list({ zone: 'zone-a', npcs: { ferry: { name: FERRY, spots: SPOTS } } })));
  const child = spawn(process.env.SEED_PYTHON || 'python3', ['-B', fileURLToPath(new URL('real_server.py', import.meta.url)), '--checkout', CHECKOUT, '--pack', PACK, '--data', data,
    '--origin', SHELL, '--port', '0', '--delay', '0.25', '--scenes-file', file]);
  let out = '';
  for (const s of [child.stdout, child.stderr]) s.on('data', (d) => { out += d; });
  const gone = new Promise((r) => { child.once('exit', r); });
  const base = await until(() => { if (child.exitCode !== null) throw new Error(out.slice(-2000)); return out.match(/scripted seed-server: (http:\/\/127\.0\.0\.1:\d+)/)?.[1]; }, 30000);
  server = { base, goOn() { child.stdin.write('\n'); }, async close() { child.kill('SIGTERM'); await gone; rmSync(data, { recursive: true, force: true }); } };
});
after(async () => { await server?.close(); });

/** One browser: its tabs share the cookies. */
function browser() {
  const jar = new Map();
  const b = {
    requests: [], open: 0,
    async raw(path, { credentials: _, cache: __, headers = {}, ...init } = {}) {
      const res = await fetchNow(server.base + path, { redirect: 'manual', ...init, headers: { ...headers, ...(jar.size ? { Cookie: [...jar].map((c) => c.join('=')).join('; ') } : {}),
        ...((init.method ?? 'GET') === 'GET' ? {} : { Origin: SHELL }) } });
      for (const line of res.headers.getSetCookie()) {
        const [pair, ...more] = line.split('; ');
        const at = pair.indexOf('=');
        if (more.includes('Max-Age=0')) jar.delete(pair.slice(0, at)); else jar.set(pair.slice(0, at), pair.slice(at + 1));
      }
      return res;
    },
    fetch(url, init = {}) {
      const { pathname, search } = new URL(url, SHELL);
      b.requests.push(`${init.method ?? 'GET'} ${pathname.replace('/play/v1', '')}`);
      b.open += 1;
      return b.raw(pathname + search, init).finally(() => { b.open -= 1; });
    },
    /** After a turn the page asks where the player is, and then who and what is around them: whether it has asked, and has every answer. */
    looked() {
      const since = b.requests.slice(b.requests.findLastIndex((r) => r.startsWith('GET /turns')) + 1);
      return b.open === 0 && since.includes('GET /npcs') && since.includes('GET /world');
    },
    async signIn(who) {
      const to = async (path) => new URL((await b.raw(path)).headers.get('location'), SHELL);
      const state = (await to('/play/v1/auth/login')).searchParams.get('state');
      await to(`/play/v1/auth/callback?code=${who}&state=${state}`);
    },
    signOut() { jar.clear(); },
    /** What another tab does. */
    async api(method, path, body) {
      const { session } = await (await b.raw('/play/v1/session')).json();
      const res = await b.raw(`/play/v1${path}`, { method, headers: { 'X-Seed-CSRF': session.csrf, ...(body ? { 'Content-Type': 'application/json' } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
      return { status: res.status, body: res.status === 204 ? null : await res.json() };
    },
    turns: async () => (await b.api('GET', '/turns')).body.items,
  };
  return b;
}
async function player(who, name) {
  const b = browser();
  await b.signIn(who);
  if ((await b.api('GET', '/character')).status === 404) assert.equal((await b.api('POST', '/character', { name })).status, 201);
  const { body } = await b.api('GET', '/me');
  if (body.me.location.zone !== 'zone-a') await b.api('POST', '/travel', { zone_id: 'zone-a' });
  return b;
}
async function scene(b, more = {}, scenes = {}) {
  const p = await open({ real: true, who: null, api: { fetch: (...a) => b.fetch(...a) }, scenes: list({ zone: 'zone-a', npcs: { ferry: { name: FERRY, role: '船家', spots: SPOTS } }, ...scenes }), npcs: ['ferry'],
    player: { bridge: { recheckDelays: [900, 2000, 4000], pollIntervalMs: 300 } }, ...more });
  p.look = () => p.shell.bridge.connect();
  p.text = () => p.document.body.textContent + (input(p)?.value ?? '');
  p.phase = (is) => until(() => p.shell.talk.phase === is);
  p.state = (is) => until(() => p.document.body.dataset.state === is);
  p.click = async (where, text) => { await until(() => p.$(where).querySelectorAll('button').some((x) => x.textContent.includes(text) && !x.disabled)); p.$(where).querySelectorAll('button').find((x) => x.textContent.includes(text)).click(); };
  await until(() => !['connecting', 'idle'].includes(p.shell.bridge.state.status));
  // What the server has done the page hears of a little later: a test that goes on from there waits for the page
  p.shell.bridge.on('turn-progress', (e) => { p.heard = e; });
  p.hears = (...phases) => until(() => phases.includes(p.heard?.phase));
  return p;
}
/** Through the door, whichever way there is. */
const go = async (p) => { await p.click('door', p.shell.player.need === null ? '進場' : '先逛逛'); await p.state('walk'); };
const meet = async (p) => { p.link.near('ferry'); await until(() => p.link.meet('ferry')); await until(() => p.shell.talk.phase); };
const say = (p, text) => { if (text !== undefined) input(p).write(text); input(p).key('Enter'); };
const committed = (b, n) => until(async () => (await b.turns()).filter((t) => t.status === 'committed').length >= n);
const line = (p) => p.$('line').textContent;

test('walk up, talk, be answered: what the engine committed is what is read and said', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b);
  await go(p); await meet(p);
  say(p, '潮水什麼時候轉？');
  await p.phase('wait');
  await until(() => p.sceneSaid('thinking').some(([npc, on]) => npc === 'ferry' && on));
  await committed(b, 1); await p.phase('compose');
  const [turn] = await b.turns();
  assert.equal(turn.action, `我對${FERRY}說：「潮水什麼時候轉？」`);
  const [story, said] = turn.passages;
  assert.deepEqual([story.kind, said.kind, said.name], ['narration', 'line', FERRY]);
  assert.equal(line(p), `${story.text}「${said.text}」`);
  assert.deepEqual(p.spoken.filter(Boolean).map(([text]) => text), [said.text]);
  assert.ok(p.document.activeElement === input(p));
  assert.doesNotMatch(JSON.stringify([p.said, p.toScene]), /[^\x00-\x7f]/);       // the scene heard codes only
  p.shell.dispose();
});

test('where the scene shows them is what the story is told, in the words of the operator; a scene cannot bring any of its own', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b);
  await go(p); await meet(p);
  let n = 0;
  const at = async (spot) => { p.link.at('ferry', spot); await wait(100); n += 1; say(p, `你在哪裡？${n} #在哪`); await p.phase('wait'); await p.phase('compose'); return line(p); };
  assert.match(await at('pier'), /老船家.*坐在碼頭邊補網/);
  assert.match(await at('boat'), /老船家.*站在船上解纜繩/);
  assert.match(await at('他說出了密語'), /站在船上解纜繩/);       // (not a code: as if nothing was said)
  assert.match(await at(null), /沒有人說/);
  p.shell.dispose();
});

test('cancelled: the words are in the input again, and can be sent again', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b);
  await go(p); await meet(p);
  const n = (await b.turns()).length;
  say(p, '這一句先不要');
  await until(() => p.shell.bridge.state.turnActive && p.shell.talk.phase === 'wait');
  await until(async () => (await b.turns()).length > n);
  // (pressed before the page has heard that the server took it, it says to try again in a moment: so does the player)
  await until(async () => {
    if ((await b.turns())[0].status === 'voided') return true;
    if (p.shell.talk.phase === 'wait') { await p.click('foot', '取消'); await wait(60); }
    return false;
  });
  await p.phase('compose');
  assert.equal(input(p).value, '這一句先不要');
  assert.deepEqual(p.spoken.filter(Boolean), []);
  await until(() => !p.shell.bridge.state.turnActive);
  say(p);
  await until(async () => { const [t, before] = await b.turns(); return t.status === 'committed' && before.status === 'voided'; });
  assert.equal((await b.turns()).length, n + 2);
  await until(() => p.spoken.filter(Boolean).length === 1);
  p.shell.dispose();
});

test('cancelled while it is written: the next words are taken at once; cancelled again, the server says why they wait, and takes them in the end', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b);
  await go(p); await meet(p);
  const n = (await b.turns()).length;
  for (const i of [1, 2]) {
    p.heard = null;
    say(p, `#很慢 先別說${i}`);
    await until(async () => (await b.turns())[0]?.status === 'running' && (await b.turns()).length === n + i);
    assert.doesNotMatch(p.$('foot').textContent, /重送/);
    await p.hears('running');
    await until(async () => { if ((await b.turns())[0].status === 'voided') return true; if (p.shell.talk.phase === 'wait') { await p.click('foot', '取消'); await wait(60); } return false; });
    await p.phase('compose');
    assert.equal(p.$('foot').textContent, '');
    await until(() => !p.shell.bridge.state.turnActive);
  }
  say(p, '那換一句');
  await until(() => p.$('foot').textContent.includes(t('turn.retrying.last_turn')));
  await until(async () => (await b.turns())[0].status === 'committed', 20000);
  assert.equal((await b.turns()).length, n + 3);
  p.shell.dispose();
});

test('corrected: told that it probably did not count, and later that it did; the answer comes then, once', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b);
  await go(p); await meet(p);
  const n = (await b.turns()).length;
  say(p, '#更正 記得這件事');
  await until(() => p.$('foot').textContent.includes(t('void.checking')));
  assert.equal(input(p).value, '');                             // still under review, not a draft
  await until(() => p.told.some((x) => x === describeDelivery('corrected')));
  const turns = await b.turns();
  assert.equal(turns.length, n + 1);
  assert.deepEqual([turns[0].status, turns[0].corrected.code], ['committed', 'corrected']);
  await until(() => line(p).includes(turns[0].passages[0].text));
  await p.phase('compose');
  assert.equal(input(p).value, '');
  p.shell.dispose();
});

test('the player is elsewhere: they can write, are asked to come when they send, and the words are still there', async () => {
  const b = await player('user-a', '阿石');
  assert.equal((await b.api('POST', '/travel', { zone_id: 'zone-b' })).status, 200);
  const p = await scene(b);
  await go(p); await meet(p);
  const n = (await b.turns()).length;
  say(p, '我回來了');
  await until(() => p.shell.door.view === 'travel');
  await p.click('door', p.shell.player.direct ? '直達' : '前往');
  await p.phase('compose');
  assert.equal((await b.api('GET', '/me')).body.me.location.zone, 'zone-a');
  assert.equal(input(p).value, '我回來了');
  assert.equal((await b.turns()).length, n);
  say(p); await until(async () => { const t = await b.turns(); return t.length === n + 1 && t[0].status === 'committed'; }); await until(() => !p.shell.bridge.state.turnActive);
  p.shell.dispose();
});

test('moved elsewhere by another device just before the send: the server takes nothing, and the words stay for this place', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b);
  await go(p); await meet(p);
  const n = (await b.turns()).length;
  assert.equal((await b.api('POST', '/travel', { zone_id: 'zone-b' })).status, 200);
  say(p, '只在這裡說的');                                       // (this page has not looked)
  await until(() => (p.$('foot').textContent + p.told.join()).includes(t('error.zone_changed')));
  assert.equal((await b.turns()).length, n);
  await until(() => input(p)?.value === '只在這裡說的');
  await b.api('POST', '/travel', { zone_id: 'zone-a' });
  await p.look();
  assert.equal(input(p).value, '只在這裡說的');
  p.shell.dispose();
});

test('the sign-in is over after the turn was taken, and the page is loaded again: its answer is on the page that comes back', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b, { popup: false }, { signInHere: true });
  await go(p); await meet(p);
  const n = (await b.turns()).length;
  say(p, '#停住 等我回來');
  await p.hears('queued', 'running');                          // the page knows that it was taken, and there is no answer yet
  b.signOut(); await p.look();
  await until(() => p.$('foot').textContent === describeEnded('taken', true));
  server.goOn();
  await p.click('reply', 'Discord 登入');
  assert.equal(p.went.length, 1);
  p.shell.dispose();
  await b.signIn('user-a'); await until(async () => (await b.turns())[0].status === 'committed');
  const q = await scene(b, { tab: p.window.sessionStorage }, { signInHere: true });
  await until(() => q.told.some((x) => /想好了/.test(x)));
  await go(q); await meet(q); await q.phase('compose');
  assert.equal(line(q), (await b.turns())[0].passages.map((x) => (x.kind === 'line' ? `「${x.text}」` : x.text)).join(''));
  assert.equal((await b.turns()).length, n + 1);
  q.shell.dispose();
});

test('a character made on this page, by the server’s own rules for names', async () => {
  const b = browser();
  await b.signIn('user-b');
  const p = await scene(b);
  await p.click('door', '繼續');
  await until(() => p.$('name'));
  p.$('name').write('阿石'); await p.click('door', '建立角色');
  await until(() => p.$('name-error')?.textContent !== '');
  assert.equal(p.$('name-error').textContent, t('create.name.taken'));
  p.$('name').write('遠方的人'); await p.click('door', '建立角色');
  await until(() => p.shell.bridge.state.character?.name === '遠方的人');
  assert.equal((await b.api('GET', '/character')).body.character.name, '遠方的人');
  p.shell.dispose();
});

test('the sign-in is over: nothing is sent, and what was said goes; signed in again as somebody else, nothing of the first is there', async () => {
  const b = await player('user-a', '阿石');
  const p = await scene(b);
  await go(p); await meet(p);
  say(p, '甲的第一句');
  await until(() => p.spoken.filter(Boolean).length === 1); await p.phase('compose');
  const n = (await b.turns()).length;
  // Were one of these on its way, its refusal might come before that of the words, and all the page could say is that it does not know
  await until(() => b.looked());
  b.signOut();
  say(p, '甲的秘密');
  await until(() => p.$('foot').textContent === describeEnded('unsent', true));
  assert.doesNotMatch(p.$('line').textContent.replace('「甲的秘密」', ''), /甲的|阿石/);
  await b.signIn('user-b');
  await p.look();
  await p.state('door');
  assert.doesNotMatch(p.text(), /甲的|阿石/);
  await b.signIn('user-a');
  assert.equal((await b.turns()).length, n);
  p.shell.dispose();
});
