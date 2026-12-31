// What a scene is told of its player's things in the world (`play.loop`), and what comes of what it says of them.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { createPeople as createPlaces } from '../kit/scene-people.js';
import { createLoop } from '../src/loop.js';
import { readPicture } from '../src/people.js';
import { readMessage } from '../src/protocol.js';
import { readScene } from '../src/scenes.js';
import { SHELL, list, open, pass } from './page.js';

const LOOP = { potion: { name: '回復藥水', left: 2, heals: 200 }, hand: '起始的單手劍', rest: { npc: '守門人', zone: 'z-1', left: 37, night: 'n1' }, learned: ['swing'] };
const FLAG = { id: 'hide_shown', zone: 'z-1' };
const WIELDS = { starter: '起始的單手劍', bronze: '青銅劍' };
const TOLD = { potion: { left: 2, heals: 200 }, sword: 'starter', rest: { wake: 'guard', left: 37, night: 'n1' }, learned: ['swing'], shown: ['smith'] };
const GUEST = { potion: null, sword: null, rest: null, learned: [], shown: [] };
const kept = (more = {}) => { const m = new Map(Object.entries(more)); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };

async function walking({ loop = LOOP, who = 'p_a', supports = { loop: true }, more = {}, ...rest } = {}) {
  const api = playApi({ ids: true });
  if (who) Object.assign(api.signIn(who), { loop: loop && structuredClone(loop), flags: [FLAG], ...more });
  const p = await open({ api, who, supports, scenes: list({ wields: WIELDS, npcs: { guard: { name: '守門人' }, smith: { name: '鐵匠', goods: FLAG.id } } }), loop: { wait: () => pass(5) }, ...rest });
  p.last = () => p.sceneSaid('loop').at(-1)?.[0];
  p.asked = () => p.api.requests.map((r) => r.line).filter((line) => /drinks|fell|learned/.test(line)).map((line) => line.replace(/d_\d+/, 'd'));
  return p;
}

test('a scene that knows of it is told how things stand, by its own codes, and again when they are other', async () => {
  const p = await (await walking()).door();
  assert.equal(p.link.loops, true);
  assert.deepEqual(p.last(), TOLD);
  const { loop } = p.api.player('p_a');
  Object.assign(loop, { hand: '', rest: null });
  p.api.player('p_a').flags = [];
  await p.shell.bridge.locate(); await pass();
  assert.deepEqual(p.last(), { ...TOLD, sword: 'none', shown: [], rest: null });         // (nothing is out before the flag is set, nor for whom it asks nothing)
  loop.hand = '叫不出名字的劍';
  await p.shell.bridge.locate(); await pass();
  assert.equal(p.last().sword, null);
  const told = p.sceneSaid('loop').length;
  await p.shell.bridge.locate(); await pass();
  assert.equal(p.sceneSaid('loop').length, told);                                     // (nothing new is not said)
});

test('one of before is told nothing, and hears nothing it would have to know', async () => {
  const p = await (await walking({ supports: { hunts: true } })).door();
  assert.ok(!p.raw.some((m) => ['loop', 'drunk'].includes(m.type)));
  assert.equal(p.link.loops, false);
});

test('whoever is not signed in has nothing counted, and what they learned is of this browser until their character has it', async () => {
  const local = kept();
  const p = await (await walking({ who: null, local })).door();
  assert.deepEqual(p.last(), GUEST);
  p.link.learned('swing'); p.link.learned('Not A Code'); p.link.drank(7); p.link.fell(); await pass();
  assert.deepEqual([p.last().learned, p.sceneSaid('drunk'), p.asked()], [['swing'], [[7, false]], []]);
  assert.deepEqual((await (await walking({ who: null, local })).door()).last().learned, ['swing']);
  // They sign in on a page of its own, and the server does not take it before that is closed: nothing is lost
  const api = playApi({ ids: true });
  Object.assign(api.signIn('p_a'), { loop: { ...structuredClone(LOOP), learned: [] } });
  const rule = api.rule('POST /learned', { before: 'network', times: 99 });
  const open1 = async () => { const q = await open({ api, local, supports: { loop: true }, scenes: list({ wields: WIELDS }), loop: { wait: () => pass(5) } }); q.last = () => q.sceneSaid('loop').at(-1)?.[0]; return q.door(); };
  const first = await open1();
  assert.deepEqual([first.last().learned, api.player('p_a').loop.learned, local.getItem('seed.shell.learned')], [['swing'], [], '["swing"]']);
  first.shell.dispose(); rule.stop();
  const second = await open1();
  await second.shell.bridge.locate(); await pass();
  assert.deepEqual([second.last().learned, api.player('p_a').loop.learned, local.getItem('seed.shell.learned')], [['swing'], ['swing'], null]);
  assert.deepEqual((await (await walking({ who: null, local })).door()).last().learned, []);                      // (and is nobody else's)
});

test('what somebody learned who is signed in is never another’s, whatever became of it', async () => {
  const local = kept(), api = playApi({ ids: true });
  for (const who of ['p_b', 'p_a']) Object.assign(api.signIn(who), { loop: { ...structuredClone(LOOP), learned: [] } });
  const rule = api.rule('POST /learned', { before: [503, 'server_busy'], times: Infinity });
  const come = async () => { const q = await (await open({ api, local, supports: { loop: true }, scenes: list({ wields: WIELDS }), loop: { wait: () => pass(5) } })).door(); q.last = () => q.sceneSaid('loop').at(-1)?.[0]; return q; };
  const first = await come();
  first.link.learned('cart'); await pass();
  assert.deepEqual([first.last().learned, local.getItem('seed.shell.learned')], [['cart'], null]);
  api.signOut(); first.shell.bridge.connect(); await pass(160);                         // (nor is it a guest’s, who comes after them on the page)
  first.link.learned('swing'); await pass();
  assert.equal(local.getItem('seed.shell.learned'), '["swing"]');
  local.removeItem('seed.shell.learned');
  first.shell.dispose(); rule.stop();
  api.signIn('p_b');
  const second = await come();
  await second.shell.bridge.locate(); await pass(100);
  assert.deepEqual([second.last().learned, api.player('p_b').loop.learned], [[], []]);
});

test('another player on the same page: their scene hears nothing before what is theirs is known', async () => {
  const p = await (await walking({ loop: { ...structuredClone(LOOP), learned: ['cart'] } })).door();
  Object.assign(p.api.signIn('p_b'), { loop: { ...structuredClone(LOOP), learned: [], potion: { name: '回復藥水', left: 1, heals: 200 } } });
  const slow = p.api.rule('GET /me', { hold: true });
  p.shell.bridge.connect(); await pass(160);
  p.load(); await pass(100);
  p.raw.length = 0; p.said.length = 0;
  p.load(); await pass(100);                                                           // (whatever a new page of the scene is told where things stand)
  assert.deepEqual(p.sceneSaid('loop'), []);
  slow.release(); await pass(200);
  assert.deepEqual(p.sceneSaid('loop').map(([x]) => [x.learned, x.potion.left]), [[[], 1]]);
});

test('whose goods are out: by the flag of the zone the scene is of, not by one of the same name', async () => {
  const other = { ...FLAG, zone: 'z-2' };
  const p = await (await walking({ more: { flags: [other] } })).door();
  for (const [flags, shown] of [[[other], []], [[other, FLAG], ['smith']], [[FLAG], ['smith']], [[], []]]) {
    p.api.player('p_a').flags = flags;
    await p.shell.bridge.locate(); await pass();
    assert.deepEqual(p.last().shown, shown, JSON.stringify(flags));
  }
});

test('something on the way takes away whose the answer is: what is gone from the bag is read', async () => {
  const p = await (await walking()).door();
  p.api.unchecked = true;
  p.link.drank(1); await pass(200);
  assert.deepEqual([p.sceneSaid('drunk'), p.last().potion.left, p.api.player('p_a').loop.potion.left], [[[1, true]], 1, 1]);
  p.link.learned('cart'); p.link.fell(); await pass(200);
  assert.deepEqual([p.shell.bridge.state.loop.learned, p.shell.bridge.state.loop.rest.left], [['swing', 'cart'], 0]);
});

test('nothing is told before it is known who is here: somebody new is not said to have learned it all', async () => {
  const api = playApi({ ids: true });
  Object.assign(api.signIn('p_a'), { loop: { ...structuredClone(LOOP), learned: [] } });
  const slow = api.rule('GET /session', { hold: true });
  const p = await open({ api, supports: { loop: true }, scenes: list({ wields: WIELDS }) });
  assert.deepEqual(p.sceneSaid('loop'), []);
  slow.release(); await pass(200);
  assert.deepEqual(p.sceneSaid('loop').map(([x]) => x.learned), [[]]);
});

test('a server that says nothing of it: nothing is counted, and there is nothing to learn', async () => {
  const p = await (await walking({ loop: null })).door();
  assert.deepEqual(p.last(), { ...GUEST, learned: ['lessons'] });
  p.link.learned('cart'); p.link.drank(1); await pass();
  assert.deepEqual([p.last().learned, p.sceneSaid('drunk'), p.asked()], [['lessons', 'cart'], [[1, false]], []]);
});

test('one that is drunk is gone from the bag, one after another, and the scene is told so once', async () => {
  const p = await (await walking()).door();
  p.link.drank(1); p.link.drank(2); p.link.drank(3);                                   // (there are two)
  await pass(200);
  assert.deepEqual([p.sceneSaid('drunk').sort(), p.last().potion.left, p.api.player('p_a').loop.potion.left], [[[1, true], [2, true], [3, false]], 0, 0]);
  assert.deepEqual(p.asked(), ['POST /drinks', 'POST /drinks']);
  assert.deepEqual(p.sceneSaid('loop').map(([x]) => x.potion.left).filter((n, i, all) => n !== all[i - 1]), [2, 1, 0]);        // (never up again in between)
});

test('whatever is lost, one drink is said again by the same id', async () => {
  for (const [name, how] of [['the answer', { after: 'network', times: 3 }], ['nothing came through', { before: 'network', times: 2 }], ['the server is busy', { before: [503, 'server_busy'], times: 2 }]]) {
    const p = await (await walking()).door();
    p.api.rule('POST /drinks', how);
    p.link.drank(1); await pass(400);
    assert.deepEqual([p.sceneSaid('drunk'), p.api.player('p_a').loop.potion.left, new Set(p.api.requests.filter((r) => r.line === 'POST /drinks').map((r) => r.body.id)).size], [[[1, true]], 1, 1], name);
  }
});

test('while a turn is written it does them good at once, and is gone when that is over', async () => {
  const p = await (await walking()).door();
  const turn = p.api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
  p.link.drank(1); await pass();
  assert.deepEqual([p.sceneSaid('drunk'), p.last().potion.left, p.api.player('p_a').loop.potion.left], [[[1, true]], 1, 2]);
  turn.stop(); await pass(200);
  assert.deepEqual([p.sceneSaid('drunk'), p.last().potion.left, p.api.player('p_a').loop.potion.left], [[[1, true]], 1, 1]);
});

test('a new page of the scene hears nothing of what the one before drank', async () => {
  const p = await (await walking()).door();
  const slow = p.api.rule('POST /drinks', { hold: true });
  p.link.drank(1); await pass();
  p.load(); await pass(100);                                                           // (its picture went out, say: numbers begin anew)
  p.link.drank(1); await pass();
  slow.release(); await pass(200);
  assert.deepEqual([p.sceneSaid('drunk'), p.api.player('p_a').loop.potion.left], [[[1, true]], 0]);
  assert.equal(p.asked().length, 2);
});

/** The loop alone, against a server that a test plays: what each request comes to (nothing: it goes through). */
function alone({ left = 2, comes = [] } = {}) {
  let clock = 0;
  const t = { told: [], asked: [], left, signed: true, life: new AbortController(), took: new Set(), rest: structuredClone(LOOP.rest) };
  const me = () => { t.state = { status: 'ready', zone: { id: 'z-1' }, flags: [], loop: { ...structuredClone(LOOP), rest: structuredClone(t.rest), potion: { name: '', left: t.left, heals: 200 } } }; };
  t.me = () => { me(); t.loop.draw(); };
  me();
  const next = async (what, does = () => {}) => { t.asked.push(what); const x = comes.shift(); if (x === undefined || x.takes) does(); if (x) throw Object.assign(new Error('x'), (x.takes ?? x) === 'network' ? { network: true } : { code: x.takes ?? x }); me(); };
  const bridge = { get state() { return t.state; }, drink: (id) => next(id, () => { if (!t.took.has(id)) { t.took.add(id); t.left -= 1; } }), fell: (night) => next(night, () => { if (t.rest?.night === night) t.rest.left = 0; }), learned: (what) => next(what) };
  let ids = 0;
  t.loop = createLoop({ bridge, here: t.here = new Set(), signed: () => t.signed, code: () => 'guard', held: () => 'starter', shown: () => [], tell: (m) => t.told.push(m), signal: t.life.signal, newId: () => `d${ids += 1}`,
    now: () => clock, wait: async (ms) => { clock += ms; t.waits?.(); }, later: (fn, ms) => { t.next = { fn, ms }; return 1; }, forget: () => { t.next = null; } });
  t.drank = async () => { const said = []; await t.loop.drank((ok) => said.push(ok)); return said; };
  t.go = (ms) => { clock += ms; };
  t.last = () => t.told.at(-1);
  return t;
}

test('what the server does not take, or never says, is no drink; and no other is ever asked for in its place', async () => {
  for (const [name, t, said, left] of [
    ['it was gone before the answer was lost', alone({ comes: [{ takes: 'network' }, 'server_busy'] }), [true], 1],
    ['another page has the last', alone({ left: 1, comes: ['no_drink'] }), [false], 1],
    ['none', alone({ left: 0 }), [false], 0],
    ['a fight of the text', alone({ comes: ['in_fight'] }), [false], 2],
    ['no way to the server', alone({ comes: Array(999).fill('network') }), [false], 2],
    ['the turn sold the last', alone({ left: 1, comes: ['turn_in_progress', 'turn_in_progress', 'no_drink'] }), [true], 1]]) {
    assert.deepEqual([await t.drank(), t.left], [said, left], name);
    assert.ok(new Set(t.asked).size <= 1, name);
  }
});

test('the good of a night ends by itself, and as soon as they go down', async () => {
  const t = alone();
  t.loop.draw();
  assert.deepEqual(t.last().rest, { wake: 'guard', left: 37, night: 'n1' });
  t.go(36.5 * 60000); t.next.fn();
  assert.equal(t.last().rest.left, 1);
  t.go(60000); t.next.fn();
  assert.deepEqual([t.last().rest, t.next], [{ wake: 'guard', left: 0, night: 'n1' }, null]);
  const down = alone({ comes: ['turn_in_progress', 'network', { takes: 'network' }] });
  down.loop.draw();
  const over = down.loop.fell();
  assert.equal(down.last().rest.left, 0);                                              // (at once, whatever the server is at)
  await over;
  assert.deepEqual(down.asked, ['n1', 'n1', 'n1', 'n1']);
});

test('they had another night before the server heard that they went down: that one holds', async () => {
  const t = alone({ comes: ['turn_in_progress', 'turn_in_progress'] });
  t.loop.draw();
  t.waits = () => { t.rest = { ...LOOP.rest, left: 60, night: 'n2' }; t.me(); };
  await t.loop.fell();
  t.me();
  assert.deepEqual([t.asked, t.last().rest.left, t.rest.left], [['n1', 'n1', 'n1'], 60, 60]);
  await t.loop.fell();
  assert.deepEqual([t.asked.at(-1), t.last().rest.left], ['n2', 0]);
});

test('what was learned before they signed in goes along with them', async () => {
  const t = alone();
  t.signed = false;
  t.loop.learned('dodge');
  assert.deepEqual([t.last().learned, t.asked], [['dodge'], []]);
  t.signed = null;
  const told = t.told.length;
  t.loop.draw();
  assert.equal(t.told.length, told);                                                   // (who it is is not known yet: what was said holds)
  t.signed = true;
  t.loop.draw(); t.loop.draw(); await pass();
  assert.deepEqual([t.last().learned, t.asked], [['swing', 'dodge'], ['dodge']]);
});

test('the server keeps no more marks: the page goes on as if it did, and that is written down once, with which it was', async () => {
  const lost = [];
  const p = await (await walking({ loop: { ...LOOP, learned: Array.from({ length: 24 }, (_, i) => `n${i}`) } })).door();
  assert.equal(p.last().learned.length, 24);
  const was = console.error; console.error = (...a) => lost.push(a.join(' '));
  try {
    p.link.learned('sat-up'); await pass(200); await p.shell.bridge.locate(); await pass(200);
    p.link.learned('sat-up'); await pass(200);
  } finally { console.error = was; }
  assert.equal(p.last().learned.length, 25);
  assert.deepEqual(p.asked(), ['POST /learned']);
  assert.equal(lost.length, 1); assert.match(lost[0], /\[shell\].*too_many.*sat-up/);
});

test('the two lines of the list are said once to each character, each to whom it is meant for', async () => {
  const [BAG, BACK] = ['兩瓶藥水。標籤上寫：很難喝。', '你的行囊裡多了兩瓶藥水。'];
  const api = playApi({ ids: true });
  const bag = { money: 5, currency: '銅錢', items: [{ name: '回復藥水', count: 2, unit: '瓶', about: '' }] };
  Object.assign(api.signIn('p_a'), { bag, loop: { ...structuredClone(LOOP), learned: ['lessons', 'before'] } });
  const come = async (who = 'p_a', greets = { bag: BAG, back: BACK }) => { const p = await (await open({ api, who, supports: { loop: true }, scenes: list({ greets }), loop: { wait: () => pass(5) } })).door(); await new Promise((r) => { setTimeout(r, 2700); }); await pass(100);
    const opened = async () => { p.$('btn-menu').click(); await pass(); p.$('menu').querySelectorAll('button.row').find((x) => x.textContent.startsWith('背包')).click(); await pass(); return p.$('log').textContent.includes(BAG); };
    return { back: p.told.filter((x) => x === BACK).length, bag: [await opened(), await opened()] }; };
  assert.deepEqual(await come('p_a', {}), { back: 0, bag: [false, false] });                  // (a list that says nothing)
  assert.deepEqual(await come(), { back: 1, bag: [false, false] });
  assert.deepEqual(await come(), { back: 0, bag: [false, false] });
  Object.assign(api.signIn('p_b'), { bag, loop: { ...structuredClone(LOOP), learned: [] } });
  assert.deepEqual(await come('p_b'), { back: 0, bag: [true, false] });
  assert.deepEqual(await come('p_b'), { back: 0, bag: [false, false] });
  assert.deepEqual(api.player('p_b').loop.learned, ['greeted']);
});

test('what others hold is told with the first picture and when it is another, as a code', async () => {
  const said = readPicture(JSON.stringify({ t: 1, p: [['x', 0, 0, 0, 0, 0, 0, 1]], h: { x: '青銅劍', y: 3 } }));
  assert.deepEqual(said.hands, [['x', '青銅劍']]);
  const places = createPlaces({ clock: () => 0 });
  places.hear({ here: [['p1', 0, 0, 0, 0, 0, 0, 1]] });
  assert.equal(places.now()[0].hand, null);
  places.hear({ here: [], gone: [], hands: { p1: 'bronze', p9: 'bronze' } });
  assert.equal(places.now()[0].hand, 'bronze');
});

test('what a scene says is judged, and so is what the list says', () => {
  const read = (m) => readMessage(m, new Set());
  assert.deepEqual([{ type: 'drank', n: 3 }, { type: 'fell', x: 1 }, { type: 'learned', what: 'swing' }].map(read), [{ type: 'drank', n: 3 }, { type: 'fell' }, { type: 'learned', what: 'swing' }]);
  for (const m of [{ type: 'drank' }, { type: 'drank', n: 1.5 }, { type: 'learned', what: '會了' }, { type: 'learned' }]) assert.equal(read(m), null);
  assert.deepEqual([...readScene(list({ wields: WIELDS }), 'one', `${SHELL}/`).wields], [['起始的單手劍', 'starter'], ['青銅劍', 'bronze']]);
  for (const wields of [{ none: '空手' }, { 'a b': '劍' }, { starter: '' }]) assert.throws(() => readScene(list({ wields }), 'one', `${SHELL}/`), /wields/);
});

test('only a hide still to be shown: signal the smith and offer the existing spoken turn first, never send on selection', async () => {
  const { meet, input } = await import('./page.js');
  const show = { item: '野豬皮', label: '把皮給他看', words: '給你看皮' };
  const scenes = list({ npcs: { smith: { name: '老師傅', goods: FLAG.id, show }, guard: { name: '守門人' } } });
  for (const [item, flags, ready] of [['灰狼皮', [], false], ['野豬皮', [FLAG], false], ['野豬皮', [], true]]) {
    const p = await (await walking({ scenes, more: { flags, bag: { money: 1, items: [{ name: item, count: 2 }] } } })).door();
    assert.deepEqual(p.last().canShow ?? [], ready ? ['smith'] : []);
    await meet(p, 'smith');
    const ideas = () => p.$('reply').querySelectorAll('.idea').map(b => b.textContent);
    assert.equal(ideas()[0] === show.label, ready);
    if (!ready) continue;
    await p.press('reply', show.label); await p.press('reply', show.label);
    assert.equal(input(p).value, show.words);
    assert.equal(p.api.posts().length, 0);
    input(p).key('Enter'); await pass(120);
    assert.deepEqual(p.api.posts().map(r => r.body.action), ['我對老師傅說：「給你看皮」']);
  }
});

test('a night at an inn is one press, with its price on it: these words go at once, and what is written stays', async () => {
  const { meet, input } = await import('./page.js');
  const stay = { price: 35, words: '我要住一晚。', done: '住下了。', none: '沒有住到，錢沒有動。' };
  const come = async ({ money = 35, rest = null, who = 'p_a', bag = { money, currency: '柯爾', items: [] }, loop = { ...LOOP, rest } } = {}) => {
    const p = await (await walking({ who, loop, scenes: list({ npcs: { guard: { name: '守門人', stay }, smith: { name: '鐵匠' } } }), more: { bag } })).door();
    await meet(p, 'guard');
    p.ideas = () => p.$('reply').querySelectorAll('.idea');
    p.nights = () => p.ideas().filter((b) => b.textContent.includes('住一晚')).map((b) => [b.textContent, Boolean(b.disabled)]);
    return p;
  };
  const p = await come();
  assert.equal(p.ideas()[0].textContent, '住一晚（35 柯爾）');                                    // (before what the server suggests)
  assert.equal(p.ideas()[0].getAttribute('aria-label'), '住一晚（35 柯爾），點選即送出');
  input(p).write('這附近有狼嗎'); await pass();
  await p.press('reply', '住一晚（35 柯爾）'); await pass(120);
  assert.deepEqual(p.api.posts().map((r) => r.body.action), ['我對守門人說：「我要住一晚。」']);
  assert.equal(p.shell.talk.phase, 'wait');                                                  // (and there is nothing to press twice)
  assert.deepEqual(p.nights(), []);
  const answer = async (q, id, more) => { q.api.commit(id, '守門人點頭。「二樓左邊。」', more); q.api.streams.at(-1).now(); await pass(200); };
  const toast = (q) => q.told.filter((x) => /柯爾|住/.test(x)).join('|');
  await answer(p, 't_1', { trade: { gave: '35 柯爾', got: '' } });
  assert.equal(p.shell.talk.phase, 'compose');
  assert.equal(input(p).value, '這附近有狼嗎');
  assert.equal(toast(p), '交出 35 柯爾。住下了。');                                             // (one of them, not two)
  // Another one is the last of them from now on, also before the server's word of the night is here
  assert.equal(p.ideas().at(-1).textContent, '再住一晚（35 柯爾）');
  assert.ok(p.ideas().length === 1 || !p.ideas()[0].textContent.includes('住一晚'));
  // They pay with words of their own: the same is said. Asked for the price, or something else bought: nothing of a night
  for (const [words, more, said] of [['給我一間房', { trade: { gave: '35 柯爾', got: '' } }, '交出 35 柯爾。住下了。'], ['多少錢', {}, ''], ['來碗湯', { trade: { gave: '5 柯爾', got: '' } }, '交出 5 柯爾。'],
    ['我要住一晚。', {}, '沒有住到，錢沒有動。'], ['我要住一晚。', { no_trade: true }, '沒有住到，錢沒有動。']]) {
    const q = await come();
    input(q).write(words); input(q).key('Enter'); await pass(120);
    await answer(q, 't_1', more);
    assert.equal(toast(q), said, words);
  }
  // The turn came to nothing: the same is said, but not where it may still turn out to count; and not of other words
  for (const [words, code, said] of [['我要住一晚。', 'rule_violation', true], ['我要住一晚。', 'server_restarted', false], ['多少錢', 'rule_violation', false]]) {
    const q = await come();
    input(q).write(words); input(q).key('Enter'); await pass(120);
    q.api.void('t_1', code); q.api.streams.at(-1).now(); await pass(200);
    assert.equal(q.$('foot').textContent.includes(stay.none), said, `${words} ${code}`);
    assert.equal(input(q).value, code === 'server_restarted' ? '' : words);
  }
  // Not enough: it says so, and cannot be pressed
  const poor = await come({ money: 34 });
  assert.deepEqual(poor.nights(), [['住一晚（35 柯爾，還差 1）', true]]);
  // They slept here, and it still does them good: another one is another one
  assert.deepEqual((await come({ rest: LOOP.rest })).nights(), [['再住一晚（35 柯爾）', false]]);
  assert.deepEqual((await come({ rest: { ...LOOP.rest, left: 0 } })).nights(), [['住一晚（35 柯爾）', false]]);
  assert.deepEqual((await come({ rest: { ...LOOP.rest, npc: '別人' } })).nights(), [['住一晚（35 柯爾）', false]]);
  // Nobody signed in, a server that keeps no count, somebody who lets no rooms: as it always was
  assert.deepEqual((await come({ who: null })).nights(), []);
  assert.deepEqual((await come({ loop: null })).nights(), []);
  assert.deepEqual((await come({ bag: null })).nights(), []);
  p.shell.talk.close?.();
  for (const bad of [{ price: 0, words: 'x' }, { price: 3.5, words: 'x' }, { price: 35 }, { price: '35', words: 'x' }, null]) assert.throws(() => readScene(list({ npcs: { guard: { name: '守門人', stay: bad } } }), 'one', `${SHELL}/`), /stay/);
});

test('loop tells only declared booleans of this area and refreshes them with the player', async () => {
  const scenes = list({ wields: WIELDS, loopFlags: { parcelBack: 'parcel', gateOpen: 'gate' } });
  const p = await (await walking({ scenes, more: { flags: [{ zone: 'z-2', id: 'parcel' }, FLAG] } })).door();
  assert.deepEqual(p.last(), { ...TOLD, shown: [], parcelBack: false, gateOpen: false });
  p.api.player('p_a').flags.push({ zone: 'z-1', id: 'parcel' });
  await p.shell.bridge.locate(); await pass();
  assert.equal(p.last().parcelBack, true);
  assert.equal((await (await walking({ scenes, loop: null, more: { flags: [{ zone: 'z-1', id: 'parcel' }] } })).door()).last().parcelBack, true);
  const guest = await (await walking({ scenes, who: null })).door();
  assert.deepEqual(guest.last(), GUEST);
  for (const alias of ['type', 'canShow', 'constructor', 'shown', 'potion'])
    assert.throws(() => readScene(list({ loopFlags: { [alias]: 'x' } }), 'one', SHELL + '/'), { code: 'bad_list' });
});

const restored = (store) => JSON.parse(store.getItem('seed.shell.life.one'))?.value;

test('a confirmed potion survives departure at the last animation frame', async () => {
  const tab = kept(), p = await (await walking({ tab })).door();
  p.link.life(44); p.link.drank(1); await pass(200);
  assert.deepEqual(p.sceneSaid('drunk'), [[1, true]]);
  p.link.life(60, 'heal'); p.link.life(60); await pass();
  assert.equal(restored(tab), 44 + 200 / 615 * 100);
  assert.equal(p.api.player('p_a').loop.potion.left, 1);
  const q = await walking({ tab });
  assert.equal(new URL(q.iframe.getAttribute('src')).searchParams.get('life'), String(44 + 200 / 615 * 100));
  p.shell.dispose(); q.shell.dispose();
});

test('a provisional drink during a turn does not yet grant a large heal', async () => {
  const tab = kept(), p = await (await walking({ tab })).door();
  const turn = p.api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
  p.link.life(44); p.link.drank(1); await pass();
  assert.deepEqual(p.sceneSaid('drunk'), [[1, true]]);
  p.link.life(64, 'heal'); await pass(); assert.equal(restored(tab), 44);
  turn.stop(); await pass(200);
  p.link.life(64, 'heal'); await pass(); assert.equal(restored(tab), 44 + 200 / 615 * 100);
});

test('zero is not a fall notification; real falls allow one wake, even across reload', async () => {
  const tab = kept(), p = await (await walking({ tab })).door();
  p.link.life(44); p.link.life(0); p.link.life(100, 'revive'); await pass();
  assert.equal(restored(tab), 0);
  assert.equal(p.api.count('POST /fell'), 0);
  p.link.fell(); await pass(200);
  assert.equal(p.api.count('POST /fell'), 1);
  const q = await (await walking({ tab, loop: { ...LOOP, rest: null } })).door();
  q.link.life(30, 'revive'); await pass(); assert.equal(restored(tab), 30);
  q.link.life(0); q.link.life(100, 'revive'); await pass(); assert.equal(restored(tab), 0);
  q.link.fell(); q.link.life(100, 'revive'); await pass(); assert.equal(restored(tab), 100);
});

test('a night already in effect at admission is not a new stay', async () => {
  const tab = kept(), p = await (await walking({ tab })).door();
  p.link.life(44); p.link.life(100, 'inn'); await pass(); assert.equal(restored(tab), 44);
  p.api.player('p_a').loop.rest.night = 'n2';
  await p.shell.bridge.locate(); await pass();
  p.link.life(100, 'inn'); await pass(); assert.equal(restored(tab), 100);
  p.link.life(44); p.link.life(100, 'inn'); await pass(); assert.equal(restored(tab), 44);
});

for (const mode of ['legacy', 'fell-first', 'no-loop', 'zero-first']) {
  test('wake survives reload: ' + mode, async () => {
    const tab = kept(), supports = { loop: mode !== 'no-loop' };
    if (mode === 'legacy') tab.setItem('seed.shell.life.one', JSON.stringify({ who: 'p_a', value: 0 }));
    const p = await (await walking({ tab, supports })).door();
    if (mode !== 'legacy') {
      p.link.life(44);
      if (mode === 'fell-first') p.link.fell();
      p.link.life(0);
      if (mode === 'zero-first') p.link.fell();
    }
    p.link.life(30, 'revive'); await pass();
    const q = await walking({ tab, supports });
    const params = new URL(q.iframe.getAttribute('src')).searchParams;
    assert.deepEqual([params.get('life'), params.get('down')], ['30', null]);
    if (supports.loop) {
      await q.door(); q.link.life(0); q.link.life(100, 'revive'); await pass();
      assert.equal(restored(tab), 0);
    }
  });
}

for (const mode of ['once', 'hurt', 'lower', 'refused', 'new-frame', 'revived']) {
  test('provisional drink settles in order: ' + mode, async () => {
    const tab = kept(), p = await (await walking({ tab })).door();
    const turn = p.api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
    p.link.life(95); p.link.drank(1); await pass();
    assert.deepEqual(p.sceneSaid('drunk'), [[1, true]]);
    p.link.life(100, 'heal'); await pass();
    assert.equal(restored(tab), 95);
    if (mode === 'hurt') p.link.life(98);
    if (mode === 'lower') p.link.life(75);
    if (mode === 'revived') { p.link.life(0); p.link.fell(); p.link.life(30, 'revive'); }
    if (mode === 'new-frame') { p.load(); await pass(100); }
    if (mode === 'refused') p.api.rule('POST /drinks', { before: [400, 'no_potion'] });
    await pass(); turn.stop(); await pass(200);
    assert.equal(p.api.player('p_a').loop.potion.left, mode === 'refused' ? 2 : 1);
    assert.deepEqual(p.sceneSaid('drunk'), mode === 'new-frame' ? [] : [[1, true]]);
    if (mode === 'revived') { assert.equal(restored(tab), 30); p.link.life(60, 'heal'); await pass(); }
    const q = await walking({ tab });
    const expected = { revived: 60, once: 100, hurt: 98, lower: 75, refused: 95, 'new-frame': 95 };
    assert.equal(new URL(q.iframe.getAttribute('src')).searchParams.get('life'), String(expected[mode]));
  });
}

test('natural healing after a provisional potion survives confirmation and reload', async () => {
  const tab = kept(), p = await (await walking({ tab })).door();
  const turn = p.api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
  p.link.life(40); p.link.drank(1); await pass();
  assert.deepEqual(p.sceneSaid('drunk'), [[1, true]]);
  const healed = 40 + 200 / 615 * 100;
  p.link.life(healed, 'heal'); p.link.life(healed + 1, 'heal'); await pass();
  assert.equal(restored(tab), 40);
  turn.stop(); await pass(200);
  assert.equal(p.api.player('p_a').loop.potion.left, 1);
  const q = await walking({ tab });
  assert.equal(new URL(q.iframe.getAttribute('src')).searchParams.get('life'), String(healed + 1));
});

test('healing beyond the receipt still counts, even after a provisional answer', async () => {
  for (const provisional of [false, true]) {
    const p = await (await walking()).door();
    const busy = provisional && p.api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
    p.link.life(44); p.link.drank(1); await pass(160);
    p.link.life(77, 'heal'); await pass();
    if (busy) busy.stop();
    await pass(200);
    p.link.life(81, 'heal'); await pass();
    assert.equal(JSON.parse(p.window.sessionStorage.getItem('seed.shell.life.one')).value, 81);
    p.shell.dispose();
  }
});

test('R7: a missing check header and a failed bag read cannot undo a confirmed drink', async () => {
  const p = await (await walking()).door();
  p.api.unchecked = true;
  p.api.rule('GET /me', { before: [503, 'server_busy'] });
  p.link.drank(1); await pass(320);
  assert.deepEqual([p.sceneSaid('drunk'), p.last().potion.left, p.api.count('POST /drinks')], [[[1, true]], 1, 1]);
});

test('confirmed drinks survive reload at both rounded endpoints', async () => {
  for (const early of [false, true]) for (const [hp, heals] of [[260, 100], [452, 80]]) {
    const tab = kept(), loop = structuredClone(LOOP);
    loop.potion.heals = heals;
    const p = await (await walking({ tab, loop })).door();
    const busy = early && p.api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
    p.link.life(Math.round(hp / 615 * 100)); p.link.drank(1); await pass(160);
    const end = Math.round((hp + heals) / 615 * 100);
    p.link.life(end, 'heal'); await pass();
    if (busy) busy.stop();
    await pass(200);
    assert.equal(p.api.player('p_a').loop.potion.left, 1);
    const q = await walking({ tab });
    const receipt = Math.round(hp / 615 * 100) + heals / 615 * 100;
    assert.equal(new URL(q.iframe.getAttribute('src')).searchParams.get('life'), String(Math.max(end, receipt)));
    p.shell.dispose(); q.shell.dispose();
  }
});

test('even the last point of provisional healing waits for a confirmed bottle', async () => {
  const tab = kept(), p = await (await walking({ tab })).door();
  const busy = p.api.rule('POST /drinks', { before: [409, 'turn_in_progress'], times: Infinity });
  p.link.life(99); p.link.drank(1); await pass();
  p.link.life(100, 'heal'); await pass();
  p.api.rule('POST /drinks', { before: [409, 'no_drink'] });
  busy.stop(); await pass(200);
  assert.equal(p.api.player('p_a').loop.potion.left, 2);
  assert.equal(restored(tab), 99);
  p.shell.dispose();
});

test('the confirmed bottle restores life even without a scene update', async () => {
  const tab = kept(), p = await (await walking({ tab })).door();
  p.link.life(44); p.link.drank(1); await pass(200);
  assert.equal(restored(tab), 44 + 200 / 615 * 100);
  p.shell.dispose();
});

test('the drink receipt overrides a stale potion listing', async () => {
  const tab = kept(), api = playApi({ ids: true });
  api.signIn('p_a').loop = structuredClone(LOOP);
  const fetch = api.fetch;
  api.fetch = async (...args) => {
    const response = await fetch(...args);
    if (String(args[0]).endsWith('/drinks')) response.headers.set('X-Seed-Heals', '80');
    return response;
  };
  const p = await open({ api, tab, supports: { loop: true } });
  await p.door();
  p.link.life(44); p.link.drank(1); await pass(200);
  assert.equal(restored(tab), 44 + 80 / 615 * 100);
  p.shell.dispose();
});
