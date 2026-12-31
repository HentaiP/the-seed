// The weather of the zone, from the server to a scene that follows it as kit/scene-weather.js does.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { followWeather } from '../kit/scene-weather.js';
import { playApi } from '../../web/tests/play-api.js';
import { open, pass, read } from './page.js';

const STATES = { clear: 'fine', cold_fog: 'fog', sudden_storm: 'storm' };
function sky() {
  const did = [];
  return { did, weather: followWeather({ states: STATES, show: (s) => did.push(s), own: () => did.push('own') }) };
}

test('the server’s weather is shown once for each change; none, or one the scene has no state for, and its own goes on', () => {
  const { did, weather } = sky();
  weather.told(null); assert.deepEqual([did, weather.led], [[], false]);                 // it never was another's
  weather.told('cold_fog'); weather.told('cold_fog'); assert.deepEqual([did, weather.led], [['fog'], true]);
  weather.told('sudden_storm'); weather.told('acid_rain'); weather.told('toString'); weather.told(null);
  assert.deepEqual([did, weather.led], [['fog', 'storm', 'own'], false]);
  weather.told('clear'); assert.deepEqual(did.at(-1), 'fine');
});

test('through the shell: told when the player is there, again when it changes, and none once nobody is signed in', async () => {
  const api = playApi({ ids: true });
  api.hours['z-1'] = { period: 'night', weather: 'cold_fog' };
  const p = await open({ api }); const { did, weather } = sky();
  const follow = () => { for (const [, id] of p.sceneSaid('time')) weather.told(id); p.said.length = 0; };
  await p.door(); follow(); assert.deepEqual(did, ['fog']);
  api.hours['z-1'] = { period: 'night', weather: 'sudden_storm' };
  await p.shell.bridge.connect(); await pass(120); follow(); assert.deepEqual(did, ['fog', 'storm']);
  api.hours['z-1'] = { period: 'night', weather: '暴風雨' };                               // a name that is no id: no text goes to a scene
  await p.shell.bridge.connect(); await pass(120); assert.deepEqual(p.sceneSaid('time').at(-1), ['night', null]); follow();
  api.signOut(); await p.shell.bridge.connect(); await pass(120); assert.deepEqual(p.sceneSaid('time').at(-1), [null, null]); follow();
  assert.deepEqual(did, ['fog', 'storm', 'own']);
});

test('it can be copied into any scene: no import, and the port hands over what it needs', () => {
  assert.doesNotMatch(read('../kit/scene-weather.js'), /^\s*import /m);
  assert.match(read('../kit/scene-port.js'), /onTime\(data\.phase \?\? null, data\.weather \?\? null, /);
});
