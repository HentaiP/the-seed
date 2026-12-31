// A talk with one character, over the lower part of the picture: their name, what is said, and below it what the player can
// say. One thing at a time (`phase`):
//
//   compose  the input, with what the server suggests above it
//   who      the words are written, and nobody is signed in: that first; they stay
//   wait     sent: what they do meanwhile, until the answer is there
//   read     the answer, page by page; behind the last page the input comes back
//   deal     what the server says something costs, to be taken or not (quote.js); in the place of the input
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
import { CORRECTABLE_VOID } from '../../web/src/sends.js';
import { LINE, oneLine, talkAction } from '../../bridge3d/src/turn-text.js';
import { t, tradeText } from '../../web/src/strings.js';
import { ACTION_MAX } from '../../web/src/validate.js';
import { PUT_AWAY, describeDelivery } from './delivery.js';
import { drawPart, paginate, typeOut } from './pages.js';
import { button, calm, el, p } from './view.js';

export const ACT_MS = 5500;                           // one of the things they do while they think
const HOLD_MS = 1500;                                 // a talk key that is never heard to come up
const FONT_MS = 1500;                                 // how long the letters are waited for before the pages are made
const SLIDE_MS = 320;
const QUEUE_SAID_MS = 30000;                          // how long the player waits their turn is read out no more often than this
const SENT_MS = 5000;                                 // the server takes words at once: after so long it is said that they are still on their way
const IDEAS = 3;
/** Refused because another turn of theirs was under way, sent from here or from another tab or device; and what is said once that one is over. */
const BEHIND = describeDelivery('failed', { error: { code: 'turn_in_progress' } });
const NEXT = '未送出。上一個行動已結束，請重送。';
const FILLED = '請按「送出」。';
const SWIPE = 46;                                     // px

/**
 * `player`: player.js. `cast`: name → { role, waits: [{ act, text }] }. Of the page: `think(name, act | null)`,
 * `say(name, text, done)` and `hush()` (the voice; `done()`: it was heard, or is not to be), `toast(text, kind)`, `signIn()` (called in the click),
 * `dealt(id, text)` (what changed hands in that turn is to be said now),
 * `steps()` (something else is missing), `openLog()`, `changed()` (phase or name are others), `left(name)` (the talk was
 * closed), `stay(name)` (a night at their inn, to be had with one press: { label, words, short, again }, or null), `stayed(name, turn)` (whether that turn got them one, in words, or null), `fingers()` (there are no keys), `staging()` (where the characters of the scene stand now, or null: bridge.js). `fits(element, pages)`: for tests, whether so much fits.
 */
export function createTalk({ $, player, cast, think, say, hush, toast, dealt: tell, signIn, steps, openLog, changed, left = () => {}, fingers = () => false, staging = () => null, firstReply = () => null, quote = () => null, stay = () => null, stayed = () => null,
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
  let filled = null;                                          // the suggestion that was pressed, as long as it is what is written: it is not sent yet
  let mineOut = null;                                         // the words that were just sent, until it is known what became of the sending
  let shown = null;                                           // the page that stays above the input
  let parts = null;                                           // of the answer that is read
  let came = -Infinity;                                       // when it was there to be read
  let reader = null;
  let held = false;                                           // the talk key is still down: what it writes is not for the input
  let heldT = null;
  let thinker = null;                                         // { name, id, acts, i, timer }: who thinks, whether they are looked at or not
  let queue = '';                                             // how long the player waits their turn, in words
  let turns = 0;
  let heardFrom = null;                                       // whom the newest answer was from: what it suggests is about them
  const latest = new Map();                                   // newest ending per character
  const owed = new Map();                                     // name → parts nobody has read
  /** Not read to its end is not read; nor what was there for a moment only, when what was pressed was for what was there before. */
  const unread = () => (phase === 'read' || now() - came < freshMs ? [...(parts ?? []), ...(owed.get(name) ?? [])] : []);
  const input = el('input', { type: 'text', class: 'say-input', maxLength: ACTION_MAX, autocomplete: 'off', enterKeyHint: 'send' });
  const kind = button('', () => { book.write(name, { mode: book.draft(name).mode === 'talk' ? 'act' : 'talk' }); drawInput(); write(); }, 'kind');
  const send = button('送出', () => submit(), 'send');
  const ideas = el('div', { class: 'ideas' });

  let refusedQuote = null;                                    // the offer that was not taken: it is not shown again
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
    if (player.need === 'offline') return '重新連線中，無法送出。';
    if (player.need === 'connecting') return '連線中……';
    if (bridge.state.turnActive) return waitedFor() && waitedFor() !== GENERAL && waitedFor() !== name ? `等${waitedFor()}回覆中。` : '上一個行動進行中。';
    if (player.need === 'moving') return '換區後再送出。';
    return '';
  }
  const offers = () => (player.need === null && [null, GENERAL, name].includes(heardFrom) ? bridge.state.suggestions : []);
  /** What one may do in the fight the player is in, as the server says (`/me.fight`), or null: these stand in one row, and are sent as they are pressed. */
  const moves = () => (player.need === null ? bridge.state.fight?.moves ?? null : null);
  /** What is written, as it would be sent: in a fight it is something to do, also when that began on another page. */
  const written = () => { const { mode, text } = book.draft(name); return { mode: moves() ? 'act' : mode, text }; };
  const speechLimit = () => ACTION_MAX - [...talkAction(name, '')].length;
  function drawInput() {
    if (phase !== 'compose') return;
    const { mode, text } = written();
    if (input.value !== text) input.value = text;
    const talk = mode === 'talk';
    kind.textContent = talk ? '說話' : '行動';
    kind.title = talk ? '說話模式，切換為行動' : '行動模式，切換為說話';
    kind.setAttribute('aria-label', kind.title);
    kind.disabled = moves() !== null;
    input.maxLength = (talk ? speechLimit() : ACTION_MAX) * 2;   // maxlength counts UTF-16 units
    input.placeholder = talk ? `對${name}說……` : '要做什麼？';
    input.setAttribute('aria-label', input.placeholder);
    const why = refused();
    send.disabled = !text.trim() || why !== '';
    if (trouble === BEHIND && !why && player.need === null) trouble = NEXT;
    const said = why || trouble;
    if (!undoable()) undone = null;
    const undo = undone?.name === name && !said;
    if (filled !== text) filled = null;
    const wants = filled !== null && !said;                   // (a suggestion that is pressed looks as if it had been said)
    send.classList.toggle('wanted', wants);
    if (foot.dataset.said !== `${said}|${undo}|${wants}`) {
      foot.dataset.said = `${said}|${undo}|${wants}`;
      foot.replaceChildren(...(said ? [el('span', why ? { role: 'status', textContent: said } : { class: 'err', role: 'alert', textContent: said })]
        : [wants && el('span', { role: 'status', textContent: FILLED }), undo && button('還原', () => { const { mode, text } = undone; undone = null; book.write(name, { mode, text }); drawInput(); if (!fingers()) write(); }, 'quiet')].filter(Boolean)));
    }
    const fight = moves();
    const first = !fight && player.need === null ? firstReply(name) : null;
    const suggested = first ? offers().filter(s => s !== first.label) : offers();
    if (first?.ready) suggested.unshift(first.label);
    const night = !fight && player.need === null ? stay(name) : null;
    const list = fight ?? suggested.slice(0, night ? IDEAS - 1 : IDEAS);
    if (night?.again) list.push(night.label); else if (night) list.unshift(night.label);        // (another one is not where the first was: a finger that still taps buys no second)
    const nightAt = night ? (night.again ? list.length - 1 : 0) : -1;
    const other = ideas.classList.contains('moves') !== (fight !== null);
    ideas.classList.toggle('moves', fight !== null);
    const replyKey = JSON.stringify([name, first?.label, first?.words]);
    if (other || ideas.dataset.first !== replyKey || [...ideas.children].map((b) => b.textContent).join('\n') !== list.join('\n')) {
      ideas.scrollTop = 0;
      ideas.dataset.first = replyKey;
      ideas.replaceChildren(...list.map((label, i) => {
        if (i === nightAt) return button(label, () => { const it = stay(name); if (it?.label === label && !it.short) strike(it.words, 'talk'); else drawInput(); }, `idea stay${night.again ? ' again' : ''}`, { 'aria-label': night.short ? label : `${label}，點選即送出` });
        const special = first?.label === label;
        const idea = special ? first.words : label;
        const mode = special ? 'talk' : 'act';
        return fight ? button(idea, () => strike(idea), 'idea', { data: { mode: 'act' }, 'aria-label': `${idea}，點選即送出` }) : button(label, () => {               // fills in, never sends
          if (!settled()) return;
          const was = book.draft(name);
          if (undoable() && undone.name === name) undone.by = idea; else if (was.text.trim() && was.text !== idea) undone = { name, mode: was.mode, text: was.text, by: idea };
          book.write(name, { mode, text: idea });
          filled = idea;
          trouble = '';
          drawInput();
          if (!fingers()) write();
        }, 'idea', { data: { mode }, 'aria-label': special ? label : `行動：${idea}` });
      }));
    }
    ideas.hidden = list.length === 0;
    if (fight) for (const b of ideas.children) b.disabled = why !== '';
    if (night) ideas.children[nightAt].disabled = why !== '' || night.short;
  }
  /** A move of a fight goes at once, and so does a night at an inn, with its price on the button. What the player has written meanwhile stays where it is, whatever it is and whatever becomes of the move. */
  function strike(text, mode = 'act') {
    if (phase !== 'compose' || !settled() || player.need !== null) return;
    if (refused()) { drawInput(); return; }
    exchange({ mode, text });
  }
  /** What it costs, and what is left then, before it is bought. To take it sends one thing to do, as a move of a fight is sent; what is written stays. */
  function deal(offer) {
    go('deal');
    line.replaceChildren(...(shown ?? []));
    foot.replaceChildren();
    const money = (n) => `${n.toLocaleString('zh-Hant')} ${offer.currency}`;
    const no = button('不買', () => { if (!settled()) return; refusedQuote = offer.id; compose({ asked: true }); }, 'other');
    const yes = button(`買下${offer.item}`, () => {
      if (!settled()) return;
      if (player.need !== null) { compose(); return; }        // (as it is without an offer: what is missing is asked when something is sent)
      const why = refused() || (quote(name)?.id !== offer.id ? '價錢變了，請再問一次。' : '');
      refusedQuote = offer.id;
      if (why) compose({ why }); else exchange({ mode: 'act', text: offer.action });
    }, 'take');
    reply.replaceChildren(el('div', { class: 'deal', role: 'group', 'aria-label': `向${name}買${offer.item}` }, el('h2', { textContent: `向${name}買${offer.item}` }), el('i', { class: 'mark', data: { mark: offer.sign ?? 'bag' }, 'aria-hidden': 'true' }),
      el('p', { class: 'what' }, el('b', { textContent: `${offer.item} × ${offer.count}` }), el('span', { textContent: money(offer.price) })),
      el('p', { class: 'after' }, '持有', el('span', { textContent: `${offer.has.toLocaleString('zh-Hant')} → ${money(offer.left)}` })), el('div', { class: 'two' }, no, yes)));
    root.focus({ preventScroll: true });
  }
  function compose({ asked = false, why = '' } = {}) {
    trouble = why;
    if (why) shown = null;                                    // (the answer before the last one is not what was refused)
    const offer = why || moves() || player.need !== null ? null : quote(name);
    if (offer && offer.id !== refusedQuote) { deal(offer); return; }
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
  input.addEventListener('input', () => {
    trouble = ''; undone = null; player.writes();
    let text = input.value;
    if (written().mode === 'talk') {
      const limit = speechLimit();
      if (text?.length > limit) {
        const words = [...oneLine(text)];
        if (words.length > limit) text = words.slice(0, limit).join('');
      }
    }
    book.write(name, { text }); drawInput();
  });

  /** Nothing is sent before everything is there that the server asks for. The words stay in the draft meanwhile. */
  function submit() {
    if (phase !== 'compose' || !settled() || !book.draft(name).text.trim()) return;
    if (refused()) { drawInput(); return; }
    if (player.need !== null) { askWho(); return; }
    exchange();
  }
  async function exchange(words = null) {
    settle(name);                                             // (they go on: the voice is not waited for)
    if (words === null) book.write(name, written());
    const mine = mineOut = book.take(name, words);
    trouble = '';
    if (words === null) undone = null;
    const slow = setTimeout(() => { if (mineOut === mine && phase === 'wait' && name === mine.name && !note.textContent) remark('仍在送出……'); }, SENT_MS);
    try {
      const at = staging();
      const still = () => (staging() === null ? null : at);         // (as they stood then, as long as it may be said at all)
      await player.sending(mine, () => { waiting(mine); return mine.mode === 'talk' ? bridge.talk(mine.name, mine.text, { staging: still }) : bridge.act(mine.text, { near: mine.name, staging: still }); });
    } catch (err) {
      const back = book.giveBack(mine);                        // (also when it is another person's page by now: it goes to whose it is)
      if (signal.aborted) return;
      if (back) problem(mine.name, describeDelivery('failed', { error: err }));               // refused before it was sent (else: turn-failed)
    } finally { clearTimeout(slow); if (mineOut === mine) { mineOut = null; if (!signal.aborted) onward(); } }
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
    reply.replaceChildren(el('div', { class: 'gate' }, why ? null : p(text.trim() ? '未送出，請先登入。' : t('error.unauthenticated')), login, button('離開', close)));     // (`why` says more exactly what became of them)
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
    queue = '';
  }
  function drawBeat() {
    if (phase !== 'wait') return;
    // One thing at a time: what is wrong (`note`), then how long they wait, then what they do, once each. Then the
    // line below goes on alone; the room stays, so that nothing jumps
    const text = note?.textContent ? '　' : queue || (thinker?.name === name && thinker.i < thinker.acts.length ? thinker.acts[thinker.i].text : '　');
    const old = line.querySelector('.wait');
    if (old?.textContent !== text) { const beat = p(text, 'wait'); if (text !== queue) beat.setAttribute('aria-hidden', 'true'); if (old) { old.after(beat); old.remove(); } else line.append(beat); }
  }
  /**
   * How long the player waits, to be read out: at first, and then no more often than every QUEUE_SAID_MS, though it is counted down on the
   * page meanwhile; and at once when it takes longer than was said.
   */
  let counted = null;                                         // { id, at, late, text }: what was read out of it
  function tellQueue(e) {
    if (!queue || phase !== 'wait' || (counted?.id === e.submissionId && (counted.text === queue || (now() - counted.at < QUEUE_SAID_MS && counted.late === Boolean(e.startsLate))))) return;
    counted = { id: e.submissionId, at: now(), late: Boolean(e.startsLate), text: queue };
    live.textContent = queue;
  }
  let note = null;
  let noted = null;                                           // { id, text }: what `note` says of a turn that is awaited, also while nobody looks
  function remark(text) { if (note.textContent !== text) { note.textContent = text; drawBeat(); } }
  function waiting(mine) {
    go('wait', true);
    shown = null;
    line.replaceChildren(p(mine.mode === 'talk' ? `你：「${mine.text.trim()}」` : `你：${mine.text.trim()}`, 'you'));
    note = el('span', { class: 'note', role: 'status', textContent: noted !== null && noted.id === book.waiting?.id ? noted.text : '' });
    foot.replaceChildren(button('取消', cancel, 'quiet'), el('span', { class: 'breath' }), note);
    reply.replaceChildren();
    live.textContent = `等${name}回覆。${queue}`;
    drawBeat();
    root.focus({ preventScroll: true });
  }
  async function cancel() {
    if (!settled()) return;
    const id = book.waiting?.id;
    const r = await bridge.cancel();
    if (signal.aborted || phase !== 'wait' || book.waiting?.id !== id) return;       // (another one is waited for by now)
    remark(r.requested ? t('turn.cancelRequested') : describeError(r));
  }

  // ───────────────────────────────── the answer

  /** The words of the page stay where they are drawn; the input comes below them, and they move up to make room. */
  function slide(change) {
    const moved = [root.querySelector('.plate-name'), root.querySelector('.btns'), line];
    const before = moved.map((e) => e.getBoundingClientRect?.().top);
    change();
    if (calm() || before[0] === undefined || !line.animate) return;
    moved.forEach((e, i) => {
      const by = before[i] - e.getBoundingClientRect().top;
      if (Math.abs(by) > 2) e.animate([{ transform: `translateY(${by}px)` }, { transform: 'none' }], { duration: SLIDE_MS, easing: 'cubic-bezier(.2,.7,.2,1)' });
    });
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
    if (!me.pages.length) { compose({ why: '已送達，無回覆。' }); settle(name); return; }
    if (!again) came = now();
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
    if (!again) { hush(); heard = Promise.all(page.filter((x) => x.kind === LINE).map((x) => new Promise((done) => { say(x.speaker ?? name, x.text, done); }))); }
    me.type = typeOut(chars, { ms: letterMs, still: calm() });
    me.type.finished.then(() => {
      if (reader !== me || signal.aborted) return;
      for (const x of line.children) x.removeAttribute('aria-hidden');                 // (and can be gone over again where it stands)
      if (!last) {
        foot.replaceChildren(el('span', { textContent: `${me.at + 1}／${me.pages.length}` }), button('', advance, 'more'));
        foot.lastElementChild.append(...(fingers() ? [] : [el('kbd', { textContent: '空白鍵' })]), '繼續');
        return;
      }
      shown = [...line.children];
      const [who, what] = [name, dealt.get(name)];
      slide(() => compose());
      if (what) heard.then(() => { if (!signal.aborted && dealt.get(who) === what) settle(who); });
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
    undone = filled = null;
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
  const hears = () => [null, 'offline', 'connecting', 'moving'].includes(player.need);
  const lastSaid = (who) => { const l = book.lines(who).find((x) => x.key === `${book.waiting.id}:you`); return { name: who, mode: l?.type === 'did' ? 'act' : 'talk', text: l?.text ?? '' }; };
  function close() {
    if (name === null) return;
    const who = name;
    if (phase === 'read') hush();
    const rest = unread();
    if (rest.length) owed.set(who, rest);
    came = -Infinity;
    clearTimeout(heldT);
    held = false;
    name = null;
    live.textContent = '';
    root.hidden = true;
    go(null, true);
    for (const x of [line, foot, reply, $('who'), $('role')]) x.replaceChildren();
    if (!rest.length && !owed.has(who)) settle(who);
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
  /** The player wanted no more of it, and nothing came of it: the words are in the draft again, and that says enough. */
  function dropped(who, e) { if (name === who && !another(who, e) && phase === 'wait') compose(); }
  /** It is about something they were asked before, and another answer of theirs is awaited: that goes on. */
  const another = (who, e) => e !== null && (waitedFor() === who || (mineOut?.name === who && phase === 'wait' && e.words !== (mineOut.mode === 'talk' ? oneLine(mineOut.text) : mineOut.text.trim())));
  // What changed hands in the turn an answer tells of: said when that has been read, not before, for it says how it ends
  const dealt = new Map();                                    // who answered it → { id, text }: what is to be said, and of which turn
  let heard = Promise.resolve();                              // the voice is over with the page that is read
  function settle(who) { const what = dealt.get(who); if (dealt.delete(who)) tell(what.id, what.text); }
  let late = null;
  function answered(who, answer, e) {
    const what = (e && stayed(who, e)) || (e?.trade ? tradeText(e.trade) : '');
    if (e?.seq < latest.get(who)) {
      if (e.corrected && name === who && phase === 'read' && !owed.has(who)) owed.set(who, answer);
      if (what) tell(e.turnId, what);
      return;
    }
    if (who === GENERAL) { toast('結果請看「對話紀錄」。'); if (what) tell(e.turnId, what); return; }
    if (another(who, e)) { late = { id: e.submissionId, seq: e.seq, answer }; if (what) tell(e.turnId, what); return; }          // (it is in the record; and said when what is awaited is only that again)
    settle(who);                                              // (of an answer before that nobody read: this one takes its place)
    if (what) dealt.set(who, { id: e.turnId, text: what });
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
      if (who === null) { thought(); return; }
      thinks(who, e.submissionId);
      if (e.resumed) onward();
    },
    'turn-progress'(e, who) {
      if (thinker?.id !== e.submissionId && who !== name) return;
      queue = e.phase === 'queued' && (e.position > 0 || e.startsIn > 0 || e.startsLate) ? describeProgress({ phase: e.phase, position: e.position, startsIn: e.startsIn, startsLate: e.startsLate }) : '';
      drawBeat();
      const unusual = e.commitUnknown || e.held || e.attempt > 1 || e.slow > 0 || ['reconnecting', 'polling'].includes(e.connection) || (e.phase === 'narrating' && Boolean(noted?.text));       // (after a word about the wait that it is over)
      noted = { id: e.submissionId, text: unusual ? describeProgress(e) : '' };
      if (phase === 'wait' && who === name) { remark(noted.text); tellQueue(e); }
    },
    'turn-part'() {},
    'turn-done'(e, who) {
      while (book.next()) { /* all of it is in the record */ }
      if (thinker?.id === e.submissionId) thought();
      if (who === null) { toast(`到文字版查「${e.state?.location?.label || '其他區域'}」的行動結果。`); return; }
      if (e.seq == null || e.seq >= Math.max(...latest.values())) heardFrom = who;
      if (e.corrected) toast(describeDelivery('corrected'));
      answered(who, e.parts, e);
    },
    'turn-void'(e, who) {
      if (who === null) return;
      if (e.seq < latest.get(who)) return;
      if (Number.isSafeInteger(e.seq) && owed.delete(who)) { settle(who); changed(); }
      if (e.error?.code === 'cancelled') { dropped(who, e); return; }
      // (what a night costs is what they ask themselves then; where it may still turn out to count, nothing is said of the money)
      problem(who, stayed(who, { ...e, trade: null, unconfirmed: CORRECTABLE_VOID.has(e.error?.code) }) ?? describeDelivery('void', e), e);
    },
    'turn-failed'(e, who) {
      const { code } = e.error;
      if (code === 'signed_out' || code === 'not_member') { player.cut(e.uncertain ? 'unsure' : who !== null && book.draft(who).text === e.words ? 'unsent' : 'aside'); return; }
      if (who === null) return;
      if (code === 'stopped' && !e.uncertain) { dropped(who, e); return; }
      problem(who, `${describeDelivery('failed', e)}${code === 'zone_changed' && !e.uncertain ? '回到本區再送。' : ''}`, e);
    },
    'turn-known'(e, who) {
      if (who === null) return;
      if (late !== null && late.id === e.known) {
        const { answer, seq } = late;
        late = null;
        if (!(seq < latest.get(who))) answered(who, answer, null);
      } else problem(who, describeDelivery('known', e), e);
    },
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
      if (who !== null && Number.isSafeInteger(e.seq) && (type === 'turn-done' || type === 'turn-void')) {
        latest.set(who, Math.max(e.seq, latest.get(who) ?? 0));
      }
      then[type](e, who);
      drawInput();
    },
    /** What is this person's and nowhere else: to be given back (`take`) when the server says that it is them again. */
    own() { const rest = unread(); return { owed: new Map(rest.length ? [...owed, [name, rest]] : owed), dealt: new Map(dealt), latest: new Map(latest), undone, heardFrom }; },
    take(o) {
      for (const [who, seq] of o.latest) {
        if (seq <= latest.get(who)) continue;
        latest.set(who, seq);
        owed.delete(who);
        settle(who);
      }
      for (const [who, what] of o.dealt) if (!owed.has(who) && latest.get(who) === o.latest.get(who)) dealt.set(who, what);
      for (const [who, answer] of o.owed) if (!owed.has(who) && latest.get(who) === o.latest.get(who)) owed.set(who, answer);
      undone ??= o.undone;
      if (!undoable()) undone = null;                         // (something else is written there by now)
      heardFrom ??= o.heardFrom;
    },
    /** Whether what changed hands in that turn is still to be said here, with its story. */
    owes: (id) => [...dealt.values()].some((x) => x.id === id),
    /** What is missing is another thing now, or nothing. `back`: the player went through the steps for this. */
    known() {
      if (name === null) return;
      const { need } = player;
      if (['connecting', 'offline', 'moving'].includes(need)) { if (need === 'moving') onward(); drawInput(); return; }
      const was = lost;
      lost = null;
      if (was && ['login', 'not_member'].includes(need)) {
        const why = player.left || (was.wrote && need === 'login' ? PUT_AWAY : '');
        if (phase === 'who') askWho(why); else compose({ why });
        return;
      }
      if (trouble === PUT_AWAY && need !== 'login') trouble = '';
      if (phase !== 'who') { onward(); drawInput(); return; }
      if (need === null) { onward(); if (!was && book.draft(name).text.trim()) toast('未送出。'); } else if (was || need !== asked) askWho();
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
