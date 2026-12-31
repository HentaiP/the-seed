// What went wrong, in words: only what is so.
import { LAST_TURN } from '../../web/tests/play-api.js';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { describeError, describeFailed, describeProgress, describeVoid } from '../src/messages.js';
import { STRINGS, t } from '../../web/src/strings.js';

test('an answer was lost, and then something else went wrong: only that it is not certain, never that nothing was sent', () => {
  for (const code of ['zone_changed', 'view_changed', 'network', 'server_busy', 'signed_out', 'no_such_code', null]) {
    const said = describeFailed({ error: { code }, uncertain: true });
    assert.ok(said.endsWith(t('turn.uncertain')), code);
    assert.doesNotMatch(said, /未送出|未執行/, code);
    assert.equal(said, `${STRINGS[`error.${code}.unsure`] ?? ''}${t('turn.uncertain')}`);
  }
  assert.equal(describeFailed({ error: { code: 'zone_changed' }, uncertain: false }), t('error.zone_changed'));
  assert.equal(describeFailed({ error: { code: 'view_unchecked' }, uncertain: true }), t('error.view_unchecked'));       // that one was taken
});

test('a code without words, and a wait nobody told: something general; what the server wrote is for the console', () => {
  const warned = []; const { warn } = console; console.warn = (...a) => warned.push(a.join(' '));
  try {
    assert.equal(describeError({ code: 'new_thing', status: 418, message: 'stack at /srv/x' }), t('error.unknown'));
    assert.equal(describeVoid({ code: 'new_void', message: 'upstream 502' }), t('void.unknown'));
  } finally { console.warn = warn; }
  assert.match(warned.join('|'), /new_thing 418 stack at.*new_void.*upstream 502/);
  assert.equal(describeError({ code: 'rate_limited_minute' }), t('error.later'));
  assert.match(describeError({ code: 'rate_limited_minute', retryAfter: 7 }), /7/);
  for (const key of Object.keys(STRINGS).filter((k) => k.startsWith('error.') && !k.endsWith('.retry') && k !== 'error.requestId')) assert.doesNotMatch(describeError({ code: key.slice(6) }), /[{}—]|undefined|null/, key);
});

test('a busy server says why, or it is only busy', () => {
  const busy = (reason) => ({ status: 503, code: 'server_busy', details: reason ? { reason } : {}, retryAfter: 5 });
  assert.equal(describeError(busy('last_turn')), t('error.last_turn'));
  assert.equal(describeError(busy('maintenance')), t('error.maintenance'));
  for (const reason of ['full', 'new_one', null]) assert.equal(describeError(busy(reason)), t('error.server_busy.retry', { seconds: 5 }));
  for (const why of ['last_turn', 'full', 'maintenance']) assert.equal(describeProgress({ phase: 'submitting', attempt: 3, retryCode: why }), t(`turn.retrying.${why}`));
  for (const why of ['server_busy', 'zone_busy', 'network', null]) assert.equal(describeProgress({ phase: 'submitting', attempt: 3, retryCode: why }), t('turn.retrying'));
  assert.equal(describeVoid({ code: 'cancelled' }), t('void.cancelled'));
});

test('a provider that takes no more: whether the words went out is said as it was', () => {
  assert.match(describeVoid({ code: 'provider_busy' }), /沒有送出去/);
  assert.match(describeVoid({ code: 'provider_busy', details: { unfinished: true } }), /^現在人多，這句沒有寫完，請再送一次。$/);
  assert.match(describeVoid({ code: 'provider_busy', details: { unfinished: 'x' } }), /沒有送出去/);
  assert.equal(describeVoid({ code: 'cancelled', details: { unfinished: true } }), t('void.cancelled'));
});

test('the turn before is still ending: that is said where the server says it, else only that it is busy', () => {
  const [status, code, { message, details }] = LAST_TURN;
  assert.equal(describeError({ status, code, message, details, retryAfter: 5 }), t('error.last_turn'));
  assert.equal(describeError({ status, code, message, retryAfter: 5 }), t('error.server_busy.retry', { seconds: 5 }));
  assert.equal(describeError({ status, code, message: '伺服器忙碌中，請稍後再送。', retryAfter: 5 }), t('error.server_busy.retry', { seconds: 5 }));
  assert.equal(describeProgress({ phase: 'submitting', attempt: 3, retryCode: 'last_turn' }), t('turn.retrying.last_turn'));
  for (const retryCode of ['server_busy', 'zone_busy', 'network', null]) assert.equal(describeProgress({ phase: 'submitting', attempt: 3, retryCode }), t('turn.retrying'));
  assert.equal(describeVoid({ code: 'cancelled' }, { began: true }), t('void.cancelled'));
  assert.equal(describeVoid({ code: 'cancelled' }), t('void.cancelled'));
  assert.equal(describeVoid({ code: 'rule_violation' }, { began: true }), t('void.rule_violation'));
});
