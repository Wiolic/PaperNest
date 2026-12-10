import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { parseUrlLines, UrlIngest } from "./UrlIngest";

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname + l.search}</div>;
}
const ui = (
  <>
    <UrlIngest />
    <Where />
  </>
);

const item = (index: number, over: Record<string, unknown> = {}) => ({
  index,
  url: `https://docs.example.org/p${index}`,
  route: "webpage",
  title: `虚构网页 ${index}`,
  site_name: "Example Docs",
  selectable: true,
  reason: null,
  ...over,
});
const plan = (items: unknown[], over: Record<string, unknown> = {}) => ({
  plan_id: "abc123abc123",
  created_at: "2026-12-10T10:00:00",
  expires_at: "2026-12-10T11:00:00",
  items,
  llm_calls: 2,
  warnings: [],
  ...over,
});

describe("parseUrlLines", () => {
  it("忽略空行，找出第一行格式不对的", () => {
    expect(parseUrlLines("https://a.org/x\n\n  http://b.org  \n")).toEqual({
      urls: ["https://a.org/x", "http://b.org"],
      badLine: null,
    });
    expect(parseUrlLines("https://a.org\nftp://b.org\nwww.c.org").badLine).toBe(2);
    expect(parseUrlLines("").urls).toEqual([]);
  });
});

describe("从网址入库", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  const type = async (text: string) => {
    const box = screen.getByLabelText("网址（每行一个）");
    await userEvent.clear(box);
    // userEvent.type 把 { 当特殊字符，网址里没有；换行用 {Enter}
    await userEvent.type(box, text.replace(/\n/g, "{Enter}"));
  };

  it("实时显示网址数；超过 20 个或格式不对时就地提示并禁用预览", async () => {
    renderWithProviders(ui, { route: "/ingest" });
    const preview = screen.getByRole("button", { name: "预览" }) as HTMLButtonElement;
    expect(preview.disabled).toBe(true);
    expect(screen.getByText("已填 0 个网址")).toBeTruthy();
    expect(screen.getByLabelText("网址（每行一个）").getAttribute("placeholder")).toContain("https://");

    await type("https://a.example.org/1\nwww.b.example.org");
    expect(screen.getByText("已填 2 个网址")).toBeTruthy();
    expect(screen.getByRole("alert").textContent).toBe("第 2 行不是有效网址（需以 http:// 或 https:// 开头）");
    expect(preview.disabled).toBe(true);

    const many = Array.from({ length: 21 }, (_, i) => `https://a.example.org/${i}`).join("\n");
    const box = screen.getByLabelText("网址（每行一个）") as HTMLTextAreaElement;
    await userEvent.clear(box);
    await userEvent.click(box);
    await userEvent.paste(many);
    expect(screen.getByRole("alert").textContent).toBe("一次最多 20 个网址，现在有 21 个");
    expect(preview.disabled).toBe(true);

    await userEvent.clear(box);
    await userEvent.paste("https://a.example.org/1");
    expect(preview.disabled).toBe(false);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("预览出计划表：徽标、原因、不可选行禁用，全选与计数；入库只带勾选的序号", async () => {
    api.on("POST", "/api/v1/ingest/urls/plan", {
      json: plan([
        item(0),
        item(1, { route: "pdf", title: null, url: "https://files.example.org/a.pdf", site_name: null }),
        item(2, { route: "too_short", selectable: false, reason: "正文过短，可能需要登录或页面靠脚本渲染" }),
        item(3, { route: "paper_landing", selectable: true, reason: "论文落地页，将加入想要的文献", title: "虚构论文" }),
        item(4, { route: "duplicate", selectable: false, reason: "已在库中", title: "旧网页" }),
        item(5, { route: "invalid", selectable: false, reason: "不是有效网址", url: "ftp://x" }),
        item(6, { route: "failed", selectable: false, reason: "抓取失败：HTTP 404" }),
      ]),
    });
    api.on("POST", "/api/v1/ingest/urls/apply", { status: 202, json: { job_id: "ju1" } });
    api.on("GET", "/api/v1/jobs/{job_id}", {
      json: { id: "ju1", kind: "ingest_url", status: "running", params: {}, progress_done: 0, progress_total: 3, message: "", created_at: "2026-12-10T10:00:00" },
    });
    renderWithProviders(ui, { route: "/ingest" });
    await type("https://docs.example.org/p0");
    await userEvent.click(screen.getByRole("button", { name: "预览" }));

    const table = await screen.findByRole("table");
    // 标题取不到时显示网址
    expect(within(table).getByText("https://files.example.org/a.pdf")).toBeTruthy();
    for (const label of ["网页", "PDF", "太短", "转待下载", "已在库", "网址无效", "失败"]) {
      expect(within(table).getAllByText(label).length).toBeGreaterThan(0);
    }
    expect(within(table).getByText("正文过短，可能需要登录或页面靠脚本渲染")).toBeTruthy();
    const box = (t: string) => within(table).getByRole("checkbox", { name: `选择：${t}` }) as HTMLInputElement;
    expect(box("旧网页").disabled).toBe(true);
    expect(box("虚构网页 0").checked).toBe(true);
    expect(box("虚构论文").checked).toBe(true);
    // 4 条可选：网页、PDF、落地页；预计 LLM 只算网页与 PDF
    expect(screen.getByText("已选 3 条 · 预计 LLM 调用 2 次")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "全不选" }));
    expect(screen.getByText("已选 0 条 · 预计 LLM 调用 0 次")).toBeTruthy();
    expect((screen.getByRole("button", { name: "入库" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "全选可入库" }));
    await userEvent.click(box("虚构论文"));
    expect(screen.getByText("已选 2 条 · 预计 LLM 调用 2 次")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "入库" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/ingest/urls/apply")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/ingest/urls/apply")[0]!.body).toEqual({
      plan_id: "abc123abc123",
      selected: [0, 1],
    });
    await screen.findByRole("progressbar");

    act(() =>
      FakeEventSource.last().emit("status", {
        status: "succeeded",
        result: {
          results: [
            { index: 0, url: "https://docs.example.org/p0", route: "webpage", outcome: "ingested", citekey: "2026-Web-Fictional-Guide" },
            { index: 1, url: "https://files.example.org/a.pdf", route: "pdf", outcome: "review", review_id: "r7", message: "元数据缺失" },
          ],
          llm_calls: 2,
          warnings: [],
        },
        error: null,
      }),
    );
    await screen.findByText("入库结果");
    expect(screen.getByText("已入库")).toBeTruthy();
    expect(screen.getByRole("button", { name: "2026-Web-Fictional-Guide" })).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "去审核" }));
    expect(screen.getByTestId("where").textContent).toBe("/ingest/review/r7");
  });

  it("预览中显示加载态；失败显示错误并可重试", async () => {
    let calls = 0;
    api.on("POST", "/api/v1/ingest/urls/plan", () => {
      calls += 1;
      return calls === 1 ? errorResponse(502, "external_service", "抓取服务暂时不可用") : { json: plan([item(0)]) };
    });
    renderWithProviders(ui, { route: "/ingest" });
    await type("https://docs.example.org/p0");
    await userEvent.click(screen.getByRole("button", { name: "预览" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("预览失败：抓取服务暂时不可用");
    // 输入还在，重试后出表
    expect((screen.getByLabelText("网址（每行一个）") as HTMLTextAreaElement).value).toBe("https://docs.example.org/p0");
    await userEvent.click(within(alert).getByRole("button", { name: "重试" }));
    await screen.findByRole("table");
  });

  it("计划过期时给出中文提示，计划表保留", async () => {
    api.on("POST", "/api/v1/ingest/urls/plan", { json: plan([item(0)]) });
    api.on("POST", "/api/v1/ingest/urls/apply", errorResponse(422, "invalid_argument", "计划已过期", { reason: "plan_expired" }));
    renderWithProviders(ui, { route: "/ingest" });
    await type("https://docs.example.org/p0");
    await userEvent.click(screen.getByRole("button", { name: "预览" }));
    await screen.findByRole("table");
    await userEvent.click(screen.getByRole("button", { name: "入库" }));
    await screen.findByText("计划已过期（超过 1 小时），请重新预览");
    expect(screen.getByRole("table")).toBeTruthy();
  });

  it("全部不可入库时提示并禁用入库", async () => {
    api.on("POST", "/api/v1/ingest/urls/plan", {
      json: plan([item(0, { route: "failed", selectable: false, reason: "抓取失败" })], { llm_calls: 0 }),
    });
    renderWithProviders(ui, { route: "/ingest" });
    await type("https://docs.example.org/p0");
    await userEvent.click(screen.getByRole("button", { name: "预览" }));
    await screen.findByText("没有可入库的条目。可修改网址后重新预览。");
    expect((screen.getByRole("button", { name: "入库" }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "全选可入库" }) as HTMLButtonElement).disabled).toBe(true);
  });
});
