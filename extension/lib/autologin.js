// @ts-check
// 登录编排（规格 08c 第 5.3 节）：落地页要登录或无权访问时，把跟踪的标签页导到接收端给的机构登录入口，
// 在学校认证主机上填账号密码并提交，回到出版商页面后交回 8b 的流程。
// chrome.* 从 deps.chrome 注入，网络与存储走编排器传进来的函数；background.js 只装配。
// 凭据只活在 handleAuthPage 一次调用的局部变量里：不进存储、日志、report、通知。

import { hostOf, matchRule } from "./analyze.js";
import { BASE_LOGIN_CFG, fillAndSubmit, inspectLoginPage, parseCredentialsResponse } from "./login_inject.js";
import { buildLoginBegin, buildLoginResult, parseLoginBegin } from "./protocol.js";

export const LOGIN_POLL_S = 30; // wait 状态下查 /v1/session 的间隔，MV3 闹钟的实际下限
const AUTH_TIMER_KINDS = ["login", "settle", "lwait", "lchal"];

/**
 * 与 Python 同口径（共享样例 tests/fixtures/sso_cases.json 的 allowed 部分）：
 * https、无端口、无用户信息，主机等于规则主机或其子域。
 * @param {string} url
 * @param {string[]} ruleHosts
 * @returns {boolean}
 */
export function ssoUrlAllowed(url, ruleHosts) {
  if (typeof url !== "string" || /^https:\/\/[^/?#]*@/i.test(url)) return false;
  let u;
  try {
    u = new URL(url);
  } catch {
    return false;
  }
  if (u.protocol !== "https:" || u.port !== "") return false;
  const host = u.hostname.toLowerCase().replace(/\.+$/, "");
  if (!host) return false;
  return ruleHosts.some((raw) => {
    const rh = raw.trim().toLowerCase();
    return rh !== "" && (host === rh || host.endsWith("." + rh));
  });
}

/**
 * 认证页判定：https、无端口，主机与配置逐字相等（配置里带大写则永不匹配，宁可不动）。
 * @param {string} url
 * @param {string} authHost
 */
export function isAuthPage(url, authHost) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" && u.port === "" && authHost !== "" && u.hostname === authHost;
  } catch {
    return false;
  }
}

/**
 * @typedef {Object} AutologinDeps
 * @property {{tabs: {update: Function, reload: Function}, scripting: {executeScript: Function}}} chrome
 * @property {(url: string) => Promise<boolean>} hasHostAccess
 * @property {(id: string, message: string) => Promise<void>} notify
 * @property {(text: string) => Promise<void>} setBadge
 * @property {{set: (name: string, delayMs: number) => void, clear: (name: string) => void}} timers
 * @property {() => number} [now]
 */

/**
 * 编排器传进来的内部能力。
 * @typedef {Object} Ctx
 * @property {AutologinDeps} deps
 * @property {() => Promise<any>} getState
 * @property {() => Promise<void>} save
 * @property {() => Promise<any>} getConfig
 * @property {(cfg: any) => Promise<import("./protocol.js").SessionInfo | null>} fetchSession
 * @property {(cfg: any, method: string, path: string, body?: unknown) => Promise<{status: number, json: unknown} | null>} api
 * @property {(cfg: any, e: {doi: string}, host: string, outcome: string, extra?: any) => Promise<void>} report
 * @property {(tabId: number) => Promise<void>} untrack
 * @property {(tabId: number, url: string) => Promise<void>} resume  登录成功后交回落地页判定
 * @property {(msg: string) => void} log
 */

/** @param {Ctx} ctx */
export function createAutologin(ctx) {
  const { deps } = ctx;
  const now = () => (deps.now ? deps.now() : Date.now());
  const chromeApi = deps.chrome;

  /** @param {number} tabId */
  function clearTimers(tabId) {
    for (const k of AUTH_TIMER_KINDS) deps.timers.clear(`${k}:${tabId}`);
  }

  /**
   * @param {any} st
   * @param {string} session
   * @returns {{session: string, failed: boolean, begun: string[]}}
   */
  function loginRecord(st, session) {
    if (!st.login || st.login.session !== session) st.login = { session, failed: false, begun: [] };
    return st.login;
  }

  /** 会话是否仍有效；无效时已停止跟踪 */
  async function sessionFor(tabId, e) {
    const cfg = await ctx.getConfig();
    if (!cfg) {
      await ctx.untrack(tabId);
      return null;
    }
    const s = await ctx.fetchSession(cfg);
    const item = s?.items.find((i) => i.doi === e.doi);
    if (!s || s.paused || s.session !== e.session || !item || item.state !== "pending") {
      ctx.log(`登录中止 tab=${tabId} ${e.doi}：会话已变（paused=${Boolean(s?.paused)}）`);
      if (e.login?.awaiting) await deps.setBadge("");
      await ctx.untrack(tabId);
      return null;
    }
    return { cfg, s };
  }

  /**
   * @param {any} cfg
   * @param {{doi: string}} e
   * @param {string} outcome
   * @param {string} [detail]
   */
  async function sendResult(cfg, e, outcome, detail) {
    await ctx.api(cfg, "POST", "/v1/login/result", buildLoginResult(e.doi, outcome, detail));
  }

  /**
   * 结束本次登录：告知接收端（它负责整批暂停），本会话不再自动提交。
   * @param {{cfg: any, s: import("./protocol.js").SessionInfo, tabId: number, e: any, outcome: string, detail: string, say: string}} p
   */
  async function giveUp(p) {
    const st = await ctx.getState();
    loginRecord(st, p.s.session).failed = true;
    if (p.e.login?.awaiting) await deps.setBadge("");
    await sendResult(p.cfg, p.e, p.outcome, p.detail);
    await deps.notify("login", p.say);
    ctx.log(`登录结束 ${p.e.doi} outcome=${p.outcome} ${p.detail}`);
    await ctx.untrack(p.tabId);
  }

  /**
   * 5.3 第 1 步。返回 true 表示已接手（导航、等待或已 report）；false 表示请调用方按 8b 原路处理。
   * soft：由"取回的不是 PDF"触发（5.2 第 2 条）。此时 stop 不 report、交回调用方照原结论报；
   * already_logged_in 说明这家刚在本会话登录过，本篇可能是在那之前取的，重载重取一次。
   * @param {{cfg: any, s: import("./protocol.js").SessionInfo, tabId: number, e: any, landing: string, host: string, label: string, soft?: boolean}} p
   */
  async function begin(p) {
    const { cfg, s, tabId, e, landing, host, label, soft } = p;
    const al = s.autologin;
    if (!al) return false;
    const st = await ctx.getState();
    const rec = loginRecord(st, s.session);
    if (rec.failed || rec.begun.includes(e.doi)) return false; // 失败后同会话不再 begin，每篇至多一次
    const r = await ctx.api(cfg, "POST", "/v1/login/begin", buildLoginBegin(e.doi, host, landing));
    const decision = r && r.status === 200 ? parseLoginBegin(r.json) : null;
    ctx.log(`login/begin tab=${tabId} ${e.doi} → ${r ? r.status : "连不上"} ${decision ? ("go" in decision && decision.go ? "go" : JSON.stringify(decision)) : "无效"}`);
    if (!decision) return false;
    if (!decision.go) {
      if (soft && !("wait" in decision)) {
        if (decision.stop !== "already_logged_in") return false;
        e.stage = "landing";
        e.loggedIn = true;
        await ctx.save();
        ctx.log(`本会话已登录过该出版商，重取一次 tab=${tabId} ${e.doi}`);
        await chromeApi.tabs.reload(tabId);
        return true;
      }
      if ("wait" in decision) {
        e.stage = "login_wait";
        e.login = { started: now(), submitted: false, awaiting: null };
        await ctx.save();
        deps.timers.set(`lwait:${tabId}`, LOGIN_POLL_S * 1000);
        return true;
      }
      if (decision.stop === "already_logged_in") {
        await ctx.report(cfg, e, host, "no_access", { detail: "已登录但该机构无权访问" });
      } else {
        await ctx.report(cfg, e, host, "login_required", { detail: "页面要求登录" });
        await deps.notify("login", `${label} 需要登录，已暂停；请在 Edge 里处理后重新运行 acquire assist`);
      }
      await ctx.untrack(tabId);
      return true;
    }
    rec.begun.push(e.doi);
    const rule = matchRule(host, s.rules);
    if (!rule || !ssoUrlAllowed(decision.sso_url, rule.hosts)) {
      // 接收端已把本篇记成 running：必须告知，否则别的篇会一直等
      await giveUp({ cfg, s, tabId, e, outcome: "timeout", detail: "入口地址未通过校验", say: `${label} 的机构登录入口地址不可信，已暂停` });
      return true;
    }
    e.stage = "login";
    e.login = { started: now(), submitted: false, awaiting: null, back: landing };
    await ctx.save();
    deps.timers.set(`login:${tabId}`, al.login_wait_s * 1000);
    try {
      await chromeApi.tabs.update(tabId, { url: decision.sso_url });
    } catch {
      await giveUp({ cfg, s, tabId, e, outcome: "timeout", detail: "无法导航标签页", say: "无法打开机构登录页，已暂停" });
    }
    return true;
  }

  /**
   * stage=login 的标签页主框架导航完成（5.3 第 2、3、4 步）。
   * @param {number} tabId
   * @param {string} url
   * @param {string | undefined} documentId
   */
  async function onNav(tabId, url, documentId) {
    const st = await ctx.getState();
    const e = st.tracked[String(tabId)];
    if (!e || e.stage !== "login") return;
    const ok = await sessionFor(tabId, e);
    if (!ok || !ok.s.autologin) return ok ? ctx.untrack(tabId) : undefined;
    const { cfg, s } = ok;
    const host = hostOf(url);
    if (isAuthPage(url, s.autologin.auth_host)) {
      if (e.login && !e.login.left) {
        e.login.left = true;
        await ctx.save();
      }
      return handleAuthPage(tabId, e, cfg, s, url, documentId);
    }
    if (matchRule(host, s.rules) && !e.login?.left) {
      // 入口本身在出版商主机上（Wiley/Science 的 ssostart、ACS 的 Shibboleth.sso）：还没离开过出版商，不算回来
      ctx.log(`登录入口页 tab=${tabId} ${e.doi} host=${host}`);
      return;
    }
    if (matchRule(host, s.rules)) {
      // 回到出版商主机：登录成功（或用户已完成验证码、二次验证）
      clearTimers(tabId);
      if (e.login?.awaiting) await deps.setBadge("");
      await sendResult(cfg, e, "ok");
      const back = e.login?.back;
      e.stage = "landing";
      e.loggedIn = true;
      e.login = undefined;
      await ctx.save();
      ctx.log(`登录回到出版商 tab=${tabId} ${e.doi} host=${host}`);
      // 第一个回到出版商的页常是 SSO 回跳的中转页，机构会话还没完全生效（10d ★ 验收：ACS 403、Wiley 取回网页）。
      // 回原文章页重新走一遍判定，和登录后才打开的篇目一样。
      if (back && back !== url) {
        try {
          await chromeApi.tabs.update(tabId, { url: back });
          return;
        } catch {
          // 导航不了就在当前页上继续
        }
      }
      return ctx.resume(tabId, url);
    }
    // 途经联盟发现页、学校 IdP 等：什么都不做，继续跟踪；记下已离开出版商
    if (e.login && !e.login.left) {
      e.login.left = true;
      await ctx.save();
    }
  }

  /**
   * @param {number} tabId
   * @param {number} formWaitMs
   * @param {any} cfg
   * @param {{secondFactor: string[], error: string[]}} markers
   * @param {string | undefined} documentId
   */
  async function inspect(tabId, documentId, cfg, markers, formWaitMs) {
    if (!documentId) return null;
    try {
      const res = await chromeApi.scripting.executeScript({
        target: { tabId, documentIds: [documentId] },
        func: inspectLoginPage,
        args: [cfg, markers, formWaitMs],
      });
      const out = res?.[0]?.result;
      if (!out || typeof out !== "object") return null;
      return /** @type {{hasForm: boolean, captcha: boolean, secondFactor: boolean, error: boolean}} */ (out);
    } catch {
      return null; // 文档已不在（页面已跳走）
    }
  }

  /**
   * 验证码或二次验证：停手，通知用户在该页完成；回到出版商主机后按成功处理。
   * @param {{cfg: any, s: import("./protocol.js").SessionInfo, tabId: number, e: any}} p
   * @param {"captcha" | "second_factor"} kind
   */
  async function awaitUser(p, kind) {
    const { cfg, s, tabId, e } = p;
    if (e.login?.awaiting === kind) return;
    e.login = { ...(e.login ?? {}), awaiting: kind };
    await ctx.save();
    deps.timers.clear(`login:${tabId}`);
    deps.timers.set(`lchal:${tabId}`, s.challenge_wait_s * 1000);
    await sendResult(cfg, e, kind);
    await deps.setBadge("!");
    await deps.notify("login", kind === "captcha" ? "学校认证需要验证码，请在该页完成，完成后会自动继续" : "学校认证需要二次验证，请在该页完成，完成后会自动继续");
  }

  /**
   * @param {number} tabId
   * @param {any} e
   * @param {any} cfg
   * @param {import("./protocol.js").SessionInfo} s
   * @param {string} url
   * @param {string | undefined} documentId
   */
  async function handleAuthPage(tabId, e, cfg, s, url, documentId) {
    const al = /** @type {import("./protocol.js").AutologinInfo} */ (s.autologin);
    const host = hostOf(url);
    const p = { cfg, s, tabId, e };
    if (!(await deps.hasHostAccess(url))) {
      await giveUp({ ...p, outcome: "no_permission", detail: "扩展没有认证主机的权限", say: `请在 PaperNest 扩展选项页授权 ${host}` });
      return;
    }
    const markers = { secondFactor: al.second_factor_markers ?? [], error: al.error_markers ?? [] };
    const ins = await inspect(tabId, documentId, BASE_LOGIN_CFG, markers, al.form_wait_s * 1000);
    if (!ins) return;
    ctx.log(`认证页检查 tab=${tabId} hasForm=${ins.hasForm} captcha=${ins.captcha} 二次验证=${ins.secondFactor} submitted=${Boolean(e.login?.submitted)}`);
    if (ins.captcha) return awaitUser(p, "captcha");
    if (ins.secondFactor) return awaitUser(p, "second_factor");
    if (e.login?.submitted) {
      if (ins.hasForm) await rejected(p, ins.error);
      return;
    }
    if (!ins.hasForm || e.login?.requested) return;
    e.login = { ...(e.login ?? {}), requested: true };
    await ctx.save();

    const r = await ctx.api(cfg, "POST", "/v1/login/credentials", { doi: e.doi, auth_host: al.auth_host });
    if (!r || r.status !== 200) return; // 409：接收端不认这次请求，等超时
    const creds = parseCredentialsResponse(r.json);
    if (!creds) {
      await giveUp({ ...p, outcome: "timeout", detail: "凭据响应格式不对", say: "取不到学校账号密码，已暂停" });
      return;
    }
    if (!al.second_factor_markers) {
      // 会话没带标记时，凭据响应才带来标记：填写前再看一眼，二次验证页不填
      const again = await inspect(tabId, documentId, creds.cfg, creds.markers, 0);
      if (again?.captcha) return awaitUser(p, "captcha");
      if (again?.secondFactor) return awaitUser(p, "second_factor");
    }
    /** @type {{submitted?: boolean, reason?: string} | undefined} */
    let res;
    try {
      const out = await chromeApi.scripting.executeScript({
        target: { tabId, documentIds: [/** @type {string} */ (documentId)] },
        func: fillAndSubmit,
        args: [...creds.secret, creds.cfg],
      });
      res = out?.[0]?.result;
    } catch {
      return; // 文档已不在，没有提交；凭据已用掉一次，等超时
    }
    if (!res || !res.submitted) {
      const noSubmit = res?.reason === "no_submit";
      await giveUp({
        ...p,
        outcome: "failed",
        detail: res?.reason ?? "no_form",
        say: noSubmit
          ? "找不到学校认证页的登录按钮，请在 设置 → 自动登录 → 高级 填写登录按钮选择器"
          : "找不到学校认证页的登录表单，已暂停",
      });
      return;
    }
    e.login = { ...e.login, submitted: true, settleDoc: documentId };
    await ctx.save();
    deps.timers.set(`settle:${tabId}`, creds.settleMs);
  }

  /**
   * 提交后又看到登录表单：账号或密码被拒。
   * @param {{cfg: any, s: import("./protocol.js").SessionInfo, tabId: number, e: any}} p
   * @param {boolean} errorSeen
   */
  async function rejected(p, errorSeen) {
    await giveUp({
      ...p,
      outcome: "failed",
      detail: errorSeen ? "认证页提示账号或密码错误" : "提交后仍停在登录表单",
      say: "学校账号登录失败，已暂停；请在 PaperNest 设置里检查账号密码",
    });
  }

  /**
   * 闹钟：login（总等待超时）、settle（提交后原地失败判定）、lchal（验证码等待超时）、lwait（排队等待的轮询）。
   * @param {string} kind
   * @param {number} tabId
   */
  async function onTimer(kind, tabId) {
    const st = await ctx.getState();
    const e = st.tracked[String(tabId)];
    if (!e) return;
    const ok = await sessionFor(tabId, e);
    if (!ok) return;
    const { cfg, s } = ok;
    const al = s.autologin;
    if (kind === "lwait") {
      if (e.stage !== "login_wait" || !al) return;
      if (al.state === "done") {
        e.stage = "landing";
        e.loggedIn = true;
        e.login = undefined;
        await ctx.save();
        await chromeApi.tabs.reload(tabId);
        return;
      }
      if (now() - (e.login?.started ?? now()) > al.login_wait_s * 1000) {
        await ctx.report(cfg, e, hostOf(e.url ?? ""), "login_required", { detail: "等待另一篇登录超时" });
        await ctx.untrack(tabId);
        return;
      }
      deps.timers.set(`lwait:${tabId}`, LOGIN_POLL_S * 1000);
      return;
    }
    if (e.stage !== "login") return;
    const p = { cfg, s, tabId, e };
    if (kind === "login" || kind === "lchal") {
      if (kind === "login" && e.login?.awaiting) return; // 验证码等待有自己的计时
      await giveUp({ ...p, outcome: "timeout", detail: "登录未在时限内完成", say: "学校登录未在时限内完成，已暂停；处理后请重新运行 acquire assist" });
      return;
    }
    if (kind === "settle") {
      if (!e.login?.submitted || e.login.awaiting || !al) return;
      const markers = { secondFactor: al.second_factor_markers ?? [], error: al.error_markers ?? [] };
      const ins = await inspect(tabId, e.login.settleDoc, BASE_LOGIN_CFG, markers, 0);
      if (!ins) return; // 已跳走，继续等回到出版商
      if (ins.captcha) return awaitUser(p, "captcha");
      if (ins.secondFactor) return awaitUser(p, "second_factor");
      if (ins.hasForm) await rejected(p, ins.error);
    }
  }

  /**
   * 登录中的标签页被关掉：告知接收端，免得别的篇一直排队。
   * @param {number} tabId
   */
  async function onTabRemoved(tabId) {
    const st = await ctx.getState();
    const e = st.tracked[String(tabId)];
    if (!e || e.stage !== "login") return;
    const cfg = await ctx.getConfig();
    if (!cfg) return;
    const s = await ctx.fetchSession(cfg);
    if (s) loginRecord(st, s.session).failed = true;
    if (e.login?.awaiting) await deps.setBadge("");
    await sendResult(cfg, e, "timeout", "标签页被关闭");
  }

  return { begin, onNav, onTimer, onTabRemoved, clearTimers };
}
