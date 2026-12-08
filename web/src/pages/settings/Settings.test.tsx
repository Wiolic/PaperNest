import { screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { FakeApi } from "../../test/fakeApi";
import { renderSection } from "./testUtil";

describe("设置页框架", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("左侧目录列出八节并高亮当前节", async () => {
    api.on("GET", "/api/v1/usage", { json: [] });
    renderSection("usage");
    const toc = screen.getByRole("navigation", { name: "设置" });
    const links = Array.from(toc.querySelectorAll("a")).map((a) => a.getAttribute("href"));
    expect(links).toEqual([
      "/settings/library",
      "/settings/key",
      "/settings/profile",
      "/settings/vocab",
      "/settings/config",
      "/settings/extension",
      "/settings/maintenance",
      "/settings/usage",
    ]);
    expect(toc.querySelector("a.active")!.textContent).toBe("用量");
  });

  it("浏览器扩展一节渲染 ExtensionCard", async () => {
    api.on("GET", "/api/v1/acquire/status", { json: { extension_paired: true } });
    renderSection("extension");
    await screen.findByText("已配对");
    expect(document.querySelector('[data-variant="full"]')).toBeTruthy();
  });
});
