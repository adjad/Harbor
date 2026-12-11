/* A small made-up web page for page.js: only what page.js and live-acquisition.js use.
 * Like a real one, it lets <input name="action"> hide a form's own `action`. */
'use strict';

class Node {
  constructor() { this._parent = null; this._children = []; }
  get parentElement() { return this._parent instanceof Element ? this._parent : null; }
  get childNodes() { return this._children; }
  get baseURI() { return this._doc ? this._doc._url : this._url; }
  get isConnected() { let top = this; while (top._parent) top = top._parent; return top instanceof Document; }
}
const up = el => el._parent instanceof Element ? el._parent : null;
class Text extends Node {
  constructor(value) { super(); this.nodeType = 3; this.nodeValue = value; }
}
class Element extends Node {
  constructor(tag, attrs) { super(); this.nodeType = 1; this.tagName = tag.toUpperCase(); this._attrs = {...attrs}; this._events = {}; }
  getAttribute(name) { return Object.hasOwn(this._attrs, name) ? String(this._attrs[name]) : null; }
  hasAttribute(name) { return Object.hasOwn(this._attrs, name); }
  closest(selector) { return closest(this, selector); }
  matches(selector) { return matches(this, selector); }
  checkVisibility() { for (let el = this; el; el = up(el)) if (el._attrs.style === 'none') return false; return true; }
  getBoundingClientRect() {
    const [width, height] = this._attrs.size ? this._attrs.size.split('x').map(Number) : [100, 20];
    const left = this._attrs.off === undefined ? 0 : -5000;
    return {left, top: 0, width, height, right: left + width, bottom: height};
  }
  scrollIntoView() { this._events.scrolled = 1; }
  dispatchEvent(event) { (this._events[event.type] ||= []).push(1); }
}
class HTMLElement extends Element {
  click() {
    this._clicks = (this._clicks || 0) + 1;
    if (this.type === 'checkbox') this.checked = !this.checked;
  }
}
const enabled = el => !el.hasAttribute('disabled') && !el.closest('fieldset[disabled]');
class Control extends HTMLElement {
  get name() { return this.getAttribute('name') || ''; }
  get disabled() { return this.hasAttribute('disabled'); }
  get readOnly() { return this.hasAttribute('readonly'); }
  get maxLength() { return this.hasAttribute('maxlength') ? Number(this._attrs.maxlength) : -1; }
  get form() { return this.closest('form'); }
  get labels() { return all(this._doc, 'label').filter(l => l.getAttribute('for') === this.getAttribute('id') || this.closest('label') === l); }
}
class HTMLInputElement extends Control {
  constructor(tag, attrs) {
    super(tag, attrs);
    this._type = attrs.type || 'text';
    this._value = attrs.value ?? (['checkbox', 'radio'].includes(this._type) ? 'on' : '');
    this.checked = 'checked' in attrs;
  }
  get type() { return this._type; }
  set type(value) { this._type = value; }
  get value() { return this._value; }
  set value(text) { this._value = this._type === 'number' && !/^-?[0-9.]+$/.test(text) ? '' : text.replace(/\n/g, ''); }
}
class HTMLTextAreaElement extends Control {
  constructor(tag, attrs) { super(tag, attrs); this._value = attrs.value || ''; }
  get type() { return 'textarea'; }
  get value() { return this._value; }
  set value(text) { this._value = text; }
}
class HTMLButtonElement extends Control {
  get type() { return this.getAttribute('type') || 'submit'; }
  get value() { return this.getAttribute('value') || ''; }
}
class HTMLSelectElement extends Control {
  get type() { return this.multiple ? 'select-multiple' : 'select-one'; }
  get multiple() { return this.hasAttribute('multiple'); }
  get options() {
    return all(this, 'option').map((el, index) => ({index, text: words(el), value: el.getAttribute('value') ?? words(el),
      disabled: el.hasAttribute('disabled'), matches: selector => el.matches(selector)}));
  }
  get selectedIndex() { return this._chosen ?? 0; }
  set selectedIndex(index) { this._chosen = index; }
  get selectedOptions() { return this.options.filter(option => option.index === this.selectedIndex); }
}
class HTMLFormElement extends HTMLElement {
  get elements() { return all(this, 'input,select,textarea,button,fieldset,output').concat(all(this, '*').filter(el => el.tagName.includes('-'))); }
}
class Document extends Node {
  querySelectorAll(selector) { return all(this, selector); }
  getElementById(id) { return all(this, '*').find(el => el.getAttribute('id') === id) || null; }
  createElement(tag) { return make(tag, {}); }
}

function closest(from, selector) { for (let el = from; el; el = up(el)) if (matches(el, selector)) return el; return null; }
const words = el => el._children.map(child => child instanceof Text ? child.nodeValue : words(child)).join('');
const all = (top, selector) => top._children.flatMap(child => child instanceof Element
  ? [...(matches(child, selector) ? [child] : []), ...all(child, selector)] : []);
function matches(el, selector) {
  return selector.split(',').some(one => {
    const parts = one.trim().split(' ');
    if (parts.length === 2) return matches(el, parts[1]) && Boolean(up(el) && closest(up(el), parts[0]));
    if (one.trim() === ':disabled') return !enabled(el);
    const [, tag, attr, value] = /^([a-z*-]*)(?:\[([a-z-]+)(?:="?([a-z]+)"?)?\])?$/.exec(one.trim());
    return (!tag || tag === '*' || el.tagName === tag.toUpperCase()) &&
      (!attr || (value === undefined ? Object.hasOwn(el._attrs, attr) : String(el._attrs[attr]) === value));
  });
}
const KINDS = {INPUT: HTMLInputElement, TEXTAREA: HTMLTextAreaElement, BUTTON: HTMLButtonElement,
  SELECT: HTMLSelectElement, FORM: HTMLFormElement};
function make(tag, attrs, ...children) {
  const el = new (KINDS[tag.toUpperCase()] || HTMLElement)(tag, attrs);
  el._children = children.map(child => typeof child === 'string' ? new Text(child) : child);
  for (const child of el._children) child._parent = el;
  if (el instanceof HTMLFormElement) {
    for (const named of el.elements) {
      const name = named.getAttribute('name');
      if (name) Object.defineProperty(el, name, {value: named, configurable: true});
    }
  }
  return el;
}

const INLINE = new Set(['A', 'SPAN', 'B', 'I', 'LABEL', 'IMG']);
function open(url, ...body) {
  const doc = new Document();
  Object.assign(doc, {nodeType: 9, title: 'A page', designMode: 'off', _url: url});
  doc.body = make('body', {}, ...body);
  doc.body._parent = doc;
  doc._children = [doc.body];
  const own = top => { for (const child of top._children) { child._doc = doc; own(child); } };
  own(doc);
  doc._doc = doc;
  const went = [];
  const win = {document: doc, crypto: globalThis.crypto, scrollX: 0, scrollY: 0, innerWidth: 1000, innerHeight: 800,
    Node, Element, HTMLElement, Document, HTMLFormElement, HTMLInputElement, HTMLTextAreaElement, HTMLSelectElement,
    Event: class { constructor(type) { this.type = type; } },
    scrollBy: by => went.push(by.top),
    location: {get href() { return doc._url; }, get origin() { return new URL(doc._url).origin; }, assign: to => went.push(to)},
    getComputedStyle: el => ({display: el._attrs.style === 'none' ? 'none' : INLINE.has(el.tagName) ? 'inline' : 'block',
      visibility: 'visible', opacity: '1', overflow: 'visible', webkitTextSecurity: el._attrs.masked ? 'disc' : 'none'})};
  doc.location = win.location;
  return {win, doc, went, goTo: to => { doc._url = to; }, find: selector => all(doc, selector)[0]};
}
module.exports = {open, h: (tag, attrs, ...children) => make(tag, attrs || {}, ...children)};
