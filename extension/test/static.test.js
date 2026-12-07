// @ts-check
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { snapshotPage } from "../lib/inject.js";

const EXT = new URL("../", import.meta.url);
const ROOT = new URL("../../", import.meta.url);
const text = (/** @type {URL} */ base, /** @type {string} */ rel) => readFileSync(new URL(rel, base), "utf-8");
const manifest = JSON.parse(text(EXT, "manifest.json"));

/** 扩展下除 test/ 以外的全部 .js 文件，路径相对 extension/ */
function sourceFiles(dir = "") {
  /** @type {string[]} */
  const out = [];
  for (const ent of readdirSync(new URL(dir, EXT), { withFileTypes: true })) {
    if (ent.name === "test") continue;
    const rel = dir + ent.name;
    if (ent.isDirectory()) out.push(...sourceFiles(rel + "/"));
    else if (ent.name.endsWith(".js")) out.push(rel);
  }
  return out.sort();
}
const files = sourceFiles();

test("源文件清单符合规格布局", () => {
  for (const f of ["background.js", "options.js", "lib/analyze.js", "lib/protocol.js", "lib/limits.js", "lib/orchestrate.js"]) {
    assert.ok(files.includes(f), `缺 ${f}`);
  }
});

test("每个 .js 首行是 // @ts-check", () => {
  for (const f of files) assert.equal(text(EXT, f).split(/\r?\n/, 1)[0], "// @ts-check", f);
});

// ---- manifest ----

test("manifest：MV3、模块化 service worker、选项页", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.deepEqual(manifest.background, { service_worker: "background.js", type: "module" });
  assert.equal(manifest.options_page, "options.html");
  // 角标要用 chrome.action，必须声明 action 键；不带弹出页
  assert.deepEqual(manifest.action, { default_title: "PaperNest 下载助手" });
  for (const f of ["background.js", "options.html"]) assert.ok(existsSync(new URL(f, EXT)));
});

test("manifest 权限是白名单，逐项比对", () => {
  assert.deepEqual([...manifest.permissions].sort(), ["alarms", "downloads", "notifications", "scripting", "storage", "webNavigation"]);
  const banned = ["cookies", "webRequest", "webRequestBlocking", "declarativeNetRequest", "declarativeNetRequestWithHostAccess", "declarativeNetRequestFeedback", "debugger", "proxy", "tabs", "history", "management"];
  for (const p of banned) assert.ok(!manifest.permissions.includes(p), p);
  assert.equal(manifest.optional_permissions, undefined);
  assert.deepEqual(manifest.optional_host_permissions, ["https://*/*"]);
});

// 规则主机按"本身及子域"匹配（matchRule），主机权限用 *. 写法保持同一口径：Wiley 落地页在 advanced.onlinelibrary.wiley.com 等子域上
test("manifest 主机权限：固定清单", () => {
  assert.deepEqual([...manifest.host_permissions].sort(), [
    "http://127.0.0.1/*",
    "https://doi.org/*",
    "https://*.cell.com/*",
    "https://*.link.springer.com/*",
    "https://*.nature.com/*",
    "https://*.onlinelibrary.wiley.com/*",
    "https://*.pubs.acs.org/*",
    "https://*.pubs.rsc.org/*",
    "https://*.science.org/*",
    "https://*.sciencedirect.com/*",
  ].sort());
});

/** 极简解析：只取 `hosts: [a, b]` 这一行 */
function ruleHosts() {
  const yaml = text(ROOT, "src/papernest/adapters/data/publisher_rules.yaml");
  const hosts = [];
  for (const line of yaml.split(/\r?\n/)) {
    const m = /^\s*hosts:\s*\[(.*)\]\s*$/.exec(line);
    if (m) hosts.push(...m[1].split(",").map((h) => h.trim().replace(/^["']|["']$/g, "")).filter(Boolean));
  }
  return hosts;
}

test("必需主机权限与 publisher_rules.yaml 的主机一致", () => {
  const rules = ruleHosts();
  assert.ok(rules.length >= 8);
  const origins = /** @type {string[]} */ (manifest.host_permissions)
    .map((p) => new URL(p.replace("://*.", "://")).hostname)
    .filter((h) => h !== "127.0.0.1" && h !== "doi.org");
  const covers = (/** @type {string} */ h, /** @type {string} */ r) => h === r || h.endsWith("." + r);
  for (const r of rules) assert.ok(origins.some((h) => covers(h, r)), `规则主机 ${r} 没有主机权限`);
  for (const h of origins) assert.ok(rules.some((r) => covers(h, r)), `主机权限 ${h} 不在任何规则里`);
});

test("manifest 版本与 pyproject.toml 一致（去掉预发布后缀）", () => {
  const m = /^version\s*=\s*"([^"]+)"/m.exec(text(ROOT, "pyproject.toml"));
  assert.ok(m);
  const base = /^(\d+\.\d+\.\d+)/.exec(m[1]);
  assert.ok(base);
  assert.equal(manifest.version, base[1]);
});

test("图标 16/48/128 存在且是对应尺寸的 PNG", () => {
  for (const n of [16, 48, 128]) {
    const buf = readFileSync(new URL(`icons/icon${n}.png`, EXT));
    assert.equal(buf.subarray(1, 4).toString("latin1"), "PNG");
    assert.equal(buf.readUInt32BE(16), n);
    assert.equal(buf.readUInt32BE(20), n);
    assert.equal(manifest.icons[String(n)], `icons/icon${n}.png`);
  }
});

test("pyproject 的 force-include 覆盖 extension/ 下除 test/ 外的所有条目", () => {
  const py = text(ROOT, "pyproject.toml");
  const section = /\[tool\.hatch\.build\.targets\.wheel\.force-include\]([\s\S]*?)(?:\n\[|$)/.exec(py);
  assert.ok(section, "缺 force-include");
  const entries = readdirSync(EXT).filter((n) => n !== "test");
  for (const e of entries) {
    assert.match(section[1], new RegExp(`"extension/${e.replace(/\./g, "\\.")}"\\s*=\\s*"papernest/extension/${e.replace(/\./g, "\\.")}"`), e);
  }
  assert.ok(!/extension\/test/.test(section[1]));
});

// ---- 第 8 节：不做的事 ----

const ALWAYS = [
  [/userAgent/, "不改 User-Agent"],
  [/webdriver/i, "不碰 navigator.webdriver"],
  [/declarativeNetRequest/, "不改请求头"],
  [/setExtraHTTPHeaders/, "不改请求头"],
  [/Object\.defineProperty\(navigator/, "不伪装 navigator"],
  [/\.click\(/, "不点页面元素"],
  [/dispatchEvent/, "不派发事件"],
  [/\b(solve|2captcha|anti-captcha)/i, "不求解验证码"],
  [/\.submit\(/, "不提交表单"],
  [/tabs\.create/, "不自己开页面"],
  [/windows\.create/, "不自己开窗口"],
  [/tabs\.update/, "不自己跳转页面"],
  [/location\.href\s*=(?!=)/, "不跳转"],
  [/location\.assign/, "不跳转"],
  [/chrome\.(cookies|webRequest|debugger|proxy|history|management)\b/, "不读浏览数据"],
  [/chrome\.tabs\.(?!onRemoved\b)/, "tabs 只允许 onRemoved"],
  [/downloads\.removeFile/, "不删下载文件"],
  [/downloads\.erase/, "不清下载记录"],
  [/downloads\.open/, "不打开下载文件"],
];
const NOT_OPTIONS = [
  [/password/i, "不碰密码"],
  [/input\[/, "不读输入框"],
  [/\.value\s*=(?!=)/, "不写输入框"],
  [/\bform\b/i, "不碰表单"],
];

test("静态扫描：不出现第 8 节列出的禁用写法", () => {
  for (const f of files) {
    const src = text(EXT, f);
    const rules = f.startsWith("options.") ? ALWAYS : [...ALWAYS, ...NOT_OPTIONS];
    for (const [re, why] of rules) assert.ok(!re.test(src), `${f}：${why}（${re}）`);
  }
});

test("注入页面的函数只返回 outerHTML 前 2 MB 与 location.href", () => {
  const src = snapshotPage.toString().replace(/\s+/g, " ");
  assert.equal(
    src,
    "function snapshotPage() { return { html: document.documentElement.outerHTML.slice(0, 2 * 1024 * 1024), url: location.href, }; }",
  );
  const bg = text(EXT, "background.js");
  assert.equal((bg.match(/executeScript\(/g) ?? []).length, 1);
  assert.match(bg, /executeScript\(\{ target: \{ tabId \}, func: snapshotPage \}\)/);
});

test("README 写明不做的事", () => {
  const readme = text(EXT, "README.md");
  for (const k of ["不伪装", "不过验证码", "不碰密码", "不读 cookie", "不自己打开", "不在会话外工作", "不绕过节奏"]) {
    assert.ok(readme.includes(k), k);
  }
});

