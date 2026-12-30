// The page itself, once main.js knows that all of it is of one build.
import { startShell } from './shell.js';

export const BUILD = '';                                      // (main.js)

/** The list; null: there is none. Throws when it cannot be read, which is not the same as a scene that is not in it. */
async function readList() {
  const response = await fetch('scenes.json', { cache: 'no-cache', credentials: 'omit', redirect: 'error' });
  if (response.ok) return response.json();
  if (response.status === 404) return null;
  throw new Error(`scenes.json: ${response.status}`);
}

export async function start() {
  let list = null;
  let unread = false;
  try { list = await readList(); } catch { unread = true; }
  const shell = startShell(list, { unread, readList });
  document.getElementById('boot')?.remove();
  return shell;
}
