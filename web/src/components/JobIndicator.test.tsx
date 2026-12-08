import { screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { qk } from "../api/queries";
import { FakeApi, renderWithProviders } from "../test/fakeApi";
import { JobIndicator } from "./JobIndicator";

const job = (id: string, status: string) => ({
  id,
  kind: "ingest",
  status,
  params: {},
  progress_done: 1,
  progress_total: 4,
  message: "",
  created_at: "2026-01-01T00:00:00",
});

describe("JobIndicator", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("显示数量，请求带 running 与 queued 两个 status", async () => {
    api.on("GET", "/api/v1/jobs", { json: [job("a", "running"), job("b", "queued")] });
    renderWithProviders(<JobIndicator />);
    await screen.findByText("任务 2");
    expect(api.calls("GET", "/api/v1/jobs")[0]!.query.status).toEqual(["running", "queued"]);
  });

  it("任务从活动集合消失 → 查终态并弹 toast", async () => {
    let active = [job("a", "running")];
    api.on("GET", "/api/v1/jobs", () => ({ json: active }));
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("a", "succeeded") });
    const { queryClient } = renderWithProviders(<JobIndicator />);
    await screen.findByText("任务 1");
    active = [];
    await queryClient.invalidateQueries({ queryKey: [...qk.jobs] });
    await screen.findByText("入库已完成");
    expect(screen.getByRole("link", { name: "查看" }).getAttribute("href")).toBe("/jobs/a");
    expect(screen.getByText("任务 0")).toBeTruthy();
  });

  it("首次加载已有任务不弹 toast", async () => {
    api.on("GET", "/api/v1/jobs", { json: [job("a", "running")] });
    renderWithProviders(<JobIndicator />);
    await screen.findByText("任务 1");
    await waitFor(() => expect(api.calls("GET", "/api/v1/jobs/{job_id}")).toHaveLength(0));
  });
});
