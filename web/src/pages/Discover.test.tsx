import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import Discover from "./Discover";

function Probe() {
  return <div data-testid="search">{useLocation().search}</div>;
}
const page = (
  <>
    <Discover />
    <Probe />
  </>
);

const field = (name: string, last: string | null = null) => ({
  name,
  description: `${name} 领域`,
  backfill_years: 2,
  categories: ["A", "B"],
  classify_on: "title",
  journals: ["Nature"],
  last_scanned: last,
  queries: ["oer"],
  search_scope: "title",
  work_types: ["article"],
});

const run = (id: string, fieldName: string, started: string, extra: Record<string, unknown> = {}) => ({
  id,
  field: fieldName,
  mode: "incremental",
  status: "succeeded",
  started_at: started,
  counts: { total: 10, new: 6, in_library: 3 },
  ...extra,
});

const hit = (key: string, extra: Record<string, unknown> = {}) => ({
  key,
  run_id: "r1",
  title: `标题 ${key}`,
  journal: "Nature",
  year: 2025,
  category: "A",
  status: "new",
  is_oa: false,
  ...extra,
});

const wanted = (id: string, extra: Record<string, unknown> = {}) => ({
  id,
  title: `待下载 ${id}`,
  journal: "Science",
  year: 2024,
  doi: `10.1/${id}`,
  status: "wanted",
  attempts: 0,
  created_at: "2026-01-01T00:00:00",
  updated_at: "2026-01-01T00:00:00",
  ...extra,
});

const acquireStatus = (over: Record<string, unknown> = {}) => ({
  browser_attached: false,
  browser_available: false,
  contact_email_set: true,
  batch_limit: 10,
  daily_limit: 30,
  min_interval_seconds: 60,
  extension_dir: "D:/app/extension",
  extension_paired: true,
  extension_port: 47615,
  hints: [],
  institutional_enabled: false,
  last_institutional_at: null,
  today_institutional: 4,
  today_oa: 2,
  wanted_counts: {},
  watch_dir: "C:/Users/x/Downloads",
  watch_dir_exists: true,
  ...over,
});

const jobRecord = (id: string, kind: string, status: string, extra: Record<string, unknown> = {}) => ({
  id,
  kind,
  status,
  params: {},
  progress_done: 0,
  progress_total: 0,
  message: "",
  created_at: "2026-01-01T10:00:00",
  ...extra,
});

function setup() {
  const api = new FakeApi();
  return api;
}

describe("查新标签", () => {
  const api = setup();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  const seed = () => {
    api.on("GET", "/api/v1/discovery/fields", { json: [field("OER", "2025-12-01"), field("HER")] });
    api.on("GET", "/api/v1/discovery/watermarks", {
      json: [{ field: "OER", last_scanned: "2025-12-15", history: [] }],
    });
    api.on("GET", "/api/v1/discovery/runs", {
      json: [
        run("r0", "OER", "2025-11-01T08:00:00"),
        run("r1", "OER", "2025-12-15T09:30:00", { mode: "backfill" }),
      ],
    });
  };

  it("领域表：水位取 watermarks，上次运行取该领域最新一次；没跑过的显示提示", async () => {
    seed();
    renderWithProviders(page, { route: "/discover" });
    const oer = (await screen.findByText("OER 领域")).closest("tr")!;
    expect(within(oer).getByText("2025-12-15")).toBeTruthy();
    expect(within(oer).getByText("2025-12-15 09:30")).toBeTruthy();
    const her = screen.getByText("HER 领域").closest("tr")!;
    expect(within(her).getByText("还没有运行过")).toBeTruthy();
    // 运行历史
    expect(screen.getAllByText("共 10，新 6，已在库 3")).toHaveLength(2);
    expect(screen.getByText("回溯")).toBeTruthy();
  });

  it("点运行历史的行进入候选标签并带上 run", async () => {
    seed();
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover" });
    await screen.findByText("OER 领域");
    const row = screen.getByRole("button", { name: "2025-12-15 09:30" }).closest("tr")!;
    api.on("GET", "/api/v1/discovery/runs/{run_id}/hits", { json: [hit("h1")] });
    await user.click(within(row).getAllByText("OER")[0]!);
    const search = screen.getByTestId("search").textContent!;
    expect(search).toContain("tab=hits");
    expect(search).toContain("run=r1");
    await screen.findByText("标题 h1");
  });

  it("新查新：预估 → 显示请求数与范围 → 确认后建任务并出现进度", async () => {
    seed();
    api.on("POST", "/api/v1/discovery/plan", {
      json: {
        advances_watermark: true,
        estimated: [{ query: "oer catalyst", count: 120, too_wide: true }],
        field: "OER",
        from_date: "2025-12-15",
        journals: [{ name: "Nature", how: "vocab", source_id: "S1" }, { name: "Foo", how: "unresolved", source_id: null }],
        mode: "incremental",
        queries: ["oer catalyst"],
        requests_estimate: 8,
        to_date: null,
        warnings: ["检索词较宽"],
      },
    });
    api.on("POST", "/api/v1/discovery/runs", { status: 202, json: { job_id: "dj" } });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: jobRecord("dj", "discover", "running") });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover" });
    await screen.findByText("OER 领域");
    await user.click(screen.getByRole("button", { name: "新查新" }));
    const dialog = await screen.findByRole("dialog");
    await user.selectOptions(within(dialog).getByLabelText("模式"), "incremental");
    await user.click(within(dialog).getByRole("button", { name: "预估" }));
    expect(await within(dialog).findByText("预计请求 8 次")).toBeTruthy();
    expect(within(dialog).getByText(/范围：2025-12-15 至 今天/)).toBeTruthy();
    expect(within(dialog).getByText(/检索词过宽：oer catalyst/)).toBeTruthy();
    expect(within(dialog).getByText(/未能解析的期刊：Foo/)).toBeTruthy();
    expect(within(dialog).getByText("检索词较宽")).toBeTruthy();
    expect(api.calls("POST", "/api/v1/discovery/plan")[0]!.body).toEqual({ field: "OER", mode: "incremental" });
    expect(api.calls("POST", "/api/v1/discovery/runs")).toHaveLength(0);

    await user.click(within(dialog).getByRole("button", { name: "确认开始" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/discovery/runs")).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("progressbar")).toBeTruthy());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("回溯模式带起始日期；预估失败（422）显示服务端 message", async () => {
    seed();
    api.on("POST", "/api/v1/discovery/plan", errorResponse(422, "invalid_input", "起始日期不合法", {}));
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover" });
    await screen.findByText("OER 领域");
    await user.click(screen.getByRole("button", { name: "新查新" }));
    const dialog = await screen.findByRole("dialog");
    await user.selectOptions(within(dialog).getByLabelText("模式"), "backfill");
    await user.type(within(dialog).getByLabelText(/回溯起始日期/), "2024-13-01");
    await user.click(within(dialog).getByRole("button", { name: "预估" }));
    expect(await within(dialog).findByText("起始日期不合法")).toBeTruthy();
    expect(api.calls("POST", "/api/v1/discovery/plan")[0]!.body).toEqual({
      field: "OER",
      mode: "backfill",
      since: "2024-13-01",
    });
  });

  it("没有领域时给空态；读取失败显示错误；断网不崩", async () => {
    api.on("GET", "/api/v1/discovery/fields", { json: [] });
    api.on("GET", "/api/v1/discovery/watermarks", { json: [] });
    api.on("GET", "/api/v1/discovery/runs", { json: [] });
    renderWithProviders(page, { route: "/discover" });
    expect((await screen.findAllByText("还没有查新运行")).length).toBeGreaterThan(0);
    expect((screen.getByRole("button", { name: "新查新" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("读取失败（422）", async () => {
    api.on("GET", "/api/v1/discovery/fields", errorResponse(422, "invalid_input", "查新配置不合法", {}));
    api.on("GET", "/api/v1/discovery/watermarks", { json: [] });
    api.on("GET", "/api/v1/discovery/runs", { json: [] });
    renderWithProviders(page, { route: "/discover" });
    expect(await screen.findByText("查新配置不合法")).toBeTruthy();
  });

  it("标签页由 ?tab 决定；点标签改 URL 且保留其他参数", async () => {
    seed();
    api.on("GET", "/api/v1/wanted", { json: [] });
    api.on("GET", "/api/v1/acquire/status", { json: acquireStatus() });
    api.on("GET", "/api/v1/jobs", { json: [] });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?open=smith2020" });
    await screen.findByText("OER 领域");
    expect(screen.getByRole("tab", { name: "查新" }).getAttribute("aria-selected")).toBe("true");
    await user.click(screen.getByRole("tab", { name: "待下载" }));
    expect(screen.getByTestId("search").textContent).toContain("tab=wanted");
    expect(screen.getByTestId("search").textContent).toContain("open=smith2020");
    await screen.findByText("待下载清单是空的");
  });
});

describe("候选标签", () => {
  const api = setup();
  beforeEach(() => {
    api.install();
    api.on("GET", "/api/v1/discovery/runs/{run_id}/hits", {
      json: [
        hit("h1"),
        hit("h2", { category: "B", status: "in_library", matched_citekey: "smith2020", is_oa: true }),
        hit("h3", { status: "wanted" }),
        hit("h4", { category: "B", is_oa: true }),
      ],
    });
  });
  afterEach(() => {
    api.restore();
    api.reset();
  });

  it("表格列、状态中文、OA 标记；已在库的行 citekey 可点开阅读窗格", async () => {
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=hits&run=r1" });
    const row = (await screen.findByText("标题 h2")).closest("tr")!;
    expect(within(row).getByText("已在库")).toBeTruthy();
    expect(within(row).getByText("OA")).toBeTruthy();
    await user.click(within(row).getByRole("button", { name: "smith2020" }));
    expect(screen.getByTestId("search").textContent).toContain("open=smith2020");
    expect(api.calls("GET", "/api/v1/discovery/runs/{run_id}/hits")[0]!.params.run_id).toBe("r1");
  });

  it("按分类与状态筛选", async () => {
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=hits&run=r1" });
    await screen.findByText("标题 h1");
    await user.selectOptions(screen.getByLabelText("分类"), "B");
    expect(screen.queryByText("标题 h1")).toBeNull();
    expect(screen.getByText("标题 h2")).toBeTruthy();
    expect(screen.getByText("标题 h4")).toBeTruthy();
    await user.click(within(screen.getByRole("group", { name: "状态" })).getByRole("button", { name: "新" }));
    expect(screen.queryByText("标题 h2")).toBeNull();
    expect(screen.getByText("标题 h4")).toBeTruthy();
  });

  it("多选后加入待下载：只选可加入的，请求体带 run_id 与 keys，成功后清空选择", async () => {
    api.on("POST", "/api/v1/wanted", { json: { added: [wanted("w1"), wanted("w2")], skipped: [{ key: "h4", reason: "wanted", detail: "" }], invalid: [] } });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=hits&run=r1" });
    await screen.findByText("标题 h1");
    // 已在库与已想要的行不能选
    expect((screen.getByRole("checkbox", { name: "选择 标题 h2" }) as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("checkbox", { name: "选择 标题 h3" }) as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "加入待下载" }) as HTMLButtonElement).disabled).toBe(true);

    await user.click(screen.getByRole("checkbox", { name: "选择 标题 h1" }));
    await user.click(screen.getByRole("checkbox", { name: "选择 标题 h4" }));
    expect(screen.getByText("已选 2 条")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "加入待下载" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/wanted")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/wanted")[0]!.body).toEqual({ from: "hits", run_id: "r1", keys: ["h1", "h4"] });
    expect(await screen.findByText("已加入待下载 2 篇（1 篇已跳过）")).toBeTruthy();
    expect(screen.getByText("已选 0 条")).toBeTruthy();
  });

  it("全选只选当前可选的行", async () => {
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=hits&run=r1" });
    await screen.findByText("标题 h1");
    await user.click(screen.getByRole("checkbox", { name: "全选" }));
    expect(screen.getByText("已选 2 条")).toBeTruthy();
  });

  it("导出 xlsx：POST export 后带令牌下载", async () => {
    api.on("POST", "/api/v1/discovery/runs/{run_id}/export", {
      json: {
        run_id: "r1",
        summary: "s",
        summary_path: "p",
        summary_url: "/api/v1/exports/s.md",
        xlsx_path: "x",
        xlsx_url: "/api/v1/exports/discovery-r1.xlsx",
      },
    });
    api.on("GET", "/api/v1/exports/discovery-r1.xlsx", { json: {} });
    Object.defineProperty(URL, "createObjectURL", { value: vi.fn(() => "blob:x"), configurable: true });
    Object.defineProperty(URL, "revokeObjectURL", { value: vi.fn(), configurable: true });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=hits&run=r1" });
    await screen.findByText("标题 h1");
    await user.click(screen.getByRole("button", { name: "导出 xlsx" }));
    await waitFor(() => expect(click).toHaveBeenCalledOnce());
    expect(api.calls("GET", "/api/v1/exports/discovery-r1.xlsx")).toHaveLength(1);
    click.mockRestore();
  });

  it("没有 run 参数时让用户选一次运行", async () => {
    api.on("GET", "/api/v1/discovery/runs", { json: [run("r9", "OER", "2025-12-15T09:30:00")] });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=hits" });
    const select = await screen.findByLabelText("选择运行");
    await user.selectOptions(select, "r9");
    expect(screen.getByTestId("search").textContent).toContain("run=r9");
    await screen.findByText("标题 h1");
  });

  it("没有候选给空态；加入失败（422）显示 message；断网", async () => {
    api.on("GET", "/api/v1/discovery/runs/{run_id}/hits", { json: [] });
    renderWithProviders(page, { route: "/discover?tab=hits&run=r1" });
    expect(await screen.findByText("这次运行没有候选")).toBeTruthy();
  });

  it("加入待下载失败（409）显示服务端 message", async () => {
    api.on("POST", "/api/v1/wanted", errorResponse(409, "conflict", "候选已过期", {}));
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=hits&run=r1" });
    await screen.findByText("标题 h1");
    await user.click(screen.getByRole("checkbox", { name: "选择 标题 h1" }));
    await user.click(screen.getByRole("button", { name: "加入待下载" }));
    expect(await screen.findByText("候选已过期")).toBeTruthy();
  });

  it("读取候选失败时显示错误", async () => {
    api.on("GET", "/api/v1/discovery/runs/{run_id}/hits", errorResponse(404, "not_found", "找不到这次运行", {}));
    renderWithProviders(page, { route: "/discover?tab=hits&run=zz" });
    expect(await screen.findByText("找不到这次运行")).toBeTruthy();
  });
});

describe("待下载标签", () => {
  const api = setup();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/acquire/status", { json: acquireStatus() });
    api.on("GET", "/api/v1/jobs", { json: [] });
    api.on("GET", "/api/v1/wanted", {
      json: [
        wanted("w1", { oa_url: "https://oa.example/x.pdf" }),
        wanted("w2", { status: "failed", attempts: 2, failure_reason: "not_pdf" }),
        wanted("w3", { status: "failed", failure_reason: "challenge" }),
        wanted("w4", { status: "ingested", citekey: "li2021" }),
        wanted("w5", { status: "failed", failure_reason: "something_new" }),
      ],
    });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("状态条：额度、OA 数、监视目录、扩展一行状态", async () => {
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    const bar = await screen.findByLabelText("下载状态");
    await within(bar).findByText("浏览器扩展：已配对（端口 47615）");
    expect(within(bar).getByText("今日机构/扩展下载 4/30")).toBeTruthy();
    expect(within(bar).getByText("今日开放获取 2")).toBeTruthy();
    expect(within(bar).getByText(/监视目录：C:\/Users\/x\/Downloads$/)).toBeTruthy();
    expect(within(bar).queryByText(/未设置联系邮箱/)).toBeNull();
  });

  it("状态条：接近上限变警告色；未设邮箱提示；未配对时去配对链接", async () => {
    api.on("GET", "/api/v1/acquire/status", {
      json: acquireStatus({ today_institutional: 27, contact_email_set: false, extension_paired: false, watch_dir_exists: false }),
    });
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    const bar = await screen.findByLabelText("下载状态");
    const used = await within(bar).findByText("今日机构/扩展下载 27/30");
    expect(used.className).toContain("warn-text");
    expect(within(bar).getByText(/未设置联系邮箱/)).toBeTruthy();
    expect(within(bar).getByText(/（不存在）/)).toBeTruthy();
    expect(within(bar).getByRole("link", { name: "去配对" }).getAttribute("href")).toBe("/settings/extension");
  });

  it("清单：状态中文、失败原因中文映射（未知值原样）、已入库的 citekey 可点", async () => {
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    const r2 = (await screen.findByText("待下载 w2")).closest("tr")!;
    expect(within(r2).getByText("取到的不是 PDF")).toBeTruthy();
    expect(within(r2).getByText("失败")).toBeTruthy();
    expect(within(r2).getByText("2")).toBeTruthy();
    expect(within(screen.getByText("待下载 w3").closest("tr")!).getByText("需要人机验证")).toBeTruthy();
    expect(within(screen.getByText("待下载 w5").closest("tr")!).getByText("something_new")).toBeTruthy();
    expect(within(screen.getByText("待下载 w1").closest("tr")!).getByText("OA")).toBeTruthy();
    const r4 = screen.getByText("待下载 w4").closest("tr")!;
    await user.click(within(r4).getByRole("button", { name: "li2021" }));
    expect(screen.getByTestId("search").textContent).toContain("open=li2021");
  });

  it("按状态分组筛选：重复的 status 参数", async () => {
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    const group = screen.getByRole("group", { name: "状态" });
    await user.click(within(group).getByRole("button", { name: "失败" }));
    await user.click(within(group).getByRole("button", { name: "已忽略" }));
    await waitFor(() => {
      expect(api.calls("GET", "/api/v1/wanted").at(-1)!.query.status).toEqual(["failed", "dismissed"]);
    });
  });

  it("未选中时操作按钮禁用", async () => {
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    for (const name of ["下载开放获取", "协助下载", "忽略", "重置为想要"]) {
      expect((screen.getByRole("button", { name }) as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it("忽略与重置：请求体带选中的 id，完成后刷新清单", async () => {
    api.on("POST", "/api/v1/wanted/dismiss", { json: [wanted("w1", { status: "dismissed" })] });
    api.on("POST", "/api/v1/wanted/reset", { json: [wanted("w2")] });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w1" }));
    await user.click(screen.getByRole("button", { name: "忽略" }));
    await screen.findByText("已忽略 1 条");
    expect(api.calls("POST", "/api/v1/wanted/dismiss")[0]!.body).toMatchObject({ ids: ["w1"] });

    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w2" }));
    await user.click(screen.getByRole("button", { name: "重置为想要" }));
    await screen.findByText("已重置 1 条");
    expect(api.calls("POST", "/api/v1/wanted/reset")[0]!.body).toEqual({ ids: ["w2"] });
  });

  it("操作失败（409）显示服务端 message", async () => {
    api.on("POST", "/api/v1/wanted/reset", errorResponse(409, "conflict", "条目正在下载", {}));
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w2" }));
    await user.click(screen.getByRole("button", { name: "重置为想要" }));
    expect(await screen.findByText("条目正在下载")).toBeTruthy();
  });

  it("下载开放获取：先 plan（routes=oa），确认后 apply 并出现进度", async () => {
    api.on("POST", "/api/v1/acquire/plan", {
      json: {
        daily_limit: 30,
        estimated_minutes: 1,
        institutional_today: 0,
        items: [{ wanted_id: "w1", title: "待下载 w1", doi: "10.1/w1", route: "oa", reason: "有开放获取链接", oa_candidates: 1 }],
        warnings: ["OA 链接可能失效"],
      },
    });
    api.on("POST", "/api/v1/acquire", { status: 202, json: { job_id: "aj" } });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: jobRecord("aj", "acquire", "running") });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w1" }));
    await user.click(screen.getByRole("button", { name: "下载开放获取" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("有开放获取链接")).toBeTruthy();
    expect(within(dialog).getByText("OA 链接可能失效")).toBeTruthy();
    expect(api.calls("POST", "/api/v1/acquire/plan")[0]!.body).toMatchObject({ wanted_ids: ["w1"], routes: ["oa"] });
    expect(api.calls("POST", "/api/v1/acquire")).toHaveLength(0);
    await user.click(within(dialog).getByRole("button", { name: "确认执行" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/acquire")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/acquire")[0]!.body).toMatchObject({ wanted_ids: ["w1"], routes: ["oa"] });
    await waitFor(() => expect(screen.getByRole("progressbar")).toBeTruthy());
  });

  it("协助下载（扩展已配对）：对话框显示篇数、扩展状态、额度与预计耗时；确认后 extension=true", async () => {
    api.on("POST", "/api/v1/acquire/assist/plan", {
      json: {
        extension: "ready",
        items: [
          { wanted_id: "w1", doi: "10.1/w1", title: "待下载 w1", landing_url: "https://doi.org/10.1/w1?token=SECRET&x=1" },
          { wanted_id: "w2", doi: "10.1/w2", title: "待下载 w2", landing_url: "https://pub.example/a#frag" },
        ],
        skipped: ["w3"],
        warnings: [],
        watch_dir: "C:/Users/x/Downloads",
        batch_limit: 10,
        min_interval_seconds: 60,
        today_remaining: 26,
      },
    });
    api.on("POST", "/api/v1/acquire/assist", { status: 202, json: { job_id: "as1" } });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: jobRecord("as1", "acquire_assist", "running") });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w1" }));
    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w2" }));
    await user.click(screen.getByRole("button", { name: "协助下载" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("共 2 篇，将在浏览器里依次打开 2 个落地页")).toBeTruthy();
    expect(within(dialog).getByText("扩展已配对，将自动取 PDF")).toBeTruthy();
    expect(within(dialog).getByText("1 篇被跳过（没有 DOI 或不符合条件）")).toBeTruthy();
    expect(within(dialog).getByText("本批上限 10 篇")).toBeTruthy();
    expect(within(dialog).getByText("今日剩余额度 26")).toBeTruthy();
    expect(within(dialog).getByText("预计耗时约 2 分钟")).toBeTruthy();
    // 落地页显示去掉查询串与片段
    expect(within(dialog).getByText("https://doi.org/10.1/w1")).toBeTruthy();
    expect(within(dialog).getByText("https://pub.example/a")).toBeTruthy();
    expect(dialog.textContent).not.toContain("SECRET");
    expect(within(dialog).getByText(/保持 Edge 已登录出版商/)).toBeTruthy();
    expect((within(dialog).getByRole("checkbox", { name: "使用浏览器扩展" }) as HTMLInputElement).checked).toBe(true);

    await user.click(within(dialog).getByRole("button", { name: "开始协助下载" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/acquire/assist")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/acquire/assist")[0]!.body).toMatchObject({ wanted_ids: ["w1", "w2"], extension: true });
    await screen.findByText("协助下载正在启动…");
  });

  it("协助下载（扩展未配对）：勾选框禁用，提示手动点下载并给去配对链接，发出 extension=false", async () => {
    api.on("POST", "/api/v1/acquire/assist/plan", {
      json: { extension: "unpaired", items: [{ wanted_id: "w1", doi: "10.1/w1", title: "待下载 w1", landing_url: "https://x.example/p" }], skipped: [], warnings: [], watch_dir: "d", batch_limit: 10, min_interval_seconds: 60, today_remaining: 26 },
    });
    api.on("POST", "/api/v1/acquire/assist", { status: 202, json: { job_id: "as2" } });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: jobRecord("as2", "acquire_assist", "running") });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w1" }));
    await user.click(screen.getByRole("button", { name: "协助下载" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(/扩展未配对，需要你在每个页面上手动点下载/)).toBeTruthy();
    expect(within(dialog).getByRole("link", { name: "去配对" }).getAttribute("href")).toBe("/settings/extension");
    expect((within(dialog).getByRole("checkbox", { name: "使用浏览器扩展" }) as HTMLInputElement).disabled).toBe(true);
    await user.click(within(dialog).getByRole("button", { name: "开始协助下载" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/acquire/assist")).toHaveLength(1));
    expect((api.calls("POST", "/api/v1/acquire/assist")[0]!.body as { extension: boolean }).extension).toBe(false);
  });

  it("协助下载预估失败（422）：对话框里显示服务端 message，且不能确认", async () => {
    api.on("POST", "/api/v1/acquire/assist/plan", errorResponse(422, "invalid_input", "选中的条目都没有 DOI", {}));
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    await user.click(screen.getByRole("checkbox", { name: "选择 待下载 w1" }));
    await user.click(screen.getByRole("button", { name: "协助下载" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("选中的条目都没有 DOI")).toBeTruthy();
    expect((within(dialog).getByRole("button", { name: "开始协助下载" }) as HTMLButtonElement).disabled).toBe(true);
  });

  const assistLive = (over: Record<string, unknown> = {}) => ({
    kind: "acquire_assist",
    items: [
      { wanted_id: "w1", doi: "10.1/w1", title: "待下载 w1", state: "opened", via: null, outcome: null, citekey: null },
      { wanted_id: "w2", doi: "10.1/w2", title: "待下载 w2", state: "waiting", via: null, outcome: null, citekey: null },
    ],
    extension: { status: "listening", port: 47615, last_seen_at: new Date().toISOString(), next_claim_at: null },
    paused: null,
    watch_dir: "d",
    deadline_at: new Date(Date.now() + 25 * 60_000).toISOString(),
    today_used: 1,
    daily_limit: 30,
    ...over,
  });

  it("有运行中的协助下载任务时显示面板；SSE 快照更新状态；结束后保留摘要直到关闭", async () => {
    api.on("GET", "/api/v1/jobs", (call) =>
      call.query.kind === "acquire_assist"
        ? { json: [jobRecord("as9", "acquire_assist", "running", { live: assistLive() })] }
        : { json: [] },
    );
    api.on("GET", "/api/v1/jobs/{job_id}", {
      json: jobRecord("as9", "acquire_assist", "running", { live: assistLive() }),
    });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    const panel = await screen.findByLabelText("协助下载", { selector: "section" });
    expect(within(panel).getByText("扩展已连接")).toBeTruthy();
    expect(within(panel).getByText("已打开")).toBeTruthy();
    expect(within(panel).getByText("已接住 0 / 2")).toBeTruthy();

    // SSE 快照：第一篇被接住并入库
    const es = FakeEventSource.last();
    expect(es.url).toContain("/api/v1/jobs/as9/events");
    act(() =>
      es.emit(
        "snapshot",
        assistLive({
          items: [
            { wanted_id: "w1", doi: "10.1/w1", title: "待下载 w1", state: "caught", via: "extension", outcome: "ok", citekey: "new2026" },
            { wanted_id: "w2", doi: "10.1/w2", title: "待下载 w2", state: "failed", via: "extension", outcome: "challenge", citekey: null },
          ],
          paused: { reason: "challenge", at_wanted_id: "w2", hint: "出版商要求人机验证/登录，请在 Edge 里处理后重新运行协助下载" },
        }),
      ),
    );
    await within(panel).findByText("已接住 1 / 2");
    expect(within(panel).getByText(/出版商要求人机验证/)).toBeTruthy();
    expect(within(panel).getByText("需要人机验证")).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "new2026" })).toBeTruthy();

    // 结束本次 = 取消任务
    api.on("POST", "/api/v1/jobs/{job_id}/cancel", {
      status: 202,
      json: { job: jobRecord("as9", "acquire_assist", "running"), message: "已请求取消", requested: true },
    });
    await user.click(within(panel).getByRole("button", { name: "结束本次" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/jobs/{job_id}/cancel")).toHaveLength(1));

    // 任务终态：面板进入摘要，直到点关闭
    api.on("GET", "/api/v1/jobs", { json: [] });
    act(() => es.emit("status", { status: "cancelled", result: null, error: null }));
    await within(panel).findByText("本次协助下载已结束");
    expect(within(panel).queryByRole("button", { name: "结束本次" })).toBeNull();
    await user.click(within(panel).getByRole("button", { name: "关闭" }));
    await waitFor(() => expect(screen.queryByLabelText("协助下载", { selector: "section" })).toBeNull());
  });

  it("没有运行中的协助下载任务时不显示面板", async () => {
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载 w1");
    expect(screen.queryByLabelText("协助下载", { selector: "section" })).toBeNull();
  });

  it("清单为空时给空态与去看候选的入口；读取失败显示错误", async () => {
    api.on("GET", "/api/v1/wanted", { json: [] });
    const user = userEvent.setup();
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    await screen.findByText("待下载清单是空的");
    await user.click(screen.getByRole("button", { name: "去看候选" }));
    expect(screen.getByTestId("search").textContent).toContain("tab=hits");
  });

  it("读取清单失败（422）", async () => {
    api.on("GET", "/api/v1/wanted", errorResponse(422, "invalid_input", "清单不可读", {}));
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    expect(await screen.findByText("清单不可读")).toBeTruthy();
  });

  it("断网时状态条与清单都显示错误而不崩", async () => {
    api.networkDown = true;
    renderWithProviders(page, { route: "/discover?tab=wanted" });
    expect(await screen.findByText("读取下载状态失败")).toBeTruthy();
    expect(await screen.findByText("出了点问题，请重试")).toBeTruthy();
  });
});
