// Signing in happens in a window of its own: the page with the scene, and what the player was about to say, stays. That
// window ends on signed-in.html, which says so to the pages of this site and closes. What it says is only a reason to ask
// the server; who is signed in is what the server answers.
//
// Where a browser opens no window (`window.open` gives null) the page itself is left, after `leave()` kept what it can.

export const CHANNEL = 'seed-signin';
/** In the storage of that window alone: where it ends without a sign-in, the text client sends it on to signed-in.html (web/src/app.js). */
export const MARK = 'seed.signin.window';
const WHY = { denied: '登入已取消。', state_invalid: '登入逾時。', not_member: '尚未加入指定的 Discord 伺服器。', unavailable: '登入服務暫時無法使用。', expired: '登入已過期或已登出，請重新登入。' };
/** Why a sign-in came to nothing: `login_error` in the address of the page it ended on. */
export const whyNot = (code) => (Object.hasOwn(WHY, code) ? WHY[code] : '登入失敗。');
const WINDOW = 'popup,width=480,height=760';
const random = () => (globalThis.crypto?.randomUUID ? crypto.randomUUID() : [...crypto.getRandomValues(new Uint32Array(4))].map((n) => n.toString(36)).join(''));

/**
 * `url()`: where to sign in, ending on signed-in.html; `urlHere()`: the same, ending on this page, or null when the server
 * may not end there. `leave()`: whether this page can be left now, or in how many milliseconds (something is said first; `again()` just before it goes: whether it still does, else `stays()`). `back()`: somebody may be signed in. press() has to be
 * called in the click itself; it gives 'window', 'here' or 'stay'.
 */
export function createSignIn({ url, urlHere = () => null, leave = () => true, again = () => true, stays = () => {}, back, signal, open = (...a) => window.open(...a), go = (to) => window.location.assign(to),
  channel = (name) => new BroadcastChannel(name) }) {
  let line = null;
  const name = `seed-signin-${random()}`;                     // (a frame of the scene could have a name it knows, and be opened in its place)
  try {
    line = channel(CHANNEL);
    line.onmessage = () => { if (!signal.aborted) back(); };
    signal.addEventListener('abort', () => line.close(), { once: true });
  } catch { /* none here: the page asks again when it is looked at */ }
  return {
    press() {
      let w = null;
      // First an empty one, and its way back to this page cut: what is opened there could else send this page elsewhere
      try { w = open('', name, WINDOW); if (w && (w === window || w.top !== w)) w = null; } catch { /* blocked */ }
      if (w) {
        try { w.sessionStorage.setItem(MARK, '1'); } catch { /* not kept, or already elsewhere (then it was set before) */ }
        try { w.opener = null; } catch { /* the window of an earlier press, already elsewhere */ }
        w.location.href = new URL(url(), window.location.href).href;
        w.focus?.();
        return 'window';
      }
      const left = leave();
      if (!left) return 'stay';
      const to = urlHere() ?? url();
      if (left === true) go(to); else setTimeout(() => { if (signal.aborted) return; if (again()) go(to); else stays(); }, left);
      return 'here';
    },
  };
}
