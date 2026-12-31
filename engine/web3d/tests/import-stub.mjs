import { readFile } from 'node:fs/promises';

// Exercise the browser modules without downloading Three.js.
export async function importWithThreeStub(name) {
  const source = await readFile(new URL('../' + name, import.meta.url), 'utf8');
  const stub = new URL('./three-stub.mjs', import.meta.url);
  return import('data:text/javascript,' + encodeURIComponent(source.replace(/from 'three[^']*'/g, "from '" + stub + "'")));
}
