import { describe, expect, it } from "vitest";
import {
  ApiError,
  isConfirmationRequired,
  isCredentialsMissing,
  isLocked,
  isRateLimited,
} from "./errors";

describe("ApiError", () => {
  it("解析标准错误体", () => {
    const e = ApiError.fromBody(409, {
      error: { code: "locked", message: "库被占用", details: { job: "j1" } },
    });
    expect(e.status).toBe(409);
    expect(e.code).toBe("locked");
    expect(e.message).toBe("库被占用");
    expect(e.details).toEqual({ job: "j1" });
    expect(isLocked(e)).toBe(true);
    expect(isRateLimited(e)).toBe(false);
  });

  it("无法解析时用中文兜底", () => {
    for (const body of [undefined, null, "oops", {}, { error: "x" }]) {
      const e = ApiError.fromBody(500, body);
      expect(e.code).toBe("unknown");
      expect(e.message).toMatch(/服务出错/);
    }
    expect(ApiError.fromBody(404, "x").message).toBe("找不到所请求的内容");
    expect(ApiError.fromBody(418, null).message).toBe("请求失败（HTTP 418）");
  });

  it("缺 message 用兜底，details 非对象时为空对象", () => {
    const e = ApiError.fromBody(422, { error: { code: "invalid_argument", details: [1] } });
    expect(e.message).toBe("提交的内容不合法");
    expect(e.details).toEqual({});
  });

  it("辨别助手", () => {
    const mk = (code: string) => ApiError.fromBody(400, { error: { code, message: "m" } });
    expect(isConfirmationRequired(mk("confirmation_required"))).toBe(true);
    expect(isCredentialsMissing(mk("credentials_missing"))).toBe(true);
    expect(isRateLimited(mk("rate_limited"))).toBe(true);
    expect(isLocked(new Error("x"))).toBe(false);
  });
});
