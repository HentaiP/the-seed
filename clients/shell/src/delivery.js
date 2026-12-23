// What became of the player's words, said in one way wherever it is said: in the talk, in the record, at the top, and when
// a sign-in ended meanwhile. Words that may have arrived (`uncertain`) are never said not to have been sent.

import { CORRECTABLE_VOID } from '../../bridge3d/src/bridge.js';
import { describeError, describeFailed, describeVoid } from '../../bridge3d/src/messages.js';

const SAYS_SO = new Set(['zone_changed', 'view_changed', 'not_ready']);         // its own words say that nothing was sent

/**
 * `what`: 'failed' ({ error, uncertain }), 'void' ({ error, began }), 'known' (it had arrived before), 'lost' (taken, and there is
 * no result), 'corrected' (said not to count, and it did). `again`: the same words again would be the same submission; only
 * then it is said that nothing is done twice.
 */
export function describeDelivery(what, { error = null, uncertain = false, again = true, began = false } = {}) {
  switch (what) {
    case 'failed':
      if (uncertain || error?.code === 'view_unchecked') return describeFailed({ error, uncertain: true, again });
      return SAYS_SO.has(error?.code) ? describeError(error) : `未送出。${describeError(error)}`;
    case 'void': return CORRECTABLE_VOID.has(error?.code) || error?.code === 'cancelled' ? describeVoid(error, { began }) : `未生效。${describeVoid(error)}`;
    case 'known': return '先前已送達，未重複執行。';
    case 'lost': return '已送達，查不到結果。';
    case 'corrected': return '已確認，先前的行動已生效。';
    default: throw new Error(`delivery: ${what}`);
  }
}

/** The sign-in ended while something was written: it is put away, and not on the page any more. */
export const PUT_AWAY = '登入已失效。用原帳號登入可取回草稿。';

/** The sign-in ended. Where the words are now: in the input again, only in the record (`aside`), nobody knows, or with the server. */
const ENDED = {
  unsent: ['未送出。用原帳號登入可取回草稿。', '未送出。'],
  aside: ['未送出。用原帳號登入後可回看。', '未送出。'],
  unsure: ['不確定是否送達。登入後到文字版查紀錄。', '不確定是否送達。登入後到文字版查紀錄。'],
  taken: ['已送達。用原帳號登入後查看結果。', '已送達。登入後到文字版查看結果。'],
};
/** `kept`: whether this tab can keep anything while the page is left. */
export const describeEnded = (what, kept) => ENDED[what][kept ? 0 : 1];
