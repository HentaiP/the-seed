// A row of stacked bars. What a bar says is written under the chart when it is pressed (a finger has no pointer to rest
// on it), the newest one's at first; the numbers of a chart are nowhere only in its drawing.

import { h, show, svg } from './dom.js';

const WIDTH = 600;
const HEIGHT = 170;
const FOOT = 26;                                     // room for the axis, whose letters grow on a narrow screen
const pressed = new Map();                           // chart -> the bar last pressed: a page read again keeps it

/**
 * `items`: [{ key, said, mark, none, parts: [[class, value], …] }] from the oldest to the newest; `mark` is its word on the
 * axis, if any, and `none` that there is no record of it, which is drawn as a line at the foot and not as nothing. `label` says the whole chart to who does not see it; `legend` is nodes for its foot.
 */
export function bars(id, items, label, ...legend) {
  const step = WIDTH / items.length;
  const sum = (item) => item.parts.reduce((n, [, value]) => n + Math.max(0, value), 0);
  const top = Math.max(...items.map(sum)) || 1;
  const line = h('p', { class: 'chart-said', role: 'status', 'aria-live': 'polite' });
  const hits = new Map();
  const pick = (item) => {
    for (const [key, hit] of hits) hit.setAttribute('class', key === item.key ? 'bar-hit picked' : 'bar-hit');
    show(line, item.said);
  };
  const drawn = items.flatMap((item, i) => {
    const hit = svg('rect', { class: 'bar-hit', x: i * step, y: 0, width: step, height: HEIGHT - FOOT + 4, onclick: () => { pressed.set(id, item.key); pick(item); } }, svg('title', {}, item.said));
    hits.set(item.key, hit);
    let y = HEIGHT - FOOT;
    const stack = item.parts.map(([kind, value]) => {
      const size = (value / top) * (HEIGHT - FOOT - 6);
      if (size > 0) y -= size;
      return size > 0 && svg('rect', { class: `bar ${kind}`, x: i * step + 2, y, width: step - 4, height: size });
    });
    const last = i > items.length - 3;
    const none = item.none && svg('rect', { class: 'bar bar-none', x: i * step + 2, y: HEIGHT - FOOT - 3, width: step - 4, height: 3 });
    return [hit, none, ...stack, item.mark && svg('text', { class: 'axis', x: last ? WIDTH : i * step + step / 2, y: HEIGHT - 5, 'text-anchor': last ? 'end' : i < 2 ? 'start' : 'middle' }, item.mark)];
  });
  pick(items.find((item) => item.key === pressed.get(id)) ?? items.at(-1));
  return h('figure', { class: 'trend' }, svg('svg', { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: 'img', 'aria-label': label }, drawn), line,
    h('figcaption', { class: 'hint' }, '點長條看那一格的數字。', legend));
}
