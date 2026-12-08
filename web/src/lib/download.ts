import { ApiError } from "../api/errors";
import { getToken } from "../api/token";

/**
 * 下载服务端给出的 `download_url`（如 `/api/v1/exports/...`）。
 * 接口需要 Authorization 头，普通 `<a href>` 带不上，所以先取成 Blob 再触发浏览器下载。
 * 失败抛 ApiError（页面显示其 message）。
 */
export async function downloadFromUrl(url: string, filename: string): Promise<void> {
  const token = getToken();
  const response = await globalThis.fetch(new URL(url, window.location.origin).toString(), {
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
  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    a.rel = "noopener";
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    // 稍后再释放，给浏览器读取的时间
    setTimeout(() => URL.revokeObjectURL(objectUrl), 10_000);
  }
}

/** 把内存里的 Blob 存成用户下载的文件；单独成模块，测试里可替换。 */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
