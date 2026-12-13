import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { WORD_DOC_STORAGE_KEY } from "../lib/word";
import { errorResponse, FakeApi, FakeEventSource, renderWithProviders } from "../test/fakeApi";
import { paperRow, searchResult } from "../test/paperFixtures";
import Word from "./Word";

const doc = (key: string, over: Record<string, unknown> = {}) => ({
  key,
  name: `${key}.docx`,
  path: `C:/docs/${key}.docx`,
  saved: true,
  active: false,
  read_only: false,
  protected: false,
  ...over,
});

const docStatus = (over: Record<string, unknown> = {}) => ({
  document: doc("d1", { active: true }),
  style: "american-chemical-society",
  citations: 5,
  references: 4,
  unknown: [],
  missing: [],
  other_story_citations: 0,
  bibliographies: 1,
  track_revisions: false,
  legacy_citemap: false,
  warnings: [],
  ...over,
});

const refresh = { changed: 0, citations: 5, document: "d1", references: 4, style: "american-chemical-society" };

const styles = [
  { id: "american-chemical-society", name: "ACS", kind: "csl", builtin: true, available: true, error: null },
  { id: "nature", name: "Nature", kind: "csl", builtin: true, available: true, error: null },
];

const suggestion = (sid: string, over: Record<string, unknown> = {}) => ({
  sid,
  para_index: 0,
  sentence: `句子 ${sid} 说明某个现象。`,
  anchor: "说明某个现象",
  claim: "论点",
  needs_citation: true,
  reason_if_not: null,
  located: true,
  already_cited: false,
  support: [
    { citekey: `${sid}a`, title: `A ${sid}`, journal: null, year: 2020, verdict: "support", reason: "支持" },
    { citekey: `${sid}b`, title: `B ${sid}`, journal: null, year: 2021, verdict: "support", reason: "也支持" },
  ],
  contradict: [],
  default_keys: [`${sid}a`],
  ...over,
});

const job = (id: string, result: unknown) => ({
  id,
  kind: "word_autocite",
  status: "succeeded",
  params: {},
  progress_done: 1,
  progress_total: 1,
  message: "",
  created_at: "2026-01-01T10:00:00",
  result,
});

describe("Word 页", () => {
  const api = new FakeApi();
  beforeEach(() => {
    api.install();
    FakeEventSource.install();
    api.on("GET", "/api/v1/word/styles", { json: styles });
    api.on("GET", "/api/v1/papers/facets", {
      json: { journals: [], status: [], tags: [], types: [], years: [] },
    });
    api.on("GET", "/api/v1/jobs", { json: [] });
  });
  afterEach(() => {
    api.restore();
    api.reset();
    FakeEventSource.reset();
  });

  const connect = (docs = [doc("d1", { active: true })], status = docStatus()) => {
    api.on("GET", "/api/v1/word/status", { json: { documents: docs } });
    api.on("GET", "/api/v1/word/document", { json: status });
  };

  it("Word 未运行：显示对应文案与重新检测，其余卡片置灰；点重新检测会再取状态", async () => {
    api.on(
      "GET",
      "/api/v1/word/status",
      errorResponse(409, "word_unavailable", "没有运行", { reason: "not_running" }),
    );
    const user = userEvent.setup();
    const { container } = renderWithProviders(<Word />);
    await screen.findByText("没有检测到正在运行的 Word，请先打开要编辑的文档");
    expect(container.querySelector<HTMLFieldSetElement>("fieldset.word-rest")!.disabled).toBe(true);
    expect((screen.getByRole("button", { name: "插入到光标处" }) as HTMLButtonElement).disabled).toBe(true);
    const before = api.calls("GET", "/api/v1/word/status").length;
    await user.click(screen.getByRole("button", { name: "重新检测" }));
    await waitFor(() => expect(api.calls("GET", "/api/v1/word/status").length).toBeGreaterThan(before));
    expect(api.calls("GET", "/api/v1/word/document")).toHaveLength(0);
  });

  it("非 Windows（501）显示不支持文案", async () => {
    api.on("GET", "/api/v1/word/status", errorResponse(501, "not_supported", "x"));
    renderWithProviders(<Word />);
    await screen.findByText(/当前系统不支持连接 Word/);
  });

  it("多文档下拉：默认活动文档，换文档后记住所选 并带 doc 取状态", async () => {
    connect([doc("d1"), doc("d2", { active: true, saved: false })]);
    const user = userEvent.setup();
    renderWithProviders(<Word />);
    const select = (await screen.findByRole("combobox", { name: "文档" })) as HTMLSelectElement;
    expect(select.value).toBe("d2");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "d1.docx",
      "d2.docx · 活动 · 未保存",
    ]);
    await screen.findByText("5 处引用 · 4 篇文献");
    expect(api.calls("GET", "/api/v1/word/document")[0]!.query.doc).toBeUndefined();

    await user.selectOptions(select, "d1");
    expect(window.sessionStorage.getItem(WORD_DOC_STORAGE_KEY)).toBe("d1");
    await waitFor(() =>
      expect(api.calls("GET", "/api/v1/word/document").some((c) => c.query.doc === "d1")).toBe(true),
    );
  });

  it("状态行：样式、计数与警告", async () => {
    connect(
      [doc("d1", { active: true })],
      docStatus({ track_revisions: true, missing: ["x2020"], unknown: [{ cite_id: "c", paragraph: "p", text: "t" }] }),
    );
    renderWithProviders(<Word />);
    const warns = await screen.findByTestId("word-warnings");
    expect(warns.textContent).toContain("修订模式");
    expect(warns.textContent).toContain("不记为修订"); // 第 5 段裁决后的口径
    expect(warns.textContent).toContain("有 1 篇引用的文献已不在库里");
    expect(warns.textContent).toContain("有 1 处引用无法识别");
    expect(within(warns).getAllByRole("alert")).toHaveLength(3);
  });

  it("插入：搜索、加入、插入到光标处；成功 toast；合并开关透传", async () => {
    connect();
    api.on("GET", "/api/v1/papers", { json: searchResult([paperRow("smith2020"), paperRow("li2021")]) });
    api.on("POST", "/api/v1/word/insert", {
      json: { cite_id: "c1", merged: false, rendered_text: "[1,2]", refresh },
    });
    const user = userEvent.setup();
    renderWithProviders(<Word />);
    await screen.findByText("5 处引用 · 4 篇文献");
    await user.type(screen.getByLabelText("搜索文献"), "iridium");
    await user.click(await screen.findByRole("button", { name: "加入 smith2020" }));
    await user.click(screen.getByRole("button", { name: "加入 li2021" }));
    // 待插入 chip：短标题 · 年份，悬停 title 带 citekey 与全标题
    const chips = within(screen.getByTestId("word-pending")).getAllByText(/标题 .* · 2020/);
    expect(chips).toHaveLength(2);
    expect(chips[0]!.getAttribute("title")).toBe("smith2020\n标题 smith2020");
    // 搜索结果行没有"笔记"按钮
    expect(screen.queryByRole("button", { name: "笔记" })).toBeNull();

    await user.click(screen.getByRole("button", { name: "插入到光标处" }));
    await screen.findByText("已插入 [1,2]，参考文献已更新");
    const call = api.calls("POST", "/api/v1/word/insert")[0]!;
    expect(call.body).toEqual({ citekeys: ["smith2020", "li2021"], merge_adjacent: true });
    expect(screen.queryByTestId("word-pending")).toBeNull();

    // 关掉合并再插一篇：merge_adjacent=false，并带上所选文档
    await user.click(screen.getByLabelText("与光标前的引用合并"));
    await user.click(screen.getByRole("button", { name: "加入 smith2020" }));
    await user.click(screen.getByRole("button", { name: "插入到光标处" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/word/insert")).toHaveLength(2));
    expect(api.calls("POST", "/api/v1/word/insert")[1]!.body).toEqual({
      citekeys: ["smith2020"],
      merge_adjacent: false,
    });
  });

  it("样式下拉：无样式文档默认选库默认样式；文档已有样式则选文档样式", async () => {
    api.on("GET", "/api/v1/config/library", {
      json: { path: "x", config: { word: { default_style: "nature" } } },
    });
    connect([doc("d1", { active: true })], docStatus({ style: null }));
    const { unmount } = renderWithProviders(<Word />);
    await screen.findByText("尚未插入过引用");
    await waitFor(() => expect((screen.getByLabelText("引用样式") as HTMLSelectElement).value).toBe("nature"));
    unmount();

    connect();
    renderWithProviders(<Word />);
    await screen.findByText("ACS");
    await waitFor(() =>
      expect((screen.getByLabelText("引用样式") as HTMLSelectElement).value).toBe("american-chemical-society"),
    );
  });

  it("插入失败：toast 显示 Word 不可用文案", async () => {
    connect();
    api.on("GET", "/api/v1/papers", { json: searchResult([paperRow("smith2020")]) });
    api.on("POST", "/api/v1/word/insert", errorResponse(409, "word_unavailable", "busy", { reason: "busy" }));
    const user = userEvent.setup();
    renderWithProviders(<Word />);
    await screen.findByText("5 处引用 · 4 篇文献");
    await user.type(screen.getByLabelText("搜索文献"), "ir");
    await user.click(await screen.findByRole("button", { name: "加入 smith2020" }));
    await user.click(screen.getByRole("button", { name: "插入到光标处" }));
    await screen.findByText("Word 正忙，请关掉 Word 里打开的对话框后再试");
  });

  describe("自动建议", () => {
    const result = {
      doc_key: "d1",
      doc_fingerprint: "fp",
      skipped_paragraphs: 2,
      llm_calls: 3,
      suggestions: [
        suggestion("s1", { contradict: [{ citekey: "bad1", title: "Bad", journal: null, year: 2019, verdict: "contradict", reason: "相反" }] }),
        suggestion("s2", { already_cited: true }),
        suggestion("s3", { located: false }),
        suggestion("s4", { needs_citation: false, reason_if_not: "过渡句", support: [], default_keys: [] }),
      ],
    };

    const startJob = async (user: ReturnType<typeof userEvent.setup>) => {
      api.on("POST", "/api/v1/word/autocite", { status: 202, json: { job_id: "j1" } });
      api.on("GET", "/api/v1/jobs/{job_id}", { json: job("j1", result) });
      renderWithProviders(<Word />);
      await screen.findByText("5 处引用 · 4 篇文献");
      await user.click(screen.getByRole("button", { name: "开始" }));
      await screen.findByTestId("autocite-result");
    };

    it("默认勾 default_keys，已有引用默认不勾，未定位与不需引用灰显不可勾，反方折叠", async () => {
      connect();
      const user = userEvent.setup();
      await startJob(user);
      expect(api.calls("POST", "/api/v1/word/autocite")[0]!.body).toMatchObject({
        scope: "document",
        confirm: false,
      });
      const box = (sid: string, ck: string) =>
        within(screen.getByTestId(`suggestion-${sid}`)).getByRole("checkbox", {
          name: new RegExp(`^${ck}`),
        }) as HTMLInputElement;
      expect(box("s1", "s1a").checked).toBe(true);
      expect(box("s1", "s1b").checked).toBe(false);
      expect(box("s2", "s2a").checked).toBe(false);
      expect(box("s2", "s2a").disabled).toBe(false);
      expect(within(screen.getByTestId("suggestion-s2")).getByText("已有引用")).toBeTruthy();
      expect(box("s3", "s3a").checked).toBe(false);
      expect(box("s3", "s3a").disabled).toBe(true);
      expect(within(screen.getByTestId("suggestion-s3")).getByText("未定位")).toBeTruthy();
      expect(within(screen.getByTestId("suggestion-s4")).getByText(/不需要引用：过渡句/)).toBeTruthy();
      // 相反证据在折叠里，且没有复选框
      const s1 = screen.getByTestId("suggestion-s1");
      expect(within(s1).getByText("相反证据（1）")).toBeTruthy();
      expect(within(s1).getAllByRole("checkbox")).toHaveLength(2);
      // 锚点加粗
      expect(within(s1).getByText("说明某个现象").tagName).toBe("STRONG");
    });

    it("提交 payload：只含勾选项；结果对话框列出未定位句子", async () => {
      connect();
      api.on("POST", "/api/v1/word/autocite/apply", {
        json: {
          inserted: ["s1", "s2"],
          not_located: [{ sid: "s2", sentence: "没找到的句子。" }],
          refresh,
          warnings: ["文档在建议之后改动过，已重新定位"],
          document: "d1",
        },
      });
      const user = userEvent.setup();
      await startJob(user);
      // 再勾上已有引用那条的第二个候选
      await user.click(
        within(screen.getByTestId("suggestion-s2")).getByRole("checkbox", { name: /^s2b/ }),
      );
      await user.click(screen.getByRole("button", { name: /^插入所选/ }));
      const dialog = await screen.findByRole("dialog");
      expect(api.calls("POST", "/api/v1/word/autocite/apply")[0]!.body).toEqual({
        doc: "d1",
        job_id: "j1",
        choices: [
          { sid: "s1", citekeys: ["s1a"] },
          { sid: "s2", citekeys: ["s2b"] },
        ],
      });
      expect(within(dialog).getByText("已写入 2 处引用")).toBeTruthy();
      expect(within(dialog).getByTestId("not-located").textContent).toContain("没找到的句子。");
      expect(within(dialog).getByText("文档在建议之后改动过，已重新定位")).toBeTruthy();
    });

    it("全不选 / 全选默认", async () => {
      connect();
      const user = userEvent.setup();
      await startJob(user);
      const list = screen.getByTestId("autocite-result");
      await user.click(screen.getByRole("button", { name: "全不选" }));
      expect(within(list).queryAllByRole("checkbox", { checked: true })).toHaveLength(0);
      await user.click(screen.getByRole("button", { name: "全选默认" }));
      expect(within(list).getAllByRole("checkbox", { checked: true })).toHaveLength(1);
    });

    it("估算后超阈值：先确认，再带 confirm=true 发出", async () => {
      connect();
      api.on("POST", "/api/v1/word/autocite/estimate", {
        json: {
          document: "d1",
          paragraphs: 12,
          characters: 9000,
          chunks: 2,
          estimated_calls_max: 40,
          threshold: 20,
          needs_confirmation: true,
          selected_papers: 100,
        },
      });
      api.on("POST", "/api/v1/word/autocite", { status: 202, json: { job_id: "j1" } });
      api.on("GET", "/api/v1/jobs/{job_id}", { json: job("j1", result) });
      const user = userEvent.setup();
      renderWithProviders(<Word />);
      await screen.findByText("5 处引用 · 4 篇文献");
      await user.click(screen.getByRole("button", { name: "估算" }));
      const est = await screen.findByTestId("word-estimate");
      expect(est.textContent).toContain("12");
      expect(est.textContent).toContain("40 次");
      expect(est.textContent).toContain("100 篇");
      await user.click(screen.getByRole("button", { name: "开始" }));
      const dialog = await screen.findByRole("dialog");
      expect(api.calls("POST", "/api/v1/word/autocite")).toHaveLength(0);
      await user.click(within(dialog).getByRole("button", { name: "确认并开始" }));
      await screen.findByTestId("autocite-result");
      expect(api.calls("POST", "/api/v1/word/autocite")[0]!.body).toMatchObject({ confirm: true });
    });

    it("服务端 409 confirmation_required 也走确认对话框", async () => {
      connect();
      let n = 0;
      api.on("POST", "/api/v1/word/autocite", () =>
        n++ === 0
          ? errorResponse(409, "confirmation_required", "需确认", { estimated_calls: 33 })
          : { status: 202, json: { job_id: "j1" } },
      );
      api.on("GET", "/api/v1/jobs/{job_id}", { json: job("j1", result) });
      const user = userEvent.setup();
      renderWithProviders(<Word />);
      await screen.findByText("5 处引用 · 4 篇文献");
      await user.click(screen.getByRole("button", { name: "开始" }));
      const dialog = await screen.findByRole("dialog");
      expect(within(dialog).getByText("预计最多调用 LLM 33 次，确认后才会执行。")).toBeTruthy();
      await user.click(within(dialog).getByRole("button", { name: "确认并开始" }));
      await screen.findByTestId("autocite-result");
    });
  });

  it("纯文本副本：预览计数与路径，确认后显示副本路径", async () => {
    connect();
    const plan = {
      doc_key: "d1",
      doc_name: "d1.docx",
      source_path: "C:/docs/d1.docx",
      source_mtime_ns: 1,
      source_size: 2,
      copy_path: "C:/docs/d1.plain.docx",
      counts: { cites: 5, bibliographies: 1, fields: { zotero_cite: 3, endnote_cite: 0 }, other_fields: 7 },
    };
    api.on("POST", "/api/v1/word/plain/plan", { json: plan });
    api.on("POST", "/api/v1/word/plain/apply", {
      json: { path: "C:/docs/d1.plain.docx", counts: plan.counts, warnings: [] },
    });
    const user = userEvent.setup();
    renderWithProviders(<Word />);
    await screen.findByText("5 处引用 · 4 篇文献");
    await user.click(screen.getByRole("button", { name: "生成纯文本副本" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("本软件的引用：5 处")).toBeTruthy();
    expect(within(dialog).getByText("本软件的参考文献表：1 个")).toBeTruthy();
    expect(within(dialog).getByText("Zotero 引文：3 处")).toBeTruthy();
    expect(within(dialog).queryByText(/EndNote 引文/)).toBeNull();
    expect(within(dialog).getByText("C:/docs/d1.plain.docx")).toBeTruthy();

    await user.click(within(dialog).getByRole("button", { name: "生成副本" }));
    const result = await screen.findByTestId("plain-result");
    expect(result.textContent).toContain("C:/docs/d1.plain.docx");
    // apply 的请求体是 plan 原样回传
    expect(api.calls("POST", "/api/v1/word/plain/apply")[0]!.body).toEqual(plan);

    // 打开所在文件夹：传原文档 key
    api.on("POST", "/api/v1/word/reveal", { json: { folder: "C:/docs" } });
    await user.click(within(result).getByRole("button", { name: "打开所在文件夹" }));
    await waitFor(() => expect(api.calls("POST", "/api/v1/word/reveal")).toHaveLength(1));
    expect(api.calls("POST", "/api/v1/word/reveal")[0]!.body).toEqual({ doc: "d1" });
  });

  it("旧文档升级：没有 citemap 时无按钮；有则预览可转换数、未知标记与旧参考文献前 3 段", async () => {
    connect();
    renderWithProviders(<Word />);
    await screen.findByText("5 处引用 · 4 篇文献");
    expect(screen.queryByRole("button", { name: "升级旧文档" })).toBeNull();
  });

  it("旧文档升级预览与确认", async () => {
    connect([doc("d1", { active: true })], docStatus({ legacy_citemap: true }));
    const plan = {
      citemap_path: "C:/docs/d1.citemap.json",
      doc_key: "d1",
      doc_name: "d1.docx",
      markers: [
        { citekeys: ["a"], marker: "[1]", numbers: [1], occurrence: 0, para_index: 1 },
        { citekeys: ["b"], marker: "[2]", numbers: [2], occurrence: 0, para_index: 2 },
      ],
      unknown_markers: [{ marker: "[9]", numbers: [9], para_index: 3, paragraph: "含有 [9] 的段落开头" }],
      missing: [],
      missing_markers: [],
      references_preview: ["1. A", "2. B", "3. C", "4. D"],
      target_style: "american-chemical-society",
      warnings: [],
    };
    api.on("POST", "/api/v1/word/legacy/plan", { json: plan });
    api.on("POST", "/api/v1/word/legacy/apply", {
      json: { citemap_path: plan.citemap_path, converted: 2, hint: "", missing: [], not_replaced: [] },
    });
    const user = userEvent.setup();
    renderWithProviders(<Word />);
    await screen.findByText("5 处引用 · 4 篇文献");
    await user.click(await screen.findByRole("button", { name: "升级旧文档" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("可转换的标记：2 个")).toBeTruthy();
    expect(within(dialog).getByTestId("legacy-unknown").textContent).toContain("[9]");
    expect(within(dialog).getByTestId("legacy-refs").querySelectorAll("li")).toHaveLength(3);
    await user.click(within(dialog).getByRole("button", { name: "开始升级" }));
    await screen.findByText("已升级旧文档，转换了 2 处标记");
    expect(api.calls("POST", "/api/v1/word/legacy/apply")[0]!.body).toEqual(plan);
  });
});
