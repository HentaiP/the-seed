// The shell's own list of scenes (scenes.json, written by whoever runs the site): which address a scene has, which zone
// of the world it shows, and which character of the world each of its codes stands for. A scene is not asked for any of
// this. No DOM.
//
//   { "scenes": { "harbor": {
//       "number": "第 3 區", "title": "北港", "place": "舊碼頭",          over the name; the name; where one arrives
//       "url": "https://scenes.example/3f2a…/index.html",              another site than this page; one fixed version
//       "reviewed": "3f2a…",                                           that version, once somebody has read it (README)
//       "author": { "name": "阿海", "url": "https://…" },            who made it, said at the door and in the menu; or only a name
//       "cover": ["covers/harbor-wide.jpg", "covers/harbor-tall.jpg"], the picture of the door, on this site
//       "zone": "zone-021",
//       "talkKey": "E",                                                what its talk key says on it
//       "lookKeys": ["Z", "C"],                                        (if it has them) the keys that turn the view, left and right
//       "run": { "key": "Shift", "touch": "點「跑」" },                  (if one can run) the key to hold, and what is done with a finger
//       "signInHere": true,                                            this page and signed-in.html are the server's return_paths
//       "separateSite": true,                                          only where both names end alike and are two sites
//       "hud": "full",                                                 what is shown while one walks, to whom has not chosen: "full", "lite", or "device" (hud.js)
//       "appearance": "mist",                                       a look of its own, of this site's files (look.js); without it, or when it is not there, the page's
//       "closed": true,                                                not now: the player is told so, also on a page that is open
//       "looks": ["綠披風", "藍圍巾"],                                how it draws other players, look 0 first (kit/scene-people.js), begun anew after the last: said where one of them is chosen
//       "wields": { "bronze": "青銅劍" },                              what the scene can put into somebody's hand, and what the world calls it (loop.js)
//       "greets": { "bag": "兩瓶藥水。", "back": "你的行囊裡多了兩瓶藥水。" },     said once to each character (with `play.loop`): to a new one as they first open their bag, to who was here before it, as they come in
//       "npcs": { "musician": { "name": "老樂師", "role": "樂師", "voice": { "pitch": 0.9, "rate": 1, "prefer": ["…"], "tone": 300 },
//         "pronoun": "他", "waits": [{ "act": "think", "text": "他想了一下。" }],   what they do, and what is written, while an answer is awaited
//         "spots": { "bench": "坐在長椅上，抱著琴" } } },
//                                                                      an npc may have `goods`: a flag of the player's own (`/me.flags`) in the zone of that area; once it is set, what they sell to who has it is out to be seen (`shown` of loop.js)
//                                                                      an npc who lets rooms may have `stay`: { "price": 35, "words": "我要住一晚。", "done": "住下了。", "none": "沒有住到。" }: one press in the talk says these words, and once
//                                                                      the answer is read it is said whether they have the room (`done`, `none`: may be left out). The price is only
//                                                                      what the button says; what is paid is the pack's (a trade that `rests`), so both have to be the same
//       "foes": { "crab": "大石蟹" } } } }                              whom one can fight in the scene itself, and what the world calls them (hunts.js)
//                                                                      `spots`: where the scene may say that they are, and what the server tells the story of it (it reads this list too)
//
// A scene that one walks through several zones of (walk.js) has `areas` in the place of `zone`, `place` and `npcs`: a code the scene
// says when the player comes there → the same three, `foes`, and `query`, what the address of the scene ends with to begin there. The
// first is where one begins. A character, and a zone, is in one of them only.
//       "areas": { "quay": { "zone": "zone-021", "place": "舊碼頭", "query": "part=quay", "npcs": { … } }, "mill": { … } }

import { oneLine } from '../../bridge3d/src/turn-text.js';
import { SPOTS, isCode, slug } from './protocol.js';

const FOES = 32;
const WIELDS = 64;
const LOOK = /^[a-z0-9][a-z0-9-]{0,31}$/;                      // a directory of looks/
const AREAS = 32;                                              // of one scene
const QUERY = /^[\w.~-]+(?:=[\w.~-]*)?(?:&[\w.~-]+(?:=[\w.~-]*)?)*$/;

export class SceneError extends Error {
  constructor(code, detail = '') { super(detail || code); this.name = 'SceneError'; this.code = code; }
}

const text = (value, max) => (typeof value === 'string' ? [...value.normalize('NFC').trim()].slice(0, max).join('') : '');
const number = (value, low, high, otherwise) => (typeof value === 'number' && value >= low && value <= high ? value : otherwise);
const COVER = /^covers\/[A-Za-z0-9][\w-]*(?:\.[\w-]+)*\.(?:jpg|webp|avif|png)$/;
/** Who made the scene: words and an address, nothing of them trusted. Null without a name; an address that is not plain https is none. */
function author(raw) {
  const name = [...(text(typeof raw === 'string' ? raw : raw?.name, 400).replace(/[\p{C}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}\u2800]/gu, '').replace(/(\p{M}{4})\p{M}+/gu, '$1'))].slice(0, 40).join('').trim();
  if (!/[\p{L}\p{N}]/u.test(name)) return null;               // (nothing that can be read: a link nobody would know for one)
  let url = null;
  try { if (typeof raw.url === 'string' && raw.url.length <= 300) url = new URL(raw.url); } catch { /* none */ }
  return { name, url: url?.protocol === 'https:' && !url.username && !url.password ? url.href : null };
}
/** `hud`: what is shown while one walks, to somebody who chose nothing (hud.js). The first of them where the list says nothing. */
export const FIRST = Object.freeze(['full', 'lite', 'device']);
const LOCAL = new Set(['localhost', '127.0.0.1']);

/**
 * Whether two host names may be one site to a browser: 'same' (one is the other, or a part of it), 'alike' (their last
 * two parts are the same), or null. Which it is for 'alike' the names do not say: play.example.com and
 * scenes.example.com are one site, a.github.io and b.github.io are two. Below co.uk it takes the third part:
 * a.co.uk and b.co.uk are two sites, play.example.co.uk and scenes.example.co.uk are one (never "separateSite"). Only
 * the public suffix list tells, and it is not carried here: "separateSite": true is the operator's word for it.
 */
export function kinship(a, b) {
  const [x, y] = [a, b].map((h) => h.toLowerCase().replace(/\.$/, ''));
  if (x === y || x.endsWith(`.${y}`) || y.endsWith(`.${x}`)) return 'same';
  if ([x, y].some((h) => /^[\d.]+$|[:\[]/.test(h) || !h.includes('.'))) return null;      // an address, or a name without parts
  const last = (h) => h.split('.').slice(-2).join('.');
  return last(x) === last(y) ? 'alike' : null;
}

/** Which scene shows a zone: its id → the address of it, behind the shell's own. What is closed, or no scene, is left out. */
export function scenesByZone(list) {
  const out = new Map();
  for (const [id, s] of Object.entries(list?.scenes ?? {})) {
    if (!isCode(id) || !s || s.closed === true) continue;
    const areas = s.areas ? Object.entries(s.areas) : [[null, s]];
    for (const [area, one] of areas) {
      if (typeof one?.zone === 'string' && !out.has(one.zone.trim()) && (area === null || isCode(area))) out.set(one.zone.trim(), `?scene=${encodeURIComponent(id)}${areas.length === 1 ? '' : `&area=${encodeURIComponent(area)}`}`);
    }
  }
  return out;
}

/** The scene `id` of `list`, as the page at `page` (its URL) can show it. Throws a SceneError: the list is wrong, or has none. */
export function readScene(list, id, page) {
  const scenes = list?.scenes;
  if (typeof id !== 'string' || !isCode(id) || !scenes || !Object.hasOwn(scenes, id)) throw new SceneError('unknown');
  const raw = scenes[id];
  if (raw.closed === true) throw new SceneError('closed');
  const here = new URL(page);
  let url;
  try { url = new URL(raw.url); } catch { throw new SceneError('bad_list', 'url'); }
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && LOCAL.has(url.hostname))) throw new SceneError('bad_list', 'url is not https');
  // Somebody else's program is never served by our own site: requests from there carry the player's cookie, it can write
  // cookies for us, and a browser may run both in one process
  const kin = kinship(url.hostname, here.hostname);
  if (kin === 'same' && (url.protocol === 'https:' || url.origin === here.origin)) throw new SceneError('same_site', `${url.hostname} is a part of this site; scenes need a domain of their own`);
  if (kin === 'alike' && raw.separateSite !== true) {
    throw new SceneError('same_site', `${url.hostname} and ${here.hostname} end alike. If names below that ending belong to different people `
      + '(the public suffix list has it: github.io, ts.net; or a.co.uk and b.co.uk), say "separateSite": true for this scene; '
      + 'if both are the same name below a multi-part suffix (play.example.co.uk and scenes.example.co.uk are one site), do not; '
      + 'else give scenes a domain of their own');
  }
  if (/\\/.test(raw.url.split(/[?#]/, 1)[0]) || /%2f|%5c/i.test(url.pathname)) throw new SceneError('bad_list', 'url path');
  if (url.username || url.password) throw new SceneError('bad_list', 'url');
  // Only what somebody has read is opened, and only that version of it: another one is not reviewed by changing the address
  const local = url.protocol === 'http:';
  const version = /^\/(?:[\w.~-]+\/)*?([0-9a-f]{16})\//.exec(url.pathname);
  if (!(local && raw.reviewed === true) && (!version || raw.reviewed !== version[1])) {
    throw new SceneError('unreviewed', `"reviewed" has to be the version in its url`);
  }
  url.hash = '';
  const title = text(raw.title, 60) || id;
  const npcs = new Map();                                     // of all its areas
  const names = new Set();
  const areas = new Map();
  if (raw.areas !== undefined && (raw.areas === null || typeof raw.areas !== 'object' || Array.isArray(raw.areas) || !Object.keys(raw.areas).length || Object.keys(raw.areas).length > AREAS)) throw new SceneError('bad_list', 'areas');
  for (const [code, one] of raw.areas === undefined ? [[null, raw]] : Object.entries(raw.areas)) {
    const zone = text(one?.zone, 80);
    if (!zone || (code !== null && !isCode(code)) || [...areas.values()].some((a) => a.zone === zone)) throw new SceneError('bad_list', code === null ? 'zone' : `areas.${code}`);
    const src = new URL(url);
    if (code !== null && one.query !== undefined) {
      if (typeof one.query !== 'string' || !QUERY.test(one.query)) throw new SceneError('bad_list', `areas.${code}.query`);
      src.search = one.query;                                  // (the same files: only what is behind the ? is another)
    }
    src.searchParams.set('shell', here.origin);
    if (here.searchParams.has('soundlog')) src.searchParams.set('soundlog', '');      // ?soundlog: the scene keeps a record of its sound, for whoever looks into it
    const area = { code, zone, place: text(one.place, 20) || title, src: src.href, npcs: [], foes: new Map(Object.entries(one.foes ?? {}).slice(0, FOES).map(([foe, name]) => { if (!isCode(foe) || !text(name, 40)) throw new SceneError('bad_list', `foes.${foe}`); return [foe, text(name, 40)]; })) };
    // An area's optional loopFlags maps scene booleans to personal flag ids in this zone only.
    const fields = one.loopFlags ?? {};
    if (typeof fields !== 'object' || Array.isArray(fields) || Object.keys(fields).length > 24) throw new SceneError('bad_list', 'loopFlags');
    area.loopFlags = Object.entries(fields);
    for (const [alias, flag] of area.loopFlags)
      if (!/^[a-z][a-zA-Z0-9]{0,39}$/.test(alias) || alias in Object.prototype || ['type','potion','sword','rest','learned','shown','canShow'].includes(alias) ||
          typeof flag !== 'string' || !flag || flag.length > 80 || flag !== flag.trim()) throw new SceneError('bad_list', 'loopFlags');
    areas.set(code, area);
    for (const [who, npc] of Object.entries(one.npcs ?? {})) area.npcs.push(cast(who, npc));
  }
  /** One of the characters into `npcs`. */
  function cast(code, npc) {
    const name = oneLine(text(npc?.name, 40));
    if (!isCode(code) || !name || names.has(name) || npcs.has(code)) throw new SceneError('bad_list', `npcs.${code}`);
    names.add(name);
    const voice = npc.voice ?? {};
    const waits = (Array.isArray(npc.waits) ? npc.waits : []).map((w) => ({ act: slug(w?.act), text: text(w?.text, 60) })).filter((w) => w.act && w.text).slice(0, 8);
    // Optional first reply for showing an item before this zone's goods flag is set.
    const show = { item: text(npc.show?.item, 80), label: text(npc.show?.label, 40), words: text(npc.show?.words, 120) };
    const stay = { price: npc.stay?.price, words: text(npc.stay?.words, 120), done: text(npc.stay?.done, 60), none: text(npc.stay?.none, 60) };
    if (npc.stay !== undefined && !(Number.isSafeInteger(stay.price) && stay.price > 0 && stay.words)) throw new SceneError('bad_list', `npcs.${code}.stay`);
    npcs.set(code, { ...(npc.stay !== undefined && { stay }), ...(text(npc.goods, 80) && show.item && show.label && show.words && { show }), name, role: text(npc.role, 40), pronoun: text(npc.pronoun, 4) || '他', goods: text(npc.goods, 80) || null, spots: new Set(Object.keys(npc.spots ?? {}).filter(slug).slice(0, SPOTS)), waits: waits.length ? waits : [{ act: 'think', text: `${name}想了一下。` }],
      voice: { pitch: number(voice.pitch, 0, 2, 1), rate: number(voice.rate, 0.5, 2, 1), tone: number(voice.tone, 80, 1000, 300),
        prefer: (Array.isArray(voice.prefer) ? voice.prefer : []).map((p) => text(p, 40)).filter(Boolean).slice(0, 12) } });
    return code;
  }
  const wields = new Map(Object.entries(raw.wields ?? {}).slice(0, WIELDS).map(([what, name]) => { if (!isCode(what) || what === 'none' || !text(name, 40)) throw new SceneError('bad_list', `wields.${what}`); return [text(name, 40), what]; }));
  const appearance = typeof raw.appearance === 'string' && LOOK.test(raw.appearance) ? raw.appearance : null;       // (a name that is none is as none: the scene is there all the same)
  const cover = (Array.isArray(raw.cover) ? raw.cover : []).slice(0, 2).filter((c) => typeof c === 'string' && COVER.test(c));
  const [first] = areas.values();
  return { id, title, appearance, wields, greets: { bag: text(raw.greets?.bag, 60), back: text(raw.greets?.back, 60) }, looks: (Array.isArray(raw.looks) ? raw.looks : []).slice(0, 8).map((x) => text(x, 12)), number: text(raw.number, 20), author: author(raw.author), cover: { wide: cover[0] ?? null, tall: cover[1] ?? cover[0] ?? null }, npcs, talkKey: text(raw.talkKey, 12) || 'E',
    lookKeys: Array.isArray(raw.lookKeys) && raw.lookKeys.length === 2 && raw.lookKeys.every((k) => text(k, 12)) ? raw.lookKeys.map((k) => text(k, 12)) : [], run: { key: text(raw.run?.key, 12), touch: text(raw.run?.touch, 12) }, signInHere: raw.signInHere === true, hud: FIRST.includes(raw.hud) ? raw.hud : FIRST[0],
    /** Where one begins: what says which version of the scene this is. */
    src: first.src,
    areas,
    /** The one the player is in now (shell.js, walk.js). A scene of one zone has one, without a code. */
    area: first,
    get zone() { return this.area.zone; }, get place() { return this.area.place; } };
}
