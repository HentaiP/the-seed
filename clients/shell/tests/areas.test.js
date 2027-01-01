// A scene that one walks through several zones of: the character goes along, what was said stays with whom it was said to, and
// a scene that says anything it likes brings about no more than a move between its own zones.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { event } from '../../web/tests/mini-dom.js';
import { readScene, scenesByZone } from '../src/scenes.js';
import { SCENES, SHELL, input, list, meet, open, pass, say } from './page.js';

const PAGE = `${SHELL}/clients/shell/?scene=one`;
const AREAS = {
  quay: { zone: 'z-1', place: '舊碼頭', query: 'part=quay', npcs: { guard: { name: '守門人' }, smith: { name: '鐵匠' } } },
  mill: { zone: 'z-2', place: '磨坊', query: 'part=mill', npcs: { miller: { name: '磨坊主' } } },
  hill: { zone: 'z-3', place: '山丘', npcs: { shepherd: { name: '牧人' } } },
};
const scenes = (more = {}) => { const all = list({ areas: AREAS, ...more }); for (const k of ['zone', 'place', 'npcs']) delete all.scenes.one[k]; return all; };
const world = () => playApi({ ids: true, zones: { 'z-1': '廣場', 'z-2': '小徑', 'z-3': '高地' } });
/** In the scene, with a clock for the moves: `p.timers` are the waits of walk.js, `p.time` its hour. */
async function inside({ door = true, supports = {}, ...more } = {}) {
  const timers = [];
  const time = { now: 0 };
  const p = await open({ api: world(), scenes: scenes(), supports: { areas: true, ...supports }, npcs: ['guard', 'smith', 'miller', 'shepherd'],
    walk: { now: () => time.now, after: (fn, ms) => { timers.push([fn, ms]); return timers.length; } }, ...more });
  Object.assign(p, { timers, time, moves: () => p.api.requests.filter((r) => r.line === 'POST /travel').map((r) => [r.body.zone_id, r.status]), present: () => p.sceneSaid('present').at(-1)?.[0] });
  if (door) { p.link.area('quay'); await p.door(); }
  return p;
}
const go = async (p, area) => { p.link.area(area); await pass(200); };
const where = (p) => p.api.player('p_a').zone;
const answer = async (p, text = '好。') => { const { turnId } = p.api.streams.at(-1); p.api.commit(turnId, text); p.api.streams.at(-1).now(); await pass(300); };

test('the list: each zone and each character is in one area; the address of an area is the same files', () => {
  const read = (more) => readScene(scenes(more), 'one', PAGE);
  const s = read();
  assert.deepEqual([...s.areas.keys()], ['quay', 'mill', 'hill']);
  assert.deepEqual([s.zone, s.place, s.src], ['z-1', '舊碼頭', `${SCENES}/one/?part=quay&shell=${encodeURIComponent(SHELL)}`]);
  s.area = s.areas.get('hill');
  assert.deepEqual([s.zone, s.place, s.area.npcs, s.area.src], ['z-3', '山丘', ['shepherd'], `${SCENES}/one/?shell=${encodeURIComponent(SHELL)}`]);
  assert.equal(s.src, `${SCENES}/one/?part=quay&shell=${encodeURIComponent(SHELL)}`);                // (what says which version it is does not change)
  const { quay, mill } = AREAS;
  for (const areas of [{}, [], null, 'quay', { quay: null }, { quay: { npcs: {} } }, { 'a b': quay }, { quay, mill: { ...mill, zone: 'z-1' } }, { quay, mill: { ...mill, npcs: { guard: { name: '別人' } } } },
    { quay, mill: { ...mill, npcs: { other: { name: '守門人' } } } }, { quay: { ...quay, query: '#x' } }, { quay: { ...quay, query: '../x' } }, { quay: { ...quay, query: 7 } }, Object.fromEntries(Array.from({ length: 33 }, (_, i) => [`a${i}`, { zone: `z${i}` }]))]) {
    assert.throws(() => read({ areas }), { code: 'bad_list' }, JSON.stringify(areas));
  }
  assert.equal(new URL(readScene(scenes({ areas: { quay: { ...quay, query: 'shell=https%3A' } } }) && scenes({ areas: { quay: { ...quay, query: 'shell=other&shell=more' } } }), 'one', PAGE).src).searchParams.getAll('shell').join(), SHELL);
  // One without areas is what it was
  const plain = readScene(list(), 'one', PAGE);
  assert.deepEqual([[...plain.areas.keys()], plain.zone, plain.place, plain.area.npcs], [[null], 'z-1', '舊碼頭', ['guard', 'smith']]);
});

test('?soundlog of the page goes along to the scene, in every area; without it nothing does', () => {
  const read = (more) => [...readScene(scenes(), 'one', PAGE + more).areas.values()].map((a) => new URL(a.src).searchParams.has('soundlog'));
  assert.deepEqual(read(`${PAGE.includes('?') ? '&' : '?'}soundlog`), [true, true, true]);
  assert.deepEqual(read(''), [false, false, false]);
});

test('which scene shows a zone, for the ways that lead there', () => {
  const all = scenes(); all.scenes.two = { zone: 'z-9' }; all.scenes.shut = { zone: 'z-8', closed: true }; all.scenes['a b'] = { zone: 'z-7' };
  assert.deepEqual([...scenesByZone(all)], [['z-1', '?scene=one&area=quay'], ['z-2', '?scene=one&area=mill'], ['z-3', '?scene=one&area=hill'], ['z-9', '?scene=two']]);
  assert.equal(scenesByZone(null).size, 0);
});

test('into the next zone: the character goes along by itself, and the people there can be talked to, in that zone', async () => {
  const p = await inside();
  assert.equal(p.present(), 'guard,smith'); assert.equal(p.link.follows, true);
  await go(p, 'mill');
  assert.deepEqual([p.moves(), where(p), p.present()], [[['z-2', 200]], 'z-2', 'miller']);
  assert.ok(p.$('door').hidden, 'nothing is asked');
  await meet(p, 'miller');
  assert.equal(p.$('who').textContent, '磨坊主');
  await say(p, '在嗎');
  assert.deepEqual([p.api.posts().length, p.api.posts()[0].body.zone], [1, 'z-2']);
  p.press('talk', '離開'); await pass();
  p.$('btn-menu').click(); await pass();
  assert.match(p.$('menu').textContent, /磨坊/);
});

test('whom the scene names has to be of the zone the player is in', async () => {
  const p = await inside();
  p.link.near('miller'); await pass(); assert.ok(p.$('cue').hidden);
  p.link.near('guard'); await pass(); assert.ok(!p.$('cue').hidden);
  await go(p, 'mill');
  p.link.near('guard'); await pass(); assert.ok(p.$('cue').hidden); assert.equal(p.link.meet('guard'), false);
});

test('a scene says anything: what is no area of its own is nothing, and the same again asks for nothing', async () => {
  const p = await inside();
  for (const at of ['z-2', 'nowhere', '__proto__', 'constructor', '', 7, null, { at: 'mill' }]) p.link.area(at);
  await go(p, 'quay');
  assert.deepEqual([p.moves(), where(p)], [[], 'z-1']);
});

test('to and fro without end: so many moves in a minute, and some are left for the player; it ends where they are', async () => {
  const p = await inside();
  for (let i = 0; i < 40; i += 1) { p.link.area(i % 2 ? 'quay' : 'mill'); await pass(); }
  await go(p, 'mill');
  const { length } = p.moves();
  assert.ok(length <= 8 && length > 1, `${length} moves`);
  assert.equal(p.timers.length, 1);
  p.time.now += p.timers[0][1]; p.timers[0][0](); await pass(200);
  assert.equal(where(p), 'z-2');
});

test('back again before the answer came: nobody is left behind in the other zone', async () => {
  const p = await inside();
  const held = p.api.rule('POST /travel', { hold: true });
  await go(p, 'mill'); await go(p, 'quay');
  assert.equal(p.moves().length, 1, 'one at a time');
  held.stop(); await pass(300);
  assert.deepEqual([p.moves().map(([z]) => z), where(p), p.present()], [['z-2', 'z-1'], 'z-1', 'guard,smith']);
});

test('back again before anything was sent: nothing is', async () => {
  const p = await inside();
  await meet(p); await say(p, '在嗎'); await p.press('talk', '離開');
  await go(p, 'mill'); await go(p, 'quay');                    // (their turn is still under way: no move before it is over)
  await answer(p);
  assert.deepEqual([p.moves(), where(p)], [[], 'z-1']);
});

test('words written on the way are not sent, stay, and go once the character is there', async () => {
  const p = await inside();
  const held = p.api.rule('POST /travel', { hold: true });
  await go(p, 'mill'); await meet(p, 'miller');
  input(p).write('有麵粉嗎'); await pass();
  assert.match(p.$('foot').textContent, /換區後再送出/);
  input(p).key('Enter'); await pass(120);
  assert.deepEqual([p.api.posts().length, input(p).value, p.$('door').hidden], [0, '有麵粉嗎', true]);
  held.stop(); await pass(300);
  assert.doesNotMatch(p.$('foot').textContent, /換區後再送出/);
  input(p).key('Enter'); await pass(120);
  assert.deepEqual(p.api.posts().map((r) => r.body.zone), ['z-2']);
});

test('a turn under way: the character goes once it is over; its answer, and a draft, wait with whom they are of', async () => {
  const p = await inside();
  await meet(p, 'smith'); input(p).write('等一下再說'); await p.press('talk', '離開');
  await meet(p); await say(p, '門開著嗎'); await p.press('talk', '離開');
  await go(p, 'mill');
  assert.deepEqual([p.moves(), p.present()], [[], 'miller']);
  await meet(p, 'miller'); assert.match(p.$('foot').textContent, /等守門人回覆中/); await p.press('talk', '離開');
  await answer(p, '守門人：「開著。」');
  assert.deepEqual([p.moves(), where(p)], [[['z-2', 200]], 'z-2']);
  assert.ok(p.told.includes('守門人想好了'));
  await go(p, 'quay');
  p.link.near('guard'); await pass(); assert.match(p.$('cue').textContent, /聽守門人說/);
  await meet(p); await pass(200); assert.match(p.$('line').textContent, /開著/); await p.press('talk', '離開');
  await meet(p, 'smith'); assert.equal(input(p).value, '等一下再說');
});

test('a busy turn without an id: read the place and wait before moving again', async () => {
  const p = await inside();
  const reads = p.api.count('GET /me');
  p.api.rule('POST /travel', { before: [409, 'turn_in_progress'] });
  await go(p, 'mill');
  assert.deepEqual(p.moves(), [['z-2', 409]]);
  assert.ok(p.api.count('GET /me') > reads);
  assert.deepEqual(p.timers.map(([, ms]) => ms), [5000]);
  p.timers[0][0](); await pass(200);
  assert.deepEqual([where(p), p.moves().length], ['z-2', 2]);
});

test('the server has no time for it (too many moves): after as long as it says, once', async () => {
  const p = await inside();
  p.api.rule('POST /travel', { before: [429, 'rate_limited', { retry_after: 7 }] });
  await go(p, 'mill');
  assert.deepEqual([where(p), p.timers.map(([, ms]) => ms)], ['z-1', [7000]]);
  await go(p, 'mill'); assert.equal(p.moves().length, 1);
  p.timers[0][0](); await pass(200);
  assert.deepEqual([where(p), p.moves().length, p.present()], ['z-2', 2, 'miller']);
});

test('the line is cut on the way: it is asked again, and it ends where the player is', async () => {
  const p = await inside();
  p.api.rule('POST /travel', { after: 'network' });            // (it went through: only the answer is lost)
  await go(p, 'mill');
  assert.equal(where(p), 'z-2');
  for (const [fn] of p.timers) fn();
  await pass(300);
  assert.deepEqual([where(p), p.shell.walk.along], ['z-2', false]);
});

test('another window takes them away after the look and before the move arrives: the server is told where the move begins, and they stay', async () => {
  const p = await inside({ api: playApi({ ids: true, zones: { 'z-1': '廣場', 'z-2': '小徑', 'z-3': '高地', 'z-9': '遠方' } }) });
  p.api.rule('POST /travel', { before: [503, 'server_busy', { retry_after: 1 }] });
  await go(p, 'mill');
  assert.equal(p.timers.length, 1);
  p.api.rule('POST /travel', { first: () => Object.assign(p.api.player('p_a'), { zone: 'z-9', version: 9 }) });      // (the look said z-1)
  p.timers[0][0](); await pass(400);
  assert.deepEqual([where(p), p.api.requests.filter((r) => r.line === 'POST /travel').map((r) => [r.body.zone_id, r.body.from_zone, r.status])], ['z-9', [['z-2', 'z-1', 503], ['z-2', 'z-1', 409]]]);
  assert.equal(p.timers.length, 1, 'and it is not tried again');
  await meet(p, 'miller'); await say(p, '在嗎');
  assert.match(p.$('door').textContent, /目前在「遠方」/);                       // the player is asked
});

test('a server of before takes no word of where a move begins, and is sent none', async () => {
  const api = world(); api.accepts = ['turn_zone', 'consent_version'];
  const p = await inside({ api });
  await go(p, 'mill');
  assert.deepEqual([where(p), p.api.requests.filter((r) => r.line === 'POST /travel').map((r) => r.body)], ['z-2', [{ zone_id: 'z-2' }]]);
});

test('nobody is signed in: they walk everywhere, nothing is asked of the server, and after a sign-in the character is not moved unasked', async () => {
  const p = await inside({ who: null });
  await go(p, 'mill');
  assert.deepEqual([p.moves(), p.present()], [[], 'miller']);
  await meet(p, 'miller'); await say(p, '在嗎');
  assert.match(p.$('reply').textContent, /Discord 登入/);
  p.api.signIn('p_a'); p.press('reply', 'Discord 登入'); p.looked?.(); p.window.dispatchEvent({ type: 'focus' }); await p.shell.bridge.connect(); await pass(300);
  assert.deepEqual([p.moves(), where(p)], [[], 'z-1']);
  assert.match(p.$('door').textContent, /直達磨坊|前往磨坊/);
  await p.press('door', p.$('door').textContent.includes('直達') ? '直達磨坊' : '前往磨坊'); await pass(300);
  assert.equal(where(p), 'z-2');
});

test('the server does not let them in: nobody can be talked to there, it is said once, and back it is as before', async () => {
  const api = world(); api.shut.add('z-2');
  const p = await inside({ api });
  await go(p, 'mill'); await go(p, 'mill');
  assert.deepEqual([p.moves(), where(p), p.present()], [[], 'z-1', '']);
  assert.equal(p.told.filter((x) => x === '還不能跟這裡的人說話。').length, 1);
  p.link.near('miller'); await pass(); assert.ok(p.$('cue').hidden);
  await go(p, 'quay'); assert.equal(p.present(), 'guard,smith');
  // It says so only when it is asked: the same
  api.shut.clear(); await p.shell.bridge.connect(); await pass(200); api.shut.add('z-2');
  p.api.rule('POST /travel', { before: [422, 'invalid_destination'] });
  await go(p, 'mill'); assert.equal(p.present(), '');
});

test('in a fight they are kept where it is: that is said once, nothing is tried again, and back there it goes on', async () => {
  const p = await inside();
  p.api.rule('POST /travel', { before: [409, 'in_fight'] });
  await go(p, 'mill'); await go(p, 'mill');
  assert.deepEqual([p.moves(), where(p), p.timers.length, p.shell.walk.along], [[['z-2', 409]], 'z-1', 0, false]);
  assert.equal(p.told.filter((x) => x === '戰鬥還沒結束。走回去打完，或逃跑。').length, 1);
  await go(p, 'quay'); assert.deepEqual([p.present(), p.moves().length], ['guard,smith', 1]);
  p.api.rule('POST /travel', { before: [409, 'in_fight'] });
  await go(p, 'mill'); await meet(p, 'miller'); await say(p, '在嗎');
  assert.match(p.$('door').textContent, /目前在「廣場」/);                       // (the words are kept, and the player is asked)
  assert.deepEqual([p.api.posts().length, where(p)], [0, 'z-1']);
});

test('their character was elsewhere (another device moved it): it is not pulled along, and asked before it is moved', async () => {
  const p = await inside();
  Object.assign(p.api.player('p_a'), { zone: 'z-3', version: 9 }); await p.shell.bridge.connect(); await pass(200);
  await go(p, 'mill');
  assert.deepEqual([p.moves(), where(p)], [[], 'z-3']);
  await meet(p, 'miller'); await say(p, '在嗎');
  assert.match(p.$('door').textContent, /目前在「高地」/);
});

test('something of ours is open: what the scene says of the zone waits until the player walks again', async () => {
  const p = await inside();
  for (const [there, away] of [[() => meet(p), () => p.press('talk', '離開')], [async () => { p.$('btn-menu').click(); await pass(); }, async () => { p.$('ground').click(); await pass(); }]]) {
    await there(); await go(p, 'mill');
    assert.equal(p.moves().length, 0);
    await go(p, 'quay'); await away(); await pass(200);
    assert.equal(p.moves().length, 0, 'the last word counts');
  }
  await meet(p); await go(p, 'mill'); await p.press('talk', '離開'); await pass(200);
  assert.equal(where(p), 'z-2');
});

test('before the door the scene moves nobody', async () => {
  const p = await inside({ door: false });
  await go(p, 'mill');
  assert.deepEqual([p.moves(), where(p)], [[], 'z-1']);
});

test('one comes back: the scene begins where the character is; the address may say another; a sign-in has one address', async () => {
  const api = world(); api.signIn('p_a'); api.player('p_a').zone = 'z-2';
  const p = await inside({ api, door: false });
  assert.match(p.iframe.getAttribute('src'), /part=mill/); assert.match(p.$('door').textContent, /磨坊/);
  p.load(); p.link.area('mill'); await pass(100); await p.door();
  assert.deepEqual([p.moves(), p.present()], [[], 'miller']);
  const there = world(); there.signIn('p_a'); there.player('p_a').zone = 'z-2';
  const q = await inside({ api: there, door: false, page: `${PAGE}&area=quay` });
  assert.match(q.iframe.getAttribute('src'), /part=quay/);
  const s = await inside({ who: null, popup: false, door: false, page: `${PAGE}&area=mill`, scenes: scenes({ signInHere: true }) });
  await s.press('door', 'Discord 登入');
  assert.deepEqual(s.went, [`/play/v1/auth/login?return_to=${encodeURIComponent('/clients/shell/?scene=one')}`]);
  const r = await inside({ door: false, page: `${PAGE}&area=nowhere` });
  assert.match(r.iframe.getAttribute('src'), /part=quay/);
});

test('another player at the page: their character was not with the one before, and begins where it is', async () => {
  const p = await inside();
  const held = p.api.rule('POST /travel', { hold: true });
  await go(p, 'mill');
  p.api.signIn('p_b'); p.api.player('p_b').zone = 'z-3'; await p.shell.bridge.connect(); held.stop(); await pass(400);
  assert.equal(p.api.requests.filter((r) => r.line === 'POST /travel' && r.player === 'p_b').length, 0);
  assert.equal(p.api.player('p_b').zone, 'z-3');
  assert.equal(p.shell.scene.area.code, 'hill');
});

test('another player, whose character is in no zone of the scene: it is not taken along in place of the one before', async () => {
  const p = await inside({ api: playApi({ ids: true, zones: { 'z-1': '廣場', 'z-2': '小徑', 'z-3': '高地', 'z-9': '遠方' } }) });
  const held = p.api.rule('POST /travel', { hold: true });
  await go(p, 'mill');
  p.api.signIn('p_b'); p.api.player('p_b').zone = 'z-9'; await p.shell.bridge.connect(); held.stop(); await pass(400);
  p.load(); await pass(100); await p.press('door', '先逛逛'); for (const [fn] of p.timers) fn(); await pass(300);
  assert.equal(p.api.player('p_b').zone, 'z-9');
  assert.equal(p.api.requests.filter((r) => r.line === 'POST /travel' && r.player === 'p_b').length, 0);
});

test('the next zone is another page of the scene: it says where it is before it is listened to, and is heard', async () => {
  const p = await inside();
  p.load(); p.link.area('mill'); await pass(300);
  assert.deepEqual([where(p), p.present()], ['z-2', 'miller']);
});

test('a scene of one zone hears and does what it did; one of before in a list with areas has the people of where it begins', async () => {
  const p = await inside({ scenes: list(), door: false });
  p.link.area('mill'); await p.door();
  assert.deepEqual([p.link.follows, p.present(), p.moves()], [false, 'guard,smith', []]);
  assert.ok(!('tells' in p.toScene[0].data));
  const q = await inside({ supports: { areas: false }, door: false }); await q.door();
  assert.deepEqual([q.link.follows, q.present()], [false, 'guard,smith']);
});

test('which third of the hour it is goes with the hour, where the server says it; on the way the hour stays', async () => {
  const api = world(); Object.assign(api.hours, { 'z-1': { period: 'evening', weather: 'rain', part: 1 }, 'z-2': { period: 'evening', weather: 'rain', part: 7 } });
  const p = await inside({ api }); await pass(200);
  assert.deepEqual(p.sceneSaid('time').at(-1), ['evening', 'rain', 1]);
  const { length } = p.sceneSaid('time');
  const held = p.api.rule('POST /travel', { hold: true });
  await go(p, 'mill'); assert.equal(p.sceneSaid('time').length, length);
  held.stop(); await pass(300);
  assert.deepEqual(p.sceneSaid('time').at(-1), ['evening', 'rain'], 'what is no third is not said');
});

/** Their character is taken to a zone in another window: the server knows, this page not yet. */
const elsewhere = (p, zone) => { const a = p.api.player('p_a'); a.zone = zone; a.version += 1; };
test('taken somewhere else meanwhile, in another window: a move that is tried again does not fetch them back; the player is asked', async () => {
  const p = await inside({ api: playApi({ ids: true, zones: { 'z-1': '廣場', 'z-2': '小徑', 'z-3': '高地', 'z-9': '遠方' } }) });
  p.api.rule('POST /travel', { before: [503, 'server_busy', {}] });
  await go(p, 'mill');
  assert.deepEqual([p.moves().length, p.timers.length, where(p)], [1, 1, 'z-1']);
  elsewhere(p, 'z-9');
  p.timers[0][0](); await pass(300);                          // the wait is over
  assert.deepEqual([p.moves().length, where(p)], [1, 'z-9'], 'nothing is sent');
  await meet(p, 'miller'); await say(p, '有麵粉嗎');
  assert.equal(p.api.posts().length, 0);
  assert.ok(!p.$('door').hidden, 'asked, as whoever has their character elsewhere');
  assert.equal(where(p), 'z-9');
});

test('the wait is over and nobody says where they are: nothing is sent, and it is asked again later', async () => {
  const p = await inside();
  p.api.rule('POST /travel', { before: [503, 'server_busy', {}] });
  await go(p, 'mill');
  p.api.rule('GET /me', { before: [503, 'server_busy', {}] });
  p.timers[0][0](); await pass(300);
  assert.deepEqual([p.moves().length, p.timers.length], [1, 2]);
  p.timers[1][0](); await pass(300);
  assert.deepEqual([p.moves().length, where(p)], [2, 'z-2']);
});

test('back again while the move is under way: nothing can be sent until it is over, and then it goes', async () => {
  for (const silent of [false, true]) {
    const p = await inside();
    if (silent) p.api.rule(/^GET \/(npcs|world)/, { before: [503, 'server_busy', {}], times: 99 });           // (then nothing else tells the page that something changed)
    const held = p.api.rule('POST /travel', { hold: true });
    await go(p, 'mill'); await go(p, 'quay');                    // (where the server still has them)
    await meet(p); input(p).write('門開著嗎'); await pass();
    assert.match(p.$('foot').textContent, /換區後再送出/);
    input(p).key('Enter'); await pass(120);
    assert.deepEqual([p.api.posts().length, input(p).value], [0, '門開著嗎']);
    held.stop(); await pass(400);
    assert.equal(where(p), 'z-1');
    assert.doesNotMatch(p.$('foot').textContent, /換區中|換區後再送出|已結束/, 'it is said by itself that it is over');
    input(p).key('Enter'); await pass(150);
    assert.deepEqual(p.api.posts().map((r) => r.body.zone), ['z-1']);
    p.shell.dispose();
  }
});

test('beaten in the next zone while the character still waits for an answer behind: asked for once it is there, in that zone; not when they went back', async () => {
  const FOES = { quay: { ...AREAS.quay }, mill: { ...AREAS.mill, foes: { boar: '山豬' } }, hill: AREAS.hill };
  const all = scenes({ areas: FOES });
  const hunts = [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 2 }];
  for (const goesBack of [false, true]) {
    const api = world(); Object.assign(api.signIn('p_a'), { hunts: structuredClone(hunts) });
    const p = await inside({ api, scenes: all, supports: { hunts: true }, hunts: { wait: () => pass(5) } });
    const asked = () => p.api.requests.map((r) => r.line).filter((line) => line.includes('/hunts'));
    await meet(p, 'guard'); await say(p, '門開著嗎？'); p.shell.talk.close(); await pass();
    await go(p, 'mill');
    assert.equal(where(p), 'z-1');
    p.link.hunt('boar'); p.link.beaten('boar'); await pass(200);
    assert.deepEqual(asked(), []);
    if (goesBack) await go(p, 'quay');
    await answer(p); await pass(300);
    assert.equal(where(p), goesBack ? 'z-1' : 'z-2');
    assert.equal(asked().filter((line) => line.endsWith('/won')).length, goesBack ? 0 : 1, String(goesBack));
  }
});

for (const status of [409, 503]) test(`a ${status} retry never follows from a third zone reached in another window`, async () => {
  const p = await inside();
  const away = () => Object.assign(p.api.player('p_a'), { zone: 'z-3', version: 9 });
  p.api.rule('POST /travel', status === 503 ? { before: [503, 'server_busy'] } : { first: away });
  await go(p, 'mill');
  if (status === 503) away();
  p.timers[0]?.[0](); await pass(400);
  assert.deepEqual([p.moves(), where(p), p.shell.walk.along], [[['z-2', status]], 'z-3', false]);
});

for (const issue of ['failed', 'slow', 'silent']) test(`a new area page can be retried when loading is ${issue}`, async () => {
  const p = await inside({ door: false, supports: { progress: true }, stallMs: 45000 });
  p.link.area('quay'); p.link.progress(1); await pass(); await p.door();
  p.load(); await go(p, 'mill');
  if (issue !== 'silent') { p.link.progress(0.3); await pass(); }
  if (issue === 'failed') p.link.failed();
  else for (const [ms, run] of p.held.splice(0)) if (ms === 45000) run();
  await pass();
  assert.equal(p.$('door').dataset.code, issue === 'failed' ? 'failed' : 'slow');
  await p.press('door', '重試');
  p.load(); await go(p, 'mill'); p.link.progress(1); await pass(160);
  assert.equal(p.shell.door.open, false);
});

test('a single named area signs in at the canonical scene address', async () => {
  const one = scenes({ areas: { quay: AREAS.quay }, signInHere: true });
  const p = await inside({ who: null, popup: false, door: false, page: `${PAGE}&area=quay`, scenes: one });
  await p.press('door', 'Discord 登入');
  assert.deepEqual(p.went, [`/play/v1/auth/login?return_to=${encodeURIComponent('/clients/shell/?scene=one')}`]);
});

test('a link to a single named area needs no area query', () => {
  assert.equal(scenesByZone(scenes({ areas: { quay: AREAS.quay } })).get('z-1'), '?scene=one');
});

for (const page of ['loading', 'loaded', 'next area']) test(`waiting for a handshake offers retry again: ${page}`, async () => {
  const next = page === 'next area';
  const p = await inside({ kit: next, door: next, frame: { now: () => 0 } });
  const load = () => p.iframe.dispatchEvent(event('load'));
  if (next) { load(); await go(p, 'mill'); }
  if (page !== 'loading') load();
  const overdue = async () => {
    for (const [ms, run] of p.held.splice(0)) if (ms === 9998 || ms === 9999) run();
    await pass();
  };
  const code = page === 'loading' ? 'slow' : 'lost';
  await overdue();
  assert.equal(p.$('door').dataset.code, code);
  assert.equal(p.shell.link.connected, false);
  await p.press('door', '繼續等');
  assert.notEqual(p.shell.door.view, 'trouble');
  await overdue();
  assert.equal(p.shell.door.view, 'trouble');
  assert.equal(p.$('door').dataset.code, code);
  await p.press('door', '繼續等');
  p.load(); await pass();
  await overdue();
  assert.equal(p.shell.link.connected, true);
  assert.notEqual(p.shell.door.view, 'trouble');
});

test('a kill on the way back waits for both crossings before claiming its reward', async () => {
  const api = world();
  const a = api.signIn('p_a');
  Object.assign(a, { huntsIn: 'z-1', hunts: [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 2 }] });
  const areas = { ...AREAS, quay: { ...AREAS.quay, foes: { boar: '山豬' } } };
  const p = await inside({ api, scenes: scenes({ areas }), supports: { hunts: true }, hunts: { wait: () => pass(5) } });
  const move = api.rule('POST /travel', { hold: true });
  await go(p, 'mill'); await go(p, 'quay');
  assert.equal(where(p), 'z-2');
  p.link.hunt('boar'); await pass(200);
  p.link.beaten('boar'); await pass(200);
  move.release(); await pass(300);
  await p.shell.bridge.connect(); await pass(300);
  assert.equal(where(p), 'z-1');
  assert.equal(a.hunts[0].left, 1);
  assert.deepEqual(api.requests.filter((r) => r.line.startsWith('POST /hunts')).map((r) => r.status), [201, 200]);
});

test('a lost crossing and failed location checks keep the return trip and its reward pending', async () => {
  const api = world();
  const a = api.signIn('p_a');
  Object.assign(a, { huntsIn: 'z-1', hunts: [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 2 }] });
  const areas = { ...AREAS, quay: { ...AREAS.quay, foes: { boar: '山豬' } } };
  const p = await inside({ api, scenes: scenes({ areas }), supports: { hunts: true }, hunts: { wait: () => pass(5) } });
  const move = api.rule('POST /travel', { hold: true, after: 'network' });
  await go(p, 'mill'); await go(p, 'quay');
  p.link.beaten('boar'); await pass(200);
  const offline = api.rule('GET /me', { before: 'network', times: 100 });
  move.release(); await pass(300);
  assert.deepEqual([where(p), p.shell.walk.along], ['z-2', true]);
  p.timers[0][0](); await pass(300);
  assert.deepEqual([p.moves().length, p.shell.walk.along, a.hunts[0].left], [1, true, 2]);
  offline.stop();
  p.timers[1][0](); await pass(300);
  assert.deepEqual([where(p), p.shell.walk.along], ['z-1', false]);
  assert.deepEqual(api.requests.filter((r) => r.line === 'POST /travel').map((r) => r.body.from_zone), ['z-1', 'z-2']);
  assert.equal(a.hunts[0].left, 1);
  assert.deepEqual(api.requests.filter((r) => r.line.startsWith('POST /hunts')).map((r) => r.status), [201, 200]);
});
