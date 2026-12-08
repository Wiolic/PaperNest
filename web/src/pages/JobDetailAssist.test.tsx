import { act, screen, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import JobDetail from "./JobDetail";

const live = (state: string) => ({
  kind: "acquire_assist",
  items: [{ wanted_id: "w1", doi: "10.1/a", title: "某一篇", state, via: "extension", outcome: null, citekey: null }],
  extension: { status: "listening", port: 47615, last_seen_at: new Date().toISOString(), next_claim_at: null },
  paused: null,
  watch_dir: "d",
  deadline_at: new Date(Date.now() + 600_000).toISOString(),
  today_used: 0,
  batch_limit: 10,
  daily_limit: 30,
  min_interval_seconds: 60,
});

const job = (kind: string, liveValue: unknown) => ({
  id: "j1",
  kind,
  status: "running",
  params: {},
  progress_done: 0,
  progress_total: 0,
  message: "",
  created_at: "2026-01-01T00:00:00",
  live: liveValue,
});

const ui = (
  <Routes>
    <Route path="/jobs/:id" element={<JobDetail />} />
  </Routes>
);

describe("任务详情页的 live 渲染器分派", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/jobs/{job_id}/logs", { json: [] });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("acquire_assist 的 live 用 AssistPanel 渲染，且 SSE 快照会更新它；任务页不重复放「结束本次」", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("acquire_assist", live("opened")) });
    renderWithProviders(ui, { route: "/jobs/j1" });
    const panel = await screen.findByLabelText("协助下载", { selector: "section" });
    expect(within(panel).getByText("已打开")).toBeTruthy();
    expect(within(panel).queryByRole("button", { name: "结束本次" })).toBeNull();

    act(() => FakeEventSource.last().emit("snapshot", live("caught")));
    await within(panel).findByText("已接住");
  });

  it("其他种类或不像协助下载的 live 仍用折叠 JSON", async () => {
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("ingest", { foo: "bar" }) });
    renderWithProviders(ui, { route: "/jobs/j1" });
    await screen.findByText("实时状态");
    expect(screen.queryByLabelText("协助下载", { selector: "section" })).toBeNull();
  });
});
