// @ts-check
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { test } from "node:test";
import {
  analyzePage,
  classifyDenied,
  detectChallenge,
  extractPdfMeta,
  hostOf,
  matchRule,
  pdfUrlAllowed,
  registrableDomain,
} from "../lib/analyze.js";

const FIX = new URL("../../tests/fixtures/browser/", import.meta.url);
const read = (/** @type {string} */ name) => readFileSync(new URL(name, FIX), "utf-8");
const expected = JSON.parse(read("expected.json"));
const rules = JSON.parse(read("rules.json"));

test("expected.json 覆盖目录里每一个 html 样例", () => {
  const files = readdirSync(FIX).filter((f) => f.endsWith(".html")).sort();
  assert.deepEqual(Object.keys(expected).sort(), files);
});

for (const [name, exp] of Object.entries(expected)) {
  test(`与 Python 口径一致：${name}`, () => {
    const e = /** @type {any} */ (exp);
    const html = read(name);
    assert.equal(detectChallenge(html, e.url), e.challenge);
    const meta = extractPdfMeta(html, e.url);
    assert.equal(meta, e.pdf_meta);
    const rule = matchRule(hostOf(e.url), rules);
    const denied = classifyDenied(html, rule, meta !== null);
    assert.equal(denied, e.denied);
    assert.equal(denied === "login_required", e.login);
  });
}

test("analyzePage 判 challenge 后不返回 pdfUrls，即使页面带 citation_pdf_url", () => {
  const html = `<html><head><title>Just a moment...</title>
    <meta name="citation_pdf_url" content="https://a.test/x.pdf"></head></html>`;
  const r = analyzePage(html, "https://a.test/p", [], "10.1/x");
  assert.equal(r.kind, "challenge");
  assert.deepEqual(r.pdfUrls, []);
});

test("analyzePage：challenge、login、denied、ok 四类", () => {
  const wl = "https://onlinelibrary.example-wiley.test/doi/10.5555/demo.2024.0006";
  assert.equal(analyzePage(read("challenge_turnstile.html"), wl, rules).kind, "challenge");
  assert.equal(analyzePage(read("login_redirect.html"), wl, rules).kind, "login");
  assert.equal(analyzePage(read("no_access_purchase.html"), wl, rules).kind, "denied");
  const ok = analyzePage(read("landing_wiley_style.html"), wl, rules, "10.5555/demo.2024.0006");
  assert.equal(ok.kind, "ok");
  assert.deepEqual(ok.pdfUrls, [
    { url: "https://onlinelibrary.example-wiley.test/doi/pdf/10.5555/demo.2024.0006", method: "meta" },
    { url: "https://onlinelibrary.example-wiley.test/doi/pdfdirect/10.5555/demo.2024.0006", method: "template" },
  ]);
});

test("analyzePage：meta 与模板相同则去重；没有 doi 不生成模板；两者都无则 ok 且为空", () => {
  const html = '<meta name="citation_pdf_url" content="https://onlinelibrary.example-wiley.test/doi/pdfdirect/10.1/x">';
  const url = "https://onlinelibrary.example-wiley.test/doi/10.1/x";
  assert.equal(analyzePage(html, url, rules, "10.1/x").pdfUrls.length, 1);
  assert.equal(analyzePage("<p>hi</p>", url, rules).pdfUrls.length, 0);
  assert.equal(analyzePage("<p>hi</p>", "https://unknown.test/a", rules, "10.1/x").pdfUrls.length, 0);
});

test("检测口径细节：URL 标记、不可见徽标、Cloudflare 统计脚本、正文提验证码", () => {
  assert.equal(detectChallenge("<html><body>x</body></html>", "https://a.test/?__cf_chl_tk=1"), true);
  const badge =
    '<html><head><meta name="citation_title" content="T"></head><body>' +
    '<iframe src="https://www.google.com/recaptcha/api2/anchor?size=invisible"></iframe></body></html>';
  assert.equal(detectChallenge(badge, "https://a.test/x"), false);
  assert.equal(detectChallenge('<div class="g-recaptcha" data-size="invisible"></div>', "u"), false);
  const beacon =
    '<html><head><title>Paper</title></head><body><script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></body></html>';
  assert.equal(detectChallenge(beacon, "https://a.test/x"), false);
  assert.equal(detectChallenge("<title>Attention Required! | Cloudflare</title>", "u"), true);
  assert.equal(detectChallenge("<p>Press &amp; Hold to confirm</p>", "u"), true);
  assert.equal(detectChallenge("<script>var a = '<p>detected unusual traffic</p>'</script>", "u"), false);
});

test("extractPdfMeta：空内容、大小写、重复取第一个", () => {
  const base = "https://a.test/doi/x";
  assert.equal(extractPdfMeta('<meta name="citation_pdf_url" content=" ">', base), null);
  assert.equal(
    extractPdfMeta('<META NAME="Citation_PDF_URL" CONTENT="/p.pdf"><meta name="citation_pdf_url" content="/q.pdf">', base),
    "https://a.test/p.pdf",
  );
});

test("matchRule：子域匹配、不做子串匹配、大小写无关", () => {
  const r = [{ name: "E", hosts: ["sciencedirect.com"] }];
  assert.equal(matchRule("www.sciencedirect.com", r)?.name, "E");
  assert.equal(matchRule("WWW.ScienceDirect.COM.", r)?.name, "E");
  assert.equal(matchRule("evilsciencedirect.com", r), null);
  assert.equal(matchRule("sciencedirect.com.evil.test", r), null);
  assert.equal(matchRule("", r), null);
});

test("pdfUrlAllowed：必须 https，且同可注册域或在规则主机内", () => {
  const rule = { name: "A", hosts: ["pubs.acs.org"] };
  const landing = "https://pubs.acs.org/doi/10.1021/x";
  assert.equal(pdfUrlAllowed("https://pubs.acs.org/doi/pdf/10.1021/x", landing, rule), true);
  assert.equal(pdfUrlAllowed("http://pubs.acs.org/doi/pdf/10.1021/x", landing, rule), false);
  assert.equal(pdfUrlAllowed("https://cdn.acs.org/x.pdf", landing, rule), true); // 同可注册域
  assert.equal(pdfUrlAllowed("https://evil.example/x.pdf", landing, rule), false);
  assert.equal(pdfUrlAllowed("https://evilacs.org/x.pdf", landing, rule), false);
  assert.equal(pdfUrlAllowed("https://files.cdn.test/x.pdf", "https://a.test/p", { name: "B", hosts: ["cdn.test"] }), true);
  assert.equal(pdfUrlAllowed("not a url", landing, rule), false);
  assert.equal(pdfUrlAllowed("https://x.co.uk/a.pdf", "https://y.co.uk/p", null), false);
  assert.equal(pdfUrlAllowed("https://dl.y.co.uk/a.pdf", "https://www.y.co.uk/p", null), true);
});

test("registrableDomain", () => {
  assert.equal(registrableDomain("a.b.example.com"), "example.com");
  assert.equal(registrableDomain("a.b.example.co.uk"), "example.co.uk");
  assert.equal(registrableDomain("127.0.0.1"), "127.0.0.1");
});

test("prefer_template：模板地址排在 citation_pdf_url 前面（Wiley 的 /doi/pdf/ 是阅读器页面）", () => {
  const html = '<html><head><title>A</title><meta name="citation_pdf_url" content="https://onlinelibrary.wiley.com/doi/pdf/10.1/x"></head><body>x</body></html>';
  const rule = { name: "W", hosts: ["onlinelibrary.wiley.com"], pdf_url_template: "https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}", denied_markers: [], login_markers: [] };
  const url = "https://advanced.onlinelibrary.wiley.com/doi/10.1/x";
  const plain = analyzePage(html, url, [rule], "10.1/x");
  assert.deepEqual(plain.pdfUrls.map((c) => c.method), ["meta", "template"]);
  const pref = analyzePage(html, url, [{ ...rule, prefer_template: true }], "10.1/x");
  assert.deepEqual(pref.pdfUrls.map((c) => c.method), ["template", "meta"]);
  assert.equal(pref.pdfUrls[0].url, "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1/x");
});
