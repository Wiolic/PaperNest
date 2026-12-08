import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { saveBlob } from "../../lib/download";
import { errorResponse, FakeApi } from "../../test/fakeApi";
import { renderSection } from "./testUtil";

vi.mock("../../lib/download", () => ({ saveBlob: vi.fn() }));

const M = "/api/v1/maintenance";

describe("设置 · 维护", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    vi.mocked(saveBlob).mockClear();
    api.on("GET", `${M}/trash`, { json: [] });
  });
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("体检按严重程度分组，提示默认隐藏，勾选后显示全部", async () => {
    api.on("GET", "/api/v1/doctor", {
      json: {
        ok: false,
        summary: { error: 1, warning: 1, info: 1 },
        issues: [
          { code: "E1", severity: "error", message: "笔记缺失", citekeys: ["smith2020"], data: {} },
          { code: "W1", severity: "warning", message: "期刊未收录", citekeys: [], data: {} },
          { code: "I1", severity: "info", message: "有可选改进", citekeys: [], data: {} },
        ],
      },
    });
    renderSection("maintenance");
    await userEvent.click(await screen.findByRole("button", { name: "开始体检" }));
    await screen.findByText("笔记缺失");
    expect(api.calls("GET", "/api/v1/doctor")).toHaveLength(1);
    const groups = Array.from(document.querySelectorAll("[data-severity]")).map((g) => g.getAttribute("data-severity"));
    expect(groups).toEqual(["error", "warning"]);
    expect(screen.queryByText("有可选改进")).toBeNull();
    await userEvent.click(screen.getByLabelText("显示全部（含提示）"));
    expect(screen.getByText("有可选改进")).toBeTruthy();
  });

  it("体检出错（409）显示服务端信息", async () => {
    api.on("GET", "/api/v1/doctor", errorResponse(409, "locked", "库被占用"));
    renderSection("maintenance");
    await userEvent.click(await screen.findByRole("button", { name: "开始体检" }));
    await screen.findByText("库被占用");
  });

  it("重建索引显示结果", async () => {
    api.on("POST", "/api/v1/index/rebuild", {
      json: { added: ["a"], updated: [], removed: ["b", "c"], unchanged: 7, errors: [] },
    });
    renderSection("maintenance");
    await userEvent.click(await screen.findByRole("button", { name: "重建索引" }));
    await screen.findByText("新增 1，更新 0，移除 2，未变 7");
  });

  it("规范化表征方法：预览后确认才 apply", async () => {
    api.on("POST", `${M}/normalize-characterization/plan`, {
      json: {
        selection: {},
        edits: [{ citekey: "smith2020", characterization: ["XRD"], characterization_unmapped: [], mapped: ["x-ray → XRD"] }],
        unmapped: {},
        new_candidates: ["foo"],
        warnings: [],
      },
    });
    api.on("POST", `${M}/normalize-characterization/apply`, {
      json: { changed: ["smith2020"], unmapped: {}, candidates_added: [] },
    });
    renderSection("maintenance");
    await userEvent.click(await screen.findByRole("button", { name: "规范化表征方法…" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("x-ray → XRD", { exact: false });
    expect(api.calls("POST", `${M}/normalize-characterization/apply`)).toHaveLength(0);
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("POST", `${M}/normalize-characterization/apply`)).toHaveLength(1));
  });

  it("改期刊缩写：缺一项给提示；预览 → 确认", async () => {
    api.on("POST", `${M}/rename-journal-abbr/plan`, {
      json: { renames: [{ old: "smith2020", new: "smith2020b", moves: [] }], note_edits: [], topic_edits: [] },
    });
    api.on("POST", `${M}/rename-journal-abbr/apply`, {
      json: { renamed: [{ old: "smith2020", new: "smith2020b" }], notes_edited: [], topics_edited: [], performance_rows: 0, ledger_rows: 0 },
    });
    renderSection("maintenance");
    await userEvent.click(await screen.findByRole("button", { name: "预览改名…" }));
    await screen.findByText("请填写新旧缩写");
    await userEvent.type(screen.getByLabelText("旧缩写"), "J. Cat.");
    await userEvent.type(screen.getByLabelText("新缩写"), "J. Catal.");
    await userEvent.click(screen.getByRole("button", { name: "预览改名…" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("smith2020 → smith2020b");
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("POST", `${M}/rename-journal-abbr/apply`)).toHaveLength(1));
    expect(api.calls("POST", `${M}/rename-journal-abbr/apply`)[0]!.body).toEqual({ old_abbr: "J. Cat.", new_abbr: "J. Catal." });
  });

  it("回收区：空态", async () => {
    renderSection("maintenance");
    await screen.findByText("回收区是空的");
  });

  it("回收区：列出并恢复（plan → apply）", async () => {
    api.on("GET", `${M}/trash`, {
      json: [{ trash_id: "t1", operation: "delete", created: "2026-01-02T03:04:00", files: ["notes/a.md", "papers/a.pdf"] }],
    });
    api.on("POST", `${M}/restore/plan`, {
      json: { trash_id: "t1", files: ["notes/a.md"], conflicts: ["papers/a.pdf"], performance_rows: 2 },
    });
    api.on("POST", `${M}/restore/apply`, {
      json: { trash_id: "t1", restored: ["notes/a.md"], performance_rows_restored: 2, notes: [] },
    });
    renderSection("maintenance");
    const row = (await screen.findByText("2026-01-02 03:04")).closest("tr")!;
    expect(within(row).getByText("delete")).toBeTruthy();
    await userEvent.click(within(row).getByRole("button", { name: "恢复" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("已存在同名文件，恢复会失败：", { exact: false });
    expect(within(dialog).getByText("将同时恢复 2 行成效数据")).toBeTruthy();
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("POST", `${M}/restore/apply`)[0]?.body).toEqual({ trash_id: "t1" }));
  });

  it("导出 bib：调用 /exports/bib 后可下载", async () => {
    api.on("POST", "/api/v1/exports/{kind}", {
      json: { kind: "bib", applied: true, paths: ["exports/library.bib"] },
    });
    api.on("GET", "/api/v1/exports/{path}", { json: { x: 1 } });
    renderSection("maintenance");
    await screen.findByText("批量导出");
    await userEvent.type(screen.getByLabelText("文件名（可空，不含扩展名）"), "mine");
    await userEvent.click(screen.getByRole("button", { name: "导出全部文献" }));
    await screen.findByText("exports/library.bib");
    expect(api.calls("POST", "/api/v1/exports/bib")[0]!.body).toMatchObject({ name: "mine" });
    await userEvent.click(screen.getByRole("button", { name: "下载" }));
    await waitFor(() => expect(saveBlob).toHaveBeenCalled());
    expect(api.calls("GET", "/api/v1/exports/library.bib")).toHaveLength(1);
    expect(vi.mocked(saveBlob).mock.calls[0]![1]).toBe("library.bib");
  });

  it("导出到文件夹：必须填目录；预览 → 确认 → 显示导出目录", async () => {
    api.on("POST", "/api/v1/exports/{kind}", (call) => {
      const b = call.body as { apply: boolean };
      return {
        json: {
          kind: "folder",
          applied: b.apply,
          paths: b.apply ? ["D:/out/a.pdf"] : [],
          folder_plan: { dest: "D:/out", items: [{}, {}], warnings: [] },
        },
      };
    });
    renderSection("maintenance");
    await screen.findByText("批量导出");
    await userEvent.selectOptions(screen.getByLabelText("格式"), "folder");
    await userEvent.click(screen.getByRole("button", { name: "导出全部文献" }));
    await screen.findByText("请填写导出目录");
    await userEvent.type(screen.getByLabelText("导出目录（绝对路径）"), "D:/out");
    await userEvent.click(screen.getByRole("button", { name: "导出全部文献" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("将复制 2 个文件");
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await screen.findByText("已导出到：D:/out");
    expect(api.calls("POST", "/api/v1/exports/folder").map((c) => (c.body as { apply: boolean }).apply)).toEqual([false, true]);
  });

  it("导出时服务端 422 显示出来", async () => {
    api.on("POST", "/api/v1/exports/{kind}", errorResponse(422, "invalid_argument", "文件名不合法"));
    renderSection("maintenance");
    await userEvent.click(await screen.findByRole("button", { name: "导出全部文献" }));
    await screen.findByText("文件名不合法");
  });
});

describe("设置 · 用量", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("表格：档位、模型、调用次数、token", async () => {
    api.on("GET", "/api/v1/usage", {
      json: [{ tier: "extract", model: "m-flash", calls: 12, prompt_tokens: 3400, completion_tokens: 560 }],
    });
    renderSection("usage");
    const row = (await screen.findByText("m-flash")).closest("tr")!;
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["extract", "m-flash", "12", "3400", "560"]);
  });

  it("空态与按起始日期筛选", async () => {
    api.on("GET", "/api/v1/usage", { json: [] });
    renderSection("usage");
    await screen.findByText("还没有 LLM 调用记录");
    await userEvent.type(screen.getByLabelText("起始日期（可空）"), "2026-01-05");
    await waitFor(() => expect(api.calls("GET", "/api/v1/usage").at(-1)!.query.since).toBe("2026-01-05"));
  });

  it("错误态", async () => {
    api.on("GET", "/api/v1/usage", errorResponse(422, "validation_error", "日期不合法"));
    renderSection("usage");
    expect((await screen.findByRole("alert")).textContent).toContain("日期不合法");
  });
});
