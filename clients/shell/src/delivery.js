// What became of the player's words, said in one way wherever it is said: in the talk, in the record, at the top, and when
// a sign-in ended meanwhile. Words that may have arrived (`uncertain`) are never said not to have been sent.

import { CORRECTABLE_VOID } from '../../bridge3d/src/bridge.js';
import { describeError, describeFailed, describeVoid } from '../../bridge3d/src/messages.js';

const SAYS_SO = new Set(['zone_changed', 'view_changed', 'not_ready', 'turn_gone']);         // its own words say that nothing was sent, or that it was done
const VOID_SAYS_SO = new Set(['cancelled', 'provider_busy']);                          // or that it came to nothing

/**
 * `what`: 'failed' ({ error, uncertain }), 'void' ({ error }), 'known' (it had arrived before), 'lost' (taken, and there is
 * no result), 'corrected' (said not to count, and it did). `again`: the same words again would be the same submission; only
 * then it is said that nothing is done twice.
 */
export function describeDelivery(what, { error = null, uncertain = false, again = true } = {}) {
  switch (what) {
    case 'failed':
      if (uncertain || error?.code === 'view_unchecked') return describeFailed({ error, uncertain: true, again });
      return SAYS_SO.has(error?.code) ? describeError(error) : `未送出。${describeError(error)}`;
    case 'void': return CORRECTABLE_VOID.has(error?.code) || VOID_SAYS_SO.has(error?.code) ? describeVoid(error) : `未生效。${describeVoid(error)}`;
    case 'known': return uncertain ? '先前已送達。' : '先前已送達，未重複執行。';
    case 'lost': return '已送達，查不到結果。';
    case 'corrected': return '更正：先前有一次行動已生效。';
    default: throw new Error(`delivery: ${what}`);
  }
}

/** The sign-in ended while something was written: it is put away, and not on the page any more. */
export const PUT_AWAY = '登入失效。用原帳號登入取回草稿。';

/** The sign-in ended. Where the words are now: in the input again, only in the record (`aside`), nobody knows, or with the server. */
const ENDED = {
  unsent: ['未送出。用原帳號登入取回草稿。', '未送出。'],
  aside: ['未送出。用原帳號登入後回看。', '未送出。'],
  unsure: ['送達未確認。登入後到文字版查紀錄。', '送達未確認。登入後到文字版查紀錄。'],
  taken: ['已送達。用原帳號登入查結果。', '已送達。登入後到文字版查結果。'],
};
/** `kept`: whether this tab can keep anything while the page is left. */
export const describeEnded = (what, kept) => ENDED[what][kept ? 0 : 1];
