import { describe, expect, it, vi } from "vitest";
import { JOB_INVALIDATIONS, createQueryClient, invalidateForJob, pollEvery, qk } from "./queries";
import { JOB_KIND_LABELS } from "../text";
import { client } from "./client";
import { setSessionStatus } from "./sessionState";

const BACKEND_KINDS = [
  "ingest",
  "cite",
  "topic_draft",
  "performance",
  "regenerate",
  "discover",
  "acquire",
  "acquire_assist",
];

describe("queries", () => {
  it("默认参数", () => {
    const o = createQueryClient().getDefaultOptions().queries!;
    expect(o.staleTime).toBe(10_000);
    expect(o.refetchOnWindowFocus).toBe(true);
  });

  it("任何 202（任务已受理）响应都立即失效 jobsActive，GET 的 202 不算", async () => {
    const qc = createQueryClient();
    const spy = vi.spyOn(qc, "invalidateQueries");
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async () => new Response(JSON.stringify({ job_id: "j1" }), { status: 202, headers: { "Content-Type": "application/json" } }));
    await client.GET("/api/v1/jobs");
    expect(spy).not.toHaveBeenCalled();
    await client.POST("/api/v1/cite", { body: { text: "x" } as never });
    expect(spy).toHaveBeenCalledWith({ queryKey: [...qk.jobsActive] });
    fetchSpy.mockRestore();
  });

  it("每个后端任务种类都有失效映射与中文名", () => {
    for (const k of BACKEND_KINDS) {
      expect(JOB_INVALIDATIONS).toHaveProperty(k);
      expect(JOB_KIND_LABELS).toHaveProperty(k);
    }
  });

  it("入库失效 papers、overview、inbox、reviews，另加 jobs", async () => {
    const qc = createQueryClient();
    const spy = vi.spyOn(qc, "invalidateQueries");
    await invalidateForJob(qc, "ingest");
    const keys = spy.mock.calls.map((c) => c[0]!.queryKey);
    for (const k of [qk.papers, qk.overview, qk.inbox, qk.reviews, qk.jobs]) {
      expect(keys).toContainEqual([...k]);
    }
    expect(keys).not.toContainEqual([...qk.discovery]);
  });

  it("查新失效 discovery；下载失效 wanted、papers、overview", async () => {
    const qc = createQueryClient();
    const spy = vi.spyOn(qc, "invalidateQueries");
    await invalidateForJob(qc, "discover");
    expect(spy.mock.calls.map((c) => c[0]!.queryKey)).toContainEqual([...qk.discovery]);
    spy.mockClear();
    await invalidateForJob(qc, "acquire_assist");
    const keys = spy.mock.calls.map((c) => c[0]!.queryKey);
    for (const k of [qk.wanted, qk.papers, qk.overview]) expect(keys).toContainEqual([...k]);
  });

  it("按前缀真的使缓存过期", async () => {
    const qc = createQueryClient();
    qc.setQueryData([...qk.paper("a")], 1);
    await invalidateForJob(qc, "ingest");
    expect(qc.getQueryState([...qk.paper("a")])?.isInvalidated).toBe(true);
  });

  it("未知种类保守刷新", async () => {
    const qc = createQueryClient();
    const spy = vi.spyOn(qc, "invalidateQueries");
    await invalidateForJob(qc, "future_kind");
    expect(spy.mock.calls.map((c) => c[0]!.queryKey)).toContainEqual([...qk.overview]);
  });

  it("pollEvery 在会话失效后返回 false", () => {
    const f = pollEvery(3000);
    expect(f()).toBe(3000);
    setSessionStatus("expired");
    expect(f()).toBe(false);
  });
});
