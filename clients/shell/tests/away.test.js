// The player is gone for a while and comes back: to another app, out of the network, or to another tab of the same page.
// What they were writing is there, and what the page says is so.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { event } from '../../web/tests/mini-dom.js';
import { input, meet, open, pass, say } from './page.js';

const KEY = 'seed.shell.kept.one';
const talking = async (options) => { const p = await open(options); await p.door(); await meet(p); return p; };
const kept = (p) => p.window.sessionStorage.getItem(KEY);
const foot = (p) => p.$('foot').textContent;
/** The page is not looked at any more, or again. */
const look = async (p, on) => { p.document.visibilityState = on ? 'visible' : 'hidden'; p.document.dispatchEvent(event('visibilitychange')); await pass(160); };
/** The page is gone without having been told. */
const killed = (p) => { const tab = p.window.sessionStorage; p.shell.dispose(); return open({ api: p.api, tab }); };

test('another app is in front, and the phone takes the page away without a word: what was half written is there on the next one', async () => {
  const p = await talking(); input(p).write('打到一半'); assert.equal(kept(p), null);
  await look(p, false); assert.match(kept(p), /打到一半/);
  const q = await killed(p); await q.door(); assert.match(q.told.join(), /草稿/); await meet(q); assert.equal(input(q).value, '打到一半');
  assert.equal(p.api.posts().length, 0);
});

test('there is news while nobody looks: the tab goes on keeping it. Looked at again nothing is left there, and the words are where they were', async () => {
  const p = await talking(); input(p).write('打到一半'); await look(p, false);
  p.shell.bridge.connect(); await pass(160); assert.match(kept(p), /打到一半/);
  await look(p, true); assert.equal(kept(p), null); assert.equal(input(p).value, '打到一半');
});

test('sent, and then another app: the page is taken away, the next one waits for that answer and sends nothing again', async () => {
  const p = await talking(); await say(p, '在嗎'); await look(p, false);
  const q = await killed(p); await q.door(); await meet(q); assert.equal(q.shell.talk.phase, 'wait');
  p.api.commit('t_1', '好。'); q.api.streams.at(-1).now(); await pass(200); assert.match(q.$('line').textContent, /好。/);
  assert.equal(p.api.posts().length, 1); assert.equal(input(q)?.value ?? '', '');
});

test('nothing written, nothing kept', async () => { const p = await talking(); await look(p, false); assert.doesNotMatch(kept(p) ?? '', /drafts":\[\[/); });

test('the network goes: that is said at once, not at the next send; it comes back, and one can send at once', async () => {
  const p = await talking({ slow: true }); await p.wake(); p.slow = true; input(p).write('打到一半');
  const down = p.api.rule(/./, { before: 'network', times: 1e6 });
  p.window.dispatchEvent(event('offline')); await pass(160);
  assert.match(foot(p), /重新連線中/); assert.ok(p.$('reply').querySelector('.send').disabled); assert.equal(input(p).value, '打到一半');
  input(p).key('Enter'); await pass(); assert.equal(p.api.posts().length, 0); assert.equal(input(p).value, '打到一半');
  down.stop(); p.window.dispatchEvent(event('online')); await pass(160);
  assert.equal(p.shell.player.need, null); assert.ok(!p.$('reply').querySelector('.send').disabled); assert.equal(foot(p), '');
  await say(p, input(p).value); assert.equal(p.api.posts().length, 1);
});

test('told that the network is back a little too early: it looks once more', async () => {
  const p = await talking({ slow: true }); await p.wake(); p.slow = true;
  const down = p.api.rule(/./, { before: 'network', times: 1e6 });
  p.window.dispatchEvent(event('offline')); await pass(160); p.held.length = 0;
  p.window.dispatchEvent(event('online')); await pass(160); assert.equal(p.shell.player.need, 'offline');
  down.stop(); const [[ms, again]] = p.held.filter(([x]) => x === 2000); assert.equal(ms, 2000); again(); await pass(160); assert.equal(p.shell.player.need, null);
});

test('the browser says that there is no network, and the server answers all the same: nothing is said', async () => {
  const p = await talking(); p.window.dispatchEvent(event('offline')); await pass(160); assert.equal(p.shell.player.need, null); assert.doesNotMatch(p.told.join(), /連線/);
});

test('two tabs: the turn of the other one is in the way; the words stay, and once it is over that is said, not the opposite', async () => {
  const p = await talking(); const t = p.api.otherTab('p_a', '別的分頁的行動'); p.api.run(t.id);
  await say(p, '這一頁的話'); assert.equal(input(p).value, '這一頁的話'); assert.match(foot(p), /上一個行動進行中/); assert.ok(p.$('reply').querySelector('.send').disabled);
  p.api.commit(t.id, '好。'); p.api.streams.at(-1).now(); await pass(200);
  assert.equal(input(p).value, '這一頁的話'); assert.equal(foot(p), '未送出。上一個行動已結束，請重送。'); assert.ok(!p.$('reply').querySelector('.send').disabled);
  await say(p, '這一頁的話'); assert.equal(p.api.posts().length, 2); assert.equal(p.shell.talk.phase, 'wait');
});

test('no answer to the sending, neither yes nor no: that is said after a while, and no more once the server has it', async () => {
  const p = await talking({ slow: true }); await p.wake(); p.slow = true; const lost = p.api.rule('POST /turns', { hold: true });
  await say(p, '在嗎'); assert.equal(foot(p), '取消'); const [, go] = p.held.find(([ms]) => ms === 5000); go(); await pass();
  assert.match(foot(p), /仍在送出/); lost.release(); await pass(160); assert.equal(foot(p), '取消');
  const q = await talking({ slow: true }); await q.wake(); q.slow = true; await say(q, '在嗎'); q.held.filter(([ms]) => ms === 5000).forEach(([, f]) => f()); await pass(); assert.equal(foot(q), '取消');
});

test('a required data choice at the door survives a disconnection and the door opens after answering', async () => {
  const p = await open({ slow: true });
  p.api.player('p_a').consent = { state: 'unanswered', version: null, current_version: 1, question: '可以嗎？', notice: '說明' };
  await p.shell.bridge.connect(); await pass();
  await p.press('door', '繼續');
  assert.ok(p.$('consent-dialog').open);
  const down = p.api.rule(/./, { before: 'network', times: 1e6 });
  p.window.dispatchEvent(event('offline')); await pass(160);
  assert.equal(p.shell.player.need, 'offline');
  down.stop(); p.window.dispatchEvent(event('online')); await pass(160);
  assert.ok(p.$('consent-dialog').open);
  await p.wake();
  p.$('btn-consent-decline').click(); await pass(200);
  assert.equal(p.shell.player.need, null);
  assert.ok(!p.shell.door.open);
});
