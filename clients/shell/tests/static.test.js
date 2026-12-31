// Rules over the source of the shell: it stays the one page that a scene cannot reach into.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { ALLOW, SANDBOX } from '../src/scene-frame.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (f) => readFileSync(join(root, f), 'utf8');
const list = (d) => readdirSync(join(root, d)).filter((f) => /\.(js|py|html)$/.test(f)).map((f) => join(d, f));
const src = list('src');
const code = (f) => read(f).replace(/^\s*(\/\/|\*|\/\*).*$/gm, '');

test('src parses no HTML, loads nothing from elsewhere, and writes to no other page', () => {
  for (const f of [...src, 'kit/scene-port.js']) {
    for (const bad of [/innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser/, /\beval\(|new Function/, /https?:\/\/[a-z]/, /indexedDB|document\.cookie/]) {
      assert.doesNotMatch(code(f), bad, f);
    }
  }
  const storing = src.filter((f) => /localStorage|sessionStorage/.test(code(f)));
  assert.deepEqual(storing, ['main.js', 'shell.js', 'sign-in.js', 'signed-in.js'].map((f) => join('src', f)));       // (main.js: that it loaded the page again; sign-in.js: a mark in the other window; signed-in.js: that window forgets what it was made a copy of) two switches (the voice, the first explanation), and what is unsent while the page is left to sign in
  const said = src.filter((f) => /postMessage\(/.test(code(f)));
  assert.deepEqual(said, [join('src', 'scene-frame.js'), join('src', 'signed-in.js')]);    // one place writes to the scene: hello, and what tell() and ask() are given. The other says 'done' to our own pages
  assert.match(code('src/signed-in.js'), /postMessage\('done'\)/);
  assert.match(code('kit/scene-port.js'), /window\.parent\.postMessage\([^;]*, origin\);/);
  assert.doesNotMatch(code('kit/scene-port.js'), /localStorage|^import /m);
});

test('the page: strict policy, nothing inline, no debug object', () => {
  for (const name of ['index.html', 'signed-in.html']) {
  const html = read(name);
  const policy = html.match(/Content-Security-Policy" content="([^"]+)"/)[1];
  assert.match(policy, /default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self';.*form-action 'none'; base-uri 'none'/);
  assert.doesNotMatch(policy, /unsafe|blob:|data:|\*(?!["';\s])|frame-src[^;]* \*/);
  assert.doesNotMatch(html, /<script(?![^>]*\bsrc=)|<style|\sstyle=|\son[a-z]+=/i);
  assert.doesNotMatch(html, /type="password"|autocomplete="(?:current|new)-password"/);
  }
  for (const f of src) assert.doesNotMatch(code(f), /(window|globalThis)\.[A-Za-z_]+ = /, f);
});

test('the frame gets no way out: not the top, no pop-up, no form, no download; and two features', () => {
  assert.equal(SANDBOX, 'allow-scripts allow-pointer-lock');
  assert.equal(ALLOW, "autoplay; gamepad; picture-in-picture 'none'");
});

test('the policies written in the README are those of the development server and of the tool', () => {
  const serve = readFileSync(join(root, '../bridge3d/dev/serve.py'), 'utf8');
  const said = (name) => [...serve.match(new RegExp(`${name} = \\(([\\s\\S]*?)\\)\\n`))[1].matchAll(/"([^"]*)"/g)].map((m) => m[1]).join('');
  const readme = read('README.md');
  assert.ok(readme.includes(said('SCENE_CSP').replace("connect-src 'self'", "connect-src 'self' https://〈場景站〉/…/")));
  assert.ok(readme.includes(said('SHELL_CSP').replace('{scenes}', 'https://〈場景站〉/〈版本〉/')));
});

test('nothing in it that a phone of 2022 cannot even read: one such mark, and none of the page is there', () => {
  // A look behind in a pattern is an error of the whole file before Safari 16.4 (March 2023)
  for (const dir of ['src', 'kit', '../bridge3d/src', '../web/src']) for (const f of readdirSync(join(root, dir))) if (f.endsWith('.js')) assert.doesNotMatch(read(`${dir}/${f}`), /\(\?<[=!]/, `${dir}/${f}`);
});

test('no world, floor or model names, no private hosts or paths', () => {
  const names = ['SA' + 'O', 'Ain' + 'crad', 'floor' + '-0', '/ho' + 'me/', 'clau' + 'de', 'gp' + 't-', 'gem' + 'ini'];
  for (const f of [...src, ...list('kit'), ...list('tests'), ...list('tests/server'), ...list('tools'), ...list('dev/hostile'), 'README.md', 'index.html', 'signed-in.html', 'shell.css', 'window.css', 'fonts.css', 'scenes.example.json']) {
    for (const n of names) assert.ok(!read(f).toLowerCase().includes(n.toLowerCase()), `${f}: ${n}`);
  }
});
