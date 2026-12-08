import createClient from "openapi-fetch";
import type { paths } from "./schema";
import { ApiError } from "./errors";
import { getSessionStatus, isHalted, setSessionStatus } from "./sessionState";
import { getToken } from "./token";

function haltedResponse(): Response {
  const bad = getSessionStatus() === "bad_host";
  const body = {
    error: bad
      ? { code: "bad_host", message: "访问地址不被接受", details: {} }
      : { code: "unauthorized", message: "会话已失效", details: {} },
  };
  return new Response(JSON.stringify(body), {
    status: bad ? 421 : 401,
    headers: { "Content-Type": "application/json" },
  });
}

/**
 * 所有 REST 请求的出口：加令牌；401/421 后不再发请求；网络错误置 offline，成功后恢复。
 * 每次调用才取 globalThis.fetch，测试里替换 fetch 即可生效。
 */
async function apiFetch(request: Request): Promise<Response> {
  if (isHalted()) return haltedResponse();
  const token = getToken();
  if (token) request.headers.set("Authorization", `Bearer ${token}`);
  let response: Response;
  try {
    response = await globalThis.fetch(request);
  } catch (e) {
    if (e instanceof TypeError) setSessionStatus("offline");
    throw e;
  }
  if (response.status === 401) setSessionStatus("expired");
  else if (response.status === 421) setSessionStatus("bad_host");
  else setSessionStatus("ok");
  return response;
}

// 路径本身已含 /api/v1 前缀（见 openapi.json），baseUrl 只需要当前来源（开发时由 Vite 代理）
export const client = createClient<paths>({
  baseUrl: window.location.origin,
  fetch: apiFetch,
});

interface FetchResult<D> {
  data?: D;
  error?: unknown;
  response: Response;
}

/** 成功返回 data，失败抛 ApiError。用法：`await unwrap(client.GET("/api/v1/jobs", {params:{query:{}}}))`。 */
export async function unwrap<D>(call: Promise<FetchResult<D>>): Promise<D> {
  const { data, error, response } = await call;
  if (!response.ok) throw ApiError.fromBody(response.status, error);
  return data as D;
}
