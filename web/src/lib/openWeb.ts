import { useCallback } from "react";
import { ApiError } from "../api/errors";
import { getToken } from "../api/token";
import { useToast } from "../components/Toasts";
import { ERROR_TEXT, WEB_TEXT } from "../text";

/** 只放行 http(s)：条目的 url 来自笔记文件，不当成任意协议去打开。 */
export function isWebUrl(url: string | null | undefined): url is string {
  return !!url && /^https?:\/\/\S+$/i.test(url);
}

/** 在系统默认浏览器（新标签页）打开原网页。 */
export function openOriginal(url: string): void {
  window.open(url, "_blank", "noopener,noreferrer");
}

const escapeAttr = (s: string): string => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;");

/**
 * 外壳页：一个不带脚本的页面，里面是完全沙箱化的 iframe（不给 allow-scripts、allow-same-origin）。
 * 为什么不直接把快照做成 blob 页面：blob 页面与本软件同源，快照里的脚本能读到会话令牌；
 * 套一层沙箱 iframe 后快照是不透明来源，脚本不执行、也碰不到本软件的 API。
 */
export function snapshotShell(html: string, title: string): string {
  return (
    `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>${escapeAttr(title).replace(/</g, "&lt;")}</title>` +
    `<style>html,body{margin:0;height:100%}iframe{border:0;width:100%;height:100%}</style></head>` +
    `<body><iframe sandbox="" referrerpolicy="no-referrer" srcdoc="${escapeAttr(html)}"></iframe></body></html>`
  );
}

/**
 * 快照在新标签页打开。接口要 Authorization 头而新标签页带不上，
 * 所以先带令牌取回 HTML，再用沙箱外壳的 blob 页面打开（见 snapshotShell）。
 */
export async function openSnapshot(citekey: string): Promise<void> {
  const token = getToken();
  const url = new URL(`/api/v1/papers/${encodeURIComponent(citekey)}/snapshot`, window.location.origin);
  const response = await globalThis.fetch(url.toString(), {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!response.ok) {
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      // 非 JSON 错误体：只按状态码给通用文案
    }
    throw ApiError.fromBody(response.status, body);
  }
  const html = await response.text();
  const blob = new Blob([snapshotShell(html, citekey)], { type: "text/html" });
  const objectUrl = URL.createObjectURL(blob);
  window.open(objectUrl, "_blank", "noopener");
  // 稍后再释放，给新标签页读取的时间
  setTimeout(() => URL.revokeObjectURL(objectUrl), 60_000);
}

/** 返回"打开快照"的函数；失败只弹 toast。 */
export function useOpenSnapshot(): (citekey: string) => Promise<void> {
  const toast = useToast();
  return useCallback(
    async (citekey: string) => {
      try {
        await openSnapshot(citekey);
      } catch (e) {
        toast({
          text: e instanceof ApiError ? e.message : `${WEB_TEXT.snapshotFailed}：${ERROR_TEXT.unknown}`,
          kind: "error",
        });
      }
    },
    [toast],
  );
}
