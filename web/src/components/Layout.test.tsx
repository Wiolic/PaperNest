import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { resetSession } from "../api/sessionState";
import { errorResponse, FakeApi, renderWithProviders } from "../test/fakeApi";
import { Layout } from "./Layout";

function Where() {
  const loc = useLocation();
  return <div data-testid="where">{loc.pathname + loc.search}</div>;
}

const overview = {
  library: { name: "测试库", root: "C:/lib", format_version: 1, papers: 3, vocab: {} },
  reviews_open: 4,
  papers_total: 3,
};

function renderLayout(route = "/") {
  return renderWithProviders(
    <Routes>
      <Route element={<Layout />}>
        <Route path="*" element={<Where />} />
      </Route>
    </Routes>,
    { route },
  );
}

describe("Layout", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    api.on("GET", "/api/v1/overview", { json: overview });
    api.on("GET", "/api/v1/jobs", { json: [] });
    api.on("GET", "/api/v1/health", { json: { status: "ok", version: "x" } });
  });
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("导航按规格顺序，入库与审核旁显示待审核数，底部显示库名", async () => {
    renderLayout();
    const nav = screen.getByRole("navigation", { name: "主导航" });
    const labels = Array.from(nav.querySelectorAll(".nav-label")).map((n) => n.textContent);
    expect(labels).toEqual(["总览", "文献库", "入库与审核", "引文献", "综述", "查新与下载", "Word", "任务", "设置"]);
    await screen.findByLabelText("4 项待审核");
    expect(await screen.findByText("测试库")).toBeTruthy();
  });

  it("搜索框回车跳到 /library?q=…", async () => {
    renderLayout();
    await userEvent.type(screen.getByRole("searchbox", { name: "全局搜索" }), "石墨 烯{Enter}");
    expect(screen.getByTestId("where").textContent).toBe(`/library?q=${encodeURIComponent("石墨 烯").replace(/%20/g, "+")}`);
  });

  it("页面标题随路由", () => {
    renderLayout("/jobs/abc");
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("任务");
  });

  it("401 → 全屏会话失效提示，不渲染页面", async () => {
    api.on("GET", "/api/v1/overview", errorResponse(401, "unauthorized", "x"));
    renderLayout();
    await screen.findByText("会话已失效");
    expect(screen.getByText(/papernest serve/)).toBeTruthy();
    expect(screen.queryByTestId("where")).toBeNull();
  });

  it("421 → 请改用 127.0.0.1", async () => {
    api.on("GET", "/api/v1/overview", errorResponse(421, "bad_host", "x"));
    renderLayout();
    await screen.findByText("访问地址不被接受");
    expect(screen.getByText(/127\.0\.0\.1/)).toBeTruthy();
  });

  it("断网出现 ErrorBanner，恢复后消失", async () => {
    const { queryClient } = renderLayout();
    await screen.findByText("测试库");
    api.networkDown = true;
    await queryClient.invalidateQueries({ queryKey: ["overview"] });
    await screen.findByText("连不上 PaperNest（服务已停止？）");
    api.networkDown = false;
    await queryClient.invalidateQueries({ queryKey: ["overview"] });
    await waitFor(() => expect(screen.queryByText("连不上 PaperNest（服务已停止？）")).toBeNull());
    act(() => resetSession());
  });
});
