import { test } from 'node:test';
import assert from 'node:assert/strict';
import { cleanSuggestions, readBag, readOpening, readPassages, readTrade, readTravel, currentSuggestions, flagLabels, storyText, withTurnState, SUGGESTION_MAX_CHARS }
  from '../src/guidance.js';
import { tradeText } from '../src/strings.js';

test('a bag: only whole counts that are not negative, and names as one line; null where the server keeps none', () => {
  assert.deepEqual(readBag({ money: 5, currency: '枚', items: [{ name: '燈\n油', count: 2, unit: '瓶', about: '' }, { name: '繩', count: 0 }, { name: '', count: 1 }, { name: '珠', count: '3' }, null] }),
    { money: 5, currency: '枚', items: [{ name: '燈 油', count: 2, unit: '瓶', about: '' }] });
  for (const raw of [undefined, null, [], {}, { money: -1 }, { money: 1.5 }, { money: '9' }, { money: 1e300 }]) assert.equal(readBag(raw), null);
  assert.deepEqual([{ trade: { gave: '5 枚', got: '' } }, { trade: { gave: '', got: '' } }, null, { trade: { gave: 5 } }, { no_trade: true }, { no_trade: 'yes' }, { made_up: '麵包 2 條' }, { made_up: '麵包 2 條', trade: { gave: '', got: '燈 1 盞' } }, { trade: { gave: '', got: '', left: '繩\n1 捆' } }].map(readTrade),
    [{ gave: '5 枚', got: '' }, null, null, null, { none: true }, null, { madeUp: '麵包 2 條' }, { gave: '', got: '燈 1 盞', madeUp: '麵包 2 條' }, { gave: '', got: '', left: '繩 1 捆' }]);
  assert.deepEqual([{ gave: '', got: '', left: '繩 1 捆' }, { gave: '', got: '5 枚', left: '繩 1 捆' }, { gave: '', got: '', left: '繩 1 捆', madeUp: '麵包 2 條' }].map(tradeText),
    ['背包已滿，未拿到 繩 1 捆。', '拿到 5 枚。背包已滿，未拿到 繩 1 捆。', '已補發任務用品：麵包 2 條。背包已滿，未拿到 繩 1 捆。']);
});

test('suggestions: at most 5 distinct one-line strings of at most 40 characters', () => {
  assert.deepEqual(cleanSuggestions(['向老樂師打聽笛子', '看看四周', '離開廣場']), ['向老樂師打聽笛子', '看看四周', '離開廣場']);
  assert.deepEqual(cleanSuggestions(['a', 'b', 'c', 'd', 'e', 'f']), ['a', 'b', 'c', 'd', 'e']);
  assert.deepEqual(cleanSuggestions(['  看看\n四周  ', '看看 四周']), ['看看 四周'], 'white space folded, repeats dropped');
  const long = '字'.repeat(SUGGESTION_MAX_CHARS);
  assert.deepEqual(cleanSuggestions([long, `${long}字`]), [long], '41 characters is dropped, not cut');
  assert.deepEqual(cleanSuggestions(['𠀀'.repeat(40)]), ['𠀀'.repeat(40)], 'counted in code points');
  assert.deepEqual(cleanSuggestions(['', '   ', null, 3, { text: 'x' }, ['y'], 'ok']), ['ok']);
  assert.deepEqual(cleanSuggestions(['a\u0007b', 'a\u2028b', 'fine']), ['a b', 'fine'], 'a control character drops the item; a line separator is white space');
  assert.deepEqual(cleanSuggestions('看看'), []);
  assert.deepEqual(cleanSuggestions(undefined), []);
  assert.deepEqual(cleanSuggestions(['<img src=x onerror=alert(1)>']), ['<img src=x onerror=alert(1)>'], 'kept as text');
});

test('opening: zone name, intro, quest titles and suggestions; null when absent or empty', () => {
  const o = readOpening({ zone_name: '起始廣場', intro: '晨霧散去。\r\n鐘樓敲了七下。', quests: ['熟悉這個世界', { title: '找到老樂師' }, '', '熟悉這個世界'],
    suggestions: ['看看四周', '向守門人問路'] });
  assert.deepEqual(o, { zoneName: '起始廣場', intro: '晨霧散去。\n鐘樓敲了七下。', quests: ['熟悉這個世界', '找到老樂師'],
    suggestions: ['看看四周', '向守門人問路'] });
  assert.equal(readOpening(null), null);
  assert.equal(readOpening(undefined), null);
  assert.equal(readOpening([]), null);
  assert.equal(readOpening({}), null);
  assert.equal(readOpening({ zone_name: '', intro: '  ', quests: [], suggestions: [] }), null);
  assert.deepEqual(readOpening({ zone_name: 'Z' }), { zoneName: 'Z', intro: '', quests: [], suggestions: [] });
  assert.equal(readOpening({ zone_name: 'Z', quests: ['1', '2', '3', '4', '5', '6'] }).quests.length, 5);
  const intro = readOpening({ zone_name: 'Z', intro: '字'.repeat(700) }).intro;
  assert.equal(Array.from(intro).length, 601, '600 characters and an ellipsis');
});

test('travel: destinations with zone ids, names and visited; the current zone and repeats left out', () => {
  const t = readTravel({ current: 'zone-002', destinations: [
    { zone_id: 'zone-001', name: '起始廣場', visited: true },
    { zone_id: 'zone-002', name: '北門外的小徑', visited: true },
    { zone_id: 'zone-004', name: '', visited: false, direct: true },
    { zone_id: 'zone-001', name: 'again', visited: true },
    { name: 'no id' }, null, 'zone-009'] });
  assert.deepEqual(t, { current: 'zone-002', destinations: [
    { zoneId: 'zone-001', name: '起始廣場', visited: true, direct: false },
    { zoneId: 'zone-004', name: 'zone-004', visited: false, direct: true }] });
  assert.deepEqual(readTravel({ destinations: [{ zone_id: 'a', near: true }, { zone_id: 'b', near: 'yes' }] }).destinations.map((d) => 'near' in d), [true, false]);
  assert.equal(readTravel(undefined), null, 'a server without travel');
  assert.equal(readTravel({ current: 'z' }), null);
  assert.deepEqual(readTravel({ current: 'z', destinations: [] }), { current: 'z', destinations: [] });
  assert.equal(readTravel({ destinations: [{ zone_id: 'a', visited: 'yes' }] }).destinations[0].visited, false);
});

test('current suggestions: the opening while there is one, else the newest committed turn', () => {
  const opening = readOpening({ zone_name: 'Z', suggestions: ['開場建議'] });
  const turns = [{ status: 'voided', suggestions: ['x'] }, { status: 'committed', suggestions: ['上一回合的建議'] },
    { status: 'committed', suggestions: ['更早的'] }];
  assert.deepEqual(currentSuggestions(opening, turns), ['開場建議']);
  assert.deepEqual(currentSuggestions(readOpening({ zone_name: 'Z' }), turns), [], 'a new zone: old suggestions do not fit');
  assert.deepEqual(currentSuggestions(null, turns), ['上一回合的建議'], 'a voided turn changed nothing');
  assert.deepEqual(currentSuggestions(null, [{ status: 'committed' }]), []);
  assert.deepEqual(currentSuggestions(null, []), []);
});

test('flags: {id, zone} items by id; one id in two zones is two labels with the zone; older shapes by their id', () => {
  assert.deepEqual(flagLabels([{ id: 'met_old_musician', zone: 'zone-021' }]), ['met_old_musician']);
  assert.deepEqual(flagLabels([{ id: 'lantern_lit', zone: 'zone-a' }, { id: 'lantern_lit', zone: 'zone-b' }, { id: 'x', zone: 'zone-b' }]),
    ['lantern_lit（zone-a）', 'lantern_lit（zone-b）', 'x']);
  assert.deepEqual(flagLabels([{ id: 'old_shape' }, 'plain', { zone: 'zone-a' }, null, 3]), ['old_shape', 'plain']);
  assert.deepEqual(flagLabels(undefined), []);
});

test('a committed state older than /me (a travel came in between) leaves the newer location', () => {
  const me = { state_version: 7, location: { zone: 'zone-b' }, flags: [] };
  assert.equal(withTurnState(me, { state_version: 6, location: { zone: 'zone-a' } }), me);
  assert.deepEqual(withTurnState(me, { state_version: 8, location: { zone: 'zone-b' }, flags: [{ id: 'f', zone: 'zone-b' }] }).flags,
    [{ id: 'f', zone: 'zone-b' }]);
  assert.equal(withTurnState({ location: {} }, { state_version: 1, location: { zone: 'z' } }).location.zone, 'z');
  assert.equal(withTurnState(null, { state_version: 1 }), null);
});

test('narration: the closing paragraph of offered actions is cut (the buttons show it), nothing else', async () => {
  const { narrationBody } = await import('../src/guidance.js');
  const body = '你推開門。\n\n莫琳・海特：「按日計。」';
  assert.equal(narrationBody(`${body}\n\n你可以：先走流程／直接問他`), body);
  assert.equal(narrationBody(body), body, 'no offered actions: as it is');
  assert.equal(narrationBody(`${body}\n\n你可以：先走流程\n\n後記`), `${body}\n\n你可以：先走流程\n\n後記`, 'only a last paragraph is cut');
  assert.equal(narrationBody('「你可以：走吧」他說。'), '「你可以：走吧」他說。', 'the words inside a paragraph are not a heading');
  assert.equal(narrationBody(`${body}\n\n你可以：先`), body, 'while it streams in, too');
  assert.equal(narrationBody(undefined), '');
});

test('passages: read whole or not at all; a kind not known is narration; the story is put together from them', () => {
  const told = [{ kind: 'narration', text: '風停了。\n\n他抬起頭。' }, { kind: 'line', name: ' 守門人 ', text: '門還開著。' }, { kind: 'song', text: '啦啦' }];
  assert.deepEqual(readPassages(told), [{ kind: 'narration', text: '風停了。\n\n他抬起頭。' }, { kind: 'line', name: '守門人', text: '門還開著。' },
    { kind: 'narration', text: '啦啦' }]);
  assert.equal(storyText('（全文）', readPassages(told)), '風停了。\n\n他抬起頭。\n\n守門人：「門還開著。」\n\n啦啦');
  assert.deepEqual(readPassages([]), []);
  for (const bad of [null, undefined, 'x', {}, [null], [{ kind: 'narration' }], [{ kind: 'line', text: '誰說的？' }], [told[0], { kind: 'line', name: ' ', text: 'x' }]]) {
    assert.equal(readPassages(bad), null, JSON.stringify(bad));
  }
  assert.equal(storyText('守門人：「門還開著。」\n\n你可以：離開', null), '守門人：「門還開著。」\n\n你可以：離開', 'it may be the story\'s own');
});
