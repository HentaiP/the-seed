// What the models used and what that comes to by OpenRouter's list prices. The server records tokens alone; the console
// works the costs out, each turn at the price of the hour it began.

import { get } from './api.js';
import { bars } from './chart.js';
import { bdi, h, show } from './dom.js';
import { clock, counted, estimate, hasScenarios, kinds, money, percent, spent, tokens } from './format.js';
import { STATE, WHEN, usageName } from './strings.js';

const card = (title, ...body) => h('section', { class: 'card' }, title && h('h2', {}, title), ...body);
const hint = (...text) => h('p', { class: 'hint' }, ...text);
const alert = (tone, ...text) => h('p', { class: `alert ${tone}` }, ...text);
const facts = (rows) => h('dl', { class: 'facts' }, rows.filter(Boolean)
  .map(([name, value, tone]) => h('div', {}, h('dt', {}, name), h('dd', { class: tone || null }, value))));
const BASIS = '費用依 OpenRouter 牌價換算。標「至少」的只含已知的部分，「—」是不知道，都不是 $0。';
const LENGTH = '到長度上限';

/** Of the calls that write text: one that does not is never cut, and would make it look rarer than it is. */
const lengthNote = (t) => (t.length > 0 ? `${counted(t.length, t.lost)} 次（寫文字的呼叫的 ${percent(t.length_share)}）` : `${counted(0, t.lost)} 次`);
const wholeNote = (left) => left > 0 && `另有 ${left} 個回合沒有完整的價格或用量，未列入。`;
const cutNote = (t) => t.cut < t.length && `「${LENGTH}」有 ${t.length - t.cut} 次是舊版伺服器記的決策，它沒有記哪些決策是文字模型寫的，所以不算進比例。`;
const NO_DAY = { missing: '沒有紀錄', unreadable: '讀不到', unsure: '不確定' };
const NOT_SURE = '不知道伺服器的時區（server.config 沒有設定、讀不懂，或這台主機不認得那個時區），所以不知道哪一天是它的「今天」，也算不出近 30 天，兩者與試算都不顯示。每日費用照伺服器用量檔自己的日期列出。';

/** What the sums leave out, said wherever a sum is. */
function gaps(t, unread) {
  return [
    t.unpriced.length > 0 && alert('warn', '沒有價格的模型只計 token，費用不含它們：', t.unpriced.map((m) => `${m.model}（${tokens(m.tokens)}）`).join('、')),
    t.unknown > 0 && hint(`有 ${t.unknown} 次呼叫沒有回報用量（多半是失敗的呼叫，可能照樣要付錢），不在 token 與費用裡。`),
    t.unfinished > 0 && hint(`有 ${t.unfinished} 次呼叫在伺服器停機時還沒回來，可能照樣要付錢，費用未計。`),
    t.no_cached > 0 && hint(`有 ${t.no_cached} 次呼叫沒有說多少輸入是快取，那些輸入以快取的價格計，是最低的可能。`),
    t.rough && hint('有價格在一小時的中間變動，而紀錄只到小時，所以費用是「約」數。'),
    (unread > 0 || t.bad > 0) && alert('bad', [unread > 0 && `有 ${unread} 天的用量檔讀不到。`, t.bad > 0 && `有 ${t.bad} 行讀不懂。`].filter(Boolean).join('')),
  ];
}

function clockLine(list) {
  return list.map((m) => h('p', { class: `alert ${m.when === 'peak' ? 'warn' : 'ok'}` }, bdi(m.model),
    `：現在是${WHEN[m.when]}`, m.until !== null && `，${clock(m.until)} 換成${WHEN[m.when === 'peak' ? 'off' : 'peak']}`));
}

const noPrices = (state) => state !== 'ok' && alert('warn', state === 'off' ? '沒有設定價目表，只顯示 token。' : `價目表${STATE[state]}，只顯示 token。`);

/** The overview's card. */
export function usageCard(u) {
  if (u.state !== 'ok') return card('模型用量與費用', hint(u.state === 'missing' ? '沒有紀錄。' : `用量檔：${STATE[u.state]}。`));
  if (!u.month) return card('模型用量與費用', noPrices(u.prices_state), clockLine(u.clock), hint(NOT_SURE, ' ', h('a', { href: '#/usage' }, '每日費用')));
  const both = (f) => `${u.today ? f(u.today) : NO_DAY[u.today_state]}　／　${f(u.month)}`;
  return card('模型用量與費用', noPrices(u.prices_state), clockLine(u.clock), facts([
    ['', '今日　／　近 30 天'],
    ['費用', both((t) => spent(t.spent.all))],
    ['每回合平均', both((t) => money(t.per_turn))],
    ['作廢的回合花掉', both((t) => spent(t.spent.voided))],
    ['重寫多花', both((t) => spent(t.spent.again))],
    ['快取命中', both((t) => percent(t.cached_share))],
    ['推理占輸出', both((t) => percent(t.reasoning_share))],
    [`${LENGTH}（占寫文字的呼叫）`, both((t) => `${counted(t.length, t.lost)} 次${t.length > 0 ? `・${percent(t.length_share)}` : ''}`), u.today?.length > 0 ? 'bad' : null],
  ]), gaps(u.month, u.unread), cutNote(u.month) && hint(cutNote(u.month)),
  hint(wholeNote(u.month.part_turns) && `每回合平均：${wholeNote(u.month.part_turns)}`, BASIS, ' ', h('a', { href: '#/usage' }, '趨勢、分類與試算')));
}

const daySaid = (d, shown) => (d.state !== 'ok' ? `${d.day}：${NO_DAY[d.state]}`
  : `${d.day}：${spent(d.spent.all)}，${counted(d.turns, d.lost)} 個回合${shown.length > 1 ? `；${shown.map(([name, key]) => `${name} ${spent(d.spent[key])}`).join('、')}` : ''}`);

function trend(days, shown) {
  const items = days.map((d, i) => ({
    key: d.day, said: daySaid(d, shown), none: d.state !== 'ok', mark: (days.length - 1 - i) % 7 === 0 ? d.day.slice(5).replace('-', '/') : null,
    parts: shown.map(([, key, tone]) => [`bar-${tone}`, d.spent?.[key].cost ?? 0]),
  }));
  return bars('days', items, '近 30 天每日費用，數字在下面的每日明細', shown.length > 1 && shown.map(([name, , tone]) => h('span', { class: `key ${tone}` }, name)));
}

function table(heads, rows) {
  return h('div', { class: 'scroll' }, h('table', { class: 'wide' }, h('thead', {}, h('tr', {}, heads.map((x) => h('th', { scope: 'col' }, x)))),
    h('tbody', {}, rows.map((cells) => h('tr', {}, cells.map((c, i) => h('td', { class: i ? 'num' : null, 'data-label': heads[i] }, c)))))));
}

const chosen = { days: 7, people: 20, turns: 30, scenario: 'cost' };

function estimator(u) {
  const out = h('div', { role: 'status', 'aria-live': 'polite' });
  function draw() {
    const timed = hasScenarios(u.days, chosen.days);     // by what those days' prices were, whatever they are now
    when.hidden = !timed;
    const e = estimate(u.days, chosen.days, chosen.people, chosen.turns, timed ? chosen.scenario : 'cost');
    show(out, e === null ? hint('這幾天沒有價格與用量都完整的回合，無法試算。') : [facts([
      ['每回合平均', money(e.each)], ['一天', money(e.day)], ['30 天', h('strong', {}, money(e.month))], ['依據', `${e.whole} 個回合`]]), e.left > 0 && alert('warn', wholeNote(e.left))]);
  }
  const field = (id, label, max) => h('label', { for: `est-${id}` }, label, h('input', { id: `est-${id}`, type: 'number', min: id === 'days' ? '1' : '0', max: String(max), value: String(chosen[id]), inputmode: 'numeric',
    oninput: (e) => { chosen[id] = Math.min(max, Math.max(id === 'days' ? 1 : 0, Math.floor(Number(e.target.value) || 0))); draw(); } }));
  const scenario = h('select', { id: 'est-scenario', onchange: (e) => { chosen.scenario = e.target.value; draw(); } },
    [['cost', '照這幾天的實際分布'], ['low', '全在離峰'], ['high', '全在尖峰']].map(([id, name]) => h('option', { value: id, selected: id === chosen.scenario }, name)));
  const when = h('label', { for: 'est-scenario' }, '時段', scenario);
  draw();
  return card('試算', hint('照最近幾天的每回合平均，只算回合，不含客服。'), h('div', { class: 'tools' },
    field('days', '最近幾天', 30), field('people', '幾人', 1000000), field('turns', '每人每天幾回合', 10000),
    when), out);
}

/** A price per token, as one per million. */
const million = (price) => `$${Number((price * 1e6).toPrecision(6))}`;
const rate = (r) => [million(r.input), r.cached === null ? '同輸入' : million(r.cached), million(r.output)];

/** The price list, and what is still looked for: shown whether anything was used or not. */
function pricesCard(u) {
  const fresh = u.awaited.filter((x) => x.using === null).map((x) => x.model);
  const moved = u.awaited.filter((x) => x.using !== null).map((x) => `${x.model}（要改用 ${x.id}，目前仍照 ${x.using}）`);
  return card('價格（美元／每百萬 token）',
    fresh.length > 0 && alert('warn', `還沒有查到價格的模型：${fresh.join('、')}。每天的排程會繼續查。`),
    moved.length > 0 && alert('warn', `新的對應還沒有查到價格，費用暫時照舊的算：${moved.join('、')}。每天的排程會繼續查。`),
    u.prices.length === 0 ? hint('價目表沒有任何價格。') : [table(['模型', '時段', '輸入', '快取輸入', '輸出', '生效', '最後確認'],
      u.prices.flatMap((p) => [[p.retired ? `${p.model}（已停用）` : p.model, p.high ? WHEN.off : '不分', ...rate(p.low), p.since, p.checked ?? '—'], ...(p.high ? [[p.model, WHEN.peak, ...rate(p.high), p.since, p.checked ?? '—']] : [])])),
    u.prices.some((p) => p.unread > 0) && hint('有些價格依提示長度分級，紀錄裡沒有每次的長度，所以沒有套用。'),
    hint('OpenRouter 的牌價。推理 token 已含在輸出裡。過去的用量用當時有效的價格算。')]);
}

function daysCard(u, shown, summary) {
  return card('每日費用', trend(u.days, shown), hint(BASIS, '每個回合用它開始那個小時的價格。'),
    h('details', { open: !summary }, h('summary', {}, '每日明細'), table(['日期', '費用', '回合', ...(shown.length > 1 ? shown.map(([name]) => name) : []), '輸入', '輸出'],
      [...u.days].reverse().map((d) => [d.day.slice(5).replace('-', '/'), d.state === 'ok' ? spent(d.spent.all) : NO_DAY[d.state], counted(d.turns, d.lost),
        ...(shown.length > 1 ? shown.map(([, key]) => spent(d.spent?.[key])) : []), tokens(d.input), tokens(d.output)]))));
}

export async function usage(main, { now }) {
  const u = await get('/api/usage');
  const top = [h('h1', {}, '用量'), noPrices(u.prices_state)];
  if (u.state !== 'ok') {
    show(main, top, card(null, hint(u.state === 'missing' ? '近 30 天沒有紀錄。伺服器更新到會記錄用量的版本之後，才會有資料。' : `用量檔：${STATE[u.state]}。`)), pricesCard(u));
    return;
  }
  const m = u.month;
  const shown = kinds(u.days);
  if (!m) {                                          // which thirty days they are is not known: each day by its own date, and no sum
    show(main, top, alert('warn', NOT_SURE), clockLine(u.clock),
      u.unread > 0 && alert('bad', `有 ${u.unread} 天的用量檔讀不到。`), daysCard(u, shown, false), pricesCard(u));
    now(u);
    return;
  }
  const share = (x) => `${spent(x)}${m.cost > 0 && x.cost > 0 ? `（${percent(x.cost / m.cost)}）` : ''}`;
  const priced = new Set(u.prices.map((p) => p.model));
  show(main, top, clockLine(u.clock), gaps(m, u.unread),
    h('div', { class: 'grid' },
      card('近 30 天', facts([
        ['費用', spent(m.spent.all)], ['今日', u.today ? spent(u.today.spent.all) : NO_DAY[u.today_state]],
        ['回合', `${counted(m.turns, m.lost)}（作廢 ${counted(m.voided, m.lost)}）`], ['每回合平均', money(m.per_turn)], m.part_turns > 0 && ['未列入平均', `${m.part_turns} 個回合`, 'bad'],
        ...(shown.length > 1 ? [...shown].reverse().map(([name, key]) => [name, share(m.spent[key])]) : []),
        ['作廢的回合花掉', share(m.spent.voided)], ['重寫多花', share(m.spent.again)],
        ['客服', `${share(m.spent.support)}・${counted(m.support, m.lost)} 則`],
        ['輸入／輸出 token', `${tokens(m.input)}　／　${tokens(m.output)}`],
        ['快取命中', percent(m.cached_share)], ['推理占輸出', percent(m.reasoning_share)],
        [LENGTH, lengthNote(m), m.length > 0 ? 'bad' : null], ['失敗或回覆不能用', `${counted(m.error, m.lost)} 次`, m.error > 0 ? 'bad' : null],
      ]), cutNote(m) && hint(cutNote(m)), hint('百分比是占已知費用的比例；快取與推理只算有回報的呼叫。「重寫多花」只算最後有提交的回合；作廢的回合整個算在上一行。', m.length > 0 && `「${LENGTH}」是模型寫到 max_tokens 就停了，推理也算在內；多半要調高 models.json 的 max_tokens。`, m.part_turns > 0 && '「未列入平均」的回合有些呼叫沒有價格或沒有回報用量，算進去會把平均拉低。')),
      h('div', { class: 'stack' }, daysCard(u, shown, true), estimator(u))),
    card('依用途', table(['用途', '費用', '次數', LENGTH, '輸入', '快取', '輸出', '推理'], u.uses.map((x) => [usageName(x), share(x), x.n, !x.written ? (x.length || '—') : x.length > 0 ? `${x.length}（${percent(x.cut / x.written)}）` : 0, tokens(x.input), tokens(x.cached), tokens(x.output), tokens(x.reasoning)]))),
    card('依區域', table(['區域', '費用', '回合', '輸入', '輸出'], u.zones.map((x) => [x.name ?? '—', share(x), x.turns ?? 0, tokens(x.input), tokens(x.output)]))),
    card('依模型', table(['模型', '費用', '次數', LENGTH, '失敗', '輸入', '輸出'], u.models.map((x) => [x.id || '（沒有名稱）', x.cost === null && !priced.has(x.id) ? '沒有價格' : share(x), x.n, x.length, x.error, tokens(x.input), tokens(x.output)]))),
    pricesCard(u));
  now(u);
}
