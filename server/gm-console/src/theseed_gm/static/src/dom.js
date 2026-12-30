// DOM building without HTML: every string becomes a text node or an attribute value. Names, reports and narrations
// come from outside, so markup in them is shown, never parsed.

import { visible } from './format.js';

const SVG = 'http://www.w3.org/2000/svg';
const FORBIDDEN = new Set(['innerhtml', 'outerhtml', 'srcdoc', 'style']);

function fill(el, props, children) {
  for (const [key, value] of Object.entries(props || {})) {
    if (FORBIDDEN.has(key.toLowerCase())) throw new Error(`h(): ${key} is not allowed`);
    if (value === null || value === undefined || value === false) continue;
    if (key === 'text') el.textContent = visible(value);
    else if (key.startsWith('on')) {
      if (typeof value !== 'function') throw new Error(`h(): ${key} must be a function`);
      el.addEventListener(key.slice(2), value);
    } else el.setAttribute(key, value === true ? '' : String(value));
  }
  for (const child of children.flat(3)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(visible(child)));
  }
  return el;
}

/** h('p', { class: 'x', onclick: fn }, child, 'text', …) */
export const h = (tag, props = {}, ...children) => fill(document.createElement(tag), props, children);

export const svg = (tag, props = {}, ...children) => fill(document.createElementNS(SVG, tag), props, children);

/** A name or an id from outside: kept apart from the text around it, whatever direction its characters run. */
export const bdi = (text) => h('bdi', {}, text);

export function show(parent, ...children) {
  parent.replaceChildren();
  return fill(parent, {}, children);
}

export const $ = (selector, root = document) => root.querySelector(selector);
