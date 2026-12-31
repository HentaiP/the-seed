// The dialogs. One opening of a dialog is one action: its id is made when it opens and stays the same however often the
// button is pressed or the request is sent again, so the server does it once. What is not known is said to be not known.

import { ApiError, get, post } from './api.js';
import { $, h, show } from './dom.js';
import { controls, fitsText, isOver, mayHaveArrived, newId, nextLook } from './format.js';
import { ACTION, errorText } from './strings.js';

let openId = 0;
let onLeave = null;                                  // what the dialog that is open wants to be told when it is left

function leave() {
  openId += 1;
  const told = onLeave;
  onLeave = null;
  told?.();
}

export function closeDialog() {
  leave();
  const dialog = $('#dialog');
  if (dialog.open) dialog.close();
}

function frame(title, ...body) {
  const dialog = $('#dialog');
  leave();
  const mine = openId;
  show(dialog, h('h2', { id: 'dialog-title' }, title), ...body);
  dialog.oncancel = leave;                           // (the Escape key: it closes by itself)
  if (!dialog.open) dialog.showModal();
  return () => mine === openId;
}

const closeButton = (text = '取消') => h('button', { type: 'button', class: 'btn', onclick: closeDialog }, text);

const notes = new Map();                             // an action whose dialog was left -> its note above the page

/** What becomes of an action whose dialog was closed is said above the page, whichever is open. */
function note(op, tone, lines) {
  const box = notes.get(op) || h('div', {});
  const gone = () => { notes.delete(op); box.remove(); };
  show(box, h('div', { class: `alert ${tone} note` }, h('div', {}, lines.map((l) => h('p', {}, l))), h('button', { type: 'button', class: 'btn btn-small', onclick: gone }, '知道了')));
  if (!notes.has(op)) { notes.set(op, box); $('#notes').append(box); }
}

/** What became of an action, in words a tired person cannot misread. */
export function outcome(op) {
  const name = ACTION[op.action] || op.action;
  const lines = [];
  let tone = 'warn';
  if (op.state === 'cancelled') {
    tone = 'ok';
    lines.push(`${name}：已取消，確定沒有執行。`);
  } else if (op.state === 'done') {
    tone = op.code ? 'warn' : 'ok';
    lines.push(`${name}：伺服器回覆已完成。${op.code ? errorText(op.code) : ''}`);
  } else if (op.state === 'refused' || op.state === 'not_sent') {
    tone = 'bad';
    lines.push(op.state === 'refused' ? `${name}：沒有執行。${errorText(op.code)}`
      : `${name}：指令寫不進伺服器的指令目錄，沒有送出。`);
  } else if (op.state === 'incomplete') {
    tone = 'bad';
    lines.push(`${name}：${errorText(op.code)}`);
  } else if (op.state === 'waiting') {
    lines.push(`${name}：已交給伺服器，還沒有回覆……`);
  } else {
    lines.push(`${name}：結果未知。${op.code ? errorText(op.code) : ''}`);
  }
  if (op.state === 'waiting' || op.state === 'unknown') {
    if (op.stage === 'queued' && op.until) lines.push('伺服器還沒有取走這個指令。它只給現在這個伺服器：1 分鐘內沒有開始就作廢，不會留到下次啟動。不想執行就按「取消指令」。');
    else if (op.stage === 'queued') lines.push('伺服器還沒有取走這個指令。伺服器沒在跑的話，它會在下次啟動時執行；不想執行就按「取消指令」。');
    else if (op.stage === 'taken') lines.push('伺服器已經取走指令，正在處理（刪除與重置可能會先等玩家進行中的回合結束）。');
    else if (op.state === 'unknown') lines.push('請先到玩家頁或世界頁確認現在的狀態，再決定要不要重做。');
  }
  if (op.state !== 'done' && op.health === 'down') lines.push('現在連不上伺服器。');
  if (!op.recorded) lines.push('注意：這個結果沒有寫進稽核紀錄，請檢查後台目錄的磁碟空間與權限。');
  return { tone, lines };
}

export const cancelAction = (id) => post(`/api/actions/${id}/cancel`, {});

/**
 * Ask for one action. `fields()` gives the body beside the id, or throws an Error whose message is shown.
 * `ready()` says whether the button may be pressed (typing the name). Closing the dialog never takes back what was sent:
 * it goes on being followed, and what became of it is said above the page.
 */
export function ask({ title, path, button, danger = false, content = [], fields = () => ({}), ready = () => true, after }) {
  const op = newId();
  let sent = null;                                   // (as `controls` takes it)
  let finished = false;
  let body = null;                                   // what was sent, whatever the fields say later
  const result = h('div', { class: 'result', role: 'status', 'aria-live': 'polite' });
  const inputs = h('fieldset', { class: 'bare' }, ...content);
  const go = h('button', { type: 'submit', class: danger ? 'btn btn-danger' : 'btn btn-primary' }, button);
  const close = closeButton();
  const withdraw = h('button', { type: 'button', class: 'btn', onclick: async () => {
    withdraw.disabled = true;
    try {
      const cancelled = await cancelAction(op);
      if (!finished) await follow(cancelled);
    } catch (failure) {
      if (finished) return;
      if (!(failure instanceof ApiError)) throw failure;
      say('warn', [errorText(failure.code)]);        // (the state itself is asked for again in a moment)
    }
    withdraw.disabled = false;
  } }, '取消指令');
  const form = h('form', { method: 'dialog', novalidate: true }, inputs, result, h('div', { class: 'row-end' }, withdraw, close, go));
  const alive = frame(title, form);
  const name = `「${title}」`;
  const lost = `${name}的結果未知：後台可能已經收到。請看總覽的「還沒有回覆的指令」與稽核紀錄。`;

  function say(tone, lines) {
    if (alive()) show(result, h('div', { class: `alert ${tone}` }, lines.map((l) => h('p', {}, l))));
    else note(op, tone, lines);
  }
  function set(state) {
    sent = state;
    const can = controls(sent);
    inputs.disabled = can.locked;
    close.textContent = can.close;
    withdraw.hidden = !can.withdraw;
    go.hidden = typeof sent === 'object' && sent !== null;
    go.disabled = !can.go || (sent === null && !ready());
  }
  set(null);
  form.addEventListener('input', () => set(sent));
  onLeave = () => {
    if (sent === null || (typeof sent === 'object' && isOver(sent))) return;
    note(op, 'warn', [sent === 'unsure' ? lost : `${name}已經送出，關閉視窗沒有取消它。結果會寫在這裡。`]);
  };

  /** Until it is over, whether the dialog is open or not: what is said above the page is what became of it. */
  async function follow(first) {
    let state = first;
    let told = null;
    let looks = 0;
    for (;;) {
      set(state);
      const { tone, lines } = outcome(state);
      const now = lines.join('\n');
      if (alive()) say(tone, lines);
      else if (now !== told) {
        say(tone, [...lines, state.stage === 'queued' && !isOver(state) && '關掉對話框之後，要到總覽或世界頁的「還沒有回覆的指令」取消它。',
          state.target && `玩家 id：${state.target}`].filter(Boolean));
      }
      told = alive() ? null : now;
      if (isOver(state)) { finished = true; after?.(state); return; }
      for (let next = null, failures = 0; next === null;) {
        const wait = nextLook(alive(), state.state, looks, failures);
        if (wait === null) {                         // nobody follows it now: pressed again, the same is asked for, and followed
          set('unsure');
          say('warn', alive() ? [`${name}：一直問不到結果，已經停止追蹤。`, '再按一次會用同一個編號重新查詢，不會做兩次；也可以看總覽的「還沒有回覆的指令」與稽核紀錄。'] : [lost]);
          return;
        }
        await new Promise((resolve) => { setTimeout(resolve, wait); });
        if (finished) return;
        looks += alive() ? 0 : 1;
        try { next = await get(`/api/actions/${op}`); } catch (failure) {
          if (!(failure instanceof ApiError)) throw failure;
          if (finished) return;
          failures += 1;
          say('warn', [`${name}的結果未知：${errorText(failure.code)}正在重試。`]);
          told = null;
        }
        if (finished) return;
        state = next ?? state;
      }
    }
  }

  /** What the console knows of the action; null when it does not (yet: a request may be on its way still). */
  async function known() {
    try { return await get(`/api/actions/${op}`); } catch (failure) {
      if (!(failure instanceof ApiError)) throw failure;
      return null;
    }
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (go.disabled) return;
    const again = sent === 'unsure';
    if (!again) { try { body = fields(); } catch (failure) { say('bad', [failure.message]); return; } }
    set('sending');
    say('warn', ['送出中……']);
    try {
      await follow(await post(path, { op, ...body }));
    } catch (failure) {
      if (!(failure instanceof ApiError)) throw failure;
      if (typeof sent === 'object' && sent !== null) throw failure;      // (it was taken: what failed came later)
      const why = errorText(failure.code);
      if (!again && !mayHaveArrived(failure.code)) {         // nothing was asked: the fields are the person's again
        set(null);
        say('bad', [alive() ? why : `${name}沒有送出。${why}`]);
        return;
      }
      // One that was sent may have arrived, whatever is said of a later one. The same id is asked about; pressing again
      // sends the same, which is done once.
      const there = await known();
      if (there) { await follow(there); return; }
      set('unsure');
      say('warn', alive() ? [`結果未知：${why}後台可能已經收到先前送出的指令。`, '再按一次會用同一個編號與同樣的內容，不會做兩次。']
        : [lost]);
    }
  });
  (form.querySelector('input, textarea, select') || close).focus();
}

/** A question that needs a reason and shows what it was asked for. Nothing here changes the world. */
export function askReason({ title, note: about, button, send }) {
  const input = h('input', { type: 'text', autocomplete: 'off', id: 'reason', required: true });
  const result = h('div', { role: 'status', 'aria-live': 'polite' });
  const go = h('button', { type: 'submit', class: 'btn btn-primary' }, button);
  const close = closeButton();
  const form = h('form', { method: 'dialog', novalidate: true }, h('p', {}, about),
    h('label', { for: 'reason' }, '理由（2～200 字，會寫進稽核紀錄；不要寫角色名）'), input, result, h('div', { class: 'row-end' }, close, go));
  const alive = frame(title, form);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (go.disabled) return;
    if (!fitsText(input.value, 2, 200)) {
      show(result, h('p', { class: 'alert bad' }, errorText('reason_needed')));
      return;
    }
    go.disabled = true;
    input.disabled = true;
    close.textContent = '關閉';                      // (it is recorded by now, whether the answer is looked at or not)
    try {
      const value = await send(input.value, alive);
      if (alive()) { closeDialog(); return value; }
    } catch (failure) {
      if (!alive()) return null;
      if (!(failure instanceof ApiError)) throw failure;
      show(result, h('p', { class: 'alert bad' }, errorText(failure.code)));
    }
    go.disabled = false;
    input.disabled = false;
    close.textContent = '取消';
    return null;
  });
  input.focus();
}
