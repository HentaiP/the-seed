// The page around a scene. Who is signed in, what is said, every word of the server, the voice and the notices are here;
// the scene is somebody else's program in a frame of another origin (scene-frame.js) and is told codes and switches. It has
// the whole window; what is ours lies over it, and is all there is as long as it is open (keyboard.js).
//
//   the door   before the scene, while it loads: sign in, or look around first (door.js)
//   walking    the scene, a menu button, and a button beside whoever the player stands with
//   a talk     over the lower part of the picture (talk.js)

import { LOGIN_PATH } from '../../web/src/api.js';
import { applyI18n } from '../../web/src/dom.js';
import { t } from '../../web/src/strings.js';
import { together } from '../../web/src/util.js';
import { GENERAL } from '../../bridge3d/src/conversations.js';
import { describeError, describeHere } from '../../bridge3d/src/messages.js';
import { createConsent } from './consent.js';
import { PUT_AWAY, describeDelivery } from './delivery.js';
import { STEPS, createDoor } from './door.js';
import { createKeyboard } from './keyboard.js';
import { createPlayer } from './player.js';
import { slug } from './protocol.js';
import { createSceneFrame } from './scene-frame.js';
import { readScene } from './scenes.js';
import { createSignIn, whyNot } from './sign-in.js';
import { createSpeech } from './speech.js';
import { createTalk } from './talk.js';
import { button, calm, el, outside, p, watchViewport } from './view.js';

const TEXT_CLIENT = '/';
const TOAST_MS = [3200, 90, 12000];     // how long a word of ours stays: at least, more per character, at most
const ARRIVE_MS = [4200, 3000];         // where one is: fading in and out, or only there
const LEAVE_MS = 500;                   // of the door, going
const ASK_MS = 20000;                   // and one that a second press is waited for after
const TOLD_MS = 1200;                   // between saying what is kept, and going
const NOTICES = 10;                     // announcements kept to be read again
const STALL_MS = 45000;                 // a scene that has said hello and gets no further
const LIST_MS = 60000;                 // how often an open page looks whether its scene was closed
const TROUBLE = {
  unread: '場景清單載入失敗。',
  unknown: '找不到這個場景。',
  closed: '3D 場景暫時關閉。',
  unreviewed: '場景尚未開放。',
  bad_list: '無法開啟場景，請通知營運者。',
  same_site: '場景未通過安全檢查，請通知營運者。',
  slow: '場景尚未回應。',
  failed: '場景載入失敗。',
  lost: '尚未連上場景。重試會回到起點。',
  newer: '場景已更新。',
  version: '場景版本不符，無法開啟。',
  flood: '場景異常，已關閉。',
  grab: '場景已關閉。草稿未送出。',
};
const AGAIN = new Set(['slow', 'lost', 'failed']);
const WAIT = new Set(['slow', 'lost']);
/** From where on the words cover the picture, a share of its height: one number for each layout, so that it says nothing about what is written. */
const CLEAR = { desk: 0.72, phone: 0.56, side: 0.46, keys: 0.62, squat: 0.3 };
const RELOAD = new Set(['unread', 'closed']);
/** The scene's own things, as the menu calls them, and the key that opens them in the scene. */
const OWN = [['map', '地圖', 'M'], ['quests', '本層任務', 'L'], ['bag', '背包', 'B'], ['skills', '技能', 'K'], ['places', '鳥瞰地點', 'O'], ['weather', '風向與天氣', ''], ['settings', '聲音與畫質', '']];

/** Put the scene the address asks for on the page. Returns `{ dispose }`, and for tests what it is made of. */
export function startShell(list, { unread = false, readList = null, page = window.location.href, now = () => performance.now(), player: playerOptions = {}, talk: talkOptions = {}, frame: frameOptions = {}, signIn: signInOptions = {}, speech = null, freshMs = 500, leaveMs = LEAVE_MS, stallMs = STALL_MS,
  touch = () => window.matchMedia?.('(hover: none) and (pointer: coarse)').matches === true } = {}) {
  const $ = (id) => document.getElementById(id);
  const over = new AbortController();
  const { signal } = over;
  const { body } = document;
  applyI18n(document, t);

  const url = new URL(page);
  // A sign-in in this page's own place that came to nothing ends here as well: why is said once, and is no part of the
  // address, which the server knows letter by letter (return_paths)
  const failed = url.searchParams.get('login_error');
  if (failed !== null) {
    const kept = url.search.replace(/^\?/, '').split('&').filter((part) => {
      let key = part.split('=', 1)[0];
      try { key = decodeURIComponent(key.replace(/\+/g, ' ')); } catch { /* as written */ }
      return key !== 'login_error';
    }).join('&');
    url.search = kept ? `?${kept}` : '';
    try { window.history.replaceState(null, '', url.pathname + url.search + url.hash); } catch { /* it stays to be seen */ }
  }
  let scene = null;
  let bad = unread ? 'unread' : null;
  if (!bad) try { scene = readScene(list, url.searchParams.get('scene'), page); } catch (err) {
    bad = TROUBLE[err.code] ? err.code : 'bad_list';
    if (!['unknown', 'closed'].includes(err.code)) console.error('[shell]', err);
  }
  if (bad) {
    const door = createDoor({ root: $('door'), scene: null, player: {}, textClient: TEXT_CLIENT, reload: () => window.location.reload() });
    body.dataset.state = 'door';
    door.show({ view: 'trouble', code: bad, text: TROUBLE[bad], again: RELOAD.has(bad) });
    return { dispose() { over.abort(); } };
  }
  document.title = `${scene.title} · The Seed`;

  const codeOf = new Map([...scene.npcs].map(([code, npc]) => [npc.name, code]));
  const nameOf = (code) => scene.npcs.get(code).name;
  const voice = speech ?? createSpeech({ storage: safeStorage() });
  let place = 'door';                                         // 'door' or 'walk' (a talk is over the walk)
  let wrong = null;                                           // a code of TROUBLE
  let view = null;                                            // how much of the window is seen (view.js)
  let near = null;                                            // the character the player stands with
  let busy = false;                                           // the scene says that nobody can be talked to
  let loaded = null;                                          // of the scene, 0…1
  let carries = false;                                        // the scene says the player has something there that goes with the page
  let known = null;                                           // the server's state
  let newer = null;                                           // a newer version of the scene: { src, told }

  // Whoever is at the page. All that is of them, what they wrote, read, opened or wanted, is in `me` and in the three made
  // with it, and is written into the elements OF_ONE and nowhere else. Does the server not say any more that it is them,
  // it all ends at once (`change`): others are made, and the elements are put back as they came with the page. So nothing
  // has to be thought of one by one, and what still arrives for the one before writes into nothing that is seen.
  const OF_ONE = ['talk', 'log', 'menu', 'door', 'toast', 'consent-dialog'];
  const clean = OF_ONE.map((id) => [id, $(id).cloneNode(true)]);
  let me, talk, door, consent;
  let aside = null;                                           // of the player who was here: given back when the server says that it is them

  // ───────────────────────────────── a word at the top, one after another, gone when it is pressed

  const notices = [];                                         // the last announcements
  /** Say it. What it gives takes it away again, once it is no longer so. */
  function toast(text, kind = null) {
    const mine = me;
    const { waiting } = mine;
    if (kind === 'notice' || kind === 'before') {
      notices.push(text);
      notices.splice(0, notices.length - NOTICES);
      if (kind === 'before') return () => {};                 // given out before this page was opened: there to be read
      const more = waiting.find((x) => x.notices > 0);
      if (more) { more.notices += 1; more.text = `${more.notices} 則新公告`; return () => {}; }
    }
    const one = { text, notices: kind === 'notice' ? 1 : 0, urgent: kind === 'urgent' || kind === 'now' || kind === 'ask', asks: kind === 'ask' };
    const gone = () => { if (mine !== me) return; if (mine.telling === one) sayNext(); else if (waiting.includes(one)) waiting.splice(waiting.indexOf(one), 1); };
    if (kind === 'now' || kind === 'ask') { if (mine.telling) waiting.unshift(mine.telling); waiting.unshift(one); sayNext(); return gone; }
    if (one.urgent) waiting.splice(waiting.findLastIndex((x) => x.urgent) + 1, 0, one); else waiting.push(one);
    if (mine.telling === null) sayNext(); else if (one.urgent && !mine.telling.urgent) { waiting.splice(waiting.indexOf(one) + 1, 0, mine.telling); sayNext(); }
    return gone;
  }
  function sayNext() {
    clearTimeout(me.toastT);
    const telling = me.telling = me.waiting.shift() ?? null;
    $('toast').hidden = telling === null;
    $('toast').textContent = telling?.text ?? '';
    if (telling === null) return;
    const [least, each, most] = TOAST_MS;
    me.toastT = setTimeout(sayNext, telling.asks ? ASK_MS : Math.min(most, least + each * [...telling.text].length));
  }

  // ───────────────────────────────── who plays

  const player = createPlayer({ zone: scene.zone, names: [...codeOf.keys()], returnTo: scene.signInHere ? url.pathname + url.search : null,
    store: safeStorage('sessionStorage'), storeKey: `seed.shell.kept.${scene.id}`, toast, ...playerOptions,
    turn(type, e, who) { if (type === 'identity') change(e, who); else { talk.turn(type, e, who); logAgain(); } },
    back(names) { giveBack(); logAgain(); if (names.length && place === 'walk' && talk.name === null) toast(`${names[0]}的對話有草稿。`); } });
  const { bridge, book } = player;
  const back = (to) => `${LOGIN_PATH}?return_to=${encodeURIComponent(to)}`;
  /** This page is about to go, and what the player has in the scene with it: that is said once, and the next press goes. */
  function leaving() {
    if (!carries || me.warned) return true;
    me.warned = true;
    toast('離頁會重置本層進度。再按一次離開。', 'ask');
    return false;
  }
  window.addEventListener('beforeunload', (e) => { if (carries && !me.warned) { me.warned = true; e.preventDefault(); } }, { signal });          // (a tab closed or loaded again: in the browser's words)
  function leaveHere() {
    const kept = leaving() && player.keep();
    if (kept !== 'words') return kept;
    toast('草稿暫存 30 分鐘。', 'now');
    return TOLD_MS;
  }
  const signing = createSignIn({ signal, leave: leaveHere, again: () => ['login', 'not_member'].includes(player.need) && Boolean(player.keep()), stays: () => player.stays(), back: () => { bridge.connect(); },
    url: () => (scene.signInHere ? back(new URL('signed-in.html', url).pathname) : LOGIN_PATH),
    urlHere: () => (scene.signInHere ? back(url.pathname + url.search) : null), ...signInOptions });
  function signIn() { me.going = true; me.wants = false; closeMenu(); player.save(); signing.press(); draw(); }        // (a phone may take this page away while the other window is in front)
  function reloadPage() { if (player.keep()) { me.warned = true; window.location.reload(); } }        // (what goes with it is said beside the button)

  // ───────────────────────────────── the scene

  // While something of ours is open, nothing the scene says opens or closes anything: whom the player stands with, and
  // that the scene is busy, is known, and shown when they are back in it.
  function heard(m) {
    if (m.type === 'progress') { if (m.done !== loaded) { loaded = m.done; if (wrong === 'slow' || wrong === 'failed') wrong = null; stalled(); draw(); } door.loading(); come(); return; }
    if (m.type === 'failed') { if (place === 'door' && !ready() && wrong === null) { wrong = 'failed'; stalled(); draw(); } return; }
    if (m.type === 'carries') { carries = m.on; return; }
    if (m.type === 'near') { near = m.npc; drawCue(); return; }
    if (m.type === 'busy') { busy = m.on; tellPresent(); drawCue(); return; }
    if (keys.holder !== 'scene') { if (m.type === 'meet' && !m.held) talk.release(); return; }
    if (m.type === 'out') { $('btn-menu').focus(); return; }
    if (m.type === 'meet' && !busy) meet(nameOf(m.npc), m.held);
  }
  function meet(name, held = false) { if (place === 'walk' && !front()) { talk.show(name, { held }); draw(); } }
  const link = createSceneFrame({ into: $('scene-place'), scene, heard, reducedMotion: calm(),
    ready() { wrong = null; near = null; busy = false; carries = false; draw(); come(); stalled(); if (!front()) keys.settle(); },
    trouble(code) { wrong = code; if (!AGAIN.has(code)) { near = null; carries = false; talk.close(); closeMenu(); closePaper(); } draw(); },
    ...frameOptions });
  /** From now on: does the scene get no further for a while, there is a way out. */
  let stallT = null;
  function stalled() {
    clearTimeout(stallT);
    if (place !== 'door' || wrong || !link.connected || ready()) return;
    stallT = setTimeout(() => { if (document.visibilityState !== 'visible') { stalled(); return; } if (place === 'door' && !wrong && !ready()) { wrong = 'slow'; draw(); } }, stallMs);
  }
  const ready = () => link.connected && (!link.supports('progress') || loaded === 1);
  /** Somebody else is here, or a new character: the scene of the one before goes, with what they did and carried in it. */
  function newScene() {
    near = null; busy = false; loaded = null; carries = false; place = 'door';
    arrived();
    link.renew();
    keys.renewed();
    draw();
  }

  function tellPresent() {
    link.tell({ type: 'present', npcs: busy || place === 'door' ? [] : [...scene.npcs.keys()] });
    // The hour and weather of the zone, only while the player is in it, and only as ids
    const here = player.need === null ? known?.here : null;
    link.tell({ type: 'time', phase: slug(here?.period), weather: slug(here?.weather) });
    link.tell({ type: 'pause', on: place === 'door' || Boolean(consent?.open) });
  }
  function tellTalk() {
    const open = talk.name !== null;
    const { innerWidth: w = 0, innerHeight: h = 0 } = window;
    const clear = CLEAR[view?.squat ? 'squat' : view?.up ? 'keys' : h <= 480 && w >= 560 ? 'side' : w <= 700 ? 'phone' : 'desk'];       // (as shell.css has it)
    link.tell({ type: 'talk', open, ...(open ? { npc: codeOf.get(talk.name), clear } : {}) });
  }

  // ───────────────────────────────── the door, and the steps before a word can be sent

  function enter() { me.wants = true; me.going = false; door.loading(); come(); }
  /** Without the steps: into the scene, or on with it. */
  function later() { me.going = false; if (place === 'door') { enter(); draw(); } else { door.hide(); talk.notNow(); draw(); } }
  function come() {
    door.loading();
    if (!me.wants || place !== 'door' || !ready() || wrong) return;
    me.wants = false;
    clearTimeout(stallT);
    door.loading();
    place = 'walk';
    $('door').classList.add('leaving');
    setTimeout(() => { if (place === 'walk' && $('door').classList.contains('leaving')) door.hide(); draw(); }, calm() ? 0 : leaveMs);
    $('arrive').replaceChildren(el('b', { textContent: scene.place }));
    $('arrive').hidden = false;
    clearTimeout(arriveT);
    arriveT = setTimeout(arrived, ARRIVE_MS[calm() ? 1 : 0]);
    const [first] = player.drafts;
    if (first) toast(`${first}的對話有草稿。`);
    draw();
  }
  let arriveT = null;
  function arrived() { clearTimeout(arriveT); $('arrive').hidden = true; $('arrive').replaceChildren(); }
  function drawDoor() {
    const { need } = player;
    // (what only has to do with waiting for the scene does not come between while a step is filled in)
    if (wrong && !(AGAIN.has(wrong) && me.going && STEPS.has(door.view))) { door.show({ view: 'trouble', code: wrong, text: TROUBLE[wrong], again: AGAIN.has(wrong) || (wrong === 'closed' && { fn: reloadPage }), wait: WAIT.has(wrong) ? { text: '繼續等', fn: () => { wrong = null; stalled(); draw(); } } : null }); return; }
    if (newer && !newer.told && talk.name === null && !me.going) {
      door.show({ view: 'trouble', code: 'newer', text: `${TROUBLE.newer}${carries ? '重新載入會重置本層進度。' : ''}`, again: { text: '重新載入', fn: reloadPage }, wait: { text: '稍後再說', fn: () => { newer.told = true; draw(); } } });
      return;
    }
    if (me.going && need === null) {
      me.going = false;
      if (place === 'door') { enter(); return; }
      if (talk.name === null) toast('已登入。');
    }
    if (!['connecting', 'offline'].includes(need)) door.away(false);
    if (me.going && STEPS.has(need)) { door.show({ view: need, over: place !== 'door' }); if (need === 'consent') consent.ask(true); return; }
    if (me.going && ['connecting', 'offline'].includes(need) && door.open && (need === 'connecting' || STEPS.has(door.view))) { door.away(need === 'offline'); return; }       // (what is there stays, and what is filled in)
    if (place === 'door') door.show({ view: 'front', need }); else if (!$('door').classList.contains('leaving')) door.hide();
  }

  // ───────────────────────────────── walking: a menu button, and whom the player stands with

  function drawCue() {
    const name = near === null ? null : nameOf(near);
    const on = place === 'walk' && !busy && !wrong && name !== null && !front();
    const what = on ? talk.about(name) : null;
    // They think, or have an answer nobody heard: the scene's greeting is not said, and they stay where they are
    for (const [name, code] of codeOf) link.tell({ type: 'speaking', npc: code, on: talk.has(name) });
    const text = !on ? '' : what === 'owed' ? `聽${name}說` : what === 'thinking' ? `等${name}回答` : `跟${name}說話`;
    $('cue').hidden = !on;
    if ($('cue').dataset.text === text) return;
    $('cue').dataset.text = text;
    $('cue').replaceChildren(...(!on || touch() ? [] : [el('kbd', { textContent: scene.talkKey })]), text);
  }
  $('cue').onclick = () => { if (near !== null) meet(nameOf(near)); };

  // ───────────────────────────────── a sheet over everything: what was said, a list, some help

  const paperOpen = () => !$('log').hidden;
  function paper(title, close, ...kids) {
    me.logOf = null;
    me.paperFrom ??= document.activeElement;          // where the focus goes back to
    const all = el('div', { class: 'all', tabIndex: 0 }, ...kids);
    $('log').replaceChildren(el('header', {}, el('h2', { textContent: title }), button(close, closePaper, 'quiet')), all);
    $('log').hidden = false;
    all.scrollTop = all.scrollHeight;
    draw();
    all.focus();
    return all;
  }
  function closePaper() {
    if (!paperOpen()) return;
    $('log').hidden = true;
    $('log').replaceChildren();
    const from = me.paperFrom;
    me.paperFrom = me.logOf = null;
    draw();
    if (talk.name !== null) talk.focus(); else if (from && from !== body) from.focus?.();
  }
  function drawLine({ type, who, text, note, ids }) {
    switch (type) {
      case 'said': return p(`你：「${text}」`, 'you');
      case 'did': return p(`你：${text}`, 'you');
      case 'line': return el('p', { class: 's' }, el('b', { class: 'by', textContent: who }), `「${text}」`);
      case 'note': return p(describeDelivery(['void', 'failed'].includes(note.type) ? note.type : 'lost', { ...note, again: bridge.holds(ids ?? []) }), 'err');
      default: return p(text, 'n');
    }
  }
  /** What was said: with one of them, or on this page at all (`only`: null). */
  function said(only) {
    const people = only === null ? [...codeOf.keys(), GENERAL] : [only];
    const kids = people.flatMap((name) => {
      const lines = book.lines(name).map(drawLine);
      return lines.length && only === null ? [el('h3', { textContent: name === GENERAL ? '其他行動' : name }), ...lines] : lines;
    });
    return kids.length ? kids : [p('暫無紀錄。舊紀錄請到文字版查看。')];
  }
  function openLog(only = talk.name) {
    paper(only === null ? '對話紀錄' : `與${only}的對話`, only === null ? '關閉' : '回到對話', ...said(only));
    me.logOf = { only };
  }
  /** There is word of a turn while the record is read: what it says of it is as it is now, and the reader stays where they are. */
  function logAgain() {
    if (!me.logOf || !paperOpen()) return;
    const all = $('log').querySelector('.all');
    const at = all.scrollTop;
    all.replaceChildren(...said(me.logOf.only));
    all.scrollTop = at;
  }
  function help() {
    const all = paper('操作說明', '關閉',
      el('ul', {}, ...[touch() ? '左半邊拖曳移動，右半邊拖曳轉頭。' : 'WASD 或方向鍵移動，拖曳滑鼠轉頭。',
        touch() ? '靠近人物，點「說話」。' : `靠近人物，按 ${scene.talkKey} 說話，Esc 離開。`,
        '離開對話不會取消已送出的行動。',
        '選項只會填入文字，按「送出」才會執行。',
        '離開此頁，背包、寄物箱和本層任務會重置。已送達的對話會保留。',
        '只在 Discord 官方網頁輸入密碼。'].map((x) => el('li', { textContent: x }))),
      p('霞鶩文楷 TC、昭源黑體（SIL OFL 1.1）', 'small'),
      ...[['霞鶩文楷 TC 授權全文', 'licenses/lxgw-wenkai-tc.txt'], ['昭源黑體授權全文', 'licenses/chiron-hei-hk.txt']].map(([text, href]) => { const a = el('a', { textContent: text, class: 'small' }); a.setAttribute('href', href); a.setAttribute('target', '_blank'); a.setAttribute('rel', 'noopener'); return el('p', {}, a); }));
    all.scrollTop = 0;
  }

  // ───────────────────────────────── the menu

  const menuOpen = () => !$('menu').hidden;
  function openMenu() {
    const item = (text, side, fn) => el('button', { type: 'button', class: 'item', on: { click: fn } }, text, el('span', { textContent: side }));
    const then = (fn) => () => { closeMenu(); fn(); };
    const { need } = player;
    const s = bridge.state;
    const signed = !['login', 'connecting', 'offline'].includes(need);
    me.menuOf = menuKey();
    const fresh = button('關閉', () => closeMenu(), 'quiet');
    const text = el('a', { class: 'item', textContent: '到文字版', on: { click: (e) => { if (!leaving()) e.preventDefault(); } } });
    text.setAttribute('href', TEXT_CLIENT);
    $('menu').replaceChildren(el('header', {}, el('h2', { textContent: '選單' }), fresh),
      el('h3', { textContent: '角色' }),
      signed ? el('p', { class: 'item' }, s.character?.name ?? (s.displayName || '尚未建立角色'))
        : item('Discord 登入', { login: '', offline: '重新連線中' }[need] ?? '連線中', signIn),
      ...(signed && need !== null ? [item('繼續', '', then(() => { me.going = true; me.wants = false; draw(); }))] : []),
      item('對話紀錄', '', then(() => openLog(null))),
      ...(s.quests.length ? [item('已接任務', `${s.quests.length} 個`, then(() => listed('已接任務', s.quests)))] : []),
      item('公告', notices.length ? `${notices.length} 則` : '', then(() => listed('公告', notices.slice().reverse()))),
      ...(link.supports('open') && place === 'walk' ? [el('h3', { textContent: '本層' }), ...OWN.map(([what, name, key]) => item(name, touch() ? '' : key, then(() => link.ask({ type: 'open', what }))))] : []),
      el('h3', { textContent: '設定' }),
      item('人物語音', voice.enabled ? '開' : '關', (e) => { voice.toggle(); e.currentTarget.lastElementChild.textContent = voice.enabled ? '開' : '關'; }),
      item('操作說明', '', then(help)),
      ...(s.consent ? [item('資料使用', '', then(() => consent.ask()))] : []),
      ...(document.documentElement.requestFullscreen ? [item('全螢幕', '', then(() => { if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen().catch(() => {}); }))] : []),
      ...(scene.author ? [scene.author.url ? outside(scene.author.url, { class: 'item' }, '場景作者', el('span', { textContent: scene.author.name })) : el('p', { class: 'item' }, '場景作者', el('span', { textContent: scene.author.name }))] : []),
      text, ...(signed ? [item('登出', '', signOut)] : []));
    $('menu').hidden = false;
    draw();
    fresh.focus();
  }
  /** What the menu shows of who is here: is that another, it is drawn anew under the player's eyes. */
  const menuKey = () => { const s = bridge.state; return JSON.stringify([player.need, s.character?.name, s.displayName, s.quests.length, Boolean(s.consent)]); };
  /** Last in the menu. What goes with it is said first, each time the menu is opened. */
  function signOut() {
    const lost = [carries && '本層進度', player.drafts.length > 0 && '草稿', [...codeOf.keys()].some((name) => talk.about(name) === 'owed') && '未讀的回答'].filter(Boolean);
    if (lost.length && !me.outWarned) { me.outWarned = true; toast(`登出後，${lost.join('、')}會消失。再按一次登出。`, 'ask'); return; }
    closeMenu();
    bridge.logout().catch((err) => toast(describeError(err), 'urgent'));
  }
  const listed = (title, items) => { paper(title, '關閉', ...(items.length ? [el('ul', {}, ...items.map((x) => el('li', { textContent: x })))] : [p('暫無公告。')])).scrollTop = 0; };
  function closeMenu() { if (!menuOpen()) return; $('menu').hidden = true; $('menu').replaceChildren(); draw(); }
  $('btn-menu').onclick = () => { me.outWarned = false; if (menuOpen()) closeMenu(); else openMenu(); };

  // ───────────────────────────────── whose the keyboard is, and what is shown

  /** Something of ours is open. */
  function front() { return door.open || menuOpen() || paperOpen() || Boolean(consent?.open) || talk.name !== null; }
  function hold() {
    if (consent.open) consent.focus(); else if (paperOpen()) $('log').querySelector('.all').focus(); else if (menuOpen()) $('menu').querySelector('button').focus();
    else if (door.open) door.focus(); else talk.focus();
  }
  const keys = createKeyboard({ frame: () => link.frame, now, connected: () => link.connected, front, hold,
    stolen() { link.takeOff('grab'); } });
  let drawing = false;
  let shown = null;                                           // whether something of ours was open
  function draw() {
    if (signal.aborted || drawing) return;
    drawing = true;
    drawDoor();
    drawing = false;
    const step = door.open && place !== 'door' && !$('door').classList.contains('leaving');
    body.dataset.state = $('door').classList.contains('leaving') ? 'walk' : door.open ? (step && !wrong ? 'over' : 'door') : talk.name !== null ? 'talk' : 'walk';
    $('btn-menu').hidden = body.dataset.state !== 'walk';
    $('ground').hidden = !front();
    drawCue();
    tellPresent();
    tellTalk();
    if (front() !== shown) { shown = front(); keys.settle(); }                   // (not while the player is on the menu button, which only borrows it)
    askAgain();
  }
  $('ground').addEventListener('click', () => { if (menuOpen()) closeMenu(); else talk.advance(); });
  // A device that is touched and has keys of its own is a desk: whoever types on them goes on typing. Keys of the screen
  // say no `code`, or take a part of the window
  let solid = false;
  const fingers = () => touch() && !solid;
  document.addEventListener('keydown', (e) => { solid = Boolean(e.code) && e.code !== 'Unidentified' && !view.up; }, { capture: true, signal });
  document.addEventListener('keydown', (e) => {
    if (consent.open || signal.aborted) return;
    if (e.key === 'Escape' && (paperOpen() || menuOpen())) { e.preventDefault(); if (paperOpen()) closePaper(); else closeMenu(); return; }
    if (e.key === 'F6') { e.preventDefault(); if (talk.name !== null && !paperOpen() && !menuOpen() && !door.open) { if ($('btn-log') === document.activeElement) talk.focus(); else $('btn-log').focus(); } else if (!front()) keys.settle(); return; }
    if (paperOpen() || menuOpen()) return;
    if (door.open) { if (e.key === 'Escape' && place !== 'door' && !wrong) { e.preventDefault(); later(); } return; }
    if (talk.name !== null) { talk.key(e); return; }
    if (e.key === 'Escape') { e.preventDefault(); keys.settle(); }               // (in what lies over the picture: back to it)
  }, { signal });

  // ───────────────────────────────── talking

  const cast = new Map([...scene.npcs.values()].map(({ name, role, waits, pronoun }) => [name, { role, waits, pronoun }]));
  /** For whoever is at the page from now on. */
  function begin() {
    const life = new AbortController();
    const mine = me = { life, wants: false,                   // in, as soon as the scene is ready
      going: false,                                           // through the steps (door.js)
      form: { name: null, looks: '', open: false },           // what they filled in there
      waiting: [], telling: null, toastT: null,               // { text, notices, urgent }: words at the top, still to be said
      warned: false, outWarned: false,                        // they know what goes with the page, with signing out
      paperFrom: null, logOf: null, menuOf: '', wrote: false };            // `wrote`: a draft of the one before was put away
    const { signal: until } = life;
    $('toast').onclick = sayNext;
    door = createDoor({ root: $('door'), scene, player, textClient: TEXT_CLIENT, leaving, now, freshMs, enter, later, signIn, form: mine.form,
      loading: () => ({ done: loaded, ready: ready(), wants: mine.wants }),
      begin() { mine.going = true; mine.wants = false; draw(); }, reload() { if (newer) { reloadPage(); return; }  wrong = null; link.reload(); loaded = null; door.loading(); draw(); } });
    talk = createTalk({ $, player, toast, signIn, openLog, fingers, now, freshMs, signal: until, cast,
      think(name, act) { link.tell({ type: 'thinking', npc: codeOf.get(name), on: act !== null, act: act === null ? null : link.supports('acts') ? act : 'think' }); },
      say(name, text) { const code = codeOf.get(name); if (code !== undefined) voice.say(text, scene.npcs.get(code).voice); },
      hush() { voice.stop(); },
      steps() { mine.going = true; draw(); },
      left() { if (!door.open) mine.going = false; },         // (they do not wait for the other window any more)
      changed() { if (!drawing && mine === me) draw(); },
      ...talkOptions });
    consent = createConsent({ $, bridge, signal: until, toast, opened: () => tellPresent(),
      closed() { draw(); if (talk.name !== null && !door.open) talk.focus(); } });
  }
  function end() {
    me.life.abort();
    clearTimeout(me.toastT);
    talk.dispose();
    consent.dispose();
    voice.stop();
  }
  /** The server does not say any more that it is them (`wrote`: they had something written). */
  function change({ reason }, wrote) {
    if (reason === 'expired') { aside = null; return; }       // (only what was kept of a player who is not here)
    const unsure = ['view_changed', 'signed_out', 'not_member'].includes(reason);           // it may be the same one again
    const at = talk.name === null ? null : { name: talk.name, phase: talk.phase };          // with whom somebody stands is the scene's
    const menu = menuOpen();
    aside = unsure ? aside ?? { talk: talk.own(), form: me.form, wants: me.wants } : null;
    end();
    for (const [id, was] of clean) $(id).replaceWith(was.cloneNode(true));
    known = null;
    player.where = '';
    begin();
    me.wrote = wrote;
    if (!unsure) { newScene(); return; }
    if (at) talk.show(at.name, { after: { phase: at.phase, wrote } });
    draw();
    if (menu) openMenu(); else if (front()) hold();
  }
  /** The server says that it is them again. */
  function giveBack() {
    if (!aside) return;
    const { talk: said, form, wants } = aside;
    aside = null;
    talk.take(said);
    if (me.form.name === null && !me.form.looks) Object.assign(me.form, form);
    me.wants ||= wants;
  }
  /** The server asks anew while the player plays: not in the middle of a sentence. */
  function askAgain() { if (known?.status === 'consent' && !me.going && place !== 'door' && !consent.open && !wrong && !talk.busy && !menuOpen() && !paperOpen()) consent.ask(true); }

  begin();

  let size = '';
  view = watchViewport({ signal, changed() {
    const { innerWidth: w, innerHeight: h } = window;
    const cover = w / h < 0.85 ? scene.cover.tall : scene.cover.wide;
    if (cover && $('cover').getAttribute('src') !== cover) $('cover').setAttribute('src', cover);
    if (view?.up) { document.activeElement?.scrollIntoView?.({ block: 'nearest' }); $('line').scrollTop = $('line').scrollHeight; tellTalk(); }        // what is typed into is seen, and the end of what was said
    const next = `${w}×${h}`;                                 // (a keyboard on the screen is another size too, but nothing is read then)
    if (size !== '' && size !== next) { talk.resized(); tellTalk(); }
    size = next;
  } });

  // ───────────────────────────────── the server

  bridge.on('state', (s) => {
    known = s;
    const where = [scene.place, player.need === null ? describeHere(s.here) : ''].filter(Boolean).join('・');
    player.where = where;
    consent.state(s);
    draw();
    talk.known();
    draw();
    come();                                                   // (the wish to come in may have been given back, and the scene be there already)
    if (menuOpen() && me.menuOf !== menuKey()) { me.outWarned = false; openMenu(); }
  });
  bridge.on('connection', (e) => { toast(e.online ? '已重新連線。' : '重新連線中……', 'urgent'); if (e.online) lookAtList(); });
  bridge.on('auth', (e) => {
    if (!e.expired || talk.name !== null) return;             // (in a talk it is said there)
    toast(e.status === 'not_member' ? '已失去成員資格，暫時無法說話。' : player.left || !me.wrote ? `登入已失效。${player.left}` : PUT_AWAY, 'urgent');
  });
  bridge.on('announcements', ({ items, first }) => { for (const a of items) toast(`公告：${a.text}`, first ? 'before' : 'notice'); });

  // Coming back from another window or tab: who is it now?
  const returned = together(() => { if (!signal.aborted && document.visibilityState === 'visible') { bridge.connect(); lookAtList(); } });
  /** Whether the scene was closed, or taken from the list, since the page was opened. A list that cannot be read says nothing. */
  async function lookAtList() {
    if (!readList || signal.aborted || ['closed', 'flood', 'grab'].includes(wrong)) return;
    let newest;
    try { newest = await readList(); } catch { return; }
    if (signal.aborted || !newest?.scenes) return;
    const raw = Object.hasOwn(newest.scenes, scene.id) ? newest.scenes[scene.id] : null;
    if (!raw || raw.closed === true) { link.takeOff('closed'); return; }
    // Another version of it: this one's files may be gone soon, and the page may show no other (its header names one)
    let { src } = scene;
    try { src = readScene(newest, scene.id, page).src; } catch (err) { if (['unreviewed', 'same_site'].includes(err?.code)) { link.takeOff('closed'); return; } /* another mistake says nothing */ }
    if (src !== scene.src && src !== newer?.src) { newer = { src, told: false }; draw(); }
  }
  const listT = setInterval(() => { if (document.visibilityState === 'visible') lookAtList(); }, LIST_MS);
  let looked = document.hasFocus?.() ?? true;
  const watch = setInterval(() => {
    const has = document.hasFocus?.() ?? true;
    if (has && !looked) returned();
    looked = has;
    keys.check();
  }, 500);
  window.addEventListener('pagehide', () => player.hide(), { signal });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') { looked = true; returned(); } else looked = false; }, { signal });

  draw();
  if (failed !== null) toast(whyNot(failed), 'urgent');
  bridge.connect();
  return {
    bridge, book, link, keys, player, toast, get talk() { return talk; }, get door() { return door; },
    dispose() {
      if (signal.aborted) return;
      bridge.close();
      over.abort();
      clearInterval(watch);
      clearInterval(listT);
      clearTimeout(arriveT);
      clearTimeout(stallT);
      end();
      keys.dispose();
      link.dispose();
    },
  };
}

function safeStorage(which = 'localStorage') { try { return window[which]; } catch { return null; } }
