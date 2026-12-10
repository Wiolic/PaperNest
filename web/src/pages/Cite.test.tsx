import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { storeWordDoc } from "../lib/word";
import Cite from "./Cite";

function Probe() {
  return <div data-testid="search">{useLocation().search}</div>;
}
const page = (
  <>
    <Cite />
    <Probe />
  </>
);

const cite = {
  claims: [
    {
      text: "铱基催化剂在酸性介质中更稳定。",
      needs_citation: true,
      reason_if_not: null,
      keywords: ["iridium", "acid"],
      skipped_candidates: 2,
      judged: [
        {
          citekey: "smith2020",
          title: "Iridium stability",
          journal: "Nature Catalysis",
          year: 2020,
          verdict: "support",
          reason: "直接给出了稳定性数据",
          contradicts_clause: null,
        },
        {
          citekey: "li2021",
          title: "Ru dissolution",
          journal: null,
          year: null,
          verdict: "contradict",
          reason: "结论相反",
          contradicts_clause: "更稳定",
        },
      ],
    },
    { text: "这是一句过渡。", needs_citation: false, reason_if_not: "过渡句", keywords: [], judged: [] },
  ],
  llm_calls: 3,
};

const job = (id: string, status: string, extra: Record<string, unknown> = {}) => ({
  id,
  kind: "cite",
  status,
  params: { text: "铱基催化剂的稳定性" },
  progress_done: 0,
  progress_total: 0,
  message: "",
  created_at: "2026-01-01T10:00:00",
  ...extra,
});

describe("引文献页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/jobs", { json: [] });
    api.on("GET", "/api/v1/papers/facets", { json: { journals: [], status: [], tags: [{ value: "OER", count: 3 }], types: [], years: [] } });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("没有历史任务时显示空态；贴正文开始后发 confirm=false 并显示结果", async () => {
    api.on("POST", "/api/v1/cite", { status: 202, json: { job_id: "j1" } });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("j1", "succeeded", { result: cite }) });
    const user = userEvent.setup();
    renderWithProviders(page);
    await screen.findByText("还没有引文献任务");

    await user.type(screen.getByLabelText(/把要找引用的正文/), "铱基催化剂在酸性介质中更稳定。");
    await user.type(screen.getByLabelText(/^关键词（可选/), "iridium, acid");
    await user.click(screen.getByRole("button", { name: "开始" }));

    const result = await screen.findByTestId("cite-result");
    const call = api.calls("POST", "/api/v1/cite")[0]!;
    expect(call.body).toMatchObject({
      text: "铱基催化剂在酸性介质中更稳定。",
      mode: "sentence",
      keywords: ["iridium", "acid"],
      max_candidates: 30,
      confirm: false,
    });
    // 逐论点渲染：判断中文、理由、无需引用说明
    expect(within(result).getByText("论点 1")).toBeTruthy();
    expect(within(result).getByText("支持")).toBeTruthy();
    expect(within(result).getByText("矛盾")).toBeTruthy();
    expect(within(result).getByText("直接给出了稳定性数据")).toBeTruthy();
    expect(within(result).getByText("矛盾分句：更稳定")).toBeTruthy();
    expect(within(result).getByText("无需引用：过渡句")).toBeTruthy();
    expect(within(result).getByText("另有 2 篇候选超过上限，未送判")).toBeTruthy();
    expect(within(result).getByText("Ru dissolution").parentElement!.textContent).toContain("期刊未知 · 年份未知");
  });

  it("citekey 可点开阅读窗格；复制 [[citekey]] 与整块 Markdown", async () => {
    api.on("POST", "/api/v1/cite", { status: 202, json: { job_id: "j1" } });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("j1", "succeeded", { result: cite }) });
    const user = userEvent.setup();
    renderWithProviders(page);
    await user.type(screen.getByLabelText(/把要找引用的正文/), "x");
    await user.click(screen.getByRole("button", { name: "开始" }));
    await screen.findByTestId("cite-result");

    await user.click(screen.getByRole("button", { name: "smith2020" }));
    expect(screen.getByTestId("search").textContent).toBe("?open=smith2020");

    await user.click(screen.getByRole("button", { name: "复制 [[citekey]] smith2020" }));
    expect(await navigator.clipboard.readText()).toBe("[[smith2020]]");

    await user.click(screen.getAllByRole("button", { name: "复制为 Markdown" })[0]!);
    const md = await navigator.clipboard.readText();
    expect(md).toContain("**论点 1**：铱基催化剂在酸性介质中更稳定。");
    expect(md).toContain("- [[smith2020]] Iridium stability（Nature Catalysis · 2020）【支持】直接给出了稳定性数据");
    expect(md).toContain("[[li2021]]");
  });

  it("409 confirmation_required：对话框显示预计调用次数，确认后带 confirm=true 重发并进入进度", async () => {
    let n = 0;
    api.on("POST", "/api/v1/cite", () => {
      n += 1;
      return n === 1
        ? errorResponse(409, "confirmation_required", "预计最多调用 LLM 25 次", { estimated_calls: 25, threshold: 20 })
        : { status: 202, json: { job_id: "j2" } };
    });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: job("j2", "running") });
    const user = userEvent.setup();
    renderWithProviders(page);
    await user.type(screen.getByLabelText(/把要找引用的正文/), "很长的一段");
    await user.click(screen.getByRole("button", { name: "开始" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText(/预计最多调用 LLM 25 次/)).toBeTruthy();
    expect(api.calls("POST", "/api/v1/cite")).toHaveLength(1);

    await user.click(within(dialog).getByRole("button", { name: "确认并开始" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/cite")).toHaveLength(2));
    expect((api.calls("POST", "/api/v1/cite")[1]!.body as { confirm: boolean }).confirm).toBe(true);
    await waitFor(() => expect(screen.getByRole("progressbar")).toBeTruthy());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("取消确认不会发第二次请求", async () => {
    api.on("POST", "/api/v1/cite", errorResponse(409, "confirmation_required", "太多", { estimated_calls: 30 }));
    const user = userEvent.setup();
    renderWithProviders(page);
    await user.type(screen.getByLabelText(/把要找引用的正文/), "段落");
    await user.click(screen.getByRole("button", { name: "开始" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "取消" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.calls("POST", "/api/v1/cite")).toHaveLength(1);
  });

  it("422 显示服务端 message；正文为空不发请求", async () => {
    api.on("POST", "/api/v1/cite", errorResponse(422, "invalid_input", "标题正则不合法", {}));
    const user = userEvent.setup();
    renderWithProviders(page);
    await user.click(screen.getByRole("button", { name: "开始" }));
    expect(await screen.findByText("请先贴入要找引用的正文")).toBeTruthy();
    expect(api.calls("POST", "/api/v1/cite")).toHaveLength(0);

    await user.type(screen.getByLabelText(/把要找引用的正文/), "x");
    await user.click(screen.getByRole("button", { name: "开始" }));
    expect(await screen.findByText("标题正则不合法")).toBeTruthy();
  });

  it("最近的引文献任务至多 5 条，点击回看结果", async () => {
    api.on("GET", "/api/v1/jobs", (call) => {
      expect(call.query.kind).toBe("cite");
      return {
        json: ["a", "b", "c", "d", "e", "f"].map((id) => job(id, "succeeded", { result: cite, params: { text: `文本${id}` } })),
      };
    });
    api.on("GET", "/api/v1/jobs/{job_id}", (call) => ({ json: job(call.params.job_id!, "succeeded", { result: cite }) }));
    const user = userEvent.setup();
    renderWithProviders(page);
    await screen.findByText("文本a");
    expect(screen.queryByText("文本f")).toBeNull();
    await user.click(screen.getAllByRole("button", { name: "查看" })[1]!);
    await screen.findByTestId("cite-result");
    expect(api.calls("GET", "/api/v1/jobs/{job_id}")[0]!.params.job_id).toBe("b");
  });

  it("失败的任务显示服务端错误；断网时不崩", async () => {
    api.on("POST", "/api/v1/cite", { status: 202, json: { job_id: "jf" } });
    api.on("GET", "/api/v1/jobs/{job_id}", {
      json: job("jf", "failed", { error: { code: "llm_error", message: "LLM 调用失败", details: {} } }),
    });
    const user = userEvent.setup();
    renderWithProviders(page);
    await user.type(screen.getByLabelText(/把要找引用的正文/), "x");
    await user.click(screen.getByRole("button", { name: "开始" }));
    expect(await screen.findByText("LLM 调用失败")).toBeTruthy();

    api.networkDown = true;
    await user.click(screen.getByRole("button", { name: "开始" }));
    expect(await screen.findByText("出了点问题，请重试")).toBeTruthy();
  });
});

describe("引文献页：插入到 Word", () => {
  const api = new FakeApi();
  const done = (id: string) => ({
    id,
    kind: "cite",
    status: "succeeded",
    params: { text: "x" },
    progress_done: 0,
    progress_total: 0,
    message: "",
    created_at: "2026-01-01T10:00:00",
    result: cite,
  });
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/jobs", { json: [] });
    api.on("GET", "/api/v1/papers/facets", { json: { journals: [], status: [], tags: [], types: [], years: [] } });
    api.on("POST", "/api/v1/cite", { status: 202, json: { job_id: "j1" } });
    api.on("GET", "/api/v1/jobs/{job_id}", { json: done("j1") });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  const run = async () => {
    const user = userEvent.setup();
    renderWithProviders(page);
    await user.type(screen.getByLabelText(/把要找引用的正文/), "铱基催化剂在酸性介质中更稳定。");
    await user.click(screen.getByRole("button", { name: "开始" }));
    await screen.findByTestId("cite-result");
    return user;
  };

  it("Word 未运行（状态非 200）时不显示按钮", async () => {
    api.on("GET", "/api/v1/word/status", errorResponse(409, "word_unavailable", "x", { reason: "not_running" }));
    await run();
    await waitFor(() => expect(api.calls("GET", "/api/v1/word/status").length).toBeGreaterThan(0));
    expect(screen.queryByRole("button", { name: /插入到 Word/ })).toBeNull();
  });

  it("Word 在运行时每条结果有按钮；点击插入到所记住的文档并弹 toast", async () => {
    storeWordDoc("d2");
    const d = (key: string) => ({ key, name: key, path: null, saved: true, active: key === "d1", read_only: false, protected: false });
    api.on("GET", "/api/v1/word/status", { json: { documents: [d("d1"), d("d2")] } });
    api.on("POST", "/api/v1/word/insert", {
      json: { cite_id: "c", merged: false, rendered_text: "[3]", refresh: { changed: 0, citations: 1, document: "d2", references: 1, style: "s" } },
    });
    const user = await run();
    expect(screen.getAllByRole("button", { name: /插入到 Word/ })).toHaveLength(2);
    await user.click(screen.getByRole("button", { name: "插入到 Word smith2020" }));
    await screen.findByText("已插入 [3]，参考文献已更新");
    expect(api.calls("POST", "/api/v1/word/insert")[0]!.body).toEqual({
      doc: "d2",
      citekeys: ["smith2020"],
      merge_adjacent: true,
    });
  });
});
