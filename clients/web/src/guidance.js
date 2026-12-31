// Reading the optional guidance fields of /play v1 (RFC-0004 §2.4, §2.5): a turn's `suggestions`, `/me.opening`
// and `/me.travel`. All of them are optional: a server without them gives null / [] here and the client shows nothing.
// The server already filters suggestions (count, length, control characters); the client checks again so a bad
// value only ever means "fewer buttons", never broken markup (everything is shown as text anyway).

export const SUGGESTIONS_MAX = 5;      // (a narrator offers fewer; in a fight there are four moves, and a drink of what heals)
export const SUGGESTION_MAX_CHARS = 40;
export const OPENING_QUESTS_MAX = 5;
export const OPENING_INTRO_MAX = 600;

const CONTROL = /[\p{Cc}\p{Cs}\p{Co}\u2028\u2029]/u;

function chars(s) {
  return Array.from(s).length;
}

/** One line of text: NFC, runs of white space folded to one space, trimmed. */
function oneLine(value) {
  return typeof value === 'string' ? value.normalize('NFC').replace(/\s+/gu, ' ').trim() : '';
}

/** Suggested actions: up to 5 distinct non-empty strings of at most 40 characters; anything else is dropped. */
export function cleanSuggestions(list) {
  if (!Array.isArray(list)) return [];
  const out = [];
  for (const item of list) {
    const text = oneLine(item);
    if (!text || chars(text) > SUGGESTION_MAX_CHARS || CONTROL.test(text) || out.includes(text)) continue;
    out.push(text);
    if (out.length === SUGGESTIONS_MAX) break;
  }
  return out;
}

/**
 * `/me.opening` → `{ zoneName, intro, quests, suggestions }`, or null when absent or empty. The intro keeps its
 * line breaks (shown with pre-wrap) and is cut at 600 characters; quests are titles (strings, or objects with a
 * `title`), at most 5.
 */
export function readOpening(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const zoneName = oneLine(raw.zone_name);
  let intro = typeof raw.intro === 'string' ? raw.intro.normalize('NFC').replace(/\r\n?/g, '\n').trim() : '';
  if (chars(intro) > OPENING_INTRO_MAX) intro = `${Array.from(intro).slice(0, OPENING_INTRO_MAX).join('')}…`;
  const quests = [];
  for (const q of Array.isArray(raw.quests) ? raw.quests : []) {
    const title = oneLine(typeof q === 'string' ? q : q?.title);
    if (title && !quests.includes(title)) quests.push(title);
    if (quests.length === OPENING_QUESTS_MAX) break;
  }
  const suggestions = cleanSuggestions(raw.suggestions);
  if (!zoneName && !intro && !quests.length && !suggestions.length) return null;
  return { zoneName, intro, quests, suggestions };
}

/**
 * `/me.travel` → `{ current, destinations: [{ zoneId, name, visited, direct }] }`, or null when the server has no travel.
 * `direct`: open to everyone, ahead of the player's own way: being there opens nothing after it. `near` is there, and true,
 * only for a zone one step away, where the world says which are.
 * Destinations without a zone id, repeats and the current zone are left out; a missing name shows the zone id.
 */
export function readTravel(raw) {
  if (!raw || typeof raw !== 'object' || !Array.isArray(raw.destinations)) return null;
  const current = typeof raw.current === 'string' ? raw.current : null;
  const destinations = [];
  const seen = new Set();
  for (const d of raw.destinations) {
    const zoneId = typeof d?.zone_id === 'string' ? d.zone_id : '';
    if (!zoneId || zoneId === current || seen.has(zoneId)) continue;
    seen.add(zoneId);
    destinations.push({ zoneId, name: oneLine(d.name) || zoneId, visited: d.visited === true, direct: d.direct === true, ...(d.near === true && { near: true }) });
  }
  return { current, destinations };
}

const AMOUNT_MAX = Number.MAX_SAFE_INTEGER;
const amount = (n) => (Number.isInteger(n) && n >= 0 && n <= AMOUNT_MAX ? n : null);

/**
 * `/me.bag` → `{ money, currency, items: [{ name, count, unit, about }] }`, or null in a world that keeps no count (or a server that
 * does not). What the player has is the server's to say: nothing here adds or takes away.
 */
export function readBag(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw) || amount(raw.money) === null) return null;
  const items = (Array.isArray(raw.items) ? raw.items : []).map((i) => ({ name: oneLine(i?.name), count: amount(i?.count), unit: oneLine(i?.unit), about: oneLine(i?.about) }));
  return { money: raw.money, currency: oneLine(raw.currency), items: items.filter((i) => i.name && i.count) };
}

/**
 * `/me.hunts` → whom the player may fight in the 3D scene now for what they leave: a Map, name → `{ hp, strike, through, left }` (what each has, what a blow of ×1
 * takes: the scene's own are so many times that, how much of a blow of theirs gets through in percent, how often they still leave something today). Null: this server, or this zone, has none of it.
 */
export function readHunts(raw) {
  if (!Array.isArray(raw)) return null;
  const out = new Map();
  for (const one of raw) {
    const [name, hp, strike, through, left] = [oneLine(one?.foe), amount(one?.hp), amount(one?.strike), amount(one?.through), amount(one?.left)];
    if (name && hp && strike && through !== null && through <= 100 && left !== null && !out.has(name)) out.set(name, { hp, strike, through, left });
  }
  return out;
}

/**
 * `/me.loop` → what a 3D scene may be told of what the player has with them: `{ potion: { name, left, heals }, hand, rest: { npc, zone, left, night }, learned }`: `hand` "" for
 * nothing; `rest`: with whom they slept last, and for how many minutes more it does them good, and a mark of that night; `learned`: the scenes' own codes; Of what is
 * not known, null. Null: this server has none of it.
 */
export function readLoop(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const { potion, rest } = raw;
  const some = (list) => (Array.isArray(list) ? list.map(oneLine).filter(Boolean) : []);
  return { potion: potion && amount(potion.left) !== null && amount(potion.heals) ? { name: oneLine(potion.name), left: potion.left, heals: potion.heals } : null,
    hand: typeof raw.hand === 'string' ? oneLine(raw.hand) : null,
    rest: rest && amount(rest.left) !== null ? { npc: oneLine(rest.npc), zone: oneLine(rest.zone), left: rest.left, night: oneLine(rest.night) } : null,
    learned: some(raw.learned) };
}

/**
 * Of a committed turn, what changed hands (`trade`) → `{ gave, got }`, each in the server's words ('' for nothing), with `left`, what there was
 * no room for, where there is any; `{ none: true }` when
 * it was about dealing and nothing did (`no_trade`), whatever the story says; with `madeUp`, what the server gave them once for
 * a quest they were in the middle of (`made_up`); else null.
 */
export function readTrade(turn) {
  const [gave, got, left] = [oneLine(turn?.trade?.gave), oneLine(turn?.trade?.got), oneLine(turn?.trade?.left)];
  const madeUp = oneLine(turn?.made_up);
  const dealt = gave || got || left ? { gave, got, ...(left ? { left } : {}) } : turn?.no_trade === true ? { none: true } : null;
  return madeUp ? { ...dealt, madeUp } : dealt;
}

/**
 * The suggestions to offer now: the opening's while there is one (a new zone: earlier turns were elsewhere, so
 * their suggestions no longer fit), else those of the newest committed turn. `turns` is newest first; a voided turn
 * changed nothing, so the committed turn before it still counts.
 */
export function currentSuggestions(opening, turns = []) {
  if (opening) return opening.suggestions;
  for (const tr of turns) {
    if (tr?.status === 'committed') return tr.state?.fight ? [] : cleanSuggestions(tr.suggestions);      // (the moves of a fight are of `/me`)
  }
  return [];
}

/**
 * `/me.flags` (or a turn's `state.flags`) → the labels the status panel lists. A flag is `{ id, zone }` (RFC-0004 §2.4:
 * two zones may hold a private flag of one name, and those are two flags); a turn record kept before the zone was
 * given holds `{ id }` or a plain string, and is shown by its id. An id held in more than one zone is shown with its
 * zone (`id（zone）`), so the two do not look like one flag listed twice.
 */
export function flagLabels(raw) {
  if (!Array.isArray(raw)) return [];
  const flags = [];
  for (const f of raw) {
    const id = typeof f === 'string' ? f : (typeof f?.id === 'string' ? f.id : '');
    if (!id) continue;
    flags.push({ id, zone: typeof f?.zone === 'string' ? f.zone : '' });
  }
  const zonesOf = new Map();
  for (const f of flags) zonesOf.set(f.id, (zonesOf.get(f.id) || new Set()).add(f.zone));
  const out = [];
  for (const f of flags) {
    const label = zonesOf.get(f.id).size > 1 && f.zone ? `${f.id}（${f.zone}）` : f.id;
    if (!out.includes(label)) out.push(label);
  }
  return out;
}

/**
 * `me` with a committed turn's `state` laid over it, unless that state is older: `state_version` counts committed
 * turns and moves alike (RFC-0004 §2.4), so a turn's result that arrives after a travel is smaller than the `/me` read
 * after it, and the newer location is kept. A state without a version (or a `me` without one) is taken as before.
 */
export function withTurnState(me, state) {
  if (!me) return me;
  if (!state || typeof state !== 'object') return me;
  const ours = me.state_version;
  const theirs = state.state_version;
  if (Number.isInteger(ours) && Number.isInteger(theirs) && theirs < ours) return me;
  return { ...me, ...state };
}

/** The engine's heading for the offered actions at the end of a turn's text (CHOICES_HEAD in the session gate). */
export const CHOICES_HEAD = '你可以：';

/**
 * A turn's narration as the story log shows it: without its last paragraph when that paragraph is the offered actions
 * (`\n\n` + CHOICES_HEAD + the choices), which the suggestion buttons already show. Same rule as the engine's
 * `body_of`: only a last paragraph is cut, and a text without one is left as it is.
 */
export function narrationBody(text) {
  if (typeof text !== 'string') return '';
  const sep = '\n\n' + CHOICES_HEAD;
  const at = text.lastIndexOf(sep);
  if (at < 0 || text.slice(at + 2).includes('\n\n')) return text;
  return text.slice(0, at).trimEnd();
}

/**
 * A committed turn's `passages` → `[{ kind: 'narration', text } | { kind: 'line', name, text }]`, in order, without the
 * offered actions (the server leaves them out). A kind not known here is narration. Null when the server does not say
 * them (an older one, a record of before, or a list that cannot be read whole): then only the text is known, and nothing
 * in it says who speaks.
 */
export function readPassages(raw) {
  if (!Array.isArray(raw)) return null;
  const out = [];
  for (const p of raw) {
    if (typeof p?.text !== 'string') return null;
    const name = p.kind === 'line' ? oneLine(p.name) : '';
    if (p.kind === 'line' && !name) return null;
    if (p.text.trim()) out.push(name ? { kind: 'line', name, text: p.text } : { kind: 'narration', text: p.text });
  }
  return out;
}

/**
 * The story of a turn as one text: its passages put together. When the server does not say them, its narration as it is: a
 * last paragraph that looks like the offered actions may be the story's own.
 */
export function storyText(narration, passages) {
  if (!passages) return typeof narration === 'string' ? narration : '';
  return passages.map((p) => (p.kind === 'line' ? `${p.name}：「${p.text}」` : p.text)).join('\n\n');
}
