// The text client: one sentence at every moment it waits, and all that can happen then (moments.js).
import { test, afterEach } from 'node:test';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { miniPage } from './mini-dom.js';
import { ORDERS, STORIES, inOrder } from './orders.js';
import { settle } from './play-api.js';
import { EVENTS, MOMENTS, WORDS, makeTime, server, through } from './moments.js';

const HTML = readFileSync(fileURLToPath(new URL('../index.html', import.meta.url)), 'utf8');
const kept = Object.fromEntries(['document', 'window', 'fetch'].map((k) => [k, globalThis[k]]));
let time = null; let n = 0;
afterEach(() => { time?.end(); time = null; Object.assign(globalThis, kept); });

async function open(checking) {
  const api = server(); const p = miniPage(HTML, 'http://test/'); time = makeTime();
  p.window.fetch = async () => new Response('', { status: 404 });
  Object.assign(globalThis, { document: p.document, window: p.window, fetch: api.fetch });
  n += 1; await import(`../src/app.js?moment=${n}`); await settle(80);
  const $ = (id) => p.document.getElementById(id);
  const say = async () => { $('action-input').write(WORDS); $('action-form').dispatchEvent({ type: 'submit', preventDefault() {} }); await settle(40); };
  await say(); api.void('t_1', checking ? 'internal' : 'rule_violation'); api.streams.at(-1).now(); await settle(80);
  $('action-input').value = '';
  return { api, time, action: WORDS, say, look: () => p.looked(),
    async cancel() { if ($('btn-cancel-turn').hidden) throw new Error('no way to cancel'); $('btn-cancel-turn').click(); await settle(40); },
    input: () => $('action-input').value, sending: () => $('btn-send').disabled, text: () => $('turn-status').textContent,
    again: () => $('story-log').querySelectorAll('button').some((b) => b.textContent === '核對紀錄'),
    told: () => $('story-log').textContent, travel: () => $('btn-refresh-status').click() };
}
for (const moment of Object.keys(MOMENTS)) for (const happens of EVENTS) test(`${moment}: ${happens}`, async () => { await through(await open(moment.startsWith('the turn of before') || happens.endsWith('stands after all')), moment, happens); });
for (const story of Object.keys(STORIES)) for (const order of ORDERS) test(`${story}: ${order.name}`, async () => { await inOrder(await open(STORIES[story].stands), story, order); });
