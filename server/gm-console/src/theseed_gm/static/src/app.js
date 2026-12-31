// The shell: which page is shown, the state at the top of every page, and when a page is read again.

import { ApiError, get, session } from './api.js';
import { closeDialog } from './dialogs.js';
import { $, h, show } from './dom.js';
import { fullTime, setServerTime, setZone } from './format.js';
import * as pages from './pages.js';
import { usage } from './usage.js';
import { HEALTH, errorText } from './strings.js';

const REFRESH_MS = 20000;
const main = $('#main');
let titles = { title: '', records_title: '' };
let visit = 0;                                       // a page that was left never draws over the one after it

const ROUTES = [
  [/^#?\/?$/, 'overview', pages.overview, true],
  [/^#\/players$/, 'players', pages.players, false],
  [/^#\/players\/(p_[0-9a-f]{20})$/, 'players', pages.player, false],
  [/^#\/world$/, 'world', pages.world, true],
  [/^#\/usage$/, 'usage', usage, false],
  [/^#\/records$/, 'records', pages.records, false],
  [/^#\/audit$/, 'audit', pages.audit, false],
];

function chips(state) {
  const [text, tone] = HEALTH[state.health] || [state.health, 'bad'];
  show($('#chips'), h('span', { class: `tag ${tone}` }, `伺服器${text}`),
    h('a', { href: '#/world', class: `tag ${state.paused === false ? 'ok' : 'bad'}` },
      state.paused === null ? '新回合：讀不到' : state.paused ? '新回合已暫停' : '新回合開放中'));
}

async function draw({ quiet = false } = {}) {
  const found = ROUTES.map(([re, tab, page, live]) => ({ match: location.hash.match(re) || (location.hash === '' && re.test('') ? [''] : null), tab, page, live }))
    .find((r) => r.match) || { match: [''], tab: 'overview', page: pages.overview, live: true };
  visit += 1;
  const mine = visit;
  for (const a of document.querySelectorAll('[data-tab]')) {
    if (a.dataset.tab === found.tab) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  if (!quiet) show(main, h('p', { class: 'hint' }, '讀取中……'));
  const page = document.createElement('div');        // drawn aside, put in place when it is whole and still wanted
  try {
    const state = get('/api/status');
    await found.page(page, { id: found.match[1], title: titles.records_title, now: () => {}, reload: () => draw({ quiet: true }) });
    const at = await state;
    if (mine !== visit) return;
    const top = window.scrollY;
    main.replaceChildren(page);
    if (quiet) window.scrollTo(0, top); else window.scrollTo(0, 0);
    chips(at);
    setServerTime(at.now);
    $('#stamp').textContent = `更新於 ${fullTime(at.now)}`;
  } catch (failure) {
    if (mine !== visit) return;
    if (!(failure instanceof ApiError)) throw failure;
    const text = failure.status === 404 ? '找不到這位玩家。' : errorText(failure.code);
    if (quiet) {                                     // what is on the page is old now, and says so
      $('#stamp').textContent = `更新失敗：${text}畫面是舊的。`;
      show($('#chips'), h('span', { class: 'tag bad' }, '後台連線中斷'));
      return;
    }
    show(main, h('p', { class: 'alert bad' }, text), h('button', { type: 'button', class: 'btn', onclick: () => draw() }, '再試一次'));
  }
}

$('.skip-link').addEventListener('click', (event) => {
  event.preventDefault();                            // the hash names the page, not the focus target
  main.focus();
});
window.addEventListener('hashchange', () => { closeDialog(); draw(); });
$('#refresh').addEventListener('click', () => draw({ quiet: true }));
setInterval(() => {
  const live = ROUTES.find(([re]) => re.test(location.hash))?.[3];
  if (live && !document.hidden && !$('#dialog').open) draw({ quiet: true });
}, REFRESH_MS);

async function begin() {
  try {
    const me = await session();
    titles = me;
    const local = setZone(me.timezone);
    document.title = me.title;
    $('#title').textContent = me.title;
    $('#records-tab').textContent = me.records_title;
    $('#who').textContent = local ? me.login : `${me.login}（瀏覽器不支援設定的時區，時間以 UTC 顯示）`;
    await draw();
  } catch (failure) {
    if (!(failure instanceof ApiError)) throw failure;
    show(main, h('p', { class: 'alert bad' }, errorText(failure.code)), h('button', { type: 'button', class: 'btn', onclick: begin }, '再試一次'));
  }
}

begin();
