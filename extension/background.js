// @ts-check
// service worker：只做装配。把 chrome.* 与 fetch 注入编排逻辑，注册事件监听。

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
    // 默认 download：★ 验收实测后台 fetch 带不上出版商会话（Wiley、ACS 均 403），规格 5.4
    fetchMode: c.fetchMode === "fetch" ? "fetch" : "download",
  };
}

const orchestrator = createOrchestrator({
  getConfig,
  log: (msg) => console.info(msg),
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
  // 自动登录（规格 08c）：只给编排需要的两个接口
  chrome: { tabs: chrome.tabs, scripting: chrome.scripting },
  download: (options) => chrome.downloads.download(/** @type {any} */ (options)),
  searchDownload: async (id) => (await chrome.downloads.search({ id }))[0],
  notify: async (id, message) => {
    await chrome.notifications.create(`papernest-${id}`, {
      type: "basic",
      iconUrl: "icons/icon128.png",
      title: "PaperNest",
      message,
    });
  },
  setBadge: async (text) => {
    // 角标只是提示，失败不能打断编排（8b ★ 验收：缺 action 键时这里抛错，ACS 那篇卡在人机验证判定后）
    try {
      await chrome.action.setBadgeText({ text });
    } catch {
      /* 忽略 */
    }
  },
  // 定时用 chrome.alarms：service worker 被回收后闹钟仍在，到点唤醒，状态由 storage.session 恢复
  timers: {
    set(name, delayMs) {
      void chrome.alarms.create(name, { when: Date.now() + delayMs });
    },
    clear(name) {
      void chrome.alarms.clear(name);
    },
  },
});

// 只关心 state 变化；是否本扩展发起的 downloadId 由编排逻辑按 storage.session 里的登记判断
chrome.downloads.onChanged.addListener((delta) => void orchestrator.onDownloadChanged(delta.id, delta.state?.current));

chrome.alarms.onAlarm.addListener((alarm) => void orchestrator.onTimer(alarm.name));

chrome.webNavigation.onBeforeNavigate.addListener(
  (d) => {
    if (d.frameId === 0) void orchestrator.onDoiNavigation(d.tabId, d.url);
  },
  { url: [{ hostEquals: "doi.org" }] },
);

chrome.webNavigation.onCompleted.addListener((d) => {
  if (d.frameId === 0) void orchestrator.onCompleted(d.tabId, d.url, /** @type {any} */ (d).documentId);
});

chrome.tabs.onRemoved.addListener((tabId) => void orchestrator.onTabRemoved(tabId));
