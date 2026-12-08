import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { reloadPage } from "../../lib/reload";
import { errorResponse, FakeApi } from "../../test/fakeApi";
import { renderSection } from "./testUtil";

vi.mock("../../lib/reload", () => ({ reloadPage: vi.fn() }));

const info = { root: "D:/lib/a", name: "甲库", format_version: 1, papers: 12, vocab: { tags: 1, journals: 1, characterization: 1 } };

describe("设置 · 文献库", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    vi.mocked(reloadPage).mockClear();
    api.on("GET", "/api/v1/library", { json: info });
    api.on("GET", "/api/v1/library/recent", {
      json: [
        { path: "D:/lib/a", exists: true },
        { path: "D:/lib/b", exists: true },
        { path: "D:/lib/gone", exists: false },
      ],
    });
  });
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("显示当前库信息；不存在的库灰显且不能切换", async () => {
    renderSection("library");
    await screen.findByText("甲库");
    // 当前库信息一处，最近列表一处
    expect(screen.getAllByText("D:/lib/a", { selector: "code" })).toHaveLength(2);
    expect(screen.getByText("篇数：12")).toBeTruthy();
    const gone = (await screen.findByText("D:/lib/gone")).closest("tr")!;
    expect(gone.className).toContain("missing");
    expect((within(gone).getByRole("button", { name: "切换" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("切换成功后整页刷新", async () => {
    api.on("POST", "/api/v1/library/open", { json: { ...info, root: "D:/lib/b" } });
    renderSection("library");
    const row = (await screen.findByText("D:/lib/b")).closest("tr")!;
    await userEvent.click(within(row).getByRole("button", { name: "切换" }));
    await waitFor(() => expect(reloadPage).toHaveBeenCalled());
    expect(api.calls("POST", "/api/v1/library/open")[0]!.body).toEqual({ path: "D:/lib/b", force: false });
  });

  it("423 提示有任务在运行，勾选后可强制切换", async () => {
    api.on("POST", "/api/v1/library/open", (call) =>
      (call.body as { force: boolean }).force
        ? { json: info }
        : errorResponse(423, "locked", "库正忙", {}),
    );
    renderSection("library");
    const row = (await screen.findByText("D:/lib/b")).closest("tr")!;
    await userEvent.click(within(row).getByRole("button", { name: "切换" }));
    await within(row).findByText("有任务在运行，暂时不能切换。");
    const go = within(row).getByRole("button", { name: "强制切换" }) as HTMLButtonElement;
    expect(go.disabled).toBe(true);
    expect(reloadPage).not.toHaveBeenCalled();
    await userEvent.click(within(row).getByRole("checkbox"));
    await userEvent.click(go);
    await waitFor(() => expect(reloadPage).toHaveBeenCalled());
    expect(api.calls("POST", "/api/v1/library/open").at(-1)!.body).toEqual({ path: "D:/lib/b", force: true });
  });

  it("新建库：预览后确认才调用 init；已存在时显示 409 信息", async () => {
    api.on("POST", "/api/v1/library/init/plan", {
      json: { path: "D:/x", name: "乙库", will_create: ["papernest.toml", "notes/"] },
    });
    api.on("POST", "/api/v1/library/init", errorResponse(409, "library_exists", "该位置已有文献库：D:/x"));
    renderSection("library");
    await screen.findByText("甲库");
    await userEvent.click(screen.getByRole("button", { name: "预览新建" }));
    await screen.findByText("请填写路径");
    await userEvent.type(screen.getByLabelText("新库路径"), "D:/x");
    await userEvent.type(screen.getByLabelText("库名"), "乙库");
    await userEvent.click(screen.getByRole("button", { name: "预览新建" }));
    const dialog = await screen.findByRole("dialog");
    expect(api.calls("POST", "/api/v1/library/init")).toHaveLength(0);
    await within(dialog).findByText("将在 D:/x 创建名为「乙库」的空库");
    expect(within(dialog).getByText("papernest.toml")).toBeTruthy();
    expect(within(dialog).getByText("notes/")).toBeTruthy();
    expect(api.calls("POST", "/api/v1/library/init/plan")[0]!.body).toEqual({ path: "D:/x", name: "乙库" });
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await within(dialog).findByText("该位置已有文献库：D:/x");
    expect(api.calls("POST", "/api/v1/library/init")[0]!.body).toEqual({ path: "D:/x", name: "乙库" });
  });

  it("新建库预览遇到已有库（409）：对话框显示服务端信息，且不能确认", async () => {
    api.on("POST", "/api/v1/library/init/plan", errorResponse(409, "library_exists", "该位置已有文献库：D:/x"));
    renderSection("library");
    await screen.findByText("甲库");
    await userEvent.type(screen.getByLabelText("新库路径"), "D:/x");
    await userEvent.click(screen.getByRole("button", { name: "预览新建" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("该位置已有文献库：D:/x");
    expect(api.calls("POST", "/api/v1/library/init")).toHaveLength(0);
  });

  it("断网时显示错误而不是空白", async () => {
    api.networkDown = true;
    renderSection("library");
    await waitFor(() => expect(screen.getAllByRole("alert").length).toBeGreaterThan(0));
    expect(screen.getAllByRole("alert")[0]!.textContent).toContain("连不上 PaperNest");
  });
});
