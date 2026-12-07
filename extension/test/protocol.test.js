// @ts-check
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  buildClaim,
  buildReport,
  describeProbe,
  doiFromDoiOrgUrl,
  doiToFilename,
  endpoint,
  normalizeDoi,
  OUTCOMES,
  parseClaim,
  parsePdfResult,
  parseSession,
  pdfHeaders,
} from "../lib/protocol.js";

const cases = JSON.parse(readFileSync(new URL("../../tests/fixtures/doi_cases.json", import.meta.url), "utf-8"));

test("DOI 归一化与 Python 共享样例一致", () => {
  assert.ok(cases.length >= 20);
  for (const c of cases) assert.equal(normalizeDoi(c.input), c.expected, JSON.stringify(c.input));
});

test("doiFromDoiOrgUrl", () => {
  assert.equal(doiFromDoiOrgUrl("https://doi.org/10.1021/JACS.1c01234"), "10.1021/jacs.1c01234");
  assert.equal(doiFromDoiOrgUrl("https://doi.org/10.1000/abc%2Fdef?x=1"), "10.1000/abc/def");
  assert.equal(doiFromDoiOrgUrl("https://doi.org/"), null);
  assert.equal(doiFromDoiOrgUrl("https://example.org/10.1000/x"), null);
  assert.equal(doiFromDoiOrgUrl("garbage"), null);
});

test("doiToFilename 只留安全字符", () => {
  assert.equal(doiToFilename("10.1002/(sici)1521<x>"), "10.1002__sici_1521_x_");
});

test("请求构造字段固定", () => {
  assert.deepEqual(buildClaim("10.1/x", "a.test"), { doi: "10.1/x", host: "a.test" });
  assert.deepEqual(buildReport({ doi: "10.1/x", outcome: "challenge", host: "a.test" }), {
    doi: "10.1/x",
    outcome: "challenge",
    host: "a.test",
  });
  assert.deepEqual(
    buildReport({ doi: "10.1/x", outcome: "not_pdf", host: "a.test", method: "meta", httpStatus: 403, detail: "x" }),
    { doi: "10.1/x", outcome: "not_pdf", host: "a.test", method: "meta", http_status: 403, detail: "x" },
  );
  assert.equal(buildReport({ doi: "d", outcome: "network", host: "h", detail: "a".repeat(500) }).detail?.toString().length, 200);
  assert.throws(() => buildReport({ doi: "d", outcome: "bogus", host: "h" }));
  assert.throws(() => buildReport({ doi: "d", outcome: "network", host: "h", method: /** @type {any} */ ("click") }));
  assert.ok(OUTCOMES.includes("handoff"));
  assert.deepEqual(pdfHeaders("tok", "10.1/x", "template", "cdn.a.test"), {
    Authorization: "Bearer tok",
    "Content-Type": "application/pdf",
    "X-PaperNest-Doi": "10.1/x",
    "X-PaperNest-Method": "template",
    "X-PaperNest-Host": "cdn.a.test",
  });
  assert.equal(endpoint(47615, "/v1/session"), "http://127.0.0.1:47615/v1/session");
});

const goodSession = () => ({
  session: "s1",
  items: [{ doi: "10.1/X", state: "pending" }],
  rules: [{ name: "R", hosts: ["a.test"], pdf_url_template: null, denied_markers: [], login_markers: [] }],
  max_bytes: 1000,
  challenge_wait_s: 300,
  paused: null,
});

test("parseSession 接受完整响应并归一化 DOI", () => {
  const s = parseSession(goodSession());
  assert.equal(s?.items[0].doi, "10.1/x");
  assert.equal(s?.paused, null);
  const p = parseSession({ ...goodSession(), paused: { reason: "challenge", hint: "h" } });
  assert.deepEqual(p?.paused, { reason: "challenge", hint: "h" });
});

test("parseSession 拒绝缺字段或类型不对", () => {
  for (const k of ["session", "items", "rules", "max_bytes", "challenge_wait_s", "paused"]) {
    const o = /** @type {any} */ (goodSession());
    delete o[k];
    assert.equal(parseSession(o), null, `缺 ${k}`);
  }
  assert.equal(parseSession(null), null);
  assert.equal(parseSession({ ...goodSession(), max_bytes: 0 }), null);
  assert.equal(parseSession({ ...goodSession(), items: [{ doi: "10.1/x", state: "weird" }] }), null);
  assert.equal(parseSession({ ...goodSession(), items: [{ doi: "10.1/x" }] }), null);
  assert.equal(parseSession({ ...goodSession(), rules: [{ name: "R" }] }), null);
  assert.equal(parseSession({ ...goodSession(), paused: { reason: "x" } }), null);
});

test("parseClaim", () => {
  assert.deepEqual(parseClaim({ go: true }), { go: true });
  assert.deepEqual(parseClaim({ go: false, retry_after_s: 12 }), { go: false, retry_after_s: 12 });
  assert.deepEqual(parseClaim({ go: false, stop: "quota" }), { go: false, stop: "quota" });
  assert.equal(parseClaim({ go: false }), null);
  assert.equal(parseClaim({}), null);
  assert.equal(parseClaim("x"), null);
});

test("parsePdfResult", () => {
  assert.equal(parsePdfResult({ result: "caught" }), "caught");
  assert.equal(parsePdfResult({ result: "duplicate" }), "duplicate");
  assert.equal(parsePdfResult({ result: "mismatch" }), "mismatch");
  assert.equal(parsePdfResult({ result: "ok" }), null);
  assert.equal(parsePdfResult({}), null);
});

test("describeProbe 的四种文字", () => {
  assert.equal(describeProbe({ hasToken: false }), "未配对：请先粘贴令牌");
  assert.equal(describeProbe({ hasToken: true, networkError: true }), "已配对（软件未在等待）");
  assert.equal(describeProbe({ hasToken: true, status: 401 }), "令牌不对");
  assert.equal(describeProbe({ hasToken: true, status: 200, body: goodSession() }), "已配对，软件正在等待 1 篇");
  assert.equal(describeProbe({ hasToken: true, status: 500 }), "连不上");
});

test("parseSession：prefer_template 只收布尔值，缺省 false", () => {
  const s = goodSession();
  const ok = parseSession({ ...s, rules: [{ ...s.rules[0], prefer_template: true }] });
  assert.equal(ok?.rules[0].prefer_template, true);
  assert.equal(parseSession(s)?.rules[0].prefer_template, false);
  assert.equal(parseSession({ ...s, rules: [{ ...s.rules[0], prefer_template: "yes" }] }), null);
});
