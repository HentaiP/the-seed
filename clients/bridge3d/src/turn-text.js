// A turn's text as a scene shows it: narration, and the lines characters say. Who speaks is only what the server says it
// is (`passages`, RFC-0004 §2.5): a narrator may write `Name：「…」` in the narration too, so nothing is read off the
// text. A server that does not say it (an older one, a turn of before: null) gives the whole text as narration.
// Pure functions: no DOM, no network.

export const NARRATION = 'narration';
export const LINE = 'line';
export const NAME_MAX_CHARS = 40;

/** One line, NFC, white space folded; '' for anything that is not a string. */
export function oneLine(value) {
  return typeof value === 'string' ? value.normalize('NFC').replace(/\s+/gu, ' ').trim() : '';
}

/**
 * A committed turn → its parts, in order: `{ kind: 'narration', text }` or `{ kind: 'line', speaker, text }`. `passages` as
 * readPassages() gives them, without the offered actions; null: only the text is known, and it is given whole.
 */
export function turnParts(narration, passages = null) {
  if (passages) return passages.map((p) => (p.kind === LINE ? { kind: LINE, speaker: p.name, text: p.text } : { kind: NARRATION, text: p.text }));
  const text = typeof narration === 'string' ? narration : '';
  return text.trim() ? [{ kind: NARRATION, text }] : [];
}

/** What the player says to a character, as the action the API takes. 「」 inside the words become 『』. */
export function talkAction(name, words) {
  const said = oneLine(words).replace(/「/g, '『').replace(/」/g, '』');
  return `我對${oneLine(name)}說：「${said}」`;
}

/** The character and words of an action `talkAction` wrote for one of `names`, else null (a resumed turn). */
export function readTalkAction(action, names = []) {
  if (typeof action !== 'string') return null;
  for (const raw of names) {
    const name = oneLine(raw);
    const head = `我對${name}說：「`;
    if (name && action.startsWith(head) && action.endsWith('」')) {
      return { npc: name, words: action.slice(head.length, -1).replace(/『/g, '「').replace(/』/g, '」') };
    }
  }
  return null;
}
