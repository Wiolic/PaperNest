import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import JobDetail from "./JobDetail";

const job = (status: string, extra: Record<string, unknown> = {}) => ({
  id: "j1",
  kind: "ingest",
  status,
  params: { files: ["a.pdf"] },
  progress_done: 1,
  progress_total: 2,
  message: "处理中",
  created_at: "2026-01-01T00:00:00",
  ...extra,
});

function Where() {
  return <div data-testid="where">{useLocation().pathname}</div>;
}
const ui = (
  <>
    <Routes>
      <Route path="/jobs/:id" element={<JobDetail />} />
    </Routes>
    <Where />
  </>
);
const route = "/jobs/j1";

describe("任务详情页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/jobs/{job_id}/logs", { json: [{ seq: 1, at: "t", text: "初始日志" }] });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("加载态", () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("running") });
    renderWithProviders(ui, { route });
    expect(screen.getByText("加载中…")).toBeTruthy();
  });

  it("SSE 推 log 追加（与初始日志去重），snapshot 显示，只开一条连接", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("running") });
    renderWithProviders(ui, { route });
    await screen.findByText("初始日志");
    await waitFor(() => expect(FakeEventSource.instances.length).toBe(1));
    const es = FakeEventSource.last();
    act(() => {
      es.emit("log", { seq: 1, at: "t", text: "初始日志" });
      es.emit("log", { seq: 2, at: "t", text: "新日志" });
      es.emit("snapshot", { phase: "下载中" });
    });
    await screen.findByText("新日志");
    expect(screen.getAllByText("初始日志")).toHaveLength(1);
    expect(screen.getByText(/"phase": "下载中"/)).toBeTruthy();
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(screen.getByText(/"files"/)).toBeTruthy(); // 参数折叠块
  });

  it("用户上滚后显示回到最新，点击后消失", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("running") });
    renderWithProviders(ui, { route });
    const box = await screen.findByTestId("job-log");
    Object.defineProperty(box, "scrollHeight", { value: 1000, configurable: true });
    Object.defineProperty(box, "clientHeight", { value: 100, configurable: true });
    box.scrollTop = 0;
    act(() => {
      box.dispatchEvent(new Event("scroll"));
    });
    const btn = await screen.findByRole("button", { name: "回到最新" });
    await userEvent.click(btn);
    expect(screen.queryByRole("button", { name: "回到最新" })).toBeNull();
    expect(box.scrollTop).toBe(1000);
  });

  it("interrupted：续跑调 resume 并跳到新任务", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("interrupted") });
    api.on("POST", "/api/v1/jobs/{job_id}/resume", { status: 202, json: { job_id: "j2" } });
    renderWithProviders(ui, { route });
    await userEvent.click(await screen.findByRole("button", { name: "续跑" }));
    await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/jobs/j2"));
    expect(api.calls("POST", "/api/v1/jobs/{job_id}/resume")[0]!.params.job_id).toBe("j1");
  });

  it("运行中没有续跑按钮", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("running") });
    renderWithProviders(ui, { route });
    await screen.findByText("初始日志");
    expect(screen.queryByRole("button", { name: "续跑" })).toBeNull();
  });

  it("失败任务显示错误 message 与折叠 details，结果折叠", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", {
      json: job("failed", { error: { message: "下载失败了", details: { url: "x" } }, result: { n: 1 } }),
    });
    renderWithProviders(ui, { route });
    expect((await screen.findByRole("alert")).textContent).toContain("下载失败了");
    expect(screen.getByText("详细信息")).toBeTruthy();
    expect(screen.getByText("结果")).toBeTruthy();
  });

  it("404 与网络断开的错误态", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", errorResponse(404, "not_found", "没有这个任务"));
    const first = renderWithProviders(ui, { route });
    expect((await screen.findByRole("alert")).textContent).toContain("找不到这个任务");
    first.unmount();
    api.networkDown = true;
    renderWithProviders(ui, { route });
    await waitFor(() => expect(screen.getAllByRole("alert").length).toBeGreaterThan(0));
  });
});
