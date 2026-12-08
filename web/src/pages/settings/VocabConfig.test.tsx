import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ApiError } from "../../api/errors";
import { extractErrorLines } from "../../components/YamlEditor";
import { errorResponse, FakeApi } from "../../test/fakeApi";
import { parseJournals } from "./VocabSection";
import { renderSection } from "./testUtil";

const file = (name: string, text: string) => ({ json: { name, path: name, exists: true, text } });
const applyOf = (c: { body: unknown }) => (c.body as { apply: boolean }).apply;

describe("设置 · 词表", () => {
  const api = new FakeApi();
  beforeEach(() => api.install());
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("编辑标签词表：diff 预览 → 确认才 apply=true", async () => {
    api.on("GET", "/api/v1/vocab/{name}", file("tags.yaml", "tags:\n- name: a\n"));
    api.on("PUT", "/api/v1/vocab/{name}", {
      json: { name: "tags.yaml", path: "p", changed: true, diff: "+- name: b", applied: false },
    });
    renderSection("vocab");
    const area = (await screen.findByLabelText("YAML 编辑器")) as HTMLTextAreaElement;
    expect(area.value).toBe("tags:\n- name: a\n");
    await userEvent.type(area, "- name: b");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("+- name: b");
    expect(api.calls("PUT", "/api/v1/vocab/{name}").map(applyOf)).toEqual([false]);
    expect(api.calls("PUT", "/api/v1/vocab/tags")[0]!.params.name).toBe("tags");
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("PUT", "/api/v1/vocab/{name}").map(applyOf)).toEqual([false, true]));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("422：message 与行号显示在编辑器下方，并高亮该行", async () => {
    api.on("GET", "/api/v1/vocab/{name}", file("tags.yaml", "a: 1\nb: 2\nc: [\nd: 4\n"));
    api.on(
      "PUT",
      "/api/v1/vocab/{name}",
      errorResponse(422, "config_invalid", "tags.yaml 不是合法的 YAML：... line 3, column 4", { name: "tags" }),
    );
    const { container } = renderSection("vocab");
    const area = await screen.findByLabelText("YAML 编辑器");
    await userEvent.type(area, "x");
    await userEvent.click(screen.getByRole("button", { name: "保存" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("不是合法的 YAML");
    expect(alert.textContent).toContain("出错位置：第 3 行");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(container.querySelector('.yaml-gutter [data-line="3"]')!.className).toContain("hl");
    expect(container.querySelector('.yaml-gutter [data-line="2"]')!.className).not.toContain("hl");
    expect(container.querySelectorAll(".yaml-bands .hl")).toHaveLength(1);
  });

  it("期刊页：编辑器上方有只读表格（全名、缩写、顶刊）", async () => {
    const text =
      "journals:\n- name: Journal of Catalysis\n  abbr: J. Catal.\n  aliases:\n  - JCat\n  top: true\n- name: 'Some Letters'\n  abbr: Some Lett.\n  top: false\n";
    api.on("GET", "/api/v1/vocab/{name}", file("journals.yaml", text));
    renderSection("vocab");
    await screen.findByLabelText("YAML 编辑器");
    await userEvent.click(screen.getByRole("button", { name: "期刊与顶刊" }));
    const table = await screen.findByRole("table", { name: "期刊一览（只读）" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell").map((c) => c.textContent))).toEqual([
      ["Journal of Catalysis", "J. Catal.", "是"],
      ["Some Letters", "Some Lett.", ""],
    ]);
  });

  it("加载失败 / 断网", async () => {
    api.networkDown = true;
    renderSection("vocab");
    expect((await screen.findByRole("alert")).textContent).toContain("连不上 PaperNest");
  });
});

describe("词表辅助函数", () => {
  it("extractErrorLines：从 details 与 message 取行号", () => {
    expect(extractErrorLines(new ApiError(422, "x", "第 5 行有误；line 2", { line: 7 }))).toEqual([2, 5, 7]);
    expect(extractErrorLines(new ApiError(422, "x", "没有行号", {}))).toEqual([]);
  });
  it("parseJournals：缩进两格的写法也能读", () => {
    const rows = parseJournals("journals:\n  - name: A\n    abbr: a.\n    top: true\n    aliases:\n      - 'x: y'\n  - name: B\n    abbr: b.\n");
    expect(rows).toEqual([
      { name: "A", abbr: "a.", top: true },
      { name: "B", abbr: "b.", top: false },
    ]);
  });
});

describe("设置 · 库配置", () => {
  const api = new FakeApi();
  const config = {
    path: "D:/lib/papernest.toml",
    config: {
      library: { format_version: 1, name: "甲库" },
      llm: { model_extract: "m1", max_concurrency: 4 },
      ingest: { skip_non_journal: true, exclude_folder_names: ["a"] },
    },
  };
  beforeEach(() => {
    api.install();
    api.on("GET", "/api/v1/config/library", { json: config });
    api.on("PATCH", "/api/v1/config/library", (call) => {
      const b = call.body as { key: string; value: unknown; apply: boolean };
      return { json: { key: b.key, old_value: 4, new_value: b.value, changed: true, diff: "", applied: b.apply } };
    });
  });
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("按节分组；控件按值类型；format_version 只读", async () => {
    renderSection("config");
    await screen.findByText("[llm]");
    expect(screen.getByText("[library]")).toBeTruthy();
    expect(screen.getByLabelText("max_concurrency").getAttribute("type")).toBe("number");
    expect(screen.getByLabelText("model_extract").getAttribute("type")).toBe("text");
    expect(screen.getByRole("switch")).toBeTruthy();
    expect(screen.queryByLabelText("format_version")).toBeNull();
    expect(screen.getAllByText("（只读）").length).toBeGreaterThan(0);
  });

  it("改数字：先 apply:false 显示前后值，确认后 apply:true", async () => {
    renderSection("config");
    const box = await screen.findByLabelText("max_concurrency");
    expect(screen.queryByRole("button", { name: "应用" })).toBeNull();
    await userEvent.clear(box);
    await userEvent.type(box, "8");
    await userEvent.click(screen.getByRole("button", { name: "应用" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("4")).toBeTruthy();
    expect(within(dialog).getByText("8")).toBeTruthy();
    expect(api.calls("PATCH", "/api/v1/config/library")[0]!.body).toEqual({ key: "llm.max_concurrency", value: 8, apply: false });
    await userEvent.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("PATCH", "/api/v1/config/library")).toHaveLength(2));
    expect(api.calls("PATCH", "/api/v1/config/library")[1]!.body).toEqual({ key: "llm.max_concurrency", value: 8, apply: true });
  });

  it("布尔开关与列表（JSON）", async () => {
    renderSection("config");
    await userEvent.click(await screen.findByRole("switch"));
    await userEvent.click(screen.getByRole("button", { name: "应用" }));
    await screen.findByRole("dialog");
    expect(api.calls("PATCH", "/api/v1/config/library")[0]!.body).toEqual({ key: "ingest.skip_non_journal", value: false, apply: false });
  });

  it("服务端 422 显示在该项旁边，不弹对话框", async () => {
    api.on("PATCH", "/api/v1/config/library", errorResponse(422, "config_invalid", "max_concurrency 必须大于 0"));
    renderSection("config");
    const box = await screen.findByLabelText("max_concurrency");
    await userEvent.clear(box);
    await userEvent.type(box, "0");
    await userEvent.click(screen.getByRole("button", { name: "应用" }));
    await screen.findByText("max_concurrency 必须大于 0");
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
