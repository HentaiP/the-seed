// DOM building without innerHTML: every string becomes a text node or an attribute value. Narration, player
// input and anything else from the server go through here, so markup in them is shown as text, never parsed.

const FORBIDDEN = new Set(['innerHTML', 'outerHTML', 'srcdoc']);

/**
 * h('p', { class: 'x', text: 'hello', onclick: fn, 'aria-label': '…' }, child, 'text', …)
 * - `text` sets textContent; strings among children become text nodes.
 * - `on<event>` must be a function (added with addEventListener); string handlers are refused (CSP and safety).
 * - `dataset` is an object copied to data-* attributes; `hidden: true` sets the hidden attribute.
 */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (FORBIDDEN.has(key)) throw new Error(`h(): ${key} is not allowed`);
    if (value === null || value === undefined || value === false) continue;
    if (key === 'text') el.textContent = String(value);
    else if (key === 'class') el.className = value;
    else if (key === 'dataset') Object.assign(el.dataset, value);
    else if (key.startsWith('on')) {
      if (typeof value !== 'function') throw new Error(`h(): ${key} must be a function`);
      el.addEventListener(key.slice(2), value);
    } else el.setAttribute(key, value === true ? '' : String(value));
  }
  append(el, ...children);
  return el;
}

export function append(parent, ...children) {
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    parent.append(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
  }
  return parent;
}

/** Replace all children with the given ones (strings as text). */
export function setChildren(parent, ...children) {
  parent.replaceChildren();
  return append(parent, ...children);
}

export function $(selector, root = document) {
  return root.querySelector(selector);
}

/** Fill data-i18n (textContent), data-i18n-aria-label, data-i18n-placeholder and data-i18n-title from t(). */
export function applyI18n(root, t) {
  for (const el of root.querySelectorAll('[data-i18n]')) el.textContent = t(el.dataset.i18n);
  for (const el of root.querySelectorAll('[data-i18n-aria-label]')) el.setAttribute('aria-label', t(el.dataset.i18nAriaLabel));
  for (const el of root.querySelectorAll('[data-i18n-placeholder]')) el.setAttribute('placeholder', t(el.dataset.i18nPlaceholder));
  for (const el of root.querySelectorAll('[data-i18n-title]')) el.setAttribute('title', t(el.dataset.i18nTitle));
}
