// The console's API. A write carries the CSRF token of this session; one refused for a token of before a restart
// gets a new token, and the person presses again (nothing is sent twice by itself).

export class ApiError extends Error {
  constructor(status, code) { super(code); this.status = status; this.code = code; }
}

let csrf = '';

async function call(method, path, body) {
  let answer;
  try {
    answer = await fetch(path, {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      redirect: 'error',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json', 'X-GM-CSRF': csrf },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, 'network');
  }
  let value = null;
  try { value = await answer.json(); } catch { /* a refusal says nothing; an answer cut short is no answer */ }
  if (!answer.ok) {
    if (method === 'POST' && value?.error === 'csrf') {
      try { await session(); } catch { throw new ApiError(answer.status, 'refresh_failed'); }
    }
    throw new ApiError(answer.status, value?.error || (answer.status === 403 ? 'refused' : 'network'));
  }
  if (value === null) throw new ApiError(answer.status, 'network');
  return value;
}

export const get = (path) => call('GET', path);
export const post = (path, body) => call('POST', path, body);

export async function session() {
  const value = await get('/api/session');
  if (typeof value.csrf !== 'string' || !value.csrf) throw new ApiError(0, 'refresh_failed');
  csrf = value.csrf;
  return value;
}
