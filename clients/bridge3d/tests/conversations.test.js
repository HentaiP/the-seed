import { draftCases } from '../../web/tests/drafts.js';
// What a scene shows and keeps, with the real bridge and the player API in memory: whose record a turn goes to, what
// becomes of the drafts, and that nothing of one player is left for the next.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { GENERAL, TURN_EVENTS, createConversations } from '../src/conversations.js';
import { REPLY, finish, page } from './page.js';
import { playApi, settle } from '../../web/tests/play-api.js';

/** A scene in z-1 with two characters, wired as a scene wires it; `say` is what pressing Enter does. */
function scene({ kept = null, ...options } = {}) {
  const w = page(options);
  const book = createConversations({ names: ['守門人', '鐵匠'], zone: 'z-1', kept });
  for (const type of TURN_EVENTS) w.bridge.on(type, (e) => book.event(type, e));
  w.book = book;
  w.say = async (name, text, mode = 'talk') => {
    if (text !== undefined) book.write(name, { mode, text });
    const taken = book.take(name);
    try {
      await (taken.mode === 'talk' ? w.bridge.talk(name, taken.text) : w.bridge.act(taken.text, { near: name }));
    } catch (err) { book.giveBack(taken); return err.code; }
    await settle();
    return null;
  };
  w.play = () => { const out = []; for (let n = book.next(); n; n = book.next()) out.push(n); return out; };
  w.told = (name) => book.lines(name).map((l) => (l.note ? l.note.type : `${l.who ? `${l.who}：` : ''}${l.text}`));
  return w;
}
const nothing = (w) => ['守門人', '鐵匠', GENERAL].every((n) => !w.book.lines(n).length && !w.book.draft(n).text) && !w.book.pending && !w.book.waiting;

test('a turn: the words, then the pieces one at a time, in the record of who was spoken to', async () => {
  const w = scene();
  await w.bridge.connect();
  w.book.greet('守門人', '「早。」');
  w.book.greet('守門人', '「早。」');
  assert.equal(await w.say('守門人', '在嗎'), null);
  assert.deepEqual([w.book.waiting.name, w.book.waiting.received, w.book.draft('守門人').text], ['守門人', false, '']);
  await finish(w);
  assert.equal(w.book.waiting, null);
  assert.deepEqual(w.told('守門人'), ['「早。」', '在嗎']);
  assert.deepEqual(w.play().map((n) => [n.name, n.done ?? n.part.kind]), [['守門人', 'narration'], ['守門人', 'line'], ['守門人', true]]);
  assert.deepEqual(w.told('守門人'), ['「早。」', '在嗎', '他抬起頭。', '守門人：門還開著。']);
  assert.deepEqual(w.told('鐵匠'), []);
  w.bridge.close();
});

test('2: another player finds nothing: no record, no draft, nothing waiting to be shown', async () => {
  for (const change of ['expired', 'other tab']) {
    const w = scene();
    await w.bridge.connect();
    await w.say('守門人', '我的秘密');
    await finish(w);                                           // arrived, not shown yet
    w.book.write('鐵匠', { text: '還沒送出的字' });
    await w.say('守門人', '第二句');
    assert.ok(w.book.pending && w.book.waiting);
    if (change === 'expired') {                                // what the server said is gone; the words not sent wait for whose they are
      w.api.signOut(); w.api.streams.at(-1).drop(); await settle();
      assert.deepEqual([w.told('守門人'), w.book.pending, w.book.waiting, w.book.draft('鐵匠').text], [[], false, null, '還沒送出的字']);
    }
    w.api.signIn('p_b');
    await w.bridge.connect();
    await settle();
    assert.ok(nothing(w), change);
    w.bridge.close();
  }
});

test('2: words of a send that fails after the player changed are not put back for the next one', async () => {
  const w = scene();
  await w.bridge.connect();
  await settle();
  const post = w.api.rule('POST /turns', { hold: true, after: 'network' });
  const sending = w.say('守門人', '我的秘密');
  await settle();
  w.api.signIn('p_b');
  await w.bridge.connect();
  post.release();
  await sending;
  await settle();
  assert.ok(nothing(w));
  w.bridge.close();
});

test('5: a send that had arrived, on a server that says so: out of the input; what the player wrote since stays', async () => {
  for (const [typed, left] of [[null, ''], ['在嗎？我換句話說', '在嗎？我換句話說']]) {
    const w = scene({ api: playApi({ ids: true }) });
    await w.bridge.connect();
    w.api.rule('POST /turns', { after: 'network' });
    w.api.rule('GET /turns', { times: 1, before: 'network' });
    if (typed) w.bridge.on('turn-failed', () => w.book.write('守門人', { text: typed }));
    assert.equal(await w.say('守門人', '在嗎'), 'network');
    await settle(80);
    assert.equal(w.book.draft('守門人').text, left);           // already while it runs
    await finish(w);
    w.play();
    assert.deepEqual(w.told('守門人'), ['在嗎', '他抬起頭。', '守門人：門還開著。']);      // once
    assert.equal(w.book.draft('守門人').text, left);
    assert.equal(w.api.turnsOf('p_a').length, 1);
    w.bridge.close();
  }
});

test('5: on a server that cannot say so unknown words stay in the record and are not sent again', async () => {
  for (const end of ['committed', 'voided']) {
    const w = scene({ recheckDelays: [], api: playApi() });
    await w.bridge.connect();
    w.api.rule('POST /turns', { after: 'network' });
    w.api.rule('POST /turns', { times: 4, before: 'network' });
    assert.equal(await w.say('守門人', '在嗎'), 'network');
    await settle(80);
    if (end === 'committed') await finish(w);
    else { w.api.void('t_1'); w.api.streams.at(-1).now(); await settle(); }
    w.play();
    const story = w.told('守門人');
    assert.equal(w.book.draft('守門人').text, '');
    assert.ok(story.includes('failed'));
    assert.equal(await w.say('守門人', '在嗎'), 'checking');
    assert.equal(w.api.posts().length, 1);
    assert.equal(w.api.turnsOf('p_a').length, 1);
    w.bridge.close();
  }
});

test('5: signed out in between, an unidentified send stays in the record only', async () => {
  const w = scene({ api: playApi() });
  await w.bridge.connect();
  w.api.rule('POST /turns', { after: 'network' });
  w.api.rule('POST /turns', { times: 4, before: 'network' });
  await w.say('守門人', '在嗎');
  await settle(80);
  await finish(w);
  w.api.signOut();
  await w.bridge.connect();
  w.api.signIn('p_a');
  await w.bridge.connect();
  await settle();
  assert.deepEqual([w.told('守門人'), w.book.draft('守門人').text], [['在嗎', 'failed'], '']);
  assert.equal(await w.say('守門人', '在嗎'), 'checking');
  assert.equal(w.api.posts().length, 1);
  assert.equal(w.api.turnsOf('p_a').length, 1);
});

test('6: a turn taken up goes to the character it was said to, or to nobody', async () => {
  for (const [action, name] of [['我對鐵匠說：「劍好了嗎」', '鐵匠'], ['看看四周', GENERAL], ['我對路人說：「你好」', GENERAL]]) {
    const w = scene();
    w.api.otherTab('p_a', action);
    w.api.rule('GET /turns/t_1', { before: 'network' });
    await w.bridge.connect();
    assert.equal(w.book.waiting, null);                        // nobody is thinking before it is known who
    await settle();
    assert.equal(w.book.waiting.name, name);
    await finish(w);
    w.play();
    for (const other of ['守門人', '鐵匠', GENERAL]) assert.equal(w.book.lines(other).length > 0, other === name, `${action} ${other}`);
    w.bridge.close();
  }
});

test('7: a turn in another zone is not shown here, taken up or sent from a page that believed the player was here', async () => {
  const w = scene();
  w.api.player('p_a').zone = 'z-2';
  w.api.otherTab('p_a', '我對守門人說：「在嗎」');
  await w.bridge.connect();
  await settle();
  await finish(w);
  assert.equal(w.of('turn-done').length, 1);
  assert.ok(nothing(w));
  w.bridge.close();
  const v = scene();
  v.api.accepts = null;                                          // (a server that is not told the zone)
  await v.bridge.connect();
  await settle();
  Object.assign(v.api.player('p_a'), { zone: 'z-2', version: 4 });
  await v.say('守門人', '在嗎');
  await finish(v);
  assert.ok(nothing(v));
  v.bridge.close();
});

test('8: voided, then corrected: one record, without the notice and without the words back in the input', async () => {
  for (const [typed, left] of [[null, ''], ['別的話', '別的話']]) {
    const w = scene({ recheckDelays: [] });
    await w.bridge.connect();
    await w.say('守門人', '走回村子', 'act');
    w.api.void('t_1');
    w.api.streams[0].now();
    await settle();
    assert.deepEqual(w.told('守門人'), ['走回村子', 'void']);
    assert.equal(w.book.draft('守門人').text, '');
    if (typed) w.book.write('守門人', { text: typed });
    w.api.commit('t_1', REPLY, { corrected: { code: 'corrected', message: '' } });
    await w.bridge.connect();
    await settle();
    w.play();
    assert.deepEqual(w.told('守門人'), ['走回村子', '他抬起頭。', '守門人：門還開著。']);
    assert.equal(w.book.draft('守門人').text, left);
    w.bridge.close();
  }
});

test('12: words given back go to whoever they were for, in the same mode, never over something newer', async () => {
  const w = scene();
  await w.bridge.connect();
  w.api.rule('POST /turns', { hold: true, before: [429, 'rate_limited'] });
  const sending = w.say('守門人', '走回村子', 'act');
  await settle();
  w.book.write('鐵匠', { text: '' });                          // the player went to another character meanwhile
  w.api.releaseAll();
  await sending;
  assert.deepEqual([w.book.draft('守門人').mode, w.book.draft('守門人').text], ['act', '走回村子']);
  assert.equal(w.book.draft('鐵匠').text, '');
  w.api.rule('POST /turns', { before: [429, 'rate_limited'] });
  const again = w.say('守門人');                               // sent again as it was: still an action
  w.book.write('守門人', { text: '新的字' });
  await again;
  assert.equal(w.api.posts().at(-1).body.action, '走回村子');
  assert.equal(w.book.draft('守門人').text, '新的字');
  assert.deepEqual(w.told('守門人').slice(-2), ['走回村子', 'failed']);
  w.bridge.close();
});

test('refused before it was sent: the words stay in the input and nothing is recorded', async () => {
  const w = scene();
  await w.bridge.connect();
  assert.equal(await w.say('守門人', '字'.repeat(501)), 'invalid_action');
  assert.equal(w.book.draft('守門人').text.length, 501);
  assert.deepEqual(w.told('守門人'), []);
  w.bridge.close();
});

test('8: words given back that could not be sent again are still those of the voided turn', async () => {
  const w = scene({ recheckDelays: [] });
  await w.bridge.connect();
  await w.say('守門人', '走回村子', 'act');
  w.api.void('t_1');
  w.api.streams[0].now();
  await settle();
  const taken = w.book.take('守門人');                         // Enter, and the bridge refuses (offline): put back
  assert.equal(w.book.giveBack(taken), true);
  w.api.commit('t_1', REPLY, { corrected: { code: 'corrected', message: '' } });
  await w.bridge.connect();
  await settle();
  assert.equal(w.book.draft('守門人').text, '');
});

test('2-9: a doubtful void never returns to the input, in either mode', async () => {
  for (const [mode, text] of [['talk', '在嗎'], ['act', '走回村子']]) {
    const w = scene({ recheckDelays: [] });
    await w.bridge.connect();
    await w.say('守門人', text, mode);
    w.api.void('t_1');
    w.api.streams[0].now();
    await settle();
    assert.equal(w.book.draft('守門人').text, '');
    assert.equal(w.api.posts().length, 1);
    w.api.commit('t_1', REPLY, { corrected: { code: 'corrected', message: '' } });
    await w.bridge.connect();
    await settle();
    w.play();
    assert.equal(w.book.draft('守門人').text, '');
    assert.deepEqual(w.told('守門人'), [text, '他抬起頭。', '守門人：門還開著。']);
    w.bridge.close();
  }
});

test('a long record drops its oldest; pieces come out one at a time, then the end', () => {
  const book = createConversations({ names: ['守門人'], zone: 'z-1', keep: 3 });
  const about = (n) => ({ submissionId: `n${n}`, npc: '守門人', kind: 'talk', words: `話${n}`, zone: 'z-1' });
  const said = (text) => ({ kind: 'narration', text });
  book.event('turn-start', about(1));
  book.event('turn-part', { ...about(1), parts: [said('一'), said('二')] });
  book.event('turn-done', { ...about(1), parts: [said('一'), said('二')] });
  assert.equal(book.next().part.text, '一');
  assert.deepEqual(book.lines('守門人').map((l) => l.text), ['話1', '一']);
  assert.equal(book.next().part.text, '二');
  assert.equal(book.next().done, true);
  assert.equal(book.next(), null);
  for (const n of [2, 3, 4]) book.event('turn-start', about(n));
  assert.deepEqual(book.lines('守門人').map((l) => l.text), ['話2', '話3', '話4']);
});

test('the view changed: what the server said goes, words not sent stay; for another player they go too', async () => {
  for (const who of ['p_a', 'p_b']) {
    const w = scene();
    await w.bridge.connect();
    await w.say('守門人', '在嗎');
    await finish(w);
    w.play();
    w.book.write('守門人', { mode: 'talk', text: '還沒送的' });
    w.api.rule('POST /turns', { before: [429, 'rate_limited'] });
    const sending = w.say('鐵匠', '太快');                      // refused, and something else is typed there by then
    w.book.write('鐵匠', { mode: 'talk', text: '別的字' });
    assert.equal(await sending, 'rate_limited');
    const told = [];
    for (const type of TURN_EVENTS) w.bridge.on(type, () => told.push([type, w.told('守門人'), w.told('鐵匠'), w.book.draft('守門人').text]));
    w.api.signIn(who);
    await w.bridge.act('走').catch(() => {});                  // refused: view_changed
    const first = told.find(([type]) => type === 'identity');
    assert.deepEqual(first, ['identity', [], ['太快', 'failed'], '還沒送的']);
    await settle(80);
    if (who === 'p_a') assert.deepEqual([w.book.draft('守門人').text, w.book.draft('鐵匠').text, w.told('鐵匠')], ['還沒送的', '別的字', ['太快', 'failed']]);
    else assert.ok(nothing(w));
    assert.equal(w.api.turnsOf(who).length, who === 'p_a' ? 1 : 0);
  }
});

test('the view changed while a send waits: the record changes only when its turn is found', async () => {
  for (const arrived of [false, true]) {
    const w = scene();
    await w.bridge.connect();
    await settle();
    w.holdNaps = true;
    w.api.rule('POST /turns', arrived ? { after: 'network' } : { before: 'network' });
    const sending = w.say('守門人', '在嗎');
    await settle();
    w.api.signIn('p_a');
    if (arrived) w.api.commit('t_1', REPLY);
    w.holdNaps = false;
    const looked = w.bridge.connect();
    assert.equal(await sending, 'view_changed');
    assert.equal(w.book.draft('守門人').text, '');
    await looked;
    await settle(80);
    w.play();
    assert.equal(w.book.draft('守門人').text, '');
    assert.deepEqual(w.told('守門人'), arrived ? ['在嗎', '他抬起頭。', '守門人：門還開著。'] : ['在嗎', 'failed']);
    assert.equal(w.api.posts().length, 1);
  }
});

test('the sign-in is over when a send comes: it failed, was not sent, and its words are there for the same player only', async () => {
  for (const who of ['p_a', 'p_b']) {
    const w = scene();
    await w.bridge.connect();
    await settle();
    w.api.signOut();
    assert.equal(await w.say('守門人', '在嗎'), 'signed_out');
    assert.deepEqual(w.of('turn-failed').map((e) => [e.error.code, e.uncertain]), [['signed_out', false]]);
    assert.equal(w.of('turn-interrupted').length, 0);
    assert.equal(w.book.draft('守門人').text, '在嗎');
    w.api.signIn(who);
    await w.bridge.connect();
    await settle();
    assert.equal(w.book.draft('守門人').text, who === 'p_a' ? '在嗎' : '');
    assert.equal(w.api.posts().filter((r) => r.status === 202).length, 0);
    w.bridge.close();
  }
});

test('the sign-in is over after an answer was lost: that is not said to be unsent, and is settled when they are back', async () => {
  const w = scene();
  await w.bridge.connect();
  await settle();
  w.holdNaps = true;
  w.api.rule('POST /turns', { after: 'network' });
  const sending = w.say('守門人', '在嗎');
  await settle();
  w.api.signOut();
  w.wake();
  assert.equal(await sending, 'signed_out');
  assert.equal(w.of('turn-failed')[0].uncertain, true);
  w.api.commit('t_1', REPLY);
  w.holdNaps = false;
  w.api.signIn('p_a');
  await w.bridge.connect();
  await settle(80);
  w.play();
  assert.deepEqual([w.told('守門人'), w.book.draft('守門人').text], [['在嗎', '他抬起頭。', '守門人：門還開著。'], '']);
  assert.equal(w.api.turnsOf('p_a').length, 1);
});

test('the page is left to sign in: the next one has what was not settled, as plain data, for the same player only', async () => {
  for (const who of ['p_a', 'p_b']) {
    const w = scene();
    await w.bridge.connect();
    assert.deepEqual([w.book.unsent(), w.bridge.remember().open], [null, []]);
    w.book.write('鐵匠', { mode: 'act', text: '看看劍' });
    await w.say('守門人', '在嗎');
    w.api.signOut();
    w.api.streams.at(-1).drop();
    await settle();
    const [recall, kept] = JSON.parse(JSON.stringify([w.bridge.remember(), w.book.unsent()]));
    w.bridge.close();
    w.api.commit('t_1', REPLY);                                // over while they were away
    const v = scene({ api: w.api, who: null, recall, kept });
    await v.bridge.connect();
    assert.equal(v.bridge.state.status, 'login');
    assert.deepEqual(v.bridge.remember().open.map((e) => e.turnId), ['t_1']);       // not signed in yet: still there to be kept
    w.api.signIn(who);
    await v.bridge.connect();
    await settle(80);
    v.play();
    if (who === 'p_a') {
      assert.deepEqual(v.told('守門人'), ['在嗎', '他抬起頭。', '守門人：門還開著。']);
      assert.deepEqual([v.book.draft('鐵匠').mode, v.book.draft('鐵匠').text], ['act', '看看劍']);
    } else assert.ok(nothing(v));
    assert.equal(w.api.posts().length, 1);
    v.bridge.close();
  }
});

test('left with words that could not go back, and a send nobody answered: the next page has both, and finds the turn', async () => {
  const w = scene();
  await w.bridge.connect();
  await settle();
  w.api.rule('POST /turns', { before: [429, 'rate_limited'] });
  const first = w.say('鐵匠', '太快');
  w.book.write('鐵匠', { mode: 'talk', text: '別的字' });
  await first;
  w.holdNaps = true;
  w.api.rule('POST /turns', { after: 'network' });
  const sending = w.say('守門人', '在嗎');
  await settle();
  w.api.signOut();
  w.wake();
  await sending;
  const [recall, kept] = JSON.parse(JSON.stringify([w.bridge.remember(), w.book.unsent()]));
  w.api.signIn('p_a');
  const v = scene({ api: w.api, who: null, recall, kept });
  assert.deepEqual([v.told('鐵匠'), v.book.draft('鐵匠').text, v.book.draft('守門人').text], [['太快', 'failed'], '別的字', '']);
  await v.bridge.connect();
  await settle(80);
  await finish(v);
  v.play();
  assert.deepEqual([v.told('守門人'), v.book.draft('守門人').text], [['在嗎', '他抬起頭。', '守門人：門還開著。'], '']);
  assert.equal(w.api.turnsOf('p_a').length, 1);
});

test('guests: whose words are here is only what the server says; what is written meanwhile is another\u2019s, and what is still on its way finds its way', () => {
  const book = createConversations({ names: ['A'], zone: 'z', guests: true });
  book.confirm();
  book.write('A', { text: 'theirs' });
  const away = book.take('A');                                 // sent, and what became of it is not known yet
  book.event('identity', { reason: 'signed_out' });
  assert.deepEqual([book.owned, book.draft('A').text], [false, '']);
  book.write('A', { text: 'a guest' });
  assert.equal(book.giveBack(away), false);
  assert.equal(book.aside.drafts[0][1].text, 'theirs');
  book.event('identity', { reason: 'signed_out' });             // said again, before anybody was confirmed
  assert.equal(book.aside.drafts[0][1].text, 'theirs');
  assert.equal(book.draft('A').text, 'a guest');
  book.write('A', { text: '' });
  assert.deepEqual(book.confirm(), ['A']);
  assert.equal(book.draft('A').text, 'theirs');
  // taken before, and given back only after they were confirmed again: it is the same player
  const late = book.take('A');
  book.event('identity', { reason: 'view_changed' }); book.confirm();
  assert.equal(book.giveBack(late), true);
  assert.equal(book.draft('A').text, 'theirs');
  // somebody else: nothing of it, wherever it still was
  const never = book.take('A');
  book.event('identity', { reason: 'signed_out' }); book.event('identity', { reason: 'player_changed' }); book.confirm();
  assert.equal(book.giveBack(never), false);
  assert.deepEqual([book.aside, book.draft('A').text], [null, '']);
});

test('what was kept has two drafts for one character, as nobody here writes it: the later one is in the record, nothing breaks', () => {
  const draft = (text) => ['鐵匠', { mode: 'talk', text, from: null }];
  const book = createConversations({ names: ['守門人', '鐵匠'], zone: 'z-1', kept: { drafts: [draft('前一句'), draft('後一句')], failed: [] } });
  assert.equal(book.draft('鐵匠').text, '前一句');
  assert.deepEqual(book.lines('鐵匠').map((l) => [l.type, l.text]), [['said', '後一句'], ['note', undefined]]);
});

test('a scene of several zones: what was said stays with whom it was said to, in their zone only', () => {
  const book = createConversations({ names: new Map([['守門人', 'z-1'], ['磨坊主', 'z-2']]), zone: 'z-1' });
  const turn = (id, npc, zone) => ({ submissionId: id, npc, near: null, kind: 'talk', words: `話${id}`, zone, resumed: false });
  assert.deepEqual([['a', '守門人', 'z-1'], ['b', '磨坊主', 'z-2'], ['c', '守門人', 'z-2'], ['d', '守門人', 'z-9']].map((x) => book.event('turn-start', turn(...x))), ['守門人', '磨坊主', GENERAL, null]);
  assert.deepEqual(['守門人', '磨坊主', GENERAL].map((name) => book.lines(name).map((l) => l.text)), [['話a'], ['話b'], ['話c']]);
});

test('older drafts and failed entries follow the scene name after whitespace folding', () => {
  const name = '林\u3000安';
  const words = { drafts: [[name, { mode: 'talk', text: '草稿', from: null }]],
    failed: [{ id: 'n1', name, kind: 'talk', words: '上一句', origins: [], note: { type: 'failed', error: {}, uncertain: false } }] };
  for (const guests of [true, false]) {
    const book = createConversations({ names: ['林 安'], guests, ...(guests ? { theirs: words } : { kept: words }) });
    if (guests) book.confirm();
    assert.equal(book.draft('林 安').text, '草稿');
    assert.equal(book.unsent().failed[0].name, '林 安');
    assert.ok(book.lines('林 安').length);
  }
});

test('regression: conversations route a folded talk name to the original scene name', async () => {
  const name = '林\u3000安';
  const w = page({ npcNames: [name] });
  const book = createConversations({ names: [name], zone: 'z-1' });
  for (const type of TURN_EVENTS) w.bridge.on(type, (e) => book.event(type, e));
  await w.bridge.connect();
  await w.bridge.talk(name, '早');
  await settle();
  assert.equal(book.waiting.name, name);
  assert.deepEqual(book.lines(name).map((l) => l.text), ['早']);
  assert.deepEqual(book.lines(GENERAL), []);
});

test('regression: conversations keep an action when the guest says the same words', () => {
  const book = createConversations({ names: ['A'], zone: 'z', guests: true });
  book.confirm();
  book.write('A', { mode: 'act', text: '走' });
  book.event('identity', { reason: 'signed_out' });
  book.write('A', { mode: 'talk', text: '走' });
  book.confirm();
  assert.deepEqual([book.draft('A').mode, book.draft('A').text], ['talk', '走']);
  assert.deepEqual(book.unsent().failed.map(({ kind, words }) => [kind, words]), [['act', '走']]);
});

test('a move beside the input does not supersede words given back from an earlier turn', () => {
  const book = createConversations({ zone: 'z' });
  const ask = { submissionId: 'a', zone: 'z', kind: 'act', words: '門幾點開？', seq: 1 };
  const rest = { submissionId: 'b', zone: 'z', kind: 'act', words: '住宿', seq: 2 };
  for (const late of [false, true]) {
    book.clear();
    book.event('turn-start', ask);
    if (!late) book.event('turn-void', ask);
    book.take(GENERAL, { mode: 'act', text: rest.words });
    book.event('turn-start', rest);
    book.event('turn-done', { ...rest, parts: [] });
    if (late) book.event('turn-void', ask);
    assert.equal(book.draft(GENERAL).text, ask.words);
  }
});

test('a move beside the input is not a draft if voided while away', async () => {
  const w = scene();
  await w.bridge.connect();
  w.book.take(GENERAL, { mode: 'act', text: '住宿' });
  await w.bridge.act('住宿', { near: GENERAL });
  await settle();
  const [recall, kept] = JSON.parse(JSON.stringify([w.bridge.remember(), w.book.unsent()]));
  w.bridge.close();
  w.api.void('t_1');
  const v = scene({ api: w.api, recall, kept });
  await v.bridge.connect();
  await settle(80);
  assert.deepEqual(v.told(GENERAL), ['住宿', 'void']);
  assert.equal(v.book.draft(GENERAL).text, '');
  v.bridge.close();
});

test('a legacy server corrects the zone while waiting: the record and its reply follow', async () => {
  const w = page();
  w.api.accepts = null;
  const book = createConversations({ names: new Map([['守門人', 'z-1'], ['磨坊主', 'z-2']]) });
  const waiting = [];
  for (const type of TURN_EVENTS) w.bridge.on(type, (e) => {
    book.event(type, e);
    if (type === 'turn-progress' && e.zone === 'z-2') waiting.push(book.waiting?.name);
  });
  await w.bridge.connect();
  Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 4 });
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  await finish(w);
  while (book.next()) { /* show the reply */ }
  assert.deepEqual([...new Set(waiting)], [GENERAL]);
  assert.deepEqual(book.lines('守門人'), []);
  assert.deepEqual(book.lines(GENERAL).map((l) => l.text), ['在嗎', '他抬起頭。', '門還開著。']);
  w.bridge.close();
});

test('a scene accepts an iterable cast in its zone', () => {
  const book = createConversations({ names: new Set(['A']), zone: 'z' });
  assert.equal(book.event('turn-start', { submissionId: 'a', npc: 'A', zone: 'z', kind: 'talk', words: 'Hi' }), 'A');
});

test('a turn corrected to a scene zone with no characters stays in general history', () => {
  const book = createConversations({ names: new Map([['A', 'z-1']]), zones: ['z-1', 'z-2'] });
  const turn = { submissionId: 'a', npc: 'A', zone: 'z-1', kind: 'talk', words: 'Hi' };
  book.event('turn-start', turn);
  book.event('turn-done', { ...turn, zone: 'z-2', parts: [
    { kind: 'narration', text: 'He looks up.' }, { kind: 'line', who: 'A', text: 'Hello.' },
  ] });
  while (book.next()) { /* show the reply */ }
  assert.deepEqual(book.lines('A'), []);
  assert.deepEqual(book.lines(GENERAL).map((l) => l.text), ['Hi', 'He looks up.', 'Hello.']);
  assert.equal(book.event('turn-start', { ...turn, submissionId: 'b', zone: 'z-3' }), null);
});

for (const end of ['turn-done', 'turn-void']) test('R8: a later sequence cannot consume another submission’s identical draft on ' + end, () => {
  const book = createConversations({ zone: 'z' });
  const first = { submissionId: 'a', zone: 'z', kind: 'act', words: '問路', seq: 1 };
  const next = { ...first, submissionId: 'b', seq: 2, resumed: true, settled: true };
  book.event('turn-start', first);
  book.event('turn-void', first);
  book.event('turn-start', next);
  book.event(end, { ...next, parts: [] });
  assert.equal(book.draft(GENERAL).text, first.words);
  book.event('turn-done', { ...first, parts: [] });
  assert.equal(book.draft(GENERAL).text, '');
});

test('R8: once offered, a replayed cancellation is a draft even across reloads', () => {
  const book = createConversations({ zone: 'z' });
  const first = { submissionId: 'a', zone: 'z', kind: 'act', words: '問路', seq: 1, resumed: true, settled: true };
  book.event('turn-start', first);
  book.event('turn-void', first);
  assert.equal(book.draft(GENERAL).text, first.words);
  const restored = createConversations({ zone: 'z', kept: book.unsent() });
  for (const page of [book, restored]) {
    const other = { ...first, submissionId: 'b', seq: 2 };
    page.event('turn-start', other);
    page.event('turn-done', { ...other, parts: [] });
    assert.equal(page.draft(GENERAL).text, first.words);
  }
});


draftCases(async () => {
  const w = scene({ api: playApi({ ids: true }), recheckDelays: [] });
  await w.bridge.connect();
  return { api: w.api, send: (text) => w.say('守門人', text), input: () => w.book.draft('守門人').text, close: () => w.bridge.close() };
});

test('R11: a lookup-only press is not a refusal on reload', async () => {
  const w = scene({ api: playApi({ ids: true }), recheckDelays: [] });
  await w.bridge.connect();
  await w.say('守門人', '買一支箭');
  w.api.void('t_1', 'internal');
  w.api.streams.at(-1).now(); await settle(100);
  assert.equal(await w.say('守門人', '買一支箭'), 'checking');
  const recall = w.bridge.remember();
  w.bridge.close();
  assert.equal(recall.unsettled[0].refused, false);
  const next = scene({ api: w.api, who: null, recall });
  await next.bridge.connect();
  assert.equal(await next.say('守門人', '買一支箭'), 'checking');
  assert.equal(next.api.posts().length, 1);
  next.bridge.close();
});
