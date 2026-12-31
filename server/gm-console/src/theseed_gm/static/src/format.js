// Words and numbers for the pages; no DOM here (tests/format.test.js).

// Control characters, bidi marks and isolates, zero-width characters, line and paragraph separators, fillers and tags.
// The server already writes them as escapes; what comes here all the same is made visible too.
const HIDDEN = /[\u{0}-\u{8}\u{b}-\u{1f}\u{7f}-\u{9f}\u{ad}\u{34f}\u{61c}\u{115f}\u{1160}\u{17b4}\u{17b5}\u{180b}-\u{180f}\u{200b}-\u{200f}\u{2028}-\u{202e}\u{2060}-\u{206f}\u{3164}\u{fe00}-\u{fe0f}\u{feff}\u{ffa0}\u{fff0}-\u{fffb}\u{e0000}-\u{e0fff}]/gu;

export function visible(text) {
  return String(text).replace(HIDDEN, (ch) => `\\u{${ch.codePointAt(0).toString(16)}}`);
}

// As in plain_text: count code points after normalisation, not the UTF-16 units of HTML maxlength.
export function fitsText(value, min, max) {
  const size = [...value.normalize('NFC').trim()].length;
  return size >= min && size <= max;
}

let zone = 'UTC';
export function setZone(name) {
  try {
    zone = new Intl.DateTimeFormat('zh-Hant-TW', { timeZone: name }).resolvedOptions().timeZone;
    return true;
  } catch (failure) {
    if (!(failure instanceof RangeError)) throw failure;
    zone = 'UTC';
    return false;
  }
}

const parts = (seconds, options) => new Intl.DateTimeFormat('zh-Hant-TW', { timeZone: zone, hourCycle: 'h23', ...options })
  .format(new Date(seconds * 1000));

export function clock(seconds) {
  return seconds === null || seconds === undefined ? '—'
    : parts(seconds, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

export function fullTime(seconds) {
  return parts(seconds, { year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export const hour = (seconds) => parts(seconds, { hour: '2-digit' }).replace(/\D/g, '');

export function ago(seconds, now) {
  if (seconds === null || seconds === undefined) return '沒有紀錄';
  const gone = Math.max(0, now - seconds);
  if (gone < 60) return '不到 1 分鐘前';
  if (gone < 3600) return `${Math.floor(gone / 60)} 分鐘前`;
  if (gone < 86400) return `${Math.floor(gone / 3600)} 小時前`;
  return `${Math.floor(gone / 86400)} 天前`;
}

export function duration(seconds) {
  if (seconds === null || seconds === undefined) return '—';
  if (seconds < 59.95) return `${seconds.toFixed(1)} 秒`;
  const whole = Math.round(seconds);                 // rounded first: never 60 seconds beside the minutes
  return `${Math.floor(whole / 60)} 分 ${whole % 60} 秒`;
}

export function bytes(count) {
  if (count === null || count === undefined) return '—';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let n = count;
  let unit = 0;
  while (n >= 1024 && unit < units.length - 1) { n /= 1024; unit += 1; }
  return `${unit === 0 ? n : n.toFixed(1)} ${units[unit]}`;
}

export const orDash = (value) => (value === null || value === undefined ? '—' : String(value));

/** A count of records of which `unread` files could not be read: the least it is, and never none for certain. */
export const counted = (n, unread) => (n === null || n === undefined ? '—' : !(unread > 0) ? String(n) : n > 0 ? `至少 ${n}` : '讀不全');

/** US dollars, with as many places as a small sum needs. */
export function money(value) {
  if (value === null || value === undefined) return '—';
  if (value === 0) return '$0';
  return `$${value.toFixed(value >= 1 ? 2 : value >= 0.01 ? 4 : 6)}`;
}

/**
 * A cost as far as it is known (`theseed_gm.costs`): `cost`, null when nothing of it is; `gaps`, how many of its `n` calls
 * are not wholly in it. What is not known is never written as $0, and what is known in part says so.
 */
export function spent(amount) {
  if (!amount || amount.cost === null || (amount.gaps > 0 && !(amount.cost > 0))) return '—';
  return amount.gaps > 0 ? `至少 ${money(amount.cost)}` : money(amount.cost);
}

/** The kinds of cost some days had, by what their calls went by then and not by the price of now: [name, key, tone]. */
export function kinds(days) {
  const had = (key) => days.some((d) => d.spent?.[key].n > 0);
  const timed = had('off') || had('peak');
  return [timed && ['離峰', 'off', 'ok'], had('flat') && ['固定價', 'flat', timed ? 'flat' : 'ok'], timed && ['尖峰', 'peak', 'peak']].filter(Boolean);
}

export const percent = (share) => (share === null || share === undefined ? '—' : `${(share * 100).toFixed(1)}%`);

export function tokens(count) {
  if (count === null || count === undefined) return '—';
  return count < 10000 ? String(count) : count < 1e6 ? `${(count / 1000).toFixed(1)}K` : `${(count / 1e6).toFixed(2)}M`;
}

/**
 * What `people` players of `turns` turns a day would come to, by the average turn of the last `count` days:
 * `scenario` is low (every turn off-peak), high (every turn at peak) or cost (as those days were).
 * Only turns whose cost is known whole are averaged; `left` is how many were not. Null when there is none.
 */
export function estimate(days, count, people, turns, scenario) {
  const last = days.slice(-count);
  const whole = last.reduce((n, d) => n + (d.whole_turns ?? 0), 0);
  const left = last.reduce((n, d) => n + (d.part_turns ?? 0), 0);
  const sum = last.reduce((n, d) => n + (d[`turn_${scenario}`] ?? 0), 0);
  if (!(whole > 0) || !(people >= 0) || !(turns >= 0)) return null;
  const each = sum / whole;
  return { each, day: each * people * turns, month: each * people * turns * 30, whole, left };
}

/** Whether what the turns of the last `count` days would have cost off-peak and at peak differs: only then may it be asked. */
export const hasScenarios = (days, count) => days.slice(-count).some((d) => (d.turn_low ?? null) !== (d.turn_high ?? null));

/** Whether an action is over, or nothing more is to be found out about it. */
export const isOver = (op) => ['done', 'refused', 'incomplete', 'not_sent', 'cancelled'].includes(op.state) || (op.state === 'unknown' && !op.stage);

/**
 * How long until an action is asked about again: a second while its dialog is open; once it was left, less and less often,
 * and one that may wait for days twice a minute. After `failures` looks in a row that gave nothing, longer each time;
 * null: given up, which is to be said.
 */
export function nextLook(alive, state, looks, failures) {
  if (failures >= 10) return null;
  if (failures > 0) return Math.min(60000, 1000 * 2 ** (failures - 1));
  if (alive) return 1000;
  return state === 'unknown' ? 30000 : Math.min(30000, 1000 + 250 * looks);
}

/** Whether a request that failed so may have been carried out all the same: every other code says that nothing was asked. */
export const mayHaveArrived = (code) => code === 'network' || code === 'internal';

/**
 * What the dialog of an action lets one do. `sent`: null while nothing is, 'sending' until the first answer, 'unsure' when
 * there was none (pressed again, the same is sent under the same id), then what the console last said of the action.
 * From the moment it is sent the fields are locked and closing is not called cancelling: that word is the command's
 * own, once it is seen to wait where it can be taken back.
 */
export function controls(sent) {
  if (sent === null) return { locked: false, close: '取消', go: true, withdraw: false };
  const over = typeof sent === 'object' && isOver(sent);
  return { locked: true, close: over ? '關閉' : '關閉（不會取消指令）', go: sent === 'unsure', withdraw: !over && sent.stage === 'queued' };
}

let ahead = 0;
/** How far the server's clock is ahead of this one, in seconds: an id is judged by the server's. */
export function setServerTime(seconds) { ahead = seconds - Date.now() / 1000; }

/** A one-time id for one action: a UUID of version 7, which carries the time it was made. */
export function newId(now = Date.now() + ahead * 1000, bytes = crypto.getRandomValues(new Uint8Array(10))) {
  const time = Math.floor(now).toString(16).padStart(12, '0');
  const rest = [...bytes];
  rest[0] = (rest[0] & 0x0f) | 0x70;
  rest[2] = (rest[2] & 0x3f) | 0x80;
  const hex = time + rest.map((b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
