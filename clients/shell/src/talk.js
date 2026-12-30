// A talk with one character, over the lower part of the picture: their name, what is said, and below it what the player can
// say. One thing at a time (`phase`):
//
//   compose  the input, with what the server suggests above it
//   who      the words are written, and nobody is signed in: that first; they stay
//   wait     sent: what they do meanwhile, until the answer is there
//   read     the answer, page by page; behind the last page the input comes back
//
// The player can always leave. A question that was sent goes on, and its answer waits for them (`owed`). Whatever comes
// belongs to the submission it was sent with (conversations.js), never to whoever is being talked to by then.
//
// What the server or the player wrote goes in as text nodes, never as HTML.
//
// A talk is of one person at the page (shell.js, `begin`): is that another, this one ends with all it knows and the elements
// it wrote into, and a new one is made. Whatever still comes back to the old one finds its `signal` over.

import { GENERAL } from '../../bridge3d/src/conversations.js';
import { describeError, describeProgress } from '../../bridge3d/src/messages.js';
import { LINE, oneLine, talkAction } from '../../bridge3d/src/turn-text.js';
import { t } from '../../web/src/strings.js';
import { ACTION_MAX } from '../../web/src/validate.js';
import { PUT_AWAY, describeDelivery } from './delivery.js';
import { drawPart, paginate, typeOut } from './pages.js';
import { button, calm, el, p } from './view.js';

export const ACT_MS = 5500;                           // one of the things they do while they think
const HOLD_MS = 1500;                                 // a talk key that is never heard to come up
const FONT_MS = 1500;                                 // how long the letters are waited for before the pages are made
const SLIDE_MS = 320;
const IDEAS = 3;
const AFTER_MS = 60000;                               // so long after a cancellation the next words may still have to wait for its end
const SWIPE = 46;                                     // px

/**
 * `player`: player.js. `cast`: name → { role, waits: [{ act, text }] }. Of the page: `think(name, act | null)`,
 * `say(name, text)` and `hush()` (the voice), `toast(text, kind)`, `signIn()` (called in the click),
 * `steps()` (something else is missing), `openLog()`, `changed()` (phase or name are others), `left(name)` (the talk was
 * closed), `fingers()` (there are no keys). `fits(element, pages)`: for tests, whether so much fits.
 */
export function createTalk({ $, player, cast, think, say, hush, toast, signIn, steps, openLog, changed, left = () => {}, fingers = () => false,
  freshMs = 500, letterMs = 34, fits = null, now = () => performance.now(), signal }) {
  const { bridge, book } = player;
  const [root, line, foot, reply, live] = ['talk', 'line', 'foot', 'reply', 'live'].map($);
  let name = null;                                            // whom the player talks to
  let phase = null;
  let fresh = 0;
  let trouble = '';                                           // why the last words were not said: above the input
  let undone = null;                                          // { name, mode, text, by }: what the suggestion `by` took the place of
  /** As long as the suggestion is what is written there. */
  const undoable = () => undone !== null && book.draft(undone.name).text === undone.by;
  let mineOut = null;                                         // the words that were just sent, until it is known what became of the sending
  let shown = null;                                           // the page that stays above the input
  let parts = null;                                           // of the answer that is read
  let reader = null;
  let held = false;                                           // the talk key is still down: what it writes is not for the input
  let heldT = null;
  let thinker = null;                                         // { name, id, acts, i, timer }: who thinks, whether they are looked at or not
  let queue = 0;                                              // how many are before the player
  let turns = 0;
  let heardFrom = null;                                       // whom the newest answer was from: what it suggests is about them
  const owed = new Map();                                     // name → parts nobody has read
  const cutOff = new Map();                                   // name → { why, at }: what is still to be said of a turn that was cancelled while nobody looked
  const input = el('input', { type: 'text', class: 'say-input', maxLength: ACTION_MAX, autocomplete: 'off', enterKeyHint: 'send' });
  const kind = button('', () => { book.write(name, { mode: book.draft(name).mode === 'talk' ? 'act' : 'talk' }); drawInput(); write(); }, 'kind');
  const send = button('送出', () => submit(), 'send');
  const ideas = el('div', { class: 'ideas' });

  let lost = null;                                            // { phase, wrote }: what was open here when the sign-in of the one before ended

  const settled = () => now() >= fresh;
  /** What is pressed right after something else is there was meant for what was there before (`asked`: by that very press). */
  function go(next, asked = false) {
    phase = next;
    root.dataset.phase = next ?? '';
    if (!asked) fresh = now() + freshMs;
    if (next !== 'read') { reader?.type?.stop(); reader = null; }
    changed();
  }

  // ───────────────────────────────── saying something

  const waitedFor = () => book.waiting?.name ?? null;
  /** Why nothing can be sent now, or ''. What is only missing (`steps`) is no reason: that is asked when it is sent. */
  function refused() {
    if (player.need === 'offline') return '重新連線中，暫時無法送出。';
    if (player.need === 'connecting') return '連線中……';
    if (bridge.state.turnActive) return waitedFor() && waitedFor() !== GENERAL && waitedFor() !== name ? `正在等${waitedFor()}回答。` : '上一個行動尚未結束。';
    return '';
  }
  function drawInput() {
    if (phase !== 'compose') return;
    const { mode, text } = book.draft(name);
    if (input.value !== text) input.value = text;
    const talk = mode === 'talk';
    kind.textContent = talk ? '說話' : '行動';
    kind.title = talk ? '說話模式，切換為行動' : '行動模式，切換為說話';
    kind.setAttribute('aria-label', kind.title);
    input.maxLength = talk ? ACTION_MAX - [...talkAction(name, '')].length : ACTION_MAX;        // (with a few words of ours around it)
    input.placeholder = talk ? `對${name}說……` : '要做什麼？';
    input.setAttribute('aria-label', input.placeholder);
    const why = refused();
    send.disabled = !text.trim() || why !== '';
    const said = why || trouble;
    if (!undoable()) undone = null;
    const undo = undone?.name === name && !said;
    if (foot.dataset.said !== `${said}|${undo}`) {
      foot.dataset.said = `${said}|${undo}`;
      foot.replaceChildren(...(said ? [el('span', why ? { role: 'status', textContent: said } : { class: 'err', role: 'alert', textContent: said })]
        : undo ? [button('還原', () => { const { mode, text } = undone; undone = null; book.write(name, { mode, text }); drawInput(); if (!fingers()) write(); }, 'quiet')] : []));
    }
    const list = player.need === null && [null, GENERAL, name].includes(heardFrom) ? bridge.state.suggestions.slice(0, IDEAS) : [];
    if ([...ideas.children].map((b) => b.textContent).join('\n') !== list.join('\n')) {
      ideas.replaceChildren(...list.map((idea) => button(idea, () => {               // fills in, never sends
        if (!settled()) return;
        const was = book.draft(name);
        if (undoable() && undone.name === name) undone.by = idea; else if (was.text.trim() && was.text !== idea) undone = { name, mode: was.mode, text: was.text, by: idea };
        book.write(name, { mode: 'act', text: idea });
        trouble = '';
        drawInput();
        if (!fingers()) write();
      }, 'idea', { data: { mode: 'act' }, 'aria-label': `行動：${idea}` })));
    }
    ideas.hidden = list.length === 0;
  }
  function compose({ asked = false, why = '' } = {}) {
    const said = cutOff.get(name);
    cutOff.delete(name);
    trouble = why ||= said && now() - said.at < AFTER_MS ? said.why : '';
    if (why) shown = null;                                    // (the answer before the last one is not what was refused)
    go('compose', asked);
    line.replaceChildren(...(shown ?? []));
    foot.dataset.said = '-';
    reply.replaceChildren(ideas, el('div', { class: 'say' }, kind, input, send));
    drawInput();
    line.scrollTop = line.scrollHeight;                       // (where there is little room: the end of what was said)
    if (!fingers()) write(); else root.focus({ preventScroll: true });       // (no keyboard of a phone comes up by itself)
  }
  /** The cursor goes in once the talk key is up, so that holding it down does not write. */
  function write() {
    if (phase !== 'compose' || held) { root.focus({ preventScroll: true }); return; }
    input.focus({ preventScroll: true });
  }
  function hold(on) {
    clearTimeout(heldT);
    held = on;
    if (on) heldT = setTimeout(() => hold(false), HOLD_MS); else if (phase === 'compose' && !fingers()) write();
  }
  input.addEventListener('input', () => { trouble = ''; undone = null; player.writes(); book.write(name, { text: input.value }); drawInput(); });

  /** Nothing is sent before everything is there that the server asks for. The words stay in the draft meanwhile. */
  function submit() {
    if (phase !== 'compose' || !settled() || !book.draft(name).text.trim()) return;
    if (refused()) { drawInput(); return; }
    if (player.need !== null) { askWho(); return; }
    exchange();
  }
  async function exchange() {
    const mine = mineOut = book.take(name);
    trouble = '';
    cutOff.delete(mine.name);                                 // (what is sent now is told what it waits for as it waits)
    undone = null;
    try {
      await player.sending(mine, () => { waiting(mine); return mine.mode === 'talk' ? bridge.talk(mine.name, mine.text) : bridge.act(mine.text, { near: mine.name }); });
    } catch (err) {
      const back = book.giveBack(mine);                        // (also when it is another person's page by now: it goes to whose it is)
      if (signal.aborted) return;
      if (back) problem(mine.name, describeDelivery('failed', { error: err }));               // refused before it was sent (else: turn-failed)
    } finally { if (mineOut === mine) { mineOut = null; if (!signal.aborted) onward(); } }
  }

  // ───────────────────────────────── nobody is signed in

  let asked = null;                                           // what was missing when that was drawn
  function askWho(why = '') {
    asked = player.need;
    const { mode, text } = book.draft(name);
    go('who');
    line.replaceChildren(...(text.trim() ? [p(mode === 'talk' ? `「${text.trim()}」` : text.trim(), 'you')] : []));
    foot.replaceChildren(...(why ? [el('span', { class: 'err', role: 'alert', textContent: why })] : []));
    if (player.need !== 'login') { reply.replaceChildren(); steps(); return; }
    const login = button('Discord 登入', () => { if (settled()) signIn(); }, 'btn main');
    reply.replaceChildren(el('div', { class: 'gate' }, why ? null : p(text.trim() ? '尚未送出。請先登入。' : t('error.unauthenticated')), login, button('離開', close)));     // (`why` says more exactly what became of them)
    login.focus({ preventScroll: true });
  }

  // ───────────────────────────────── the answer is awaited

  /** They do one thing after another, each time beginning with another one; the text is only there while they are looked at. */
  function thinks(who, id) {
    thought();
    const all = cast.get(who)?.waits ?? [];
    if (!all.length) return;
    const from = turns % all.length;
    turns += 1;
    const me = thinker = { name: who, id, acts: all.map((_, i) => all[(from + i) % all.length]), i: -1, timer: null };
    const next = () => {
      if (signal.aborted || thinker !== me) return;
      me.timer = setTimeout(next, ACT_MS);
      me.i += 1;
      think(who, me.acts[me.i % me.acts.length].act);
      drawBeat();
    };
    next();
  }
  function thought() {
    if (!thinker) return;
    clearTimeout(thinker.timer);
    think(thinker.name, null);
    thinker = null;
    queue = 0;
  }
  function drawBeat() {
    if (phase !== 'wait') return;
    // One thing at a time: what is wrong (`note`), then how many are before them, then what they do, once each. Then the
    // line below goes on alone; the room stays, so that nothing jumps
    const text = note?.textContent ? '　' : queue > 0 ? t('turn.queued', { position: queue })
      : thinker?.name === name && thinker.i < thinker.acts.length ? thinker.acts[thinker.i].text : '　';
    const old = line.querySelector('.wait');
    if (old?.textContent !== text) { const beat = p(text, 'wait'); beat.setAttribute('aria-hidden', 'true'); if (old) { old.after(beat); old.remove(); } else line.append(beat); }
  }
  let note = null;
  let accepted = null;                                        // last submission taken by the server, not merely retried
  let noted = null;                                           // { id, text }: what `note` says of a turn that is awaited, also while nobody looks
  function remark(text) { if (note.textContent !== text) { note.textContent = text; drawBeat(); } }
  function waiting(mine) {
    go('wait', true);
    shown = null;
    line.replaceChildren(p(mine.mode === 'talk' ? `你：「${mine.text.trim()}」` : `你：${mine.text.trim()}`, 'you'));
    note = el('span', { class: 'note', role: 'status', textContent: noted !== null && noted.id === book.waiting?.id ? noted.text : '' });
    foot.replaceChildren(el('span', { class: 'breath' }), note, button('取消', cancel, 'quiet'));
    reply.replaceChildren();
    live.textContent = `等待${name}回答。`;
    drawBeat();
    root.focus({ preventScroll: true });
  }
  async function cancel() {
    if (!settled()) return;
    const id = book.waiting?.id;
    const r = await bridge.cancel();
    if (signal.aborted || phase !== 'wait' || book.waiting?.id !== id) return;       // (another one is waited for by now)
    remark(r.requested ? t('turn.cancelRequested') : r.code === 'not_accepted' ? '送出中，稍後再取消。' : describeError(r));
  }

  // ───────────────────────────────── the answer

  /** The words of the page stay where they are drawn; the input comes below them, and they move up to make room. */
  function slide(change) {
    const before = line.getBoundingClientRect?.().top;
    change();
    if (calm() || before === undefined || !line.animate) return;
    const by = before - line.getBoundingClientRect().top;
    if (Math.abs(by) > 2) for (const e of [root.querySelector('.plate-name'), line]) e.animate([{ transform: `translateY(${by}px)` }, { transform: 'none' }], { duration: SLIDE_MS, easing: 'cubic-bezier(.2,.7,.2,1)' });
    reply.animate([{ opacity: 0 }, { opacity: 1 }], { duration: SLIDE_MS });
  }
  async function letters(text) {
    const font = window.getComputedStyle?.(line).font;
    if (!font || !document.fonts?.load) return;
    await Promise.race([document.fonts.load(font, text).catch(() => {}), new Promise((r) => setTimeout(r, FONT_MS))]);
  }
  /** Whether these parts fit on one page: as high as so many lines (`--lines` of the style). */
  function measure() {
    if (fits) return [(some) => fits(some), () => {}];
    const probe = el('div', { class: 'line probe', 'aria-hidden': 'true' });
    line.after(probe);
    const style = window.getComputedStyle(line);
    const most = Number(style.getPropertyValue('--lines')) * parseFloat(style.lineHeight) + 2;
    return [(some) => { probe.replaceChildren(...some.map((x) => drawPart(x, { of: name }))); return probe.offsetHeight <= most; }, () => probe.remove()];
  }
  /** `again`: the same answer on other pages (the window has another size): from the beginning, and not said again. */
  async function read(answer, { again = false } = {}) {
    parts = answer;
    go('read');
    const me = reader = { type: null, at: -1, pages: [] };
    line.replaceChildren();
    foot.replaceChildren();
    reply.replaceChildren();
    if (!again) {
      owed.delete(name);
      live.textContent = answer.map((x) => (x.kind === LINE ? `${x.speaker && x.speaker !== name ? x.speaker : ''}「${x.text}」` : x.text)).join('');
      root.focus({ preventScroll: true });
    }
    await letters(answer.map((x) => x.text).join('') + '「」');
    if (reader !== me || signal.aborted) return;
    const [enough, done] = measure();
    me.pages = paginate(answer, enough);
    done();
    if (!me.pages.length) { compose({ why: '已送達，沒有回覆。' }); return; }
    turn(me, again);
  }
  function turn(me, again = false) {
    me.at += 1;
    const page = me.pages[me.at];
    const last = me.at === me.pages.length - 1;
    const chars = [];
    line.replaceChildren(...page.map((x) => drawPart(x, { of: name, letters: chars })));
    for (const x of line.children) x.setAttribute('aria-hidden', 'true');              // (the whole of it was said at once: `live`)
    foot.replaceChildren();
    if (!again) { hush(); for (const x of page) if (x.kind === LINE) say(x.speaker ?? name, x.text); }
    me.type = typeOut(chars, { ms: letterMs, still: calm() });
    me.type.finished.then(() => {
      if (reader !== me || signal.aborted) return;
      if (!last) {
        foot.replaceChildren(el('span', { textContent: `${me.at + 1}／${me.pages.length}` }), button('', advance, 'more'));
        foot.lastElementChild.append(...(fingers() ? [] : [el('kbd', { textContent: '空白鍵' })]), '繼續');
        return;
      }
      shown = [...line.children];
      slide(() => compose());
    });
  }
  function advance() {
    if (!reader?.type || !settled()) return;
    if (reader.type.busy) reader.type.finish(); else if (reader.at < reader.pages.length - 1) turn(reader);
  }

  // ───────────────────────────────── opening and leaving

  /** `after`: the talk of the person before with them, that ended with their sign-in. */
  function show(who, { held: down = false, after = null } = {}) {
    if (signal.aborted || !cast.has(who)) return;
    name = who;
    fresh = now() + freshMs;                                  // (a press that follows at once was for the scene: it sends, chooses and cancels nothing)
    lost = after;
    shown = null;
    trouble = '';
    undone = null;
    $('who').textContent = who;
    $('role').textContent = cast.get(who).role;
    root.hidden = false;
    hold(down);
    if (after && after.phase !== 'compose') go('who');        // why is said when it is known (`known`)
    else if (owed.has(who)) read(owed.get(who));
    else if (waitedFor() === who) waiting(lastSaid(who));
    else compose();
  }
  /** Nothing is in the way any more: on with what there is for them. */
  function onward() {
    if (name === null) return;
    const idle = phase === 'compose' && !book.draft(name).text.trim();
    if (!hears()) { if (phase === 'wait' && ended()) compose(); return; }
    if (owed.has(name) && (idle || phase === 'who' || (phase === 'wait' && ended()))) read(owed.get(name));
    else if (waitedFor() === name && (idle || phase === 'who')) waiting(lastSaid(name));
    else if (phase === 'who' || (phase === 'wait' && ended())) compose();
  }
  /** What is waited for on the page is not under way any more, whatever became of it. */
  const ended = () => mineOut === null && waitedFor() !== name;
  /** Whether an answer can be read out now. Without a connection it can: it is here, and theirs. */
  const hears = () => [null, 'offline', 'connecting'].includes(player.need);
  const lastSaid = (who) => { const l = book.lines(who).find((x) => x.key === `${book.waiting.id}:you`); return { name: who, mode: l?.type === 'did' ? 'act' : 'talk', text: l?.text ?? '' }; };
  function close() {
    if (name === null) return;
    const who = name;
    if (phase === 'read') hush();
    clearTimeout(heldT);
    held = false;
    name = null;
    live.textContent = '';
    root.hidden = true;
    go(null, true);
    for (const x of [line, foot, reply, $('who'), $('role')]) x.replaceChildren();
    left(who);
  }

  $('btn-leave').onclick = close;
  $('btn-log').onclick = () => openLog();
  line.addEventListener('click', () => advance());
  const top = (e) => line.scrollTop <= 0 && !(e.target?.closest?.('.you')?.scrollTop > 0);        // (what is longer than its room is scrolled first)
  line.addEventListener('wheel', (e) => { if (e.deltaY < 0 && top(e)) openLog(); }, { passive: true });
  let from = null;
  line.addEventListener('touchstart', (e) => { from = top(e) ? e.touches[0].clientY : null; }, { passive: true });
  line.addEventListener('touchmove', (e) => { if (from !== null && e.touches[0].clientY - from > SWIPE) { from = null; openLog(); } }, { passive: true });
  root.addEventListener('keyup', () => { if (held) hold(false); });

  // ───────────────────────────────── what the server says

  /** The words of `who` came to nothing: they are in the draft again, or in the record. */
  function problem(who, text, e = null) {
    if (name === who && !another(who, e) && (phase === 'wait' || phase === 'compose')) compose({ why: text }); else toast(who === null || who === GENERAL ? text : `【${who}】${text}`);
  }
  /** It is about something they were asked before, and another answer of theirs is awaited: that goes on. */
  const another = (who, e) => e !== null && (waitedFor() === who || (mineOut?.name === who && phase === 'wait' && e.words !== (mineOut.mode === 'talk' ? oneLine(mineOut.text) : mineOut.text.trim())));
  function answered(who, answer, e) {
    if (who === GENERAL) { toast('行動結果已收錄於「對話紀錄」。'); return; }
    if (another(who, e)) return;                              // (it is in the record)
    owed.set(who, answer);
    // (they stand there with an empty input: a turn that turned out to count, or was taken up again)
    if (name === who && hears() && (phase === 'wait' || (phase === 'compose' && !book.draft(who).text.trim()))) { read(answer); return; }
    if (name === who && phase === 'wait') compose();           // what is waited for is over, also when it cannot be read out now
    toast(`${who}想好了`);
    changed();
  }
  const then = {
    'turn-start'(e, who) {
      if (e.settled) return;
      if (e.resumed) { accepted = e.submissionId; cutOff.clear(); }  // taken up from the server, possibly already over
      if (who === null) return;
      thinks(who, e.submissionId);
      if (e.resumed) onward();
    },
    'turn-progress'(e, who) {
      if (e.phase !== 'submitting') { accepted = e.submissionId; cutOff.clear(); }              // (the server took another one: the last is over)
      if (thinker?.id !== e.submissionId && who !== name) return;
      queue = e.phase === 'queued' && e.position > 0 ? e.position : 0;
      drawBeat();
      const unusual = e.commitUnknown || e.attempt > 1 || e.slow > 0 || ['reconnecting', 'polling'].includes(e.connection) || (e.phase === 'narrating' && Boolean(noted?.text));       // (after a word about the wait that it is over)
      noted = { id: e.submissionId, text: unusual ? describeProgress(e) : '' };
      if (phase === 'wait' && who === name) remark(noted.text);
    },
    'turn-part'() {},
    'turn-done'(e, who) {
      while (book.next()) { /* all of it is in the record */ }
      if (thinker?.id === e.submissionId) thought();
      if (who === null) { toast(`到文字版查看「${e.state?.location?.label || '其他區域'}」的行動結果。`); return; }
      heardFrom = who;
      if (e.corrected) toast(describeDelivery('corrected'));
      answered(who, e.parts, e);
    },
    'turn-void'(e, who) {
      if (who === null) return;
      if (e.error?.code === 'cancelled') {
        if (another(who, e) || (e.resumed && accepted !== null && accepted !== e.submissionId)) return;   // the next answer may already be on display
        const why = describeDelivery('void', e);
        if (e.began && name === who && phase === 'compose') { trouble = why; drawInput(); }             // (they write already)
        else if (e.began) cutOff.set(who, { why, at: now() });
        if (name === who && phase === 'wait') compose();
        return;
      }
      problem(who, describeDelivery('void', e), e);
    },
    'turn-failed'(e, who) {
      const { code } = e.error;
      if (code === 'signed_out' || code === 'not_member') { player.cut(e.uncertain ? 'unsure' : who !== null && book.draft(who).text === e.words ? 'unsent' : 'aside'); return; }
      if (who === null) return;
      problem(who, `${describeDelivery('failed', e)}${code === 'zone_changed' && !e.uncertain ? '回到本區再送。' : ''}`, e);
    },
    'turn-known': (e, who) => { if (who !== null) problem(who, describeDelivery('known'), e); },
    'turn-interrupted'(e, who) {
      if (e.reason === 'auth') player.cut('taken');
      if (e.reason === 'lost' && who !== null) problem(who, describeDelivery('lost'), e);
    },
  };
  return {
    show, close, submit, advance, write,
    /** One of the events of a turn, of whom it is about (player.js). */
    turn(type, e, who) {
      if (['turn-void', 'turn-failed', 'turn-known', 'turn-interrupted'].includes(type) && thinker?.id === e.submissionId) thought();
      then[type](e, who);
      drawInput();
    },
    /** What is this person's and nowhere else: to be given back (`take`) when the server says that it is them again. */
    own: () => ({ owed: new Map([...owed, ...(phase === 'read' && parts ? [[name, [...parts, ...(owed.get(name) ?? [])]]] : [])]), undone, heardFrom, cutOff: new Map(cutOff) }),        // (not read to its end is not read)
    take(o) {
      for (const [who, answer] of o.owed) if (!owed.has(who)) owed.set(who, answer);
      undone ??= o.undone;
      if (!undoable()) undone = null;                         // (something else is written there by now)
      heardFrom ??= o.heardFrom;
      for (const [who, x] of o.cutOff) if (!cutOff.has(who)) cutOff.set(who, x);
    },
    /** What is missing is another thing now, or nothing. `back`: the player went through the steps for this. */
    known() {
      if (name === null) return;
      const { need } = player;
      if (['connecting', 'offline'].includes(need)) { drawInput(); return; }
      const was = lost;
      lost = null;
      if (was && ['login', 'not_member'].includes(need)) {
        const why = player.left || (was.wrote && need === 'login' ? PUT_AWAY : '');
        if (phase === 'who') askWho(why); else compose({ why });
        return;
      }
      if (trouble === PUT_AWAY && need !== 'login') trouble = '';
      if (phase !== 'who') { onward(); drawInput(); return; }
      if (need === null) { onward(); if (!was && book.draft(name).text.trim()) toast('尚未送出。'); } else if (was || need !== asked) askWho();
    },
    /** The steps were left without going through them. */
    notNow() { if (phase === 'who') compose(); },
    release() { if (held) hold(false); },
    /** The window has another size: an answer that is read begins again, on pages that fit. */
    resized() { if (phase === 'read' && reader?.pages.length) read(parts, { again: true }); },
    /** Where the keys go while this is open. */
    focus() { if (phase === 'compose' && !fingers()) write(); else if (!root.contains(document.activeElement)) root.focus({ preventScroll: true }); },
    /** A key pressed while this is open, and nothing over it. Whether it was for it. */
    key(e) {
      if (held) { e.preventDefault(); return true; }
      if (e.isComposing || e.keyCode === 229) return false;   // an input method is composing: Enter and Esc are its own
      if (e.key === 'Escape') { e.preventDefault(); if (!e.repeat) close(); return true; }
      if (e.target === input) { if (e.key === 'Enter') { e.preventDefault(); if (!e.repeat) submit(); } return true; }
      const onButton = e.target?.tagName === 'BUTTON' && !e.target.classList.contains('more');
      if (phase === 'read' && !onButton && (e.key === ' ' || e.key === 'Enter')) { e.preventDefault(); if (!e.repeat) advance(); return true; }
      const typed = [...e.key].length === 1 && e.key !== ' ' || e.key === 'Process';
      if (phase === 'compose' && typed && !e.ctrlKey && !e.metaKey && !e.altKey) write();       // an input is there: what is typed goes into it
      return true;
    },
    /** What the button beside somebody says: an answer nobody has read, or that they still think. */
    about: (who) => (owed.has(who) ? 'owed' : waitedFor() === who ? 'thinking' : null),
    /** What they say or do now is ours: they think, an answer of theirs was not heard yet, or is being read. */
    has(who) { return this.about(who) !== null || (phase === 'read' && name === who); },
    get name() { return name; }, get phase() { return phase; }, get input() { return input; },
    /** The player writes or reads: a question of ours waits. */
    get busy() { return phase === 'read' || (phase === 'compose' && book.draft(name).text.trim() !== ''); },
    dispose() { clearTimeout(heldT); thought(); reader?.type?.stop(); reader = null; name = null; },
  };
}
