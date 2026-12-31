// The shell: one sentence at every moment it waits, and all that can happen then (../../web/tests/moments.js).
import { test, afterEach } from 'node:test';
import { settle } from '../../web/tests/play-api.js';
import { EVENTS, MOMENTS, WORDS, makeTime, server, through } from '../../web/tests/moments.js';
import { ORDERS, STORIES, inOrder } from '../../web/tests/orders.js';
import { input, open, pass } from './page.js';

let time = null;
afterEach(() => { time?.end(); time = null; });

async function begin(checking) {
  time = makeTime();
  const p = await open({ api: server(), real: true });
  await time.pass(3000); await p.door(); await time.pass(6000);
  p.link.near('guard'); await pass(); p.link.meet('guard'); await pass(); await time.pass(600);
  const box = () => input(p);
  const say = async () => { box().write(WORDS); box().key('Enter'); await pass(40); };
  await say(); p.api.void('t_1', checking ? 'internal' : 'rule_violation'); p.api.streams.at(-1).now(); await pass(120); await time.pass(600);
  box().write('');
  return { api: p.api, time, action: p.api.turnsOf('p_a')[0].action, say, look: () => p.looked(),
    blocked: () => p.shell.bridge.state.turnActive,
    async cancel() { await p.press('foot', '取消'); }, input: () => box()?.value ?? '', sending: () => p.shell.talk.phase === 'wait', text: () => p.$('foot').textContent, again: () => p.shell.book.lines('守門人').some((x) => x.note?.uncertain), settle,
    told: () => p.shell.book.lines('守門人').map((x) => x.text ?? '').join('\n'), travel() {} };
}
for (const moment of Object.keys(MOMENTS)) for (const happens of EVENTS) test(`${moment}: ${happens}`, async () => { await through(await begin(moment.startsWith('the turn of before') || happens.endsWith('stands after all')), moment, happens); });
for (const story of Object.keys(STORIES)) for (const order of ORDERS) test(`${story}: ${order.name}`, async () => { await inOrder(await begin(STORIES[story].stands), story, order); });
