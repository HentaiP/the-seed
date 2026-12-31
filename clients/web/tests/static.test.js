// Checks over the client's source files: every string key used exists, and the security rules of the client
// hold (no HTML parsing of data, CSP-friendly markup, no third-party loads, no credentials in web storage).

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join, dirname } from 'node:path';
import { progressText, STRINGS, t, has, aheadText, weatherText } from '../src/strings.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (p) => readFileSync(join(root, p), 'utf8');
const srcFiles = readdirSync(join(root, 'src')).filter((f) => f.endsWith('.js')).map((f) => `src/${f}`);
const html = read('index.html');
const css = read('styles.css');
const app = read('src/app.js');

test('t() fills placeholders and leaves unknown ones visible', () => {
  assert.equal(t('turn.queued', { position: 2 }), STRINGS['turn.queued'].replace('{position}', '2'));
  assert.equal(t('turn.queued'), STRINGS['turn.queued']);
  assert.equal(t('no.such.key'), 'no.such.key');
  assert.equal(has('login.button'), true);
});

test('a queued turn says how many are before it and about how long, as far as the server says it', () => {
  for (const [said, is] of [[{ position: 2 }, '前面還有 2 個行動。'], [{ position: 0 }, '排隊中……'], [{ position: null, startsIn: null }, '排隊中……'],
    [{ position: 3, startsIn: 40 }, '前面還有 3 個行動，約 40 秒。'], [{ position: 0, startsIn: 80 }, '排隊中，約 80 秒。'],
    [{ position: 9, startsIn: 90 }, '前面還有 9 個行動，約 2 分鐘。'], [{ position: 1, startsIn: 180 }, '前面還有 1 個行動，約 3 分鐘。'],
    [{ position: 2, startsLate: true }, '前面還有 2 個行動，比預期久。'], [{ position: 0, startsLate: true }, '排隊中，比預期久。']]) {
    for (const connection of ['stream', 'polling']) assert.equal(progressText({ phase: 'queued', connection, ...said }), is);
  }
});

test('a page without a stream still says that it asks while the answer is written, and that it comes back', () => {
  assert.equal(progressText({ phase: 'running', connection: 'polling' }), STRINGS['turn.polling']);
  assert.equal(progressText({ phase: 'queued', connection: 'reconnecting', position: 1, startsIn: 20 }), STRINGS['turn.reconnecting']);
});

test('every key used in index.html and app.js exists in strings.js', () => {
  const used = new Set();
  for (const m of html.matchAll(/data-i18n(?:-[a-z-]+)?="([^"]+)"/g)) used.add(m[1]);
  for (const m of app.matchAll(/\bt\('([a-zA-Z0-9_.]+)'/g)) used.add(m[1]);
  const missing = [...used].filter((k) => !has(k));
  assert.deepEqual(missing, []);
  assert.ok(used.size > 50, `found ${used.size} keys`);
});

test('every login_error code, void reason and §2.9 error code has a string', () => {
  for (const c of ['denied', 'state_invalid', 'not_member', 'unavailable']) assert.ok(has(`login.error.${c}`), c);
  for (const c of ['cancelled', 'queue_timeout', 'turn_timeout', 'revalidation_failed', 'rule_violation',
    'model_unavailable', 'server_restarted', 'internal']) assert.ok(has(`void.${c}`), c);
  for (const c of ['bad_request', 'unauthenticated', 'not_member', 'csrf_failed', 'not_found', 'no_character',
    'turn_not_found', 'method_not_allowed', 'not_acceptable', 'character_exists', 'name_taken', 'turn_in_progress',
    'idempotency_conflict', 'turn_gone', 'turn_already_committed', 'turn_finished', 'length_required', 'payload_too_large',
    'unsupported_media_type', 'invalid_name', 'invalid_action', 'invalid_message', 'rate_limited_minute',
    'rate_limited_daily', 'rate_limited', 'rate_limited_auth', 'too_many_streams', 'internal', 'zone_busy',
    'server_busy', 'logged_out_unsaved', 'world_paused', 'world_full', 'support_unavailable', 'invalid_destination', 'commit_unknown',
    'message_in_progress', 'delete_incomplete', 'message_not_found', 'view_changed', 'zone_changed']) assert.ok(has(`error.${c}`), c);
});

test('a missing support message has its own words, never a lost turn\'s', () => {
  assert.match(t('error.message_not_found'), /訊息/);
  assert.notEqual(t('error.message_not_found'), t('error.turn_not_found'));
});

test('the move between zones is 換區 everywhere the client says it', () => {
  const texts = [read('src/strings.js'), read('README.md'), read('index.html'), read('dev/fake_play_server.py')];
  const gate = new RegExp(['轉移', '門'].join(''));                  // the old word, built from parts
  for (const text of texts) assert.doesNotMatch(text, gate);
  assert.match(t('travel.heading'), /換區/);
});

test('newer server states have their own words: commit unknown, a pause, a world opened again', () => {
  assert.match(t('turn.commitUnknown'), /核對.*請勿重送/);
  assert.match(t('error.commit_unknown'), /核對.*無法取消/);
  assert.match(t('error.world_paused'), /維護/);
  assert.doesNotMatch(t('error.server_busy'), /[{}]/);
  assert.match(t('error.server_busy.retry', { seconds: 5 }), /5 秒/);
  for (const [key, text] of Object.entries(STRINGS)) assert.doesNotMatch(text, /\{attempt\}|第 ?\d+ ?次/, key);        // (which time it is helps nobody)
  assert.match(t('error.delete_incomplete'), /刪除沒有完成/);
  assert.match(t('void.internal'), /沒有寫入/);
  assert.match(t('error.message_in_progress'), /等回覆/);
  // The commit-unknown state never offers a cancel the server would refuse (409 commit_unknown).
  assert.match(app, /btnCancelTurn\.hidden = !\(turn\.turnId && !turn\.commitUnknown/);
});

test('weather ids: common names in Chinese, time-of-day compounds read part by part, anything else as it came', () => {
  for (const [id, expected] of [['clear', '晴'], ['sunny', '晴'], ['cloudy', '多雲'], ['cloud', '多雲'], ['overcast', '陰'],
    ['rain', '雨'], ['rainy', '雨'], ['drizzle', '毛毛雨'], ['snow', '雪'], ['sleet', '雨夾雪'], ['hail', '冰雹'],
    ['fog', '霧'], ['mist', '薄霧'], ['storm', '暴風雨'], ['thunderstorm', '雷雨'], ['wind', '強風'], ['gale', '強風'],
    ['partly_cloudy', '多雲時晴']]) {
    assert.equal(weatherText(id), expected, id);
  }
  for (const [id, expected] of [['evening_cloud', '傍晚，多雲'], ['clear_dusk', '黃昏，晴'], ['morning_mist', '早晨，薄霧'],
    ['night_rain', '夜晚，雨'], ['midnight_snow', '深夜，雪'], ['evening_thunderstorm', '傍晚，雷雨'],
    ['dawn_fog', '黎明，霧'], ['rain_snow', '雨雪']]) {
    assert.equal(weatherText(id), expected, id);
  }
  for (const id of ['thin_mist', 'river_fog', 'acid_rain_x', 'hailstorm_extra', 'unknown', '傍晚', 'evening_', '']) {
    assert.equal(weatherText(id), id, id || 'empty');
  }
  assert.equal(weatherText(undefined), '');
  assert.equal(weatherText(null), '');
});

test('the /play v1 additions have their strings: travel errors, opening, suggestions, the support hint', () => {
  for (const c of ['turn_in_progress', 'invalid_destination']) assert.ok(has(`travel.error.${c}`), c);
  assert.ok(has('error.invalid_destination'));
  assert.equal(t('support.askMe'), '不知道要做什麼時，可以問我。');
  assert.match(html, /data-i18n="support\.askMe"/);
  for (const id of ['opening-card', 'suggestions', 'travel-panel', 'travel-confirm', 'btn-undo-fill']) {
    assert.match(html, new RegExp(`id="${id}"`), id);
  }
});

test('the support entry follows the session: generic strings and the server name', () => {
  assert.equal(t('header.supportAria'), '客服對話');
  assert.equal(t('support.heading'), '客服');
  assert.equal(t('support.agent'), '客服');
  assert.equal(t('header.supportUnavailable'), '客服未開放');
  assert.match(app, /session\?\.support\?\.available === false/);
  assert.match(app, /session\?\.support\?\.display_name/);
});

test('a suggestion only fills the input: the fill handler never submits', () => {
  const body = app.slice(app.indexOf('function fillAction('), app.indexOf('function undoFill('));
  assert.ok(body.length > 100);
  assert.ok(!/submitAction|postTurn|requestSubmit|\.submit\(/.test(body));
});

test('string values are plain text (no markup) and have no empty values', () => {
  for (const [k, v] of Object.entries(STRINGS)) {
    assert.equal(typeof v, 'string', k);
    assert.ok(v.length > 0, k);
    assert.ok(!/<[a-z/!]/i.test(v), `${k} looks like markup`);
  }
});

test('no HTML parsing of strings anywhere in the client code', () => {
  for (const f of srcFiles) {
    const code = read(f).replace(/^\s*\/\/.*$/gm, '');
    for (const bad of [/\.innerHTML\b/, /\.outerHTML\b/, /insertAdjacentHTML/, /document\.write/, /\beval\s*\(/,
      /new Function\s*\(/, /createContextualFragment/, /DOMParser/, /setTimeout\(\s*['"`]/]) {
      assert.ok(!bad.test(code), `${f} uses ${bad}`);
    }
  }
});

test('index.html is CSP-friendly: no inline script, inline style, or inline handlers', () => {
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
  assert.ok(scripts.length >= 1);
  for (const [, attrs, body] of scripts) {
    assert.match(attrs, /\bsrc="[^"]+"/);
    assert.equal(body.trim(), '');
  }
  assert.ok(!/<style\b/i.test(html), 'no <style>');
  assert.ok(!/\sstyle=/i.test(html), 'no style attributes');
  assert.ok(!/\son[a-z]+=/i.test(html), 'no inline event handlers');
  assert.ok(!/javascript:/i.test(html), 'no javascript: URLs');
  assert.match(html, /http-equiv="Content-Security-Policy"/);
  assert.ok(!/style\.[a-zA-Z]+\s*=|\.style\.setProperty|cssText/.test(app), 'app.js sets no inline styles');
});

test('no third-party loads: no external URLs, fonts, or trackers', () => {
  for (const [name, text] of [['index.html', html], ['styles.css', css], ...srcFiles.map((f) => [f, read(f)])]) {
    assert.ok(!/https?:\/\//i.test(text.replace(/^\s*\/\/.*$/gm, '')), `${name} references an absolute URL`);
    assert.ok(!/@import|@font-face|url\(/i.test(name.endsWith('.css') ? text : ''), `${name} loads external CSS/fonts`);
  }
});

test('no credentials in web storage: only the theme key is stored, nothing in sessionStorage or cookies; one mark of another page is read and cleared there', () => {
  for (const f of srcFiles) {
    const code = read(f).replace(/^\s*\/\/.*$/gm, '')
      .replace("window.sessionStorage.getItem('seed.signin.window') === '1'", '')
      .replace("window.sessionStorage.removeItem('seed.signin.window')", '');
    assert.ok(!/sessionStorage/.test(code), `${f} uses sessionStorage`);
    assert.ok(!/document\.cookie/.test(code), `${f} touches document.cookie`);
    for (const m of code.matchAll(/localStorage\.setItem\(([^,]+),/g)) assert.equal(m[1].trim(), 'THEME_KEY', f);
  }
  assert.match(app, /const THEME_KEY = 'seed\.theme';/);
});

test('the client is world-agnostic: no world-specific names in the code or page', () => {
  // Built from parts (and escapes for the kana and han names) so the source itself carries none of them.
  const names = [
    'SA' + 'O',
    'Sword' + ' Art',
    'Ain' + 'crad',
    '\u30a2\u30a4\u30f3\u30af\u30e9\u30c3\u30c9',
    '\u827e\u6069\u845b\u6717\u7279',
    'Kiri' + 'to',
    '\u30ad\u30ea\u30c8',
  ];
  const pattern = new RegExp(`\\b${names[0]}\\b|` + names.slice(1).join('|'), 'i');
  for (const [name, text] of [['index.html', html], ...srcFiles.map((f) => [f, read(f)])]) {
    assert.ok(!pattern.test(text), name);
  }
});

test('only /play/v1 is called', () => {
  const api = read('src/api.js');
  assert.match(api, /export const API_BASE = '\/play\/v1';/);
  for (const f of srcFiles) {
    const code = read(f);
    for (const m of code.matchAll(/['"`](\/[a-z][^'"`]*)['"`]/g)) {
      assert.ok(m[1].startsWith('/play/v1') || !/^\/(mcp|health|assets|play(?!\/v1))/.test(m[1]), `${f}: ${m[1]}`);
    }
  }
});

test('weather: the ids that packs use are shown in words, an unknown one stays an id (and the header hides it)', () => {
  assert.equal(weatherText('clear_sky'), '晴朗');
  assert.equal(weatherText('golden_dusk'), '金色黃昏');
  assert.equal(weatherText('no_such_weather_word'), 'no_such_weather_word');
});

test('how long until dark, in the dark until light; hours with other names say the next one that has a word; not known, nothing', () => {
  const ahead = (...list) => list.map(([period, minutes]) => ({ period, minutes }));
  for (const [here, said] of [
    [{ period: 'morning', ahead: ahead(['afternoon', 24], ['evening', 79], ['night', 112]) }, '約 1 小時 50 分鐘後天黑'],
    [{ period: 'evening', ahead: ahead(['night', 1], ['morning', 111]) }, '約 1 分鐘後天黑'],
    [{ period: 'night', ahead: ahead(['midnight', 5], ['dawn', 60], ['noon', 90]) }, '約 1 小時後天亮'],
    [{ period: 'morning', ahead: ahead(['afternoon', 40]) }, '約 40 分鐘後午後'],
    [{ period: 'low_tide', ahead: ahead(['slack', 9], ['noon', 59]) }, '約 59 分鐘後正午'],
    [{ period: 'low_tide', ahead: ahead(['slack', 9]) }, ''],
    [{ period: 'morning', ahead: [] }, ''], [{ period: 'morning' }, ''], [null, ''], [undefined, ''],
    [{ period: 'morning', ahead: [{ period: 'night', minutes: 'soon' }, { period: 'night', minutes: 0 }, null, { period: '<b>', minutes: 3 }] }, ''],
  ]) assert.equal(aheadText(here), said, JSON.stringify(here));
});
