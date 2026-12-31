import { test } from 'node:test';
import assert from 'node:assert/strict';
import { settle } from './play-api.js';

const words = '買一支箭';

export function draftCases(open) {
  for (const outcome of ['lost', 'internal', 'server_restarted', 'refused', 'cancelled']) {
    test('R10: only a definite refusal can return to the input: ' + outcome, async () => {
      const { api, send, input, retry, close } = await open();
      try {
        if (outcome === 'lost') {
          api.rule('POST /turns', { after: 'network', times: Infinity });
          api.rule(/^GET \/(turns|me)/, { before: 'network', times: Infinity });
        }
        if (outcome === 'refused') api.rule('POST /turns', { before: [429, 'rate_limited'] });
        await send(words);
        if (!['refused', 'lost'].includes(outcome)) {
          api.void('t_1', outcome);
          api.streams.at(-1).now();
        }
        await settle(200);
        const back = ['refused', 'cancelled'].includes(outcome);
        assert.equal(input(), back ? words : '');
        if (!back) {
          await send(words);
          assert.equal(api.posts().length, 1, 'check only, even on a fresh press');
          assert.equal(retry?.() ?? false, false, 'no resend control');
        }
      } finally { close?.(); }
    });
  }
  for (const previous of [false, true]) {
    test(`R11: fight refusal can be retried unless an earlier turn is unresolved: ${previous}`, async () => {
      const { api, send, input, close } = await open();
      try {
        if (previous) {
          await send(words);
          api.void('t_1', 'internal');
          api.streams.at(-1).now();
          await settle(200);
        } else api.rule('POST /turns', { before: [422, 'fight_move'] });
        await send(words);
        assert.equal(input(), previous ? '' : words);
        await send(words);
        const posts = api.posts();
        assert.deepEqual(posts.map((r) => r.status), previous ? [202] : [422, 202]);
        assert.equal(new Set(posts.map((r) => r.body.client_turn_id)).size, 1);
      } finally { close?.(); }
    });
  }
}
