import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, Route, Routes, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/queries";
import { ToastProvider } from "../components/Toasts";
import { errorResponse, FakeApi, renderWithProviders } from "../test/fakeApi";
import TopicEdit from "./TopicEdit";

const page = (
  <Routes>
    <Route path="/topics/:name" element={<TopicEdit />} />
  </Routes>
);
const route = "/topics/oer";

const content = (markdown: string) => ({ name: "oer", slug: "oer", markdown });

/** 按正文里的 [[x]] 计算校验结果；库里只有 smith2020 与 li2021。 */
function checkHandler(call: { body: unknown }) {
  const md = (call.body as { markdown: string }).markdown;
  const cks = [...md.matchAll(/\[\[([^\]]+)\]\]/g)].map((m) => m[1]!.trim());
  const uniq = [...new Set(cks)];
  const missing = uniq.filter((c) => !["smith2020", "li2021"].includes(c));
  return { json: { citekeys: uniq, missing, ok: missing.length === 0 } };
}

describe("综述编辑页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    api.on("POST", "/api/v1/topics/check", checkHandler);
  });
  afterEach(() => {
    api.restore();
    api.reset();
    vi.restoreAllMocks();
  });

  it("加载正文，预览把 [[citekey]] 渲染成可点链接，停顿后校验并显示全部在库", async () => {
    api.on("GET", "/api/v1/topics/{name}", { json: content("# 综述\n\n见 [[smith2020]] 与 [[li2021]]。") });
    renderWithProviders(page, { route });
    const area = (await screen.findByLabelText("综述正文（Markdown）")) as HTMLTextAreaElement;
    expect(area.value).toContain("[[smith2020]]");
    expect(area.className).toContain("mono-area");
    const preview = screen.getByLabelText("预览");
    expect(within(preview).getByRole("button", { name: "smith2020" })).toBeTruthy();
    expect(await screen.findByText("引用 2 篇，全部在库里 ✓", {}, { timeout: 3000 })).toBeTruthy();
    expect(api.calls("POST", "/api/v1/topics/check")).toHaveLength(1);
  });

  it("连续输入只在停顿 500ms 后校验一次，缺失项列出并可点击定位到首次出现处", async () => {
    api.on("GET", "/api/v1/topics/{name}", { json: content("开头\n[[smith2020]]\n") });
    const user = userEvent.setup();
    renderWithProviders(page, { route });
    await screen.findByText("引用 1 篇，全部在库里 ✓", {}, { timeout: 3000 });
    const before = api.calls("POST", "/api/v1/topics/check").length;

    const area = screen.getByLabelText("综述正文（Markdown）") as HTMLTextAreaElement;
    await user.click(area);
    await user.keyboard("{Control>}{End}{/Control}");
    await user.paste("[[nope2099]]");
    // 刚输完不会立刻校验
    expect(api.calls("POST", "/api/v1/topics/check").length).toBe(before);

    const bar = await screen.findByText("有 1 个找不到：", {}, { timeout: 3000 });
    expect(api.calls("POST", "/api/v1/topics/check").length).toBe(before + 1);
    const missing = within(bar.closest(".check-bar") as HTMLElement).getByRole("button", { name: "nope2099" });

    await user.click(missing);
    const idx = area.value.indexOf("[[nope2099]]");
    expect(area.selectionStart).toBe(idx);
    expect(area.selectionEnd).toBe(idx + "[[nope2099]]".length);
    expect(document.activeElement).toBe(area);
  });

  it("保存：先显示 diff 预览，确认后 apply=true，未保存标记消失", async () => {
    api.on("GET", "/api/v1/topics/{name}", { json: content("旧内容\n") });
    api.on("PUT", "/api/v1/topics/{name}", (call) => {
      const body = call.body as { markdown: string; apply: boolean };
      return {
        json: {
          applied: body.apply,
          path: body.apply ? "topics/oer.md" : null,
          plan: {
            name: "oer",
            slug: "oer",
            path: "topics/oer.md",
            exists: true,
            markdown: body.markdown,
            new_sha256: "x",
            old_sha256: "y",
            added_lines: 1,
            removed_lines: 1,
            diff: ["--- a\n", "+++ b\n", "@@ -1 +1 @@\n", "-旧内容\n", "+新内容\n"],
            check: { citekeys: [], missing: [], ok: true },
            warnings: [],
          },
        },
      };
    });
    const user = userEvent.setup();
    renderWithProviders(page, { route });
    const area = (await screen.findByLabelText("综述正文（Markdown）")) as HTMLTextAreaElement;
    expect((screen.getByRole("button", { name: "保存" }) as HTMLButtonElement).disabled).toBe(true);

    await user.clear(area);
    await user.type(area, "新内容");
    expect(screen.getByText("有未保存的修改")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "保存" }));

    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("+新内容");
    expect(within(dialog).getByText("-旧内容")).toBeTruthy();
    expect(within(dialog).getByText("新增 1 行，删除 1 行")).toBeTruthy();
    expect(api.calls("PUT", "/api/v1/topics/{name}")).toHaveLength(1);
    expect((api.calls("PUT", "/api/v1/topics/{name}")[0]!.body as { apply: boolean }).apply).toBe(false);

    await user.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("PUT", "/api/v1/topics/{name}")).toHaveLength(2));
    const second = api.calls("PUT", "/api/v1/topics/{name}")[1]!.body as { apply: boolean; markdown: string };
    expect(second).toMatchObject({ apply: true, markdown: "新内容" });
    await waitFor(() => expect(screen.queryByText("有未保存的修改")).toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("保存预览失败（422）：对话框里显示服务端 message", async () => {
    api.on("GET", "/api/v1/topics/{name}", { json: content("a") });
    api.on("PUT", "/api/v1/topics/{name}", errorResponse(422, "invalid_input", "主题名不合法", {}));
    const user = userEvent.setup();
    renderWithProviders(page, { route });
    const area = await screen.findByLabelText("综述正文（Markdown）");
    await user.type(area, "b");
    await user.click(screen.getByRole("button", { name: "保存" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("主题名不合法")).toBeTruthy();
  });

  it("主题不存在（404）：当作新主题，空编辑器，可直接保存", async () => {
    api.on("GET", "/api/v1/topics/{name}", errorResponse(404, "not_found", "找不到主题 oer", {}));
    renderWithProviders(page, { route });
    expect(await screen.findByText(/新主题（尚未保存）/)).toBeTruthy();
    expect((screen.getByLabelText("综述正文（Markdown）") as HTMLTextAreaElement).value).toBe("");
    expect((screen.getByRole("button", { name: "保存" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("其他读取错误显示服务端 message 与返回链接；断网时显示通用错误", async () => {
    api.on("GET", "/api/v1/topics/{name}", errorResponse(422, "invalid_input", "主题名不合法", {}));
    renderWithProviders(page, { route });
    expect(await screen.findByText("主题名不合法")).toBeTruthy();
    expect(screen.getByRole("link", { name: "返回综述列表" })).toBeTruthy();
  });

  it("断网", async () => {
    api.networkDown = true;
    renderWithProviders(page, { route });
    expect(await screen.findByText("出了点问题，请重试")).toBeTruthy();
  });

  it("导出 docx：POST docx 后带令牌取下载地址并触发浏览器下载；有未保存修改时禁用", async () => {
    api.on("GET", "/api/v1/topics/{name}", { json: content("正文 [[smith2020]]") });
    api.on("POST", "/api/v1/topics/{name}/docx", {
      json: {
        download_url: "/api/v1/exports/oer.docx",
        export_path: "oer.docx",
        path: "exports/oer.docx",
        paragraphs: 3,
        tables: 0,
        missing_citekeys: ["gone2020"],
        warnings: [],
      },
    });
    api.on("GET", "/api/v1/exports/oer.docx", { json: {} });
    const createUrl = vi.fn(() => "blob:fake");
    Object.defineProperty(URL, "createObjectURL", { value: createUrl, configurable: true });
    Object.defineProperty(URL, "revokeObjectURL", { value: vi.fn(), configurable: true });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const meta = document.createElement("meta");
    meta.name = "papernest-token";
    meta.content = "session-tok";
    document.head.appendChild(meta);
    const user = userEvent.setup();
    renderWithProviders(page, { route });
    const area = await screen.findByLabelText("综述正文（Markdown）");
    const exportBtn = screen.getByRole("button", { name: "导出 docx" }) as HTMLButtonElement;
    expect(exportBtn.disabled).toBe(false);
    await user.type(area, "x");
    expect(exportBtn.disabled).toBe(true);
    await user.clear(area);
    await user.click(area);
    await user.paste("正文 [[smith2020]]");
    expect(exportBtn.disabled).toBe(false);

    await user.click(exportBtn);
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(createUrl).toHaveBeenCalledOnce();
    expect(api.calls("GET", "/api/v1/exports/oer.docx")).toHaveLength(1);
    expect(api.calls("GET", "/api/v1/exports/oer.docx")[0]!.headers.authorization).toBe("Bearer session-tok");
    expect(await screen.findByText(/找不到：gone2020/)).toBeTruthy();
  });

  it("有未保存修改时站内跳转先确认；留下则不跳，离开才跳", async () => {
    api.on("GET", "/api/v1/topics/{name}", { json: content("正文") });
    const router = createMemoryRouter(
      [
        { path: "/topics/:name", element: <TopicEdit /> },
        { path: "/topics", element: <div>综述列表页</div> },
      ],
      { initialEntries: [route] },
    );
    const qc = createQueryClient();
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <RouterProvider router={router} />
        </ToastProvider>
      </QueryClientProvider>,
    );
    const area = await screen.findByLabelText("综述正文（Markdown）");
    await user.type(area, "改动");
    await user.click(screen.getByRole("link", { name: "返回综述列表" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("放弃未保存的修改？")).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(router.state.location.pathname).toBe("/topics/oer");

    await user.click(screen.getByRole("link", { name: "返回综述列表" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "离开" }));
    await screen.findByText("综述列表页");
    expect(router.state.location.pathname).toBe("/topics");
  });

  it("没有未保存修改时直接离开，不弹确认", async () => {
    api.on("GET", "/api/v1/topics/{name}", { json: content("正文") });
    const router = createMemoryRouter(
      [
        { path: "/topics/:name", element: <TopicEdit /> },
        { path: "/topics", element: <div>综述列表页</div> },
      ],
      { initialEntries: [route] },
    );
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={createQueryClient()}>
        <ToastProvider>
          <RouterProvider router={router} />
        </ToastProvider>
      </QueryClientProvider>,
    );
    await screen.findByLabelText("综述正文（Markdown）");
    await user.click(screen.getByRole("link", { name: "返回综述列表" }));
    await screen.findByText("综述列表页");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

