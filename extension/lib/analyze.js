// @ts-check
// 页面判定与取 PDF 地址的纯函数。口径与 Python `adapters/browser.py` 的
// detect_challenge / classify_denied / extract_pdf_meta 一致，由共享样例
// tests/fixtures/browser/expected.json 保证。没有 DOM（service worker 里没有 DOMParser），
// 所以这里自带一个只够用的 HTML 扫描器。

/**
 * @typedef {Object} Rule
 * @property {string} name
 * @property {string[]} hosts
 * @property {string | null} [pdf_url_template]
 * @property {boolean} [prefer_template]  先试模板地址（Wiley：citation_pdf_url 是网页版阅读器）
 * @property {string[]} [denied_markers]
 * @property {string[]} [login_markers]
 */

/**
 * @typedef {Object} PdfCandidate
 * @property {string} url
 * @property {"meta" | "template"} method
 */

/**
 * @typedef {Object} Analysis
 * @property {"challenge" | "login" | "denied" | "ok"} kind
 * @property {PdfCandidate[]} pdfUrls  只有 kind 为 ok 时才非空
 */

const NAMED_ENTITIES = /** @type {Record<string, string>} */ ({
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  nbsp: " ",
  ndash: "–",
  mdash: "—",
  hellip: "…",
  copy: "©",
});

/** @param {string} s */
function unescapeHtml(s) {
  if (!s.includes("&")) return s;
  return s.replace(/&(?:#(\d+)|#[xX]([0-9a-fA-F]+)|([a-zA-Z]+));/g, (whole, dec, hex, name) => {
    try {
      if (dec) return String.fromCodePoint(Number(dec));
      if (hex) return String.fromCodePoint(parseInt(hex, 16));
    } catch {
      return whole;
    }
    return NAMED_ENTITIES[name] ?? whole;
  });
}

/**
 * @typedef {Object} Scan
 * @property {string} title
 * @property {string | null} pdfMeta
 * @property {boolean} hasCitationMeta
 * @property {string[]} iframeSrcs
 * @property {string[]} scriptSrcs
 * @property {string[]} widgets
 * @property {string[]} textParts
 */

const START_TAG_RE = /<([a-zA-Z][^\s/>]*)((?:"[^"]*"|'[^']*'|[^>"'])*)>/y;
const END_TAG_RE = /<\/([a-zA-Z][^\s>]*)[^>]*>/y;
const ATTR_RE = /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]*)))?/g;
const WIDGET_CLASSES = ["g-recaptcha", "h-captcha", "cf-turnstile", "px-captcha"];

/**
 * 一次遍历收集判断所需的结构特征（对应 Python `_Scan`）。
 * @param {string} html
 * @returns {Scan}
 */
function scan(html) {
  /** @type {Scan} */
  const out = {
    title: "",
    pdfMeta: null,
    hasCitationMeta: false,
    iframeSrcs: [],
    scriptSrcs: [],
    widgets: [],
    textParts: [],
  };
  let inTitle = false;
  let skip = 0;
  let pending = "";
  const flush = () => {
    if (pending) {
      const t = unescapeHtml(pending);
      if (inTitle) out.title += t;
      else if (!skip) out.textParts.push(t);
    }
    pending = "";
  };
  /** @param {string} tag @param {Record<string,string>} a */
  const startTag = (tag, a) => {
    if (tag === "meta") {
      const name = (a.name ?? "").trim().toLowerCase();
      if (name.startsWith("citation_")) out.hasCitationMeta = true;
      if (name === "citation_pdf_url" && out.pdfMeta === null && (a.content ?? "").trim()) {
        out.pdfMeta = a.content.trim();
      }
      return;
    }
    if (tag === "title") {
      inTitle = true;
    } else if (tag === "script" || tag === "style" || tag === "noscript") {
      skip += 1;
      if (tag === "script" && a.src) out.scriptSrcs.push(a.src);
    } else if (tag === "iframe") {
      out.iframeSrcs.push(a.src ?? "");
    }
    const invisible = (a["data-size"] ?? "").toLowerCase().includes("invisible");
    const tokens = new Set([...(a.class ?? "").toLowerCase().split(/\s+/), (a.id ?? "").toLowerCase()]);
    for (const w of WIDGET_CLASSES) {
      if (tokens.has(w) && !invisible) out.widgets.push(w);
    }
  };

  const n = html.length;
  let i = 0;
  while (i < n) {
    const lt = html.indexOf("<", i);
    if (lt < 0) {
      pending += html.slice(i);
      break;
    }
    pending += html.slice(i, lt);
    i = lt;
    if (html.startsWith("<!--", i)) {
      flush();
      const end = html.indexOf("-->", i + 4);
      i = end < 0 ? n : end + 3;
      continue;
    }
    const next = html[i + 1];
    if (next === "!" || next === "?") {
      flush();
      const end = html.indexOf(">", i);
      i = end < 0 ? n : end + 1;
      continue;
    }
    START_TAG_RE.lastIndex = i;
    const sm = START_TAG_RE.exec(html);
    if (sm) {
      flush();
      const tag = sm[1].toLowerCase();
      /** @type {Record<string, string>} */
      const attrs = {};
      for (const am of sm[2].replace(/\/\s*$/, "").matchAll(ATTR_RE)) {
        attrs[am[1].toLowerCase()] = unescapeHtml(am[2] ?? am[3] ?? am[4] ?? "");
      }
      const selfClosing = /\/\s*$/.test(sm[2]);
      startTag(tag, attrs);
      i += sm[0].length;
      if (selfClosing) {
        if (tag === "script" || tag === "style" || tag === "noscript") skip = Math.max(0, skip - 1);
      } else if (tag === "script" || tag === "style") {
        // 脚本与样式的正文是原始文本，直到对应的结束标签
        const close = html.toLowerCase().indexOf("</" + tag, i);
        i = close < 0 ? n : close;
      }
      continue;
    }
    END_TAG_RE.lastIndex = i;
    const em = END_TAG_RE.exec(html);
    if (em) {
      flush();
      const tag = em[1].toLowerCase();
      if (tag === "title") inTitle = false;
      else if (tag === "script" || tag === "style" || tag === "noscript") skip = Math.max(0, skip - 1);
      i += em[0].length;
      continue;
    }
    pending += "<"; // 不是标签的小于号，按文字处理
    i += 1;
  }
  flush();
  return out;
}

/** @param {Scan} s */
function scanText(s) {
  return s.textParts.join(" ").split(/\s+/).filter(Boolean).join(" ").toLowerCase();
}

const CHALLENGE_TITLES = [
  "just a moment",
  "access to this page has been limited",
  "are you a robot",
  "verify you are human",
  "verify you are a human",
];
const CHALLENGE_PHRASES = ["detected unusual traffic", "unusual traffic from your", "press & hold"];
const WIDGET_FRAMES = ["/recaptcha/", "hcaptcha.com", "challenges.cloudflare.com"];

/**
 * 人机验证页：只看结构特征，不因正文提到验证码而命中。
 * @param {string} html
 * @param {string} url
 * @returns {boolean}
 */
export function detectChallenge(html, url) {
  const low = html.toLowerCase();
  if (url.toLowerCase().includes("__cf_chl") || low.includes("__cf_chl") || low.includes("cf_chl_opt") || low.includes("cf-chl-")) {
    return true;
  }
  const s = scan(html);
  const title = s.title.trim().toLowerCase();
  if (CHALLENGE_TITLES.some((t) => title.startsWith(t))) return true;
  if (title.startsWith("attention required") && title.includes("cloudflare")) return true;
  if (s.scriptSrcs.some((src) => src.includes("orchestrate") || src.includes("chl_page"))) return true;
  // 带文章元数据的正常页面可能嵌着不可见的验证码徽标，不算挑战
  if (s.hasCitationMeta) return false;
  if (s.widgets.length > 0) return true;
  if (s.iframeSrcs.some((src) => WIDGET_FRAMES.some((w) => src.toLowerCase().includes(w)))) return true;
  const text = scanText(s);
  return CHALLENGE_PHRASES.some((p) => text.includes(p));
}

/**
 * `<meta name="citation_pdf_url">`，相对地址按落地页补全。
 * @param {string} html
 * @param {string} baseUrl
 * @returns {string | null}
 */
export function extractPdfMeta(html, baseUrl) {
  const s = scan(html);
  if (!s.pdfMeta) return null;
  try {
    return new URL(s.pdfMeta, baseUrl).href;
  } catch {
    return null;
  }
}

/**
 * 页面无 PDF 入口且命中规则里的拒绝标记时，区分需登录与无权限。
 * @param {string} html
 * @param {Rule | null} rule
 * @param {boolean} hasPdfEntry
 * @returns {"login_required" | "no_access" | null}
 */
export function classifyDenied(html, rule, hasPdfEntry) {
  if (!rule || hasPdfEntry) return null;
  const text = scanText(scan(html));
  const markers = rule.denied_markers ?? [];
  const hits = markers.filter((m) => text.includes(m.trim().toLowerCase()));
  if (hits.length === 0) return null;
  const login = rule.login_markers ?? [];
  return hits.some((m) => login.includes(m)) ? "login_required" : "no_access";
}

/**
 * @param {string} url
 * @returns {string}
 */
export function hostOf(url) {
  try {
    return new URL(url).hostname.toLowerCase();
  } catch {
    return "";
  }
}

/**
 * 主机等于规则主机或是其子域；不做子串匹配。
 * @param {string} host
 * @param {Rule[]} rules
 * @returns {Rule | null}
 */
export function matchRule(host, rules) {
  const h = host.trim().toLowerCase().replace(/\.+$/, "");
  if (!h) return null;
  for (const rule of rules) {
    for (const raw of rule.hosts) {
      const rh = raw.trim().toLowerCase();
      if (h === rh || h.endsWith("." + rh)) return rule;
    }
  }
  return null;
}

/**
 * @param {string} html
 * @param {string} url  落地页的最终地址
 * @param {Rule[]} rules
 * @param {string} [doi]  给了才会按规则模板生成第二个候选地址
 * @returns {Analysis}
 */
export function analyzePage(html, url, rules, doi) {
  if (detectChallenge(html, url)) return { kind: "challenge", pdfUrls: [] };
  const rule = matchRule(hostOf(url), rules);
  const meta = extractPdfMeta(html, url);
  const denied = classifyDenied(html, rule, meta !== null);
  if (denied === "login_required") return { kind: "login", pdfUrls: [] };
  if (denied === "no_access") return { kind: "denied", pdfUrls: [] };
  /** @type {PdfCandidate[]} */
  const pdfUrls = [];
  if (meta) pdfUrls.push({ url: meta, method: "meta" });
  const tpl = rule?.pdf_url_template;
  if (tpl && doi) {
    const filled = tpl.split("{doi}").join(doi);
    if (!pdfUrls.some((c) => c.url === filled)) {
      const cand = /** @type {PdfCandidate} */ ({ url: filled, method: "template" });
      if (rule?.prefer_template) pdfUrls.unshift(cand);
      else pdfUrls.push(cand);
    }
  }
  return { kind: "ok", pdfUrls };
}

// 常见的多段公共后缀；没有完整的公共后缀表，宁可判成"不是同一域"而拒绝。
const MULTI_SUFFIX = new Set([
  "co.uk", "ac.uk", "org.uk", "gov.uk", "com.cn", "edu.cn", "ac.cn", "org.cn", "gov.cn",
  "com.au", "edu.au", "co.jp", "ac.jp", "co.kr", "ac.kr", "com.hk", "com.tw", "co.in", "ac.in",
  "com.br", "co.za",
]);

/**
 * @param {string} host
 * @returns {string}
 */
export function registrableDomain(host) {
  const h = host.toLowerCase().replace(/\.+$/, "");
  if (/^[\d.]+$/.test(h) || h.includes(":")) return h; // IP 地址
  const labels = h.split(".");
  if (labels.length <= 2) return h;
  const last2 = labels.slice(-2).join(".");
  return MULTI_SUFFIX.has(last2) ? labels.slice(-3).join(".") : last2;
}

/**
 * PDF 地址必须是 https，且与落地页同一可注册域，或在该规则的主机之内。
 * @param {string} pdfUrl
 * @param {string} landingUrl
 * @param {Rule | null} rule
 * @returns {boolean}
 */
export function pdfUrlAllowed(pdfUrl, landingUrl, rule) {
  let u;
  try {
    u = new URL(pdfUrl);
  } catch {
    return false;
  }
  if (u.protocol !== "https:") return false;
  const host = u.hostname.toLowerCase();
  const landing = hostOf(landingUrl);
  if (landing && registrableDomain(host) === registrableDomain(landing)) return true;
  if (rule) {
    return rule.hosts.some((raw) => {
      const rh = raw.trim().toLowerCase();
      return host === rh || host.endsWith("." + rh);
    });
  }
  return false;
}
