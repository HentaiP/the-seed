// What something costs, said by the server before it is bought. Only then is there a card for it (talk.js, `deal`); whatever somebody
// says of a price in a story is a story. No server says it yet: without it a talk goes as it always did.

const whole = (n, least) => (Number.isSafeInteger(n) && n >= least ? n : null);
const line = (x, max) => (typeof x === 'string' && x.trim() && x.length <= max && !/[\p{Cc}\p{Zl}\p{Zp}]/u.test(x) ? x.trim() : null);

/**
 * `raw`: `{ id, npc, item, count, price, currency, action }`: `action` is what is sent when it is taken, as if the player had chosen it.
 * Null when anything of it is missing, it is of somebody else, or the bag (the server's too) does not have that much of that money.
 */
export function readQuote(raw, { npc, bag }) {
  if (!raw || typeof raw !== 'object' || !bag) return null;
  const [id, who, item, action] = [line(raw.id, 80), line(raw.npc, 40), line(raw.item, 40), line(raw.action, 200)];
  const [count, price] = [whole(raw.count, 1), whole(raw.price, 1)];
  if (!id || who !== npc || !item || !action || count === null || price === null || !bag.currency || raw.currency !== bag.currency || price > bag.money) return null;
  return { id, npc, item, count, price, currency: bag.currency, action, has: bag.money, left: bag.money - price };
}
