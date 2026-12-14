// @ts-check
// 选项页：端口、令牌、取法、测试连接、清除配对。不导出、不同步、不上报。

import { authHeaders, DEFAULT_PORT, describeProbe, endpoint, normalizeAuthHost } from "./lib/protocol.js";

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
  $("mode").value = c.fetchMode === "fetch" ? "fetch" : "download";
  $("authhost").value = c.authHost || "";
  await showAuthStatus();
}

/** @param {string} text */
const sayAuth = (text) => {
  /** @type {HTMLElement} */ (document.getElementById("authstatus")).textContent = text;
};

async function showAuthStatus() {
  const host = normalizeAuthHost($("authhost").value);
  if (!host) return sayAuth($("authhost").value.trim() ? "主机名格式不对：只填主机名，不要协议、路径、端口、通配符" : "尚未填写认证主机");
  const granted = await chrome.permissions.contains({ origins: [`https://${host}/*`] });
  sayAuth(granted ? `已授权：${host}` : `未授权：${host}`);
}

// 申请权限必须在点击的同一次事件里调用，所以这里不先 await 别的
async function grantAuthHost() {
  const host = normalizeAuthHost($("authhost").value);
  if (!host) return sayAuth("主机名格式不对：只填主机名，不要协议、路径、端口、通配符");
  const ok = await chrome.permissions.request({ origins: [`https://${host}/*`] });
  if (ok) await chrome.storage.local.set({ authHost: host });
  sayAuth(ok ? `已授权：${host}` : `未授权：${host}`);
}

async function save() {
  const port = Number($("port").value) || DEFAULT_PORT;
  await chrome.storage.local.set({
    port,
    token: $("token").value.trim(),
    fetchMode: $("mode").value === "fetch" ? "fetch" : "download",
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
$("grant").addEventListener("click", () => void grantAuthHost());
void load();
