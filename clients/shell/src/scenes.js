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
//       "signInHere": true,                                            this page and signed-in.html are the server's return_paths
//       "separateSite": true,                                          only where both names end alike and are two sites
//       "closed": true,                                                not now: the player is told so, also on a page that is open
//       "npcs": { "musician": { "name": "老樂師", "role": "樂師", "voice": { "pitch": 0.9, "rate": 1, "prefer": ["…"], "tone": 300 },
//         "pronoun": "他", "waits": [{ "act": "think", "text": "他想了一下。" }] } } } } }  what they do, and what is written, while an answer is awaited

import { oneLine } from '../../bridge3d/src/turn-text.js';
import { isCode, slug } from './protocol.js';

export class SceneError extends Error {
  constructor(code, detail = '') { super(detail || code); this.name = 'SceneError'; this.code = code; }
}

const text = (value, max) => (typeof value === 'string' ? value.normalize('NFC').trim().slice(0, max) : '');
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
  url.searchParams.set('shell', here.origin);
  const npcs = new Map();
  const names = new Set();
  for (const [code, npc] of Object.entries(raw.npcs ?? {})) {
    const name = oneLine(text(npc?.name, 40));
    if (!isCode(code) || !name || names.has(name)) throw new SceneError('bad_list', `npcs.${code}`);
    names.add(name);
    const voice = npc.voice ?? {};
    const waits = (Array.isArray(npc.waits) ? npc.waits : []).map((w) => ({ act: slug(w?.act), text: text(w?.text, 60) })).filter((w) => w.act && w.text).slice(0, 8);
    npcs.set(code, { name, role: text(npc.role, 40), pronoun: text(npc.pronoun, 4) || '他', waits: waits.length ? waits : [{ act: 'think', text: `${name}想了一下。` }],
      voice: { pitch: number(voice.pitch, 0, 2, 1), rate: number(voice.rate, 0.5, 2, 1), tone: number(voice.tone, 80, 1000, 300),
        prefer: (Array.isArray(voice.prefer) ? voice.prefer : []).map((p) => text(p, 40)).filter(Boolean).slice(0, 12) } });
  }
  const zone = text(raw.zone, 80);
  if (!zone) throw new SceneError('bad_list', 'zone');
  const cover = (Array.isArray(raw.cover) ? raw.cover : []).slice(0, 2).filter((c) => typeof c === 'string' && COVER.test(c));
  const title = text(raw.title, 60) || id;
  return { id, title, number: text(raw.number, 20), place: text(raw.place, 20) || title, author: author(raw.author), cover: { wide: cover[0] ?? null, tall: cover[1] ?? cover[0] ?? null }, src: url.href, zone, npcs, talkKey: text(raw.talkKey, 12) || 'E', signInHere: raw.signInHere === true };
}
