import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { JobProgress } from "./JobProgress";

const record = (status: string) => ({
  id: "j1",
  kind: "ingest",
  status,
  params: {},
  progress_done: 0,
  progress_total: 0,
  message: "",
  created_at: "2026-01-01T00:00:00",
});

describe("JobProgress", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/jobs/{job_id}", { json: record("running") });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("SSE 推 progress 更新进度条与消息，终态后失效相关查询并回调", async () => {
    const onFinished = vi.fn();
    const { queryClient } = renderWithProviders(<JobProgress jobId="j1" onFinished={onFinished} />);
    const spy = vi.spyOn(queryClient, "invalidateQueries");
    await waitFor(() => expect(api.calls("GET", "/api/v1/jobs/{job_id}")).toHaveLength(1));
    const es = FakeEventSource.last();
    expect(es.url).toContain("/api/v1/jobs/j1/events");
    act(() => es.emit("progress", { done: 2, total: 4, message: "处理 b.pdf" }));
    await screen.findByText("处理 b.pdf");
    expect(screen.getByText("2/4")).toBeTruthy();
    expect(screen.getByRole("progressbar").getAttribute("aria-valuenow")).toBe("2");

    act(() => es.emit("status", { status: "succeeded", result: {}, error: null }));
    await waitFor(() => expect(onFinished).toHaveBeenCalledOnce());
    expect(es.closed).toBe(true);
    const keys = spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    expect(keys).toContain(JSON.stringify(["papers"]));
    expect(keys).toContain(JSON.stringify(["jobs"]));
    expect(screen.queryByRole("button", { name: "取消" })).toBeNull();
  });

  it("初始 queued，SSE progress 带 status=running 后状态标签随之变化", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: record("queued") });
    renderWithProviders(<JobProgress jobId="j1" />);
    await screen.findByText("排队中");
    act(() => FakeEventSource.last().emit("progress", { done: 0, total: 0, message: "", status: "running" }));
    await waitFor(() => expect(screen.queryByText("排队中")).toBeNull());
    expect(screen.getByText("运行中")).toBeTruthy();
  });

  it("点取消调用 cancel，按钮变正在取消…直到终态", async () => {
    api.on("POST", "/api/v1/jobs/{job_id}/cancel", {
      status: 202,
      json: { job: record("running"), message: "已请求取消", requested: true },
    });
    renderWithProviders(<JobProgress jobId="j1" />);
    await userEvent.click(await screen.findByRole("button", { name: "取消" }));
    await screen.findByRole("button", { name: "正在取消…" });
    expect(api.calls("POST", "/api/v1/jobs/{job_id}/cancel")).toHaveLength(1);
    expect(api.calls("POST", "/api/v1/jobs/{job_id}/cancel")[0]!.params.job_id).toBe("j1");
    act(() => FakeEventSource.last().emit("status", { status: "cancelled", result: null, error: null }));
    await screen.findByText(/已取消/);
  });

  it("透传 onSnapshot 与 onLog", async () => {
    const onSnapshot = vi.fn();
    const onLog = vi.fn();
    renderWithProviders(<JobProgress jobId="j1" onSnapshot={onSnapshot} onLog={onLog} />);
    await waitFor(() => expect(FakeEventSource.instances.length).toBeGreaterThan(0));
    const es = FakeEventSource.last();
    act(() => {
      es.emit("snapshot", { kind: "acquire_assist" });
      es.emit("log", { seq: 1, at: "t", text: "hi" });
    });
    expect(onSnapshot).toHaveBeenCalledWith({ kind: "acquire_assist" });
    expect(onLog).toHaveBeenCalledWith({ seq: 1, at: "t", text: "hi" });
  });
});
