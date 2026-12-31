// For tests: the shell page (index.html, src/shell.js) in a small DOM against the player API in memory, with a scene in its
// frame that runs the file scenes copy (kit/scene-port.js) as another page: its own window, only messages in between.
import { afterEach } from 'node:test';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { event, miniPage } from '../../web/tests/mini-dom.js';
import { playApi, settle } from '../../web/tests/play-api.js';
import { startShell } from '../src/shell.js';
import { restoreGlobals, setGlobal, useGlobals } from './globals.js';

export const read = (path) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), 'utf8').replaceAll('\r\n', '\n');
export const [HTML, KIT] = [read('../index.html'), read('../kit/scene-port.js')];
export const SHELL = 'http://127.0.0.1:8790';
export const SCENES = 'http://localhost:8792';
const PAGE = `${SHELL}/clients/shell/?scene=one`;
export const list = (more = {}) => ({ scenes: { one: { title: '北港', url: `${SCENES}/one/`, reviewed: true, zone: 'z-1', place: '舊碼頭', number: '第 3 區',
  npcs: { guard: { name: '守門人', role: '守衛', waits: [{ act: 'think', text: '他想了一下。' }, { act: 'look', text: '他看了看門。' }] }, smith: { name: '鐵匠' } }, ...more } } });
export const REPLY = '他抬起頭。\n\n守門人：「門還開著。」\n\n你可以：再問一次／離開';

const pages = [];
afterEach(() => { for (const p of pages.splice(0)) { p.shell.dispose(); for (const c of p.ports) c.close(); } restoreGlobals(); });
/** Messages between ports take turns of their own. */
export const pass = async (n = 60) => { for (let i = 0; i < 6; i += 1) { await settle(n / 6); await new Promise((r) => { const c = new MessageChannel(); c.port1.onmessage = () => { c.port1.close(); r(); }; c.port2.postMessage(1); }); } };

/** The page, `who` signed in, with the scene's page in its frame (`kit`). Waits of the page itself end at once unless `slow`. */
export async function open({ api = playApi({ ids: true }), who = 'p_a', scenes = list(), page = PAGE, kit = true, frame = {}, player = {}, talk = {}, tab = null, local = null, unread = false, real = false, slow = false, touch = false, supports = {},
  popup = true, npcs = ['guard', 'smith', 'extra'], dark = null, ...more } = {}) {
  const p = { ...miniPage(HTML, page), api, slow, real, supports, npcs, dark, toScene: [], ports: [], focus: true, spoken: [], told: [], raw: [], windows: [], went: [], srcs: [], load, door, clock: { now: () => performance.now() } };
  const { document, window } = p;
  if (who) api.signIn(who);
  useGlobals(p, { document, window, location: window.location, fetch: api.fetch });
  document.hasFocus = () => p.focus;
  // Where the keys go is the browser's to say: they come back to the page when something of it gets the focus, but not
  // while the page is still being told that it lost it
  p.away = false;
  document.comeBack = () => { if (p.away && !p.telling) { p.away = false; window.dispatchEvent(event('focus')); } };
  document.addEventListener('focusin', (e) => { if (e.target === p.iframe) p.away = true; else document.comeBack(); });
  const create = document.createElement;
  document.createElement = (tag) => {
    const el = create(tag);
    if (tag === 'iframe') {
      p.iframe = el;
      el.focused = 0;
      const set = el.setAttribute.bind(el);
      el.setAttribute = (name, value) => { if (name === 'src') p.srcs.push(value); set(name, value); };
      const focus = el.focus.bind(el);
      el.focus = () => { el.focused += 1; focus(); };
      el.contentWindow = { postMessage(data, origin, ports = []) { p.toScene.push({ data, origin }); p.deliver?.({ data: structuredClone(data), origin: SHELL, source: p.parent, ports }); } };
    }
    return el;
  };
  /** The window around, as the scene has it: it can be posted to, and nothing else. */
  p.parent = { postMessage(data, origin) { if (origin === SHELL) p.fromWindow(structuredClone(data)); } };
  p.fromWindow = (data, { origin = 'null', source = p.iframe.contentWindow, ports = [] } = {}) => window.dispatchEvent({ type: 'message', data, origin, source, ports });
  if (local) window.localStorage = local;                       // what this browser keeps
  if (tab) window.sessionStorage = tab;                         // the same tab as a page before
  // Every word at the top, also those gone by now; the page puts a copy of the element in its place for each person at it
  const heard = (bar) => {
    const [put, copy] = [bar.replaceChildren.bind(bar), bar.cloneNode.bind(bar)];
    bar.replaceChildren = (...nodes) => { if (nodes.length) p.told.push(nodes.join('')); put(...nodes); };
    bar.cloneNode = (deep) => heard(copy(deep));
    return bar;
  };
  heard(document.getElementById('toast'));
  p.channel = { close() {} };
  const signIn = { go: (to) => p.went.push(to), channel: () => p.channel,
    open: (...a) => { if (!popup) return null; const w = { opener: 'the page', location: { href: '' }, args: a, focus() {} }; w.top = w; p.windows.push(w); return w; } };
  p.shell = startShell(scenes, { page, unread, freshMs: 0, leaveMs: 0, leftMs: 0, touch: () => (typeof touch === 'function' ? touch() : touch), signIn, frame: { slowMs: 9999, lostMs: 9998, ...frame }, player, talk: { letterMs: 0, fits: () => true, ...talk },
    speech: { enabled: true, say(text, voice, done) { p.spoken.push([text, voice.tone]); p.spoke?.(); if (p.slowly) p.spoke = done; else done(); }, stop() { p.spoken.push(null); p.spoke?.(); p.spoke = null; }, toggle() {} }, ...more });
  pages.push(p);
  p.$ = (id) => document.getElementById(id);
  p.press = (where, text) => { const b = p.$(where).querySelectorAll('button').find((x) => x.textContent === text || (x.querySelector('small') && x.textContent.startsWith(text))); if (!b) throw new Error(`no ${text} in ${where}: ${p.$(where).textContent}`); b.click(); return pass(); };
  if (kit && p.iframe && !p.srcs.length) await pass(120);       // (it waits for who is here)
  if (kit && p.srcs.length) p.load();
  await pass(120);
  return p;
}
/** Through the door: into the scene, signed in or not. */
async function door() {
  await this.press('door', this.$('door').textContent.includes('進場') ? '進場' : '先逛逛');
  await new Promise((r) => { setImmediate(r); }); await pass();
  return this;
}
/** Load the scene's page in the frame, with the kit; it is there at once, unless `supports.progress`. */
function load() {
  const p = this;
  const on = {};
  const w = { innerWidth: 1280, innerHeight: 720, parent: this.parent, addEventListener: (type, fn) => { (on[type] ??= []).push(fn); } };
  p.said = [];
  const log = (name) => (...a) => p.said.push([name, ...a.map((x) => (x && typeof x === 'object' && !Array.isArray(x) ? { ...x } : x))]);
  const context = vm.createContext({ window: w, location: { search: new URL(p.iframe.getAttribute('src')).search }, URL, URLSearchParams, performance: p.clock, document: { exitPointerLock: log('unlock') }, dark: (on) => p.dark?.(on), log });
  p.on = (type, e = {}) => (on[type] ?? []).forEach((fn) => fn(e));
  p.deliver = (e) => { if (e.ports[0]) p.ports.push(e.ports[0]); setImmediate(() => { p.on('message', e); e.ports[0]?.addEventListener('message', (m) => p.raw.push(structuredClone(m.data))); }); };      // raw: as it came, not as the kit reads it
  vm.runInContext(`${KIT.replace('export function', 'function')}; globalThis.link = connectShell({ npcs: ${JSON.stringify(p.npcs)}, progress: ${Boolean(p.supports.progress)}, acts: ${p.supports.acts !== false}, steps: ${Boolean(p.supports.steps)}, areas: ${Boolean(p.supports.areas)}, thumbs: ${Boolean(p.supports.thumbs)}, hails: ${Boolean(p.supports.hails)}, onGuide: ${p.supports.guide ? "log('guide')" : 'null'}, onInput: ${p.supports.input ? "log('input')" : 'null'}, onAudio: ${p.supports.audio ? "log('audio')" : 'null'}, onHud: ${p.supports.hud ? "log('hud')" : 'null'}, onHunts: ${p.supports.hunts ? "log('hunts')" : 'null'}, onPeople: ${p.supports.people ? "log('people')" : 'null'}, onWave: ${p.supports.wave ? "log('wave')" : 'null'}, onSit: ${p.supports.sit ? "log('sit')" : 'null'}, onPoint: ${p.supports.point ? "log('point')" : 'null'}, onLoop: ${p.supports.loop ? "log('loop')" : 'null'}, onDrunk: log('drunk'), onDark: dark,
    onSettings: ${p.supports.settings ? "log('settings')" : 'null'}, onSettingsMenu: log('settingsMenu'),
    onOpen: ${p.supports.open === false ? 'null' : "log('open')"}, onThinking: log('thinking'), onSpeaking: log('speaking'), onTalk: log('talk'), onPresent: (n) => log('present')(n.join()), onTime: log('time'), onPause: log('pause') })`, context);
  p.link = context.link;
  p.sceneSaid = (name) => p.said.filter(([n]) => n === name).map(([, ...a]) => a);
}

export const input = (p) => p.$('reply').querySelector('input');
/** The scene takes the focus by script, as a browser lets it; the page only sees that it has lost it. */
export function steal(p) { p.iframe.focus(); lose(p); }
/** The window says that it was left. */
export function lose(p) { p.telling = true; p.window.dispatchEvent(event('blur')); p.telling = false; }
/** Stand with somebody and talk to them, by the talk key. */
export async function meet(p, npc = 'guard') { p.link.near(npc); await pass(); p.link.meet(npc); await pass(); }
/** Write and send. */
export async function say(p, text) { input(p).write(text); input(p).key('Enter'); await pass(120); }
