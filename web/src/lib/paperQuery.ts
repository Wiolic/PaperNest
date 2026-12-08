import type { components, operations } from "../api/schema";

type ListQuery = NonNullable<operations["list_papers_api_v1_papers_get"]["parameters"]["query"]>;
type PaperType = components["schemas"]["PaperType"];
type PaperStatus = components["schemas"]["Status"];
export type SortKey = "added_desc" | "year_desc" | "title";

export const PAGE_SIZE = 50;
export const PAGE_PARAM = "page";

/** 文献库筛选条件。全部存在 URL 查询参数里（规格 09 第 6.2 节）。 */
export interface PaperFilters {
  q: string;
  fulltext: boolean;
  tags: string[];
  tagAll: boolean;
  journals: string[];
  yearFrom: number | null;
  yearTo: number | null;
  type: PaperType | null;
  status: PaperStatus | null;
  topOnly: boolean;
  hasPdf: boolean;
  sort: SortKey;
}

const SORTS: SortKey[] = ["added_desc", "year_desc", "title"];
const TYPES: PaperType[] = ["computational", "experimental", "combined", "review"];
const STATUSES: PaperStatus[] = ["unread", "skimmed", "read"];

function int(v: string | null): number | null {
  if (v === null || v.trim() === "") return null;
  const n = Number(v);
  return Number.isInteger(n) ? n : null;
}

export function readFilters(p: URLSearchParams): PaperFilters {
  const type = p.get("type");
  const status = p.get("status");
  const sort = p.get("sort");
  return {
    q: p.get("q") ?? "",
    fulltext: p.get("include_fulltext") === "1",
    tags: p.getAll("tag"),
    tagAll: p.get("tag_all") === "1",
    journals: p.getAll("journal"),
    yearFrom: int(p.get("year_from")),
    yearTo: int(p.get("year_to")),
    type: TYPES.find((t) => t === type) ?? null,
    status: STATUSES.find((s) => s === status) ?? null,
    topOnly: p.get("top_only") === "1",
    hasPdf: p.get("has_pdf") === "1",
    sort: SORTS.find((s) => s === sort) ?? "added_desc",
  };
}

export function readPage(p: URLSearchParams): number {
  const n = int(p.get(PAGE_PARAM));
  return n !== null && n >= 1 ? n : 1;
}

/** 筛选 → `GET /papers` 与 `GET /papers/facets` 共用的查询参数（不含排序与分页）。 */
export function filterQuery(f: PaperFilters): Omit<ListQuery, "sort" | "offset" | "limit"> {
  const q = f.q.trim();
  return {
    text: q === "" ? undefined : q,
    fulltext: f.fulltext && q !== "" ? true : undefined,
    // 多选标签：默认"任一命中"，切到"全部命中"时改发 tag_all
    tag: !f.tagAll && f.tags.length > 0 ? f.tags : undefined,
    tag_all: f.tagAll && f.tags.length > 0 ? f.tags : undefined,
    journal: f.journals.length > 0 ? f.journals : undefined,
    top_only: f.topOnly ? true : undefined,
    year_from: f.yearFrom ?? undefined,
    year_to: f.yearTo ?? undefined,
    type: f.type ? [f.type] : undefined,
    status: f.status ? [f.status] : undefined,
    has_pdf: f.hasPdf ? true : undefined,
  };
}

/** 是否有任何筛选生效（决定空态文案与"清除筛选"）。 */
export function hasActiveFilter(f: PaperFilters): boolean {
  return (
    f.q.trim() !== "" ||
    f.tags.length > 0 ||
    f.journals.length > 0 ||
    f.yearFrom !== null ||
    f.yearTo !== null ||
    f.type !== null ||
    f.status !== null ||
    f.topOnly ||
    f.hasPdf
  );
}

export function lastPage(total: number): number {
  return Math.max(1, Math.ceil(total / PAGE_SIZE));
}
