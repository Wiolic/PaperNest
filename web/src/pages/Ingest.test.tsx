import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { GlobalDropOverlay } from "../components/DropZone";
import { ReadingPane } from "../components/ReadingPane";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { paperDetail } from "../test/paperFixtures";
import Ingest from "./Ingest";
import Review from "./Review";

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname + l.search}</div>;
}
const ui = (
  <>
    <Routes>
      <Route path="/ingest" element={<Ingest />} />
      <Route path="/ingest/review/:id" element={<Review />} />
    </Routes>
    <ReadingPane />
    <Where />
  </>
);
const where = () => screen.getByTestId("where").textContent;

const review = (id: string, kind: string, payload: Record<string, unknown> = {}, extra: Record<string, unknown> = {}) => ({
  id,
  kind,
  status: "open",
  created_at: "2026-01-02T03:04:00",
  payload: { source: { original_name: `${id}.pdf`, path: `inbox/${id}.pdf`, sha256: "s" }, message: `说明 ${id}`, ...payload },
  ...extra,
});
const detail = (r: ReturnType<typeof review>, actions: string[]) => ({ ...r, actions });

const planFile = (name: string, over: Record<string, unknown> = {}) => ({
  name,
  path: `inbox/${name}`,
  role: "main",
  status: "pending",
  sha256: name,
  detail: "",
  reason: "",
  ...over,
});

describe("入库与审核页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/inbox", {
      json: [
        { path: "a.pdf", size: 2048, modified: "2026-01-01T10:00:00" },
        { path: "b.pdf", size: 3 * 1024 * 1024, modified: "2026-01-01T11:00:00" },
      ],
    });
    api.on("GET", "/api/v1/reviews", { json: [] });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  describe("inbox", () => {
    it("列出文件名、大小、放入时间；空时显示空态且按钮禁用", async () => {
      const first = renderWithProviders(ui, { route: "/ingest" });
      await screen.findByText("a.pdf");
      expect(screen.getByText("2 KB")).toBeTruthy();
      expect(screen.getByText("3.0 MB")).toBeTruthy();
      expect(screen.getByText("2026-01-01 10:00")).toBeTruthy();
      first.unmount();

      api.on("GET", "/api/v1/inbox", { json: [] });
      renderWithProviders(ui, { route: "/ingest" });
      await screen.findByText("inbox 里没有待处理的文件");
      expect((screen.getByRole("button", { name: "预览入库" }) as HTMLButtonElement).disabled).toBe(true);
      expect((screen.getByRole("button", { name: "清理 inbox" }) as HTMLButtonElement).disabled).toBe(true);
    });

    it("inbox 读取失败显示服务端 message", async () => {
      api.on("GET", "/api/v1/inbox", errorResponse(409, "locked", "库正被占用"));
      renderWithProviders(ui, { route: "/ingest" });
      const alert = await screen.findByText("库正被占用");
      expect(alert).toBeTruthy();
    });

    it("选择文件上传：多文件一次 multipart 请求", async () => {
      api.on("POST", "/api/v1/inbox", {
        status: 201,
        json: { files: [{ name: "n.pdf", path: "n.pdf", size: 1 }, { name: "m.docx", path: "m.docx", size: 1 }] },
      });
      renderWithProviders(ui, { route: "/ingest" });
      await screen.findByText("a.pdf");
      const input = screen.getByTestId("file-input");
      await userEvent.upload(input, [new File(["1"], "n.pdf"), new File(["2"], "m.docx")]);
      await screen.findByText("已放入 inbox 2 个文件");
      const calls = api.calls("POST", "/api/v1/inbox");
      expect(calls).toHaveLength(1);
      expect(String(calls[0]!.body).match(/name="files"/g)).toHaveLength(2);
    });

    it("拖放 PDF 触发上传", async () => {
      api.on("POST", "/api/v1/inbox", { status: 201, json: { files: [{ name: "n.pdf", path: "n.pdf", size: 1 }] } });
      renderWithProviders(<>{ui}<GlobalDropOverlay /></>, { route: "/ingest" });
      await screen.findByText("a.pdf");
      fireEvent.drop(window, { dataTransfer: { files: [new File(["1"], "n.pdf")], types: ["Files"] } });
      await waitFor(() => expect(api.calls("POST", "/api/v1/inbox")).toHaveLength(1));
    });

    it("清理 inbox：预览 → 确认；服务端要求二次确认时再弹确认框，带 confirm=true 重发", async () => {
      api.on("POST", "/api/v1/maintenance/clear-inbox/plan", {
        json: { entries: [], files: ["a.pdf", "b.pdf"], needs_confirmation: false },
      });
      let n = 0;
      api.on("POST", "/api/v1/maintenance/clear-inbox/apply", () =>
        ++n === 1
          ? errorResponse(409, "confirmation_required", "要清理 2 个文件，需要确认", { files: 2 })
          : { json: { moved: ["a.pdf", "b.pdf"], trash_id: "t1" } },
      );
      renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("button", { name: "清理 inbox" }));
      const dlg = await screen.findByRole("dialog");
      await within(dlg).findByText("将把 inbox 里的 2 个文件移入回收区（可恢复）。");
      await userEvent.click(within(dlg).getByRole("button", { name: "确认执行" }));
      const confirm = (await screen.findAllByRole("dialog")).at(-1)!;
      await userEvent.click(within(confirm).getByRole("button", { name: "确认" }));
      await screen.findByText("已把 2 个文件移入回收区");
      const bodies = api.calls("POST", "/api/v1/maintenance/clear-inbox/apply").map((c) => c.body);
      expect(bodies).toEqual([{ confirm: false }, { confirm: true }]);
    });
  });

  describe("预览入库与任务", () => {
    it("预览列出将处理与跳过的文件及原因、预计调用次数；选项改变后重新预览；开始后显示进度，结束弹结果摘要", async () => {
      api.on("POST", "/api/v1/ingest/plan", (c) => {
        const body = c.body as { skip_non_journal?: boolean; limit?: number };
        return {
          json: {
            files: [
              planFile("a.pdf"),
              planFile("b.pdf", { status: "skipped", reason: "already_ingested", detail: "已入库过" }),
              ...(body.skip_non_journal === false ? [planFile("book.pdf")] : []),
            ],
            llm_calls_estimate: body.skip_non_journal === false ? 4 : 2,
            sources: [],
          },
        };
      });
      api.on("POST", "/api/v1/ingest", { status: 202, json: { job_id: "j1" } });
      api.on("GET", "/api/v1/jobs/{job_id}", {
        json: { id: "j1", kind: "ingest", status: "running", params: {}, progress_done: 0, progress_total: 2, message: "", created_at: "2026-01-01T00:00:00" },
      });
      renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("button", { name: "预览入库" }));
      const dlg = await screen.findByRole("dialog");
      await within(dlg).findByText("将处理 1 个文件");
      expect(within(dlg).getByText("预计 LLM 调用约 2 次", { exact: false })).toBeTruthy();
      expect(within(dlg).getByText("b.pdf：已入库过")).toBeTruthy();
      expect(within(dlg).getByText("跳过 1 个")).toBeTruthy();

      await userEvent.click(within(dlg).getByLabelText("包含非学术文献"));
      await within(dlg).findByText("将处理 2 个文件");
      await userEvent.type(within(dlg).getByLabelText("本次最多"), "5");
      await waitFor(() => expect((api.calls("POST", "/api/v1/ingest/plan").at(-1)!.body as { limit?: number }).limit).toBe(5));

      await userEvent.click(within(dlg).getByRole("button", { name: "开始入库" }));
      await waitFor(() => expect(api.calls("POST", "/api/v1/ingest")).toHaveLength(1));
      expect(api.calls("POST", "/api/v1/ingest")[0]!.body).toEqual({ recursive: true, skip_non_journal: false, limit: 5 });
      await screen.findByRole("progressbar");
      await screen.findByText("已开始：入库");

      api.on("GET", "/api/v1/papers/{ck}", (c) => ({ json: paperDetail(c.params.ck!) }));
      act(() =>
        FakeEventSource.last().emit("status", {
          status: "succeeded",
          result: { ingested: [{ citekey: "smith2020", source: "a.pdf", path: "p", si: [], warnings: [] }], duplicates: [{}], review: ["r1", "r2"], errors: [] },
          error: null,
        }),
      );
      const summary = await screen.findByRole("dialog", { name: "入库结果" });
      expect(within(summary).getByText(/新入库 1 篇；重复 1；进审核 2；出错 0/)).toBeTruthy();
      // 点 citekey 打开阅读窗格并收起摘要
      await userEvent.click(within(summary).getByRole("button", { name: "smith2020" }));
      await waitFor(() => expect(where()).toBe("/ingest?open=smith2020"));
      expect(screen.queryByRole("dialog", { name: "入库结果" })).toBeNull();
      await screen.findByRole("heading", { name: "标题 smith2020" });
    });

    it("入库结果列出出错与跳过（各最多 20 条），多了链到任务详情", async () => {
      api.on("POST", "/api/v1/ingest/plan", { json: { files: [planFile("a.pdf")], llm_calls_estimate: 1, sources: [] } });
      api.on("POST", "/api/v1/ingest", { status: 202, json: { job_id: "j9" } });
      renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("button", { name: "预览入库" }));
      const dlg = await screen.findByRole("dialog");
      await userEvent.click(await within(dlg).findByRole("button", { name: "开始入库" }));
      await screen.findByRole("progressbar");
      const errors = Array.from({ length: 22 }, (_, i) => ({ source: `inbox/e${i}.pdf`, path: `x/e${i}.pdf`, code: "x", message: `坏了 ${i}` }));
      act(() =>
        FakeEventSource.last().emit("status", {
          status: "succeeded",
          result: { ingested: [], duplicates: [], review: [], errors, skipped: [{ source: "s.pdf", path: "s.pdf", reason: "dup", detail: "已入库过" }] },
          error: null,
        }),
      );
      const summary = await screen.findByRole("dialog", { name: "入库结果" });
      expect(within(summary).getByText("e0.pdf：坏了 0")).toBeTruthy();
      expect(within(summary).getByText("e19.pdf：坏了 19")).toBeTruthy();
      expect(within(summary).queryByText("e20.pdf：坏了 20")).toBeNull();
      expect(within(summary).getByText("s.pdf：已入库过")).toBeTruthy();
      expect(within(summary).getByText(/还有 2 条，见任务详情/)).toBeTruthy();
      expect(within(summary).getByRole("link", { name: "查看任务详情" }).getAttribute("href")).toBe("/jobs/j9");
    });

    it("跳过原因（无 detail）显示中文，未知原因回退原值", async () => {
      api.on("POST", "/api/v1/ingest/plan", {
        json: {
          files: [
            planFile("a.pdf"),
            planFile("d.pdf", { status: "processed", reason: "duplicate" }),
            planFile("n.pdf", { status: "skipped", reason: "weird_new" }),
          ],
          llm_calls_estimate: 1,
          sources: [],
        },
      });
      renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("button", { name: "预览入库" }));
      const dlg = await screen.findByRole("dialog");
      await within(dlg).findByText("d.pdf：库里已有（重复）");
      expect(within(dlg).getByText("n.pdf：weird_new")).toBeTruthy();
    });

    it("没有可处理文件时开始按钮禁用；预览失败显示服务端 message", async () => {
      api.on("POST", "/api/v1/ingest/plan", { json: { files: [planFile("x.pdf", { status: "skipped", reason: "dup" })], llm_calls_estimate: 0, sources: [] } });
      const first = renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("button", { name: "预览入库" }));
      const dlg = await screen.findByRole("dialog");
      await within(dlg).findByText("没有可处理的文件");
      expect((within(dlg).getByRole("button", { name: "开始入库" }) as HTMLButtonElement).disabled).toBe(true);
      first.unmount();

      api.on("POST", "/api/v1/ingest/plan", errorResponse(422, "invalid_argument", "limit 必须大于 0"));
      renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("button", { name: "预览入库" }));
      await screen.findByText("limit 必须大于 0");
    });

    it("开始入库被服务端拒绝（locked）时在对话框里显示消息", async () => {
      api.on("POST", "/api/v1/ingest/plan", { json: { files: [planFile("a.pdf")], llm_calls_estimate: 1, sources: [] } });
      api.on("POST", "/api/v1/ingest", errorResponse(423, "locked", "库正被其他任务占用"));
      renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("button", { name: "预览入库" }));
      const dlg = await screen.findByRole("dialog");
      await userEvent.click(await within(dlg).findByRole("button", { name: "开始入库" }));
      await within(dlg).findByText("库正被其他任务占用");
    });
  });

  describe("审核队列与详情", () => {
    const list = [review("r1", "duplicate", { match: "lee2019" }), review("r2", "metadata_missing", { current: { year: null, journal: "Nature" }, reason: "year" }), review("r3", "needs_ocr", { pages: 3, chars: 10 })];

    it("列出种类中文名、源文件名、摘要、时间；按 kind 筛选发 kind 参数", async () => {
      api.on("GET", "/api/v1/reviews", (c) => ({ json: c.query.kind ? list.filter((r) => r.kind === c.query.kind) : list }));
      renderWithProviders(ui, { route: "/ingest" });
      await screen.findByText("r1.pdf");
      const group = screen.getByRole("group", { name: "按种类筛选" });
      expect(within(group).getByRole("button", { name: "疑似重复" })).toBeTruthy();
      expect(screen.getByText("说明 r1")).toBeTruthy();
      expect(screen.getAllByText("2026-01-02 03:04").length).toBe(3);
      expect(api.calls("GET", "/api/v1/reviews")[0]!.query.status).toBe("open");
      await userEvent.click(within(group).getByRole("button", { name: "疑似扫描件" }));
      await waitFor(() => expect(api.calls("GET", "/api/v1/reviews").at(-1)!.query.kind).toBe("needs_ocr"));
      await waitFor(() => expect(screen.queryByText("r1.pdf")).toBeNull());
    });

    it("空队列显示空态", async () => {
      renderWithProviders(ui, { route: "/ingest" });
      await screen.findByText("没有待审核项");
    });

    it("点一项在右栏展开（不离开页面）；疑似重复并排显示新文件与库内已有，库内那篇可点开窗格", async () => {
      api.on("GET", "/api/v1/reviews", { json: list });
      api.on("GET", "/api/v1/reviews/{item_id}", (c) => ({
        json: detail(
          review("r1", "duplicate", {
            match: "lee2019",
            similarity: 0.93,
            new_doi: "10.1/new",
            match_doi: "10.1/old",
            resolved: { title: "新文件标题", journal: "Science", year: 2021, doi: "10.1/new" },
          }),
          ["skip", "ingest", "exclude"],
        ),
      }));
      api.on("GET", "/api/v1/papers/{ck}", (c) => ({ json: paperDetail(c.params.ck!, { title: "库内已有标题" }) }));
      renderWithProviders(ui, { route: "/ingest" });
      await userEvent.click(await screen.findByRole("link", { name: /r1\.pdf/ }));
      expect(where()).toBe("/ingest/review/r1");
      await screen.findByText("新文件标题");
      expect(screen.getByText("Science")).toBeTruthy();
      await screen.findAllByText("库内已有标题");
      expect(screen.getByText("0.93")).toBeTruthy();
      // 列表仍在右栏下方
      expect(screen.getByText("r2.pdf")).toBeTruthy();
      await userEvent.click(screen.getByRole("button", { name: "lee2019" }));
      await waitFor(() => expect(where()).toBe("/ingest/review/r1?open=lee2019"));
    });

    it("网页条目的元数据缺失可补标题（随预填的出处一起发）；非网页条目没有标题输入框", async () => {
      const web = review("w1", "metadata_missing", {
        reason: "title",
        current: { title: null, year: null, journal: "Example Docs" },
        source: { original_name: "page.html", path: "inbox/web/a.html", sha256: "s", web: { kind: "webpage", url: "https://docs.example.org/x" } },
      });
      api.on("GET", "/api/v1/reviews", { json: [web] });
      api.on("GET", "/api/v1/reviews/{item_id}", { json: detail(web, ["ingest", "skip", "exclude"]) });
      api.on("POST", "/api/v1/reviews/{item_id}/resolve", { json: { item: web, citekey: "2026-Web-Fictional", ledger_outcome: "ingested", warnings: [] } });
      const first = renderWithProviders(ui, { route: "/ingest/review/w1" });
      const section = await screen.findByRole("region", { name: "元数据缺失" });
      await userEvent.type(within(section).getByLabelText("标题"), "虚构网页标题");
      await userEvent.click(within(section).getByRole("button", { name: "入库" }));
      await waitFor(() => expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")).toHaveLength(1));
      expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")[0]!.body).toEqual({ action: "ingest", journal: "Example Docs", title: "虚构网页标题" });
      first.unmount();

      const pdf = review("p1", "metadata_missing", { reason: "year", current: { year: null, journal: "Nature" } });
      api.on("GET", "/api/v1/reviews", { json: [pdf] });
      api.on("GET", "/api/v1/reviews/{item_id}", { json: detail(pdf, ["ingest", "skip", "exclude"]) });
      renderWithProviders(ui, { route: "/ingest/review/p1" });
      const sec2 = await screen.findByRole("region", { name: "元数据缺失" });
      expect(within(sec2).queryByLabelText("标题")).toBeNull();
      expect(within(sec2).getByLabelText("年份")).toBeTruthy();
    });

    it("决定按钮取自服务端给的 actions；跳过后自动跳到下一条", async () => {
      api.on("GET", "/api/v1/reviews", { json: list });
      api.on("GET", "/api/v1/reviews/{item_id}", (c) => ({
        json: detail(list.find((r) => r.id === c.params.item_id)!, c.params.item_id === "r1" ? ["skip", "ingest", "exclude"] : ["skip", "keep", "exclude"]),
      }));
      api.on("POST", "/api/v1/reviews/{item_id}/resolve", (c) => ({ json: { item: list[0], citekey: null, ledger_outcome: "skipped", warnings: [] } }));
      renderWithProviders(ui, { route: "/ingest/review/r1" });
      const section = await screen.findByRole("region", { name: "疑似重复" });
      expect(within(section).getAllByRole("button").map((b) => b.textContent)).toEqual(
        expect.arrayContaining(["跳过（确认重复 / 丢弃）", "入库", "永不入库"]),
      );
      await userEvent.click(within(section).getByRole("button", { name: "跳过（确认重复 / 丢弃）" }));
      await waitFor(() => expect(where()).toBe("/ingest/review/r2"));
      expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")[0]!.body).toEqual({ action: "skip" });
      expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")[0]!.params.item_id).toBe("r1");
      await screen.findByRole("region", { name: "元数据缺失" });
    });

    it("元数据缺失：显示可填字段（预填当前值），入库带上填写的参数；入库后 toast 带 citekey 链接", async () => {
      api.on("GET", "/api/v1/reviews", { json: [list[1]] });
      api.on("GET", "/api/v1/reviews/{item_id}", { json: detail(list[1]!, ["ingest", "skip", "exclude"]) });
      api.on("GET", "/api/v1/papers/{ck}", (c) => ({ json: paperDetail(c.params.ck!) }));
      api.on("POST", "/api/v1/reviews/{item_id}/resolve", { json: { item: list[1], citekey: "new2022", ledger_outcome: "ingested", warnings: [] } });
      renderWithProviders(ui, { route: "/ingest/review/r2" });
      const section = await screen.findByRole("region", { name: "元数据缺失" });
      expect((within(section).getByLabelText("期刊") as HTMLInputElement).value).toBe("Nature");
      await userEvent.type(within(section).getByLabelText("年份"), "2022");
      await userEvent.type(within(section).getByLabelText("期刊缩写"), "Nat");
      await userEvent.click(within(section).getByRole("button", { name: "入库" }));
      await waitFor(() => expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")).toHaveLength(1));
      expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")[0]!.body).toEqual({
        action: "ingest",
        year: 2022,
        journal: "Nature",
        journal_abbr: "Nat",
      });
      const link = await screen.findByRole("button", { name: "new2022" });
      await userEvent.click(link);
      await waitFor(() => expect(where()).toContain("open=new2022"));
    });

    it("DOI 待核实：用这个 DOI 需要填 DOI，可点候选填入；SI 配对：bind 需要 citekey", async () => {
      const doi = review("d1", "doi_unverified", { extracted_doi: "10.1/aaa", found_doi: "10.1/bbb", extracted_crossref_title: "T-a", found_crossref_title: "T-b" });
      api.on("GET", "/api/v1/reviews", { json: [doi] });
      api.on("GET", "/api/v1/reviews/{item_id}", { json: detail(doi, ["use_doi", "no_doi", "skip", "exclude"]) });
      api.on("POST", "/api/v1/reviews/{item_id}/resolve", { json: { item: doi, citekey: "x", ledger_outcome: "ingested", warnings: [] } });
      renderWithProviders(ui, { route: "/ingest/review/d1" });
      const section = await screen.findByRole("region", { name: "DOI 待核实" });
      expect(within(section).getByText("T-a")).toBeTruthy();
      const input = within(section).getByLabelText("DOI") as HTMLInputElement;
      expect(input.value).toBe("10.1/bbb"); // 预填 Crossref 找到的
      await userEvent.click(within(section).getByRole("button", { name: "10.1/aaa" }));
      expect(input.value).toBe("10.1/aaa");
      await userEvent.clear(input);
      expect((within(section).getByRole("button", { name: "用这个 DOI 入库" }) as HTMLButtonElement).disabled).toBe(true);
      await userEvent.type(input, "10.1/zzz");
      await userEvent.click(within(section).getByRole("button", { name: "用这个 DOI 入库" }));
      await waitFor(() => expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")[0]?.body).toEqual({ action: "use_doi", doi: "10.1/zzz" }));
    });

    it("SI 配对：列出候选主论文与分数，点候选填入 citekey 后绑定", async () => {
      const si = review("s1", "si_pairing", { reason: "weak", candidates: [["lee2019", 0.61], ["wu2020", 0.5]] });
      api.on("GET", "/api/v1/reviews", { json: [si] });
      api.on("GET", "/api/v1/reviews/{item_id}", { json: detail(si, ["bind", "ingest_as_paper", "retry", "skip", "exclude"]) });
      api.on("POST", "/api/v1/reviews/{item_id}/resolve", { json: { item: si, citekey: null, ledger_outcome: "ingested", warnings: [] } });
      renderWithProviders(ui, { route: "/ingest/review/s1" });
      const section = await screen.findByRole("region", { name: "SI 配对" });
      expect(within(section).getByText("0.61")).toBeTruthy();
      const input = within(section).getByLabelText("citekey") as HTMLInputElement;
      expect(input.value).toBe("lee2019");
      await userEvent.click(within(section).getAllByRole("button", { name: "citekey" })[1]!);
      expect(input.value).toBe("wu2020");
      await userEvent.click(within(section).getByRole("button", { name: "绑定为 SI" }));
      await waitFor(() => expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")[0]?.body).toEqual({ action: "bind", citekey: "wu2020" }));
    });

    it("source_missing：显示服务端消息，条目保持打开（不跳走）", async () => {
      api.on("GET", "/api/v1/reviews", { json: list });
      api.on("GET", "/api/v1/reviews/{item_id}", { json: detail(list[0]!, ["skip", "ingest", "exclude"]) });
      api.on("POST", "/api/v1/reviews/{item_id}/resolve", errorResponse(404, "source_missing", "源文件不存在：inbox/r1.pdf"));
      renderWithProviders(ui, { route: "/ingest/review/r1" });
      const section = await screen.findByRole("region", { name: "疑似重复" });
      await userEvent.click(within(section).getByRole("button", { name: "入库" }));
      await within(section).findByText("源文件不存在：inbox/r1.pdf");
      expect(where()).toBe("/ingest/review/r1");
    });

    it("永不入库需要二次确认", async () => {
      api.on("GET", "/api/v1/reviews", { json: [list[2]] });
      api.on("GET", "/api/v1/reviews/{item_id}", { json: detail(list[2]!, ["skip", "keep", "exclude"]) });
      api.on("POST", "/api/v1/reviews/{item_id}/resolve", { json: { item: list[2], citekey: null, ledger_outcome: "excluded", warnings: [] } });
      renderWithProviders(ui, { route: "/ingest/review/r3" });
      const section = await screen.findByRole("region", { name: "疑似扫描件" });
      await userEvent.click(within(section).getByRole("button", { name: "永不入库" }));
      expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")).toHaveLength(0);
      const dlg = await screen.findByRole("dialog");
      await userEvent.click(within(dlg).getByRole("button", { name: "确认" }));
      await waitFor(() => expect(api.calls("POST", "/api/v1/reviews/{item_id}/resolve")[0]?.body).toEqual({ action: "exclude" }));
      // 队列里没有别的项了：回到 /ingest
      await waitFor(() => expect(where()).toBe("/ingest"));
    });

    it("找不到条目（404）显示提示", async () => {
      api.on("GET", "/api/v1/reviews/{item_id}", errorResponse(404, "review_not_found", "没有这个条目"));
      renderWithProviders(ui, { route: "/ingest/review/zzz" });
      await screen.findByText("找不到这个审核条目");
    });

    it("审核队列读取失败显示服务端 message", async () => {
      api.on("GET", "/api/v1/reviews", errorResponse(422, "invalid_argument", "kind 不合法"));
      renderWithProviders(ui, { route: "/ingest" });
      await screen.findByText("kind 不合法");
    });
  });

  it("断网：显示错误", async () => {
    api.networkDown = true;
    renderWithProviders(ui, { route: "/ingest" });
    await waitFor(() => expect(screen.getAllByRole("alert").length).toBeGreaterThan(0));
  });

});
