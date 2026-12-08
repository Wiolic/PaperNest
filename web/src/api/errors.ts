export interface ErrorBody {
  error?: { code?: unknown; message?: unknown; details?: unknown };
}

/** 服务端错误（`{"error": {code, message, details}}`）。页面显示 message，code 只用于分支。 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }

  static fromBody(status: number, body: unknown): ApiError {
    const inner = (body as ErrorBody | null | undefined)?.error;
    if (inner && typeof inner === "object") {
      const code = typeof inner.code === "string" ? inner.code : "unknown";
      const message =
        typeof inner.message === "string" && inner.message ? inner.message : fallbackMessage(status);
      const details =
        inner.details && typeof inner.details === "object" && !Array.isArray(inner.details)
          ? (inner.details as Record<string, unknown>)
          : {};
      return new ApiError(status, code, message, details);
    }
    return new ApiError(status, "unknown", fallbackMessage(status));
  }
}

export function fallbackMessage(status: number): string {
  if (status === 401) return "会话已失效";
  if (status === 421) return "访问地址不被接受";
  if (status === 404) return "找不到所请求的内容";
  if (status === 422) return "提交的内容不合法";
  if (status >= 500) return "服务出错了，请查看运行 papernest serve 的窗口";
  return `请求失败（HTTP ${status}）`;
}

function hasCode(e: unknown, code: string): e is ApiError {
  return e instanceof ApiError && e.code === code;
}

export const isConfirmationRequired = (e: unknown): e is ApiError =>
  hasCode(e, "confirmation_required");
export const isLocked = (e: unknown): e is ApiError => hasCode(e, "locked");
export const isCredentialsMissing = (e: unknown): e is ApiError =>
  hasCode(e, "credentials_missing");
export const isRateLimited = (e: unknown): e is ApiError => hasCode(e, "rate_limited");
