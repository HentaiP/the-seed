// For a scene in The Seed's shell: the weather of the zone in the place of your own, as long as the server says one. What
// people in the story say of the weather is what the server says, so the picture has to show that one. Copy it, or only
// see how it is done; it asks for nothing but what `onTime` of scene-port.js gives.
//
//   const weather = followWeather({
//     states: { clear: 'fine', cold_fog: 'fog', sudden_storm: 'storm' },        // a weather id of the zone → your own state
//     show(state) { sky.fadeTo(state, 8); },                                    // there now: go there, however you like
//     own() { schedule.goOn(); },                                               // the server says none, or one you have no
//   });                                                                         //   state for: yours is right again
//   const shell = connectShell({ …, onTime(phase, id) { sky.setHour(phase); weather.told(id); } });
//
//   if (!weather.led) sky.fadeTo(schedule.next());                              // your own schedule, and what the player
//                                                                               //   chooses, only while the server says none
//
// It is told at once when the player is there and signed in, and then within about a minute of a change. Nobody says it
// beforehand: signs that come before a storm are the way into it (`show`), short, not a reason to wait with it.
//
// SPDX-License-Identifier: MIT
export function followWeather({ states, show, own = () => {} }) {
  let now = null;
  return {
    /** What `onTime` said: an id, or null. The same again changes nothing. */
    told(id) {
      const next = typeof id === 'string' && Object.hasOwn(states, id) ? states[id] : null;
      if (next === now) return;
      now = next;
      if (next === null) own(); else show(next);
    },
    /** Whether the weather is the server's now. */
    get led() { return now !== null; },
  };
}
