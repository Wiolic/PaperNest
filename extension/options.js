// @ts-check
// 选项页：端口、令牌、取法、测试连接、清除配对。不导出、不同步、不上报。

import { authHeaders, DEFAULT_PORT, describeProbe, endpoint } from "./lib/protocol.js";

/** @param {string} id */
const $ = (id) => /** @type {HTMLInputElement} */ (document.getElementById(id));
/** @param {string} text */
const say = (text) => {
  /** @type {HTMLElement} */ (document.getElementById("status")).textContent = text;
};

async function load() {
  const c = await chrome.storage.local.get(["token", "port", "fetchMode"]);
  $("port").value = String(c.port || DEFAULT_PORT);
  $("token").value = c.token || "";
  $("mode").value = c.fetchMode === "download" ? "download" : "fetch";
}

async function save() {
  const port = Number($("port").value) || DEFAULT_PORT;
  await chrome.storage.local.set({
    port,
    token: $("token").value.trim(),
    fetchMode: $("mode").value === "download" ? "download" : "fetch",
  });
  say("已保存");
}

async function test() {
  await save();
  const token = $("token").value.trim();
  const port = Number($("port").value) || DEFAULT_PORT;
  if (!token) return say(describeProbe({ hasToken: false }));
  try {
    const resp = await fetch(endpoint(port, "/v1/session"), { headers: authHeaders(token) });
    /** @type {unknown} */
    let body = null;
    try {
      body = await resp.json();
    } catch {
      body = null;
    }
    say(describeProbe({ hasToken: true, status: resp.status, body }));
  } catch {
    say(describeProbe({ hasToken: true, networkError: true }));
  }
}

async function clearPairing() {
  await chrome.storage.local.remove("token");
  $("token").value = "";
  say("已清除配对");
}

async function more() {
  const ok = await chrome.permissions.request({ origins: ["https://*/*"] });
  say(ok ? "已授权在其他出版商网站工作" : "未授权");
}

$("save").addEventListener("click", () => void save());
$("test").addEventListener("click", () => void test());
$("clear").addEventListener("click", () => void clearPairing());
$("more").addEventListener("click", () => void more());
void load();
