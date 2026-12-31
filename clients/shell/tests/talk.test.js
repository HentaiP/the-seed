import { draftCases } from '../../web/tests/drafts.js';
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
  for (const x of p.$('line').children) assert.equal(x.getAttribute('aria-hidden'), null);      // it was read out as a whole; from now on it can be gone over again
  await say(p, '謝謝');
  assert.deepEqual(thinking(p).slice(-1), ['look']);              // each time it begins with another one
});

test('a step that does not count yet is read at the end of the answer, never spoken, and stays in the record', async () => {
  const p = await inside();
  await say(p, '我把箱子搬上去了。');
  await answer(p, PARTS, { unconfirmed: { code: 'step_unconfirmed', message: '' } });
  assert.equal(text(p, 'line'), '他抬起頭。「門還開著。」（這步未生效，請重做。）');
  assert.equal(text(p, 'live'), text(p, 'line'));
  assert.deepEqual(p.spoken.filter(Boolean).map(([said]) => said), ['門還開著。']);
  await say(p, '再一次'); await answer(p);
  assert.doesNotMatch(text(p, 'line'), /還沒算數|這步未生效/);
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
  const sends = () => p.$('reply').querySelector('.send').classList.contains('wanted');
  assert.ok(!sends());
  await p.press('reply', '看看四周');
  assert.equal(input(p).value, '看看四周');
  assert.equal(p.api.posts().length, 1);
  assert.match(text(p, 'foot'), /請按「送出」/); assert.ok(sends());           // (it looks as if it had been said)
  input(p).write('看看四周，再坐下'); assert.doesNotMatch(text(p, 'foot'), /送出/); assert.ok(!sends());       // (their own words by now)
  await p.press('reply', '看看四周'); assert.ok(sends());
  input(p).key('Enter'); await pass(120);
  assert.equal(p.api.posts().at(-1).body.action, '看看四周');
  assert.match(text(p, 'line'), /^你：看看四周/);
});

const FIGHT = { suggestions: ['攻擊', '防守', '重擊', '逃跑'], fight: { foe: '石蟹', moves: ['攻擊', '防守', '重擊', '逃跑'] } };
test('in a fight all four moves are there, the way out too, in one row; any other time three of what is suggested', async () => {
  const p = await inside(), said = () => p.$('reply').querySelectorAll('.idea').map((b) => b.textContent);
  const row = () => p.$('reply').querySelectorAll('.ideas')[0].classList.contains('moves');
  for (const suggestions of [['坐下', '喝茶', '點頭', '離開'], FIGHT.suggestions]) {          // (four short ones are no fight, whatever they say: the server says who fights)
    await say(p, '在嗎'); await answer(p, PARTS, { suggestions });
    assert.deepEqual([said(), row()], [suggestions.slice(0, 3), false]);
  }
  await p.press('reply', '攻擊'); assert.equal(input(p).value, '攻擊'); assert.equal(p.api.posts().length, 2);
  input(p).write('');
  await say(p, '在嗎'); await answer(p, PARTS, FIGHT);
  assert.deepEqual([said(), row()], [['攻擊', '防守', '重擊', '逃跑'], true]);
  await p.press('talk', '離開'); await meet(p, 'smith');          // whoever they stand with, they are in it
  assert.deepEqual([said(), row()], [['攻擊', '防守', '重擊', '逃跑'], true]);
  await p.press('talk', '離開'); await meet(p);
  await p.press('reply', '逃跑'); await pass(120);
  await answer(p, PARTS, { suggestions: ['看看四周', '道謝後離開', '坐下', '第四個'], fight: null });
  assert.deepEqual([said().length, row()], [3, false]);
});

test('who has something that heals may drink it: one more to press, sent as it stands, and gone with the last of it', async () => {
  const p = await inside(), said = () => p.$('reply').querySelectorAll('.idea').map((b) => b.textContent), drink = '喝回復藥水（剩 2 瓶）';
  const moves = [...FIGHT.fight.moves, drink];
  await say(p, '在嗎'); await answer(p, PARTS, { suggestions: moves, fight: { ...FIGHT.fight, moves } });
  assert.deepEqual(said(), moves);
  await p.press('reply', drink); await pass(120); assert.equal(p.api.posts().at(-1).body.action, drink);
  await answer(p, PARTS, FIGHT); assert.deepEqual(said(), FIGHT.fight.moves);
  p.api.rule('POST /turns', { before: [422, 'fight_unhurt'] }); await say(p, '喝藥'); assert.equal(text(p, 'foot'), `未送出。${t('error.fight_unhurt')}`);
});

/** In a fight: they were answered, and what one may do is offered. `wait` lets the moment pass in which nothing pressed counts. */
async function fighting() {
  let at = 1000;
  const p = await open({ now: () => at, freshMs: 500 }), wait = async () => { at += 1000; await pass(); };
  await wait(); await p.door(); await wait(); await meet(p); await wait();
  await say(p, '在嗎'); await answer(p, PARTS, FIGHT);
  return { p, wait, sent: () => p.api.posts().slice(1).map((x) => x.body.action), key: (word) => p.$('reply').querySelectorAll('.idea').find((b) => b.textContent === word) };
}
test('a move of a fight is sent as it is pressed, once, and what the player was writing stays', async () => {
  const { p, wait, sent, key } = await fighting();
  key('重擊').click(); await pass(); assert.deepEqual(sent(), []);             // meant for what was there before the answer
  await wait();
  const [strike, flee] = [key('攻擊'), key('逃跑')];
  strike.click(); strike.click(); flee.click(); await pass(120);             // (a finger that is faster than the page)
  assert.deepEqual(sent(), ['攻擊']);
  assert.equal(phase(p), 'wait'); assert.match(text(p, 'line'), /^你：攻擊/);
  await answer(p, PARTS, FIGHT); await wait();
  input(p).write('踢牠一腳'); await pass();
  key('防守').click(); await pass(120);
  assert.deepEqual(sent(), ['攻擊', '防守']);
  await answer(p, PARTS, FIGHT); await wait();
  assert.equal(input(p).value, '踢牠一腳');
  input(p).key('Enter'); await pass(120);
  assert.equal(sent().at(-1), '踢牠一腳');                                    // and one may still write one's own: something to do, not to say
  await answer(p, PARTS, { suggestions: [], fight: null }); await wait();
  await say(p, '謝謝'); assert.equal(sent().at(-1), '我對守門人說：「謝謝」');        // the fight is over: they talk again
});

test('a fight that began on another page: what is typed here is sent as something to do; over, they talk again', async () => {
  for (const wrote of ['', '攻擊']) {
    const p = await inside(), me = p.api.player('p_a'), sent = () => p.api.posts().at(-1).body.action; if (wrote) input(p).write(wrote);
    assert.equal(p.$('reply').querySelector('.kind').textContent, '說話');
    me.fight = FIGHT.fight; await p.shell.bridge.connect(); await pass(160);                  // (the text client began it; this page is looked at again)
    assert.equal(p.$('reply').querySelector('.moves').children.length, 4); const kind = p.$('reply').querySelector('.kind'); assert.deepEqual([kind.textContent, kind.disabled], ['行動', true]);
    if (!wrote) input(p).write('攻擊'); input(p).key('Enter'); await pass(120); assert.equal(sent(), '攻擊');
    me.fight = null; await answer(p, PARTS, { suggestions: [], fight: null }); assert.equal(p.$('reply').querySelector('.kind').disabled, false); await say(p, '謝謝'); assert.equal(sent(), '我對守門人說：「謝謝」');
  }
});

test('done long ago, and only the record of it is gone: the words are not offered to be sent anew', async () => {
  const p = await inside(); p.api.rule('POST /turns', { before: [409, 'turn_gone'] }); await say(p, '我買燈');
  assert.equal(phase(p), 'compose'); assert.equal(input(p).value, ''); assert.equal(text(p, 'foot'), t('error.turn_gone'));
  await p.press('talk', '回看'); assert.match(text(p, 'log'), /我買燈/);
});

test('a move that is not taken says why, beside what the player was writing or without it', async () => {
  for (const wrote of ['', '踢牠一腳', '重擊']) for (const how of ['void', 'refused']) {
    const { p, wait, key } = await fighting(); await wait();
    input(p).write(wrote); await pass();
    if (how === 'refused') p.api.rule('POST /turns', { before: [429, 'rate_limited'] });
    key('攻擊').click(); await pass(120);
    if (how === 'void') { p.api.void(p.api.streams.at(-1).turnId); p.api.streams.at(-1).now(); await pass(160); }
    assert.equal(phase(p), 'compose', wrote + how); assert.ok(text(p, 'foot').length > 4, wrote + how);
    assert.equal(input(p).value, wrote);                      // (what they wrote, and never the move: it is pressed again)
    await wait(); key('防守').click(); await pass(120); assert.equal(p.api.posts().at(-1).body.action, '防守');
  }
});

test('nothing can be sent now: the moves of a fight cannot be pressed', async () => {
  const { p, wait, key, sent } = await fighting(); await wait();
  assert.equal(key('攻擊').disabled, false);
  await p.press('talk', '離開'); await wait(); await meet(p, 'smith'); await wait(); await say(p, '在嗎');
  await p.press('talk', '離開'); await wait(); await meet(p); await wait();
  assert.equal(key('攻擊')?.disabled ?? true, true);
  key('攻擊')?.click(); await pass(120);
  assert.equal(sent().length, 1);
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
  assert.match(text(p, 'foot'), /等守門人回覆中/);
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
    assert.equal(input(p).value, code === 'server_restarted' ? '' : '在嗎');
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
  assert.match(text(p, 'reply'), /未送出，請先登入。/);
  assert.equal(p.windows.length, 0);
  await p.press('reply', '離開');
  assert.equal(state(p), 'walk');
  await meet(p); assert.equal(input(p).value, '在嗎');
  input(p).key('Enter'); await pass(); await p.press('reply', 'Discord 登入');
  assert.equal(p.windows.length, 1);
  p.api.signIn('p_a'); p.channel.onmessage({ data: 'done' }); await pass(200);
  assert.deepEqual([state(p), phase(p), input(p).value, p.api.posts().length], ['talk', 'compose', '在嗎', 0]);
  assert.ok(p.document.activeElement === input(p));
  assert.match(p.told.join(), /未送出。/);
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
  assert.match(text(p, 'foot'), /已送達，無回覆/);
});

test('a late answer goes into the record without interrupting the next question to the same person', async () => {
  const p = await inside();
  const { bridge, book } = p.shell;
  const lost = p.api.rule('POST /turns', { after: 'network', hold: true });
  await say(p, '在嗎');
  const history = p.api.turnsOf;
  p.api.turnsOf = (...args) => history(...args).filter((x) => x.id !== 't_1');
  p.api.commit('t_1', '在。');
  lost.release(); await pass(300);
  assert.equal(bridge.remember().unsettled.length, 1);
  await say(p, '門開著嗎？');
  const waiting = book.waiting;
  assert.ok(waiting);
  const acts = thinking(p);
  p.api.turnsOf = history;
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
test('who waits their turn is told how many are before them and about how long, also when only the server is full, until it is written', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  await say(p, '在嗎'); const waits = () => p.$('line').querySelector('.wait')?.textContent;
  let id = 0;
  for (const [data, is] of [[{ position: 3, starts_in: 40 }, '前面還有 3 個行動，約 40 秒。'], [{ position: 2 }, '前面還有 2 個行動。'], [{ position: 0, starts_in: 20 }, '排隊中，約 20 秒。'],
    [{ position: 0, starts_late: true }, '排隊中，比預期久。']]) {
    p.api.streams.at(-1).send(id += 1, 'queued', data); await pass();
    assert.equal(waits(), is);
  }
  await began(p, 't_1');
  assert.doesNotMatch(waits() ?? '', /排隊|前面還有/);
  p.shell.dispose();
});
test('cancelled, sent again at once, refused, taken, and slow: each time it says what it waits for, once, also to who comes back', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  const hold = async (ms) => { const at = p.held.findIndex(([x]) => x === ms); assert.ok(at >= 0, ms); p.held.splice(at, 1)[0][1](); await pass(); };
  await say(p, '在嗎'); await began(p, 't_1');
  assert.equal(note(p), '');
  await p.press('foot', '取消'); p.api.void('t_1', 'cancelled'); p.api.streams.at(-1).now(); await pass(120);
  assert.equal(phase(p), 'compose'); assert.equal(input(p).value, '在嗎');
  assert.equal(text(p, 'foot'), '');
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
  let at = 0;
  const p = await inside({ player: { wall: () => at } });
  p.api.passing = () => { at += 8000; };
  const busy = p.api.rule('POST /turns', { before: LAST_TURN, times: 1e6 });
  await say(p, '門開著嗎'); await pass(3000); busy.times = 0;
  assert.ok(p.api.posts().length > 12); assert.equal(p.api.turnsOf('p_a').length, 0);
  assert.equal(phase(p), 'compose'); assert.equal(input(p).value, '門開著嗎');
  assert.equal(text(p, 'foot'), `未送出。${t('error.last_turn')}`);
  const send = p.$('reply').querySelector('.send'); assert.ok(!send.disabled); send.click(); await pass(160);
  assert.equal(p.api.turnsOf('p_a').length, 1);
  assert.equal(new Set(p.api.posts().map((r) => r.body.client_turn_id)).size, 1);
});

test('sent again and again, and they want no more of it: the words are in the input at once, and nothing is said of it', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  p.api.rule('POST /turns', { before: LAST_TURN, times: 1e6 });
  await say(p, '在嗎'); assert.equal(note(p), t('turn.retrying.last_turn'));
  await p.press('foot', '取消'); await pass(120);
  assert.deepEqual([phase(p), input(p).value, text(p, 'foot')], ['compose', '在嗎', '']);
  const posts = p.api.posts().length; for (const [, go] of p.held.splice(0)) go(); await pass(200);
  assert.equal(p.api.posts().length, posts); assert.equal(p.api.turnsOf('p_a').length, 0);
});

test('the phone was put away while it was sent again: awake, nothing is sent, the words are in the input, and why is said', async () => {
  let at = 0;
  const p = await open({ slow: true, player: { wall: () => at } }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  p.api.rule('POST /turns', { before: LAST_TURN });
  await say(p, '在嗎'); at += 180000; for (const [, go] of p.held.splice(0)) go(); await pass(200);
  assert.deepEqual([p.api.posts().length, phase(p), input(p).value, text(p, 'foot')], [1, 'compose', '在嗎', `未送出。${t('error.late')}`]);
});

test('they want no more of words that may have arrived: that is said', async () => {
  const p = await open({ slow: true }); await p.wake(); p.slow = true; await p.door(); await meet(p);
  p.api.rule('POST /turns', { before: 'network', times: 1e6 });
  await say(p, '在嗎'); await p.press('foot', '取消'); await pass(120);
  assert.equal(phase(p), 'compose'); assert.match(text(p, 'foot'), /^已停止重送。送達未確認。請先核對紀錄，避免重複執行。$/);
});

async function lateCancellation() {
  let at = 0;
  const p = await inside({ scenes: HERE, player: { wall: () => at }, talk: { letterMs: 1e6 } });
  await say(p, '甲'); await began(p, 't_1');
  p.api.signOut(); p.shell.bridge.connect(); await pass(160);
  p.api.void('t_1', 'cancelled');
  const old = p.api.rule(/^GET \/turns(\/t_1)?(\?|$)/, { hold: true, times: 9 });
  p.api.signIn('p_a'); p.shell.bridge.connect(); await pass(200);
  p.api.passing = () => { at += 8000; };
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
  assert.ok(p.shell.book.lines('守門人').some((l) => l.note?.error?.code === 'cancelled'));
  assert.equal(text(p, 'foot'), '');
  p.shell.dispose();
});

test('a cancellation delivered after the next send was refused is still said', async () => {
  const { p, old } = await lateCancellation();
  p.api.rule('POST /turns', { before: LAST_TURN, times: 1e6 });
  await say(p, '乙'); await pass(3000);
  assert.equal(phase(p), 'compose');
  assert.equal(p.api.turnsOf('p_a').length, 1);
  old.release(); await pass(160);
  assert.ok(p.shell.book.lines('守門人').some((l) => l.note?.error?.code === 'cancelled'));
  assert.equal(text(p, 'foot'), `未送出。${t('error.last_turn')}`);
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
  assert.doesNotMatch(text(p, 'foot'), /已取消/);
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

test('they leave in the moment the answer comes: it was not heard, and waits for them; once it was there for them it is', async () => {
  let at = 0;
  for (const [ms, unread] of [[0, true], [499, true], [500, false]]) {
    const p = await open({ now: () => at, freshMs: 500 }); at += 1000; await p.door(); at += 1000; await meet(p); at += 1000;
    await say(p, '在嗎'); at += 1000;
    p.api.commit('t_1', '好。', { passages: PARTS }); p.api.streams.at(-1).now(); await pass(200);
    assert.equal(phase(p), 'compose');                            // (all of it is there at once here)
    at += ms; await p.press('talk', '離開');
    assert.equal(p.shell.talk.about('守門人'), unread ? 'owed' : null, String(ms));
    assert.equal(text(p, 'cue').includes('聽守門人說'), unread, String(ms));
    if (unread) { at += 1000; await meet(p); assert.equal(text(p, 'line'), '他抬起頭。「門還開著。」'); at += 1000; await p.press('talk', '離開'); assert.equal(p.shell.talk.about('守門人'), null); }
    p.shell.dispose();
  }
});

test('they leave before the last page: the answer waits for them, whole', async () => {
  const p = await inside({ talk: { fits: (some) => some.length <= 1 } });
  await say(p, '在嗎'); p.api.commit('t_1', '好。', { passages: PARTS }); p.api.streams.at(-1).now(); await pass(200);
  assert.equal(phase(p), 'read'); assert.match(text(p, 'foot'), /1／2/);
  await p.press('talk', '離開'); assert.equal(p.shell.talk.about('守門人'), 'owed');
  await meet(p); assert.equal(phase(p), 'read'); assert.match(text(p, 'foot'), /1／2/);
});

test('cancelled, and Enter pressed before that is known: it was done all the same, so its answer is what they hear, and nothing goes twice', async () => {
  const p = await inside({ slow: true }); p.api.atOnce = true; p.api.rule('POST /turns', { after: 'network' });
  await say(p, '在嗎'); await p.press('foot', '取消'); await pass(200);
  assert.deepEqual([p.api.count('DELETE /turns/t_1'), p.shell.talk.phase, input(p).value], [1, 'compose', '']);
  input(p).key('Enter'); await pass(120); assert.equal(p.shell.talk.phase, 'compose'); assert.equal(p.api.posts().length, 1);
  p.api.commit('t_1', '「門還開著。」', { passages: [{ kind: 'line', name: '守門人', text: '門還開著。' }] }); await p.wake(); await pass(200);
  assert.equal(p.api.turnsOf('p_a').length, 1); assert.match(p.$('line').textContent, /門還開著。/); assert.equal(p.shell.talk.phase, 'compose'); assert.equal(input(p).value, ''); assert.equal(p.$('foot').textContent, '');
});

test('while the answer is awaited: to stop comes first below the words, what is said of the wait after it; to leave is up beside the name', async () => {
  const p = await inside(); await say(p, '在嗎');
  assert.deepEqual([...p.$('foot').children].map((e) => e.className), ['quiet', 'breath', 'note']);
  assert.equal(p.$('foot').children[0].textContent, '取消');
  assert.ok(!p.$('foot').contains(p.$('btn-leave')) && !p.$('line').contains(p.$('btn-leave')));
});

test('which key goes on is said to whoever used keys last: touched since then, it is not; a phone with a keyboard is told', async () => {
  for (const [last, foot] of [[{ type: 'keydown', key: 'a', code: 'KeyA' }, '1／2空白鍵繼續'], [{ type: 'pointerdown', pointerType: 'touch' }, '1／2繼續'], [{ type: 'pointerdown', pointerType: 'mouse' }, '1／2空白鍵繼續']]) {
    const p = await open({ touch: true, talk: { fits: (some) => some.length <= 1 } }); await p.door(); await meet(p); await say(p, '在嗎');
    p.document.dispatchEvent({ type: 'keydown', key: 'a', code: 'KeyA', target: p.document.body }); p.document.dispatchEvent({ ...last, target: p.document.body });
    p.api.commit('t_1', '好。', { passages: PARTS }); p.api.streams.at(-1).now(); await pass(200); assert.equal(text(p, 'foot'), foot); p.shell.dispose();
  }
});

test('how long the player waits is there to be read out: at first, then not at every step of it, and at once when it takes longer', async () => {
  let at = 1000; const p = await inside({ now: () => at });
  await meet(p); await say(p, '在嗎');
  const said = [], live = p.$('live'); let id = 0; const put = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(live), 'textContent');
  Object.defineProperty(live, 'textContent', { get() { return put.get.call(live); }, set(v) { said.push(v); put.set.call(live, v); }, configurable: true });
  const tell = async (data, ms) => { at += ms; p.api.streams.at(-1).send(id += 1, 'queued', data); await pass(); };
  await tell({ position: 3, starts_in: 60 }, 0); await tell({ position: 3, starts_in: 50 }, 10000); await tell({ position: 2, starts_in: 40 }, 10000);
  assert.equal(said.length, 1); assert.match(said[0], /^前面還有 3 個行動，約/);
  await tell({ position: 1, starts_in: 30 }, 10000); assert.equal(said.length, 2); assert.match(said[1], /前面還有 1 個行動/);
  await tell({ position: 1, starts_late: true }, 1000); assert.equal(said.length, 3); assert.match(said[2], /比預期久/);
  assert.equal(p.$('line').querySelector('.wait').getAttribute('aria-hidden'), null, 'and it can be gone to where it stands');
  await p.press('talk', '離開'); await meet(p); assert.match(live.textContent, /等守門人回覆。.*比預期久/);
});

test('two came to nothing, and the first of them did count after all: what is said does not point to the last one', async () => {
  const p = await inside({ player: { bridge: { recheckDelays: [1e6] } } });
  for (const [i, words] of ['在嗎', '門開了嗎'].entries()) {
    input(p).write(words); input(p).key('Enter'); await pass(120);
    p.api.void(`t_${i + 1}`, 'server_restarted'); p.api.streams.at(-1).now(); await pass(160);
  }
  p.api.commit('t_1', '好。', { passages: PARTS, corrected: { code: 'corrected', message: '' } });
  await p.shell.bridge.connect(); await pass(200);
  const said = p.told.find((x) => x.startsWith('更正'));
  assert.equal(said, describeDelivery('corrected'));
  assert.doesNotMatch(said, /上次|這次|剛才/);
  assert.match(said, /先前/);
});

for (const order of [[1, 2], [2, 1]]) for (const cancelled of [0, 1, 2]) {
  test(`unread answers follow server order ${order}, cancelled: ${cancelled}`, async () => {
    const p = await open(); await p.door();
    const { book, talk } = p.shell;
    for (const seq of order) {
      const e = { submissionId: 's' + seq, turnId: 't_' + seq, seq, kind: 'talk', npc: '守門人', words: '問' + seq,
        zone: 'z-1', settled: true, resumed: true, parts: [tale('答' + seq)], error: { code: 'cancelled' } };
      for (const type of ['turn-start', seq === cancelled ? 'turn-void' : 'turn-done']) {
        talk.turn(type, e, book.event(type, e));
      }
    }
    const lines = book.lines('守門人');
    assert.equal(lines.filter((l) => l.type === 'said').length, 2);
    assert.equal(lines.filter((l) => l.type === 'narration').length, cancelled ? 1 : 2);
    assert.equal(lines.filter((l) => l.note?.error?.code === 'cancelled').length, cancelled ? 1 : 0);
    assert.equal(book.draft('守門人').text, cancelled === 2 ? '問2' : '');
    assert.deepEqual(talk.own().owed.get('守門人'), cancelled === 2 ? undefined : [tale('答2')]);
    p.shell.dispose();
  });
}

test('a delayed confirmation of repeated words cannot restore an older answer', async () => {
  const p = await open(); await p.door();
  const { book, talk } = p.shell;
  const send = (type, seq, extra = {}) => {
    const e = { submissionId: 's' + seq, turnId: 't_' + seq, seq, kind: 'talk', npc: '守門人', words: '問' + seq,
      zone: 'z-1', parts: [tale('答' + seq)], ...extra };
    talk.turn(type, e, book.event(type, e));
  };
  send('turn-start', 2);
  send('turn-done', 1);
  send('turn-done', 2);
  send('turn-known', 3, { known: 's1' });
  assert.deepEqual(talk.own().owed.get('守門人'), [tale('答2')]);
  p.shell.dispose();
});

test('the action field admits 500 code points ending with a supplementary character', async () => {
  const p = await inside();
  await p.press('reply', '說話');
  const action = '看'.repeat(499) + '𠮷';
  assert.ok(input(p).maxLength >= action.length);
  await say(p, action);
  assert.equal(p.api.posts()[0].body.action, action);
});

test('the speech field counts code points after allowing for the speaker and quotes', async () => {
  const p = await inside();
  const words = '看'.repeat(490) + '𠮷';
  assert.ok(input(p).maxLength >= words.length);
  input(p).write(words + '看');
  assert.equal(input(p).value, words);
  await say(p, words);
  assert.equal(p.api.posts()[0].body.action, `我對守門人說：「${words}」`);
});

test('the same suggestion label for two people fills in the words for the current person', async () => {
  const p = await inside({ talk: { firstReply: name => ({ ready: true, label: '出示物品', words: name === '守門人' ? '給你看信' : '給你看皮' }) } });
  await p.press('talk', '離開'); await meet(p, 'smith');
  await p.press('reply', '出示物品');
  assert.equal(input(p).value, '給你看皮');
  assert.equal(p.api.posts().length, 0);
});


draftCases(async () => {
  const p = await inside();
  return { api: p.api, send: (text) => say(p, text), input: () => input(p).value, close: () => p.shell.dispose() };
});

test('R10: an unanswered purchase cannot become undo before or after reconciliation', async () => {
  const p = await inside();
  await say(p, '在嗎'); await answer(p, PARTS, { suggestions: ['問路'] });
  const lost = p.api.rule('POST /turns', { after: 'network', hold: true });
  p.api.rule('POST /turns', { before: 'network', times: 4 });
  const history = p.api.turnsOf;
  await say(p, '買一支箭');
  p.api.turnsOf = (...args) => history(...args).filter((x) => x.id !== 't_2');
  p.api.commit('t_2', '已買');
  lost.release(); await pass(300);
  await p.press('reply', '問路');
  assert.doesNotMatch(text(p, 'foot'), /還原/);
  p.api.turnsOf = history;
  await p.shell.bridge.connect(); await pass(200);
  assert.doesNotMatch(text(p, 'foot'), /還原/);
  assert.equal(input(p).value, '問路');
  assert.equal(p.api.posts().length, 2);
  p.shell.dispose();
});

test('R11: a busy retry never turns a pressed combat move into a draft', async () => {
  const { p, wait, key } = await fighting(); await wait();
  p.slow = true;
  p.api.rule('POST /turns', { before: LAST_TURN });
  key('攻擊').click(); await pass(120);
  assert.equal(p.api.posts().at(-1).status, 503);
  p.window.dispatchEvent({ type: 'pagehide' });
  const saved = JSON.parse(p.window.sessionStorage.getItem('seed.shell.kept.one'));
  assert.equal(saved.turns.unsettled[0].refused, true);
  assert.equal(saved.words?.drafts.length ?? 0, 0);
});
