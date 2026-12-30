// Consent to data collection (RFC-0004 §2.18): reading /me.consent, the PUT the client sends, and the dialog's rules
// (both answers alike, none preselected, no closing a question that must be answered).

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { join, dirname } from 'node:path';
import { readConsent, mustAsk, askedAgain, noticeParagraphs, consentStateKey, consentBody, QUESTION_MAX, NOTICE_MAX }
  from '../src/consent.js';
import { createApi } from '../src/api.js';
import { t, has } from '../src/strings.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const html = readFileSync(join(root, 'index.html'), 'utf8');
const app = readFileSync(join(root, 'src/app.js'), 'utf8');
const css = readFileSync(join(root, 'styles.css'), 'utf8');

const given = (over = {}) => ({ state: 'unanswered', version: null, current_version: 1, question: '可以蒐集嗎？',
  notice: '保存：行動。\n用途：改善。', ...over });

test('no consent object: the server does not ask, and nothing is asked', () => {
  for (const raw of [undefined, null, [], 'unanswered', 1, {}, { state: 'maybe', question: 'q' },
    given({ question: '' }), given({ question: '   ' }), given({ question: 3 })]) {
    assert.equal(readConsent(raw), null, JSON.stringify(raw));
    assert.equal(mustAsk(readConsent(raw)), false);
  }
});

test('unanswered, granted and declined are read as the server says for the current version', () => {
  assert.deepEqual(readConsent(given()), { state: 'unanswered', version: null, currentVersion: 1, question: '可以蒐集嗎？',
    notice: '保存：行動。\n用途：改善。' });
  assert.equal(mustAsk(readConsent(given())), true);
  assert.equal(readConsent(given({ state: 'granted', version: 1 })).state, 'granted');
  assert.equal(readConsent(given({ state: 'declined', version: 1 })).state, 'declined');
  assert.equal(mustAsk(readConsent(given({ state: 'granted', version: 1 }))), false);
  assert.equal(mustAsk(readConsent(given({ state: 'declined', version: 1 }))), false);
});

test('an answer to another version is asked again, whatever state it claims', () => {
  for (const over of [{ state: 'granted', version: 1, current_version: 2 }, { state: 'declined', version: 3, current_version: 2 },
    { state: 'granted', version: null }, { state: 'granted', version: 1, current_version: null },
    { state: 'granted', version: '1' }, { state: 'granted', version: 1.5, current_version: 1.5 }]) {
    const consent = readConsent(given(over));
    assert.equal(consent.state, 'unanswered', JSON.stringify(over));
    assert.equal(mustAsk(consent), true);
  }
  assert.equal(askedAgain(readConsent(given({ state: 'unanswered', version: 1, current_version: 2 }))), true);
  assert.equal(askedAgain(readConsent(given())), false, 'never answered: asked, not asked again');
});

test('the current choice has its own words, a changed notice included', () => {
  assert.equal(consentStateKey(readConsent(given({ state: 'granted', version: 1 }))), 'consent.current.granted');
  assert.equal(consentStateKey(readConsent(given({ state: 'declined', version: 1 }))), 'consent.current.declined');
  assert.equal(consentStateKey(readConsent(given())), 'consent.current.unanswered');
  assert.equal(consentStateKey(readConsent(given({ version: 1, current_version: 2 }))), 'consent.current.reask');
  assert.equal(consentStateKey(null), null);
  for (const key of ['consent.current.granted', 'consent.current.declined', 'consent.current.unanswered',
    'consent.current.reask']) assert.ok(has(key), key);
});

test('the notice is shown line by line as text, bounded like the server bounds it', () => {
  assert.deepEqual(noticeParagraphs('第一行\r\n\r\n  第二行  \n<b>第三行</b>'), ['第一行', '第二行', '<b>第三行</b>']);
  assert.deepEqual(noticeParagraphs(''), []);
  assert.deepEqual(noticeParagraphs(null), []);
  const long = readConsent(given({ question: '問'.repeat(QUESTION_MAX + 5), notice: '𠀀'.repeat(NOTICE_MAX + 5) }));
  assert.equal([...long.question].length, QUESTION_MAX);
  assert.equal([...long.notice].length, NOTICE_MAX, 'counted in code points');
  assert.equal(readConsent(given({ notice: undefined })).notice, '');
});

test('the answer is one boolean: nothing else is ever sent', () => {
  assert.deepEqual(consentBody(true), { collect: true });
  assert.deepEqual(consentBody(false), { collect: false });
  for (const bad of [undefined, null, 'true', 1, 0]) assert.throws(() => consentBody(bad), TypeError);
});

test('PUT /me/consent carries the body and the CSRF value; GET /me never does', async () => {
  const calls = [];
  const api = createApi({ fetchImpl: async (url, init) => {
    calls.push({ url, ...init, headers: { ...init.headers } });
    return new Response(JSON.stringify({ me: { consent: { state: 'granted' } } }),
      { status: 200, headers: { 'Content-Type': 'application/json' } });
  } });
  api.setCsrf('c-9');
  await api.getMe();
  const { data } = await api.setConsent(false);
  assert.equal(data.me.consent.state, 'granted');
  const [get, put] = calls;
  assert.equal(get.headers['X-Seed-CSRF'], undefined);
  assert.equal(put.url, '/play/v1/me/consent');
  assert.equal(put.method, 'PUT');
  assert.equal(put.headers['X-Seed-CSRF'], 'c-9');
  assert.equal(put.headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(put.body), { collect: false });
  assert.equal(put.credentials, 'same-origin');
  await assert.rejects(() => api.setConsent('yes'), TypeError);
  assert.equal(calls.length, 2, 'a value that is not a boolean is never sent');
});

test('the dialog: question, scrollable notice, two alike answers, none preselected, logout inside', () => {
  const dialog = html.slice(html.indexOf('<dialog id="consent-dialog"'), html.indexOf('</dialog>', html.indexOf('<dialog id="consent-dialog"')));
  assert.ok(dialog.length > 200);
  assert.match(dialog, /aria-labelledby="consent-heading"/);
  assert.match(dialog, /id="consent-notice"[^>]*tabindex="0"[^>]*role="region"/, 'the notice scrolls by keyboard too');
  const agree = dialog.match(/<button[^>]*id="btn-consent-agree"[^>]*>/)[0];
  const decline = dialog.match(/<button[^>]*id="btn-consent-decline"[^>]*>/)[0];
  const classOf = (tag) => tag.match(/class="([^"]+)"/)[1];
  assert.equal(classOf(agree), classOf(decline), 'both answers look the same');
  assert.doesNotMatch(classOf(agree), /primary/);
  for (const tag of [agree, decline]) {
    assert.doesNotMatch(tag, /autofocus|aria-pressed|checked|\bdefault\b/);
    assert.match(tag, /type="button"/, 'Enter submits nothing');
  }
  assert.doesNotMatch(dialog, /<form\b/);
  assert.doesNotMatch(html, /<dialog id="consent-dialog"[^>]*\sopen\b/);
  assert.match(dialog, /id="btn-consent-logout"/, 'logging out stays possible');
  assert.match(html, /id="btn-consent"[^>]*data-i18n="header\.consent"/, 'the header entry');
  assert.match(css, /\.consent-choices \{[^}]*grid-template-columns: 1fr 1fr/);
});

test('the flow: asked before the play view, Escape never dismisses a required answer, focus on the notice', () => {
  assert.match(app, /await enterPlayAfterConsent\(\);/);
  assert.doesNotMatch(app.slice(app.indexOf('async function start('), app.indexOf('function takeLoginError(')), /await enterPlay\(\)/);
  assert.match(app, /addEventListener\('cancel', \(e\) => \{ if \(consentRequired\) e\.preventDefault\(\); \}\)/);
  const open = app.slice(app.indexOf('function openConsent('), app.indexOf('function setConsentBusy('));
  assert.match(open, /ui\.consentNotice\.focus\(\)/);
  assert.doesNotMatch(open, /btnConsent(Agree|Decline)\.focus/);
  assert.match(app, /ui\.btnConsentClose\.hidden = required;/);
  assert.match(app, /ui\.btnConsentLogout\.hidden = !required;/);
});

test('the consent strings are plain and say what they are about', () => {
  assert.equal(t('header.consent'), '資料使用');
  assert.equal(t('consent.agree'), '同意');
  assert.equal(t('consent.decline'), '不同意');
  assert.match(t('consent.leadRequired'), /同意或不同意都可以照常遊玩/);
  assert.match(t('consent.current.reask'), /重新選擇/);
  assert.ok(has('error.consent_incomplete'));
});
