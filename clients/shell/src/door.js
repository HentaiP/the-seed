// The way in: the door before the scene, and what the server still has to know before a word can be sent, one thing at a
// time. The same steps come over the scene (`over`) when somebody who only looks around wants to speak. The question about
// the player's data has a dialog of its own (consent.js); here is only what stands behind it.

import { describeError } from '../../bridge3d/src/messages.js';
import { t } from '../../web/src/strings.js';
import { APPEARANCE_MAX, NAME_MAX, describeNameChar, validateAppearance, validateCharacterName } from '../../web/src/validate.js';
import { button, el, outside, p, pieces } from './view.js';

const WAITS = '載入後自動進場';
const DIRECT = '直達不算爬塔進度。';
export const STEPS = new Set(['not_member', 'name', 'consent', 'travel']);

/**
 * `player`: player.js; `scene`: scenes.js. `enter()`: into the scene; `later()`: without the steps; `signIn()`: in the
 * click itself; `loading()`: { done, ready, wants }, how far the scene is and whether the door opens by itself then: that is
 * known in one place, and only drawn here; `form`: what is filled in, kept apart from the page it is drawn on;
 * `leaving()`: whether the page may be left for the text client by this press. show({ view, over, … }) draws; the same again changes nothing, so what is
 * being typed stays.
 */
export function createDoor({ root, scene, player, textClient, enter, later, signIn, begin, reload, leaving = () => true, loading = () => ({ done: null, ready: false, wants: false }), form = { name: null, looks: '', open: false }, freshMs = 500, now = () => performance.now() }) {
  let key = null;
  let fresh = 0;
  let load = null;
  /** A press counts once the player can have seen what it is on. */
  const press = (fn) => (e) => { if (now() >= fresh) fn(e); };
  const main = (text, fn) => button(text, press(fn), 'btn main');
  const other = (text, fn) => button(text, press(fn));
  const head = (text) => el('h2', { textContent: text, tabIndex: -1 });
  let pressed = null;
  /** One that opens the door, once the scene is there. `but`: what one cannot do then, written on it. */
  const enters = (make, text, fn, but = '') => {
    const b = make(text, (e) => { if (loading().wants) return; pressed = b; fn(e); });
    b.dataset.enters = '';
    b.waits = (on) => { if (b.dataset.waits !== String(on)) { b.dataset.waits = String(on); b.replaceChildren(on ? WAITS : text, ...(but && !on ? [el('small', { textContent: but })] : [])); } };
    b.waits(false);
    return b;
  };
  /** A step is a window like the others (window.css), only without a way to close it but its buttons. */
  const step = ([title, ...kids]) => [el('div', { class: 'win' }, el('div', { class: 'win-in' }, el('header', { class: 'win-head' }, title), el('div', { class: 'win-body' }, ...kids)))];
  const pair = (...kids) => el('div', { class: 'pair' }, ...kids);
  const toText = () => { const a = el('a', { class: 'btn', textContent: '文字版', on: { click: (e) => { if (!leaving()) e.preventDefault(); } } }); a.setAttribute('href', textClient); return a; };
  const back = (over, but = '還不能說話') => (over ? other('返回', later) : enters(other, '先逛逛', later, but));
  /** Always there, small: whatever the scene does, the text client is a way on. */
  const aside = () => { const a = toText(); a.className = 'quiet to-text'; return a; };

  /** Who made the scene, when the list says it. */
  const by = () => scene.author && el('p', { class: 'small by' }, '場景：', scene.author.url ? outside(scene.author.url, { textContent: scene.author.name }) : scene.author.name);

  function front({ need }) {
    const known = need === null;
    const signed = !['login', 'not_member'].includes(need);
    const kids = [scene.number ? p(scene.number, 'no') : null, el('h1', { textContent: scene.title, tabIndex: -1 }), el('p', { class: 'now' }, ...pieces(player.where || scene.place)), by()];
    // Who is here is the server's to say. Until it does there is nothing to choose, for it might be the wrong thing; and
    // while it is away one can only look around
    if (known) kids.push(pair(enters(main, '進場', enter)));
    else if (need === 'offline') kids.push(pair(back(false, '連線後才能說話')), p('重新連線中……', 'small'));
    else if (need === 'connecting') kids.push(p('連線中……', 'small'));
    else kids.push(pair(signed ? main('繼續', begin) : main('Discord 登入', signIn), back(false, signed ? undefined : '登入才能說話')), signed ? null : p('只在 Discord 官方網頁輸入密碼。', 'small'));
    load = el('p', { class: 'load', role: 'status' }, el('i'), el('span'), el('span', { class: 'sr' }));
    kids.push(load, el('p', { class: 'small ai', id: 'door-ai', textContent: '人物由 AI 扮演，可能有誤。' }));
    for (const pair of kids) if (pair?.className === 'pair') for (const b of pair.querySelectorAll('button')) b.setAttribute('aria-describedby', 'door-ai');
    return kids;
  }
  function drawLoad() {
    if (!load) return;
    const { done, ready, wants } = loading();                  // `done`: 0…1, or null: it does not say
    load.hidden = ready;
    load.dataset.known = String(done !== null);
    load.style.setProperty('--p', `${Math.round((done ?? 0) * 100)}%`);
    // Pressed before the scene is there: that button says what comes of it, and keeps the focus. To sign in can still be chosen
    const doors = [...root.querySelectorAll('[data-enters]')], one = doors.includes(pressed) ? pressed : doors[0];
    for (const b of doors) b.waits(wants && b === one);
    for (const b of doors) b.setAttribute('aria-disabled', String(wants));
    const [said, more] = load.querySelectorAll('span');
    const text = `載入中${done === null ? '' : ` ${Math.min(99, Math.round(done * 100))}%`}`;
    if (said.textContent !== text) said.textContent = text;
    if (more.textContent !== (wants ? WAITS : '')) more.textContent = wants ? WAITS : '';          // (heard; it is seen on the button)
  }

  // ───────────────────────────────── the steps

  const steps = {
    not_member: (over) => [head('未加入指定的 Discord 伺服器'), p('加入後請重新登入。'),
      pair(main('更換帳號', signIn), back(over))],
    name(over) {
      const shown = player.bridge.state.displayName;
      const name = el('input', { type: 'text', id: 'name', maxLength: NAME_MAX * 2, autocomplete: 'off', spellcheck: false, 'aria-describedby': 'name-hint name-error' });
      const looks = el('input', { type: 'text', id: 'looks', maxLength: APPEARANCE_MAX * 2, autocomplete: 'off', 'aria-describedby': 'looks-hint looks-error' });
      const [nameError, looksError, error] = ['name-error', 'looks-error', 'step-error'].map((id) => el('p', { class: 'err small', id, role: 'alert' }));
      form.name ??= shown && validateCharacterName(shown).ok ? shown : '';
      name.value = form.name;
      looks.value = form.looks;
      name.addEventListener('input', () => { form.name = name.value; });
      looks.addEventListener('input', () => { form.looks = looks.value; });
      const more = el('details', {}, el('summary', { textContent: '外觀（選填）' }), label('looks', '外觀', 'sr'), looks, el('p', { class: 'small', id: 'looks-hint', textContent: '只影響故事，不改變 3D 外觀。' }), looksError);
      more.open = form.open;
      more.addEventListener('toggle', () => { form.open = more.open; });
      const go = main('建立角色', make);
      let sending = false;
      async function make() {
        if (sending) return;
        const n = validateCharacterName(name.value);
        const a = validateAppearance(looks.value);
        nameError.textContent = n.ok ? '' : n.reason === 'chars' ? t('create.name.chars', { chars: n.chars.map(describeNameChar).join(' ') }) : t(`create.name.${n.reason}`);
        looksError.textContent = a.ok ? '' : t(`create.appearance.${a.reason}`);
        error.textContent = '';
        if (!n.ok) { name.focus(); return; }
        if (!a.ok) { looks.focus(); return; }
        sending = true;
        go.disabled = true;
        try { await player.bridge.createCharacter(n.name, a.value); } catch (err) {
          const why = err.code === 'name_taken' ? t('create.name.taken') : err.code === 'invalid_name' ? t(err.details?.reason === 'reserved' ? 'create.name.reserved' : 'error.invalid_name') : null;
          if (why) { nameError.textContent = why; name.focus(); } else error.textContent = describeError(err);
        } finally { sending = false; go.disabled = false; }
      }
      const enterKey = (e) => { if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); if (!e.repeat) press(make)(e); } };
      name.addEventListener('keydown', enterKey);
      looks.addEventListener('keydown', enterKey);
      return [head('你叫什麼名字？'), label('name', '角色名稱'), name, el('p', { class: 'small', id: 'name-hint', textContent: '2～24 字，暫不能改名。' }), nameError,
        more, error, pair(go, back(over))];
    },
    consent: () => [],                                        // the dialog over it says everything
    travel(over) {
      const { bridge } = player;
      const { state } = bridge;
      const at = state.zone?.label ?? '其他區域';
      const error = el('p', { class: 'err small', role: 'alert' });
      const what = `${player.direct ? '直達' : '前往'}${scene.place}`;
      const can = bridge.canTravel(player.zone);
      const go = main(what, async () => {
        go.disabled = true;
        error.textContent = '';
        try { await bridge.travel(player.zone); } catch (err) { error.textContent = describeError(err); } finally { go.disabled = false; }
      });
      return [head(`目前在「${at}」`), can ? null : p('暫時無法前往。'), can && player.direct && player.climbs ? p(DIRECT, 'small') : null, error,
        pair(can ? go : toText(), back(over))];
    },
  };
  const label = (of, text, cls) => { const l = el('label', { class: cls, textContent: text }); l.setAttribute('for', of); return l; };

  // ───────────────────────────────── something is wrong with the scene

  /** `again`: { text, fn } or whether the scene can be loaded again; `wait`: { text, fn }, on without it. */
  function trouble({ text, again, wait }) {
    return [scene?.title ? el('h1', { textContent: scene.title, tabIndex: -1 }) : null, el('p', { class: 'trouble', role: 'alert', textContent: text }),
      pair(again ? main(again.text ?? '重試', again.fn ?? reload) : null, wait ? other(wait.text, wait.fn) : null, toText())];       // (here it is a button like the others)
  }

  return {
    /** `view`: 'front', one of STEPS, or 'trouble' (`code`: which one). */
    show({ view, over = false, ...more }) {
      const next = JSON.stringify([view, over, view === 'front' ? [more.need, player.bridge?.state.character?.name] : view === 'trouble' ? more.text
        : view === 'travel' ? [player.bridge.state.zone?.label, player.direct, player.bridge.canTravel(player.zone)] : null]);
      if (next === key && !root.hidden) { if (view === 'front') { const n = root.querySelector('.now'); if (n) n.replaceChildren(...pieces(player.where || scene.place)); drawLoad(); } return; }
      const was = root.hidden ? null : key && JSON.parse(key)[0];
      key = next;
      if (was !== view) fresh = now() + freshMs;
      const at = was === view && root.contains(document.activeElement) ? document.activeElement.id : '';
      load = null;
      root.dataset.view = view;
      root.dataset.code = more.code ?? '';
      root.replaceChildren(...(view === 'front' ? front(more) : view === 'trouble' ? trouble(more) : view === 'consent' ? [] : step(steps[view](over))).filter(Boolean));
      if (view !== 'consent' && ![...root.querySelectorAll('a')].some((a) => a.getAttribute('href') === textClient)) root.append(aside());
      root.hidden = false;
      root.classList.remove('leaving');
      drawLoad();
      if (at) root.querySelector(`#${at}`)?.focus({ preventScroll: true });
      this.focus();
    },
    hide() { key = null; load = null; root.hidden = true; root.classList.remove('leaving'); root.replaceChildren(); },
    focus() { if (!root.contains(document.activeElement)) (root.querySelector('input') ?? root.querySelector('h1') ?? root.querySelector('h2'))?.focus({ preventScroll: true }); },
    /** The scene is further, or the player wants in. */
    loading: drawLoad,
    /** A step is there, and the server is away: what is filled in stays. */
    away(on) {
      let note = root.querySelector('.away');
      if (!on) { note?.remove(); return; }
      if (note) return;
      note = el('p', { class: 'small away', role: 'status', textContent: '重新連線中……' });
      const buttons = root.querySelector('.pair');
      buttons?.parentNode.insertBefore(note, buttons);
    },
    get open() { return !root.hidden; },
    get view() { return root.hidden ? null : root.dataset.view; },
  };
}
