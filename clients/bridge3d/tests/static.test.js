// Rules over the source: no DOM, no rendering library, no world's names, only the player API.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { STRINGS } from '../../web/src/strings.js';
import { describeError, describeProgress, describeVoid } from '../src/messages.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const files = ['src', 'dev', 'tests'].flatMap((d) => readdirSync(join(root, d)).filter((f) => /\.(js|py)$/.test(f)).map((f) => join(d, f)));
const read = (f) => readFileSync(join(root, f), 'utf8');

test('src has no rendering library, no storage, no HTML, no DOM', () => {
  for (const f of files.filter((x) => x.startsWith('src'))) {
    const code = read(f).replace(/^\s*(\/\/|\*|\/\*).*$/gm, '');
    for (const bad of [/\bdocument\b/, /\bwindow\b/, /\bTHREE\b/, /from 'three/, /localStorage|sessionStorage/, /innerHTML/, /https?:\/\//]) {
      assert.ok(!bad.test(code), `${f}: ${bad}`);
    }
  }
});

test('no world, floor or model names, no private hosts or paths', () => {
  const names = ['SA' + 'O', 'Ain' + 'crad', 'floor' + '-0', '/ho' + 'me/', 'clau' + 'de', 'gp' + 't-', 'gem' + 'ini'];
  for (const f of [...files, 'README.md']) {
    for (const n of names) assert.ok(!read(f).toLowerCase().includes(n.toLowerCase()), `${f}: ${n}`);
  }
});

test('codes in words: the web client\'s strings', () => {
  assert.equal(describeError({ code: 'offline' }), STRINGS['error.network']);
  assert.equal(describeError({ code: 'invalid_action', reason: 'too_long' }), STRINGS['action.too_long']);
  assert.match(describeError({ code: 'zone_busy', retryAfter: 7 }), /7/);
  assert.equal(describeVoid({ code: 'turn_timeout' }), STRINGS['void.turn_timeout']);
  assert.equal(describeVoid(null), STRINGS['void.unknown']);
  assert.match(describeProgress({ phase: 'queued', position: 2 }), /2/);
  assert.equal(describeProgress({ phase: 'running' }), STRINGS['turn.running']);
});
