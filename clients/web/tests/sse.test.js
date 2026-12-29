import { test } from 'node:test';
import assert from 'node:assert/strict';
import { SseParser, readSse, parseEventData } from '../src/sse.js';

function parseAll(text) {
  const p = new SseParser();
  return [...p.feed(text), ...p.end()];
}

test('basic events with event, data and id', () => {
  const events = parseAll('event: queued\nid: 1\ndata: {"position": 2}\n\nevent: started\nid: 2\ndata: {}\n\n');
  assert.deepEqual(events, [
    { event: 'queued', data: '{"position": 2}', id: '1' },
    { event: 'started', data: '{}', id: '2' },
  ]);
  assert.deepEqual(parseEventData(events[0]), { position: 2 });
});

test('default event type is message; multi-line data is joined with LF', () => {
  assert.deepEqual(parseAll('data: a\ndata: b\ndata:\n\n'), [{ event: 'message', data: 'a\nb\n', id: '' }]);
});

test('only one leading space is stripped from a value; a line with no colon is a field with empty value', () => {
  assert.deepEqual(parseAll('data:  two spaces\n\n'), [{ event: 'message', data: ' two spaces', id: '' }]);
  assert.deepEqual(parseAll('data\n\n'), [{ event: 'message', data: '', id: '' }]);
});

test('CRLF, CR and LF line endings are all accepted', () => {
  const want = [{ event: 'narration', data: 'x', id: '7' }];
  assert.deepEqual(parseAll('event: narration\r\nid: 7\r\ndata: x\r\n\r\n'), want);
  assert.deepEqual(parseAll('event: narration\rid: 7\rdata: x\r\r'), want);
  assert.deepEqual(parseAll('event: narration\nid: 7\ndata: x\n\n'), want);
});

test('the result does not depend on how the stream is cut into chunks', () => {
  const text = '﻿: ping\r\nevent: narration\r\nid: 3\r\ndata: {"segment":0,"text":"老樂師\\n放下琴弓"}\r\n\r\n'
    + 'event: committed\rid: 4\rdata: {"narration":"x"}\r\r: ping\n\n';
  const whole = parseAll(text);
  assert.equal(whole.length, 2);
  for (let size = 1; size <= 7; size += 1) {
    const p = new SseParser();
    const got = [];
    for (let i = 0; i < text.length; i += size) got.push(...p.feed(text.slice(i, i + size)));
    got.push(...p.end());
    assert.deepEqual(got, whole, `chunk size ${size}`);
  }
  // Every two-way split, including between CR and LF.
  for (let cut = 0; cut <= text.length; cut += 1) {
    const p = new SseParser();
    const got = [...p.feed(text.slice(0, cut)), ...p.feed(text.slice(cut)), ...p.end()];
    assert.deepEqual(got, whole, `cut at ${cut}`);
  }
});

test('a lone CR at a chunk end followed by an LF-only chunk is one line break, not two', () => {
  const p = new SseParser();
  const got = [...p.feed('data: a\r'), ...p.feed('\n'), ...p.feed('\n')];
  assert.deepEqual(got, [{ event: 'message', data: 'a', id: '' }]);
});

test('a BOM is skipped only at the very start', () => {
  assert.deepEqual(parseAll('﻿data: x\n\n'), [{ event: 'message', data: 'x', id: '' }]);
  const p = new SseParser();
  p.feed('data: a\n\n');
  assert.deepEqual(p.feed('data: ﻿b\n\n'), [{ event: 'message', data: '﻿b', id: '' }]);
});

test('comments are reported to onComment and produce no event', () => {
  const comments = [];
  const p = new SseParser({ onComment: (c) => comments.push(c) });
  assert.deepEqual(p.feed(': ping\n\n:raw\n'), []);
  assert.deepEqual(comments, ['ping', 'raw']);
});

test('the last event id persists across events and ignores values with NUL', () => {
  const events = parseAll('id: 5\ndata: a\n\ndata: b\n\nid: 6\u0000\ndata: c\n\n');
  assert.deepEqual(events.map((e) => e.id), ['5', '5', '5']);
});

test('retry is parsed only when all digits; unknown fields are ignored', () => {
  const p = new SseParser();
  p.feed('retry: 3000\nfoo: bar\ndata: x\n\n');
  assert.equal(p.retry, 3000);
  p.feed('retry: 1e3\n\n');
  assert.equal(p.retry, 3000);
});

test('a block without data dispatches nothing and resets the event type', () => {
  assert.deepEqual(parseAll('event: queued\n\ndata: x\n\n'), [{ event: 'message', data: 'x', id: '' }]);
});

test('an unterminated event at the end of the stream is discarded', () => {
  assert.deepEqual(parseAll('data: complete\n\ndata: half'), [{ event: 'message', data: 'complete', id: '' }]);
});

test('parseEventData returns null for non-objects and bad JSON', () => {
  assert.equal(parseEventData({ data: 'nope' }), null);
  assert.equal(parseEventData({ data: '3' }), null);
  assert.equal(parseEventData({ data: 'null' }), null);
});

function byteStream(chunks) {
  return new ReadableStream({
    start(controller) {
      for (const c of chunks) controller.enqueue(c);
      controller.close();
    },
  });
}

test('readSse decodes UTF-8 split inside a character and delivers events in order', async () => {
  const bytes = new TextEncoder().encode('event: narration\nid: 1\ndata: {"segment":0,"text":"笛子"}\n\n: ping\n\n');
  const chunks = [];
  for (let i = 0; i < bytes.length; i += 3) chunks.push(bytes.slice(i, i + 3));   // splits every CJK character
  const got = [];
  const comments = [];
  await readSse(new Response(byteStream(chunks)), { onEvent: (e) => got.push(e), onComment: (c) => comments.push(c) });
  assert.equal(got.length, 1);
  assert.deepEqual(parseEventData(got[0]), { segment: 0, text: '笛子' });
  assert.deepEqual(comments, ['ping']);
});

test('readSse rejects when the body errors (a dropped connection)', async () => {
  const body = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode('data: a\n\n'));
      controller.error(new TypeError('network'));
    },
  });
  const got = [];
  await assert.rejects(readSse(new Response(body), { onEvent: (e) => got.push(e) }), TypeError);
});

test('readSse stops with AbortError when the signal aborts', async () => {
  const controller = new AbortController();
  let push;
  const body = new ReadableStream({ start(c) { push = c; } });
  const done = readSse(new Response(body), { signal: controller.signal, onEvent: () => {} });
  push.enqueue(new TextEncoder().encode('data: a\n\n'));
  controller.abort();
  await assert.rejects(done, (e) => e.name === 'AbortError');
});

test('a partial line and the data of one event are bounded; an overflowing retry is ignored', () => {
  const p = new SseParser();
  p.feed('retry: 2000\nretry: ' + '9'.repeat(400) + '\n');
  assert.equal(p.retry, 2000);
  const chunk = 'x'.repeat(65536);
  for (const text of [chunk, 'data:' + chunk + '\n']) {
    const parser = new SseParser();
    assert.throws(() => { for (let i = 0; i < 65; i++) parser.feed(text); }, RangeError);
  }
});

test('abort after enqueue or during dispatch stops even the rest of that chunk', async () => {
  for (const early of [false, true]) {
    const abort = new AbortController(), seen = [];
    let input;
    const body = new ReadableStream({ start(c) { input = c; } });
    const reading = readSse({ body }, { signal: abort.signal, onEvent(ev) { seen.push(ev.data); abort.abort(); } });
    input.enqueue(new TextEncoder().encode('data: first\n\ndata: second\n\n'));
    if (early) abort.abort();
    await assert.rejects(reading, { name: 'AbortError' });
    assert.deepEqual(seen, early ? [] : ['first']);
  }
});
