// The pages. Each takes what the console's server gave and returns nodes; none of them keeps anything.

import { get, post } from './api.js';
import { ask, askReason, cancelAction } from './dialogs.js';
import { bars } from './chart.js';
import { bdi, h, show } from './dom.js';
import { ago, bytes, clock, counted, duration, fitsText, hour, orDash } from './format.js';
import { usageCard } from './usage.js';
import { weatherText } from './weather.js';
import { ACTION, CONSENT, HEALTH, RESULT, STATE, TURN, UNCONFINED, errorText, voidReason } from './strings.js';

const card = (title, ...body) => h('section', { class: 'card' }, title && h('h2', {}, title), ...body);
const hint = (...text) => h('p', { class: 'hint' }, ...text);
const alert = (tone, ...text) => h('p', { class: `alert ${tone}` }, ...text);
const facts = (rows) => h('dl', { class: 'facts' }, rows.filter(Boolean)
  .map(([name, value, tone]) => h('div', {}, h('dt', {}, name), h('dd', { class: tone || null }, value))));
/** 「第 N 日 HH:MM（時段）」; a world whose day is no day of 24 hours has its time of day in words alone. */
const worldTime = (c) => (c ? `第 ${c.day} 日${c.time ? ` ${c.time}` : ''}（${c.period}）` : null);
const tag = (text, tone) => h('span', { class: `tag ${tone || ''}` }, text);
const button = (text, onclick, kind = '') => h('button', { type: 'button', class: `btn ${kind}`, onclick }, text);
const cannotRead = (what, state) => alert('bad', `${what}：${STATE[state] || state}。這裡沒有數字，不代表沒有資料。`);

/** The commands the server has not answered, whoever gave them; one it has not taken yet can be taken back. */
function pendingCard(list, reload) {
  if (list.length === 0) return null;
  const said = h('div', { role: 'status', 'aria-live': 'polite' });
  return card('還沒有回覆的指令', said, h('ul', { class: 'log' }, list.map((op) => h('li', {}, h('time', {}, clock(op.at)),
    h('span', {}, h('strong', {}, ACTION[op.action] || op.action), op.target && ['・', h('a', { href: `#/players/${op.target}` }, op.target)],
      h('span', { class: 'hint block' }, op.login, op.stage === 'queued' ? '・排隊中，伺服器還沒取走' : '・伺服器正在處理')),
    op.stage === 'queued' && button('取消指令', async () => {
      try { await cancelAction(op.id); reload(); } catch (failure) { show(said, alert('bad', errorText(failure.code))); }
    }, 'btn-small')))));
}

function playerLink(p) {
  return h('a', { href: `#/players/${p.id}` }, p.name === null ? h('span', { class: 'dim' }, '（沒有角色）') : bdi(p.name));
}

// ------------------------------------------------------------------ the overview

function trend(hours, partial) {
  if (hours === null) return hint('回合紀錄的目錄讀不到，畫不出趨勢。');
  const total = hours.reduce((n, x) => n + x.committed + x.voided, 0);
  const items = hours.map((x, i) => ({
    key: x.at,
    said: `${clock(x.at)} 起一小時${i === hours.length - 1 ? '（還沒過完）' : ''}：已提交 ${counted(x.committed, partial)}、作廢 ${counted(x.voided, partial)}`,
    mark: (hours.length - 1 - i) % 6 === 0 ? `${hour(x.at)} 時` : null,
    parts: [['bar-ok', x.committed], ['bar-bad', x.voided]],
  }));
  return bars('hours', items, `近 24 小時結束的回合，共 ${counted(total, partial)} 個`, h('span', { class: 'key ok' }, '已提交'), h('span', { class: 'key bad' }, '作廢'));
}

const stat = (name, value, note, tone) => h('div', { class: `stat ${tone || ''}` },
  h('span', { class: 'stat-name' }, name), h('strong', {}, value), note && h('span', { class: 'hint' }, note));

export async function overview(main, { now, reload }) {
  const o = await get('/api/overview');
  const t = o.turns;
  const [health, tone] = HEALTH[o.health] || [o.health, 'bad'];
  const reasons = Object.entries(t.reasons).sort((a, b) => b[1] - a[1]);
  const backup = { off: ['沒有設定'], missing: ['找不到備份', 'bad'], unreadable: ['讀不到', 'bad'] }[o.backup.state]
    || [`${clock(o.backup.at)}（${ago(o.backup.at, o.now)}）${o.backup.estimate ? '，以最新備份檔的時間估計' : ''}`, o.backup.late ? 'bad' : 'ok'];
  const low = o.disk && o.disk.free / o.disk.total < 0.1;
  show(main,
    h('h1', {}, '總覽'),
    o.unconfined.length > 0 && alert('bad', '系統管理程序的檔案限制沒有生效：', o.unconfined.map((x) => UNCONFINED[x] || x).join('、'), '。請照後台文件「確認限制有生效」處理。'),
    pendingCard(o.pending, reload),
    o.health === 'slow' && alert('bad', '伺服器還在，但超過 8 秒沒有回答。重置與刪除不收；其他指令照收，可能要等比較久。'),
    o.pack_warnings > 0 && alert('warn', `世界包的檢查有 ${o.pack_warnings} 個警告，伺服器照常提供。內容在`, h('a', { href: '#/world' }, '世界頁'), '。'),
    o.server_config !== 'ok' && alert('warn', { off: '沒有設定 server.json 的位置（server.config）', missing: '找不到伺服器的 server.json' }[o.server_config] || '讀不懂伺服器的 server.json（伺服器更新後，後台也要一起重裝）',
      '，所以不知道它的時區、額度上限與同意版本。「今日」的回合數是照後台的時區算的，可能和伺服器差幾小時；今日費用不顯示。'),
    o.health === 'down' && alert('bad', '連不上伺服器。下面是它最後寫下的資料；現在送出的指令會等它啟動才執行；重置與刪除不收。'),
    t.state !== 'ok' && cannotRead('回合紀錄', t.state),
    t.unread > 0 && alert('bad', `有 ${t.unread} 位玩家的回合紀錄讀不到，下面的回合數不含他們。`),
    o.players_state !== 'ok' && cannotRead('玩家資料', o.players_state),
    o.world_state !== 'ok' && cannotRead('世界存檔', o.world_state),
    h('div', { class: 'stats' },
      stat('伺服器', health, null, tone),
      stat('新回合', o.paused === null ? '讀不到' : o.paused ? '已暫停' : '開放中', null, o.paused === false ? 'ok' : 'bad'),
      stat('近 5 分鐘上線', o.online ? counted(o.online[0], t.partial) : '讀不到', o.online ? `近 15 分鐘：${counted(o.online[1], t.partial)}` : null),
      stat('今日回合', t.state === 'ok' ? counted(t.total, t.unread) : '讀不到', t.state === 'ok' ? `已提交 ${counted(t.committed, t.unread)}・作廢 ${counted(t.voided, t.unread)}` : null),
      stat('進行中', t.state === 'ok' ? counted(t.running, t.unread) : '讀不到', t.state === 'ok' ? `排隊 ${counted(t.queued, t.unread)}（估計）` : null),
      stat('回合耗時中位數', duration(t.median), `近 24 小時，最慢 ${duration(t.slowest)}`)),
    h('div', { class: 'grid' },
      card('近 24 小時', trend(t.hours, t.partial), t.partial && hint('有回合紀錄讀不到，圖上只有讀得到的。'), hint('依回合結束的時間，照時鐘的整點分格。只算現存的回合紀錄；被刪除、重置或超過保存上限的不在內。')),
      card('今日作廢原因', reasons.length === 0 ? hint(t.state !== 'ok' ? '讀不到。' : t.unread > 0 ? '讀得到的紀錄裡，今天沒有作廢的回合；讀不到的不知道。' : '今天沒有作廢的回合。')
        : h('ul', { class: 'counts' }, reasons.map(([code, n]) => h('li', {}, h('span', {}, voidReason(code)), h('strong', {}, n))))),
      card('伺服器與世界', facts([
        ['版本', o.version || '沒有紀錄'],
        ['上次啟動', o.started ? `${clock(o.started)}（${ago(o.started, o.now)}）` : o.log.state === 'ok' ? '日誌的讀取範圍內沒有' : '沒有紀錄'],
        ['世界時間', o.world_state !== 'ok' ? '讀不到' : worldTime(o.world) ?? '沒有世界包，無法換算'],
        ['帳號', orDash(o.players)],
        t.unknown > 0 && ['提交狀態未知', `${t.unknown} 個回合`, 'bad'],
        ['最後備份', ...backup],
        ['磁碟可用', o.disk ? `${bytes(o.disk.free)} / ${bytes(o.disk.total)}` : '讀不到', low ? 'bad' : null],
      ]), hint(`「今日」從${o.server_config === 'ok' ? '伺服器每日額度重置的時間' : '後台時區的午夜'}算起（${o.today}）。進行中與排隊的數字來自回合紀錄檔，是估計。`)),
      usageCard(o.usage),
      card('近期錯誤', o.log.state !== 'ok' ? hint(o.log.state === 'off' ? '沒有設定日誌位置。' : `日誌：${STATE[o.log.state]}。`)
        : [o.log.troubles.length === 0 ? hint('讀取範圍內沒有錯誤。')
          : h('ul', { class: 'log' }, o.log.troubles.map((e) => h('li', {}, h('time', {}, clock(e.at)), h('code', {}, e.text)))),
        hint(`只讀日誌最新的部分：${o.log.since === null ? '起始時間不明' : `從 ${clock(o.log.since)} 起`}，最後更新 ${clock(o.log.newest)}。更早的錯誤不在這裡。`)])));
  now(o);
}

// ------------------------------------------------------------------ the players

const spoiled = (state) => state !== 'ok' && state !== 'missing';
const quotaText = (q, state) => (q ? `${q.turns}${q.turns_limit === null ? '' : ` / ${q.turns_limit}`}` : spoiled(state) ? '讀不到' : '—');
const SORTS = {
  last: ['最後活動', (p) => -(p.last ?? 0)], turns: ['回合數', (p) => -(p.turns ?? -1)], name: ['角色名', (p) => p.name ?? '￿'],
  zone: ['區域', (p) => p.zone_name ?? '￿'], quota: ['今日額度', (p) => -(p.quota?.turns ?? -1)],
};
const chosen = { sort: 'last', search: '' };       // while the page is open: a refresh keeps what was typed

export async function players(main, { now }) {
  const all = await get('/api/players');
  const list = h('div', { class: 'players' });
  const count = h('p', { class: 'hint', role: 'status' });
  function draw() {
    const wanted = chosen.search.trim().toLowerCase();
    const key = SORTS[chosen.sort][1];
    const rows = all.players.filter((p) => !wanted || [p.name, p.zone_name, p.zone, p.id].some((v) => v?.toLowerCase().includes(wanted)))
      .sort((a, b) => { const x = key(a); const y = key(b); return typeof x === 'string' ? x.localeCompare(y, 'zh-Hant') : x - y; });
    count.textContent = rows.length === all.players.length ? `共 ${rows.length} 個帳號` : `${rows.length} / ${all.players.length} 個帳號`;
    show(list, h('table', {}, h('thead', {}, h('tr', {}, ['角色', '區域', '回合', '最後活動', '蒐集資料', '今日額度'].map((x) => h('th', { scope: 'col' }, x)))),
      h('tbody', {}, rows.map((p) => h('tr', {},
        h('td', { 'data-label': '角色' }, playerLink(p), p.online && tag('上線', 'ok'), !p.member && tag('已非成員', 'bad'), p.removing && tag('重置未完成', 'bad')),
        h('td', { 'data-label': '區域' }, p.zone === null ? (p.layer_state === 'missing' ? '—' : STATE[p.layer_state]) : bdi(p.zone_name)),
        h('td', { 'data-label': '回合', class: 'num' }, orDash(p.turns)),
        h('td', { 'data-label': '最後活動' }, ago(p.last, all.now)),
        h('td', { 'data-label': '蒐集資料' }, CONSENT[p.consent] || p.consent),
        h('td', { 'data-label': '今日額度', class: 'num' }, quotaText(p.quota, all.quota_state)))))));
  }
  const search = h('input', { type: 'search', id: 'search', placeholder: '角色名、區域或玩家 id', autocomplete: 'off', value: chosen.search,
    oninput: (e) => { chosen.search = e.target.value; draw(); } });
  const sort = h('select', { id: 'sort', onchange: (e) => { chosen.sort = e.target.value; draw(); } },
    Object.entries(SORTS).map(([id, [name]]) => h('option', { value: id, selected: id === chosen.sort }, name)));
  show(main, h('h1', {}, '玩家'),
    all.state !== 'ok' ? cannotRead('玩家資料', all.state) : [
      all.unread > 0 && alert('bad', `有 ${all.unread} 位玩家的回合紀錄讀不到，他們的最後活動可能不準。`),
      spoiled(all.sessions_state) && alert('bad', `登入紀錄${STATE[all.sessions_state]}，最後活動只看得到送出回合的時間，「上線」可能不準。`),
      spoiled(all.quota_state) && cannotRead('額度紀錄', all.quota_state),
      h('div', { class: 'tools' }, h('label', { for: 'search' }, '搜尋', search), h('label', { for: 'sort' }, '排序', sort)), count, list]);
  if (all.state === 'ok') draw();
  now(all);
}

function contentCard(p) {
  const box = h('div', {});
  return card('回合內容', hint('行動原文與敘事預設不顯示。要看得填理由，每次查看都會記進稽核紀錄。'),
    button('查看內容', () => askReason({
      title: '查看回合內容', button: '記錄並查看',
      note: `會顯示這位玩家最近 ${p.content_turns} 個回合的行動原文與敘事。`,
      send: async (reason, alive) => {
        const got = await post(`/api/players/${p.id}/content`, { reason, character: p.character });
        if (!alive()) return;
        if (got.turns?.length) {
          const current = await get(`/api/players/${p.id}`);
          if (!alive()) return;
          if (current.state !== 'ok' || current.player.character !== p.character) {
            show(box, hint('無法確認是同一個角色，請重新整理玩家頁。'));
            return;
          }
        }
        show(box, got.state !== 'ok' ? cannotRead('回合紀錄', got.state)
          : got.turns.length === 0 ? hint('沒有回合紀錄。')
            : got.turns.map((t) => h('article', { class: 'turn' },
              h('p', { class: 'hint' }, clock(t.created), '・', bdi(t.zone_name), '・', TURN[t.status] || t.status),
              h('h3', {}, '行動'), h('p', { class: 'pre' }, t.action),
              h('h3', {}, '敘事'), t.narration === null ? hint('沒有敘事。') : h('p', { class: 'pre' }, t.narration))),
        button('收起', () => show(box), 'btn-small'));
      },
    })), box);
}

function typedName(p, reasonNote) {
  const wanted = p.name === null ? p.id : p.name;
  const name = h('input', { type: 'text', id: 'confirm', autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false' });
  const reason = h('input', { type: 'text', id: 'reason', autocomplete: 'off' });
  return {
    nodes: [h('label', { for: 'confirm' }, `輸入${p.name === null ? '玩家 id' : '角色名'}「`, bdi(wanted), '」以確認'), name,
      h('label', { for: 'reason' }, reasonNote), reason],
    ready: () => name.value === wanted && fitsText(reason.value, 2, 200),
    fields: () => ({ character: p.character, confirm: name.value, reason: reason.value }),
  };
}

const REASON = '理由（2～200 字，會寫進稽核紀錄；不要寫角色名）';

function dangerCard(p, zones, reload) {
  const base = `/api/players/${p.id}`;
  const after = () => reload();
  const who = p.name === null ? bdi(p.id) : bdi(p.name);
  const records = p.records === null ? '全部' : `${p.records} 筆`;
  const messages = p.messages === null ? '全部' : `${p.messages} 則${p.messages_theirs ? '' : '；檔案沒有寫是誰的，則數不能確認'}`;
  return card('操作',
    h('div', { class: 'actions' },
      button('移區', () => {
        const zone = h('select', { id: 'zone' }, h('option', { value: '' }, '選擇區域'),
          zones.filter((z) => z.id !== p.zone).map((z) => h('option', { value: z.id }, z.name === z.id ? z.id : `${z.name}（${z.id}）`)));
        ask({ title: '移區', path: `${base}/move`, button: '移過去', after, ready: () => zone.value !== '',
          content: [h('p', {}, '把 ', who, ' 移到另一個區域。回合進行中時伺服器會拒絕。'), h('label', { for: 'zone' }, '目的地'), zone],
          fields: () => ({ character: p.character, zone: zone.value }) });
      }),
      button('登出所有裝置', () => ask({ title: '登出所有裝置', path: `${base}/revoke-sessions`, button: '全部登出', after,
        content: [h('p', {}, who, ' 的每個登入都會失效，下次要重新登入。角色與進度不受影響。')] })),
      button('重置角色', () => {
        const typed = typedName(p, REASON);
        ask({ title: '重置角色', path: `${base}/reset`, button: '重置角色', danger: true, after, ready: typed.ready, fields: typed.fields,
          content: [h('p', {}, who, ' 會永久失去：'), h('ul', {}, h('li', {}, '角色（名字與外觀）'), h('li', {}, `回合紀錄（${records}）`),
            h('li', {}, '所在區域、去過的區域、個人旗標與對話歷史')), h('p', {}, '玩家可以重新建立角色。不會刪除：客服對話、NPC 對他的記憶、世界已經發生的事。'),
          alert('warn', '這個動作不能復原。'), ...typed.nodes] });
      }, 'btn-danger-line'),
      button('刪除行動資料', () => {
        const typed = typedName(p, REASON);
        ask({ title: '刪除行動資料', path: `${base}/delete-actions`, button: '刪除資料', danger: true, after, ready: typed.ready, fields: typed.fields,
          content: [h('p', {}, '玩家要求刪除自己的資料時使用。', who, ' 會永久失去：'),
            h('ul', {}, h('li', {}, `回合紀錄（${records}，含行動原文與敘事）`), h('li', {}, `客服對話（${messages}）`),
              h('li', {}, '各區的對話歷史'), h('li', {}, '每位 NPC 對他的記憶')),
            h('p', {}, '會留下：角色（名字與外觀）、旗標、世界已經發生的事、Discord 帳號的對照。'),
            alert('warn', '這個動作不能復原，而且不包含備份：備份裡還有他的資料，要另外處理（見伺服器文件「營運端的資料義務」）。'), ...typed.nodes] });
      }, 'btn-danger-line')));
}

export async function player(main, { now, id, reload }) {
  const got = await get(`/api/players/${id}`);
  const back = h('p', {}, h('a', { href: '#/players' }, '← 所有玩家'));
  if (got.state !== 'ok') { show(main, back, h('h1', {}, '玩家'), cannotRead('玩家資料', got.state)); return; }
  const p = got.player;
  const discord = h('span', {}, '••••••••');
  const reveal = button('顯示', async () => {
    reveal.disabled = true;
    try { show(discord, (await post(`/api/players/${p.id}/discord`, {})).discord_id); reveal.hidden = true; } catch (failure) {
      show(discord, errorText(failure.code)); reveal.disabled = false;
    }
  }, 'btn-small');
  show(main, back,
    h('h1', {}, p.name === null ? '（沒有角色）' : bdi(p.name), p.online && tag('上線', 'ok'), !p.member && tag('已非成員', 'bad')),
    p.removing && alert('bad', '這位玩家的重置沒有做完。請再執行一次「重置角色」。'),
    p.layer_state !== 'ok' && p.layer_state !== 'missing' && cannotRead('這位玩家的世界存檔', p.layer_state),
    p.records === null && cannotRead('這位玩家的回合紀錄', 'unreadable'),
    p.messages === null && cannotRead('這位玩家的客服紀錄', 'unreadable'),
    spoiled(got.quota_state) && cannotRead('額度紀錄', got.quota_state),
    h('div', { class: 'grid' },
      card('狀態', facts([
        ['所在區域', p.zone === null ? '—' : bdi(p.zone_name)],
        ['已提交回合', orDash(p.turns)],
        ['現存回合紀錄', orDash(p.records)],
        ['最後活動', p.last === null ? '沒有紀錄' : `${clock(p.last)}（${ago(p.last, got.now)}）`],
        ['登入中的裝置', orDash(p.sessions)],
        ['蒐集資料', CONSENT[p.consent] || p.consent],
        ['今日回合額度', quotaText(p.quota, got.quota_state)],
        p.quota && ['今日客服額度', `${p.quota.support}${p.quota.support_limit === null ? '' : ` / ${p.quota.support_limit}`}`],
        ['角色建立', clock(p.character_at)],
        p.deleted_at !== null && ['上次刪除資料', clock(p.deleted_at)],
        ['玩家 id', h('code', {}, p.id)],
        ['Discord ID', [discord, ' ', reveal]],
      ])),
      dangerCard(p, got.zones, reload),
      contentCard(p),
      card('最近回合', p.recent.length === 0 ? hint(p.records === null ? '讀不到，不代表沒有。' : '沒有回合紀錄。')
        : h('ul', { class: 'log' }, p.recent.map((t) => h('li', {}, h('time', {}, clock(t.created)),
          h('span', {}, bdi(t.zone_name), '・', TURN[t.status], t.reason && `：${voidReason(t.reason)}`, t.seconds !== null && `・${duration(t.seconds)}`)))))));
  now(got);
}

// ------------------------------------------------------------------ the world

function pauseCard(w, reload) {
  const paused = w.paused;
  const box = h('section', { class: `pause ${paused === null ? 'unknown' : paused ? 'on' : 'off'}`, 'aria-label': '新回合' });
  show(box, h('div', {}, h('strong', {}, paused === null ? '讀不到新回合的狀態' : paused ? '新回合已暫停' : '新回合開放中'),
    h('p', {}, paused === null ? `狀態檔：${STATE[w.paused_state] || w.paused_state}` : paused ? '玩家現在不能送出新回合。進行中的回合會做完。' : '玩家可以送出新回合。')),
  h('div', { class: 'row-end' },
    paused !== true && button('暫停新回合', () => ask({ title: '暫停新回合', path: '/api/world/pause', button: '暫停', danger: true, after: () => reload(),
      content: [h('p', {}, '所有玩家都不能送出新回合、換區或建立角色，直到你按「恢復」。進行中的回合會做完；伺服器重啟後仍然是暫停。')] }), 'btn-danger btn-big'),
    paused !== false && button('恢復新回合', () => ask({ title: '恢復新回合', path: '/api/world/resume', button: '恢復', after: () => reload(),
      content: [h('p', {}, '玩家可以再送出新回合。')] }), 'btn-primary btn-big')));
  return box;
}

/** The event that is on, and the one word that stops it, whatever stage it is at. */
function eventCard(w, reload) {
  if (w.state !== 'ok') return null;
  const e = w.event;
  if (e === null) return card('現在進行中的事', hint('沒有。'));
  const p = e.pack;
  const leads = p === null ? '它會進入收尾階段；沒有收尾階段，或已經在收尾，就當場結束。'
    : p.stops_to === null ? '它會當場結束。' : `它會進入收尾階段「${p.stops_to}」，走完就結束。收尾時再停一次，就當場結束。`;
  return card('現在進行中的事', facts([
    ['事件', p === null ? h('code', {}, e.id) : [bdi(p.title), ' ', h('code', {}, e.id)]],
    ['在哪一區', bdi(e.zone_name)],
    ['階段', [h('code', {}, e.stage), e.stopped && tag('已停止，正在收尾')]],
    p !== null && ['這個階段最多還有', `${p.left} 分鐘（世界時間）`],
    ...(p === null ? [] : p.counts.map((c) => [c.name, `${orDash(c.have)} / ${c.goal}`])),
  ]), p === null && hint('後台沒有世界正在用的那一份世界包（沒有設定、讀取中，或版本不同），所以沒有名稱、期限與計數，也不知道停下來會怎樣。'),
  h('div', { class: 'row-end' }, button(e.stopped ? '立刻結束' : '停止事件', () => ask({ title: '停止事件', path: '/api/world/stop-event', button: '停止', danger: true,
    after: () => reload(), fields: () => ({ event: e.mark }),
    content: [h('p', {}, `${leads}對所有玩家都生效，不能復原：不重複的事件之後不會再來。玩家已經做到的事都留著。`)] }), 'btn-danger')));
}

function noticeDialog(reload) {
  const text = h('textarea', { id: 'notice', rows: '4' });
  ask({ title: '發公告', path: '/api/world/notice', button: '發出', after: () => reload(), ready: () => fitsText(text.value, 1, 1000),
    content: [h('p', {}, '所有玩家都看得到。發出後不能修改或收回。'), h('label', { for: 'notice' }, '內容（單行，1～1000 字）'), text],
    fields: () => { if (/[\r\n]/.test(text.value.trim())) throw new Error('公告只能是一行，請去掉換行。'); return { text: text.value }; } });
}

export async function world(main, { now, reload }) {
  const w = await get('/api/world');
  const crowd = [...w.zones].sort((a, b) => b.players.length - a.players.length || a.id.localeCompare(b.id));
  show(main, h('h1', {}, '世界'), pauseCard(w, reload),
    w.health === 'down' && alert('bad', '連不上伺服器。現在送出的指令會等它啟動才執行；重置與刪除不收。'),
    pendingCard(w.pending, reload),
    w.state !== 'ok' && cannotRead('世界存檔', w.state),
    w.players_state !== 'ok' && cannotRead('玩家資料', w.players_state),
    w.unread > 0 && alert('bad', `有 ${w.unread} 份玩家檔讀不到，「誰在這裡」可能不完整。`),
    eventCard(w, reload),
    w.state === 'ok' && [
      { off: hint('沒有設定世界包，所以沒有區域名稱、時段與天氣。'), loading: hint('世界包讀取中，稍後重新整理。'),
        unreadable: alert('bad', '世界包讀不到，所以沒有區域名稱、時段與天氣。'),
        other: alert('warn', '後台讀到的世界包和存檔用的不同，區域名稱、時段與天氣是估計。') }[w.pack],
      w.pack_warnings.count > 0 && card('世界包的警告', hint('伺服器照常提供這個世界包，只在啟動時的日誌寫一次。「a player would read that name before it holds」是名稱提早說出還不能登場的人，要改世界包裡的名稱或登場條件；部署前的 seed audit --strict 會因為它失敗。'),
        h('ul', { class: 'log' }, w.pack_warnings.shown.map((x) => h('li', {}, h('code', {}, x)))),
        w.pack_warnings.count > w.pack_warnings.shown.length && hint(`另有 ${w.pack_warnings.count - w.pack_warnings.shown.length} 個沒有列出。`)),
      card(worldTime(w.clock) ?? '世界時間：沒有世界包，無法換算', facts([
        ['共用旗標', w.shared_flags.length === 0 ? '還沒有成立的' : h('span', { class: 'flags' }, w.shared_flags.map((f) => h('code', {}, f)))]])),
    ],
    h('div', { class: 'zones' }, crowd.map((z) => h('section', { class: 'card zone' },
      h('h2', {}, bdi(z.name), z.players.some((p) => p.online) && tag(`${z.players.filter((p) => p.online).length} 人上線`, 'ok')),
      hint(z.clock ? `${z.clock.period}・${weatherText(z.clock.weather)}` : z.id),
      z.flags.length > 0 && h('p', { class: 'flags' }, '區域旗標 ', z.flags.map((f) => h('code', {}, f))),
      z.players.length === 0 ? hint(w.players_state !== 'ok' ? '讀不到。' : w.unread > 0 ? '讀得到的玩家檔裡沒有人在這裡。' : '沒有人。') : h('ul', { class: 'people' }, z.players.map((p) => h('li', {}, playerLink(p),
        h('span', { class: p.online ? 'ok' : 'dim' }, p.online ? '上線' : ago(p.last, w.now)))))))),
    card('公告', button('發公告', () => noticeDialog(reload), 'btn-primary'),
      w.announcements_state !== 'ok' && w.announcements_state !== 'missing' ? cannotRead('公告', w.announcements_state)
        : w.announcements.length === 0 ? hint('還沒有公告。')
          : h('ul', { class: 'log' }, w.announcements.map((a) => h('li', {}, h('time', {}, clock(a.at)),
            h('span', {}, a.kind === 'notice' && tag('營運'), a.text)))),
      hint('最近 50 則，含世界事件自動產生的。')));
  now(w);
}

// ------------------------------------------------------------------ the records, and the audit log

function entry(source, e) {
  if (source.format !== 'markdown') return h('li', {}, h('time', {}, clock(e.at)), h('span', { class: 'pre' }, e.text));
  const body = h('div', {});
  const details = h('details', {}, h('summary', {}, bdi(e.title), h('span', { class: 'hint' }, `${clock(e.at)}・${bytes(e.size)}`)), body);
  details.addEventListener('toggle', async () => {
    if (!details.open || body.childNodes.length > 0) return;
    show(body, hint('讀取中……'));
    try {
      const got = await get(`/api/records/${source.id}/${e.id}`);
      show(body, got.state === 'ok' ? h('p', { class: 'pre' }, got.text) : alert('bad', '讀不到，或檔案太大（上限 256 KB）。'));
    } catch (failure) { show(body, alert('bad', errorText(failure.code))); }
  });
  return h('li', { class: 'file' }, details);
}

export async function records(main, { now, title }) {
  const got = await get('/api/records');
  show(main, h('h1', {}, title), hint('唯讀。內容一律當純文字顯示。'),
    got.sources.length === 0 && card(null, hint('部署設定還沒有指定紀錄來源（records）。')),
    got.sources.map((s) => card(s.title,
      s.state !== 'ok' ? alert(s.state === 'missing' ? 'warn' : 'bad', `${STATE[s.state]}。`)
        : s.entries.length === 0 ? hint('目前沒有紀錄。') : h('ul', { class: 'log' }, s.entries.map((e) => entry(s, e))),
      s.left_out > 0 && alert('warn', `另有 ${s.left_out} 個 .md 沒有列出：是連結，或同一個檔案還有別的名字。放複製的檔案就會列出。`),
      s.more && hint('只列最新的 200 筆。'))));
  now(null);
}

export async function audit(main, { now }) {
  const got = await get('/api/audit');
  const line = (e) => (e === null ? h('li', {}, alert('bad', '有一行讀不懂。')) : h('li', {},
    h('time', {}, clock(Date.parse(e.at) / 1000)),
    h('span', {}, h('strong', {}, ACTION[e.action] || e.action), e.event === 'outcome' ? `：${RESULT[e.result] || e.result}${e.code ? `（${e.code}）` : ''}` : e.event === 'request' ? '：送出' : e.event === 'cancel' ? '：要求取消' : '',
      h('span', { class: 'hint block' }, e.login, e.target && ['・', h('a', { href: `#/players/${e.target}` }, e.target)], e.reason && ['・理由：', bdi(e.reason)]))));
  show(main, h('h1', {}, '稽核紀錄'), hint('最新的 200 行。後台只會往後加，不能改也不能刪。'),
    got.state !== 'ok' ? alert('bad', '稽核紀錄讀不到。') : got.entries.length === 0 ? hint('還沒有紀錄。')
      : card(null, h('ul', { class: 'log' }, got.entries.map(line))));
  now(null);
}
