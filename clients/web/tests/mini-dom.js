// The little of a browser page that the clients' own code uses, for running that code with node --test: elements,
// text, attributes, simple selectors, events that bubble, focus. No layout, no rendering, no CSS, no network.

const VOID = new Set(['meta', 'link', 'input', 'br', 'hr', 'img']);
const dashed = (key) => key.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);

class Target {
  #on = new Map();
  addEventListener(type, fn, options = {}) {
    const { once = false, signal = null, capture = false } = typeof options === 'object' ? options : { capture: options };
    if (signal?.aborted) return;
    const entry = { fn, once, capture };
    this.#on.set(type, [...(this.#on.get(type) ?? []), entry]);
    signal?.addEventListener('abort', () => this.removeEventListener(type, fn), { once: true });
  }
  removeEventListener(type, fn) { this.#on.set(type, (this.#on.get(type) ?? []).filter((e) => e.fn !== fn)); }
  get listening() { return [...this.#on.values()].reduce((n, l) => n + l.length, 0); }
  /** The way is that of the beginning, as in a browser: an element taken out by a listener does not stop it. */
  dispatchEvent(event) {
    event.target ??= this;
    const way = [];
    for (let n = this.parentNode; n; n = n.parentNode) way.push(n);
    for (const n of way.slice().reverse()) if (!event.stopped) n.#tell(event, true);
    if (!event.stopped) this.#tell(event);
    for (const n of event.bubbles ? way : []) if (!event.stopped) n.#tell(event, false);
    return !event.defaultPrevented;
  }
  #tell(event, capture = null) {
    event.currentTarget = this;
    for (const e of this.#on.get(event.type) ?? []) {
      if (capture !== null && e.capture !== capture) continue;
      if (e.once) this.removeEventListener(event.type, e.fn);
      e.fn.call(this, event);
    }
    if (capture !== true) this[`on${event.type}`]?.(event);
  }
}

/** An event with the fields given. It bubbles. */
export function event(type, fields = {}) {
  return { type, bubbles: true, defaultPrevented: false, stopped: false, preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.stopped = true; }, ...fields };
}

class Text { constructor(data) { this.data = data; this.parentNode = null; } get textContent() { return this.data; } remove() { this.parentNode?.drop(this); } }

class Element extends Target {
  constructor(doc, tag) {
    super();
    Object.assign(this, { ownerDocument: doc, tagName: tag.toUpperCase(), parentNode: null, childNodes: [], attributes: new Map(), style: { setProperty(k, v) { this[k] = v; } },
      disabled: false, open: false, scrollTop: 0, scrollHeight: 0, clientHeight: 0, selectionStart: 0, selectionEnd: 0 });
    if (tag === 'input' || tag === 'textarea') this.value = '';
    const { attributes } = this;
    this.dataset = new Proxy({}, { get: (_, k) => attributes.get(`data-${dashed(k)}`), has: (_, k) => attributes.has(`data-${dashed(k)}`),
      set: (_, k, v) => { attributes.set(`data-${dashed(k)}`, String(v)); return true; },
      ownKeys: () => [], deleteProperty: (_, k) => attributes.delete(`data-${dashed(k)}`) });
    const names = () => (attributes.get('class') ?? '').split(' ').filter(Boolean);
    const put = (list) => attributes.set('class', [...new Set(list)].join(' '));
    this.classList = { contains: (c) => names().includes(c), add: (...c) => put([...names(), ...c]), remove: (...c) => put(names().filter((n) => !c.includes(n))),
      toggle: (c, on = !names().includes(c)) => { put(on ? [...names(), c] : names().filter((n) => n !== c)); return on; } };
  }
  get id() { return this.getAttribute('id') ?? ''; } set id(v) { this.setAttribute('id', v); }
  get className() { return this.getAttribute('class') ?? ''; } set className(v) { this.setAttribute('class', v); }
  get hidden() { return this.attributes.has('hidden'); } set hidden(v) { if (v) this.attributes.set('hidden', ''); else this.attributes.delete('hidden'); }
  getAttribute(k) { return this.attributes.get(k) ?? null; }
  setAttribute(k, v) { this.attributes.set(k, String(v)); if (k === 'value') this.value = String(v); }
  removeAttribute(k) { this.attributes.delete(k); }
  get children() { return this.childNodes.filter((n) => n instanceof Element); }
  get childElementCount() { return this.children.length; }
  get firstElementChild() { return this.children[0] ?? null; }
  get lastElementChild() { return this.children.at(-1) ?? null; }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(''); }
  set textContent(v) { this.replaceChildren(...(v === '' ? [] : [String(v)])); }
  drop(node) {
    this.childNodes = this.childNodes.filter((n) => n !== node);
    node.parentNode = null;
    const doc = this.ownerDocument;                             // what is taken out loses the focus, also when it is put back
    if (node instanceof Element && doc?.body && node.contains(doc.activeElement)) doc.activeElement = doc.body;
  }
  insertBefore(node, before) {
    if (typeof node === 'string') node = new Text(node);
    node.parentNode?.drop(node);
    const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
    this.childNodes.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }
  append(...nodes) { for (const n of nodes) this.insertBefore(n, null); }
  prepend(...nodes) { const first = this.childNodes[0] ?? null; for (const n of nodes) this.insertBefore(n, first); }
  after(...nodes) { const { childNodes } = this.parentNode; const next = childNodes[childNodes.indexOf(this) + 1] ?? null; for (const n of nodes) this.parentNode.insertBefore(n, next); }
  replaceChildren(...nodes) { for (const n of [...this.childNodes]) this.drop(n); this.append(...nodes); }
  remove() { this.parentNode?.drop(this); }
  replaceWith(node) { const { parentNode } = this; if (!parentNode) return; parentNode.insertBefore(node, this); this.remove(); }
  /** As a browser does it: what was written into the page, not what listens to it, nor what was typed. */
  cloneNode(deep = false) {
    const el = this.ownerDocument.createElement(this.tagName.toLowerCase());
    for (const [k, v] of this.attributes) el.attributes.set(k, v);
    el.disabled = this.disabled;
    if (deep) for (const n of this.childNodes) el.append(n instanceof Element ? n.cloneNode(true) : new Text(n.data));
    return el;
  }
  contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
  * all() { for (const c of this.children) { yield c; yield* c.all(); } }
  matches(selector) {
    return selector.split(',').some((s) => {
      const m = s.trim().match(/^([a-z0-9]+)?((?:#[\w-]+|\.[\w-]+|\[[\w-]+(?:="[^"]*")?\])*)$/i);
      if (!m) throw new Error(`mini-dom: selector ${s}`);
      return (!m[1] || this.tagName === m[1].toUpperCase()) && [...(m[2] ?? '').matchAll(/#([\w-]+)|\.([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]/g)].every(
        ([, id, cls, attr, value]) => (id ? this.id === id : cls ? this.classList.contains(cls)
          : this.attributes.has(attr) && (value === undefined || this.getAttribute(attr) === value)));
    });
  }
  querySelectorAll(selector) { return [...this.all()].filter((e) => e.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  /** Shown: neither it nor anything around it is hidden, and it is in the page. */
  get visible() { for (let n = this; n; n = n.parentNode) { if (n.hidden) return false; if (n === this.ownerDocument) return true; } return false; }
  focus() {
    const doc = this.ownerDocument;
    for (let n = this; n; n = n.parentNode) if (n.hidden) return;                // what is not shown cannot have it
    if (this.disabled || doc.activeElement === this) return;
    doc.activeElement?.blur?.();
    doc.activeElement = this;
    this.dispatchEvent(event('focus', { bubbles: false }));
    this.dispatchEvent(event('focusin'));
  }
  blur() {
    if (this.ownerDocument.activeElement !== this) return;
    this.ownerDocument.activeElement = this.ownerDocument.body;
    this.dispatchEvent(event('blur', { bubbles: false }));
  }
  click() { if (!this.disabled) this.dispatchEvent(event('click')); }
  /** As typed by the player. */
  write(text) { this.focus(); this.value = text; this.dispatchEvent(event('input')); }
  key(key, fields = {}) { return this.dispatchEvent(event('keydown', { key, ...fields })); }
  setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }
  reset() { for (const e of this.all()) if ('value' in e) e.value = ''; }
  showModal() { this.open = true; }
  close() { if (this.open) { this.open = false; this.dispatchEvent(event('close')); } }
}

export function miniStorage() {
  const stored = new Map();
  return { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, String(v)), removeItem: (k) => stored.delete(k), get length() { return stored.size; }, key: (i) => [...stored.keys()][i] ?? null };
}

/** A document of `html` (well-formed, as this repository writes it) and a window whose location only remembers. */
export function miniPage(html = '<body></body>', url = 'http://test/') {
  const doc = new Target();
  const window = new Target();
  Object.assign(doc, { hidden: false, parentNode: null, visibilityState: 'visible', childNodes: [], title: '',
    createElement: (tag) => new Element(doc, tag), createTextNode: (text) => new Text(String(text)) });
  const root = new Element(doc, 'html');
  root.parentNode = doc;
  let at = root;
  for (const [, comment, close, tag, attrs, text] of html.matchAll(/(<!(?:--[\s\S]*?--|[^>]*)>)|<(\/?)([a-z][a-z0-9]*)([^>]*)>|([^<]+)/gi)) {
    if (comment) continue;
    if (text !== undefined) { if (text.trim()) at.append(text); continue; }
    if (close) { if (tag !== 'html') at = at.parentNode; continue; }
    const el = tag === 'html' ? root : doc.createElement(tag);
    for (const [, k, v] of attrs.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) el.setAttribute(k, v ?? '');
    if (el !== root) at.append(el);
    if (!VOID.has(tag) && el !== root) at = el;
  }
  Object.assign(doc, { documentElement: root, head: root.querySelector('head') ?? root, body: root.querySelector('body'),
    getElementById: (id) => root.querySelector(`#${id}`), querySelector: (s) => root.querySelector(s), querySelectorAll: (s) => root.querySelectorAll(s) });
  doc.activeElement = doc.body;
  Object.assign(window, { document: doc, went: [], localStorage: miniStorage(), sessionStorage: miniStorage(),
    location: { href: url, replace(to) { this.href = String(to); window.went.push(String(to)); } },
    history: { replaceState(_, __, to) { window.location.href = new URL(to, window.location.href).href; } } });
  return { document: doc, window, looked() { window.dispatchEvent(event('focus')); doc.dispatchEvent(event('visibilitychange')); } };
}
