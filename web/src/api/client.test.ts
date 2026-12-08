import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { client, unwrap } from "./client";
import { ApiError } from "./errors";
import { getSessionStatus, isHalted } from "./sessionState";
import { FakeApi, errorResponse } from "../test/fakeApi";

const api = new FakeApi();
beforeEach(() => api.install());
afterEach(() => {
  api.restore();
  api.reset();
});

const listJobs = () => unwrap(client.GET("/api/v1/jobs", { params: { query: {} } }));

describe("client", () => {
  it("成功返回 data，带 Bearer 令牌，status 可重复", async () => {
    window.history.replaceState(null, "", "/#token=t1");
    api.on("GET", "/api/v1/jobs", { json: [] });
    const data = await unwrap(
      client.GET("/api/v1/jobs", { params: { query: { status: ["running", "queued"] } } }),
    );
    expect(data).toEqual([]);
    const call = api.calls("GET", "/api/v1/jobs")[0]!;
    expect(call.headers.authorization).toBe("Bearer t1");
    expect(call.query.status).toEqual(["running", "queued"]);
  });

  it("失败抛 ApiError", async () => {
    api.on("GET", "/api/v1/jobs", errorResponse(409, "locked", "库被占用"));
    const err = await listJobs().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("locked");
    expect((err as ApiError).message).toBe("库被占用");
  });

  it("401 置会话失效并不再发请求", async () => {
    api.on("GET", "/api/v1/jobs", errorResponse(401, "unauthorized", "令牌无效"));
    await expect(listJobs()).rejects.toMatchObject({ status: 401 });
    expect(getSessionStatus()).toBe("expired");
    expect(isHalted()).toBe(true);
    const n = api.log.length;
    await expect(listJobs()).rejects.toMatchObject({ status: 401 });
    expect(api.log.length).toBe(n);
  });

  it("421 置另一种状态", async () => {
    api.on("GET", "/api/v1/jobs", errorResponse(421, "bad_host", "Host 不对"));
    await expect(listJobs()).rejects.toMatchObject({ status: 421 });
    expect(getSessionStatus()).toBe("bad_host");
    await expect(listJobs()).rejects.toMatchObject({ status: 421 });
    expect(api.log.length).toBe(1);
  });

  it("网络错误置 offline，下一次成功后恢复", async () => {
    api.on("GET", "/api/v1/jobs", { json: [] });
    api.networkDown = true;
    await expect(listJobs()).rejects.toBeInstanceOf(TypeError);
    expect(getSessionStatus()).toBe("offline");
    api.networkDown = false;
    await listJobs();
    expect(getSessionStatus()).toBe("ok");
  });
});
