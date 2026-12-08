import type { components } from "../api/schema";

type PaperRow = components["schemas"]["PaperRow"];
type PaperDetail = components["schemas"]["PaperDetail"];

/** 第 3 段测试共用的虚构文献样例（不含任何真实文献数据）。 */
export function paperRow(citekey: string, over: Partial<PaperRow> = {}): PaperRow {
  return {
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
    status: "unread",
    system: "",
    tags: [],
    type: null,
    volume: null,
    ...over,
  };
}

export function searchResult(items: PaperRow[], total = items.length, libraryTotal = total) {
  return { items, total, library_total: libraryTotal };
}

export const emptyFacets = { journals: [], status: [], tags: [], types: [], years: [] };

export function paperDetail(
  citekey: string,
  over: Partial<components["schemas"]["Paper"]> = {},
  extra: Partial<PaperDetail> = {},
): PaperDetail {
  return {
    body: "",
    main_file: `C:/lib/papers/${citekey}.pdf`,
    si_files: [],
    sections: [
      { id: "summary", heading: "一句话总结", content: "这是**总结**内容。" },
      { id: "method", heading: "方法", content: "- 步骤一\n- 步骤二" },
    ],
    paper: {
      added: "2026-01-01T00:00:00",
      authors: ["Ann Lee", "Bo Chen"],
      characterization: ["XRD", "AFM"],
      characterization_unmapped: [],
      citekey,
      doi: "10.1000/abc",
      entry_type: "article",
      issue: "3",
      journal: "Nature",
      keywords: [],
      methods: "器件制备；XRD",
      pages: "100-110",
      rating: null,
      related: [],
      si_files: [],
      status: "unread",
      system: "钙钛矿",
      tags: ["光伏"],
      title: `标题 ${citekey}`,
      type: "experimental",
      volume: "12",
      year: 2020,
      ...over,
    },
    ...extra,
  };
}
