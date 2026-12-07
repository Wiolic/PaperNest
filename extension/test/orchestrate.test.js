// @ts-check
import assert from "node:assert/strict";
import { test } from "node:test";
import { createOrchestrator } from "../lib/orchestrate.js";

const RULES = [
  {
    name: "Demo",
    hosts: ["pubs.demo.test"],
    pdf_url_template: "https://pubs.demo.test/doi/pdfdirect/{doi}",
    denied_markers: ["Log in to access"],
    login_markers: ["Log in to access"],
  },
];
const DOI_A = "10.5555/a";
const DOI_B = "10.5555/b";
const PDF = new TextEncoder().encode("%PDF-1.7 fake");

/** @param {string} doi */
const landing = (doi) => `https://pubs.demo.test/doi/${doi}`;
/** @param {string} doi */
const okPage = (doi) =>
  `<html><head><meta name="citation_title" content="T"><meta name="citation_pdf_url" content="/doi/pdf/${doi}"></head><body>x</body></html>`;
const CHALLENGE_PAGE = "<html><head><title>Just a moment...</title></head><body></body></html>";

/** @param {Uint8Array | string} body @param {{status?: number, headers?: Record<string,string>}} [opt] */
function resp(body, opt = {}) {
  const bytes = typeof body === "string" ? new TextEncoder().encode(body) : body;
  const status = opt.status ?? 200;
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (/** @type {string} */ k) => opt.headers?.[k.toLowerCase()] ?? null },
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
 *   items?: {doi: string, state: string}[],
 *   paused?: any,
 *   pages?: Record<number, string>,
 *   claims?: any[],
 *   pdf?: (url: string) => any,
 *   mode?: "fetch" | "download",
 *   token?: string | null,
 *   access?: boolean,
 *   waitS?: number,
 *   sessionDown?: boolean,
 *   dl?: Record<number, any>,   下载替身：按 downloadId（从 1 起）给出 search 结果
 *   dlThrow?: number[],         这些序号（从 1 起）的 download() 调用抛错
 *   pageUrl?: string,
 * }} o
 */
function harness(o = {}) {
  const calls = {
    /** @type {string[]} */ order: [],
    /** @type {string[]} */ pdfFetches: [],
    /** @type {any[]} */ claims: [],
    /** @type {any[]} */ reports: [],
    /** @type {any[]} */ posts: [],
    /** @type {any[]} */ downloads: [],
    /** @type {string[]} */ notes: [],
    /** @type {string[]} */ badges: [],
    /** @type {Record<string, number>} */ timers: {},
    /** @type {number} */ sessionGets: 0,
    /** @type {number} */ dlSeq: 0,
  };
  const dlItems = o.dl ?? {};
  const claimQueue = [...(o.claims ?? [])];
  const store = new Map();
  const session = () => ({
    session: "s1",
    items: o.items ?? [{ doi: DOI_A, state: "pending" }],
    rules: RULES,
    max_bytes: 1000,
    challenge_wait_s: 300,
    paused: o.paused ?? null,
  });
  /** @param {string} url @param {any} init */
  const fakeFetch = async (url, init) => {
    if (url.startsWith("http://127.0.0.1:47615")) {
      const path = url.slice("http://127.0.0.1:47615".length);
      assert.equal(init?.headers?.Authorization, "Bearer tok");
      if (path === "/v1/session") {
        calls.sessionGets++;
        if (o.sessionDown) throw new TypeError("connection refused");
        return resp(JSON.stringify(session()));
      }
      if (path === "/v1/claim") {
        const body = JSON.parse(init.body);
        calls.claims.push(body);
        calls.order.push("claim");
        return resp(JSON.stringify(claimQueue.shift() ?? { go: true }));
      }
      if (path === "/v1/report") {
        calls.reports.push(JSON.parse(init.body));
        return resp('{"ok": true}');
      }
      if (path === "/v1/pdf") {
        calls.posts.push({ headers: init.headers, size: init.body.length });
        calls.order.push("post");
        return resp('{"result": "caught"}');
      }
      throw new Error("未知路径 " + path);
    }
    calls.pdfFetches.push(url);
    calls.order.push("fetch");
    assert.equal(init.credentials, "include");
    assert.equal(init.redirect, "follow");
    assert.ok(init.referrer.startsWith("https://pubs.demo.test/"));
    return (o.pdf ?? (() => resp(PDF)))(url);
  };
  const makeOrch = () => createOrchestrator({
    getConfig: async () => (o.token === null ? null : { port: 47615, token: "tok", fetchMode: o.mode ?? "fetch" }),
    fetch: /** @type {any} */ (fakeFetch),
    storage: { get: async (k) => store.get(k), set: async (k, v) => void store.set(k, JSON.parse(JSON.stringify(v))) },
    readPage: async (tabId) => ({ html: (o.pages ?? {})[tabId] ?? okPage(DOI_A), url: o.pageUrl ?? landing(tabId === 2 ? DOI_B : DOI_A) }),
    hasHostAccess: async () => o.access ?? true,
    download: async (opt) => {
      calls.downloads.push(opt);
      const n = calls.downloads.length;
      if (o.dlThrow?.includes(n)) throw new Error("download failed");
      return n;
    },
    searchDownload: async (id) => dlItems[id],
    notify: async (id, msg) => void calls.notes.push(`${id}:${msg}`),
    setBadge: async (t) => void calls.badges.push(t),
    timers: {
      set: (n, ms) => void (calls.timers[n] = ms),
      clear: (n) => void delete calls.timers[n],
    },
  });
  const orch = makeOrch();
  /** 模拟 service worker 被回收：内存清空，storage.session 保留 */
  const restart = () => makeOrch();
  return { orch, calls, store, restart, dlItems };
}

/** 打开并完成一个 doi.org → 落地页的跳转 */
async function visit(h, tabId = 1, doi = DOI_A) {
  await h.orch.onDoiNavigation(tabId, `https://doi.org/${doi}`);
  await h.orch.onCompleted(tabId, landing(doi));
}

test("会话外不动作：无令牌、连不上、DOI 不在清单、非 pending", async () => {
  for (const o of [
    { token: null },
    { sessionDown: true },
    { items: [{ doi: DOI_B, state: "pending" }] },
    { items: [{ doi: DOI_A, state: "claimed" }] },
    { items: [{ doi: DOI_A, state: "pending" }], paused: { reason: "challenge", hint: "h" } },
  ]) {
    const h = harness(o);
    await visit(h);
    assert.deepEqual(h.calls.claims, []);
    assert.deepEqual(h.calls.pdfFetches, []);
    assert.deepEqual(h.calls.reports, []);
    assert.deepEqual((await h.orch.getState()).tracked, {});
  }
});

test("非 doi.org 的导航不跟踪", async () => {
  const h = harness();
  await h.orch.onDoiNavigation(1, "https://example.org/10.5555/a");
  await h.orch.onCompleted(1, landing(DOI_A));
  assert.equal(h.calls.sessionGets, 0);
  assert.deepEqual(h.calls.claims, []);
});

test("claim 之前不 fetch；go 后取第一个地址，通过即止并交付", async () => {
  const h = harness();
  await visit(h);
  assert.deepEqual(h.calls.order, ["claim", "fetch", "post"]);
  assert.deepEqual(h.calls.claims, [{ doi: DOI_A, host: "pubs.demo.test" }]);
  assert.deepEqual(h.calls.pdfFetches, [`https://pubs.demo.test/doi/pdf/${DOI_A}`]);
  assert.equal(h.calls.posts[0].headers["X-PaperNest-Method"], "meta");
  assert.equal(h.calls.posts[0].headers["X-PaperNest-Doi"], DOI_A);
  assert.equal(h.calls.posts[0].headers["X-PaperNest-Host"], "pubs.demo.test");
  assert.deepEqual((await h.orch.getState()).tracked, {});
});

test("两个地址依次试：第一个不是 PDF，第二个通过，一篇至多 2 次 fetch", async () => {
  const h = harness({
    pdf: (url) => (url.includes("pdfdirect") ? resp(PDF) : resp("<html>login</html>")),
  });
  await visit(h);
  assert.equal(h.calls.pdfFetches.length, 2);
  assert.ok(h.calls.pdfFetches[1].includes("pdfdirect"));
  assert.equal(h.calls.posts[0].headers["X-PaperNest-Method"], "template");
  assert.deepEqual(h.calls.reports, []);
});

test("两个都不过：report 最后一个 outcome，不交付", async () => {
  const h = harness({ pdf: () => resp("<html></html>", { status: 403 }) });
  await visit(h);
  assert.equal(h.calls.pdfFetches.length, 2);
  assert.deepEqual(h.calls.posts, []);
  assert.deepEqual(h.calls.reports, [
    { doi: DOI_A, outcome: "not_pdf", host: "pubs.demo.test", method: "template", http_status: 403 },
  ]);
});

test("超限：声明长度过大立即报 too_large，不再试第二个", async () => {
  const h = harness({ pdf: () => resp(PDF, { headers: { "content-length": "5000" } }) });
  await visit(h);
  assert.equal(h.calls.pdfFetches.length, 1);
  assert.equal(h.calls.reports[0].outcome, "too_large");
});

test("网络出错：报 network", async () => {
  const h = harness({
    pdf: () => {
      throw new TypeError("net");
    },
  });
  await visit(h);
  assert.equal(h.calls.reports.at(-1).outcome, "network");
});

test("未拿到 go 不 fetch：retry_after_s 起定时器（不低于 30 秒），到点再 claim", async () => {
  const h = harness({ claims: [{ go: false, retry_after_s: 5 }] });
  await visit(h);
  assert.deepEqual(h.calls.pdfFetches, []);
  assert.equal(h.calls.timers["claim:1"], 30000);
  await h.orch.onTimer("claim:1");
  assert.deepEqual(h.calls.order, ["claim", "claim", "fetch", "post"]);
});

test("stop 后不再 claim、不 fetch：quota 时通知", async () => {
  const h = harness({ claims: [{ go: false, stop: "quota" }] });
  await visit(h);
  assert.deepEqual(h.calls.pdfFetches, []);
  assert.equal(h.calls.claims.length, 1);
  assert.ok(h.calls.notes.some((n) => n.includes("今日额度已用完")));
  assert.deepEqual((await h.orch.getState()).tracked, {});
  await h.orch.onTimer("claim:1");
  assert.equal(h.calls.claims.length, 1);
});

test("定时器到点时软件已 paused：不再 claim", async () => {
  const o = { claims: [{ go: false, retry_after_s: 60 }], paused: /** @type {any} */ (null) };
  const h = harness(o);
  await visit(h);
  assert.equal((await h.orch.getState()).tracked["1"].stage, "waiting");
  o.paused = { reason: "challenge", hint: "h" };
  await h.orch.onTimer("claim:1");
  assert.equal(h.calls.claims.length, 1);
  assert.deepEqual(h.calls.pdfFetches, []);
  assert.deepEqual((await h.orch.getState()).tracked, {});
});

const PDF_ITEM = { state: "complete", mime: "application/pdf", filename: "C:\\dl\\PaperNest\\a.pdf" };
const HTML_ITEM = { state: "complete", mime: "text/html", filename: "C:\\dl\\PaperNest\\a.htm" };
const FORBIDDEN = { state: "interrupted", error: "SERVER_FORBIDDEN" };
/** 落地页给出两个候选（meta + 规则模板） */

test("fetch_mode=download：交给浏览器后不立刻报，等 onChanged；complete 且是 PDF 才报 handoff（只一次）", async () => {
  const h = harness({ mode: "download" });
  await visit(h);
  assert.deepEqual(h.calls.pdfFetches, []);
  assert.equal(h.calls.downloads.length, 1);
  assert.deepEqual(h.calls.downloads[0], {
    url: `https://pubs.demo.test/doi/pdf/${DOI_A}`,
    filename: "PaperNest/10.5555_a.pdf",
    conflictAction: "uniquify",
  });
  assert.deepEqual(h.calls.reports, []);
  assert.equal(h.calls.timers["download:1"], 180000);
  h.dlItems[1] = PDF_ITEM;
  await h.orch.onDownloadChanged(1, "complete");
  await h.orch.onDownloadChanged(1, "complete");
  assert.deepEqual(h.calls.reports, [{ doi: DOI_A, outcome: "handoff", host: "pubs.demo.test", method: "meta" }]);
  assert.equal(h.calls.timers["download:1"], undefined);
  assert.equal(h.calls.downloads.length, 1);
});

test("download：interrupted（SERVER_FORBIDDEN）→ 试第二个候选 → complete + pdf → handoff（method 是第二个）", async () => {
  const h = harness({ mode: "download" });
  await visit(h);
  h.dlItems[1] = FORBIDDEN;
  await h.orch.onDownloadChanged(1, "interrupted");
  assert.deepEqual(h.calls.reports, []);
  assert.equal(h.calls.downloads.length, 2);
  assert.equal(h.calls.downloads[1].url, `https://pubs.demo.test/doi/pdfdirect/${DOI_A}`);
  h.dlItems[2] = PDF_ITEM;
  await h.orch.onDownloadChanged(2, "complete");
  assert.deepEqual(h.calls.reports, [{ doi: DOI_A, outcome: "handoff", host: "pubs.demo.test", method: "template" }]);
  assert.equal(h.calls.downloads.length, 2);
});

test("download：两个候选都下成 text/html → report(not_pdf)，每篇 downloads.download 至多 2 次", async () => {
  const h = harness({ mode: "download" });
  await visit(h);
  h.dlItems[1] = HTML_ITEM;
  await h.orch.onDownloadChanged(1, "complete");
  h.dlItems[2] = HTML_ITEM;
  await h.orch.onDownloadChanged(2, "complete");
  assert.equal(h.calls.downloads.length, 2);
  assert.equal(h.calls.reports.length, 1);
  assert.equal(h.calls.reports[0].outcome, "not_pdf");
  assert.equal(h.calls.reports[0].method, "template");
});

test("download：两个候选都被中断 → not_pdf，detail 固定短语，403 / 401 带 http_status", async () => {
  const h = harness({ mode: "download" });
  await visit(h);
  h.dlItems[1] = { state: "interrupted", error: "SERVER_UNAUTHORIZED" };
  await h.orch.onDownloadChanged(1, "interrupted");
  h.dlItems[2] = FORBIDDEN;
  await h.orch.onDownloadChanged(2, "interrupted");
  assert.deepEqual(h.calls.reports, [
    { doi: DOI_A, outcome: "not_pdf", host: "pubs.demo.test", method: "template", http_status: 403, detail: "下载被中断（SERVER_FORBIDDEN）" },
  ]);
  const h2 = harness({ mode: "download", pages: { 1: `<html><head><meta name="citation_pdf_url" content="/doi/pdf/${DOI_A}"></head></html>` }, pageUrl: "https://other.test/a" });
  await visit(h2);
  h2.dlItems[1] = { state: "interrupted", error: "NETWORK_FAILED" };
  await h2.orch.onDownloadChanged(1, "interrupted");
  assert.deepEqual(h2.calls.reports, [{ doi: DOI_A, outcome: "not_pdf", host: "other.test", method: "meta", detail: "下载被中断（NETWORK_FAILED）" }]);
});

test("download：180 秒闹钟到点 → report(timeout)；之后迟到的完成事件被忽略", async () => {
  const h = harness({ mode: "download" });
  await visit(h);
  await h.orch.onTimer("download:1");
  assert.deepEqual(h.calls.reports, [{ doi: DOI_A, outcome: "timeout", host: "pubs.demo.test", method: "meta" }]);
  h.dlItems[1] = PDF_ITEM;
  await h.orch.onDownloadChanged(1, "complete");
  await h.orch.onTimer("download:1");
  assert.equal(h.calls.reports.length, 1);
});

test("download：service worker 重启（内存清空、storage.session 保留）后到达的 onChanged 仍被处理，闹钟也能恢复", async () => {
  const h = harness({ mode: "download" });
  await visit(h);
  const revived = h.restart();
  h.dlItems[1] = PDF_ITEM;
  await revived.onDownloadChanged(1, "complete");
  assert.deepEqual(h.calls.reports, [{ doi: DOI_A, outcome: "handoff", host: "pubs.demo.test", method: "meta" }]);
  const h2 = harness({ mode: "download" });
  await visit(h2);
  await h2.restart().onTimer("download:1");
  assert.equal(h2.calls.reports[0].outcome, "timeout");
});

test("download：不是本扩展发起的 downloadId 的事件被忽略", async () => {
  const h = harness({ mode: "download" });
  await visit(h);
  h.dlItems[99] = PDF_ITEM;
  await h.orch.onDownloadChanged(99, "complete");
  await h.orch.onDownloadChanged(1, "in_progress");
  await h.orch.onDownloadChanged(1, undefined);
  assert.deepEqual(h.calls.reports, []);
  assert.equal(h.calls.downloads.length, 1);
});

test("download：登记后 search 已是终态（事件先到或被漏掉）也能处理", async () => {
  const h = harness({ mode: "download", dl: { 1: PDF_ITEM } });
  await visit(h);
  assert.deepEqual(h.calls.reports, [{ doi: DOI_A, outcome: "handoff", host: "pubs.demo.test", method: "meta" }]);
});

test("download：download() 抛错记 network 并试下一个；两个都抛错报 network", async () => {
  const h = harness({ mode: "download", dlThrow: [1] });
  await visit(h);
  assert.equal(h.calls.downloads.length, 2);
  assert.deepEqual(h.calls.reports, []);
  h.dlItems[2] = PDF_ITEM;
  await h.orch.onDownloadChanged(2, "complete");
  assert.equal(h.calls.reports[0].outcome, "handoff");
  const h2 = harness({ mode: "download", dlThrow: [1, 2] });
  await visit(h2);
  assert.deepEqual(h2.calls.reports, [{ doi: DOI_A, outcome: "network", host: "pubs.demo.test", method: "template", detail: "浏览器下载失败" }]);
});

test("登录页：report(login_required)，通知，不 claim", async () => {
  const h = harness({ pages: { 1: "<html><body>Log in to access this article</body></html>" } });
  await visit(h);
  assert.deepEqual(h.calls.claims, []);
  assert.equal(h.calls.reports[0].outcome, "login_required");
  assert.ok(h.calls.notes.some((n) => n.includes("需要登录")));
});

test("主机未授权：报 no_pdf_link，不读页面不 claim", async () => {
  const h = harness({ access: false });
  await visit(h);
  assert.deepEqual(h.calls.claims, []);
  assert.deepEqual(h.calls.reports, [{ doi: DOI_A, outcome: "no_pdf_link", host: "pubs.demo.test", detail: "该网站未授权" }]);
});


test("没有 PDF 地址（无规则主机、无 meta）：报 no_pdf_link，不 claim", async () => {
  const h = harness({ pages: { 1: "<html><body>nothing</body></html>" }, pageUrl: "https://other.test/article" });
  await visit(h);
  assert.deepEqual(h.calls.claims, []);
  assert.equal(h.calls.reports[0].outcome, "no_pdf_link");
});

test("challenge：全局暂停、角标、通知；其他标签页被挂起；用户完成后解除并恢复", async () => {
  const items = [
    { doi: DOI_A, state: "pending" },
    { doi: DOI_B, state: "pending" },
  ];
  const pages = { 1: CHALLENGE_PAGE, 2: okPage(DOI_B) };
  const h = harness({ items, pages });
  await visit(h, 1, DOI_A);
  assert.deepEqual(h.calls.badges, ["!"]);
  assert.ok(h.calls.notes.some((n) => n.includes("人机验证")));
  assert.equal(h.calls.timers["challenge:1"], 300000);
  assert.deepEqual(h.calls.claims, []);

  await visit(h, 2, DOI_B);
  assert.deepEqual(h.calls.claims, []);
  assert.deepEqual(h.calls.pdfFetches, []);
  assert.equal((await h.orch.getState()).tracked["2"].stage, "held");

  // 用户完成验证：页面变成正常落地页，再次 onCompleted
  pages[1] = okPage(DOI_A);
  await h.orch.onCompleted(1, landing(DOI_A));
  assert.deepEqual(h.calls.badges, ["!", ""]);
  assert.equal(h.calls.timers["challenge:1"], undefined);
  assert.deepEqual(h.calls.claims.map((c) => c.doi).sort(), [DOI_A, DOI_B]);
  assert.equal(h.calls.posts.length, 2);
});

test("challenge 超时：report(challenge)，通知已暂停，所有跟踪清空；之后 paused 的会话什么都不做", async () => {
  const o = { pages: { 1: CHALLENGE_PAGE }, paused: /** @type {any} */ (null) };
  const h = harness(o);
  await visit(h);
  await h.orch.onTimer("challenge:1");
  assert.deepEqual(h.calls.reports, [
    { doi: DOI_A, outcome: "challenge", host: "pubs.demo.test", detail: "人机验证未在时限内完成" },
  ]);
  assert.ok(h.calls.notes.some((n) => n.includes("已暂停")));
  assert.deepEqual((await h.orch.getState()).tracked, {});
  o.paused = { reason: "challenge", hint: "h" };
  await visit(h);
  assert.deepEqual(h.calls.claims, []);
});

test("关闭正在等人机验证的标签页：解除全局暂停", async () => {
  const h = harness({ pages: { 1: CHALLENGE_PAGE } });
  await visit(h);
  await h.orch.onTabRemoved(1);
  assert.deepEqual(h.calls.badges, ["!", ""]);
  assert.deepEqual((await h.orch.getState()).tracked, {});
  assert.equal((await h.orch.getState()).challenge, null);
});

test("同一 DOI 只跟踪最先出现的标签页", async () => {
  const h = harness({ claims: [{ go: false, retry_after_s: 60 }] });
  await visit(h, 1);
  await h.orch.onDoiNavigation(5, `https://doi.org/${DOI_A}`);
  assert.deepEqual(Object.keys((await h.orch.getState()).tracked), ["1"]);
});

test("claim 响应无法解析：不 fetch，放弃本篇", async () => {
  const h = harness({ claims: [{ unexpected: true }] });
  await visit(h);
  assert.deepEqual(h.calls.pdfFetches, []);
  assert.deepEqual((await h.orch.getState()).tracked, {});
});
