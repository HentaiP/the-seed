// The way in: the door, signing in in a window of its own, and the steps before a word can be sent.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { t } from '../../web/src/strings.js';
import { SCENES, list, meet, input, open, pass, say } from './page.js';

const HERE = list({ signInHere: true });
const text = (p, id = 'door') => p.$(id).textContent;
const buttons = (p, id = 'door') => p.$(id).querySelectorAll('button').map((b) => b.textContent);
const state = (p) => p.document.body.dataset.state;
const newcomer = (more) => { const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), { character: false, ...more }); return api; };
const asked = { state: 'unanswered', version: null, current_version: 1, question: '可以嗎？', notice: '說明' };

test('nobody signed in: two ways in, the scene is loaded behind the door and waits, and it is not told who is here', async () => {
  const p = await open({ who: null, slow: true, supports: { progress: true } });
  assert.match(text(p), /第 3 區.*北港.*舊碼頭/);
  assert.deepEqual(buttons(p), ['Discord 登入', '先逛逛登入才能說話']);
  assert.equal(state(p), 'door');
  assert.ok(p.iframe.inert);
  assert.deepEqual(p.sceneSaid('pause').at(-1), [true]);
  assert.deepEqual(p.sceneSaid('present').at(-1), ['']);
  p.link.progress(0.4); await pass();
  assert.match(text(p), /載入中 40%/);
  await p.press('door', '先逛逛');                               // before it is ready: the door opens by itself
  assert.match(text(p), /40%/);
  assert.equal(state(p), 'door');
  p.link.progress(1); await pass();
  assert.equal(state(p), 'walk');
  assert.ok(!p.iframe.inert && p.document.activeElement === p.iframe);
  assert.deepEqual([p.sceneSaid('pause').at(-1), p.sceneSaid('present').at(-1)], [[false], ['guard,smith']]);
  assert.equal(text(p, 'arrive'), '舊碼頭');
  assert.deepEqual(p.api.requests.map((r) => r.line).filter((l) => !l.startsWith('GET /session')), []);
});

test('a scene that says nothing of its progress is ready when it has connected; none is made up', async () => {
  const p = await open({ who: null, kit: false });
  await p.press('door', '先逛逛');
  assert.match(text(p), /載入中/);
  assert.doesNotMatch(text(p), /%/);
  p.load(); await pass(120);
  assert.equal(state(p), 'walk');
});

test('signed in, with everything there: one button, a welcome, and the zone’s hour for the scene as an id', async () => {
  const api = playApi({ ids: true });
  api.hours['z-1'] = { period: 'night', weather: 'rain' };
  const p = await open({ api, slow: true });
  assert.deepEqual(buttons(p), ['進場']);
  assert.match(text(p), /舊碼頭・夜晚・雨/);
  await p.door();
  assert.match(text(p, 'arrive'), /舊碼頭/);
  assert.deepEqual(p.sceneSaid('time').at(-1), ['night', 'rain']);
  await p.wake();
  assert.equal(text(p, 'arrive'), '');                           // read: gone, not only out of sight
});

test('how long until dark: said at the door and in the menu, and told anew without taking the button from under a finger', async () => {
  const api = playApi({ ids: true });
  api.hours['z-1'] = { period: 'afternoon', weather: 'rain', ahead: [{ period: 'evening', minutes: 12 }, { period: 'night', minutes: 45 }] };
  const p = await open({ api, slow: true });
  assert.match(text(p), /舊碼頭・午後・雨・約 45 分鐘後天黑/);
  const button = p.$('door').querySelector('button');
  api.hours['z-1'].ahead = [{ period: 'evening', minutes: 10 }, { period: 'night', minutes: 43 }];
  await p.shell.bridge.connect(); await pass(50);
  assert.match(text(p), /約 43 分鐘後天黑/);
  assert.equal(p.$('door').querySelector('button'), button);
  await p.door();
  p.$('btn-menu').click(); await pass();
  assert.match(p.$('menu').textContent, /約 43 分鐘後天黑/);
  const line = p.document.activeElement;                         // the menu stays open: only that line is another
  api.hours['z-1'].ahead = [{ period: 'evening', minutes: 7 }, { period: 'night', minutes: 40 }];
  await p.shell.bridge.connect(); await pass(50);
  assert.match(p.$('menu').textContent, /舊碼頭・午後・雨・約 40 分鐘後天黑/);
  assert.deepEqual([...p.$('menu').querySelectorAll('.piece')].map((x) => x.textContent), ['舊碼頭・', '午後・', '雨・', '約 40 分鐘後天黑']);       // (a line ends between them)
  assert.doesNotMatch(p.$('menu').textContent, /43 分鐘/);
  assert.ok(line !== p.document.body && p.document.activeElement === line);
});

test('the sign-in has a window of its own, whose way back to this page is cut; that it is over is only a reason to ask', async () => {
  const p = await open({ who: null, scenes: HERE });
  await p.press('door', 'Discord 登入');
  const [w] = p.windows;
  assert.deepEqual([p.windows.length, w.args[0], w.opener], [1, '', null]);
  assert.equal(new URL(w.location.href).searchParams.get('return_to'), '/clients/shell/signed-in.html');
  assert.deepEqual(p.went, []);
  const n = p.api.count('GET /session');
  p.channel.onmessage({ data: { player: 'p_b', signed: 'in' } }); await pass(120);
  assert.equal(p.api.count('GET /session'), n + 1);
  assert.deepEqual(buttons(p), ['Discord 登入', '先逛逛登入才能說話']);      // the server says that nobody is
  p.api.signIn('p_a');
  p.channel.onmessage({ data: 'done' }); await pass(160);
  assert.equal(state(p), 'walk');                                // everything was there: straight in
});

test('a sign-in in the page\'s own place that came to nothing: why is said once, and the next one comes back here as well', async () => {
  for (const [code, words] of [['denied', '登入已取消。'], ['not_member', '未加入指定的 Discord 伺服器。'], ['unavailable', '登入服務暫停。'], ['expired', '登入失效，請重新登入。'], ['<b>x', '登入失敗。']]) {
    const p = await open({ who: null, scenes: HERE, popup: false, page: `http://127.0.0.1:8790/clients/shell/?scene=one&login_error=${encodeURIComponent(code)}` });
    assert.equal(p.told.filter((x) => x === words).length, 1, code);
    assert.equal(p.window.location.href, 'http://127.0.0.1:8790/clients/shell/?scene=one');
    await p.door(); await meet(p); await say(p, '在嗎');
    await p.press('reply', 'Discord 登入');
    assert.equal(new URL(p.went[0], 'http://x').searchParams.get('return_to'), '/clients/shell/?scene=one');
    p.shell.dispose();
  }
  // The rest of the address stays letter by letter as it was, for the server compares it so
  for (const query of ['?scene=one&v=a~b', '?v=~day&scene=one&seed=1', '?scene=one&light=']) {
    const p = await open({ who: null, scenes: HERE, popup: false, page: `http://127.0.0.1:8790/clients/shell/${query}&login_error=denied` });
    assert.equal(p.window.location.href, `http://127.0.0.1:8790/clients/shell/${query}`);
    await p.door(); await meet(p); await say(p, '在嗎');
    await p.press('reply', 'Discord 登入');
    assert.equal(new URL(p.went[0], 'http://x').searchParams.get('return_to'), `/clients/shell/${query}`);
    p.shell.dispose();
  }
  // Wherever the parameter came: it goes, and everything else stays as it was written
  for (const [page, left] of [['?login_error=denied&scene=one&v=a~b', '?scene=one&v=a~b'],
    ['?scene=one&login_error=denied&v=~day&seed=1', '?scene=one&v=~day&seed=1'],
    ['?login_error=denied', '']]) {
    const p = await open({ who: null, scenes: HERE, popup: false, page: `http://127.0.0.1:8790/clients/shell/${page}` });
    assert.equal(p.window.location.href, `http://127.0.0.1:8790/clients/shell/${left}`);
    p.shell.dispose();
  }
  const plain = await open({ who: null, scenes: HERE });
  assert.doesNotMatch(plain.told.join(), /登入/);
});

test('no window: the page itself is left, with what was written; not before that is kept, or said that it cannot be', async () => {
  const full = { getItem: () => null, removeItem() {}, setItem(k, v) { if (v.length > 1) throw new Error('quota'); } };
  const p = await open({ who: null, scenes: HERE, popup: false });
  await p.door(); await meet(p); await say(p, '在嗎');
  await p.press('reply', 'Discord 登入');
  assert.equal(new URL(p.went[0], 'http://x').searchParams.get('return_to'), '/clients/shell/?scene=one');
  p.shell.dispose();
  p.api.signIn('p_a');
  const q = await open({ scenes: HERE, api: p.api, who: null, tab: p.window.sessionStorage });
  await q.door();
  assert.match(q.told.join(), /守門人.*草稿/);
  await meet(q);
  assert.equal(input(q).value, '在嗎');
  assert.equal(q.window.sessionStorage.length, 0);
  assert.equal(q.api.posts().length, 0);
  const x = await open({ who: null, scenes: HERE, popup: false, tab: full, slow: true });
  await x.press('door', '先逛逛'); await x.wake(); x.slow = true; await meet(x); await say(x, '在嗎');
  await x.press('reply', 'Discord 登入');
  assert.deepEqual(x.went, []);
  assert.match(x.$('toast').textContent, /離頁會遺失 1 段/);
  await x.press('reply', 'Discord 登入');
  assert.equal(x.went.length, 1);
  assert.doesNotMatch(x.told.join(), /30 分鐘/);                  // nothing was kept: it is not said
});

test('no character, the question about the data, another zone: one after another, and then in', async () => {
  const api = newcomer({ consent: asked, zone: 'z-2', open: ['z-1'] });
  const p = await open({ api, who: null });
  assert.deepEqual(buttons(p), ['繼續', '先逛逛還不能說話']);
  await p.press('door', '繼續');
  assert.match(text(p), /2～24 字/);
  const name = () => p.$('name');
  for (const [wrong, why] of [['', new RegExp(t('create.name.empty'))], ['甲', new RegExp(t('create.name.too_short'))], ['旅人😀', new RegExp(t('create.name.emoji'))]]) {
    name().write(wrong); await p.press('door', '建立角色');
    assert.match(text(p, 'name-error'), why);
    assert.ok(p.document.activeElement === name());
  }
  assert.equal(api.count('POST /character'), 0);
  api.rule('POST /character', { before: [409, 'name_taken'] });
  name().write('旅人甲'); name().key('Enter', { isComposing: true }); await pass();
  assert.equal(api.count('POST /character'), 0);
  name().key('Enter'); await pass(120);
  assert.match(text(p, 'name-error'), new RegExp(t('create.name.taken')));
  assert.equal(name().value, '旅人甲');
  name().key('Enter'); await pass(200);
  assert.ok(p.$('consent-dialog').open);
  assert.ok(p.$('btn-consent-close').hidden);
  p.$('btn-consent-decline').click(); await pass(200);
  assert.ok(!p.$('consent-dialog').open);
  assert.equal(state(p), 'door');
  assert.equal(p.shell.door.view, 'travel');
  await p.press('door', buttons(p)[0]); await pass(200);
  assert.equal(api.player('p_a').zone, 'z-1');
  assert.equal(state(p), 'walk');
});

test('the steps can be left at each of them; what is missing is asked for when a word is to be sent, over the scene', async () => {
  const p = await open({ api: newcomer(), who: null });
  await p.press('door', '繼續'); await p.press('door', '先逛逛'); await pass(80);
  assert.equal(state(p), 'walk');
  await meet(p); await say(p, '在嗎');
  assert.equal(state(p), 'over');
  assert.equal(p.shell.door.view, 'name');
  await p.press('door', '返回');
  assert.equal(state(p), 'talk');
  assert.equal(input(p).value, '在嗎');
  input(p).key('Enter'); await pass();
  p.$('name').write('旅人甲'); p.$('name').key('Enter'); await pass(200);
  assert.equal(state(p), 'talk');
  assert.equal(p.shell.talk.phase, 'compose');
  assert.equal(input(p).value, '在嗎');
  assert.equal(p.api.posts().length, 0);                        // nothing is sent by itself
  assert.match(p.told.join(), /未送出。/);
});

test('an account that is no member: that is said, with another account and the way in without', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a').banned = true;
  const p = await open({ api, who: null });
  await p.press('door', 'Discord 登入');
  assert.equal(p.shell.door.view, 'not_member');
  assert.deepEqual(buttons(p), ['更換帳號', '先逛逛還不能說話']);
  await p.press('door', '更換帳號');
  assert.equal(p.windows.length, 2);
});

test('who is here is not known yet: nothing to choose, neither the sign-in nor the way without it; then what fits', async () => {
  for (const [who, then] of [['p_a', ['進場']], [null, ['Discord 登入', '先逛逛登入才能說話']]]) {
    const api = playApi({ ids: true });
    const late = api.rule('GET /session', { hold: true });
    const p = await open({ api, who });
    assert.deepEqual(buttons(p), []); assert.match(text(p), /北港.*連線中……/); assert.doesNotMatch(text(p), /登入/);
    assert.equal(p.$('door').querySelectorAll('a').at(-1).textContent, '文字版');           // (a way on there is)
    late.release(); await pass(160);
    assert.deepEqual(buttons(p), then); assert.doesNotMatch(text(p), /連線中/);
    p.shell.dispose();
  }
});

test('the server does not say who is here for ten seconds: it is away, one can look around, and it is asked again', async () => {
  const api = playApi({ ids: true });
  const late = api.rule('GET /session', { hold: true });
  const p = await open({ api });
  assert.deepEqual(buttons(p), []);
  const at = p.held.findIndex(([ms]) => ms === 10000); p.held.splice(at, 1)[0][1](); await pass(120);
  assert.equal(p.api.count('GET /session') > 1, true);           // (asked again, and that one is answered)
  late.release(); await pass(120);
  assert.deepEqual(buttons(p), ['進場']);
});

test('the menu offers no sign-in either while nobody knows who is here', async () => {
  const api = playApi({ ids: true }); api.down = true;
  const p = await open({ api }); await p.door(); p.$('btn-menu').click(); await pass();
  assert.ok(!buttons(p, 'menu').some((x) => x.includes('登入'))); assert.match(text(p, 'menu'), /重新連線中/);
  api.down = false; api.signOut(); await p.shell.bridge.connect(); await pass(160);
  assert.ok(buttons(p, 'menu').some((x) => x.startsWith('Discord 登入')));
});

test('the server is away: said at the door, which opens all the same', async () => {
  const api = playApi({ ids: true });
  api.down = true;
  const p = await open({ api });
  assert.match(text(p), /重新連線中/); assert.deepEqual(buttons(p), ['先逛逛連線後才能說話']);       // (whether they are signed in, nobody knows)
  await p.door();
  assert.equal(state(p), 'walk');
});

test('no scene to show: why, and the text client; another try only where it helps', async () => {
  for (const [scenes, more, said, again] of [[list({ closed: true }), {}, 'closed', true], [null, { unread: true }, 'unread', true], [list(), { page: `${new URL(SCENES).origin}/clients/shell/?scene=two` }, 'unknown', false],
    [list({ reviewed: undefined }), {}, 'unreviewed', false], [list({ url: 'https://scenes.example/0123456789abcdef/x', reviewed: '0123456789abcdee' }), {}, 'unreviewed', false]]) {
    const errors = console.error; console.error = () => {};
    const p = await open({ scenes, ...more }).finally(() => { console.error = errors; });
    assert.equal(p.$('door').dataset.code, said);
    assert.equal(buttons(p).includes('重試'), again, said);
    assert.equal(p.$('door').querySelector('a').getAttribute('href'), '/');
    assert.ok(p.iframe === undefined);
    assert.equal(p.api.requests.length, 0);
  }
});

test('the scene is slow or does not connect: said at the door, with another try; it goes when it connects', async () => {
  const p = await open({ who: null, kit: false, frame: { slowMs: 1 } });
  await pass();
  assert.equal(p.$('door').dataset.code, 'slow');
  assert.deepEqual(buttons(p), ['重試', '繼續等']);
  await p.press('door', '繼續等');
  assert.deepEqual(buttons(p), ['Discord 登入', '先逛逛登入才能說話']);
  p.load(); await pass(120);
  await p.door();
  assert.equal(state(p), 'walk');
});

test('who made the scene is said at the door and in the menu: as text, and its address opens elsewhere, knowing nothing of us', async () => {
  const links = (p, id) => p.$(id).querySelectorAll('a');
  const named = '<b>阿海</b>';
  for (const url of ['https://author.example/', null]) {
    const p = await open({ who: null, scenes: list({ author: url ? { name: named, url } : named }) });
    assert.equal(p.$('door').querySelector('.by').textContent, `場景：${named}`);
    assert.equal(p.$('door').querySelectorAll('b').length, 0);
    assert.equal(links(p, 'door').filter((a) => a.textContent === '文字版').length, 1);       // (the way out is there all the same)
    await p.door(); p.$('btn-menu').click(); await pass();
    const row = p.$('menu').querySelectorAll('.item').find((x) => x.textContent.startsWith('場景作者'));
    assert.equal(row.textContent, `場景作者${named}`);
    for (const a of [...links(p, 'door'), ...links(p, 'menu')].filter((x) => x.textContent.includes('阿海'))) {
      assert.deepEqual([a.getAttribute('href'), a.target ?? a.getAttribute('target'), a.rel ?? a.getAttribute('rel')], [url, '_blank', 'noopener noreferrer']);
    }
    assert.equal(links(p, 'menu').filter((x) => x.textContent.includes('阿海')).length, url ? 1 : 0);
    assert.doesNotMatch(JSON.stringify([p.said, p.toScene]), /阿海|author/);
  }
  const p = await open({ who: null });
  assert.doesNotMatch(text(p), /場景：/);
  await p.door(); p.$('btn-menu').click(); await pass(); assert.doesNotMatch(text(p, 'menu'), /場景作者/);
});

test('a step stands in a window, with its name at the head; that the server is away is said in it, above what is pressed', async () => {
  const p = await open({ api: newcomer(), who: null }); await p.press('door', '繼續');
  const win = p.$('door').querySelector('.win'); assert.equal(win.querySelector('.win-head').textContent, '你叫什麼名字？'); assert.ok(win.contains(p.$('name')) && !win.querySelector('.orb'));
  p.shell.door.away(true); const pair = win.querySelector('.pair'); const all = [...pair.parentNode.children]; assert.equal(all[all.indexOf(pair) - 1].textContent, '重新連線中……');
  p.shell.door.away(false); assert.doesNotMatch(text(p), /重新連線/);
});

test('Escape while composing a name belongs to the input method, not the return to the conversation', async () => {
  const p = await open({ api: newcomer(), who: null });
  await p.door(); await meet(p); await say(p, '在嗎');
  assert.equal(p.shell.door.view, 'name');
  for (const fields of [{ isComposing: true }, { keyCode: 229 }]) {
    p.$('name').key('Escape', fields); await pass();
    assert.equal(p.shell.door.view, 'name');
  }
  p.$('name').key('Escape'); await pass();
  assert.equal(state(p), 'talk');
  assert.equal(input(p).value, '在嗎');
});

test('the appearance field admits 200 code points ending with a supplementary character', async () => {
  const p = await open({ api: newcomer(), who: null });
  await p.press('door', '繼續');
  const looks = p.$('looks'), appearance = '衣'.repeat(199) + '𠮷';
  assert.ok(Number(looks.getAttribute('maxLength')) >= appearance.length);
  p.$('name').write('旅人甲');
  looks.write(appearance); looks.key('Enter'); await pass(200);
  assert.equal(p.api.requests.find((r) => r.line === 'POST /character').body.appearance, appearance);
});
