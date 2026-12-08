import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi, renderWithProviders } from "../test/fakeApi";
import Jobs from "./Jobs";

const job = (id: string, status: string, created: string, extra: Record<string, unknown> = {}) => ({
  id,
  kind: "ingest",
  status,
  params: {},
  progress_done: 1,
  progress_total: 4,
  message: "",
  created_at: created,
  started_at: "2026-01-01T10:00:00",
  finished_at: "2026-01-01T10:03:05",
  ...extra,
});

describe("任务列表页", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("运行中置顶，显示种类、状态标签、进度、耗时与详情链接", async () => {
    api.on("GET", "/api/v1/jobs", {
      json: [
        job("old", "succeeded", "2026-01-03T00:00:00"),
        job("run", "running", "2026-01-01T00:00:00", { finished_at: null }),
        job("new", "failed", "2026-01-04T00:00:00"),
      ],
    });
    renderWithProviders(<Jobs />);
    await screen.findByText("运行中", { selector: ".status-tag" });
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(within(rows[0]!).getByRole("link").getAttribute("href")).toBe("/jobs/run");
    expect(within(rows[1]!).getByRole("link").getAttribute("href")).toBe("/jobs/new");
    expect(within(rows[2]!).getByRole("link").getAttribute("href")).toBe("/jobs/old");
    expect(within(rows[1]!).getByText("3分05秒")).toBeTruthy();
    expect(within(rows[1]!).getByText("1/4")).toBeTruthy();
    expect(within(rows[1]!).getByText("2026-01-04 00:00")).toBeTruthy();
  });

  it("按状态筛选发重复的 status 参数", async () => {
    api.on("GET", "/api/v1/jobs", { json: [job("a", "failed", "2026-01-01T00:00:00")] });
    renderWithProviders(<Jobs />);
    await screen.findByRole("table");
    await userEvent.click(screen.getByRole("button", { name: "失败" }));
    await userEvent.click(screen.getByRole("button", { name: "已中断" }));
    await waitFor(() => {
      const last = api.calls("GET", "/api/v1/jobs").at(-1)!;
      expect(last.query.status).toEqual(["failed", "interrupted"]);
    });
    expect(api.calls("GET", "/api/v1/jobs")[0]!.query.status).toBeUndefined();
  });

  it("加载态与空态", async () => {
    api.on("GET", "/api/v1/jobs", { json: [] });
    renderWithProviders(<Jobs />);
    expect(screen.getByText("加载中…")).toBeTruthy();
    await screen.findByText("还没有任务");
    await userEvent.click(screen.getByRole("button", { name: "失败" }));
    await screen.findByText("没有符合条件的任务");
  });

  it("错误态", async () => {
    api.on("GET", "/api/v1/jobs", errorResponse(422, "validation_error", "状态不合法"));
    renderWithProviders(<Jobs />);
    expect((await screen.findByRole("alert")).textContent).toContain("状态不合法");
  });
});
