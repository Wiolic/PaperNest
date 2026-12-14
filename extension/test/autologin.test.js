// @ts-check
import assert from "node:assert/strict";
import { test } from "node:test";
import { isAuthPage, ssoUrlAllowed } from "../lib/autologin.js";
import { createOrchestrator } from "../lib/orchestrate.js";
import { buildLoginResult, normalizeAuthHost, parseLoginBegin, parseSession } from "../lib/protocol.js";

const AUTH = "auth.example.edu.cn";
const AUTH_URL = `https://${AUTH}/ac/#/index`;
const IDP_URL = "https://idp.example.edu.cn/idp/profile/SAML2/Redirect/SSO";
const SSO_URL = "https://pubs.demo.test/action/ssostart?idp=x&redirectUri=%2Fdoi%2F10.5555%2Fa";
const USER = "stu-0001-test";
const SECRET = "Pw-9f3k!zz-test";
const DOI_A = "10.5555/a";
const DOI_B = "10.5555/b";
const RULES = [
  {
    name: "Demo",
    hosts: ["pubs.demo.test"],
    pdf_url_template: "https://pubs.demo.test/doi/pdfdirect/{doi}",
    denied_markers: ["Log in to access"],
    login_markers: ["Log in to access"],
  },
];
const PDF = new TextEncoder().encode("%PDF-1.7 fake");
const LOGIN_PAGE = "<html><body>Log in to access this article</body></html>";
const DENIED_PAGE = "<html><body><p>You do not have access</p><div>Log in to access</div></body></html>";
const okPage = (/** @type {string} */ doi) =>
  `<html><head><meta name="citation_title" content="T"><meta name="citation_pdf_url" content="/doi/pdf/${doi}"></head><body>x</body></html>`;
const landing = (/** @type {string} */ doi) => `https://pubs.demo.test/doi/${doi}`;
const FORM = { hasForm: true, captcha: false, secondFactor: false, error: false };

/** @param {Uint8Array | string} body @param {number} [status] */
function resp(body, status = 200) {
  const bytes = typeof body === "string" ? new TextEncoder().encode(body) : body;
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => null },
    body: {
      getReader() {
        let done = false;
        return {
          async read() {
            if (done) return { done: true };
            done = true;
            return { done: false, value: bytes };
          },
          async cancel() {},
        };
      },
    },
    json: async () => JSON.parse(new TextDecoder().decode(bytes)),
    arrayBuffer: async () => bytes.buffer,
  };
}

/**
 * @param {{
 *   begin?: any[],            login/begin 依次的响应（对象，或 {status: n}）
 *   autologin?: any,          session.autologin；null = 关闭
 *   inspects?: any[],         inspectLoginPage 依次的结果（null = 抛错：文档已不在）
 *   fills?: any[],
 *   credStatus?: number,
 *   creds?: any,
 *   markersInSession?: boolean,
 *   paused?: any,
 *   denyHosts?: string[],
 *   pages?: Record<number, string>,
 *   items?: any[],
 *   pdfBodies?: string[],     取 PDF 地址时依次返回的网页（用完后回真 PDF）
 *   fetchMode?: "fetch" | "download",
 *   downloadItem?: any,       download 取法下 searchDownload 的结果
 * }} o
 */
function harness(o = {}) {
  const calls = {
    /** @type {any[]} */ begins: [],
    /** @type {any[]} */ credentials: [],
    /** @type {any[]} */ results: [],
    /** @type {any[]} */ reports: [],
    /** @type {any[]} */ claims: [],
    /** @type {any[]} */ updates: [],
    /** @type {any[]} */ reloads: [],
    /** @type {any[]} */ inspects: [],
    /** @type {any[]} */ fills: [],
    /** @type {any[]} */ scripts: [],
    /** @type {string[]} */ notes: [],
    /** @type {string[]} */ badges: [],
    /** @type {string[]} */ logs: [],
    /** @type {Record<string, number>} */ timers: {},
    /** @type {string[]} */ stores: [],
    /** @type {string[]} */ bodies: [],
    posts: 0,
  };
  const beginQ = [...(o.begin ?? [{ go: true, sso_url: SSO_URL }])];
  const inspectQ = [...(o.inspects ?? [])];
  const fillQ = [...(o.fills ?? [])];
  const pages = o.pages ?? {};
  const pdfQ = [...(o.pdfBodies ?? [])];
  const h = {
    clock: 1_000_000,
    alState: "running",
    paused: o.paused ?? null,
    pages,
    autologin: o.autologin === undefined ? true : o.autologin,
  };
  const store = new Map();
  const session = () => ({
    session: "s1",
    items: o.items ?? [
      { doi: DOI_A, state: "pending" },
      { doi: DOI_B, state: "pending" },
    ],
    rules: RULES,
    max_bytes: 1000,
    challenge_wait_s: 300,
    paused: h.paused,
    autologin: !h.autologin
      ? null
      : {
          auth_host: AUTH,
          login_wait_s: 120,
          state: h.alState,
          submit_settle_s: 15,
          form_wait_s: 10,
          ...(o.markersInSession ? { second_factor_markers: ["短信验证码"], error_markers: ["密码错误"] } : {}),
          ...(typeof h.autologin === "object" ? h.autologin : {}),
        },
  });
  /** @param {string} url @param {any} init */
  const fakeFetch = async (url, init) => {
    const path = url.slice("http://127.0.0.1:47615".length);
    if (init?.body !== undefined && typeof init.body === "string") calls.bodies.push(init.body);
    if (path === "/v1/session") return resp(JSON.stringify(session()));
    if (path === "/v1/login/begin") {
      const body = JSON.parse(init.body);
      calls.begins.push(body);
      const d = beginQ.shift() ?? { go: false, stop: "login_required" };
      return resp(JSON.stringify(d), d.status ?? 200);
    }
    if (path === "/v1/login/credentials") {
      calls.credentials.push(JSON.parse(init.body));
      if (o.credStatus && o.credStatus !== 200) return resp('{"error":"not_in_session"}', o.credStatus);
      return resp(
        JSON.stringify(
          o.creds ?? {
            username: USER,
            password: SECRET,
            selectors: { username: "", password: "", submit: "", submit_mode: "auto", submit_texts: ["登录"], form_wait_ms: 4000, submit_settle_ms: 9000 },
            second_factor_markers: ["短信验证码"],
            error_markers: ["密码错误"],
          },
        ),
      );
    }
    if (path === "/v1/login/result") {
      calls.results.push(JSON.parse(init.body));
      return resp('{"ok": true}');
    }
    if (path === "/v1/claim") {
      calls.claims.push(JSON.parse(init.body));
      return resp('{"go": true}');
    }
    if (path === "/v1/report") {
      calls.reports.push(JSON.parse(init.body));
      return resp('{"ok": true}');
    }
    if (path === "/v1/pdf") {
      calls.posts++;
      return resp('{"result": "caught"}');
    }
    if (url.startsWith("https://pubs.demo.test/")) return resp(pdfQ.length ? /** @type {string} */ (pdfQ.shift()) : PDF);
    throw new Error("未知请求 " + url);
  };
  const chrome = {
    tabs: {
      update: async (/** @type {number} */ tabId, /** @type {any} */ props) => void calls.updates.push({ tabId, ...props }),
      reload: async (/** @type {number} */ tabId) => void calls.reloads.push(tabId),
    },
    scripting: {
      executeScript: async (/** @type {any} */ inj) => {
        calls.scripts.push({ target: inj.target, name: inj.func.name });
        if (inj.func.name === "inspectLoginPage") {
          calls.inspects.push({ target: inj.target, args: inj.args });
          const r = inspectQ.length ? inspectQ.shift() : FORM;
          if (r === null) throw new Error("No document with id");
          return [{ result: r }];
        }
        if (inj.func.name === "fillAndSubmit") {
          calls.fills.push({ target: inj.target, args: inj.args });
          return [{ result: fillQ.length ? fillQ.shift() : { submitted: true } }];
        }
        throw new Error("未知注入函数 " + inj.func.name);
      },
    },
  };
  const make = () =>
    createOrchestrator({
      getConfig: async () => ({ port: 47615, token: "tok", fetchMode: o.fetchMode ?? "fetch" }),
      fetch: /** @type {any} */ (fakeFetch),
      storage: {
        get: async (k) => store.get(k),
        set: async (k, v) => {
          calls.stores.push(JSON.stringify(v));
          store.set(k, JSON.parse(JSON.stringify(v)));
        },
      },
      readPage: async (tabId) => ({ html: pages[tabId] ?? okPage(DOI_A), url: landing(tabId === 2 ? DOI_B : DOI_A) }),
      hasHostAccess: async (url) => !(o.denyHosts ?? []).includes(new URL(url).hostname),
      download: async () => 1,
      searchDownload: async () => o.downloadItem,
      notify: async (id, msg) => void calls.notes.push(`${id}:${msg}`),
      setBadge: async (t) => void calls.badges.push(t),
      timers: {
        set: (n, ms) => void (calls.timers[n] = ms),
        clear: (n) => void delete calls.timers[n],
      },
      chrome: /** @type {any} */ (chrome),
      now: () => h.clock,
      log: (m) => void calls.logs.push(m),
    });
  const orch = make();
  return { orch, calls, h, pages, restart: make };
}

/** 打开落地页并让它判为要登录 */
async function landOnLogin(hs, tabId = 1, doi = DOI_A, page = LOGIN_PAGE) {
  hs.pages[tabId] = page;
  await hs.orch.onDoiNavigation(tabId, `https://doi.org/${doi}`);
  await hs.orch.onCompleted(tabId, landing(doi), `doc-landing-${tabId}`);
}

/** 走完到"已提交"：落地页 → begin go → 途经 IdP → 认证页提交 */
async function reachSubmitted(hs, tabId = 1) {
  await landOnLogin(hs, tabId);
  await hs.orch.onCompleted(tabId, IDP_URL, "doc-idp");
  await hs.orch.onCompleted(tabId, AUTH_URL, "doc-auth");
}

// ---- 全路径 ----

test("全路径：begin go → 导航 → 经过 IdP 不动作 → 认证页检查 → 取凭据 → 填写提交 → 回出版商 result ok → 正常 claim 并交付", async () => {
  const hs = harness();
  await landOnLogin(hs);
  assert.deepEqual(hs.calls.begins, [{ doi: DOI_A, host: "pubs.demo.test", landing: landing(DOI_A) }]);
  assert.deepEqual(hs.calls.updates, [{ tabId: 1, url: SSO_URL }]);
  assert.equal(hs.calls.timers["login:1"], 120000);
  assert.equal((await hs.orch.getState()).tracked["1"].stage, "login");
  assert.deepEqual(hs.calls.reports, [], "进入登录流程时不 report");

  await hs.orch.onCompleted(1, IDP_URL, "doc-idp");
  assert.deepEqual(hs.calls.scripts, [], "途经 IdP 主机什么都不做");
  assert.deepEqual(hs.calls.credentials, []);

  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  assert.equal(hs.calls.inspects.length, 2);
  assert.deepEqual(hs.calls.credentials, [{ doi: DOI_A, auth_host: AUTH }]);
  assert.equal(hs.calls.fills.length, 1);
  assert.deepEqual(hs.calls.fills[0].args.slice(0, 2), [USER, SECRET]);
  assert.deepEqual(hs.calls.fills[0].args[2], { usernameSelector: "", passwordSelector: "", submitMode: "auto", submitSelector: "", submitTexts: ["登录"] });
  assert.equal(hs.calls.timers["settle:1"], 9000);
  assert.deepEqual(hs.calls.results, []);

  hs.pages[1] = okPage(DOI_A);
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "ok" }]);
  assert.equal(hs.calls.claims.length, 1);
  assert.equal(hs.calls.posts, 1);
  assert.deepEqual(hs.calls.reports, []);
  assert.deepEqual((await hs.orch.getState()).tracked, {});
  assert.deepEqual(hs.calls.timers, {}, "闹钟全部清掉");
});

test("注入脚本一律绑 documentIds，且只在认证页上发生", async () => {
  const hs = harness();
  await reachSubmitted(hs);
  assert.ok(hs.calls.scripts.length >= 2);
  for (const s of hs.calls.scripts) assert.deepEqual(s.target, { tabId: 1, documentIds: ["doc-auth"] });
});

test("认证页检查参数：选择器为空、会话没带标记时标记为空，等待时限取 form_wait_s", async () => {
  const hs = harness();
  await reachSubmitted(hs);
  const first = hs.calls.inspects[0].args;
  assert.equal(first[0].usernameSelector, "");
  assert.deepEqual(first[1], { secondFactor: [], error: [] });
  assert.equal(first[2], 10000);
  // 凭据响应带来标记后，填写前再看一眼（等待 0）
  assert.equal(hs.calls.inspects.length, 2);
  assert.deepEqual(hs.calls.inspects[1].args[1].secondFactor, ["短信验证码"]);
  assert.equal(hs.calls.inspects[1].args[2], 0);
});

test("会话带了标记：认证页检查只做一次，且在取凭据之前就用上标记", async () => {
  const hs = harness({ markersInSession: true });
  await reachSubmitted(hs);
  assert.equal(hs.calls.inspects.length, 1);
  assert.deepEqual(hs.calls.inspects[0].args[1], { secondFactor: ["短信验证码"], error: ["密码错误"] });
  assert.equal(hs.calls.fills.length, 1);
});

test("登录后仍无权访问：报 no_access，不再 begin", async () => {
  const hs = harness();
  await reachSubmitted(hs);
  hs.pages[1] = DENIED_PAGE;
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.equal(hs.calls.begins.length, 1);
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "ok" }]);
  assert.deepEqual(hs.calls.reports, [{ doi: DOI_A, outcome: "no_access", host: "pubs.demo.test", detail: "已登录但该机构无权访问" }]);
  assert.equal(hs.calls.claims.length, 0);
});

test("登录后页面仍是登录页：同样报 no_access，不再登录", async () => {
  const hs = harness();
  await reachSubmitted(hs);
  hs.pages[1] = LOGIN_PAGE;
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.equal(hs.calls.begins.length, 1);
  assert.equal(hs.calls.reports[0].outcome, "no_access");
});

test("denied 页面同样触发登录（规格 5.2）", async () => {
  const hs = harness();
  await landOnLogin(hs, 1, DOI_A, DENIED_PAGE);
  assert.equal(hs.calls.begins.length, 1);
  assert.equal(hs.calls.updates.length, 1);
});

// ---- begin 的各种回答 ----

test("会话没有 autologin（未启用）：不 begin，照 8b 报 login_required 并通知", async () => {
  const hs = harness({ autologin: null });
  await landOnLogin(hs);
  assert.deepEqual(hs.calls.begins, []);
  assert.deepEqual(hs.calls.updates, []);
  assert.equal(hs.calls.reports[0].outcome, "login_required");
  assert.ok(hs.calls.notes.some((n) => n.includes("需要登录")));
});

test("begin stop：login_required、login_failed 报 login_required；already_logged_in 报 no_access", async () => {
  for (const [stop, outcome] of [
    ["login_required", "login_required"],
    ["login_failed", "login_required"],
    ["already_logged_in", "no_access"],
  ]) {
    const hs = harness({ begin: [{ go: false, stop }] });
    await landOnLogin(hs);
    assert.equal(hs.calls.reports.length, 1, stop);
    assert.equal(hs.calls.reports[0].outcome, outcome, stop);
    assert.deepEqual(hs.calls.updates, [], stop);
    assert.deepEqual((await hs.orch.getState()).tracked, {}, stop);
  }
});

test("begin 连不上、返回错误或格式不对：退回 8b 原路", async () => {
  for (const b of [{ status: 500 }, { go: true }, { go: false }, "x"]) {
    const hs = harness({ begin: [b] });
    await landOnLogin(hs);
    assert.deepEqual(hs.calls.updates, []);
    assert.equal(hs.calls.reports[0].outcome, "login_required");
  }
});

test("begin go 但入口地址不合规：不导航，result timeout，不留悬着的 running", async () => {
  for (const url of ["http://pubs.demo.test/action/ssostart", "https://evil.example/ssostart", "https://pubs.demo.test:8443/x", "javascript:alert(1)"]) {
    const hs = harness({ begin: [{ go: true, sso_url: url }] });
    await landOnLogin(hs);
    assert.deepEqual(hs.calls.updates, [], url);
    assert.equal(hs.calls.results.length, 1, url);
    assert.equal(hs.calls.results[0].outcome, "timeout", url);
    assert.deepEqual((await hs.orch.getState()).tracked, {}, url);
  }
});

test("每篇至多 begin 一次，失败之后同会话不再 begin", async () => {
  const hs = harness({ inspects: [FORM, FORM, FORM] });
  await reachSubmitted(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth-2"); // 提交后又见登录表单
  assert.equal(hs.calls.results.at(-1).outcome, "failed");
  // 另一篇落地页要登录：不再 begin，退回 8b 报 login_required
  await landOnLogin(hs, 2, DOI_B);
  assert.equal(hs.calls.begins.length, 1);
  assert.equal(hs.calls.reports.at(-1).outcome, "login_required");
  assert.equal(hs.calls.reports.at(-1).doi, DOI_B);
});

// ---- wait 路径 ----

test("begin wait：stage=login_wait；等 state 变 done 后 reload，再判定", async () => {
  const hs = harness({ begin: [{ go: false, wait: true }] });
  await landOnLogin(hs);
  assert.equal((await hs.orch.getState()).tracked["1"].stage, "login_wait");
  assert.equal(hs.calls.timers["lwait:1"], 30000);
  assert.deepEqual(hs.calls.updates, []);

  hs.h.clock += 31000;
  await hs.orch.onTimer("lwait:1");
  assert.deepEqual(hs.calls.reloads, [], "还在 running，不重载");
  assert.equal(hs.calls.timers["lwait:1"], 30000, "继续轮询");

  hs.h.alState = "done";
  await hs.orch.onTimer("lwait:1");
  assert.deepEqual(hs.calls.reloads, [1]);
  hs.pages[1] = okPage(DOI_A);
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-reload");
  assert.equal(hs.calls.claims.length, 1);
  assert.equal(hs.calls.posts, 1);
});

test("wait 的页面 reload 后仍无权访问：报 no_access", async () => {
  const hs = harness({ begin: [{ go: false, wait: true }] });
  await landOnLogin(hs);
  hs.h.alState = "done";
  await hs.orch.onTimer("lwait:1");
  hs.pages[1] = DENIED_PAGE;
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-reload");
  assert.equal(hs.calls.reports[0].outcome, "no_access");
  assert.equal(hs.calls.begins.length, 1);
});

test("wait 超过 login_wait_s 仍没 done：报 login_required 并停止跟踪", async () => {
  const hs = harness({ begin: [{ go: false, wait: true }] });
  await landOnLogin(hs);
  hs.h.alState = "paused";
  hs.h.clock += 121000;
  await hs.orch.onTimer("lwait:1");
  assert.equal(hs.calls.reports[0].outcome, "login_required");
  assert.deepEqual(hs.calls.reloads, []);
  assert.deepEqual((await hs.orch.getState()).tracked, {});
});

// ---- 验证码、二次验证 ----

test("图形验证码：不请求凭据、不填；通知并亮角标；回到出版商后 result ok 并续下", async () => {
  const hs = harness({ inspects: [{ ...FORM, captcha: true }] });
  await reachSubmitted(hs);
  assert.deepEqual(hs.calls.credentials, []);
  assert.deepEqual(hs.calls.fills, []);
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "captcha" }]);
  assert.deepEqual(hs.calls.badges, ["!"]);
  assert.ok(hs.calls.notes.some((n) => n.includes("验证码")));
  assert.equal(hs.calls.timers["lchal:1"], 300000);
  assert.equal(hs.calls.timers["login:1"], undefined, "改用验证码等待的计时");
  assert.equal(hs.calls.reports.length, 0, "不整批暂停");

  hs.pages[1] = okPage(DOI_A);
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.deepEqual(hs.calls.results.map((r) => r.outcome), ["captcha", "ok"]);
  assert.equal(hs.calls.badges.at(-1), "");
  assert.equal(hs.calls.posts, 1);
});

test("二次验证：同样停手；认证页重复加载不重复通知", async () => {
  const hs = harness({ inspects: [{ ...FORM, secondFactor: true }, { ...FORM, secondFactor: true }], markersInSession: true });
  await reachSubmitted(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth-again");
  assert.deepEqual(hs.calls.credentials, []);
  assert.deepEqual(hs.calls.fills, []);
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "second_factor" }]);
  assert.equal(hs.calls.notes.length, 1);
});

test("凭据响应带来标记后才发现二次验证：不填写", async () => {
  const hs = harness({ inspects: [FORM, { ...FORM, secondFactor: true }] });
  await reachSubmitted(hs);
  assert.equal(hs.calls.credentials.length, 1);
  assert.deepEqual(hs.calls.fills, []);
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "second_factor" }]);
});

test("验证码等待超时（lchal）：result timeout，停止跟踪", async () => {
  const hs = harness({ inspects: [{ ...FORM, captcha: true }] });
  await reachSubmitted(hs);
  await hs.orch.onTimer("lchal:1");
  assert.equal(hs.calls.results.at(-1).outcome, "timeout");
  assert.deepEqual((await hs.orch.getState()).tracked, {});
  assert.equal(hs.calls.badges.at(-1), "");
});

test("验证码等待期间总等待闹钟到点不算超时", async () => {
  const hs = harness({ inspects: [{ ...FORM, captcha: true }] });
  await reachSubmitted(hs);
  await hs.orch.onTimer("login:1");
  assert.deepEqual(hs.calls.results.map((r) => r.outcome), ["captcha"]);
  assert.equal((await hs.orch.getState()).tracked["1"].stage, "login");
});

// ---- 失败判定 ----

test("提交后又回到认证页且有表单：result failed，不再提交，同会话不再 begin", async () => {
  const hs = harness({ inspects: [FORM, FORM, FORM] });
  await reachSubmitted(hs);
  assert.equal(hs.calls.fills.length, 1);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth-2");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "failed", detail: "提交后仍停在登录表单" }]);
  assert.equal(hs.calls.fills.length, 1);
  assert.equal(hs.calls.credentials.length, 1);
  assert.ok(hs.calls.notes.some((n) => n.includes("登录失败")));
  assert.deepEqual((await hs.orch.getState()).tracked, {});
  assert.deepEqual(hs.calls.timers, {});
});

test("原地失败（单页应用不跳转）：settle 闹钟到点仍有表单 → failed；error 标记命中时 detail 不同", async () => {
  const hs = harness({ inspects: [FORM, FORM, { ...FORM, error: true }] });
  await reachSubmitted(hs);
  assert.equal(hs.calls.timers["settle:1"], 9000);
  await hs.orch.onTimer("settle:1");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "failed", detail: "认证页提示账号或密码错误" }]);
  // settle 注入绑的是提交时的那份文档
  assert.deepEqual(hs.calls.inspects.at(-1).target, { tabId: 1, documentIds: ["doc-auth"] });
  assert.equal(hs.calls.inspects.at(-1).args[2], 0);
});

test("settle 到点：文档已不在（已跳走）或没有表单 → 什么都不做，继续等回到出版商", async () => {
  for (const r of [null, { hasForm: false, captcha: false, secondFactor: false, error: false }]) {
    const hs = harness({ inspects: [FORM, FORM, r] });
    await reachSubmitted(hs);
    await hs.orch.onTimer("settle:1");
    assert.deepEqual(hs.calls.results, []);
    assert.equal((await hs.orch.getState()).tracked["1"].stage, "login");
  }
});

test("settle 到点发现验证码：停手等用户", async () => {
  const hs = harness({ inspects: [FORM, FORM, { ...FORM, captcha: true }] });
  await reachSubmitted(hs);
  await hs.orch.onTimer("settle:1");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "captcha" }]);
});

test("fillAndSubmit 返回未提交：result failed（找不到表单 / 找不到登录按钮的措辞不同），不留 running", async () => {
  const hs = harness({ fills: [{ submitted: false, reason: "no_submit" }] });
  await reachSubmitted(hs);
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "failed", detail: "no_submit" }]);
  assert.ok(hs.calls.notes.some((n) => n.includes("登录按钮")));
  assert.equal(hs.calls.timers["settle:1"], undefined);

  const hs2 = harness({ fills: [{ submitted: false, reason: "no_fields" }] });
  await reachSubmitted(hs2);
  assert.equal(hs2.calls.results[0].detail, "no_fields");
  assert.ok(hs2.calls.notes.some((n) => n.includes("登录表单")));
});

test("总等待超时（login 闹钟）：result timeout 并停止跟踪", async () => {
  const hs = harness();
  await landOnLogin(hs);
  await hs.orch.onTimer("login:1");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "timeout", detail: "登录未在时限内完成" }]);
  assert.deepEqual((await hs.orch.getState()).tracked, {});
});

test("扩展没有认证主机权限：result no_permission、通知授权，不检查不填写", async () => {
  const hs = harness({ denyHosts: [AUTH] });
  await landOnLogin(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  assert.equal(hs.calls.results.at(-1).outcome, "no_permission");
  assert.ok(hs.calls.notes.some((n) => n.includes("扩展选项页授权") && n.includes(AUTH)));
  assert.deepEqual(hs.calls.scripts, []);
  assert.deepEqual(hs.calls.credentials, []);
});

test("凭据请求被拒（409）：不填写，也不再重复请求；之后靠总超时收场", async () => {
  const hs = harness({ credStatus: 409 });
  await reachSubmitted(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth-2");
  assert.equal(hs.calls.credentials.length, 1);
  assert.deepEqual(hs.calls.fills, []);
  assert.deepEqual(hs.calls.results, []);
  await hs.orch.onTimer("login:1");
  assert.equal(hs.calls.results[0].outcome, "timeout");
});

test("凭据响应格式不对：不填写，result timeout", async () => {
  const hs = harness({ creds: { username: USER } });
  await reachSubmitted(hs);
  assert.deepEqual(hs.calls.fills, []);
  assert.equal(hs.calls.results[0].outcome, "timeout");
});

test("认证页检查时文档已不在（页面又跳走）：不取凭据", async () => {
  const hs = harness({ inspects: [null] });
  await reachSubmitted(hs);
  assert.deepEqual(hs.calls.credentials, []);
  assert.deepEqual(hs.calls.fills, []);
});

test("认证页没有表单（还在跳转）：不取凭据；表单出现后才取", async () => {
  const hs = harness({ inspects: [{ hasForm: false, captcha: false, secondFactor: false, error: false }] });
  await reachSubmitted(hs);
  assert.deepEqual(hs.calls.credentials, []);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth-2");
  assert.equal(hs.calls.credentials.length, 1);
  assert.equal(hs.calls.fills.length, 1);
});

// ---- 只在认证主机上动作 ----

test("auth_host 不相等（子域、http、带端口、大小写变体配置、路径里带主机名）：不检查、不取凭据、不填写", async () => {
  const urls = [
    `https://sub.${AUTH}/ac/`,
    `http://${AUTH}/ac/`,
    `https://${AUTH}:8443/ac/`,
    `https://evil.example/${AUTH}`,
    `https://${AUTH}.evil.example/ac/`,
    "https://idp.example.edu.cn/idp/Authn/UserPassword",
  ];
  for (const u of urls) {
    const hs = harness();
    await landOnLogin(hs);
    await hs.orch.onCompleted(1, u, "doc-x");
    assert.deepEqual(hs.calls.scripts, [], u);
    assert.deepEqual(hs.calls.credentials, [], u);
  }
  const hs = harness({ autologin: { auth_host: "Auth.Example.edu.cn" } });
  await landOnLogin(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-x");
  assert.deepEqual(hs.calls.scripts, []);
  assert.deepEqual(hs.calls.credentials, []);
});

test("isAuthPage：https、无端口、主机逐字相等", () => {
  assert.equal(isAuthPage(AUTH_URL, AUTH), true);
  assert.equal(isAuthPage(`https://${AUTH.toUpperCase()}/x`, AUTH), true, "URL 主机本就小写化");
  assert.equal(isAuthPage(AUTH_URL, "Auth.example.edu.cn"), false);
  assert.equal(isAuthPage(`http://${AUTH}/`, AUTH), false);
  assert.equal(isAuthPage(`https://${AUTH}:444/`, AUTH), false);
  assert.equal(isAuthPage(AUTH_URL, ""), false);
  assert.equal(isAuthPage("not a url", AUTH), false);
});

test("不在登录阶段的标签页到认证主机：什么都不做", async () => {
  const hs = harness();
  hs.pages[1] = okPage(DOI_A);
  await hs.orch.onDoiNavigation(1, `https://doi.org/${DOI_A}`);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-x");
  assert.deepEqual(hs.calls.scripts, []);
  assert.deepEqual(hs.calls.credentials, []);
  // 没被跟踪的标签页
  await hs.orch.onCompleted(9, AUTH_URL, "doc-y");
  assert.deepEqual(hs.calls.scripts, []);
});

// ---- 暂停与会话变化 ----

test("会话 paused 后：认证页上不检查、不取凭据，停止跟踪", async () => {
  const hs = harness();
  await landOnLogin(hs);
  hs.h.paused = { reason: "login_failed", hint: "h" };
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  assert.deepEqual(hs.calls.scripts, []);
  assert.deepEqual(hs.calls.credentials, []);
  assert.deepEqual((await hs.orch.getState()).tracked, {});
  assert.deepEqual(hs.calls.timers, {});
});

test("paused 后闹钟也不动作；验证码等待中 paused 会清角标", async () => {
  const hs = harness({ inspects: [{ ...FORM, captcha: true }] });
  await reachSubmitted(hs);
  hs.h.paused = { reason: "challenge", hint: "h" };
  await hs.orch.onTimer("lchal:1");
  assert.deepEqual(hs.calls.results.map((r) => r.outcome), ["captcha"]);
  assert.equal(hs.calls.badges.at(-1), "");
});

test("登录中的标签页被关闭：result timeout，免得别的篇一直排队；闹钟清掉", async () => {
  const hs = harness();
  await landOnLogin(hs);
  await hs.orch.onTabRemoved(1);
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "timeout", detail: "标签页被关闭" }]);
  assert.deepEqual((await hs.orch.getState()).tracked, {});
  assert.deepEqual(hs.calls.timers, {});
});

test("service worker 被回收后状态从 storage 恢复，登录流程可以接着走", async () => {
  const hs = harness();
  await landOnLogin(hs);
  const again = hs.restart();
  await again.onCompleted(1, AUTH_URL, "doc-auth");
  assert.equal(hs.calls.fills.length, 1);
});

// ---- 凭据不落地 ----

test("账号密码明文只出现在 fillAndSubmit 的参数里：存储、日志、通知、report、result、请求体、闹钟、角标都没有", async () => {
  const flows = [
    async () => {
      const hs = harness({ inspects: [FORM, FORM, FORM] });
      await reachSubmitted(hs);
      await hs.orch.onCompleted(1, AUTH_URL, "doc-auth-2");
      return hs;
    },
    async () => {
      const hs = harness();
      await reachSubmitted(hs);
      hs.pages[1] = okPage(DOI_A);
      await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
      return hs;
    },
    async () => {
      const hs = harness({ fills: [{ submitted: false, reason: "no_submit" }] });
      await reachSubmitted(hs);
      return hs;
    },
  ];
  for (const flow of flows) {
    const hs = await flow();
    assert.equal(hs.calls.fills[0].args[0], USER);
    const everything = JSON.stringify({
      stores: hs.calls.stores,
      logs: hs.calls.logs,
      notes: hs.calls.notes,
      reports: hs.calls.reports,
      results: hs.calls.results,
      bodies: hs.calls.bodies,
      timers: hs.calls.timers,
      badges: hs.calls.badges,
      updates: hs.calls.updates,
      scripts: hs.calls.scripts,
      inspects: hs.calls.inspects,
      credentials: hs.calls.credentials,
      state: await hs.orch.getState(),
    });
    assert.ok(!everything.includes(USER), "账号泄露");
    assert.ok(!everything.includes(SECRET), "密码泄露");
  }
});

// ---- 纯函数与协议 ----

test("ssoUrlAllowed：https、无端口、无用户信息、主机在规则内（本身或子域）", () => {
  const rh = ["onlinelibrary.wiley.com"];
  assert.equal(ssoUrlAllowed("https://onlinelibrary.wiley.com/x", rh), true);
  assert.equal(ssoUrlAllowed("https://advanced.onlinelibrary.wiley.com/x", rh), true);
  assert.equal(ssoUrlAllowed("https://ONLINELIBRARY.wiley.com./x", rh), true);
  assert.equal(ssoUrlAllowed("http://onlinelibrary.wiley.com/x", rh), false);
  assert.equal(ssoUrlAllowed("https://onlinelibrary.wiley.com:443/x", rh), true, "默认端口被 URL 归一掉");
  assert.equal(ssoUrlAllowed("https://onlinelibrary.wiley.com:8443/x", rh), false);
  assert.equal(ssoUrlAllowed("https://user@onlinelibrary.wiley.com/x", rh), false);
  assert.equal(ssoUrlAllowed("https://evil.example/https://onlinelibrary.wiley.com/", rh), false);
  assert.equal(ssoUrlAllowed("https://onlinelibrary.wiley.com/x", []), false);
  assert.equal(ssoUrlAllowed("https://onlinelibrary.wiley.com/x", [""]), false);
  assert.equal(ssoUrlAllowed(/** @type {any} */ (undefined), rh), false);
});

test("parseSession：autologin 缺失、null、格式不对都是 null；完整时带默认值", () => {
  const base = {
    session: "s1",
    items: [],
    rules: [],
    max_bytes: 10,
    challenge_wait_s: 300,
    paused: null,
  };
  assert.equal(parseSession(base)?.autologin, null);
  assert.equal(parseSession({ ...base, autologin: null })?.autologin, null);
  for (const bad of [{}, { auth_host: "", login_wait_s: 120, state: "idle" }, { auth_host: "a.b", login_wait_s: 0, state: "idle" }, { auth_host: "a.b", login_wait_s: 120, state: "weird" }, "x"]) {
    assert.equal(parseSession({ ...base, autologin: bad })?.autologin, null, JSON.stringify(bad));
  }
  assert.deepEqual(parseSession({ ...base, autologin: { auth_host: "a.b", login_wait_s: 120, state: "idle" } })?.autologin, {
    auth_host: "a.b",
    login_wait_s: 120,
    state: "idle",
    submit_settle_s: 15,
    form_wait_s: 10,
  });
  const full = parseSession({ ...base, autologin: { auth_host: "a.b", login_wait_s: 90, state: "done", submit_settle_s: 20, form_wait_s: 5, second_factor_markers: ["x"] } });
  assert.equal(full?.autologin?.submit_settle_s, 20);
  assert.equal(full?.autologin?.form_wait_s, 5);
  assert.deepEqual(full?.autologin?.second_factor_markers, ["x"]);
});

test("parseLoginBegin / buildLoginResult", () => {
  assert.deepEqual(parseLoginBegin({ go: true, sso_url: "https://a/b" }), { go: true, sso_url: "https://a/b" });
  assert.deepEqual(parseLoginBegin({ go: false, wait: true }), { go: false, wait: true });
  assert.deepEqual(parseLoginBegin({ go: false, stop: "login_failed" }), { go: false, stop: "login_failed" });
  for (const bad of [null, {}, { go: true }, { go: false }, { go: "x" }, { go: false, wait: false }]) assert.equal(parseLoginBegin(bad), null);
  assert.deepEqual(buildLoginResult("10.1/x", "ok"), { doi: "10.1/x", outcome: "ok" });
  assert.equal(buildLoginResult("10.1/x", "failed", "x".repeat(500)).detail?.toString().length, 200);
  assert.throws(() => buildLoginResult("10.1/x", "weird"));
});

test("normalizeAuthHost：只许主机名", () => {
  assert.equal(normalizeAuthHost(" Auth.Example.edu.cn "), "auth.example.edu.cn");
  for (const bad of ["", "https://auth.example.edu.cn", "auth.example.edu.cn/ac", "auth.example.edu.cn:8443", "*.example.edu.cn", "localhost", "a b.c", "-a.b.c"]) {
    assert.equal(normalizeAuthHost(bad), null, bad);
  }
});

// ---- 取回的不是 PDF 再转登录（规格 08c 5.2 第 2 条；未登录的 ACS、Wiley 文章页也带 citation_pdf_url） ----

const HTML_PAGE = "<html><body>article page</body></html>";

/** 落地页判 ok（带 citation_pdf_url），取回的是网页 */
async function landOkGetHtml(hs, tabId = 1, doi = DOI_A) {
  hs.pages[tabId] = okPage(doi);
  await hs.orch.onDoiNavigation(tabId, `https://doi.org/${doi}`);
  await hs.orch.onCompleted(tabId, landing(doi), `doc-landing-${tabId}`);
}

test("取回网页 → begin（不先 report）→ 登录回来 → 再 claim → 交付真 PDF", async () => {
  const hs = harness({ pdfBodies: [HTML_PAGE, HTML_PAGE] });
  await landOkGetHtml(hs);
  assert.equal(hs.calls.claims.length, 1);
  assert.deepEqual(hs.calls.begins, [{ doi: DOI_A, host: "pubs.demo.test", landing: landing(DOI_A) }]);
  assert.deepEqual(hs.calls.reports, [], "转登录时不报 not_pdf");
  assert.deepEqual(hs.calls.updates, [{ tabId: 1, url: SSO_URL }]);

  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  assert.equal(hs.calls.fills.length, 1);
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "ok" }]);
  assert.equal(hs.calls.claims.length, 2);
  assert.equal(hs.calls.posts, 1);
  assert.deepEqual(hs.calls.reports, []);
  assert.deepEqual((await hs.orch.getState()).tracked, {});
});

test("登录后取回的仍是网页：照报 not_pdf，不再 begin", async () => {
  const hs = harness({ pdfBodies: [HTML_PAGE, HTML_PAGE, HTML_PAGE, HTML_PAGE] });
  await landOkGetHtml(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.equal(hs.calls.begins.length, 1);
  assert.equal(hs.calls.reports.length, 1);
  assert.equal(hs.calls.reports[0].outcome, "not_pdf");
  assert.deepEqual((await hs.orch.getState()).tracked, {});
});

test("会话没开自动登录：取回网页照 8b 报 not_pdf", async () => {
  const hs = harness({ autologin: null, pdfBodies: [HTML_PAGE, HTML_PAGE] });
  await landOkGetHtml(hs);
  assert.deepEqual(hs.calls.begins, []);
  assert.equal(hs.calls.reports[0].outcome, "not_pdf");
});

test("begin 回 login_required（如该家没有 SSO 入口）：照报 not_pdf，不通知、不暂停", async () => {
  const hs = harness({ begin: [{ go: false, stop: "login_required" }], pdfBodies: [HTML_PAGE, HTML_PAGE] });
  await landOkGetHtml(hs);
  assert.equal(hs.calls.begins.length, 1);
  assert.equal(hs.calls.reports.length, 1);
  assert.equal(hs.calls.reports[0].outcome, "not_pdf");
  assert.deepEqual(hs.calls.notes, []);
  assert.deepEqual((await hs.orch.getState()).tracked, {});
});

test("begin 回 already_logged_in：重载标签页重取一次，仍是网页才报 not_pdf", async () => {
  const hs = harness({ begin: [{ go: false, stop: "already_logged_in" }], pdfBodies: [HTML_PAGE, HTML_PAGE] });
  await landOkGetHtml(hs);
  assert.deepEqual(hs.calls.reloads, [1]);
  assert.deepEqual(hs.calls.reports, []);
  assert.equal((await hs.orch.getState()).tracked["1"].loggedIn, true);
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-reload");
  assert.equal(hs.calls.claims.length, 2);
  assert.equal(hs.calls.posts, 1, "重取拿到真 PDF");
  assert.equal(hs.calls.begins.length, 1);
});

test("download 取法：浏览器下回网页 → 标签页仍在跟踪 → begin", async () => {
  const hs = harness({
    fetchMode: "download",
    downloadItem: { state: "complete", mime: "text/html", filename: "C:\\dl\\PaperNest\\a.htm" },
  });
  await landOkGetHtml(hs);
  assert.equal(hs.calls.begins.length, 1);
  assert.deepEqual(hs.calls.reports, []);
  assert.deepEqual(hs.calls.updates, [{ tabId: 1, url: SSO_URL }]);
  assert.equal((await hs.orch.getState()).tracked["1"].stage, "login");
});

test("download 取法：下到真 PDF 后报 handoff 并停止跟踪标签页", async () => {
  const hs = harness({
    fetchMode: "download",
    downloadItem: { state: "complete", mime: "application/pdf", filename: "C:\\dl\\PaperNest\\a.pdf" },
  });
  await landOkGetHtml(hs);
  assert.deepEqual(hs.calls.begins, []);
  assert.equal(hs.calls.reports[0].outcome, "handoff");
  assert.deepEqual((await hs.orch.getState()).tracked, {});
});

test("入口页在出版商主机上（ssostart、Shibboleth.sso）：加载完成不算回到出版商，经认证页提交后回来才算", async () => {
  const hs = harness();
  await landOnLogin(hs);
  await hs.orch.onCompleted(1, SSO_URL, "doc-sso");
  assert.deepEqual(hs.calls.results, [], "入口页不发 result ok");
  assert.equal((await hs.orch.getState()).tracked["1"].stage, "login");
  assert.equal(hs.calls.claims.length, 0);

  await hs.orch.onCompleted(1, IDP_URL, "doc-idp");
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  assert.equal(hs.calls.fills.length, 1, "到认证页照常填写提交");
  hs.pages[1] = okPage(DOI_A);
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "ok" }]);
  assert.equal(hs.calls.posts, 1);
});

test("入口页直接 302 到认证页（没有入口页 onCompleted）：照常认出回到出版商", async () => {
  const hs = harness();
  await landOnLogin(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  hs.pages[1] = okPage(DOI_A);
  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "ok" }]);
});

test("登录后先落在出版商的中转页：result ok，但回原文章页再判定，不在中转页上 claim", async () => {
  const hs = harness({ pdfBodies: [HTML_PAGE, HTML_PAGE] });
  await landOkGetHtml(hs);
  await hs.orch.onCompleted(1, AUTH_URL, "doc-auth");
  const relay = "https://pubs.demo.test/action/ssostart?redirectUri=%2Fdoi%2Fx";
  await hs.orch.onCompleted(1, relay, "doc-relay");
  assert.deepEqual(hs.calls.results, [{ doi: DOI_A, outcome: "ok" }]);
  assert.deepEqual(hs.calls.updates.at(-1), { tabId: 1, url: landing(DOI_A) }, "导航回原文章页");
  assert.equal(hs.calls.claims.length, 1, "中转页上不 claim");
  assert.equal((await hs.orch.getState()).tracked["1"].stage, "landing");

  await hs.orch.onCompleted(1, landing(DOI_A), "doc-back");
  assert.equal(hs.calls.claims.length, 2);
  assert.equal(hs.calls.posts, 1);
  assert.deepEqual(hs.calls.reports, []);
});
