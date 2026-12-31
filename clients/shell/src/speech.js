// A character's line, said aloud. It is private to the player: only a voice that is on this device (`localService`) may
// read it, never one that sends the text to a service. Without one there are short tones, as many as the line is long.
// Lines are said one after another: whoever asks for the next waits for `done` of the one before.

const KEY = 'seed.voice';
const TONE_MS = 85;

export function createSpeech({ synth = globalThis.speechSynthesis ?? null, storage = null, tone = playTone } = {}) {
  let enabled = true;
  synth?.getVoices();                                         // the first time a browser may have none yet: asked for in time
  try { enabled = storage?.getItem(KEY) !== '0'; } catch { /* storage blocked */ }

  function voiceFor(prefer) {
    const local = (synth?.getVoices() ?? []).filter((v) => v.localService === true && /^(zh|cmn)([-_]|$)/i.test(v.lang));
    const taiwan = local.filter((v) => /TW|Hant/i.test(v.lang));
    for (const from of [taiwan, local]) for (const name of prefer) {
      const v = from.find((x) => x.name.includes(name));
      if (v) return v;
    }
    return taiwan[0] ?? local[0] ?? null;
  }
  let ending = null;                                          // of the line now: done() and the timer behind it
  function finish() {
    if (!ending) return;
    const { done, timer, silence } = ending;
    ending = null;
    clearTimeout(timer);
    if (typeof silence === 'function') silence();
    done();
  }
  /** Say nothing more. What waits for the line now hears that it is over. */
  function stop() { synth?.cancel(); finish(); }
  return {
    /** `done()` is called once: the line was heard, cannot be heard, or was stopped. */
    say(text, { pitch = 1, rate = 1, prefer = [], tone: base = 300 } = {}, done = () => {}) {
      finish();
      if (!enabled) { done(); return 'off'; }
      const voice = voiceFor(prefer);
      const long = [...text].length;
      if (!voice) {
        const n = Math.max(2, Math.min(14, Math.round(long / 2)));
        const silence = tone(base, n);
        ending = { done, silence, timer: setTimeout(finish, n * TONE_MS) };
        return 'tones';
      }
      const u = new SpeechSynthesisUtterance(text);
      Object.assign(u, { voice, lang: voice.lang, pitch, rate, volume: 0.9 });
      const mine = ending = { done, timer: setTimeout(() => { if (ending === mine) finish(); }, 3000 + (long * 500) / rate) };   // an engine that never says it is over
      u.onend = u.onerror = () => { if (ending === mine) finish(); };
      synth.speak(u);
      return voice.name;
    },
    stop,
    get enabled() { return enabled; },
    toggle() {
      enabled = !enabled;
      try { storage?.setItem(KEY, enabled ? '1' : '0'); } catch { /* storage blocked */ }
      if (!enabled) stop();
      return enabled;
    },
  };
}

let audio = null;
function playTone(base, n) {
  try { audio ??= new AudioContext(); audio.resume(); } catch { return; }
  const tones = [];
  for (let i = 0; i < n; i += 1) {
    const [osc, gain] = [audio.createOscillator(), audio.createGain()];
    const at = audio.currentTime + (i * TONE_MS) / 1000;
    osc.type = 'triangle';
    osc.frequency.setValueAtTime(base * (0.9 + 0.25 * Math.random()) * (i === n - 1 ? 0.82 : 1), at);
    gain.gain.setValueAtTime(0.05, at);
    gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.07);
    osc.connect(gain).connect(audio.destination);
    osc.start(at);
    osc.stop(at + 0.08);
    tones.push(osc);
  }
  return () => { for (const osc of tones) osc.stop(); };
}
