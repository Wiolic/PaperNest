// @ts-check
// 与接收端（规格 08b 第 3.3 节，协议 v1）的消息构造与校验，以及 DOI 归一化。
// 纯函数，不碰网络。DOI 归一化口径与 Python `core.models.normalize_doi` 一致，
// 共享样例 tests/fixtures/doi_cases.json。

export const PROTOCOL_VERSION = "v1";
export const DEFAULT_PORT = 47615;

/** report.outcome 的取值（规格 3.3） */
export const OUTCOMES = Object.freeze([
  "challenge",
  "login_required",
  "no_access",
  "no_pdf_link",
  "not_pdf",
  "too_large",
  "timeout",
  "network",
  "handoff",
]);
export const METHODS = Object.freeze(["meta", "template"]);
export const ITEM_STATES = Object.freeze(["pending", "claimed", "caught", "done"]);
export const PDF_RESULTS = Object.freeze(["caught", "mismatch", "duplicate"]);
export const DETAIL_MAX = 200;

// ---- DOI ----

const MISSING_DOI = new Set(["n/a", "na", "unknown", "none", "null", "", "not available", "not found", "not provided"]);
const DOI_PREFIX_RE = /^(?:https?:\/\/(?:dx\.)?doi\.org\/|(?:dx\.)?doi\.org\/|doi\s*:\s*|doi\s+)/i;

/** @param {string} s */
function stripChars(s, chars) {
  let a = 0;
  let b = s.length;
  while (a < b && chars.includes(s[a])) a++;
  while (b > a && chars.includes(s[b - 1])) b--;
  return s.slice(a, b);
}

/** @param {string} s */
function count(s, ch) {
  return s.split(ch).length - 1;
}

/** 百分号解码；非法字节序列替换成 U+FFFD 而不是抛错（对应 Python unquote） */
/** @param {string} s */
function unquote(s) {
  return s.replace(/(?:%[0-9a-fA-F]{2})+/g, (run) => {
    const bytes = new Uint8Array(run.length / 3);
    for (let i = 0; i < bytes.length; i++) bytes[i] = parseInt(run.slice(i * 3 + 1, i * 3 + 3), 16);
    return new TextDecoder("utf-8").decode(bytes);
  });
}

/** @param {string} s */
function balancedStrip(s) {
  while (s) {
    const last = s[s.length - 1];
    const unpairedParen = last === ")" && count(s, ")") > count(s, "(");
    const unpairedBracket = last === "]" && count(s, "]") > count(s, "[");
    if (".,;:".includes(last) || unpairedParen || unpairedBracket) s = s.slice(0, -1);
    else break;
  }
  return s;
}

/** @param {string | null | undefined} s */
function isMissingDoi(s) {
  return s === null || s === undefined || MISSING_DOI.has(stripChars(s.trim(), "\"'").toLowerCase());
}

/**
 * @param {string | null | undefined} raw
 * @returns {string | null}
 */
export function normalizeDoi(raw) {
  if (raw === null || raw === undefined || isMissingDoi(raw)) return null;
  let s = stripChars(unquote(raw).trim(), "<>\"'").trim();
  for (;;) {
    const m = DOI_PREFIX_RE.exec(s);
    if (!m) break;
    s = s.slice(m[0].length).trim();
  }
  s = balancedStrip(s.trim()).toLowerCase();
  if (!s || isMissingDoi(s)) return null;
  return s;
}

/**
 * 从 `https://doi.org/<DOI>` 取出归一化 DOI；不是 doi.org 或没有 DOI 返回 null。
 * @param {string} url
 * @returns {string | null}
 */
export function doiFromDoiOrgUrl(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.hostname.toLowerCase() !== "doi.org") return null;
  const path = u.pathname.replace(/^\/+/, "");
  if (!path) return null;
  return normalizeDoi(path);
}

/**
 * 给 downloads.download 用的文件名片段：只留字母数字与 `._-`。
 * @param {string} doi
 * @returns {string}
 */
export function doiToFilename(doi) {
  return doi.replace(/[^A-Za-z0-9._-]/g, "_");
}

// ---- 请求构造 ----

/**
 * @param {number} port
 * @param {string} path  如 "/v1/session"
 * @returns {string}
 */
export function endpoint(port, path) {
  return `http://127.0.0.1:${port}${path}`;
}

/**
 * @param {string} token
 * @returns {Record<string, string>}
 */
export function authHeaders(token) {
  return { Authorization: `Bearer ${token}` };
}

/**
 * @param {string} doi
 * @param {string} host  落地页主机
 */
export function buildClaim(doi, host) {
  return { doi, host };
}

/**
 * @typedef {Object} ReportInput
 * @property {string} doi
 * @property {string} outcome
 * @property {string} host
 * @property {"meta" | "template"} [method]
 * @property {number} [httpStatus]
 * @property {string} [detail]
 */

/**
 * 字段固定；detail 截到 200 字符；outcome 不在取值表里就抛错。
 * @param {ReportInput} input
 */
export function buildReport(input) {
  if (!OUTCOMES.includes(input.outcome)) throw new Error(`未知 outcome：${input.outcome}`);
  if (input.method !== undefined && !METHODS.includes(input.method)) throw new Error(`未知 method：${input.method}`);
  /** @type {Record<string, unknown>} */
  const body = { doi: input.doi, outcome: input.outcome, host: input.host };
  if (input.method !== undefined) body.method = input.method;
  if (input.httpStatus !== undefined) body.http_status = input.httpStatus;
  if (input.detail !== undefined) body.detail = input.detail.slice(0, DETAIL_MAX);
  return body;
}

/**
 * `/v1/pdf` 的请求头（体为 PDF 字节）。
 * @param {string} token
 * @param {string} doi
 * @param {"meta" | "template"} method
 * @param {string} pdfHost
 * @returns {Record<string, string>}
 */
export function pdfHeaders(token, doi, method, pdfHost) {
  if (!METHODS.includes(method)) throw new Error(`未知 method：${method}`);
  return {
    ...authHeaders(token),
    "Content-Type": "application/pdf",
    "X-PaperNest-Doi": doi,
    "X-PaperNest-Method": method,
    "X-PaperNest-Host": pdfHost,
  };
}

// ---- 响应校验（缺字段或类型不对一律返回 null） ----

/** @param {unknown} v @returns {v is Record<string, unknown>} */
function isObj(v) {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/** @param {unknown} v @returns {v is string[]} */
function isStrArray(v) {
  return Array.isArray(v) && v.every((x) => typeof x === "string");
}

/**
 * @typedef {Object} SessionInfo
 * @property {string} session
 * @property {{doi: string, state: string}[]} items
 * @property {import("./analyze.js").Rule[]} rules
 * @property {number} max_bytes
 * @property {number} challenge_wait_s
 * @property {null | {reason: string, hint: string}} paused
 */

/**
 * @param {unknown} v
 * @returns {SessionInfo | null}
 */
export function parseSession(v) {
  if (!isObj(v)) return null;
  const { session, items, rules, max_bytes: maxBytes, challenge_wait_s: wait, paused } = v;
  if (typeof session !== "string" || !session) return null;
  if (!Array.isArray(items) || !Array.isArray(rules)) return null;
  if (typeof maxBytes !== "number" || !Number.isInteger(maxBytes) || maxBytes <= 0) return null;
  if (typeof wait !== "number" || !(wait > 0)) return null;
  if (paused === undefined) return null;
  /** @type {SessionInfo["items"]} */
  const outItems = [];
  for (const it of items) {
    if (!isObj(it) || typeof it.doi !== "string" || typeof it.state !== "string") return null;
    if (!ITEM_STATES.includes(it.state)) return null;
    const doi = normalizeDoi(it.doi);
    if (!doi) return null;
    outItems.push({ doi, state: it.state });
  }
  /** @type {import("./analyze.js").Rule[]} */
  const outRules = [];
  for (const r of rules) {
    if (!isObj(r) || typeof r.name !== "string" || !isStrArray(r.hosts)) return null;
    const tpl = r.pdf_url_template;
    if (tpl !== undefined && tpl !== null && typeof tpl !== "string") return null;
    if (r.prefer_template !== undefined && typeof r.prefer_template !== "boolean") return null;
    for (const k of ["denied_markers", "login_markers"]) {
      if (r[k] !== undefined && !isStrArray(r[k])) return null;
    }
    outRules.push({
      name: r.name,
      hosts: r.hosts,
      pdf_url_template: tpl ?? null,
      prefer_template: r.prefer_template === true,
      denied_markers: /** @type {string[]} */ (r.denied_markers ?? []),
      login_markers: /** @type {string[]} */ (r.login_markers ?? []),
    });
  }
  let outPaused = null;
  if (paused !== null) {
    if (!isObj(paused) || typeof paused.reason !== "string" || typeof paused.hint !== "string") return null;
    outPaused = { reason: paused.reason, hint: paused.hint };
  }
  return { session, items: outItems, rules: outRules, max_bytes: maxBytes, challenge_wait_s: wait, paused: outPaused };
}

/**
 * @typedef {{go: true} | {go: false, retry_after_s: number} | {go: false, stop: string}} ClaimDecision
 */

/**
 * @param {unknown} v
 * @returns {ClaimDecision | null}
 */
export function parseClaim(v) {
  if (!isObj(v) || typeof v.go !== "boolean") return null;
  if (v.go) return { go: true };
  if (typeof v.stop === "string" && v.stop) return { go: false, stop: v.stop };
  if (typeof v.retry_after_s === "number" && v.retry_after_s >= 0) return { go: false, retry_after_s: v.retry_after_s };
  return null;
}

/**
 * @param {unknown} v
 * @returns {"caught" | "mismatch" | "duplicate" | null}
 */
export function parsePdfResult(v) {
  if (!isObj(v) || typeof v.result !== "string") return null;
  return /** @type {any} */ (PDF_RESULTS.includes(v.result) ? v.result : null);
}

/**
 * @param {unknown} v
 * @returns {boolean}
 */
export function parseReportAck(v) {
  return isObj(v) && v.ok === true;
}

/**
 * 选项页"测试连接"的结果文字。
 * @param {{status?: number, body?: unknown, networkError?: boolean, hasToken: boolean}} probe
 * @returns {string}
 */
export function describeProbe(probe) {
  if (!probe.hasToken) return "未配对：请先粘贴令牌";
  if (probe.networkError) return "已配对（软件未在等待）";
  if (probe.status === 401) return "令牌不对";
  if (probe.status === 200) {
    const s = parseSession(probe.body);
    if (!s) return "连不上（响应格式不对）";
    const n = s.items.filter((i) => i.state === "pending").length;
    return `已配对，软件正在等待 ${n} 篇`;
  }
  return "连不上";
}
