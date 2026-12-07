// @ts-check
// service worker：只做装配。把 chrome.* 与 fetch 注入编排逻辑，注册事件监听。
// 没有 alarms 权限（规格 5.1 的白名单里没有），等待用 setTimeout；等待期间定期调一次
// storage API 让 service worker 不被回收。

import { snapshotPage } from "./lib/inject.js";
import { createOrchestrator } from "./lib/orchestrate.js";
import { DEFAULT_PORT } from "./lib/protocol.js";

/** @returns {Promise<import("./lib/orchestrate.js").Config | null>} */
async function getConfig() {
  const c = await chrome.storage.local.get(["token", "port", "fetchMode"]);
  if (!c.token) return null;
  return {
    port: Number(c.port) || DEFAULT_PORT,
    token: String(c.token),
    fetchMode: c.fetchMode === "download" ? "download" : "fetch",
  };
}

/** @type {Map<string, ReturnType<typeof setTimeout>>} */
const pending = new Map();
/** @type {ReturnType<typeof setInterval> | null} */
let keepAlive = null;

function syncKeepAlive() {
  if (pending.size > 0 && keepAlive === null) {
    keepAlive = setInterval(() => void chrome.storage.session.get("keepalive"), 20000);
  } else if (pending.size === 0 && keepAlive !== null) {
    clearInterval(keepAlive);
    keepAlive = null;
  }
}

const orchestrator = createOrchestrator({
  getConfig,
  fetch: (input, init) => fetch(input, init),
  storage: {
    get: async (key) => (await chrome.storage.session.get(key))[key],
    set: (key, value) => chrome.storage.session.set({ [key]: value }),
  },
  readPage: async (tabId) => {
    const [res] = await chrome.scripting.executeScript({ target: { tabId }, func: snapshotPage });
    return res.result;
  },
  hasHostAccess: async (url) => {
    try {
      return await chrome.permissions.contains({ origins: [new URL(url).origin + "/*"] });
    } catch {
      return false;
    }
  },
  download: (options) => chrome.downloads.download(/** @type {any} */ (options)),
  notify: async (id, message) => {
    await chrome.notifications.create(`papernest-${id}`, {
      type: "basic",
      iconUrl: "icons/icon128.png",
      title: "PaperNest",
      message,
    });
  },
  setBadge: async (text) => {
    await chrome.action.setBadgeText({ text });
  },
  timers: {
    set(name, delayMs) {
      clearTimeout(pending.get(name));
      pending.set(
        name,
        setTimeout(() => {
          pending.delete(name);
          syncKeepAlive();
          void orchestrator.onTimer(name);
        }, delayMs),
      );
      syncKeepAlive();
    },
    clear(name) {
      clearTimeout(pending.get(name));
      pending.delete(name);
      syncKeepAlive();
    },
  },
});

chrome.webNavigation.onBeforeNavigate.addListener(
  (d) => {
    if (d.frameId === 0) void orchestrator.onDoiNavigation(d.tabId, d.url);
  },
  { url: [{ hostEquals: "doi.org" }] },
);

chrome.webNavigation.onCompleted.addListener((d) => {
  if (d.frameId === 0) void orchestrator.onCompleted(d.tabId, d.url);
});

chrome.tabs.onRemoved.addListener((tabId) => void orchestrator.onTabRemoved(tabId));
