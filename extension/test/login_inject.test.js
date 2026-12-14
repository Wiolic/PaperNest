// @ts-check
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { fillAndSubmit, inspectLoginPage, parseCredentialsResponse, DEFAULT_SUBMIT_TEXTS } from "../lib/login_inject.js";
import { loadPage } from "./dom_stub.js";

const FIXTURES = new URL("../../tests/fixtures/browser/login/", import.meta.url);
const page = (/** @type {string} */ name) => readFileSync(new URL(name, FIXTURES), "utf-8");

const EMPTY = { usernameSelector: "", passwordSelector: "", submitMode: "auto", submitSelector: "", submitTexts: [...DEFAULT_SUBMIT_TEXTS] };
const MARKERS = { secondFactor: ["短信验证码", "动态码", "二次认证", "二次验证", "captcha"], error: ["用户名或密码错误"] };
const USER = "u-test-0001";
const SECRET = "s3cret-Zz!";

/**
 * 载入页面，跑 fn，再还原全局。
 * @template T
 * @param {string} html
 * @param {(doc: any) => Promise<T> | T} fn
 * @param {{runLate?: boolean}} [opt]
 */
async function on(html, fn, opt) {
  const { doc, restore } = loadPage(html, opt);
  try {
    return await fn(doc);
  } finally {
    restore();
  }
}
/** @param {any} doc */
const clicks = (doc) => doc.log.filter((l) => l.type === "click");
/** @param {any} doc */
const submits = (doc) => doc.log.filter((l) => l.type === "submit");

// ---- inspectLoginPage ----

test("inspect：单页应用登录页 hasForm，常驻的扫码与空表单提示不触发其他三个判定", async () => {
  await on(page("spa_click.html"), async () => {
    const r = await inspectLoginPage(EMPTY, MARKERS, 0);
    assert.deepEqual(r, { hasForm: true, captcha: false, secondFactor: false, error: false });
  });
});

test("inspect：传统表单 hasForm、其余皆假", async () => {
  await on(page("plain_form.html"), async () => {
    assert.deepEqual(await inspectLoginPage(EMPTY, MARKERS, 0), { hasForm: true, captcha: false, secondFactor: false, error: false });
  });
});

test("inspect：图形验证码按结构判（输入框名字 + 验证码图片）", async () => {
  await on(page("captcha.html"), async () => {
    const r = await inspectLoginPage(EMPTY, MARKERS, 0);
    assert.equal(r.hasForm, true);
    assert.equal(r.captcha, true);
  });
});

test("inspect：只有验证码图片也算图形验证码", async () => {
  const html = '<body><form><input type="text" name="u"><input type="password"><img src="/api/captcha.png"></form></body>';
  await on(html, async () => assert.equal((await inspectLoginPage(EMPTY, MARKERS, 0)).captcha, true));
});

test("inspect：短信验证码页判二次验证，不算图形验证码", async () => {
  await on(page("second_factor.html"), async () => {
    const r = await inspectLoginPage(EMPTY, MARKERS, 0);
    assert.equal(r.secondFactor, true);
    assert.equal(r.captcha, false);
    assert.equal(r.hasForm, true);
  });
});

test("inspect：error_markers 命中才报 error；没配标记就不报", async () => {
  await on(page("error.html"), async () => {
    const r = await inspectLoginPage(EMPTY, MARKERS, 0);
    assert.equal(r.error, true);
    assert.equal(r.hasForm, true);
    assert.equal((await inspectLoginPage(EMPTY, { secondFactor: [], error: [] }, 0)).error, false);
    assert.equal((await inspectLoginPage(EMPTY, undefined, 0)).error, false);
  });
});

test("inspect：只有扫码区，没有密码框", async () => {
  await on(page("no_form.html"), async () => {
    const r = await inspectLoginPage(EMPTY, MARKERS, 300);
    assert.equal(r.hasForm, false);
    assert.equal(r.captcha, false);
  });
});

test("inspect：隐藏元素不算（隐藏的密码框、隐藏的错误提示）", async () => {
  const html =
    '<body><input type="password" style="display:none"><div style="display:none">用户名或密码错误</div><div hidden>短信验证码</div></body>';
  await on(html, async () => {
    assert.deepEqual(await inspectLoginPage(EMPTY, MARKERS, 0), { hasForm: false, captcha: false, secondFactor: false, error: false });
  });
});

test("inspect：表单晚渲染——在等待时限内轮询到 hasForm；时限太短则为假", async () => {
  await on(
    page("late_render.html"),
    async () => {
      const t0 = Date.now();
      const r = await inspectLoginPage(EMPTY, MARKERS, 3000);
      assert.equal(r.hasForm, true);
      assert.ok(Date.now() - t0 < 2500, "找到就返回，不必等满");
    },
    { runLate: true },
  );
  await on(page("late_render.html"), async () => assert.equal((await inspectLoginPage(EMPTY, MARKERS, 200)).hasForm, false), { runLate: true });
});

test("inspect：返回值只有四个布尔，不带页面文字", async () => {
  await on(page("error.html"), async () => {
    const r = await inspectLoginPage(EMPTY, MARKERS, 0);
    assert.deepEqual(Object.keys(r).sort(), ["captcha", "error", "hasForm", "secondFactor"]);
    for (const v of Object.values(r)) assert.equal(typeof v, "boolean");
  });
});

// ---- fillAndSubmit：找框 ----

test("fill：自动找账号框与密码框，用原生 setter 赋值并派发 input、change", async () => {
  await on(page("spa_click.html"), async (doc) => {
    const r = await fillAndSubmit(USER, SECRET, EMPTY);
    assert.deepEqual(r, { submitted: true });
    const sets = doc.log.filter((/** @type {any} */ l) => l.type === "set");
    assert.deepEqual(sets.map((/** @type {any} */ l) => l.el.attrs.name), ["username", "password"]);
    assert.deepEqual(sets.map((/** @type {any} */ l) => l.value), [USER, SECRET]);
    const events = doc.log.filter((/** @type {any} */ l) => l.type === "event");
    assert.deepEqual(events.map((/** @type {any} */ l) => `${l.el.attrs.name}:${l.name}`), [
      "username:input",
      "username:change",
      "password:input",
      "password:change",
    ]);
  });
});

test("fill：两个可见密码框 → no_fields，什么都不填不点", async () => {
  await on(page("two_passwords.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_fields" });
    assert.equal(doc.log.length, 0);
  });
});

test("fill：没有密码框 → no_fields", async () => {
  await on(page("no_form.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_fields" });
    assert.equal(doc.log.length, 0);
  });
});

test("fill：找不到账号框 → no_fields", async () => {
  await on('<body><form><input type="password"><button type="submit">登录</button></form></body>', async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_fields" });
    assert.equal(doc.log.length, 0);
  });
});

test("fill：账号框取密码框之前最近的可见文本框，隐藏框与 hidden 类型不算", async () => {
  const html =
    '<body><form><input type="text" name="far"><input type="text" name="near"><input type="hidden" name="h">' +
    '<input type="text" name="invisible" style="display:none"><input type="password"><input type="text" name="after">' +
    '<button type="submit">登录</button></form></body>';
  await on(html, async (doc) => {
    await fillAndSubmit(USER, SECRET, EMPTY);
    const sets = doc.log.filter((/** @type {any} */ l) => l.type === "set");
    assert.equal(sets[0].el.attrs.name, "near");
  });
});

test("fill：配置了选择器就用选择器；账号选择器匹配不唯一 → no_fields", async () => {
  await on(page("plain_form.html"), async (doc) => {
    const r = await fillAndSubmit(USER, SECRET, { ...EMPTY, usernameSelector: "#username", passwordSelector: "#password" });
    assert.deepEqual(r, { submitted: true });
    assert.equal(doc.log.filter((/** @type {any} */ l) => l.type === "set").length, 2);
  });
  await on(page("plain_form.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, usernameSelector: "input" }), { submitted: false, reason: "no_fields" });
    assert.equal(doc.log.length, 0);
  });
});

test("fill：密码框不在表单里（单页应用）时，范围取同时包住两个框的最小祖先", async () => {
  const html =
    '<body><div class="outer"><button type="button">登录</button><div class="inner"><input type="text"><input type="password"></div></div>' +
    '<div class="elsewhere"><button type="button">登录</button></div></body>';
  await on(html, async (doc) => {
    const r = await fillAndSubmit(USER, SECRET, EMPTY);
    assert.deepEqual(r, { submitted: true });
    assert.equal(clicks(doc).length, 1);
    assert.equal(clicks(doc)[0].el.parentElement.attrs.class, "outer");
  });
});

// ---- fillAndSubmit：提交 ----

test("fill auto：单页应用，按钮在表单外一层 → 只点「登录」一次，不碰「刷新二维码」", async () => {
  await on(page("spa_click.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: true });
    assert.equal(clicks(doc).length, 1);
    assert.match(clicks(doc)[0].el.attrs.class, /content_submit/);
    assert.equal(submits(doc).length, 0);
  });
});

test("fill auto：文字去空白、转小写后整串相等（「登 录」「LOGIN」）", async () => {
  await on('<body><form><input type="text"><input type="password"></form><button type="button"> 登 录 </button></body>', async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: true });
    assert.equal(clicks(doc).length, 1);
  });
  await on('<body><form><input type="text"><input type="password"></form><a role="button">LOGIN</a></body>', async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: true });
    assert.equal(clicks(doc).length, 1);
  });
  await on('<body><form><input type="text"><input type="password"></form><button type="button">登录并记住</button></body>', async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_submit" });
    assert.equal(doc.log.length, 0, "整串相等才算候选，也不填");
  });
});

test("fill auto：按钮在表单外第 4 层 → no_submit，什么都不填不点", async () => {
  await on(page("auto_far_button.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_submit" });
    assert.equal(doc.log.length, 0);
  });
});

test("fill auto：同一层两个候选（登录 / Login）→ no_submit，不点", async () => {
  await on(page("auto_two_buttons.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_submit" });
    assert.equal(clicks(doc).length, 0);
    assert.equal(doc.log.length, 0);
  });
});

test("fill auto：隐藏与禁用的按钮不算候选", async () => {
  const html =
    '<body><form><input type="text"><input type="password"></form><button type="button" style="display:none">登录</button>' +
    '<button type="button" disabled>登录</button><button type="button" class="ok">登录</button></body>';
  await on(html, async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: true });
    assert.equal(clicks(doc)[0].el.attrs.class, "ok");
  });
});

test("fill auto：传统表单有提交按钮 → requestSubmit，不点击", async () => {
  await on(page("plain_form.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: true });
    assert.equal(submits(doc).length, 1);
    assert.equal(submits(doc)[0].submitter, null);
    assert.equal(clicks(doc).length, 0);
  });
});

test("fill auto：不在「范围」外找按钮（范围外的「登录」不用，表单内已有提交按钮则不点）", async () => {
  const html =
    '<body><form><input type="text"><input type="password"><button type="submit">提交</button></form><button type="button">登录</button></body>';
  await on(html, async (doc) => {
    await fillAndSubmit(USER, SECRET, EMPTY);
    assert.equal(clicks(doc).length, 0);
    assert.equal(submits(doc).length, 1);
  });
});

test("fill form：只 requestSubmit；密码框不在表单里 → no_form；submit_selector 作 submitter", async () => {
  await on(page("plain_form.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitMode: "form" }), { submitted: true });
    assert.equal(submits(doc).length, 1);
    assert.equal(clicks(doc).length, 0);
  });
  await on(page("plain_form.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitMode: "form", submitSelector: ".btn-submit" }), { submitted: true });
    assert.equal(submits(doc)[0].submitter.attrs.class, "btn-submit");
  });
  await on('<body><div><input type="text"><input type="password"></div></body>', async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitMode: "form" }), { submitted: false, reason: "no_form" });
    assert.equal(doc.log.length, 0);
  });
});

test("fill form：单页应用里 requestSubmit 被调用但没有点击（页面是否响应留给 ★ 验收）", async () => {
  await on(page("spa_click.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitMode: "form" }), { submitted: true });
    assert.equal(clicks(doc).length, 0);
    assert.equal(submits(doc).length, 1);
  });
});

test("fill click：submit_selector 唯一匹配才点；没配、0 个、多个都 no_submit 且不填不点", async () => {
  await on(page("spa_click.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitMode: "click", submitSelector: "button.content_submit" }), { submitted: true });
    assert.equal(clicks(doc).length, 1);
    assert.equal(submits(doc).length, 0);
  });
  for (const cfg of [
    { ...EMPTY, submitMode: "click", submitSelector: "" },
    { ...EMPTY, submitMode: "click", submitSelector: ".no-such" },
    { ...EMPTY, submitMode: "click", submitSelector: ".go-btn" },
  ]) {
    await on(page("click_ambiguous.html"), async (doc) => {
      assert.deepEqual(await fillAndSubmit(USER, SECRET, /** @type {any} */ (cfg)), { submitted: false, reason: "no_submit" });
      assert.equal(doc.log.length, 0);
    });
  }
});

test("fill click：选择器匹配的元素不可见 → no_submit", async () => {
  await on('<body><form><input type="text"><input type="password"></form><button class="go" style="display:none">登录</button></body>', async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitMode: "click", submitSelector: ".go" }), { submitted: false, reason: "no_submit" });
    assert.equal(doc.log.length, 0);
  });
});

test("fill auto：submit_selector 非空就当 click 用", async () => {
  await on(page("click_ambiguous.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitSelector: ".go-btn" }), { submitted: false, reason: "no_submit" });
    assert.equal(doc.log.length, 0);
  });
  await on(page("spa_click.html"), async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, submitSelector: ".content_submit" }), { submitted: true });
    assert.equal(clicks(doc).length, 1);
  });
});

test("fill：一次调用至多提交一次", async () => {
  for (const name of ["spa_click.html", "plain_form.html"]) {
    await on(page(name), async (doc) => {
      await fillAndSubmit(USER, SECRET, EMPTY);
      assert.equal(clicks(doc).length + submits(doc).length, 1, name);
    });
  }
});

test("fill：表单晚渲染后可用（时限由调用方的 inspect 等）", async () => {
  await on(
    page("late_render.html"),
    async (doc) => {
      assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_fields" });
      await inspectLoginPage(EMPTY, MARKERS, 3000);
      assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: true });
      assert.equal(clicks(doc).length, 1);
    },
    { runLate: true },
  );
});

test("fill：返回值里没有账号、密码、字段值", async () => {
  for (const name of ["spa_click.html", "two_passwords.html", "auto_far_button.html", "plain_form.html"]) {
    await on(page(name), async () => {
      const out = JSON.stringify(await fillAndSubmit(USER, SECRET, EMPTY));
      assert.ok(!out.includes(USER) && !out.includes(SECRET), name);
      assert.match(out, /^\{"submitted":(true|false)(,"reason":"[a-z_]+")?\}$/);
    });
  }
});

// ---- parseCredentialsResponse ----

test("parseCredentialsResponse：完整响应与默认值", () => {
  const r = parseCredentialsResponse({
    username: USER,
    password: SECRET,
    selectors: { username: "#u", password: "#p", submit: ".go", submit_mode: "click", submit_texts: ["进入"], form_wait_ms: 3000, submit_settle_ms: 5000 },
    second_factor_markers: ["短信"],
    error_markers: ["错误"],
  });
  assert.ok(r);
  assert.deepEqual(r.secret, [USER, SECRET]);
  assert.deepEqual(r.cfg, { usernameSelector: "#u", passwordSelector: "#p", submitMode: "click", submitSelector: ".go", submitTexts: ["进入"] });
  assert.deepEqual(r.markers, { secondFactor: ["短信"], error: ["错误"] });
  assert.equal(r.formWaitMs, 3000);
  assert.equal(r.settleMs, 5000);

  const d = parseCredentialsResponse({ username: USER, password: SECRET, selectors: { username: "", password: "", submit: "" } });
  assert.ok(d);
  assert.equal(d.cfg.submitMode, "auto");
  assert.deepEqual(d.cfg.submitTexts, [...DEFAULT_SUBMIT_TEXTS]);
  assert.equal(d.formWaitMs, 10000);
  assert.equal(d.settleMs, 15000);
  assert.deepEqual(d.markers, { secondFactor: [], error: [] });
  assert.equal(parseCredentialsResponse({ username: USER, password: SECRET })?.cfg.usernameSelector, "");
});

test("parseCredentialsResponse：缺账号或密码、类型不对 → null；非法 submit_mode 退回 auto", () => {
  for (const v of [null, [], "x", {}, { username: USER }, { password: SECRET }, { username: "", password: SECRET }, { username: 1, password: SECRET }]) {
    assert.equal(parseCredentialsResponse(v), null);
  }
  assert.equal(parseCredentialsResponse({ username: USER, password: SECRET, selectors: { submit_mode: "weird" } })?.cfg.submitMode, "auto");
});

// ---- 单页应用：登录按钮填值前禁用、填值后异步解禁（10d ★ 验收复旦认证页实测） ----

const SPA_DISABLED =
  '<body><form><input type="text"><input type="password"></form>' +
  '<button type="button" class="el-button is-disabled" disabled>登录</button></body>';

test("fill auto：唯一的「登录」按钮在填值前禁用，填值后解禁 → 等到再点一次", async () => {
  await on(SPA_DISABLED, async (doc) => {
    const btn = /** @type {any} */ (document).querySelectorAll("button")[0];
    // 页面的双向绑定看到 input 事件后异步解禁
    setTimeout(() => delete btn.attrs.disabled, 150);
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, enableWaitMs: 2000 }), { submitted: true });
    assert.equal(clicks(doc).length, 1);
    assert.equal(clicks(doc)[0].el, btn);
  });
});

test("fill auto：按钮一直禁用 → no_submit，不点", async () => {
  await on(SPA_DISABLED, async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, { ...EMPTY, enableWaitMs: 250 }), { submitted: false, reason: "no_submit" });
    assert.equal(clicks(doc).length, 0);
    assert.equal(submits(doc).length, 0);
  });
});

test("fill click：选择器指向的按钮填值前禁用 → 等解禁后点", async () => {
  await on(SPA_DISABLED, async (doc) => {
    const btn = /** @type {any} */ (document).querySelectorAll("button")[0];
    setTimeout(() => delete btn.attrs.disabled, 150);
    const cfg = { ...EMPTY, submitMode: "click", submitSelector: "button.el-button", enableWaitMs: 2000 };
    assert.deepEqual(await fillAndSubmit(USER, SECRET, /** @type {any} */ (cfg)), { submitted: true });
    assert.equal(clicks(doc).length, 1);
  });
});

test("fill auto：两个禁用的「登录」按钮仍算歧义 → no_submit，什么都不填", async () => {
  const html =
    '<body><form><input type="text"><input type="password"></form>' +
    '<button type="button" disabled>登录</button><button type="button" disabled>登录</button></body>';
  await on(html, async (doc) => {
    assert.deepEqual(await fillAndSubmit(USER, SECRET, EMPTY), { submitted: false, reason: "no_submit" });
    assert.equal(doc.log.length, 0);
  });
});
