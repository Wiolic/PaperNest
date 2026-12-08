import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ReadingPane } from "../components/ReadingPane";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { emptyFacets, paperDetail, paperRow, searchResult } from "../test/paperFixtures";
import Library from "./Library";

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname + l.search}</div>;
}
const ui = (
  <>
    <Library />
    <ReadingPane />
    <Where />
  </>
);
const where = () => screen.getByTestId("where").textContent;
const lastList = (api: FakeApi) => api.calls("GET", "/api/v1/papers").at(-1)!;

describe("文献库页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/papers/facets", {
      json: {
        ...emptyFacets,
        tags: [
          { value: "光伏", count: 5 },
          { value: "催化", count: 2 },
        ],
        journals: [{ value: "Nature", count: 7 }],
        types: [{ value: "experimental", count: 3 }],
      },
    });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("加载态；按 URL 的 page 请求对应偏移，计数文案来自 total 与 library_total", async () => {
    api.on("GET", "/api/v1/papers", () => ({ json: searchResult([paperRow("a2020")], 120, 130) }));
    renderWithProviders(ui, { route: "/library?page=3" });
    expect(screen.getByText("加载中…")).toBeTruthy();
    await screen.findByText("共 120 篇符合条件（库内 130 篇）");
    const q = lastList(api).query;
    expect(q.offset).toBe("100");
    expect(q.limit).toBe("50");
    expect(screen.getByText("第 3 / 3 页")).toBeTruthy();
  });

  it("计数随筛选后的 total 变化", async () => {
    api.on("GET", "/api/v1/papers", (c) =>
      c.query.top_only ? { json: searchResult([paperRow("a2020")], 4, 130) } : { json: searchResult([paperRow("a2020")], 130, 130) },
    );
    renderWithProviders(ui, { route: "/library" });
    await screen.findByText("共 130 篇符合条件（库内 130 篇）");
    await userEvent.click(screen.getByLabelText("仅顶刊"));
    await screen.findByText("共 4 篇符合条件（库内 130 篇）");
    expect(where()).toBe("/library?top_only=1");
  });

  it("关键词 300ms 防抖后才写入 URL 并请求；含正文、标签、全部命中走对应参数", async () => {
    api.on("GET", "/api/v1/papers", { json: searchResult([paperRow("a2020")]) });
    renderWithProviders(ui, { route: "/library?page=2" });
    await screen.findByText(/共 1 篇符合条件/);
    const before = api.calls("GET", "/api/v1/papers").length;
    fireEvent.change(screen.getByRole("searchbox", { name: "关键词搜索" }), { target: { value: "p" } });
    fireEvent.change(screen.getByRole("searchbox", { name: "关键词搜索" }), { target: { value: "perov" } });
    // 输入后立刻检查：停顿前不发请求
    expect(api.calls("GET", "/api/v1/papers").length).toBe(before);
    await waitFor(() => expect(lastList(api).query.text).toBe("perov"));
    expect(where()).toBe("/library?q=perov"); // 改筛选回到第 1 页

    await userEvent.click(screen.getByLabelText("含正文"));
    await waitFor(() => expect(lastList(api).query.fulltext).toBe("true"));

    await userEvent.click(await screen.findByRole("button", { name: "光伏（5）" }));
    await waitFor(() => expect(lastList(api).query.tag).toBe("光伏"));
    await userEvent.click(screen.getByRole("button", { name: "催化（2）" }));
    await waitFor(() => expect(lastList(api).query.tag).toEqual(["光伏", "催化"]));
    await userEvent.click(screen.getByLabelText("全部命中"));
    await waitFor(() => {
      expect(lastList(api).query.tag_all).toEqual(["光伏", "催化"]);
      expect(lastList(api).query.tag).toBeUndefined();
    });
    // facets 与列表用同一组筛选参数
    expect(api.calls("GET", "/api/v1/papers/facets").at(-1)!.query.tag_all).toEqual(["光伏", "催化"]);
  });

  it("年份、类型、状态、有 PDF、排序都写进 URL 并随请求发出", async () => {
    api.on("GET", "/api/v1/papers", { json: searchResult([paperRow("a2020")]) });
    renderWithProviders(ui, { route: "/library" });
    await screen.findByText(/共 1 篇符合条件/);
    const from = screen.getByLabelText("起始年份");
    await userEvent.type(from, "2018{Enter}");
    await userEvent.selectOptions(screen.getByLabelText(/类型/), "experimental");
    await userEvent.selectOptions(screen.getByLabelText(/状态/), "read");
    await userEvent.click(screen.getByLabelText("有 PDF"));
    await userEvent.selectOptions(screen.getByLabelText(/排序/), "title");
    await waitFor(() => {
      const q = lastList(api).query;
      expect(q.year_from).toBe("2018");
      expect(q.type).toBe("experimental");
      expect(q.status).toBe("read");
      expect(q.has_pdf).toBe("true");
      expect(q.sort).toBe("title");
    });
    expect(new URLSearchParams(where()!.split("?")[1]).get("year_from")).toBe("2018");
  });

  it("卡片：缺期刊/年份文案、无 PDF 时按钮禁用且显示无PDF、PDF 按钮调用 open", async () => {
    api.on("GET", "/api/v1/papers", {
      json: searchResult([
        paperRow("full2020", { tags: ["光伏"], keywords: ["钙钛矿", "稳定性"] }),
        paperRow("nojournal", { journal: null }),
        paperRow("noyear", { year: null, has_pdf: false }),
      ]),
    });
    api.on("POST", "/api/v1/papers/{ck}/open", { json: { opened: "full2020.pdf" } });
    renderWithProviders(ui, { route: "/library" });
    await screen.findByText("Nature · 2020 · full2020");
    expect(screen.getByText("期刊未知 · 2020 · nojournal")).toBeTruthy();
    expect(screen.getByText("Nature · 年份未知 · noyear")).toBeTruthy();
    expect(screen.getByText("钙钛矿，稳定性")).toBeTruthy();
    const noPdf = screen.getByRole("button", { name: "无PDF" }) as HTMLButtonElement;
    expect(noPdf.disabled).toBe(true);
    const pdfButtons = screen.getAllByRole("button", { name: "PDF" });
    expect(pdfButtons).toHaveLength(2);
    await userEvent.click(pdfButtons[0]!);
    await waitFor(() => expect(api.calls("POST", "/api/v1/papers/{ck}/open")).toHaveLength(1));
    const call = api.calls("POST", "/api/v1/papers/{ck}/open")[0]!;
    expect(call.params.ck).toBe("full2020");
    expect(call.body).toEqual({ which: "pdf" });
  });

  it("PDF 打不开（404 source_missing）只弹 toast", async () => {
    api.on("GET", "/api/v1/papers", { json: searchResult([paperRow("a2020")]) });
    api.on("POST", "/api/v1/papers/{ck}/open", errorResponse(404, "source_missing", "这篇没有 PDF 文件"));
    renderWithProviders(ui, { route: "/library" });
    await userEvent.click(await screen.findByRole("button", { name: "PDF" }));
    await screen.findByText("这篇没有 PDF 文件");
  });

  it("第 3 页开关阅读窗格：page 仍为 3，列表不重新加载成别的页", async () => {
    api.on("GET", "/api/v1/papers", { json: searchResult([paperRow("a2020")], 150, 150) });
    api.on("GET", "/api/v1/papers/{ck}", (c) => ({ json: paperDetail(c.params.ck!) }));
    renderWithProviders(ui, { route: "/library?page=3" });
    await userEvent.click(await screen.findByRole("button", { name: "笔记" }));
    expect(where()).toBe("/library?page=3&open=a2020");
    await screen.findByRole("heading", { name: "标题 a2020" });
    await userEvent.click(screen.getByRole("button", { name: "关闭" }));
    expect(where()).toBe("/library?page=3");
    expect(screen.queryByRole("complementary")).toBeNull();
    // 列表组件没有卸载：卡片一直在
    expect(screen.getByText("Nature · 2020 · a2020")).toBeTruthy();
    for (const c of api.calls("GET", "/api/v1/papers")) expect(c.query.offset).toBe("100");
  });

  it("当前页超出总页数时退到最后一页", async () => {
    api.on("GET", "/api/v1/papers", (c) =>
      c.query.offset === "100"
        ? { json: searchResult([], 100, 100) }
        : { json: searchResult([paperRow("a2020")], 100, 100) },
    );
    renderWithProviders(ui, { route: "/library?page=3" });
    await waitFor(() => expect(where()).toBe("/library?page=2"));
    await screen.findByText("Nature · 2020 · a2020");
  });

  it("在窗格里删除后只失效数据：停留在当前页；超出总页数才退到最后一页", async () => {
    let total = 101; // 3 页，第 3 页只有 1 条
    api.on("GET", "/api/v1/papers", (c) => ({
      json: searchResult(Number(c.query.offset) >= total ? [] : [paperRow("last")], total, total),
    }));
    api.on("GET", "/api/v1/papers/{ck}", (c) => ({ json: paperDetail(c.params.ck!) }));
    api.on("POST", "/api/v1/maintenance/delete/plan", {
      json: { citekeys: ["last"], items: [], needs_confirmation: false, related_edits: [], topic_refs: {} },
    });
    api.on("POST", "/api/v1/maintenance/delete/apply", () => {
      total = 100; // 删掉第 3 页唯一一条
      return { json: { deleted: ["last"], performance_rows_moved: 0, related_edited: [], topic_refs: {} } };
    });
    renderWithProviders(ui, { route: "/library?page=3&open=last" });
    await userEvent.click(await screen.findByRole("button", { name: "更多" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "删除" }));
    const dlg = await screen.findByRole("dialog");
    await within(dlg).findByText(/回收区/);
    await userEvent.click(within(dlg).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(where()).toBe("/library?page=2"));
    await screen.findByText("共 100 篇符合条件（库内 100 篇）");
  });

  it("上一页/下一页/页码跳转", async () => {
    api.on("GET", "/api/v1/papers", { json: searchResult([paperRow("a2020")], 120, 120) });
    renderWithProviders(ui, { route: "/library" });
    await screen.findByText("第 1 / 3 页");
    expect((screen.getByRole("button", { name: "上一页" }) as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByRole("button", { name: "下一页" }));
    await screen.findByText("第 2 / 3 页");
    expect(where()).toBe("/library?page=2");
    await userEvent.type(screen.getByLabelText("跳到页码"), "3{Enter}");
    await screen.findByText("第 3 / 3 页");
  });

  it("空库显示去入库；筛选无结果显示清除筛选", async () => {
    api.on("GET", "/api/v1/papers", { json: searchResult([], 0, 0) });
    const first = renderWithProviders(ui, { route: "/library" });
    await screen.findByText("文献库还是空的");
    expect(screen.getByRole("link", { name: "去入库" }).getAttribute("href")).toBe("/ingest");
    first.unmount();

    api.on("GET", "/api/v1/papers", { json: searchResult([], 0, 9) });
    renderWithProviders(ui, { route: "/library?top_only=1" });
    await screen.findByText("没有符合条件的文献");
    await userEvent.click(screen.getAllByRole("button", { name: "清除筛选" }).at(-1)!);
    await waitFor(() => expect(where()).toBe("/library"));
  });

  it("错误态：422 显示服务端 message；断网显示错误", async () => {
    api.on("GET", "/api/v1/papers", errorResponse(422, "invalid_argument", "筛选条件不合法"));
    const first = renderWithProviders(ui, { route: "/library" });
    const alert = await within(first.container).findByRole("alert");
    expect(alert.textContent).toContain("筛选条件不合法");
    first.unmount();

    api.reset();
    api.networkDown = true;
    renderWithProviders(ui, { route: "/library" });
    await screen.findByRole("alert");
  });
});
