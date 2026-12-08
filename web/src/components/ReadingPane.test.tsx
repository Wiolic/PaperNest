import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useOpenPaper } from "../lib/openPaper";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { paperDetail } from "../test/paperFixtures";
import { ReadingPane } from "./ReadingPane";

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname + l.search}</div>;
}
function Opener({ citekey }: { citekey: string }) {
  const open = useOpenPaper();
  return (
    <button type="button" onClick={() => open(citekey)}>
      切到{citekey}
    </button>
  );
}
const ui = (
  <>
    <ReadingPane />
    <Where />
    <Opener citekey="other2021" />
  </>
);
const where = () => screen.getByTestId("where").textContent;

describe("阅读窗格", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/papers/{ck}", (c) => ({ json: paperDetail(c.params.ck!) }));
    api.on("POST", "/api/v1/papers/{ck}/open", { json: { opened: "x" } });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("没有 open 参数时不渲染", () => {
    renderWithProviders(ui, { route: "/library" });
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("显示元数据与七节正文，DOI 链接新标签页打开", async () => {
    renderWithProviders(ui, { route: "/library?open=smith2020" });
    await screen.findByRole("heading", { name: "标题 smith2020" });
    expect(screen.getByText("Nature · 2020 · 12(3), 100-110")).toBeTruthy();
    expect(screen.getByText("Ann Lee，Bo Chen")).toBeTruthy();
    const doi = screen.getByRole("link", { name: /10\.1000\/abc/ });
    expect(doi.getAttribute("href")).toBe("https://doi.org/10.1000/abc");
    expect(doi.getAttribute("target")).toBe("_blank");
    expect(doi.getAttribute("rel")).toContain("noopener");
    expect(screen.getByText("光伏")).toBeTruthy();
    expect(screen.getByText("实验")).toBeTruthy(); // 类型的中文标签
    expect(screen.getByText("器件制备；XRD")).toBeTruthy();
    expect(screen.getByText("XRD、AFM")).toBeTruthy();
    expect(screen.getByText("钙钛矿")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "一句话总结" })).toBeTruthy();
    expect(screen.getByText("总结").tagName).toBe("STRONG");
    expect(screen.getAllByRole("listitem").some((li) => li.textContent === "步骤一")).toBe(true);
  });

  it("DOI 为 N/A 或空时不显示；缺期刊年份用未知文案", async () => {
    api.on("GET", "/api/v1/papers/{ck}", { json: paperDetail("x", { doi: "N/A", journal: null, year: null, volume: null, issue: null, pages: null }) });
    renderWithProviders(ui, { route: "/?open=x" });
    await screen.findByText("期刊未知 · 年份未知");
    expect(screen.queryByRole("link", { name: /doi\.org/ })).toBeNull();
  });

  it("作者多于 8 位时折叠，点击展开", async () => {
    const authors = Array.from({ length: 11 }, (_, i) => `作者${i + 1}`);
    api.on("GET", "/api/v1/papers/{ck}", { json: paperDetail("x", { authors }) });
    renderWithProviders(ui, { route: "/?open=x" });
    await screen.findByText(/作者8/);
    expect(screen.queryByText(/作者9/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "等 3 人（展开）" }));
    expect(screen.getByText(/作者11/)).toBeTruthy();
  });

  it("点遮罩关闭，只删 open 参数（page 等保留）", async () => {
    renderWithProviders(ui, { route: "/library?page=3&open=smith2020" });
    await screen.findByRole("heading", { name: "标题 smith2020" });
    await userEvent.click(screen.getByTestId("pane-mask"));
    expect(where()).toBe("/library?page=3");
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("Esc 关闭；× 关闭", async () => {
    renderWithProviders(ui, { route: "/library?open=a" });
    await screen.findByRole("heading", { name: "标题 a" });
    await userEvent.keyboard("{Escape}");
    expect(where()).toBe("/library");

    await userEvent.click(screen.getByRole("button", { name: "切到other2021" }));
    await screen.findByRole("heading", { name: "标题 other2021" });
    await userEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(where()).toBe("/library");
  });

  it("换篇：窗格外壳不重建（不重播动画），内容换成另一篇，历史条目用 replace", async () => {
    renderWithProviders(ui, { route: "/library?open=a" });
    await screen.findByRole("heading", { name: "标题 a" });
    const pane = screen.getByRole("complementary");
    await userEvent.click(screen.getByRole("button", { name: "切到other2021" }));
    await screen.findByRole("heading", { name: "标题 other2021" });
    expect(screen.getByRole("complementary")).toBe(pane);
    expect(where()).toBe("/library?open=other2021");
  });

  it("404：窗格内显示找不到，不弹全局错误", async () => {
    api.on("GET", "/api/v1/papers/{ck}", errorResponse(404, "not_found", "没有这篇"));
    renderWithProviders(ui, { route: "/?open=gone" });
    await screen.findByText("找不到这篇（可能已改名或删除）");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("其他错误显示服务端 message", async () => {
    api.on("GET", "/api/v1/papers/{ck}", errorResponse(500, "internal", "服务出错了"));
    renderWithProviders(ui, { route: "/?open=x" });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("服务出错了");
  });

  it("顶部按钮：打开 PDF、SI n、用编辑器打开笔记；无 PDF 时禁用", async () => {
    api.on("GET", "/api/v1/papers/{ck}", {
      json: paperDetail("x", {}, { si_files: ["C:/lib/papers/x-SI1.pdf", "C:/lib/papers/x-SI2.pdf"] }),
    });
    const first = renderWithProviders(ui, { route: "/?open=x" });
    await userEvent.click(await screen.findByRole("button", { name: "打开 PDF" }));
    await userEvent.click(screen.getByRole("button", { name: "SI 2" }));
    await userEvent.click(screen.getByRole("button", { name: "用编辑器打开笔记" }));
    expect(screen.getByRole("button", { name: "SI 1" })).toBeTruthy();
    await waitFor(() => expect(api.calls("POST", "/api/v1/papers/{ck}/open")).toHaveLength(3));
    expect(api.calls("POST", "/api/v1/papers/{ck}/open").map((c) => c.body)).toEqual([
      { which: "pdf" },
      { which: "si", si: 2 },
      { which: "note" },
    ]);
    first.unmount();

    api.on("GET", "/api/v1/papers/{ck}", { json: paperDetail("y", {}, { main_file: null }) });
    renderWithProviders(ui, { route: "/?open=y" });
    const noPdf = (await screen.findByRole("button", { name: "无PDF" })) as HTMLButtonElement;
    expect(noPdf.disabled).toBe(true);
  });

  it("复制 citekey", async () => {
    const written: string[] = [];
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: (t: string) => (written.push(t), Promise.resolve()) },
    });
    renderWithProviders(ui, { route: "/?open=smith2020" });
    await userEvent.click(await screen.findByRole("button", { name: "复制 citekey" }));
    expect(written).toEqual(["smith2020"]);
    await screen.findByText("已复制");
  });

  const openMenu = async (item: string) => {
    await userEvent.click(await screen.findByRole("button", { name: "更多" }));
    await userEvent.click(screen.getByRole("menuitem", { name: item }));
    return await screen.findByRole("dialog");
  };

  it("更多 → 删除：预览写明可在回收区恢复，确认后关闭窗格并刷新数据", async () => {
    api.on("POST", "/api/v1/maintenance/delete/plan", {
      json: { citekeys: ["smith2020"], items: [], needs_confirmation: false, related_edits: [], topic_refs: {} },
    });
    api.on("POST", "/api/v1/maintenance/delete/apply", {
      json: { deleted: ["smith2020"], performance_rows_moved: 0, related_edited: [], topic_refs: {} },
    });
    renderWithProviders(ui, { route: "/library?page=3&open=smith2020" });
    const dlg = await openMenu("删除");
    await within(dlg).findByText(/可在设置 → 维护 → 回收区恢复/);
    expect(api.calls("POST", "/api/v1/maintenance/delete/plan")[0]!.body).toEqual({ citekeys: ["smith2020"], confirm: false });
    await userEvent.click(within(dlg).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(where()).toBe("/library?page=3"));
    expect(api.calls("POST", "/api/v1/maintenance/delete/apply")[0]!.body).toEqual({ citekeys: ["smith2020"], confirm: false });
  });

  it("删除 apply 要求二次确认（409）时弹出确认对话框，确认后带 confirm=true 重发", async () => {
    api.on("POST", "/api/v1/maintenance/delete/plan", {
      json: { citekeys: ["x"], items: [], needs_confirmation: true, related_edits: [], topic_refs: {} },
    });
    let n = 0;
    api.on("POST", "/api/v1/maintenance/delete/apply", () =>
      ++n === 1
        ? errorResponse(409, "confirmation_required", "需要确认", { count: 1 })
        : { json: { deleted: ["x"], performance_rows_moved: 0, related_edited: [], topic_refs: {} } },
    );
    renderWithProviders(ui, { route: "/?open=x" });
    const dlg = await openMenu("删除");
    await within(dlg).findByText(/回收区/);
    await userEvent.click(within(dlg).getByRole("button", { name: "删除" }));
    const confirm = (await screen.findAllByRole("dialog")).at(-1)!;
    await userEvent.click(within(confirm).getByRole("button", { name: "确认" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/maintenance/delete/apply")).toHaveLength(2));
    expect(api.calls("POST", "/api/v1/maintenance/delete/apply")[1]!.body).toEqual({ citekeys: ["x"], confirm: true });
    await waitFor(() => expect(where()).toBe("/"));
  });

  it("更多 → 改名：输入新 citekey → 预览 → 确认，成功后 open 换成新 citekey", async () => {
    api.on("POST", "/api/v1/maintenance/rename/plan", {
      json: { note_edits: [], renames: [{ old: "smith2020", new: "smith2020b", moves: [] }], topic_edits: [] },
    });
    api.on("POST", "/api/v1/maintenance/rename/apply", {
      json: {
        ledger_rows: 0, notes_edited: [], performance_rows: 0,
        renamed: [{ old: "smith2020", new: "smith2020b" }], topics_edited: [],
      },
    });
    renderWithProviders(ui, { route: "/library?open=smith2020" });
    const ask = await openMenu("改名 citekey");
    await userEvent.type(within(ask).getByLabelText("新的 citekey"), "smith2020b");
    await userEvent.click(within(ask).getByRole("button", { name: "预览" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/maintenance/rename/plan")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/maintenance/rename/plan")[0]!.body).toEqual({ old: "smith2020", new: "smith2020b" });
    await userEvent.click(await screen.findByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(where()).toBe("/library?open=smith2020b"));
    await screen.findByRole("heading", { name: "标题 smith2020b" });
  });

  it("更多 → 合并：当前这篇并入目标，成功后关闭窗格", async () => {
    api.on("GET", "/api/v1/search", { json: { items: [], total: 0, library_total: 0 } });
    api.on("POST", "/api/v1/maintenance/merge/plan", {
      json: { loser: "smith2020", winner: "lee2019", note_edits: [], si_moves: [], si_files_after: [], topic_edits: [], trash_files: [] },
    });
    api.on("POST", "/api/v1/maintenance/merge/apply", {
      json: {
        doi_taken: false, keywords_taken: false, loser: "smith2020", winner: "lee2019",
        notes_edited: [], si_files: [], topics_edited: [], trash_id: "t1",
      },
    });
    renderWithProviders(ui, { route: "/library?open=smith2020" });
    const ask = await openMenu("合并到另一篇");
    await userEvent.type(within(ask).getByLabelText(/目标 citekey/), "lee2019");
    await userEvent.click(within(ask).getByRole("button", { name: "预览" }));
    await userEvent.click(await screen.findByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(where()).toBe("/library"));
    expect(api.calls("POST", "/api/v1/maintenance/merge/apply")[0]!.body).toEqual({ winner: "lee2019", loser: "smith2020" });
  });

  it("更多 → 重生成笔记：预览 → 确认 → 202 任务，窗格内显示进度", async () => {
    api.on("POST", "/api/v1/regenerate/plan", {
      json: {
        estimated_calls: 2, many_calls: false, notice: null,
        plan: {
          llm_calls: 2, not_considered: 0, skipped: [], warnings: [],
          params: { force: true, include_read: false, limit: 20, with_si: true },
          targets: [{ citekey: "smith2020", si_count: 0, status: "unread", text_source: "pdf" }],
        },
      },
    });
    api.on("POST", "/api/v1/regenerate", { status: 202, json: { job_id: "j9" } });
    api.on("GET", "/api/v1/jobs/{job_id}", {
      json: { id: "j9", kind: "regenerate", status: "running", params: {}, progress_done: 0, progress_total: 1, message: "", created_at: "2026-01-01T00:00:00" },
    });
    renderWithProviders(ui, { route: "/?open=smith2020" });
    const dlg = await openMenu("重生成笔记");
    await within(dlg).findByText("将重新生成笔记，预计 LLM 调用 2 次。");
    expect(api.calls("POST", "/api/v1/regenerate/plan")[0]!.body).toMatchObject({ selection: { citekeys: ["smith2020"] } });
    await userEvent.click(within(dlg).getByRole("button", { name: "确认执行" }));
    await screen.findByRole("progressbar");
    await screen.findByText("已开始：重生成笔记");
    // 任务终态后相关数据失效、进度条收起
    act(() => FakeEventSource.last().emit("status", { status: "succeeded", result: {}, error: null }));
    await waitFor(() => expect(screen.queryByRole("progressbar")).toBeNull());
  });

  it("更多 → 抽取性能数据、补卷期页：各自走 plan 再 apply", async () => {
    api.on("POST", "/api/v1/performance/plan", {
      json: {
        estimated_calls: 1, many_calls: false, notice: null,
        plan: { estimated_calls: 1, model: "m", over_limit: 0, selected: 1, skipped: [], targets: [{ chars: 10, citekey: "x", reason: "new", truncated: false }] },
      },
    });
    api.on("POST", "/api/v1/performance", { status: 202, json: { job_id: "j2" } });
    api.on("GET", "/api/v1/jobs/{job_id}", {
      json: { id: "j2", kind: "performance", status: "running", params: {}, progress_done: 0, progress_total: 0, message: "", created_at: "2026-01-01T00:00:00" },
    });
    api.on("POST", "/api/v1/papers/enrich/plan", { json: { changes: [{ citekey: "x", fields: { volume: [null, "12"] } }], skipped: [] } });
    api.on("POST", "/api/v1/papers/enrich/apply", { json: { plan: { changes: [], skipped: [] }, result: { failed: [], written: ["x"] } } });
    renderWithProviders(ui, { route: "/?open=x" });

    const perf = await openMenu("抽取性能数据");
    await within(perf).findByText("将抽取性能数据，预计 LLM 调用 1 次。");
    await userEvent.click(within(perf).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/performance")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/performance")[0]!.body).toMatchObject({ selection: { citekeys: ["x"] } });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    const enrich = await openMenu("补卷期页");
    await userEvent.click(await within(enrich).findByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/papers/enrich/apply")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/papers/enrich/apply")[0]!.body).toMatchObject({ citekeys: ["x"] });
  });
});
