// Foes that are fought in the scene itself: what the shell asks the server for them, what it tells the player, and what it does not.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { playApi } from '../../web/tests/play-api.js';
import { createHunts } from '../src/hunts.js';
import { readMessage } from '../src/protocol.js';
import { readScene } from '../src/scenes.js';
import { createWalk } from '../src/walk.js';
import { SHELL, list, open, pass } from './page.js';

const FOES = { boar: '山豬', wolf: '灰狼' };
const HUNTS = [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 2 }];
async function walking({ hunts = HUNTS, who = 'p_a', supports = { hunts: true }, foes = FOES, ...more } = {}) {
  const api = playApi({ ids: true });
  if (who) Object.assign(api.signIn(who), { hunts: hunts && structuredClone(hunts) });
  const p = await open({ api, who, supports, scenes: list({ foes }), hunts: { wait: () => pass(5) }, ...more });
  await p.door();
  return p;
}
const asked = (p) => p.api.requests.map((r) => r.line).filter((line) => line.includes('/hunts'));

test('a foe is beaten: the player is told what it left, and the menu has it', async () => {
  const p = await walking();
  assert.deepEqual(p.sceneSaid('hunts').at(-1), [{ boar: { hp: 160, strike: 62, through: 70 } }]);      // (of the wolf the server says nothing: the scene's own numbers)
  p.link.hunt('boar'); await pass();
  assert.deepEqual(asked(p), ['POST /hunts']);
  p.link.beaten('boar'); await pass(200);
  assert.equal(asked(p).length, 2);
  assert.ok(p.told.includes('拿到 5 Shell、野豬皮 1 張。'), p.told.join('|'));
});

test('nobody is signed in, or the server has none of it: the same is played, nothing is asked and nothing said', async () => {
  for (const more of [{ who: null }, { hunts: null }, { foes: {} }]) {
    const p = await walking(more), before = p.told.length;
    for (const foe of ['boar', 'wolf', 'dragon', 3, null]) { p.link.hunt(foe); p.link.beaten(foe); }
    await pass(200);
    assert.deepEqual([asked(p), p.told.length], [[], before], JSON.stringify(more));
    assert.deepEqual(p.sceneSaid('hunts').at(-1), [{}]);
  }
});

test('a scene that does not know of it is not told', async () => {
  const p = await walking({ supports: {} });
  assert.ok(!p.raw.some((m) => m.type === 'hunts'));
});

test('the last of the day: said with what it left, and not again at the next one', async () => {
  const p = await walking();
  for (let i = 0; i < 4; i += 1) { p.link.hunt('boar'); await pass(); p.link.beaten('boar'); await pass(200); p.shell.toast('', 'now'); await pass(300); }
  assert.equal(p.api.player('p_a').hunts[0].left, 0);
  assert.deepEqual([...new Set(p.told.filter((x) => /拿/.test(x)))], ['拿到 5 Shell、野豬皮 1 張。', '拿到 5 Shell、野豬皮 1 張。你在這一帶打夠多山豬了，暫時不掉東西，還是打得倒。別區照常；遊戲裡天亮以後就恢復。']);
  assert.equal(asked(p).length, 4);                            // (what is had is not asked for again and again)
});

test('the door says that an AI plays them, also to whoever only hears the button', async () => {
  const p = await open({ who: null });
  const note = p.$('door-ai');
  assert.equal(note.textContent, '人物由 AI 扮演，可能有誤。');
  const buttons = p.$('door').querySelector('.pair').querySelectorAll('button');
  assert.ok(buttons.length >= 2 && buttons.every((b) => b.getAttribute('aria-describedby') === note.id));
});

test('their character is somewhere else: what is beaten here is not of there', async () => {
  const api = playApi({ ids: true });
  Object.assign(api.signIn('p_a'), { hunts: structuredClone(HUNTS), zone: 'z-2' });
  const p = await open({ api, supports: { hunts: true }, scenes: list({ foes: FOES }) });
  await p.press('door', '先逛逛');
  await pass(200);
  assert.equal(p.document.body.dataset.state, 'walk');
  p.link.hunt('boar'); p.link.beaten('boar'); await pass(200);
  assert.deepEqual([asked(p), p.sceneSaid('hunts').at(-1)], [[], [{}]]);
});

/** Without a page: `answers` to one request after another, a value or an error's code; time goes by as it is waited for. */
function alone(answers, { left = 2, ...more } = {}) {
  const life = new AbortController(), log = [], waits = [];
  let clock = 0;
  const all = { 豬: { hp: 1, strike: 1, through: 100, left }, 狼: { hp: 1, strike: 1, through: 100, left } };
  const next = (what) => {
    log.push(what);
    const a = answers.shift() ?? 'hunt_too_soon';
    if (typeof a === 'string') return Promise.reject(Object.assign(new Error(a), a === 'network' ? { network: true } : { code: a, retryAfter: a === 'hunt_too_soon' ? 2 : null }));
    if (a?.now !== undefined) for (const one of Object.values(all)) one.left = a.now;
    return Promise.resolve(a?.lost ? null : a.id ?? a);
  };
  const bridge = { state: { status: 'ready', hunts: new Map(Object.entries(all)) }, hunt: (name) => next(`+${name}`), huntWon: (id) => next(id), locate: async () => { log.push('讀'); } };
  const wait = async (ms) => { waits.push(ms); clock += ms; one.waited?.(); };
  const hunts = createHunts({ bridge, signal: life.signal, got: (x, last) => log.push(`${x.got}${last === null ? '' : `，${last}完`}`), enough: (name) => log.push(`${name}夠了`), now: () => clock, wait, ...more });
  const one = { hunts, log, waits, life, bridge, all, tick: (ms) => { clock += ms; }, at: () => clock };
  return one;
}
const GOT = { got: '皮', left: '' };
const LOST = { lost: true };
const after = async (answers, more) => { const one = alone(answers, more); one.hunts.began('豬'); one.hunts.beaten('豬'); await pass(); return one; };

test('a failed early hunt leaves a diagnostic but no message to the player', async () => {
  const errors = [];
  const one = alone(['forbidden'], { logError: (text) => errors.push(text) });
  one.hunts.began('豬'); await pass();
  assert.deepEqual(errors, ['hunt: forbidden']);
  assert.deepEqual(one.log, ['+豬']);
});

test('told to come later, or cut off: the same one is asked again, and given once', async () => {
  const one = await after([{ id: 'a' }, 'hunt_too_soon', 'network', 'turn_in_progress', GOT]);
  assert.deepEqual([one.log, one.waits], [['+豬', 'a', 'a', 'a', 'a', '皮'], [2000, 3000, 4500]]);
  assert.deepEqual((await after(['network', { id: 'b' }, GOT])).log, ['+豬', '+豬', 'b', '皮']);         // (the beginning did not come through)
});

test('the server knows nothing of it: another is begun only when this one was surely not given', async () => {
  assert.deepEqual((await after([{ id: 'a' }, 'hunt_gone', { id: 'b' }, GOT])).log, ['+豬', 'a', '+豬', 'b', '皮']);
  for (const doubt of ['network', 'server_busy']) for (const between of [[], ['turn_in_progress'], ['world_paused']])
    assert.deepEqual((await after([{ id: 'a' }, doubt, ...between, 'hunt_gone', { id: 'b' }, GOT])).log, ['+豬', 'a', 'a', ...between.map(() => 'a'), '讀'], `${doubt} ${between}`);
  assert.deepEqual((await after([{ id: 'a' }, 'network', 'hunt_too_soon', 'hunt_gone', { id: 'b' }, GOT])).log, ['+豬', 'a', 'a', 'a', '+豬', 'b', '皮']);        // (too soon: it was not given, whatever became of the answer before)
});

test('cut off, nothing is asked and no try is lost; past its time it is let go', async () => {
  for (const [minutes, log] of [[5, ['+豬', 'a', '皮']], [11, ['+豬']]]) {
    const one = alone([{ id: 'a' }, GOT]);
    one.hunts.began('豬');
    one.bridge.state.status = 'offline';
    one.waited = () => { if (one.waits.length * 3 >= minutes * 60) one.bridge.state.status = 'ready'; };
    one.hunts.beaten('豬'); await pass(600);
    assert.deepEqual(one.log, log, `${minutes}`);
  }
});

test('the server is busy for minutes: the same one is asked for as long as it is good, ever less often', async () => {
  for (const code of ['server_busy', 'turn_in_progress', 'world_paused', 'maintenance']) {
    const one = alone([{ id: 'a' }, { id: 'b' }]);
    let until = 480000;
    one.bridge.huntWon = async (id) => { one.log.push(id); if (one.at() >= until) return GOT; throw Object.assign(new Error('x'), { code, retryAfter: 5 }); };
    one.hunts.began('豬'); one.hunts.beaten('豬'); await pass(900);
    assert.deepEqual([one.log.at(-1), one.log.filter((x) => x.startsWith('+')).length], ['皮', 1], code);
    assert.ok(one.log.length < 26 && one.waits[0] === 5000 && Math.max(...one.waits) === 30000, `${one.log.length} ${one.waits}`);
    until = Infinity; one.log.length = 0;
    one.hunts.began('豬'); one.hunts.beaten('豬'); await pass(900);
    assert.ok(!one.log.includes('皮') && one.log.length < 32, code);
  }
});

test('its beginning was answered and lost on the way: another is begun, as often as may be and no more', async () => {
  const one = alone(['no_answer', 'no_answer', { id: 'b' }, 'hunt_too_soon', GOT]);
  one.hunts.beaten('豬'); await pass(100);
  assert.deepEqual([one.log, one.waits], [['+豬', '+豬', '+豬', 'b', 'b', '皮'], [3000, 4500, 2000]]);
  assert.deepEqual((await after([{ id: 'a' }, 'no_answer', GOT])).log, ['+豬', 'a']);           // (of what it left that would be another thing)
  const never = alone(Array.from({ length: 999 }, () => 'no_answer'));
  never.hunts.beaten('豬'); await pass(900);
  assert.ok(never.at() >= 570000 && never.log.length < 30, `${never.log.length}`);
});

test('a new day: what a newer `/me` says goes before what was heard a moment ago', async () => {
  const one = alone([{ id: 'a' }, { ...GOT, now: 0 }]);
  one.hunts.beaten('豬'); await pass();
  one.log.length = 0;
  const day = (left) => { one.all.豬.left = left; one.bridge.state.hunts = new Map(Object.entries(one.all)); };
  day(0); one.hunts.began('豬'); one.hunts.beaten('豬'); await pass();         // (newer, and says the same)
  assert.deepEqual(one.log, []);
  one.hunts.began('豬'); day(5); one.bridge.hunt = async () => 'b'; one.bridge.huntWon = async () => GOT;
  one.hunts.beaten('豬'); await pass();
  assert.deepEqual(one.log, ['皮']);
  one.bridge.hunt = async (name) => { one.log.push(`+${name}`); throw Object.assign(new Error('x'), { code: 'hunt_enough' }); };      // (had in another window: `/me` here is older than that)
  one.log.length = 0;
  for (let i = 0; i < 4; i += 1) { one.hunts.beaten('豬'); await pass(); }
  assert.deepEqual(one.log, ['+豬', '豬夠了']);
});

test('beaten while cut off, and walked on: it is begun where it was beaten before the character goes along', async () => {
  const api = playApi({ ids: true, zones: { 'z-1': '廣場', 'z-2': '小徑' } });
  Object.assign(api.signIn('p_a'), { hunts: structuredClone(HUNTS), huntsIn: 'z-1' });
  const all = list({ areas: { quay: { zone: 'z-1', place: '舊碼頭', npcs: { guard: { name: '守門人' } }, foes: FOES }, mill: { zone: 'z-2', place: '磨坊', npcs: { smith: { name: '鐵匠' } } } } });
  for (const key of ['zone', 'place', 'npcs']) delete all.scenes.one[key];
  const timers = [];
  const p = await open({ api, scenes: all, supports: { hunts: true, areas: true }, hunts: { wait: () => new Promise((r) => { timers.push(r); }) }, walk: { after: (fn) => { timers.push(fn); return timers.length; } } });
  const tick = async () => { for (const go of timers.splice(0)) go(); await pass(200); };
  p.link.area('quay'); await p.door();
  api.down = true;
  p.shell.bridge.locate(); p.shell.bridge.locate(); await pass(200);
  assert.equal(p.shell.bridge.state.status, 'offline');
  p.link.beaten('boar'); await pass();
  p.link.area('mill'); await pass(200);
  api.down = false;
  await p.shell.bridge.connect(); await pass(200);
  for (let i = 0; i < 8; i += 1) await tick();
  assert.deepEqual(api.requests.map((r) => r.line).filter((x) => /hunts$|won|travel/.test(x)).map((x) => x.replace(/h_\d+/, 'h')), ['POST /hunts', 'POST /hunts/h/won', 'POST /travel']);
  assert.equal(api.player('p_a').zone, 'z-2');
  assert.ok(p.told.some((x) => x.startsWith('拿到 ')), p.told.join('|'));
});

test('a foe the server does not take does not keep them from going on', async () => {
  const moved = [];
  const scene = { areas: new Map([['a', { zone: 'z-1' }], ['b', { zone: 'z-2' }]]), get zone() { return this.area.zone; } }; scene.area = scene.areas.get('a');
  const bridge = { state: { status: 'ready', zone: { id: 'z-1' } }, locate: async () => true, async travel(zone) { moved.push(zone); bridge.state.zone.id = zone; } };
  let first = 0;
  const walk = createWalk({ scene, bridge, may: () => true, first: () => { first += 1; return true; }, signal: new AbortController().signal, after: (fn) => { setImmediate(fn); return 1; } });
  walk.hears('b'); await pass(200);
  assert.deepEqual([moved, first], [['z-2'], 6]);
  const one = alone(Array.from({ length: 99 }, () => 'server_busy')), seen = [];
  one.waited = () => seen.push(one.hunts.early);
  one.hunts.beaten('豬');
  assert.equal(one.hunts.early, true);
  await pass(300);
  assert.deepEqual(seen.slice(0, 4), [true, true, false, false]);
});

test('refused for good, or never answered: it ends, and nothing is said', async () => {
  for (const code of ['unauthenticated', 'no_such_foe', 'in_fight', 'no_character', 'view_unchecked']) {
    const one = alone([code]); one.hunts.beaten('豬'); await pass();
    assert.deepEqual([one.log, one.waits], [['+豬'], []], code);
  }
  const never = alone([{ id: 'a' }]); never.hunts.beaten('豬'); await pass(3000);
  assert.deepEqual([never.log.length, never.log.at(-1), never.at()], [286, 'a', 570000]);
  const gone = alone(Array.from({ length: 999 }, (_, i) => (i % 2 ? 'hunt_gone' : { id: 'x' }))); gone.hunts.beaten('豬'); await pass(600);
  assert.ok(gone.at() >= 570000 && gone.log.length < 60, `${gone.log.length}`);
  const left = alone([{ id: 'a' }]);                          // (somebody else is at the page by the time it is answered)
  left.bridge.huntWon = async () => { left.life.abort(); return GOT; };
  left.hunts.beaten('豬'); await pass();
  assert.deepEqual(left.log, ['+豬']);
});

test('what was lost of an answer is not taken for nothing', async () => {
  assert.deepEqual((await after([{ id: 'a' }, LOST])).log, ['+豬', 'a']);
  assert.deepEqual((await after([{ id: 'a' }, { ...LOST, now: 0 }])).log, ['+豬', 'a', '豬夠了']);         // (that much the bag's side of the answer says)
});

test('a foe that leaves nothing more today: asked at most once a minute, said at most once in five', async () => {
  const one = alone([{ id: 'a' }, { ...GOT, now: 0 }]);
  one.hunts.beaten('豬'); await pass();
  assert.deepEqual(one.log, ['+豬', 'a', '皮，豬完']);
  one.bridge.hunt = async (name) => { one.log.push(`+${name}`); throw Object.assign(new Error('x'), { code: 'hunt_enough' }); };
  const more = async (ms) => { one.log.length = 0; one.tick(ms); for (let i = 0; i < 4; i += 1) one.hunts.beaten('豬'); await pass(); return [...one.log]; };
  assert.deepEqual(await more(1000), []);
  assert.deepEqual(await more(61000), ['+豬']);
  assert.deepEqual(await more(200000), ['+豬']);
  assert.deepEqual(await more(61000), ['+豬', '豬夠了']);
  one.bridge.hunt = async () => 'b'; one.bridge.huntWon = async () => { one.all.豬.left = 5; return GOT; };      // (a new day)
  assert.deepEqual(await more(61000), ['皮', '皮', '皮', '皮']);
});

test('no more than three are begun at once; one that ran away does for the next of its kind', async () => {
  const one = alone(Array.from({ length: 9 }, (_, i) => ({ id: `i${i}` })));
  for (let i = 0; i < 6; i += 1) one.hunts.began('豬');
  assert.deepEqual(one.log, ['+豬', '+豬', '+豬']);
  one.hunts.began('狼');                                       // (the oldest is let go, as the server does)
  assert.equal(one.log.length, 4);
  one.tick(10 * 60000);
  one.hunts.began('豬');
  assert.equal(one.log.length, 5);
  const none = alone([], { left: 0 }); none.hunts.began('豬');
  assert.deepEqual(none.log, []);
});

test('whatever a scene says: so many are begun a minute, and half of them are kept for what is beaten', async () => {
  const one = alone([]);
  let ids = 0, begun = [];
  one.bridge.hunt = async () => { begun.push(one.at()); return `h${ids += 1}`; };
  one.bridge.huntWon = async () => GOT;
  for (let i = 0; i < 400; i += 1) { for (const name of ['豬', '狼']) { one.hunts.began(name); one.hunts.beaten(name); } await pass(6); one.tick(100); }
  const most = Math.max(...begun.map((t) => begun.filter((x) => x > t - 60000 && x <= t).length));
  assert.equal(most, 24);
  assert.ok(one.log.filter((x) => x === '皮').length > 100);     // (and what is beaten is had all the same)
  one.tick(3600000);
  begun = [];
  one.bridge.hunt = async () => { begun.push(one.at()); throw Object.assign(new Error('x'), { code: 'no_such_foe' }); };
  for (let i = 0; i < 300; i += 1) { one.hunts.began(i % 2 ? '豬' : '狼'); one.tick(600000 / 300); if (i % 9 === 0) await pass(6); }
  assert.ok(Math.max(...begun.map((t) => begun.filter((x) => x > t - 60000 && x <= t).length)) <= 12, 'before a foe is beaten');
});

test('only a code of the list is passed on', () => {
  const read = (data) => readMessage(data, new Set(), new Set(), new Set(['boar']));
  assert.deepEqual(read({ type: 'hunt', foe: 'boar', more: 1 }), { type: 'hunt', foe: 'boar' });
  for (const foe of ['wolf', '', null, {}, ['boar']]) assert.equal(read({ type: 'beaten', foe }), null);
});

test('the list of scenes says whom one can fight, by a code and a name', () => {
  const scene = (foes) => readScene(list({ foes }), 'one', `${SHELL}/clients/shell/`);
  assert.deepEqual([...scene(FOES).area.foes], Object.entries(FOES));
  assert.equal(scene(undefined).area.foes.size, 0);
  for (const foes of [{ 'a b': '豬' }, { boar: '' }, { boar: 3 }]) assert.throws(() => scene(foes), /foes/);
});

test('one whose end takes a while: it is asked for at once, and nothing is said of it until its end is over; the others are said as ever', async () => {
  const run = async (answers, names, later = 0) => {
    const held = [];
    const one = alone(answers, { falls: new Map([['豬', 4000]]), wait: (ms) => new Promise((r) => { held.push([ms, r]); }) });
    for (const name of names) { one.hunts.began(name); await pass(); one.tick(later); one.hunts.beaten(name); await pass(); }
    return { one, held };
  };
  const { one, held } = await run([{ id: 'a' }, GOT], ['豬']);
  assert.deepEqual([one.log, held.map(([ms]) => ms)], [['+豬', 'a'], [4000]]);
  one.tick(4000); held[0][1](); await pass();
  assert.deepEqual(one.log, ['+豬', 'a', '皮']);
  const other = await run([{ id: 'a' }, GOT, { id: 'b' }, GOT], ['豬', '狼']);
  assert.deepEqual(other.one.log, ['+豬', 'a', '+狼', 'b', '皮']);                          // (the wolf does not wait for it)
  const none = await run([{ id: 'a' }, 'hunt_enough'], ['豬']);
  assert.deepEqual(none.one.log, ['+豬', 'a']);                                            // (that there is nothing more is not said before either)
  none.one.tick(4000); none.held[0][1](); await pass();
  assert.deepEqual(none.one.log, ['+豬', 'a', '豬夠了']);
  const gone = await run([{ id: 'a' }, GOT], ['豬']);
  gone.one.life.abort(); gone.held[0][1](); await pass();
  assert.deepEqual(gone.one.log, ['+豬', 'a']);
});

test('a fight begins beside somebody: the step that teaches to talk goes, and is there again only when it is over', async () => {
  const step = (p) => (p.$('lesson').hidden ? null : p.$('lesson').querySelector('p').textContent);
  const beside = async (supports) => {
    const p = await walking({ supports: { hunts: true, steps: true, loop: true, ...supports } });
    p.link.did('walk'); p.link.near('guard'); await pass(); assert.match(step(p), /按 E 說話/);
    return p;
  };
  const p = await beside(); const calm = async (what, ...a) => { p.link[what](...a); await pass(); };
  await calm('hunt', 'boar'); assert.equal(step(p), null);
  assert.ok(!p.$('cue').hidden);                               // (whom they may talk to is there as ever: that is the scene's to say)
  await calm('near', null); await calm('near', 'guard'); assert.equal(step(p), null, 'a step away and back is no end of it');
  await calm('hunt', 'wolf'); await calm('beaten', 'boar'); assert.equal(step(p), null, 'the other one is still there');
  await calm('beaten', 'wolf'); assert.match(step(p), /按 E 說話/);

  await calm('hunt', 'boar'); await calm('busy', true); assert.equal(step(p), null);       // they ran away: the scene is not busy any more
  await calm('busy', false); assert.match(step(p), /按 E 說話/);
  await calm('hunt', 'boar'); await calm('fell'); assert.match(step(p), /按 E 說話/);
  await calm('hunt', 'boar'); assert.equal(step(p), null);     // ... or says nothing of it at all: not for ever
  for (const [, go] of p.held.splice(0)) go(); await pass(); assert.match(step(p), /按 E 說話/);

  await calm('hunt', 'boar'); assert.equal(step(p), null);     // the scene is loaded anew: nobody fights in it
  p.load(); await pass(120); p.link.near('guard'); await pass(); assert.match(step(p), /按 E 說話/);
});

test('whoever is not signed in fights as well: the step waits for them too', async () => {
  const p = await walking({ who: null, supports: { hunts: true, steps: true, loop: true } });
  p.link.did('walk'); p.link.near('guard'); await pass(); assert.ok(!p.$('lesson').hidden);
  p.link.hunt('boar'); await pass(); assert.ok(p.$('lesson').hidden);
  p.link.beaten('boar'); await pass(); assert.ok(!p.$('lesson').hidden);
});

test('a fight that began in another zone is not that of one of the same name here', async () => {
  let where = 'z-1';
  const one = alone([{ id: 'a' }, { id: 'b' }, GOT, { id: 'c' }, GOT], { zone: () => where });
  one.hunts.began('豬'); await pass();                          // (they leave it)
  where = 'z-2';
  one.hunts.began('豬'); one.hunts.beaten('豬'); await pass();
  assert.deepEqual(one.log, ['+豬', '+豬', 'b', '皮']);
  one.hunts.beaten('豬'); await pass();                         // (nothing was begun here: not that of the first zone)
  assert.deepEqual(one.log.slice(4), ['+豬', 'c', '皮']);
});

test('they went on before its beginning came through: none is begun where they are now', async () => {
  let where = 'z-1';
  const one = alone(['network', { id: 'x' }], { zone: () => where });
  one.hunts.began('豬'); one.hunts.beaten('豬'); where = 'z-2'; await pass();
  assert.deepEqual([one.log, one.hunts.early], [['+豬'], false]);
});

test('a late empty reward cannot exhaust the same foe in the next zone', async () => {
  let zone = 'z-1', finish;
  const late = new Promise((resolve) => { finish = resolve; });
  const one = alone([{ id: 'a' }, { id: 'b' }, { ...GOT, now: 0 }, late, { id: 'c' }, GOT], { zone: () => zone, left: 1 });
  one.hunts.began('豬'); one.hunts.began('豬');
  one.hunts.beaten('豬'); one.hunts.beaten('豬'); await pass();
  assert.deepEqual(one.log, ['+豬', '+豬', 'a', '皮，豬完', 'b']);
  zone = 'z-2';
  one.bridge.state.hunts = new Map([['豬', { left: 2 }]]);
  one.hunts.beaten('豬');
  finish({ got: '', left: '' }); await pass();
  assert.deepEqual(one.log.slice(-3), ['+豬', 'c', '皮']);
});

test('each zone has its own reminder for a foe', async () => {
  let zone = 'z-1';
  const one = alone(['hunt_enough', 'hunt_enough'], { zone: () => zone });
  one.hunts.beaten('豬'); await pass();
  zone = 'z-2';
  one.bridge.state.hunts = new Map([['豬', { left: 2 }]]);
  one.hunts.beaten('豬'); await pass();
  assert.deepEqual(one.log, ['+豬', '豬夠了', '+豬', '豬夠了']);
});

test('a reward is not the last just because the new zone has none left', async () => {
  let zone = 'z-1', finish;
  const late = new Promise((resolve) => { finish = resolve; });
  const one = alone([{ id: 'a' }, late], { zone: () => zone });
  one.hunts.beaten('豬'); await pass();
  zone = 'z-2';
  one.bridge.state.hunts = new Map([['豬', { left: 0 }]]);
  finish(GOT); await pass();
  assert.deepEqual(one.log, ['+豬', 'a', '皮']);
});
