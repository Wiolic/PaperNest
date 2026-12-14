// @ts-check
// 学校认证页上的两个注入函数 + 一个不注入的响应解析（规格 08c 第 5.3、5.4 节）。
// 账号密码相关的词（password、.value 赋值、requestSubmit、dispatchEvent、点击）只允许出现在本文件（static.test.js 扫描）。
// inspectLoginPage 与 fillAndSubmit 由 scripting.executeScript({func, args}) 注入页面，必须自包含：
// 不引用模块里的任何变量，辅助函数都写在函数体里（所以两个函数里有重复）。
// 本文件不读写存储、不联网、不打日志、不发消息；返回值里不带任何字段值与页面文字。

/**
 * 登录页参数，选择器为空表示自动找。
 * @typedef {Object} LoginCfg
 * @property {string} usernameSelector
 * @property {string} passwordSelector
 * @property {"auto" | "form" | "click"} submitMode
 * @property {string} submitSelector
 * @property {string[]} submitTexts
 * @property {number} [enableWaitMs]  填值后等登录按钮解禁的上限（默认 3000）
 */

/**
 * 只读检查认证页。认证页常是单页应用，表单要晚一点才渲染：每 250 ms 查一次，至多等 formWaitMs。
 * 图形验证码按结构判（可见输入框或图片的名字里有 captcha/验证码），不靠页面文字；
 * 带"短信/动态码/OTP"字样的验证码输入框不算图形验证码（归二次验证的文字标记）。
 * @param {Partial<LoginCfg>} selectors
 * @param {{secondFactor?: string[], error?: string[]}} markers
 * @param {number} formWaitMs
 * @returns {Promise<{hasForm: boolean, captcha: boolean, secondFactor: boolean, error: boolean}>}
 */
export async function inspectLoginPage(selectors, markers, formWaitMs) {
  const sel = selectors || {};
  const mk = markers || {};
  const squash = (/** @type {unknown} */ s) => String(s ?? "").replace(/\s+/g, "").toLowerCase();
  const visible = (/** @type {any} */ el) => {
    if (!el || el.getClientRects().length === 0) return false;
    const st = getComputedStyle(el);
    return st.visibility !== "hidden" && st.display !== "none";
  };
  const all = (/** @type {string} */ css) => {
    try {
      return Array.from(document.querySelectorAll(css));
    } catch {
      return [];
    }
  };
  const attr = (/** @type {any} */ el, /** @type {string} */ name) => String(el.getAttribute(name) ?? "");
  const passwordFields = () => {
    if (sel.passwordSelector) return all(sel.passwordSelector).filter(visible);
    return all("input").filter((el) => attr(el, "type").toLowerCase() === "password" && visible(el));
  };

  const deadline = Date.now() + Math.max(0, Number(formWaitMs) || 0);
  let hasForm = passwordFields().length > 0;
  while (!hasForm && Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 250));
    hasForm = passwordFields().length > 0;
  }

  const CAPTCHA = /captcha|验证码|verifycode|vcode|checkcode/i;
  const NOT_IMAGE_CAPTCHA = /短信|sms|otp|动态|手机/i;
  const looksCaptcha = (/** @type {any} */ el, /** @type {string[]} */ names) => {
    const desc = names.map((n) => attr(el, n)).join(" ");
    return CAPTCHA.test(desc) && !NOT_IMAGE_CAPTCHA.test(desc);
  };
  const SKIP_TYPES = ["hidden", "password", "checkbox", "radio", "submit", "button", "image", "file"];
  const captcha =
    all("input").some(
      (el) => !SKIP_TYPES.includes(attr(el, "type").toLowerCase()) && visible(el) && looksCaptcha(el, ["name", "id", "placeholder", "aria-label"]),
    ) || all("img").some((el) => visible(el) && looksCaptcha(el, ["id", "class", "alt", "src", "name"]));

  const body = /** @type {any} */ (document.body);
  const pageText = squash(body ? (body.innerText ?? body.textContent) : "");
  const hits = (/** @type {string[] | undefined} */ list) =>
    (list ?? []).map(squash).filter((m) => m.length > 0).some((m) => pageText.includes(m));

  return { hasForm, captcha, secondFactor: hits(mk.secondFactor), error: hits(mk.error) };
}

/**
 * 填账号密码并提交一次（规则见规格 5.4）。先把要用的框与按钮都选出来，选不出来就什么都不填。
 * 返回值只有是否提交与原因，不含任何字段值。
 * 单页应用（如 Element UI）的登录按钮常在填值前禁用、填值后异步解禁：选按钮时允许唯一的禁用候选，
 * 填值后等它解禁再点，等不到就不点（规格 5.4，10d ★ 验收复旦认证页实测）。
 * @param {string} username
 * @param {string} password
 * @param {LoginCfg} cfg
 * @returns {Promise<{submitted: boolean, reason?: "no_form" | "no_fields" | "no_submit"}>}
 */
export async function fillAndSubmit(username, password, cfg) {
  const c = cfg || /** @type {LoginCfg} */ ({});
  const squash = (/** @type {unknown} */ s) => String(s ?? "").replace(/\s+/g, "").toLowerCase();
  const visible = (/** @type {any} */ el) => {
    if (!el || el.getClientRects().length === 0) return false;
    const st = getComputedStyle(el);
    return st.visibility !== "hidden" && st.display !== "none";
  };
  const enabled = (/** @type {any} */ el) => !el.disabled && el.getAttribute("aria-disabled") !== "true";
  const attr = (/** @type {any} */ el, /** @type {string} */ name) => String(el.getAttribute(name) ?? "");
  const all = (/** @type {ParentNode} */ root, /** @type {string} */ css) => {
    try {
      return Array.from(root.querySelectorAll(css));
    } catch {
      return [];
    }
  };
  /** @param {string[]} v */
  const norm = (v) => (Array.isArray(v) ? v : []).map(squash).filter((t) => t.length > 0);

  try {
    // 密码框：唯一可见的 type=password（或配置的选择器）
    const pwCandidates = c.passwordSelector
      ? all(document, c.passwordSelector).filter(visible)
      : all(document, "input").filter((el) => attr(el, "type").toLowerCase() === "password" && visible(el));
    if (pwCandidates.length !== 1) return { submitted: false, reason: "no_fields" };
    const pw = /** @type {any} */ (pwCandidates[0]);
    const form = pw.form || null;

    // 账号框：配置的选择器唯一匹配；否则取表单内（无表单则整个文档）排在密码框之前、最近的可见文本框
    /** @type {any} */
    let user = null;
    if (c.usernameSelector) {
      const found = all(document, c.usernameSelector).filter(visible);
      if (found.length === 1) user = found[0];
    } else {
      const pool = all(form || document, "input").filter((el) => {
        const t = attr(el, "type").toLowerCase();
        return (t === "" || t === "text" || t === "email" || t === "tel") && visible(el) && el !== pw;
      });
      const before = pool.filter((el) => (pw.compareDocumentPosition(el) & 2) !== 0);
      user = before.length > 0 ? before[before.length - 1] : null;
    }
    if (!user) return { submitted: false, reason: "no_fields" };

    // 范围：有表单就是表单，否则是同时包住账号框与密码框的最小祖先
    /** @type {any} */
    let scope = form;
    if (!scope) {
      scope = pw.parentElement;
      while (scope && !scope.contains(user)) scope = scope.parentElement;
      if (!scope) return { submitted: false, reason: "no_fields" };
    }

    // 选提交方式
    const mode = c.submitMode === "form" || c.submitMode === "click" ? c.submitMode : "auto";
    /** @type {{kind: "click", el: any} | {kind: "form", submitter: any}} */
    let action;
    // 选择器唯一匹配且可见即可；禁用与否等填值后再看
    const uniqueBySelector = () => {
      if (!c.submitSelector) return null;
      const found = all(document, c.submitSelector);
      return found.length === 1 && visible(found[0]) ? found[0] : null;
    };
    if (mode === "form") {
      if (!form) return { submitted: false, reason: "no_form" };
      if (c.submitSelector) {
        const el = uniqueBySelector();
        if (!el) return { submitted: false, reason: "no_submit" };
        action = { kind: "form", submitter: el };
      } else {
        action = { kind: "form", submitter: null };
      }
    } else if (mode === "click" || (mode === "auto" && c.submitSelector)) {
      const el = uniqueBySelector();
      if (!el) return { submitted: false, reason: "no_submit" };
      action = { kind: "click", el };
    } else {
      const formHasSubmit =
        form !== null &&
        all(form, "button, input").some((el) => {
          const t = attr(el, "type").toLowerCase();
          const isSubmit = el.tagName === "BUTTON" ? t === "submit" || t === "" : t === "submit";
          return isSubmit && visible(el) && enabled(el);
        });
      if (formHasSubmit) {
        action = { kind: "form", submitter: null };
      } else {
        const texts = norm(c.submitTexts);
        const candidatesIn = (/** @type {any} */ root) =>
          all(root, "button, input, [role=button], a").filter((el) => {
            if (el.tagName === "INPUT" && !["button", "submit"].includes(attr(el, "type").toLowerCase())) return false;
            if (!visible(el)) return false;
            const label = squash(el.tagName === "INPUT" ? attr(el, "value") : el.textContent);
            return label.length > 0 && texts.includes(label);
          });
        // 一层里可用的唯一 → 用它；没有可用的而禁用的唯一 → 用它（填值后等解禁）；其余算有歧义
        const pick = (/** @type {any[]} */ cands) => {
          const on = cands.filter(enabled);
          if (on.length === 1) return { el: on[0], ambiguous: false };
          if (on.length === 0 && cands.length === 1) return { el: cands[0], ambiguous: false };
          return { el: null, ambiguous: cands.length > 0 };
        };
        /** @type {any} */
        let found = null;
        let layer = scope;
        for (let up = 0; up <= 3 && layer; up++) {
          const got = pick(candidatesIn(layer));
          if (got.el) {
            found = got.el;
            break;
          }
          if (got.ambiguous) return { submitted: false, reason: "no_submit" };
          layer = layer.parentElement;
        }
        if (!found) return { submitted: false, reason: "no_submit" };
        action = { kind: "click", el: found };
      }
    }

    // 赋值：原生 setter 再派发 input、change，否则 Vue 之类的双向绑定看不到
    const setter = /** @type {(v: string) => void} */ (
      /** @type {PropertyDescriptor} */ (Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")).set
    );
    /** @param {any} el @param {string} text */
    const put = (el, text) => {
      if (typeof el.focus === "function") el.focus();
      setter.call(el, text);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
    };
    put(user, username);
    put(pw, password);

    // 要点的按钮还禁用着：等页面的双向绑定把它解禁（异步），等不到就不点
    const target = action.kind === "click" ? action.el : action.submitter;
    if (target && !enabled(target)) {
      const limit = Date.now() + (typeof c.enableWaitMs === "number" ? c.enableWaitMs : 3000);
      while (!enabled(target) && Date.now() < limit) await new Promise((r) => setTimeout(r, 100));
      if (!enabled(target)) return { submitted: false, reason: "no_submit" };
    }

    // 提交：全扩展唯一的点击与 requestSubmit 都在这里，一次调用至多一次
    if (action.kind === "form") {
      if (action.submitter) form.requestSubmit(action.submitter);
      else form.requestSubmit();
    } else {
      action.el.click();
    }
    return { submitted: true };
  } catch {
    return { submitted: false, reason: "no_submit" };
  }
}

/** 认证页检查（取凭据之前）用的默认参数：选择器为空 = 自动找 */
export const BASE_LOGIN_CFG = Object.freeze({
  usernameSelector: "",
  passwordSelector: "",
  submitMode: /** @type {"auto"} */ ("auto"),
  submitSelector: "",
  submitTexts: [...["登录", "登 录", "log in", "login", "sign in", "登入"]],
});

/** 接收端没给等待参数时的默认值（规格 2.1） */
export const DEFAULT_SUBMIT_TEXTS = Object.freeze(["登录", "登 录", "log in", "login", "sign in", "登入"]);
export const DEFAULT_FORM_WAIT_MS = 10000;
export const DEFAULT_SETTLE_MS = 15000;

/** @param {unknown} v @returns {v is string[]} */
function isStrArray(v) {
  return Array.isArray(v) && v.every((x) => typeof x === "string");
}

/**
 * 解析 `/v1/login/credentials` 的响应（不注入页面）。账号密码以 `[用户名, 密码]` 数组返回，
 * 调用方只能原样传给 executeScript 的 args，不得存储或打印。字段缺失或类型不对返回 null。
 * 缺失的 submit_mode、submit_texts 等用规格第 2.1 节的默认值。
 * @param {unknown} json
 * @returns {null | {secret: [string, string], cfg: LoginCfg, markers: {secondFactor: string[], error: string[]}, formWaitMs: number, settleMs: number}}
 */
export function parseCredentialsResponse(json) {
  if (typeof json !== "object" || json === null || Array.isArray(json)) return null;
  const r = /** @type {Record<string, any>} */ (json);
  if (typeof r.username !== "string" || typeof r.password !== "string" || !r.username || !r.password) return null;
  const s = typeof r.selectors === "object" && r.selectors !== null && !Array.isArray(r.selectors) ? r.selectors : {};
  const str = (/** @type {unknown} */ x) => (typeof x === "string" ? x : "");
  const mode = s.submit_mode === "form" || s.submit_mode === "click" ? s.submit_mode : "auto";
  const num = (/** @type {unknown} */ x, /** @type {number} */ d) => (typeof x === "number" && x >= 0 && Number.isFinite(x) ? x : d);
  return {
    secret: [r.username, r.password],
    cfg: {
      usernameSelector: str(s.username),
      passwordSelector: str(s.password),
      submitMode: mode,
      submitSelector: str(s.submit),
      submitTexts: isStrArray(s.submit_texts) && s.submit_texts.length > 0 ? s.submit_texts : [...DEFAULT_SUBMIT_TEXTS],
    },
    markers: {
      secondFactor: isStrArray(r.second_factor_markers) ? r.second_factor_markers : [],
      error: isStrArray(r.error_markers) ? r.error_markers : [],
    },
    formWaitMs: num(s.form_wait_ms, DEFAULT_FORM_WAIT_MS),
    settleMs: num(s.submit_settle_ms, DEFAULT_SETTLE_MS),
  };
}
