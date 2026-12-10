import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { snapshotShell } from "../lib/openWeb";
import { FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { paperDetail, paperRow } from "../test/paperFixtures";
import { entryTypeLabel, ENTRY_TYPE_LABELS } from "../text";
import { PaperCard } from "./PaperCard";
import { ReadingPane } from "./ReadingPane";

const URL = "https://docs.example.org/guide";

describe("条目类型显示名", () => {
  it("补齐非期刊类型的中文名，未知值原样显示", () => {
    expect(ENTRY_TYPE_LABELS.webpage).toBe("网页");
    expect(entryTypeLabel("conference")).toBe("会议论文");
    expect(entryTypeLabel("chapter")).toBe("书章");
    expect(entryTypeLabel("preprint")).toBe("预印本");
    expect(entryTypeLabel("book")).toBe("专著");
    expect(entryTypeLabel("thesis")).toBe("学位论文");
    expect(entryTypeLabel("zzz")).toBe("zzz");
  });
});

describe("快照外壳页", () => {
  it("用不给任何权限的沙箱 iframe 装快照，并转义引号", () => {
    const shell = snapshotShell('<p class="x">a & b</p><script>alert(1)</script>', "ck<1>");
    expect(shell).toContain('<iframe sandbox=""');
    expect(shell).not.toContain("allow-scripts");
    expect(shell).not.toContain("allow-same-origin");
    expect(shell).toContain("srcdoc=");
    expect(shell).toContain("&quot;x&quot;");
    expect(shell).toContain("a &amp; b");
    // 外壳自身没有脚本，快照里的 <script> 只出现在属性值里
    const outsideAttr = shell.replace(/srcdoc="[^"]*"/, "");
    expect(outsideAttr).not.toContain("<script");
    expect(shell).toContain("<title>ck&lt;1></title>");
  });
});

describe("网页条目的卡片与阅读窗格", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
    vi.restoreAllMocks();
  });

  it("卡片：网页条目用「原网页」「快照」换掉 PDF 按钮，并显示类型徽标", async () => {
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    const row = paperRow("web1", { entry_type: "webpage", url: URL, journal: "Example Docs" });
    renderWithProviders(<PaperCard paper={row} />, { route: "/library" });
    expect(screen.getByText("网页")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "PDF" })).toBeNull();
    expect(screen.getByRole("button", { name: "笔记" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "原网页" }));
    expect(open).toHaveBeenCalledWith(URL, "_blank", "noopener,noreferrer");
    expect((screen.getByRole("button", { name: "快照" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("卡片：期刊论文不加类型徽标，仍是 PDF 按钮；会议论文显示徽标", () => {
    const { unmount } = renderWithProviders(<PaperCard paper={paperRow("a1")} />, { route: "/library" });
    expect(screen.getByRole("button", { name: "PDF" })).toBeTruthy();
    expect(screen.queryByText("期刊论文")).toBeNull();
    expect(screen.queryByRole("button", { name: "原网页" })).toBeNull();
    unmount();
    renderWithProviders(<PaperCard paper={paperRow("c1", { entry_type: "conference" })} />, { route: "/library" });
    expect(screen.getByText("会议论文")).toBeTruthy();
    expect(screen.getByRole("button", { name: "PDF" })).toBeTruthy();
  });

  it("卡片：网址不是 http(s) 时「原网页」禁用", () => {
    const row = paperRow("web2", { entry_type: "webpage", url: "javascript:alert(1)" });
    renderWithProviders(<PaperCard paper={row} />, { route: "/library" });
    expect((screen.getByRole("button", { name: "原网页" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("阅读窗格：原网页走系统浏览器，快照带令牌取回后用新标签页打开", async () => {
    const open = vi.spyOn(window, "open").mockReturnValue(null);
    const create = vi.spyOn(URL_API, "createObjectURL").mockReturnValue("blob:fake");
    vi.spyOn(URL_API, "revokeObjectURL").mockImplementation(() => undefined);
    api.on("GET", "/api/v1/papers/{ck}", (c) => ({
      json: paperDetail(
        c.params.ck!,
        { entry_type: "webpage", url: URL, accessed: "2026-12-10", doi: null, journal: "Example Docs" },
        { main_file: `C:/lib/papers/${c.params.ck}.html` },
      ),
    }));
    // 快照路由返回 HTML 文本，FakeApi 只会发 JSON，这里单独替 fetch
    const realFetch = globalThis.fetch;
    const snapshotCalls: string[] = [];
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.includes("/snapshot")) {
        snapshotCalls.push(url);
        return new Response("<html><body>快照内容</body></html>", { status: 200, headers: { "Content-Type": "text/html" } });
      }
      return realFetch(input, init);
    }) as typeof globalThis.fetch;
    try {
      renderWithProviders(<ReadingPane />, { route: "/library?open=web1" });
      await screen.findByRole("heading", { name: "标题 web1" });
      expect(screen.queryByRole("button", { name: "打开 PDF" })).toBeNull();
      expect(screen.getByRole("link", { name: URL }).getAttribute("href")).toBe(URL);
      expect(screen.getByText("（访问于 2026-12-10）")).toBeTruthy();
      expect(screen.getByText("网页", { selector: ".status-tag" })).toBeTruthy();

      await userEvent.click(screen.getByRole("button", { name: "原网页" }));
      expect(open).toHaveBeenCalledWith(URL, "_blank", "noopener,noreferrer");

      await userEvent.click(screen.getByRole("button", { name: "快照" }));
      await waitFor(() => expect(create).toHaveBeenCalled());
      expect(snapshotCalls[0]).toContain("/api/v1/papers/web1/snapshot");
      expect(open).toHaveBeenLastCalledWith("blob:fake", "_blank", "noopener");
      const blob = create.mock.calls[0]![0] as Blob;
      expect(await blob.text()).toContain('<iframe sandbox=""');
    } finally {
      globalThis.fetch = realFetch;
    }
  });

  it("阅读窗格：没有 html 主文件时「快照」禁用", async () => {
    api.on("GET", "/api/v1/papers/{ck}", (c) => ({
      json: paperDetail(c.params.ck!, { entry_type: "webpage", url: URL, accessed: "2026-12-10" }, { main_file: null }),
    }));
    renderWithProviders(<ReadingPane />, { route: "/library?open=web2" });
    await screen.findByRole("heading", { name: "标题 web2" });
    expect((screen.getByRole("button", { name: "快照" }) as HTMLButtonElement).disabled).toBe(true);
  });
});

// 避开本文件里常量 URL 对全局 URL 的遮蔽
const URL_API = globalThis.URL;
