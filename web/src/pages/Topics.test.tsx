import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import Topics from "./Topics";

const topic = (slug: string, extra: Record<string, unknown> = {}) => ({
  slug,
  path: `topics/${slug}.md`,
  citekeys: 12,
  missing: 0,
  size: 100,
  modified: "2026-01-02T08:30:00",
  has_draft: true,
  has_docx: false,
  ...extra,
});

const digest = {
  selection: { top_journals: false, tags: ["OER"] },
  papers: [
    { citekey: "smith2020", title: "Iridium stability", journal: "Nature Catalysis", year: 2020 },
    { citekey: "li2021", title: "Ru dissolution", journal: null, year: null },
  ],
  duplicates: [{ a: "smith2020", b: "li2021", similarity: 0.93 }],
  warnings: ["有 1 篇缺少关键词"],
};

describe("综述列表页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/papers/facets", { json: { journals: [], status: [], tags: [{ value: "OER", count: 3 }], types: [], years: [] } });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  it("列出主题：篇数、找不到数、更新时间与产物标记，链接到编辑页", async () => {
    api.on("GET", "/api/v1/topics", { json: [topic("oer", { missing: 2 }), topic("her", { has_docx: true })] });
    renderWithProviders(<Topics />);
    const link = await screen.findByRole("link", { name: "oer" });
    expect(link.getAttribute("href")).toBe("/topics/oer");
    const row = link.closest("tr")!;
    expect(within(row).getByText("2")).toBeTruthy();
    expect(within(row).getByText("2026-01-02 08:30")).toBeTruthy();
    expect(within(row).getByText("草稿")).toBeTruthy();
  });

  it("空列表显示空态与新建入口；读取失败显示服务端 message", async () => {
    api.on("GET", "/api/v1/topics", { json: [] });
    renderWithProviders(<Topics />);
    expect(await screen.findByText("还没有综述主题")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "新建主题" }).length).toBeGreaterThan(0);
  });

  it("读取失败（422）", async () => {
    api.on("GET", "/api/v1/topics", errorResponse(422, "invalid_input", "主题目录不可读", {}));
    renderWithProviders(<Topics />);
    expect(await screen.findByText("主题目录不可读")).toBeTruthy();
  });

  it("断网时显示通用错误", async () => {
    api.networkDown = true;
    renderWithProviders(<Topics />);
    expect(await screen.findByText("出了点问题，请重试")).toBeTruthy();
  });

  it("新建并起草：先 digest 预览，确认后才发 draft 任务并显示进度", async () => {
    api.on("GET", "/api/v1/topics", { json: [] });
    api.on("POST", "/api/v1/topics/digest", { json: digest });
    api.on("POST", "/api/v1/topics/{name}/draft", { status: 202, json: { job_id: "d1" } });
    api.on("GET", "/api/v1/jobs/{job_id}", {
      json: {
        id: "d1",
        kind: "topic_draft",
        status: "running",
        params: {},
        created_at: "2026-01-01T00:00:00",
      },
    });
    const user = userEvent.setup();
    renderWithProviders(<Topics />);
    await screen.findByText("还没有综述主题");
    await user.click(screen.getAllByRole("button", { name: "新建主题" })[0]!);

    await user.type(screen.getByLabelText("主题名"), "oer-review");
    await user.type(screen.getByLabelText(/^标签/), "OER");
    await user.click(screen.getByRole("checkbox", { name: "让 LLM 起草" }));
    await user.click(screen.getByRole("button", { name: "预览命中篇目" }));

    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("共命中 2 篇")).toBeTruthy();
    expect(within(dialog).getByText(/smith2020 ≈ li2021/)).toBeTruthy();
    expect(within(dialog).getByText("有 1 篇缺少关键词")).toBeTruthy();
    expect(api.calls("POST", "/api/v1/topics/digest")[0]!.body).toMatchObject({ tags: ["OER"], top_journals: false });
    expect(api.calls("POST", "/api/v1/topics/{name}/draft")).toHaveLength(0);

    await user.click(within(dialog).getByRole("button", { name: "开始起草" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/topics/{name}/draft")).toHaveLength(1));
    const draft = api.calls("POST", "/api/v1/topics/{name}/draft")[0]!;
    expect(draft.params.name).toBe("oer-review");
    expect(draft.body).toMatchObject({ selection: { tags: ["OER"] } });
    await screen.findByText("正在起草：oer-review");
    expect(screen.getByRole("progressbar")).toBeTruthy();
  });

  it("不勾起草：只预览，不发 draft", async () => {
    api.on("GET", "/api/v1/topics", { json: [] });
    api.on("POST", "/api/v1/topics/digest", { json: digest });
    const user = userEvent.setup();
    renderWithProviders(<Topics />);
    await screen.findByText("还没有综述主题");
    await user.click(screen.getAllByRole("button", { name: "新建主题" })[0]!);
    await user.type(screen.getByLabelText("主题名"), "t");
    await user.type(screen.getByLabelText(/^关键词正则/), "oxygen");
    await user.click(screen.getByRole("button", { name: "预览命中篇目" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("共命中 2 篇");
    expect(within(dialog).getByText(/只预览命中的篇目/)).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "知道了" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(api.calls("POST", "/api/v1/topics/{name}/draft")).toHaveLength(0);
  });

  it("缺名字或缺筛选时只提示，不发请求；服务端判主题名不合法（422）显示在对话框里", async () => {
    api.on("GET", "/api/v1/topics", { json: [] });
    api.on("POST", "/api/v1/topics/digest", { json: digest });
    api.on("POST", "/api/v1/topics/{name}/draft", errorResponse(422, "invalid_input", "主题名不合法：../x", {}));
    const user = userEvent.setup();
    renderWithProviders(<Topics />);
    await screen.findByText("还没有综述主题");
    await user.click(screen.getAllByRole("button", { name: "新建主题" })[0]!);
    await user.click(screen.getByRole("button", { name: "预览命中篇目" }));
    expect(await screen.findByText("请填写主题名")).toBeTruthy();
    await user.type(screen.getByLabelText("主题名"), "../x");
    await user.click(screen.getByRole("button", { name: "预览命中篇目" }));
    expect(await screen.findByText("标签与关键词正则至少填一个")).toBeTruthy();
    expect(api.calls("POST", "/api/v1/topics/digest")).toHaveLength(0);

    await user.type(screen.getByLabelText(/^标签/), "OER");
    await user.click(screen.getByRole("checkbox", { name: "让 LLM 起草" }));
    await user.click(screen.getByRole("button", { name: "预览命中篇目" }));
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText("共命中 2 篇");
    await user.click(within(dialog).getByRole("button", { name: "开始起草" }));
    expect(await within(dialog).findByText("主题名不合法：../x")).toBeTruthy();
  });
});
