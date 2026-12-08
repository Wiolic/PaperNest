// 会话令牌：生产读 <meta name="papernest-token">，开发读地址栏 #token=…（存 sessionStorage 后清 hash）。
// 令牌只放 sessionStorage，不写 localStorage，不打印。
const STORAGE_KEY = "papernest.token";
const META_NAME = "papernest-token";

function readMeta(): string | null {
  const el = document.querySelector<HTMLMetaElement>(`meta[name="${META_NAME}"]`);
  const value = el?.content?.trim();
  return value ? value : null;
}

function takeFromHash(): string | null {
  const raw = window.location.hash.replace(/^#/, "");
  if (!raw) return null;
  const params = new URLSearchParams(raw);
  const token = params.get("token");
  if (token === null) return null;
  // 无论令牌是否为空，都把 hash 里的 token 清掉，免得留在地址栏与历史记录里
  params.delete("token");
  const rest = params.toString();
  const url = window.location.pathname + window.location.search + (rest ? `#${rest}` : "");
  window.history.replaceState(window.history.state, "", url);
  const trimmed = token.trim();
  if (trimmed) window.sessionStorage.setItem(STORAGE_KEY, trimmed);
  return trimmed || null;
}

/** 当前令牌；没有则返回 null（请求会得 401，由全局状态接住）。 */
export function getToken(): string | null {
  return readMeta() ?? takeFromHash() ?? window.sessionStorage.getItem(STORAGE_KEY);
}
