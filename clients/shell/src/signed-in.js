// Where a sign-in in its own window ends (sign-in.js): tell the page that waits, and go. Did it come to nothing, why.
import { CHANNEL, MARK, whyNot } from './sign-in.js';

const code = new URLSearchParams(window.location.search).get('login_error');

// This window began as a copy of the page that opened it, also of what that keeps for itself; and it is marked for one sign-in
try {
  const { sessionStorage: own } = window;
  for (const key of Array.from({ length: own.length }, (_, i) => own.key(i))) if (key.startsWith('seed.shell.') || key === MARK) own.removeItem(key);
} catch { /* no storage */ }
try { const line = new BroadcastChannel(CHANNEL); line.postMessage('done'); line.close(); } catch { /* that page asks when it is looked at */ }
if (code === null) window.close();                             // (a browser may leave it open)
const done = document.getElementById('done');
if (code !== null) done.textContent = `${whyNot(code)}關閉此頁，回到遊戲。`;
done.hidden = false;
