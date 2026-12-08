import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import Overview from "./Overview";

const paper = (citekey: string) => ({
  citekey,
  title: `标题 ${citekey}`,
  journal: "Nature",
  year: 2020,
  added: "2026-01-01T00:00:00",
  authors: [],
  characterization: [],
  characterization_unmapped: [],
  doi: null,
  entry_type: "article",
  has_pdf: true,
  is_top_journal: false,
  issue: null,
  keywords: [],
  methods: "",
  pages: null,
  rating: null,
  related: [],
  si_count: 0,
  status: "read",
  system: "",
  tags: [],
  type: null,
  volume: null,
});

const overview = (over: Record<string, unknown> = {}) => ({
  library: { format_version: 1, name: "测试库", papers: 12, root: "x", vocab: {} },
  papers_total: 12,
  papers_with_pdf: 9,
  inbox_files: 3,
  reviews_open: 2,
  keywords_total: 40,
  recent: [paper("smith2020")],
  wanted_counts: { wanted: 5, failed: 1 },
  jobs_running: 0,
  llm_key_set: true,
  usage_7d: [
    { tier: "fast", model: "m1", calls: 3, prompt_tokens: 100, completion_tokens: 50 },
    { tier: "fast", model: "m2", calls: 1, prompt_tokens: 10, completion_tokens: 10 },
  ],
  ...over,
});

const job = (id: string, status = "running") => ({
  id,
  kind: "ingest",
  status,
  params: {},
  progress_done: 0,
  progress_total: 0,
  message: "",
  created_at: "2026-01-01T00:00:00",
});

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname + l.search}</div>;
}
const ui = (
  <>
    <Routes>
      <Route path="/" element={<Overview />} />
      <Route path="*" element={null} />
    </Routes>
    <Where />
  </>
);

describe("总览页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/jobs", { json: [] });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("加载态", () => {
    api.on("GET", "/api/v1/overview", () => ({ json: overview() }));
    renderWithProviders(ui);
    expect(screen.getByText("加载中…")).toBeTruthy();
  });

  it("数字卡片、链接、最近新增、用量", async () => {
    api.on("GET", "/api/v1/overview", { json: overview() });
    renderWithProviders(ui);
    const lib = await screen.findByRole("link", { name: /文献.*12/ });
    expect(lib.getAttribute("href")).toBe("/library");
    expect(screen.getByText("其中 9 篇有 PDF")).toBeTruthy();
    expect(screen.getByRole("link", { name: /关键词.*40/ }).getAttribute("href")).toBe("/settings/vocab");
    expect(screen.getByRole("link", { name: /待下载.*5/ }).getAttribute("href")).toBe("/discover");
    expect(screen.getByRole("link", { name: /inbox 待处理.*3/ }).getAttribute("href")).toBe("/ingest");
    expect(screen.getByRole("link", { name: /待审核.*2/ }).getAttribute("href")).toBe("/ingest");
    expect(screen.getByText("标题 smith2020")).toBeTruthy();
    expect(screen.getByText("Nature · 2020 · smith2020")).toBeTruthy();
    // 精简卡片：只有"笔记"按钮，点开走 useOpenPaper（只改 open 参数）
    await userEvent.click(screen.getByRole("button", { name: "笔记" }));
    expect(screen.getByTestId("where").textContent).toBe("/?open=smith2020");
    expect(screen.queryByRole("button", { name: "PDF" })).toBeNull();
    expect(screen.getByText(/fast 4 次 \/ 170 token/)).toBeTruthy();
    expect(screen.queryByText(/未设置 LLM 密钥/)).toBeNull();
  });

  it("未设密钥显示提示条与设置链接", async () => {
    api.on("GET", "/api/v1/overview", { json: overview({ llm_key_set: false }) });
    renderWithProviders(ui);
    await screen.findByText(/未设置 LLM 密钥，入库与引文献不可用/);
    expect(screen.getByRole("link", { name: "去设置" }).getAttribute("href")).toBe("/settings/key");
  });

  it("预览入库：inbox 为空时禁用，否则打开预览对话框（与 /ingest 同一流程）", async () => {
    api.on("POST", "/api/v1/ingest/plan", {
      json: {
        files: [{ name: "a.pdf", path: "inbox/a.pdf", role: "main", status: "pending", sha256: "x", detail: "", reason: "" }],
        llm_calls_estimate: 2,
        sources: [],
      },
    });
    api.on("GET", "/api/v1/overview", { json: overview({ inbox_files: 0 }) });
    const first = renderWithProviders(ui);
    const btn = await screen.findByRole("button", { name: "预览入库" });
    expect((btn as HTMLButtonElement).disabled).toBe(true);
    expect(btn.className).not.toContain("primary");
    first.unmount();

    api.on("GET", "/api/v1/overview", { json: overview() });
    renderWithProviders(ui);
    expect((await screen.findByRole("button", { name: "预览入库" })).className).toContain("primary");
    await userEvent.click(await screen.findByRole("button", { name: "预览入库" }));
    await screen.findByText("将处理 1 个文件");
    expect(screen.getByTestId("where").textContent).toBe("/");
  });

  it("空库显示空态", async () => {
    api.on("GET", "/api/v1/overview", { json: overview({ recent: [], papers_total: 0, usage_7d: [] }) });
    renderWithProviders(ui);
    await screen.findByText("还没有文献，先把 PDF 拖进来吧");
    expect(screen.getByText(/近 7 天没有 LLM 调用/)).toBeTruthy();
  });

  it("运行中任务至多 3 个，多出显示还有 N 个", async () => {
    api.on("GET", "/api/v1/overview", { json: overview() });
    const jobs = ["a", "b", "c", "d", "e"].map((i) => job(i));
    api.on("GET", "/api/v1/jobs", { json: jobs });
    api.on("GET", "/api/v1/jobs/{job_id}", (c) => ({ json: job(c.params.job_id!) }));
    renderWithProviders(ui);
    await screen.findByText("还有 2 个");
    await waitFor(() => expect(screen.getAllByRole("progressbar")).toHaveLength(3));
    expect(api.calls("GET", "/api/v1/jobs")[0]!.query.status).toEqual(["running", "queued"]);
  });

  it("错误态：显示服务端 message", async () => {
    api.on("GET", "/api/v1/overview", errorResponse(409, "locked", "库正被占用"));
    const r = renderWithProviders(ui);
    const alert = await within(r.container).findByRole("alert");
    expect(alert.textContent).toContain("库正被占用");
  });

  it("网络断开显示错误", async () => {
    api.networkDown = true;
    renderWithProviders(ui);
    await screen.findByRole("alert");
  });
});
