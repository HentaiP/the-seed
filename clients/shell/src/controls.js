// What one does in a scene, and with what: one list for the first steps, the guide, the menu and the word beside a
// character, so that a key has one name wherever it is written. Never a key where there is only a finger.

import { el } from './view.js';

/** The scene's own things, as the menu calls them, and the key that opens them in the scene. */
export const OWN = Object.freeze([['map', '地圖', 'M'], ['quests', '本層任務', 'L'], ['bag', '背包', 'B'], ['skills', '技能', 'K'], ['places', '鳥瞰地點', 'O'], ['weather', '風向與天氣', ''], ['settings', '聲音與畫質', '']]);
const [, QUESTS, QUESTS_KEY] = OWN.find(([what]) => what === 'quests');

export const keys = (...names) => names.map((k) => el('kbd', { textContent: k }));

/**
 * Each: `id` (of a first step: as in lessons.js), its `sign` and `name`, and `by`: with what (words and keys). `lead` and `then`
 * make a sentence of it (`sentence`), and `also` goes on with another. `run`: with what one runs, where the list says it (scenes.js). `lookKeys`: what turns the view without a mouse, where the scene has it. `opens`: whether the scene can be asked for its own things.
 * `waves`, `sits`: there may be others, to wave to, and to sit with. `swap`: one walks with the right thumb, and looks about with the left.
 */
export function controls({ touch, talkKey, lookKeys = [], run = {}, opens, swap = false, waves = false, sits = false }) {
  const [walks, looks] = swap ? ['右側拖曳', '左側拖曳'] : ['左側拖曳', '右側拖曳'];
  const runs = touch ? run.touch && [run.touch] : run.key && ['按住', ...keys(run.key)];
  return [
    { id: 'walk', sign: 'walk', name: '移動', lead: touch ? '在' : '按', by: touch ? [walks] : keys('W', 'A', 'S', 'D'), then: '移動', also: runs ? ['，', ...runs, '跑步'] : [] },
    runs && { id: 'run', sign: 'walk', name: '跑步', by: runs },
    { id: 'look', sign: 'look', name: '轉頭', by: touch ? [looks] : ['拖曳滑鼠', ...(lookKeys.length ? ['，或按', ...keys(...lookKeys)] : [])] },
    { id: 'talk', sign: 'talk', name: '說話', by: touch ? ['靠近後點「跟……說話」'] : ['靠近後按', ...keys(talkKey)], then: touch ? '' : '說話' },
    opens && { id: 'quests', sign: 'quests', name: QUESTS, lead: touch ? '點' : '按', by: touch ? ['右上角選單'] : keys(QUESTS_KEY), then: touch ? `，選「${QUESTS}」` : `打開「${QUESTS}」` },
    waves && { id: 'wave', sign: 'wave', name: '揮手', by: touch ? ['附近有人時點右上角手形圖示'] : ['附近有人時按', ...keys('G')] },
    sits && { id: 'sit', sign: 'sit', name: '坐下', by: touch ? ['點右上角坐姿圖示'] : keys('X') },
    !touch && { id: 'menu', sign: 'menu', name: '選單', by: keys('F6') },
    !touch && { id: 'back', sign: 'back', name: '返回', by: keys('Esc') },
    { id: 'act', sign: 'act', name: '做別的事', by: ['對話時，把「說話」切換成「行動」'] },
  ].filter(Boolean);
}

/** One of them as a sentence, for the first steps: with a space where words and keys meet. */
export function sentence({ lead = '', by, then = '', also = [] }) {
  const parts = [lead, ...by, then, ...also].filter(Boolean).reduce((all, x) => { if (typeof x === 'string' && typeof all.at(-1) === 'string') all.push(all.pop() + x); else all.push(x); return all; }, []);
  return parts.flatMap((x, i, all) => (i > 0 && (typeof x !== 'string' || typeof all[i - 1] !== 'string') ? [' ', x] : [x]));
}
