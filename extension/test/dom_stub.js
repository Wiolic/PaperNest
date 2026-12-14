// @ts-check
// 极简 DOM 替身（测试专用，不引第三方库）：能解析 tests/fixtures/browser/login/*.html，
// 提供 login_inject.js 用到的那部分 DOM：简单选择器、可见性、表单、原生 value setter、事件与点击记录。
// 不执行脚本；`<template data-delay-ms>` 由 loadPage 的 runLate 模拟"页面晚一点才渲染"。

const VOID = new Set(["input", "img", "br", "hr", "meta", "link"]);
const HIDDEN_TAGS = new Set(["head", "script", "style", "template", "title"]);

class Elem {
  /** @param {string} tag @param {Record<string, string>} attrs */
  constructor(tag, attrs) {
    this.tag = tag;
    this.attrs = attrs;
    /** @type {(Elem | string)[]} */
    this.nodes = [];
    /** @type {Elem | null} */
    this.parentElement = null;
    /** @type {any} */
    this.doc = null;
  }
  get tagName() {
    return this.tag.toUpperCase();
  }
  get children() {
    return /** @type {Elem[]} */ (this.nodes.filter((n) => typeof n !== "string"));
  }
  /** @param {string} n */
  getAttribute(n) {
    return Object.hasOwn(this.attrs, n) ? this.attrs[n] : null;
  }
  /** @param {string} n */
  hasAttribute(n) {
    return Object.hasOwn(this.attrs, n);
  }
  get disabled() {
    return this.hasAttribute("disabled");
  }
  get type() {
    return (this.attrs.type ?? "text").toLowerCase();
  }
  get textContent() {
    return this.nodes.map((n) => (typeof n === "string" ? n : HIDDEN_TAGS.has(n.tag) ? "" : n.textContent)).join("");
  }
  get innerText() {
    if (!this.visibleSelf()) return "";
    return this.nodes.map((n) => (typeof n === "string" ? n : n.innerText)).join(" ");
  }
  visibleSelf() {
    if (HIDDEN_TAGS.has(this.tag) || this.hasAttribute("hidden")) return false;
    if (this.tag === "input" && this.type === "hidden") return false;
    const style = this.attrs.style ?? "";
    return !/display\s*:\s*none/i.test(style) && !/visibility\s*:\s*hidden/i.test(style);
  }
  getClientRects() {
    for (/** @type {Elem | null} */ let el = this; el; el = el.parentElement) {
      if (!el.visibleSelf()) return [];
    }
    return [{}];
  }
  get form() {
    for (/** @type {Elem | null} */ let el = this.parentElement; el; el = el.parentElement) if (el.tag === "form") return el;
    return null;
  }
  /** @param {Elem} other */
  contains(other) {
    for (/** @type {Elem | null} */ let el = other; el; el = el.parentElement) if (el === this) return true;
    return false;
  }
  /** @param {Elem} other */
  compareDocumentPosition(other) {
    const order = this.doc.flat();
    return order.indexOf(other) < order.indexOf(this) ? 2 : 4;
  }
  /** @param {string} sel */
  matches(sel) {
    return sel.split(",").some((part) => matchCompound(this, part.trim()));
  }
  /** @param {string} sel */
  querySelectorAll(sel) {
    return this.doc.flat(this).filter((el) => el !== this && el.matches(sel));
  }
  focus() {}
  /** @param {{type: string}} ev */
  dispatchEvent(ev) {
    this.doc.log.push({ type: "event", name: ev.type, el: this });
    return true;
  }
  click() {
    this.doc.log.push({ type: "click", el: this });
  }
  /** @param {Elem} [submitter] */
  requestSubmit(submitter) {
    this.doc.log.push({ type: "submit", form: this, submitter: submitter ?? null });
  }
}

/** `<input>` 的 value 走原型上的访问器，和浏览器一样（页面脚本用原生 setter 赋值） */
class HTMLInputElement extends Elem {
  /** @param {string} tag @param {Record<string, string>} attrs */
  constructor(tag, attrs) {
    super(tag, attrs);
    this._value = attrs.value ?? "";
  }
  get value() {
    return this._value;
  }
  set value(v) {
    this._value = String(v);
    this.doc.log.push({ type: "set", el: this, value: this._value });
  }
}

/** 只支持复合简单选择器：tag、#id、.class、[attr]、[attr=v]、[attr*=v]，逗号分隔；不支持后代组合子 */
/** @param {Elem} el @param {string} part */
function matchCompound(el, part) {
  const re = /^([a-zA-Z][\w-]*)?((?:[#.][\w-]+|\[[^\]]+\])*)$/;
  const m = re.exec(part);
  if (!m) throw new SyntaxError(`不支持的选择器：${part}`);
  if (m[1] && m[1].toLowerCase() !== el.tag) return false;
  for (const t of m[2].match(/[#.][\w-]+|\[[^\]]+\]/g) ?? []) {
    if (t[0] === "#") {
      if (el.attrs.id !== t.slice(1)) return false;
    } else if (t[0] === ".") {
      if (!(el.attrs.class ?? "").split(/\s+/).includes(t.slice(1))) return false;
    } else {
      const am = /^\[([\w-]+)(?:(\*?=)["']?([^"'\]]*)["']?)?\]$/.exec(t);
      if (!am) throw new SyntaxError(`不支持的选择器：${part}`);
      const v = el.getAttribute(am[1]);
      if (v === null) return false;
      if (am[2] === "=" && v !== am[3]) return false;
      if (am[2] === "*=" && !v.includes(am[3])) return false;
    }
  }
  return true;
}

/** @param {string} raw */
function parseAttrs(raw) {
  /** @type {Record<string, string>} */
  const out = {};
  const re = /([^\s=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  for (const m of raw.matchAll(re)) out[m[1].toLowerCase()] = m[2] ?? m[3] ?? m[4] ?? "";
  return out;
}

class Document {
  /** @param {string} html */
  constructor(html) {
    /** @type {any[]} */
    this.log = [];
    this.root = new Elem("#root", {});
    this.root.doc = this;
    this.parse(html);
    const find = (/** @type {string} */ t) => this.flat().find((e) => e.tag === t) ?? null;
    this.body = find("body");
    this.documentElement = find("html");
  }
  /** @param {string} html */
  parse(html) {
    /** @type {Elem[]} */
    const stack = [this.root];
    const re = /<!--[\s\S]*?-->|<!DOCTYPE[^>]*>|<\/([a-zA-Z][\w-]*)\s*>|<([a-zA-Z][\w-]*)((?:"[^"]*"|'[^']*'|[^>])*?)(\/?)>|([^<]+)/gi;
    let m;
    while ((m = re.exec(html))) {
      const top = stack[stack.length - 1];
      if (m[5] !== undefined) {
        top.nodes.push(m[5]);
      } else if (m[1]) {
        const name = m[1].toLowerCase();
        const at = stack.map((e) => e.tag).lastIndexOf(name);
        if (at > 0) stack.length = at;
      } else if (m[2]) {
        const tag = m[2].toLowerCase();
        const el = tag === "input" ? new HTMLInputElement(tag, parseAttrs(m[3])) : new Elem(tag, parseAttrs(m[3]));
        el.doc = this;
        el.parentElement = top === this.root ? null : top;
        top.nodes.push(el);
        if (tag === "script" || tag === "style") {
          const end = html.toLowerCase().indexOf(`</${tag}>`, re.lastIndex);
          re.lastIndex = end < 0 ? html.length : end + tag.length + 3;
        } else if (!VOID.has(tag) && !m[4]) {
          stack.push(el);
        }
      }
    }
  }
  /**
   * 文档顺序的全部元素；template 里的内容不算（尚未渲染）。
   * @param {Elem} [from]
   * @returns {Elem[]}
   */
  flat(from = this.root) {
    /** @type {Elem[]} */
    const out = [];
    const walk = (/** @type {Elem} */ el) => {
      for (const c of el.children) {
        out.push(c);
        if (c.tag !== "template") walk(c);
      }
    };
    walk(from);
    return out;
  }
  /** @param {string} sel */
  querySelectorAll(sel) {
    return this.flat().filter((el) => el.matches(sel));
  }
  /** @param {string} sel */
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] ?? null;
  }
  /** 模拟脚本把 template 内容换进页面 */
  /** @param {Elem} tpl */
  render(tpl) {
    const parent = tpl.parentElement ?? this.root;
    const at = parent.nodes.indexOf(tpl);
    parent.nodes.splice(at, 1, ...tpl.nodes);
    for (const n of tpl.nodes) if (typeof n !== "string") n.parentElement = tpl.parentElement;
  }
  /** @param {string} type */
  count(type) {
    return this.log.filter((l) => l.type === type).length;
  }
}

/**
 * 解析 HTML，并把它装成全局 document（login_inject.js 的注入函数读全局）。
 * @param {string} html
 * @param {{runLate?: boolean}} [opt]
 * @returns {{doc: Document, restore: () => void}}
 */
export function loadPage(html, opt = {}) {
  const doc = new Document(html);
  /** @type {any} */
  const g = globalThis;
  const saved = { document: g.document, HTMLInputElement: g.HTMLInputElement, getComputedStyle: g.getComputedStyle };
  g.document = doc;
  g.HTMLInputElement = HTMLInputElement;
  g.getComputedStyle = (/** @type {Elem} */ el) => ({
    display: /display\s*:\s*none/i.test(el.attrs.style ?? "") ? "none" : "block",
    visibility: /visibility\s*:\s*hidden/i.test(el.attrs.style ?? "") ? "hidden" : "visible",
  });
  /** @type {NodeJS.Timeout[]} */
  const timers = [];
  if (opt.runLate) {
    for (const tpl of doc.root.nodes.length ? allTemplates(doc) : []) {
      const delay = Number(tpl.attrs["data-delay-ms"]);
      if (delay > 0) timers.push(setTimeout(() => doc.render(tpl), delay));
    }
  }
  return {
    doc,
    restore() {
      for (const t of timers) clearTimeout(t);
      Object.assign(g, saved);
    },
  };
}

/** @param {Document} doc */
function allTemplates(doc) {
  /** @type {Elem[]} */
  const out = [];
  const walk = (/** @type {Elem} */ el) => {
    for (const c of el.children) {
      if (c.tag === "template") out.push(c);
      else walk(c);
    }
  };
  walk(doc.root);
  return out;
}
