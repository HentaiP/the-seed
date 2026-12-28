// A talk: what the player writes goes to the character they stand with, what comes back belongs to what was asked, and
// nothing that was written is lost.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { GENERAL } from '../../bridge3d/src/conversations.js';
import { LAST_TURN, playApi } from '../../web/tests/play-api.js';
import { t } from '../../web/src/strings.js';
import { describeDelivery, describeEnded } from '../src/delivery.js';
import { input, list, meet, open, pass, say } from './page.js';

const HERE = list({ signInHere: true });
const text = (p, id) => p.$(id).textContent;
const phase = (p) => p.shell.talk.phase;
const state = (p) => p.document.body.dataset.state;
const line = (speaker, said) => ({ kind: 'line', name: speaker, text: said });
const tale = (said) => ({ kind: 'narration', text: said });
const PARTS = [tale('他抬起頭。'), line('守門人', '門還開著。')];
/** The answer to the newest turn. */
async function answer(p, parts = PARTS, more = {}) {
  const s = p.api.streams.at(-1);
  p.api.commit(s.turnId, parts.map((x) => x.text).join(''), { passages: parts, ...more });
  s.now(); await pass(160);
}
const inside = async (options) => { const p = await open(options); await p.door(); await meet(p); return p; };
const thinking = (p) => p.sceneSaid('thinking').map(([npc, on, act]) => (on ? act : null));

test('a question and its answer: who is asked, what they do meanwhile, and the answer read to its end before the next word', async () => {
  const p = await inside();
  assert.deepEqual([state(p), phase(p), text(p, 'who'), text(p, 'role')], ['talk', 'compose', '守門人', '守衛']);
  assert.ok(p.iframe.inert);
  assert.ok(p.document.activeElement === input(p));
  assert.deepEqual(p.sceneSaid('talk').at(-1)[0].npc, 'guard');
  await say(p, '門開著嗎？');
  assert.equal(p.api.posts().at(-1).body.action, '我對守門人說：「門開著嗎？」');
  assert.equal(phase(p), 'wait');
  assert.match(text(p, 'line'), /^你：「門開著嗎？」他想了一下。$/);
  assert.equal(input(p), null);                                  // nothing is typed now, so nothing looks as if it could be
  p.beat(); await pass(); assert.match(text(p, 'line'), /他看了看門。/);
  p.beat(); await pass(); assert.doesNotMatch(text(p, 'line'), /他想了一下|他看了看門/);       // each of them once
  assert.deepEqual(thinking(p), ['think', 'look', 'think']);
  await answer(p);
  assert.deepEqual(thinking(p).at(-1), null);
  assert.equal(phase(p), 'compose');
  assert.equal(text(p, 'line'), '他抬起頭。「門還開著。」');         // the last page stays
  assert.equal(text(p, 'live'), '他抬起頭。「門還開著。」');
  assert.deepEqual(p.spoken.filter(Boolean), [['門還開著。', 300]]);
  assert.deepEqual(p.sceneSaid('speaking').slice(-2), [['guard', true], ['guard', false]]);
  await say(p, '謝謝');
  assert.deepEqual(thinking(p).slice(-1), ['look']);              // each time it begins with another one
});

test('two starts without an end leave no thinking behind after disposal or a change of player', async () => {
  for (const change of [false, true]) {
    const acts = [];
    const p = await inside({ talk: { think: (_, act) => acts.push(act) } });
    const { talk } = p.shell;
    talk.turn('turn-start', { submissionId: 'n1' }, '守門人');
    talk.turn('turn-start', { submissionId: 'n2' }, '守門人');
    if (change) {
      p.api.signIn('p_b'); await p.shell.bridge.connect(); await pass();
      assert.notEqual(p.shell.talk, talk);
    } else talk.dispose();
    acts.length = 0;
    p.beat(); p.beat();
    assert.deepEqual(acts, []);
    assert.equal(p.beats.length, 0);
    p.shell.dispose();
  }
});

test('a general action with no character also stops the last one thinking', async () => {
  const p = await inside();
  p.shell.talk.turn('turn-start', { submissionId: 'n1' }, '守門人');
  p.shell.talk.turn('turn-start', { submissionId: 'n2' }, GENERAL);
  p.beat(); await pass();
  assert.deepEqual(thinking(p), ['think', null]);
});

test('page by page: a press shows the rest of the page, the next one turns it; the input comes behind the last', async () => {
  const p = await inside({ talk: { letterMs: 1e6, fits: (some) => some.length < 2 } });
  await say(p, '在嗎'); await answer(p, [tale('他抬起頭。'), line('守門人', '門還開著。'), line('鐵匠', '別聽他的。')]);
  const shown = () => p.$('line').querySelectorAll('.in').map((x) => x.textContent).join('');
  assert.equal(text(p, 'line'), '他抬起頭。'); assert.equal(shown(), '他');
  const key = (k) => { p.document.activeElement.key(k); return pass(); };
  await key(' '); assert.equal(shown(), '他抬起頭。'); assert.match(text(p, 'foot'), /1／3/);
  await key('Enter'); assert.equal(text(p, 'line'), '「門還開著。」');
  p.$('ground').click(); await pass(); p.$('line').click(); await pass();
  assert.equal(text(p, 'line'), '鐵匠「別聽他的。」');               // another one's words say whose they are
  assert.equal(phase(p), 'read');
  await key(' '); await pass();
  assert.equal(phase(p), 'compose');
  assert.ok(p.document.activeElement === input(p));
  assert.deepEqual(p.spoken.filter(Boolean).map(([t]) => t), ['門還開著。', '別聽他的。']);
});

test('what comes is shown as text, whatever is in it', async () => {
  const p = await inside();
  await say(p, '<b>在嗎</b>'); assert.match(text(p, 'line'), /<b>在嗎<\/b>/);
  await answer(p, [line('<img src=x>', '<script>1</script>'), tale('<i>風</i>')]);
  assert.equal(text(p, 'line'), '<img src=x>「<script>1</script>」<i>風</i>');
  assert.equal(p.$('line').querySelectorAll('img,script,i').length, 0);
});

test('what the server suggests fills the input as something to do, and sends nothing', async () => {
  const p = await inside();
  await say(p, '在嗎'); await answer(p, PARTS, { suggestions: ['看看四周', '道謝後離開', '坐下', '第四個'] });
  assert.deepEqual(p.$('reply').querySelectorAll('.idea').map((b) => b.textContent), ['看看四周', '道謝後離開', '坐下']);
  await p.press('talk', '離開'); await meet(p, 'smith');         // about what another one said: not here
  assert.equal(p.$('reply').querySelectorAll('.idea').length, 0);
  await p.press('talk', '離開'); await meet(p);
  await p.press('reply', '看看四周');
  assert.equal(input(p).value, '看看四周');
  assert.equal(p.api.posts().length, 1);
  input(p).key('Enter'); await pass(120);
  assert.equal(p.api.posts().at(-1).body.action, '看看四周');
  assert.match(text(p, 'line'), /^你：看看四周/);
});

test('left while they think: the question goes on, the button says so, and the answer waits until it is heard', async () => {
  const p = await inside();
  await say(p, '在嗎');
  await p.press('talk', '離開');
  assert.equal(state(p), 'walk');
  assert.ok(!p.iframe.inert);
  assert.equal(text(p, 'cue'), 'E等守門人回答');
  assert.deepEqual(thinking(p).at(-1), 'think');                  // they go on thinking
  p.$('cue').click(); await pass();
  assert.equal(phase(p), 'wait'); assert.match(text(p, 'line'), /你：「在嗎」/);
  await p.press('talk', '離開');
  p.link.near(null); await pass(); assert.ok(p.$('cue').hidden);
  await answer(p);
  assert.match(p.told.join(), /守門人想好了/);
  assert.deepEqual(p.sceneSaid('speaking').at(-1), ['guard', true]);        // they stay where they are, also while the player is elsewhere
  assert.equal(p.api.count('DELETE /turns/'), 0);                  // nothing was cancelled
  p.link.near('smith'); await pass(); assert.equal(text(p, 'cue'), 'E跟鐵匠說話');
  p.link.near('guard'); await pass(); assert.equal(text(p, 'cue'), 'E聽守門人說');
  assert.deepEqual(p.sceneSaid('speaking').at(-1), ['guard', true]);        // the scene's own greeting is quiet
  p.$('cue').click(); await pass(120);
  assert.equal(text(p, 'line'), '他抬起頭。「門還開著。」');
  await p.press('talk', '離開');
  assert.equal(text(p, 'cue'), 'E跟守門人說話');                   // heard once
});

test('one question at a time: somebody else is told so, what is written to them stays', async () => {
  const p = await inside();
  await say(p, '在嗎'); await p.press('talk', '離開');
  await meet(p, 'smith');
  input(p).write('打一把劍'); await pass();
  assert.ok(p.$('reply').querySelector('.send').disabled);
  assert.match(text(p, 'foot'), /正在等守門人/);
  input(p).key('Enter'); await pass();
  assert.equal(p.api.posts().length, 1);
  await answer(p);
  assert.ok(!p.$('reply').querySelector('.send').disabled);
  assert.equal(text(p, 'foot'), '');
  input(p).key('Enter'); await pass(120);
  assert.match(p.api.posts().at(-1).body.action, /我對鐵匠說：「打一把劍」/);
});

test('cancelled: the words are in the input again, and nothing is said to be wrong', async () => {
  const p = await inside();
  await say(p, '在嗎');
  await p.press('foot', '取消'); await pass(160);
  p.api.streams.at(-1)?.now(); await pass(120);
  assert.equal(phase(p), 'compose');
  assert.equal(input(p).value, '在嗎');
  assert.equal(text(p, 'foot'), '');
});

test('it came to nothing: why is said above the input, and the words are there again', async () => {
  for (const [code, why] of [['rule_violation', new RegExp(`^未生效。${t('void.rule_violation')}$`)], ['server_restarted', new RegExp(`^${t('void.checking')}$`)]]) {
    const p = await inside();
    await say(p, '在嗎');
    p.api.void('t_1', code); p.api.streams.at(-1).now(); await pass(160);
    assert.equal(phase(p), 'compose');
    assert.match(text(p, 'foot'), why);
    assert.equal(input(p).value, '在嗎');
    input(p).write('在嗎？'); await pass();
    assert.equal(text(p, 'foot'), '');
    p.shell.dispose();
  }
  const p = await inside();
  p.api.rule('POST /turns', { before: [429, 'rate_limited'], times: 9 });
  await say(p, '在嗎');
  assert.equal(input(p).value, '在嗎');
  assert.notEqual(text(p, 'foot'), '');
});

test('it came to nothing after the player left: said at the top, and the words wait where they were written', async () => {
  const p = await inside();
  await say(p, '在嗎'); await p.press('talk', '離開');
  p.api.void('t_1', 'rule_violation'); p.api.streams.at(-1).now(); await pass(160);
  assert.match(p.told.join(), /【守門人】未生效/);
  await meet(p);
  assert.equal(input(p).value, '在嗎');
});

test('the server is away: nothing can be sent, that is said, and what is written stays', async () => {
  const p = await inside();
  input(p).write('在嗎');
  p.api.down = true; for (let i = 0; i < 3; i += 1) await p.shell.bridge.connect(); await pass(80);
  assert.notEqual(text(p, 'foot'), '');
  assert.ok(p.$('reply').querySelector('.send').disabled);
  p.api.down = false; await p.shell.bridge.connect(); await pass(120);
  assert.equal(input(p).value, '在嗎');
  assert.ok(!p.$('reply').querySelector('.send').disabled);
});

test('a guest writes, and is asked who they are only when it is sent; back from the sign-in the words are there, and not sent', async () => {
  const p = await inside({ who: null, scenes: HERE });
  await say(p, '在嗎');
  assert.equal(phase(p), 'who');
  assert.match(text(p, 'line'), /「在嗎」/);
  assert.match(text(p, 'reply'), /尚未送出/);
  assert.equal(p.windows.length, 0);
  await p.press('reply', '離開');
  assert.equal(state(p), 'walk');
  await meet(p); assert.equal(input(p).value, '在嗎');
  input(p).key('Enter'); await pass(); await p.press('reply', 'Discord 登入');
  assert.equal(p.windows.length, 1);
  p.api.signIn('p_a'); p.channel.onmessage({ data: 'done' }); await pass(200);
  assert.deepEqual([state(p), phase(p), input(p).value, p.api.posts().length], ['talk', 'compose', '在嗎', 0]);
  assert.ok(p.document.activeElement === input(p));
  assert.match(p.told.join(), /尚未送出/);
});

test('the Enter that sends does not press what comes next; soon after it nothing does', async () => {
  let at = 0;
  const p = await open({ who: null, now: () => at, freshMs: 500 });
  at = 1000; await p.door(); await meet(p); at = 2000;
  await say(p, '在嗎');
  const login = p.$('reply').querySelector('.main');
  assert.ok(p.document.activeElement === login);
  login.click(); assert.equal(p.windows.length, 0);
  at = 2600; login.click(); assert.equal(p.windows.length, 1);
});

test('signed out while they think: what became of the words is said, and they are there for the same player, not for another', async () => {
  for (const [who, left] of [['p_a', true], ['p_b', false]]) {
    const p = await inside({ scenes: HERE });
    p.api.rule('POST /turns', { before: [401, 'unauthenticated'] });
    p.api.signOut(); await say(p, '在嗎');
    assert.equal(phase(p), 'who');
    assert.equal(text(p, 'foot'), describeEnded('unsent', true));
    assert.ok(!p.$('reply').querySelector('p'));                  // (said once)
    p.api.signIn(who); await p.shell.bridge.connect(); await pass(200);
    if (left) assert.deepEqual([state(p), input(p)?.value], ['talk', '在嗎']);
    else { assert.equal(state(p), 'door'); assert.doesNotMatch(p.document.body.textContent, /在嗎/); p.load(); await pass(120); await p.door(); await meet(p); assert.equal(input(p).value, ''); }
    p.shell.dispose();
  }
});

test('signed out after the server took it: the same player hears the answer where they stand, or is told when they have left', async () => {
  for (const away of [false, true]) {
    const p = await inside({ scenes: HERE });
    await say(p, '在嗎');
    p.api.signOut(); await p.shell.bridge.connect(); await pass(160);
    assert.equal(phase(p), 'who');
    assert.equal(text(p, 'foot'), describeEnded('taken', true));
    assert.doesNotMatch(text(p, 'reply'), /未送出|尚未送出/);
    if (away) await p.press('talk', '離開');
    p.api.commit('t_1', '好。', { passages: PARTS });
    p.api.signIn('p_a'); await p.shell.bridge.connect(); await pass(240);
    assert.equal(/守門人想好了/.test(p.told.join()), away);
    if (away) { assert.notEqual(state(p), 'talk'); await meet(p); await pass(120); }
    assert.equal(text(p, 'line'), '他抬起頭。「門還開著。」');
    assert.equal(p.api.posts().length, 1);
    p.shell.dispose();
  }
});

test('on a device that is touched: no keyboard comes up by itself, and no key is named', async () => {
  const p = await inside({ touch: true });
  assert.ok(p.document.activeElement !== input(p));
  assert.ok(p.document.activeElement === p.$('talk'));
  await say(p, '在嗎'); await answer(p, PARTS, { suggestions: ['看看四周'] });
  assert.ok(p.document.activeElement !== input(p));
  await p.press('reply', '看看四周');
  assert.ok(p.document.activeElement !== input(p));
  assert.ok(!p.$('reply').querySelector('.send').disabled);
  await p.press('talk', '離開');
  assert.equal(text(p, 'cue'), '跟守門人說話');
});

test('the talk key still down: it writes nothing; the cursor goes in when it is up', async () => {
  const p = await open({ slow: true }); await p.door();
  p.on('keydown', { code: 'KeyE', key: 'e' }); p.link.near('guard'); p.link.meet('guard'); await pass();
  assert.ok(p.document.activeElement === p.$('talk'));
  const e = { prevented: false }; p.$('talk').dispatchEvent({ type: 'keydown', key: 'e', bubbles: true, preventDefault() { e.prevented = true; } });
  assert.ok(e.prevented);
  p.on('keyup', { code: 'KeyE' }); await pass();
  assert.ok(p.document.activeElement === input(p));
});

test('what was said can be read again: with this one from the talk, with all of them from the menu', async () => {
  const p = await inside();
  await say(p, '在嗎'); await answer(p);
  await p.press('talk', '回看');
  assert.match(text(p, 'log'), /守門人.*你：「在嗎」他抬起頭。守門人「門還開著。」/);
  input(p).write('x');
  p.document.activeElement.key('Escape'); await pass();
  assert.ok(p.$('log').hidden);
  assert.ok(p.document.activeElement === input(p));
  await p.press('talk', '離開');
  p.$('btn-menu').click(); await pass(); await p.press('menu', '對話紀錄');
  assert.match(text(p, 'log'), /守門人你：「在嗎」/);
  assert.doesNotMatch(text(p, 'log'), /鐵匠/);
});

test('an answer of nothing at all: that is said, and the talk goes on', async () => {
  const p = await inside();
  await say(p, '在嗎'); await answer(p, []);
  assert.equal(phase(p), 'compose');
  assert.match(text(p, 'foot'), /沒有回覆/);
});

test('a late answer goes into the record without interrupting the next question to the same person', async () => {
  const p = await inside();
  const { bridge, book } = p.shell;
  const lost = p.api.rule('POST /turns', { after: 'network', hold: true });
  p.api.rule('POST /turns', { before: 'network', times: 4 });
  await say(p, '在嗎');
  p.api.commit('t_1', '在。');
  lost.release(); await pass(300);
  assert.equal(bridge.remember().unsettled.length, 1);
  await say(p, '門開著嗎？');
  const waiting = book.waiting;
  assert.ok(waiting);
  const acts = thinking(p);
  await bridge.connect(); await pass(160);
  assert.ok(book.lines('守門人').some((l) => l.text === '在。'));
  assert.deepEqual(book.waiting, waiting);
  assert.equal(phase(p), 'wait');
  assert.match(text(p, 'foot'), /取消/);
  assert.deepEqual(thinking(p), acts);
  await p.press('talk', '離開'); await meet(p);
  assert.match(text(p, 'line'), /^你：「門開著嗎？」/);
  assert.deepEqual(book.waiting, waiting);
  await answer(p);
  assert.equal(book.waiting, null);
  assert.equal(phase(p), 'compose');
});

test('said not to count, and then it did, while the player still stands there: the answer is read, unless they write something else', async () => {
  for (const other of [false, true]) {
    const p = await inside({ player: { bridge: { recheckDelays: [1e6] } } });
    await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(160);
    if (other) input(p).write('別的話');
    p.api.commit('t_1', '好。', { passages: PARTS, corrected: { code: 'corrected', message: '' } });
    await p.shell.bridge.connect(); await pass(200);
    assert.match(p.told.join(), new RegExp(describeDelivery('corrected')));
    if (other) { assert.equal(input(p).value, '別的話'); assert.equal(p.shell.talk.about('守門人'), 'owed'); } else { assert.equal(text(p, 'line'), '他抬起頭。「門還開著。」'); assert.equal(input(p).value, ''); }
    p.shell.dispose();
  }
});

const note = (p) => p.$('foot').querySelector('.note').textContent;
const began = async (p, id) => { p.api.run(id); p.api.streams.at(-1).send(1001, 'started'); await pass(); };
test('cancelled, sent again at once, refused, taken, and slow: each time it says what it waits for, once, also to who comes back', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  const hold = async (ms) => { const at = p.held.findIndex(([x]) => x === ms); assert.ok(at >= 0, ms); p.held.splice(at, 1)[0][1](); await pass(); };
  await say(p, '在嗎'); await began(p, 't_1');
  assert.equal(note(p), '');
  await p.press('foot', '取消'); p.api.void('t_1', 'cancelled'); p.api.streams.at(-1).now(); await pass(120);
  assert.equal(phase(p), 'compose'); assert.equal(input(p).value, '在嗎');
  assert.equal(text(p, 'foot'), t('void.cancelled.began'));
  p.held.length = 0;
  p.api.rule('POST /turns', { before: LAST_TURN, times: 2 });
  await say(p, '門開著嗎');
  assert.equal(note(p), t('turn.retrying.last_turn'));
  await p.press('talk', '離開'); await meet(p);
  assert.equal(note(p), t('turn.retrying.last_turn'));
  await hold(1000); await hold(2000); await pass(120);
  assert.equal(p.api.turnsOf('p_a').length, 2);
  await began(p, 't_2');
  assert.doesNotMatch(note(p), /重送|收尾/);
  const from = p.held.findLastIndex(([ms], i) => ms === 20000 && p.held[i + 1]?.[0] === 45000), [short, long] = p.held.slice(from).map(([, go]) => go);      // (a send is given up after 20 s too)
  short(); await pass(); assert.equal(note(p), t('turn.slow.1'));
  await p.press('talk', '離開'); await meet(p); assert.equal(note(p), t('turn.slow.1'));
  const el = p.$('foot').querySelector('.note'); const own = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'textContent'); const put = [];
  Object.defineProperty(el, 'textContent', { configurable: true, get() { return own.get.call(this); }, set(v) { put.push(v); own.set.call(this, v); } });
  p.beat(); await pass(); p.shell.bridge.connect(); await pass(120);
  long(); await pass(); p.beat(); await pass();
  assert.deepEqual(put, [t('turn.slow.2')]);                    // written once: read out once
  await answer(p); assert.match(text(p, 'live'), /門還開著/);
  assert.deepEqual(p.api.turnsOf('p_a').map((x) => x.action), ['我對守門人說：「在嗎」', '我對守門人說：「門開著嗎」']);
});

test('nothing went wrong, it only takes long: nothing is said at first, then that it is still written', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  await say(p, '在嗎'); await began(p, 't_1'); assert.equal(note(p), '');
  const from = p.held.findLastIndex(([ms], i) => ms === 20000 && p.held[i + 1]?.[0] === 45000);
  p.held[from][1](); await pass(); assert.equal(note(p), t('turn.slow.1'));
  p.held[from + 1][1](); await pass(); assert.equal(note(p), t('turn.slow.2'));
});

test('refused each time: the words are in the input again, why is said above them, and one press sends them', async () => {
  const p = await inside();
  p.api.rule('POST /turns', { before: LAST_TURN, times: 5 });
  await say(p, '門開著嗎'); await pass(200);
  assert.equal(p.api.posts().length, 5); assert.equal(p.api.turnsOf('p_a').length, 0);
  assert.equal(phase(p), 'compose'); assert.equal(input(p).value, '門開著嗎');
  assert.equal(text(p, 'foot'), `未送出。${t('error.last_turn')}`);
  const send = p.$('reply').querySelector('.send'); assert.ok(!send.disabled); send.click(); await pass(160);
  assert.equal(p.api.turnsOf('p_a').length, 1);
  assert.equal(new Set(p.api.posts().map((r) => r.body.client_turn_id)).size, 1);
});

test('cancelled, and they leave before it is over: it is said when they are back, once, and not long after', async () => {
  let at = 0;
  for (const [ms, there] of [[1000, true], [61000, false]]) {
    const p = await open({ now: () => at }); await p.door(); await meet(p);
    await say(p, '在嗎'); await began(p, 't_1');
    at += 1000; await p.press('foot', '取消'); await p.press('talk', '離開');
    p.api.void('t_1', 'cancelled'); p.api.streams.at(-1).now(); await pass(120);
    at += ms; await meet(p);
    assert.equal(input(p).value, '在嗎'); assert.equal(text(p, 'foot'), there ? t('void.cancelled.began') : '');
    await p.press('talk', '離開'); await meet(p); assert.equal(text(p, 'foot'), '');
  }
});

test('cancelled, and somebody else has answered since: nothing is said any more of an end to wait for', async () => {
  const p = await open({}); await p.door(); await meet(p);
  await say(p, '在嗎'); await began(p, 't_1');
  await p.press('foot', '取消'); await p.press('talk', '離開');
  p.api.void('t_1', 'cancelled'); p.api.streams.at(-1).now(); await pass(120);
  await meet(p, 'smith'); await say(p, '忙嗎'); await began(p, 't_2'); p.api.commit('t_2', '好。'); p.api.streams.at(-1).now(); await pass(160);
  await p.press('talk', '離開'); await meet(p);
  assert.equal(input(p).value, '在嗎'); assert.equal(text(p, 'foot'), '');
});

test('cancelled while they are writing already: it is said there and then, and not after the next answer', async () => {
  const p = await open({ scenes: HERE }); await p.door(); await meet(p);
  await say(p, '在嗎'); await began(p, 't_1');
  p.api.signOut(); p.shell.bridge.connect(); await pass(160); p.api.void('t_1', 'cancelled');
  const late = p.api.rule(/^GET \/turns(\/t_1)?(\?|$)/, { hold: true, times: 9 });
  p.api.signIn('p_a'); p.shell.bridge.connect(); await pass(200);
  input(p).write('有人嗎'); late.release(); await pass(200);
  assert.equal(phase(p), 'compose'); assert.equal(input(p).value.includes('有人嗎'), true);
  assert.equal(text(p, 'foot'), t('void.cancelled.began'));
  await p.press('reply', '送出').catch(() => p.$('reply').querySelector('.send').click()); await pass(120);
  const id = p.api.turnsOf('p_a').at(-1).id; p.api.commit(id, '好。'); p.api.streams.at(-1).now(); await pass(200);
  await p.press('talk', '離開'); await meet(p);
  assert.doesNotMatch(text(p, 'foot'), /取消/);
});

test('cancelled while they were signed out: back again, it is said there too, also when the server is slow to say it', async () => {
  for (const slow of [false, true]) {
    const p = await open({ scenes: HERE }); await p.door(); await meet(p);
    await say(p, '在嗎'); await began(p, 't_1');
    p.api.signOut(); p.shell.bridge.connect(); await pass(160); p.api.void('t_1', 'cancelled');
    const late = slow ? p.api.rule(/^GET \/turns(\/t_1)?(\?|$)/, { hold: true, times: 9 }) : null;
    p.api.signIn('p_a'); p.shell.bridge.connect(); await pass(200);
    if (slow) { assert.equal(phase(p), 'compose'); assert.equal(text(p, 'foot'), ''); late.release(); await pass(200); }
    assert.equal(phase(p), 'compose'); assert.equal(text(p, 'foot'), t('void.cancelled.began'), String(slow));
    p.shell.dispose();
  }
});

async function lateCancellation() {
  const p = await inside({ scenes: HERE, talk: { letterMs: 1e6 } });
  await say(p, '甲'); await began(p, 't_1');
  p.api.signOut(); p.shell.bridge.connect(); await pass(160);
  p.api.void('t_1', 'cancelled');
  const old = p.api.rule(/^GET \/turns(\/t_1)?(\?|$)/, { hold: true, times: 9 });
  p.api.signIn('p_a'); p.shell.bridge.connect(); await pass(200);
  return { p, old };
}

test('a turn taken up without progress can still report its cancellation', async () => {
  const p = await inside();
  await say(p, '甲'); await answer(p);
  const { book, talk } = p.shell;
  const e = { submissionId: 'other', resumed: true, npc: '守門人', kind: 'talk', words: '乙', zone: p.api.turn('t_1').zone };
  talk.turn('turn-start', e, book.event('turn-start', e));
  assert.equal(phase(p), 'wait');
  const end = { ...e, began: true, error: { code: 'cancelled' } };
  talk.turn('turn-void', end, book.event('turn-void', end));
  assert.equal(phase(p), 'compose');
  assert.equal(text(p, 'foot'), t('void.cancelled.began'));
  p.shell.dispose();
});

test('a cancellation delivered after the next send was refused is still said', async () => {
  const { p, old } = await lateCancellation();
  p.api.rule('POST /turns', { before: LAST_TURN, times: 5 });
  await say(p, '乙'); await pass(200);
  assert.equal(phase(p), 'compose');
  assert.equal(p.api.turnsOf('p_a').length, 1);
  old.release(); await pass(160);
  assert.equal(text(p, 'foot'), t('void.cancelled.began'));
  p.shell.dispose();
});

for (const committed of [false, true]) test(`a cancellation delivered during another answer leaves no notice for it (committed: ${committed})`, async () => {
  const { p, old } = await lateCancellation();
  await say(p, '乙'); await began(p, 't_2');
  p.api.streams.at(-1).send(1003, 'narration', { segment: 0, text: '乙的回答。' }); await pass();
  if (committed) { p.api.commit('t_2', '乙的回答。'); p.api.streams.at(-1).now(); await pass(160); }
  assert.equal(phase(p), committed ? 'read' : 'wait');
  old.release(); await pass(160);
  assert.equal(phase(p), committed ? 'read' : 'wait');
  assert.equal(p.shell.talk.own().cutOff.has('守門人'), false);
  if (committed) {
    p.shell.talk.advance(); await pass();
    assert.equal(phase(p), 'compose');
    assert.match(text(p, 'line'), /乙的回答/);
    assert.doesNotMatch(text(p, 'foot'), /取消/);
  }
  p.shell.dispose();
});

test('the answer to a cancellation comes when the next words are waited for: it says nothing about those', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  await say(p, '甲'); await began(p, 't_1');
  const late = p.api.rule('DELETE /turns/t_1', { hold: true });
  await p.press('foot', '取消'); p.api.void('t_1', 'cancelled'); p.api.streams.at(-1).now(); await pass(120);
  p.api.rule('POST /turns', { before: LAST_TURN, times: 9 });
  await say(p, '乙'); assert.equal(note(p), t('turn.retrying.last_turn'));
  late.release(); await pass(120); assert.equal(note(p), t('turn.retrying.last_turn'));
});

test('a word about the wait was there, and the answer begins to come: then that is said, not that it is written', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  await say(p, '在嗎'); await began(p, 't_1');
  const from = p.held.findLastIndex(([ms], i) => ms === 20000 && p.held[i + 1]?.[0] === 45000);
  p.held[from][1](); await pass(); assert.equal(note(p), t('turn.slow.1'));
  p.api.streams.at(-1).send(1003, 'narration', { segment: 0, text: '他' }); await pass(); assert.equal(note(p), t('turn.narrating'));
});
