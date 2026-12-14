// @ts-check
// 编排逻辑：会话内的标签页跟踪、页面判定、claim、取 PDF、暂停与恢复（规格 08b 第 5 节）。
// chrome.* 与 fetch 全部从 deps 注入，background.js 只负责装配，测试用替身。

import { analyzePage, hostOf, matchRule, pdfUrlAllowed } from "./analyze.js";
import { createAutologin } from "./autologin.js";
import { declaredTooLarge, downloadLooksPdf, hasPdfMagic, readBounded } from "./limits.js";
import {
  authHeaders,
  buildClaim,
  buildReport,
  doiFromDoiOrgUrl,
  doiToFilename,
  endpoint,
  parseClaim,
  parsePdfResult,
  parseSession,
  pdfHeaders,
} from "./protocol.js";

export const STATE_KEY = "papernest_state";
export const MIN_RETRY_S = 30; // MV3 定时器的实际下限，也避免对软件空转
export const DOWNLOAD_WAIT_S = 180; // download 取法等浏览器下完的上限（规格 09 第 0.1 节），计时用 chrome.alarms

/**
 * @typedef {Object} Config
 * @property {number} port
 * @property {string} token
 * @property {"fetch" | "download"} fetchMode
 */

/**
 * @typedef {Object} Deps
 * @property {() => Promise<Config | null>} getConfig  没有令牌返回 null
 * @property {typeof fetch} fetch
 * @property {{get: (key: string) => Promise<any>, set: (key: string, value: any) => Promise<void>}} storage  storage.session
 * @property {(tabId: number) => Promise<{html: string, url: string}>} readPage  executeScript(snapshotPage) 的封装
 * @property {(url: string) => Promise<boolean>} hasHostAccess  该地址所在主机是否已授权
 * @property {(options: {url: string, filename: string, conflictAction: string}) => Promise<number | undefined>} download  返回 downloadId
 * @property {(id: number) => Promise<{state?: string, mime?: string, filename?: string, error?: string} | undefined>} searchDownload  downloads.search({id}) 的封装
 * @property {(id: string, message: string) => Promise<void>} notify
 * @property {(text: string) => Promise<void>} setBadge
 * @property {{set: (name: string, delayMs: number) => void, clear: (name: string) => void}} timers
 * @property {{tabs: {update: Function, reload: Function}, scripting: {executeScript: Function}}} [chrome]  自动登录用，缺省则自动登录不可用
 * @property {() => number} [now]
 * @property {(msg: string) => void} [log]  诊断日志：只写 DOI、主机、步骤与判定，不写令牌、页面内容与查询串
 */

/**
 * @typedef {Object} Entry
 * @property {string} doi
 * @property {string} session
 * @property {"landing" | "challenge" | "held" | "waiting" | "working" | "login" | "login_wait"} stage
 * @property {string} [url]       最近一次完成导航的地址
 * @property {string} [landing]   判定为 ok 时的落地页地址
 * @property {import("./analyze.js").PdfCandidate[]} [urls]
 * @property {number} [maxBytes]
 * @property {boolean} [loggedIn]  本篇已走过一次自动登录；之后仍要登录或无权访问就报 no_access，不再登录
 * @property {{started: number, submitted: boolean, awaiting?: "captcha" | "second_factor" | null, requested?: boolean, settleDoc?: string, left?: boolean, back?: string}} [login]  left：导去入口后已离开过出版商主机（之后回到出版商才算登录完成）；back：登录前的文章页，登录成功后回到这里重新判定
 */

/**
 * @typedef {Object} State
 * @property {Record<string, Entry>} tracked  键是 tabId
 * @property {null | {tabId: number, doi: string}} challenge  全局暂停：哪个标签页在等人机验证
 * @property {Record<string, DownloadWait>} [downloads]  键是 downloadId
 * @property {{session: string, failed: boolean, begun: string[]}} [login]  自动登录的会话级记录：失败后不再 begin，每篇至多一次
 */

/**
 * 浏览器下载中的一篇：只记本扩展发起的 downloadId，onChanged 里不在这里的 id 一律忽略。
 * @typedef {Object} DownloadWait
 * @property {string} doi
 * @property {string} host
 * @property {"meta" | "template"} method
 * @property {import("./analyze.js").PdfCandidate[]} rest  尚未尝试的候选
 * @property {number} [tabId]  发起下载的标签页：下完前保持跟踪，取回的不是 PDF 时可转去自动登录
 */

/**
 * @typedef {Object} Failure
 * @property {string} outcome
 * @property {"meta" | "template"} method
 * @property {string} [detail]
 * @property {number} [httpStatus]
 */

/** @param {Deps} deps */
export function createOrchestrator(deps) {
  /** @type {Promise<State> | null} */
  let statePromise = null;

  const log = (/** @type {string} */ msg) => deps.log?.(`[PaperNest] ${msg}`);

  const getState = () => {
    statePromise ??= deps.storage.get(STATE_KEY).then(
      (s) => /** @type {State} */ (s && typeof s === "object" && s.tracked ? s : { tracked: {}, challenge: null }),
    );
    return statePromise;
  };
  const save = async () => deps.storage.set(STATE_KEY, await getState());

  /**
   * @param {Config} cfg
   * @param {string} method
   * @param {string} path
   * @param {unknown} [body]
   * @returns {Promise<{status: number, json: unknown} | null>}  连不上返回 null
   */
  async function api(cfg, method, path, body) {
    try {
      const init = /** @type {RequestInit} */ ({
        method,
        headers: { ...authHeaders(cfg.token), ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const resp = await deps.fetch(endpoint(cfg.port, path), init);
      /** @type {unknown} */
      let json = null;
      try {
        json = await resp.json();
      } catch {
        json = null;
      }
      return { status: resp.status, json };
    } catch {
      return null;
    }
  }

  /** @param {Config} cfg */
  async function fetchSession(cfg) {
    const r = await api(cfg, "GET", "/v1/session");
    if (!r || r.status !== 200) return null;
    return parseSession(r.json);
  }

  /**
   * @param {Config} cfg
   * @param {{doi: string}} e
   * @param {string} host
   * @param {string} outcome
   * @param {{detail?: string, method?: "meta" | "template", httpStatus?: number}} [extra]
   */
  async function report(cfg, e, host, outcome, extra = {}) {
    await api(cfg, "POST", "/v1/report", buildReport({ doi: e.doi, outcome, host, ...extra }));
  }

  /** @param {number} tabId */
  async function untrack(tabId) {
    const st = await getState();
    delete st.tracked[String(tabId)];
    deps.timers.clear(`claim:${tabId}`);
    autologin.clearTimers(tabId);
    await save();
  }

  async function untrackAll() {
    const st = await getState();
    for (const id of Object.keys(st.tracked)) {
      deps.timers.clear(`claim:${id}`);
      autologin.clearTimers(Number(id));
    }
    st.tracked = {};
    await save();
  }

  const autologin = createAutologin({
    deps: {
      chrome: /** @type {any} */ (deps.chrome),
      hasHostAccess: deps.hasHostAccess,
      notify: deps.notify,
      setBadge: deps.setBadge,
      timers: deps.timers,
      now: deps.now,
    },
    getState,
    save,
    getConfig: () => deps.getConfig(),
    fetchSession,
    api,
    report,
    untrack,
    resume: (tabId, url) => process(tabId, url),
    log,
  });

  /**
   * 5.2 步骤 1-3：doi.org 主框架导航开始。会话外什么都不做，也不记下标签页。
   * @param {number} tabId
   * @param {string} url
   */
  async function onDoiNavigation(tabId, url) {
    const doi = doiFromDoiOrgUrl(url);
    if (!doi) return;
    const cfg = await deps.getConfig();
    if (!cfg) return;
    const s = await fetchSession(cfg);
    if (!s || s.paused) return;
    const item = s.items.find((i) => i.doi === doi);
    if (!item || item.state !== "pending") return;
    const st = await getState();
    for (const [id, other] of Object.entries(st.tracked)) {
      if (other.doi === doi && id !== String(tabId)) return; // 同一 DOI 只跟踪最先出现的标签页
    }
    st.tracked[String(tabId)] = { doi, session: s.session, stage: "landing" };
    await save();
    log(`跟踪 tab=${tabId} ${doi}`);
  }

  /**
   * 5.2 步骤 4：被跟踪标签页的主框架导航完成。
   * @param {number} tabId
   * @param {string} url
   * @param {string} [documentId]  自动登录注入脚本用，绑定到这次完成的文档
   */
  async function onCompleted(tabId, url, documentId) {
    const st = await getState();
    const e = st.tracked[String(tabId)];
    if (!e) return;
    const host = hostOf(url);
    if (!host || host === "doi.org") return;
    log(`页面完成 tab=${tabId} ${e.doi} host=${host} stage=${e.stage}`);
    if (e.stage === "login") return autologin.onNav(tabId, url, documentId);
    if (e.stage === "working" || e.stage === "waiting" || e.stage === "login_wait") return;
    await process(tabId, url);
  }

  /**
   * @param {number} tabId
   * @param {string} url
   */
  async function process(tabId, url) {
    const st = await getState();
    const e = st.tracked[String(tabId)];
    if (!e) return;
    e.url = url;
    const host = hostOf(url);
    const cfg = await deps.getConfig();
    if (!cfg) return untrack(tabId);
    const s = await fetchSession(cfg);
    const item = s?.items.find((i) => i.doi === e.doi);
    if (!s || s.paused || s.session !== e.session || !item || item.state !== "pending") {
      log(`停止跟踪 tab=${tabId} ${e.doi}：会话已变（paused=${Boolean(s?.paused)} state=${item?.state}）`);
      return untrack(tabId);
    }
    if (!(await deps.hasHostAccess(url))) {
      log(`未授权主机 tab=${tabId} ${host}`);
      await report(cfg, e, host, "no_pdf_link", { detail: "该网站未授权" });
      return untrack(tabId);
    }
    if (st.challenge && st.challenge.tabId !== tabId) {
      log(`等待人机验证解除 tab=${tabId} ${e.doi}（验证页在 tab=${st.challenge.tabId}）`);
      e.stage = "held"; // 全局暂停期间其他标签页不 claim、不请求
      return save();
    }
    /** @type {{html: string, url: string}} */
    let snap;
    try {
      snap = await deps.readPage(tabId);
    } catch {
      await report(cfg, e, host, "network", { detail: "读取页面失败" });
      return untrack(tabId);
    }
    const landingHost = hostOf(snap.url) || host;
    const rule = matchRule(landingHost, s.rules);
    const label = rule?.name ?? landingHost;
    const res = analyzePage(snap.html, snap.url, s.rules, e.doi);
    log(`判定 tab=${tabId} ${e.doi} host=${landingHost} kind=${res.kind} 候选=${res.pdfUrls.length} 标题=${(/<title[^>]*>([^<]{0,60})/i.exec(snap.html)?.[1] ?? "").trim()}`);

    if (res.kind === "challenge") {
      if (!st.challenge) {
        st.challenge = { tabId, doi: e.doi };
        deps.timers.set(`challenge:${tabId}`, s.challenge_wait_s * 1000);
        await deps.setBadge("!");
        await deps.notify("challenge", `${label} 要求人机验证，请在该页面完成`);
      }
      e.stage = "challenge";
      return save();
    }
    if (st.challenge?.tabId === tabId) await releaseChallenge(st);

    if ((res.kind === "login" || res.kind === "denied") && e.loggedIn) {
      // 登录之后仍无权访问：学校没订阅，不再登录（规格 08c 5.3 第 4 步）
      await report(cfg, e, landingHost, "no_access", { detail: "已登录但该机构无权访问" });
      return untrack(tabId);
    }
    if ((res.kind === "login" || res.kind === "denied") && s.autologin) {
      const taken = await autologin.begin({ cfg, s, tabId, e, landing: snap.url, host: landingHost, label });
      if (taken) return;
    }
    if (res.kind === "login") {
      await report(cfg, e, landingHost, "login_required", { detail: "页面要求登录" });
      await deps.notify("login", `${label} 需要登录，已暂停；请在 Edge 里处理后重新运行 acquire assist`);
      return untrack(tabId);
    }
    if (res.kind === "denied") {
      await report(cfg, e, landingHost, "no_access", { detail: "页面提示无权限" });
      return untrack(tabId);
    }
    const urls = res.pdfUrls.filter((c) => pdfUrlAllowed(c.url, snap.url, rule));
    if (urls.length === 0) {
      await report(cfg, e, landingHost, "no_pdf_link", { detail: "页面没有可用的 PDF 地址" });
      return untrack(tabId);
    }
    e.landing = snap.url;
    e.urls = urls;
    e.maxBytes = s.max_bytes;
    await save();
    return claimAndFetch(tabId);
  }

  /** @param {State} st */
  async function releaseChallenge(st) {
    if (st.challenge) deps.timers.clear(`challenge:${st.challenge.tabId}`);
    st.challenge = null;
    await deps.setBadge("");
    await save();
    for (const [id, other] of Object.entries(st.tracked)) {
      if (other.stage === "held" && other.url) {
        other.stage = "landing";
        await process(Number(id), other.url);
      }
    }
  }

  /** @param {number} tabId */
  async function claimAndFetch(tabId) {
    const st = await getState();
    const e = st.tracked[String(tabId)];
    if (!e || !e.urls || !e.landing) return;
    const cfg = await deps.getConfig();
    if (!cfg) return untrack(tabId);
    const landingHost = hostOf(e.landing);
    e.stage = "working";
    await save();
    const r = await api(cfg, "POST", "/v1/claim", buildClaim(e.doi, landingHost));
    const decision = r && r.status === 200 ? parseClaim(r.json) : null;
    log(`claim tab=${tabId} ${e.doi} → ${r ? r.status : "连不上"} ${JSON.stringify(decision)}`);
    if (!decision) return untrack(tabId); // 没有拿到 go：不 fetch
    if (decision.go) return fetchPdfs(cfg, tabId, e);
    if ("stop" in decision) {
      await deps.notify(
        "stop",
        decision.stop === "quota" ? "今日额度已用完" : "软件已暂停自动下载，处理后请重新运行 acquire assist",
      );
      return untrack(tabId);
    }
    e.stage = "waiting";
    await save();
    deps.timers.set(`claim:${tabId}`, Math.max(decision.retry_after_s, MIN_RETRY_S) * 1000);
  }

  /**
   * 拿到 go 之后：至多 2 个地址，第一个通过的交给软件；或按备选模式交给浏览器下载。
   * @param {Config} cfg
   * @param {number} tabId
   * @param {Entry} e
   */
  async function fetchPdfs(cfg, tabId, e) {
    const urls = (e.urls ?? []).slice(0, 2);
    const landing = e.landing ?? "";
    const landingHost = hostOf(landing);
    const maxBytes = e.maxBytes ?? 0;

    if (cfg.fetchMode === "download") {
      return startDownload(cfg, { doi: e.doi, host: landingHost, rest: urls, tabId });
    }

    /** @type {{outcome: string, method: "meta" | "template", status?: number}} */
    let last = { outcome: "not_pdf", method: urls[0].method };
    for (const cand of urls) {
      const got = await attempt(cand.url, landing, maxBytes);
      if (got.ok) {
        const posted = await postPdf(cfg, e, cand, got.data);
        if (!posted) {
          await report(cfg, e, landingHost, "network", { method: cand.method, detail: "交付失败" });
        }
        return untrack(tabId);
      }
      last = { outcome: got.outcome, method: cand.method, status: got.status };
      if (got.outcome === "too_large") break;
    }
    if (last.outcome === "not_pdf" && (await loginAfterNotPdf(cfg, tabId))) return;
    await report(cfg, e, landingHost, last.outcome, { method: last.method, httpStatus: last.status });
    return untrack(tabId);
  }

  /**
   * download 取法（规格 09 第 0.1 节）：交给浏览器下载一个候选，登记 downloadId 与截止闹钟，
   * 之后由 onDownloadChanged 或闹钟接着处理。登记在 storage.session 里，service worker 被回收也能恢复。
   * @param {Config} cfg
   * @param {DownloadWait} d  rest 是尚未尝试的候选
   * @param {Failure} [prev]  上一个候选的失败，没有候选可试时作为本篇结论
   */
  async function startDownload(cfg, d, prev) {
    /** @type {Failure | undefined} */
    let last = prev;
    const rest = [...d.rest];
    while (rest.length > 0) {
      const cand = /** @type {import("./analyze.js").PdfCandidate} */ (rest.shift());
      /** @type {number | undefined} */
      let id;
      try {
        id = await deps.download({
          url: cand.url,
          filename: `PaperNest/${doiToFilename(d.doi)}.pdf`,
          conflictAction: "uniquify",
        });
      } catch {
        id = undefined;
      }
      if (typeof id !== "number") {
        last = { outcome: "network", method: cand.method, detail: "浏览器下载失败" };
        continue;
      }
      const st = await getState();
      (st.downloads ??= {})[String(id)] = { doi: d.doi, host: d.host, method: cand.method, rest, tabId: d.tabId };
      await save();
      deps.timers.set(`download:${id}`, DOWNLOAD_WAIT_S * 1000);
      log(`下载 id=${id} ${d.doi} host=${d.host}`);
      // 事件可能早于上面的登记到达，或 service worker 重启时漏了：登记后主动看一眼
      const item = await deps.searchDownload(id).catch(() => undefined);
      if (item?.state === "complete" || item?.state === "interrupted") await settleDownload(id, item);
      return;
    }
    if (last?.outcome === "not_pdf" && d.tabId !== undefined && (await loginAfterNotPdf(cfg, d.tabId))) return;
    if (last) await report(cfg, { doi: d.doi }, d.host, last.outcome, { method: last.method, detail: last.detail, httpStatus: last.httpStatus });
    if (d.tabId !== undefined) await untrack(d.tabId);
  }

  /**
   * 规格 08c 5.2 第 2 条：ACS、Wiley 的未登录文章页也带 citation_pdf_url，落地页判成 ok，
   * 取回来却是网页。此时若本篇还没登录过、会话启用了自动登录，就当"要登录"走一次 begin（soft）。
   * 返回 true 表示已接手；false 表示请照原结论 report。
   * @param {Config} cfg
   * @param {number} tabId
   */
  async function loginAfterNotPdf(cfg, tabId) {
    const st = await getState();
    const e = st.tracked[String(tabId)];
    if (!e || e.loggedIn || !e.landing) return false;
    const s = await fetchSession(cfg);
    const item = s?.items.find((i) => i.doi === e.doi);
    if (!s || !s.autologin || s.paused || s.session !== e.session) return false;
    if (item?.state !== "pending" && item?.state !== "claimed") return false;
    const host = hostOf(e.landing);
    const label = matchRule(host, s.rules)?.name ?? host;
    log(`取回的不是 PDF，试自动登录 tab=${tabId} ${e.doi} host=${host}`);
    return autologin.begin({ cfg, s, tabId, e, landing: e.landing, host, label, soft: true });
  }

  /**
   * downloads.onChanged 的 state 变化。不是本扩展登记的 downloadId 直接忽略。
   * @param {number} id
   * @param {string | undefined} state
   */
  async function onDownloadChanged(id, state) {
    if (state !== "complete" && state !== "interrupted") return;
    const st = await getState();
    if (!st.downloads?.[String(id)]) return;
    await settleDownload(id);
  }

  /**
   * @param {number} id
   * @param {{state?: string, mime?: string, filename?: string, error?: string}} [known]
   */
  async function settleDownload(id, known) {
    const st = await getState();
    const d = st.downloads?.[String(id)];
    if (!d) return; // 已处理过（事件与主动查询可能各来一次）
    delete st.downloads?.[String(id)]; // 与上一行之间没有 await：同一 id 只会被一方接手
    deps.timers.clear(`download:${id}`);
    await save();
    const cfg = await deps.getConfig();
    if (!cfg) return;
    const item = known ?? (await deps.searchDownload(id).catch(() => undefined));
    /** @type {Failure} */
    let fail;
    if (item?.state === "complete" && downloadLooksPdf(item)) {
      log(`下载完成 id=${id} ${d.doi}`);
      await report(cfg, { doi: d.doi }, d.host, "handoff", { method: d.method });
      if (d.tabId !== undefined) await untrack(d.tabId);
      return;
    }
    if (item?.state === "complete") {
      fail = { outcome: "not_pdf", method: d.method, detail: "下载的不是 PDF" };
    } else {
      const err = item?.error ?? "UNKNOWN";
      fail = { outcome: "not_pdf", method: d.method, detail: `下载被中断（${err}）` };
      if (err === "SERVER_FORBIDDEN") fail.httpStatus = 403;
      else if (err === "SERVER_UNAUTHORIZED") fail.httpStatus = 401;
    }
    log(`下载未通过 id=${id} ${d.doi} ${fail.detail}`);
    return startDownload(cfg, d, fail);
  }

  /**
   * @param {string} url
   * @param {string} landing
   * @param {number} maxBytes
   * @returns {Promise<{ok: true, data: Uint8Array} | {ok: false, outcome: string, status?: number}>}
   */
  async function attempt(url, landing, maxBytes) {
    let resp;
    try {
      resp = await deps.fetch(url, { credentials: "include", redirect: "follow", referrer: landing });
    } catch {
      return { ok: false, outcome: "network" };
    }
    if (!resp.ok) return { ok: false, outcome: "not_pdf", status: resp.status };
    if (declaredTooLarge(resp.headers.get("content-length"), maxBytes)) {
      return { ok: false, outcome: "too_large", status: resp.status };
    }
    /** @type {Uint8Array} */
    let data;
    try {
      if (resp.body) {
        const read = await readBounded(resp.body, maxBytes);
        if (!read.ok) return { ok: false, outcome: "too_large", status: resp.status };
        data = read.data;
      } else {
        data = new Uint8Array(await resp.arrayBuffer());
        if (data.length > maxBytes) return { ok: false, outcome: "too_large", status: resp.status };
      }
    } catch {
      return { ok: false, outcome: "network", status: resp.status };
    }
    if (!hasPdfMagic(data)) return { ok: false, outcome: "not_pdf", status: resp.status };
    return { ok: true, data };
  }

  /**
   * @param {Config} cfg
   * @param {Entry} e
   * @param {import("./analyze.js").PdfCandidate} cand
   * @param {Uint8Array} data
   * @returns {Promise<boolean>}  接收端是否给出了有效结论
   */
  async function postPdf(cfg, e, cand, data) {
    try {
      const resp = await deps.fetch(endpoint(cfg.port, "/v1/pdf"), {
        method: "POST",
        headers: pdfHeaders(cfg.token, e.doi, cand.method, hostOf(cand.url)),
        body: /** @type {BodyInit} */ (/** @type {unknown} */ (data)),
      });
      if (resp.status !== 200) return false;
      return parsePdfResult(await resp.json()) !== null;
    } catch {
      return false;
    }
  }

  /**
   * 定时器到点（claim 重试、人机验证超时）。
   * @param {string} name
   */
  async function onTimer(name) {
    const st = await getState();
    const [kind, idText] = name.split(":");
    if (kind === "download") {
      const d = st.downloads?.[idText];
      if (!d) return;
      delete st.downloads?.[idText];
      await save();
      const dcfg = await deps.getConfig();
      log(`下载超时 id=${idText} ${d.doi}`);
      // 文件之后若下完，仍由软件的监视目录接住；扩展不取消、不删除下载
      if (dcfg) await report(dcfg, { doi: d.doi }, d.host, "timeout", { method: d.method });
      if (d.tabId !== undefined) await untrack(d.tabId);
      return;
    }
    const tabId = Number(idText);
    if (kind === "login" || kind === "settle" || kind === "lwait" || kind === "lchal") return autologin.onTimer(kind, tabId);
    const e = st.tracked[idText];
    const cfg = await deps.getConfig();
    log(`定时器 ${name} stage=${e?.stage}`);
    if (kind === "claim") {
      if (!e || e.stage !== "waiting" || !cfg) return;
      const s = await fetchSession(cfg);
      const item = s?.items.find((i) => i.doi === e.doi);
      if (!s || s.paused || s.session !== e.session || !item || item.state !== "pending") return untrack(tabId);
      if (st.challenge) {
        e.stage = "held";
        return save();
      }
      return claimAndFetch(tabId);
    }
    if (kind === "challenge") {
      if (st.challenge?.tabId !== tabId) return;
      if (e && cfg) {
        await report(cfg, e, hostOf(e.url ?? ""), "challenge", { detail: "人机验证未在时限内完成" });
      }
      st.challenge = null;
      await deps.notify("paused", "已暂停，处理后请重新运行 acquire assist");
      return untrackAll();
    }
  }

  /** @param {number} tabId */
  async function onTabRemoved(tabId) {
    const st = await getState();
    if (st.challenge?.tabId === tabId) await releaseChallenge(st);
    if (st.tracked[String(tabId)]) {
      await autologin.onTabRemoved(tabId);
      await untrack(tabId);
    }
  }

  return { onDoiNavigation, onCompleted, onTimer, onTabRemoved, onDownloadChanged, getState };
}
