import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readTalkAction, talkAction, turnParts } from '../src/turn-text.js';

const NAMES = ['守門人', 'Mira'];

test('with passages: each as the server says it, a line by its speaker', () => {
  assert.deepEqual(turnParts('（全文）', [{ kind: 'narration', text: '風停了。\n\nMira：「引用的話。」' }, { kind: 'line', name: 'Mira', text: '進來吧。' }]),
    [{ kind: 'narration', text: '風停了。\n\nMira：「引用的話。」' }, { kind: 'line', speaker: 'Mira', text: '進來吧。' }]);
  assert.deepEqual(turnParts('（全文）', []), []);
});

test('without passages: the whole text is one narration, whatever it looks like and however it ends', () => {
  assert.deepEqual(turnParts('風停了。\n\n守門人：「門還開著。」\n\n你可以：這樣想。\n\n雨也停了。\n\n你可以：往前走／回頭', null),
    [{ kind: 'narration', text: '風停了。\n\n守門人：「門還開著。」\n\n你可以：這樣想。\n\n雨也停了。\n\n你可以：往前走／回頭' }]);
  assert.deepEqual(turnParts('', null), []);
  assert.deepEqual(turnParts(null), []);
});

test('talkAction and readTalkAction', () => {
  assert.equal(talkAction('Mira', ' 你說「好」\n嗎 '), '我對Mira說：「你說『好』 嗎」');
  assert.deepEqual(readTalkAction('我對Mira說：「你說『好』 嗎」', NAMES), { npc: 'Mira', words: '你說「好」 嗎' });
  assert.equal(readTalkAction('我對路人說：「好」', NAMES), null);
  assert.equal(readTalkAction('看看四周', NAMES), null);
});
