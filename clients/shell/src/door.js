// The way in: the door before the scene, and what the server still has to know before a word can be sent, one thing at a
// time. The same steps come over the scene (`over`) when somebody who only looks around wants to speak. The question about
// the player's data has a dialog of its own (consent.js); here is only what stands behind it.

import { describeError } from '../../bridge3d/src/messages.js';
import { t } from '../../web/src/strings.js';
import { APPEARANCE_MAX, NAME_MAX, describeNameChar, validateAppearance, validateCharacterName } from '../../web/src/validate.js';
import { button, el, outside, p } from './view.js';

const DIRECT = '直達不計爬塔進度，也不解鎖後續樓層。';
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
  const enters = (b) => { b.dataset.enters = ''; return b; };   // one that opens the door: pressed once is enough
  const pair = (...kids) => el('div', { class: 'pair' }, ...kids);
  const toText = () => { const a = el('a', { class: 'btn', textContent: '到文字版', on: { click: (e) => { if (!leaving()) e.preventDefault(); } } }); a.setAttribute('href', textClient); return a; };
  const back = (over) => (over ? other('返回', later) : enters(other('先逛逛', later)));
  /** Always there, small: whatever the scene does, the text client is a way on. */
  const aside = () => { const a = toText(); a.className = 'quiet to-text'; return a; };

  /** Who made the scene, when the list says it. */
  const by = () => scene.author && el('p', { class: 'small by' }, '場景：', scene.author.url ? outside(scene.author.url, { textContent: scene.author.name }) : scene.author.name);

  function front({ need }) {
    const known = need === null;
    const signed = !['login', 'connecting', 'offline', 'not_member'].includes(need);
    const kids = [scene.number ? p(scene.number, 'no') : null, el('h1', { textContent: scene.title, tabIndex: -1 }), p(player.where || scene.place, 'now'), by()];
    if (known) kids.push(pair(enters(main('進場', enter))));
    else kids.push(pair(signed ? main('繼續', begin) : main('Discord 登入', signIn), back(false)));
    if (need === 'offline') kids.push(p('重新連線中……', 'small')); else if (!signed) kids.push(p('登入後才能說話。密碼只在 Discord 的網頁輸入。', 'small'));
    load = el('p', { class: 'load', role: 'status' }, el('i'), el('span'));
    kids.push(load);
    return kids;
  }
  function drawLoad() {
    if (!load) return;
    const { done, ready, wants } = loading();                  // `done`: 0…1, or null: it does not say
    load.hidden = ready;
    load.dataset.known = String(done !== null);
    load.style.setProperty('--p', `${Math.round((done ?? 0) * 100)}%`);
    for (const b of root.querySelectorAll('[data-enters]')) b.disabled = wants;
    const text = `載入中${done === null ? '' : ` ${Math.min(99, Math.round(done * 100))}%`}${wants ? '，好了自動進場' : ''}`;
    if (load.lastElementChild.textContent !== text) load.lastElementChild.textContent = text;
  }

  // ───────────────────────────────── the steps

  const steps = {
    not_member: (over) => [head('尚未加入指定的 Discord 伺服器'), p('加入後重新登入，才能說話。'),
      pair(main('更換帳號', signIn), back(over))],
    name(over) {
      const shown = player.bridge.state.displayName;
      const name = el('input', { type: 'text', id: 'name', maxLength: NAME_MAX * 2, autocomplete: 'off', spellcheck: false, 'aria-describedby': 'name-hint name-error' });
      const looks = el('input', { type: 'text', id: 'looks', maxLength: APPEARANCE_MAX, autocomplete: 'off', 'aria-describedby': 'looks-error' });
      const [nameError, looksError, error] = ['name-error', 'looks-error', 'step-error'].map((id) => el('p', { class: 'err small', id, role: 'alert' }));
      form.name ??= shown && validateCharacterName(shown).ok ? shown : '';
      name.value = form.name;
      looks.value = form.looks;
      name.addEventListener('input', () => { form.name = name.value; });
      looks.addEventListener('input', () => { form.looks = looks.value; });
      const more = el('details', {}, el('summary', { textContent: '外觀（選填）' }), label('looks', '外觀', 'sr'), looks, looksError);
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
      return [head('你叫什麼名字？'), label('name', '角色名稱'), name, el('p', { class: 'small', id: 'name-hint', textContent: '2～24 字，建立後暫時不能改名。' }), nameError,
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
      return [head(`角色目前在「${at}」`), can ? null : p('目前無法前往。'), can && player.direct ? p(DIRECT, 'small') : null, error,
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
      const next = JSON.stringify([view, over, view === 'front' ? [more.need, player.where, player.bridge?.state.character?.name] : view === 'trouble' ? more.text
        : view === 'travel' ? [player.bridge.state.zone?.label, player.direct, player.bridge.canTravel(player.zone)] : null]);
      if (next === key && !root.hidden) { if (view === 'front') drawLoad(); return; }
      const was = root.hidden ? null : key && JSON.parse(key)[0];
      key = next;
      if (was !== view) fresh = now() + freshMs;
      const at = was === view && root.contains(document.activeElement) ? document.activeElement.id : '';
      load = null;
      root.dataset.view = view;
      root.dataset.code = more.code ?? '';
      root.replaceChildren(...(view === 'front' ? front(more) : view === 'trouble' ? trouble(more) : steps[view](over)).filter(Boolean));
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
      root.insertBefore(note, root.querySelector('.pair'));
    },
    get open() { return !root.hidden; },
    get view() { return root.hidden ? null : root.dataset.view; },
  };
}
