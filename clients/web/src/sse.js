// Server-Sent Events parsing (the WHATWG "event stream interpretation"), used over fetch() instead of EventSource
// so the client controls Accept and Last-Event-ID, sees HTTP error bodies (§2.9), and does not auto-reconnect
// after a terminal event. Pure and incremental: feed it decoded text in chunks of any size.

const MAX_TEXT = 4 * 1024 * 1024;       // UTF-16 units per line and per event data block

export class SseParser {
  /**
   * @param {{ onComment?: (text: string) => void }} [options]
   */
  constructor(options = {}) {
    this.onComment = options.onComment || null;
    this.buffer = '';
    this.skipLeadingLF = false;   // the previous chunk ended in CR; a following LF belongs to the same line break
    this.sawFirstChunk = false;
    this.data = [];
    this.dataSize = 0;
    this.eventType = '';
    this.lastEventId = '';
    this.retry = null;
  }

  /** Feed decoded text; returns the events completed by it, in order. */
  feed(text) {
    let chunk = String(text);
    if (!this.sawFirstChunk && chunk.length) {
      this.sawFirstChunk = true;
      if (chunk.charCodeAt(0) === 0xFEFF) chunk = chunk.slice(1);
    }
    if (this.skipLeadingLF && chunk.length) {
      this.skipLeadingLF = false;
      if (chunk.startsWith('\n')) chunk = chunk.slice(1);
    }
    const scanned = this.buffer.length;
    this.buffer += chunk;
    const events = [];
    let start = 0;
    for (let i = scanned; i < this.buffer.length; i += 1) {
      const c = this.buffer[i];
      if (c !== '\n' && c !== '\r') {
        if (i - start >= MAX_TEXT) throw new RangeError('SSE line too long');
        continue;
      }
      const line = this.buffer.slice(start, i);
      if (c === '\r') {
        if (i + 1 < this.buffer.length) {
          if (this.buffer[i + 1] === '\n') i += 1;
        } else {
          this.skipLeadingLF = true;
        }
      }
      start = i + 1;
      const event = this.processLine(line);
      if (event) events.push(event);
    }
    this.buffer = this.buffer.slice(start);
    return events;
  }

  /** The stream ended. An event without its terminating blank line is discarded, as the standard says. */
  end() {
    this.buffer = '';
    this.data = [];
    this.dataSize = 0;
    this.eventType = '';
    return [];
  }

  processLine(line) {
    if (line === '') return this.dispatch();
    if (line.startsWith(':')) {
      if (this.onComment) this.onComment(line.slice(1).replace(/^ /, ''));
      return null;
    }
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    switch (field) {
      case 'event': this.eventType = value; break;
      case 'data':
        this.dataSize += value.length + (this.data.length ? 1 : 0);
        if (this.dataSize > MAX_TEXT) throw new RangeError('SSE event too long');
        this.data.push(value);
        break;
      case 'id': if (!value.includes('\u0000')) this.lastEventId = value; break;
      case 'retry': if (/^[0-9]+$/.test(value) && Number.isSafeInteger(Number(value))) this.retry = Number(value); break;
      default: break;                                              // unknown fields are ignored
    }
    return null;
  }

  dispatch() {
    const hasData = this.data.length > 0;
    const event = hasData
      ? { event: this.eventType || 'message', data: this.data.join('\n'), id: this.lastEventId }
      : null;
    this.data = [];
    this.dataSize = 0;
    this.eventType = '';
    return event;
  }
}

/** Parse an event's JSON data; returns null when it is not a JSON object. */
export function parseEventData(event) {
  try {
    const value = JSON.parse(event.data);
    return value !== null && typeof value === 'object' ? value : null;
  } catch {
    return null;
  }
}

/**
 * Read a fetch() Response body as SSE, calling onEvent for each event. Resolves when the body ends; rejects
 * when the read fails (network drop) or `signal` aborts. Returns the parser so callers can read lastEventId.
 */
export async function readSse(response, { onEvent, onComment, signal } = {}) {
  const parser = new SseParser({ onComment });
  if (!response.body) return parser;
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  const abort = () => { reader.cancel().catch(() => {}); };
  if (signal) {
    if (signal.aborted) abort();
    else signal.addEventListener('abort', abort, { once: true });
  }
  try {
    for (;;) {
      const { value, done } = await reader.read();
      signal?.throwIfAborted();
      const text = done ? decoder.decode() : decoder.decode(value, { stream: true });
      for (const ev of parser.feed(text)) {
        signal?.throwIfAborted();
        onEvent?.(ev);
      }
      if (done || signal?.aborted) break;
    }
    parser.end();
  } catch (err) {
    abort();
    throw err;
  } finally {
    if (signal) signal.removeEventListener('abort', abort);
    try { reader.releaseLock(); } catch { /* already released */ }
  }
  if (signal?.aborted) throw signal.reason ?? new DOMException('Aborted', 'AbortError');
  return parser;
}
