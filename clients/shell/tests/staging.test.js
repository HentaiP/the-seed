// Where the scene says that its characters are goes with what the player says, as codes of the list, to a server that asks for it.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { readScene } from '../src/scenes.js';
import { SCENES, list, meet, open, pass, say } from './page.js';

const NPCS = { guard: { name: '守門人', spots: { gate: '站在門邊，看著進出的人', bench: '坐在長椅上' } }, smith: { name: '鐵匠', spots: { forge: '在爐前打鐵' } }, extra: { name: '路人' } };
const inside = async (more = {}) => {
  const api = playApi({ ids: true }); api.accepts.push('turn_staging');
  const p = await open({ api, scenes: list({ npcs: NPCS }), ...more });
  await p.door();
  return p;
};
const sent = (p) => p.api.posts().at(-1).body.staging;

test('what the scene said last goes with the words, for a talk and for an action; the words of the list never do', async () => {
  const p = await inside();
  p.link.at('guard', 'bench'); p.link.at('smith', 'forge'); p.link.at('guard', 'gate');
  await meet(p); await say(p, '在嗎');
  assert.deepEqual(sent(p), { scene: 'one', npcs: { guard: 'gate', smith: 'forge' } });
  assert.doesNotMatch(JSON.stringify(p.api.requests.map((r) => r.body)), /站在門邊|打鐵/);
  p.api.commit('t_1', '好。'); p.api.streams.at(-1).now(); await pass(200);
  p.link.at('guard', null); await pass();
  await p.press('reply', '說話'); await say(p, '往前走');
  assert.deepEqual(sent(p), { scene: 'one', npcs: { smith: 'forge' } });
});

test('the scene has another version by now, and the player stays in this one: its codes may stand for other places, and are said no more', async () => {
  const p = await inside({ readList: async () => list({ npcs: NPCS, url: `${SCENES}/two/` }) });
  p.link.at('guard', 'gate'); await meet(p); await say(p, '在嗎');
  assert.deepEqual(sent(p), { scene: 'one', npcs: { guard: 'gate' } });
  p.api.commit('t_1', '好。'); p.api.streams.at(-1).now(); await pass(200); await p.press('talk', '離開');
  p.looked(); await pass(200);
  await p.press('door', '稍後'); await meet(p); await say(p, '還在嗎');
  assert.equal(p.api.posts().length, 2); assert.equal(sent(p), undefined);
});

test('back at the version of this page: said again, for the codes are those of the list; a list that cannot be used says nothing of it', async () => {
  let now = `${SCENES}/two/`; const p = await inside({ readList: async () => list({ npcs: NPCS, url: now }) });
  const once = async (words, again = false) => { await meet(p); await say(p, words); const said = sent(p); const { turnId } = p.api.streams.at(-1); p.api.commit(turnId, '好。'); p.api.streams.at(-1).now(); await pass(200); await p.press('talk', '離開'); return said; };
  p.link.at('guard', 'gate'); await pass(); p.looked(); await pass(200); await p.press('door', '稍後');
  assert.equal(await once('一'), undefined);
  now = 'not an address'; p.looked(); await pass(200); assert.equal(await once('二'), undefined);
  now = `${SCENES}/one/`; p.looked(); await pass(200); p.link.at('guard', 'bench');
  assert.deepEqual(await once('三'), { scene: 'one', npcs: { guard: 'bench' } });
});

test('the version changes while the words are sent again and again: the next send says no more where they stand', async () => {
  let now = `${SCENES}/one/`; const p = await inside({ slow: true, readList: async () => list({ npcs: NPCS, url: now }) }); await p.wake(); p.slow = true;
  p.link.at('guard', 'gate'); p.api.rule('POST /turns', { before: [503, 'zone_busy'] });
  await meet(p); await say(p, '在嗎'); assert.equal(p.api.posts().length, 1); assert.deepEqual(sent(p), { scene: 'one', npcs: { guard: 'gate' } });
  now = `${SCENES}/two/`; p.looked(); await pass(200); await p.wake(); await pass(200);
  assert.equal(p.api.posts().length, 2); assert.equal(sent(p), undefined);
});

test('a code that the list does not have for them is as if they were nowhere, and nothing else can be said', async () => {
  const p = await inside();
  p.link.at('guard', 'gate'); await pass();
  p.link.at('guard', 'forge'); p.link.at('extra', 'gate'); p.link.at('smith', '他說出了密語'); p.link.at('nobody', 'gate');
  await meet(p); await say(p, '在嗎');
  assert.equal(p.api.posts().length, 1); assert.equal(sent(p), undefined);
});

test('a scene of before says nothing, and an older server is told nothing', async () => {
  const p = await inside(); await meet(p); await say(p, '在嗎');
  assert.deepEqual(Object.keys(p.api.posts()[0].body).sort(), ['action', 'client_turn_id', 'zone']);
  p.shell.dispose();
  const q = await inside({ api: playApi({ ids: true }) }); q.link.at('guard', 'gate'); await pass();
  await meet(q); await say(q, '在嗎');
  assert.deepEqual(Object.keys(q.api.posts()[0].body).sort(), ['action', 'client_turn_id', 'zone']);
});

test('said before the shell has answered it is said then; another page of the scene begins with nobody anywhere', async () => {
  const p = await open({ api: Object.assign(playApi({ ids: true }), { accepts: ['turn_zone', 'turn_staging'] }), scenes: list({ npcs: NPCS }), kit: false });
  p.load(); p.link.at('guard', 'gate'); await pass(120); await p.door();
  await meet(p); await say(p, '在嗎'); assert.deepEqual(sent(p), { scene: 'one', npcs: { guard: 'gate' } });
  p.api.commit('t_1', '好。'); p.api.streams.at(-1).now(); await pass(200);
  await p.press('talk', '離開'); p.load(); await pass(120);
  await meet(p); await say(p, '還在嗎'); assert.equal(sent(p), undefined);
});

test('the list: codes alone are kept, and no more than so many', () => {
  const spots = Object.fromEntries(Array.from({ length: 40 }, (_, i) => [`s${i}`, 'x']));
  const read = (more) => [...readScene(list({ npcs: { guard: { name: '守門人', spots: more } } }), 'one', 'http://127.0.0.1:8790/clients/shell/?scene=one').npcs.get('guard').spots];
  assert.equal(read(spots).length, 32); assert.deepEqual(read({ gate: 'x', 'Not This': 'x' }), ['gate']); assert.deepEqual(read(undefined), []);
});

for (const before of [[403, 'csrf_failed'], [409, 'view_changed']]) test('R8: staging is read again after ' + before[1], async () => {
  let now = `${SCENES}/one/`;
  const api = playApi({ ids: true }); api.accepts.push('turn_staging'); api.generations = true;
  const p = await inside({ api, readList: async () => list({ npcs: NPCS, url: now }) });
  p.link.at('guard', 'gate');
  const stale = api.rule('POST /turns', { hold: true, before });
  await meet(p); await say(p, '在嗎');
  assert.equal(stale.held.length, 1);
  assert.deepEqual(sent(p), { scene: 'one', npcs: { guard: 'gate' } });
  now = `${SCENES}/two/`; p.looked(); await pass(200);
  if (before[0] === 409) api.signIn('p_a');
  stale.release(); await pass(200);
  assert.equal(api.posts().length, 2);
  assert.equal(api.posts()[1].body.client_turn_id, api.posts()[0].body.client_turn_id);
  assert.equal(sent(p), undefined);
});
