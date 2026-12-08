import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { PaperCard } from "../components/PaperCard";
import { Pagination } from "../components/Pagination";
import {
  filterQuery,
  hasActiveFilter,
  lastPage,
  PAGE_PARAM,
  PAGE_SIZE,
  readFilters,
  readPage,
  type SortKey,
} from "../lib/paperQuery";
import {
  COMMON_TEXT,
  ERROR_TEXT,
  LIBRARY_TEXT,
  PAPER_STATUS_LABELS,
  PAPER_TYPE_LABELS,
} from "../text";

type FacetCount = components["schemas"]["FacetCount"];

const FILTER_KEYS = [
  "q",
  "include_fulltext",
  "tag",
  "tag_all",
  "journal",
  "year_from",
  "year_to",
  "type",
  "status",
  "top_only",
  "has_pdf",
  "sort",
  PAGE_PARAM,
];

/** 年份输入：失焦或回车才写进 URL，免得每敲一个数字就请求一次。 */
function YearInput({
  label,
  value,
  onCommit,
}: {
  label: string;
  value: number | null;
  onCommit: (v: string) => void;
}) {
  const [text, setText] = useState(value === null ? "" : String(value));
  useEffect(() => setText(value === null ? "" : String(value)), [value]);
  const commit = () => {
    if (text !== (value === null ? "" : String(value))) onCommit(text);
  };
  return (
    <input
      type="number"
      className="year-input"
      aria-label={label}
      placeholder={label}
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") commit();
      }}
    />
  );
}

/** 多选芯片：选项与计数来自 facets；已选但当前筛选下计数为 0 的值也保留，方便取消。 */
function FacetChips({
  title,
  options,
  selected,
  onToggle,
}: {
  title: string;
  options: FacetCount[];
  selected: string[];
  onToggle: (v: string) => void;
}) {
  const rows = [
    ...options.map((o) => ({ value: String(o.value), count: o.count as number | null })),
    ...selected.filter((s) => !options.some((o) => String(o.value) === s)).map((s) => ({ value: s, count: 0 })),
  ];
  return (
    <details className="facet" open={selected.length > 0 || undefined}>
      <summary>
        {title}
        {selected.length > 0 ? `（已选 ${selected.length}）` : ""}
      </summary>
      <div className="facet-chips filter-chips" role="group" aria-label={title}>
        {rows.length === 0 && <span className="muted">—</span>}
        {rows.map((r) => (
          <button
            key={r.value}
            type="button"
            aria-pressed={selected.includes(r.value)}
            onClick={() => onToggle(r.value)}
          >
            {r.value}（{r.count}）
          </button>
        ))}
      </div>
    </details>
  );
}

export default function Library() {
  const [params, setParams] = useSearchParams();
  const filters = useMemo(() => readFilters(params), [params]);
  const page = readPage(params);
  const query = useMemo(() => filterQuery(filters), [filters]);

  // 改筛选一律回到第 1 页；只动指定的参数，`open` 等其余参数原样保留
  const update = (mutate: (p: URLSearchParams) => void, replace = false) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        mutate(next);
        next.delete(PAGE_PARAM);
        return next;
      },
      { replace },
    );
  const setOrDelete = (p: URLSearchParams, key: string, value: string | null) => {
    if (value === null || value === "") p.delete(key);
    else p.set(key, value);
  };
  const toggleIn = (key: string, value: string) =>
    update((p) => {
      const cur = p.getAll(key);
      p.delete(key);
      (cur.includes(value) ? cur.filter((x) => x !== value) : [...cur, value]).forEach((v) => p.append(key, v));
    });

  // 关键词：本地先显示，停顿 300 ms 后才写进 URL（replace，不堆历史）
  const [qText, setQText] = useState(filters.q);
  useEffect(() => setQText(filters.q), [filters.q]);
  useEffect(() => {
    if (qText === filters.q) return;
    const t = setTimeout(() => update((p) => setOrDelete(p, "q", qText.trim()), true), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qText]);

  const list = useQuery({
    queryKey: [...qk.papers, "list", query, filters.sort, page],
    queryFn: () =>
      unwrap(
        client.GET("/api/v1/papers", {
          params: { query: { ...query, sort: filters.sort, offset: (page - 1) * PAGE_SIZE, limit: PAGE_SIZE } },
        }),
      ),
    placeholderData: keepPreviousData,
  });
  const facets = useQuery({
    queryKey: [...qk.facets, query],
    queryFn: () => unwrap(client.GET("/api/v1/papers/facets", { params: { query } })),
    placeholderData: keepPreviousData,
  });

  // 删除等操作后当前页可能超出总页数：退到最后一页（replace）
  const total = list.data?.total;
  useEffect(() => {
    if (total === undefined || list.isPlaceholderData || page <= 1) return;
    if ((page - 1) * PAGE_SIZE >= total) {
      const target = lastPage(total);
      setParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (target <= 1) next.delete(PAGE_PARAM);
          else next.set(PAGE_PARAM, String(target));
          return next;
        },
        { replace: true },
      );
    }
  }, [total, page, list.isPlaceholderData, setParams]);

  const setPage = (n: number) =>
    setParams((prev) => {
      const next = new URLSearchParams(prev);
      if (n <= 1) next.delete(PAGE_PARAM);
      else next.set(PAGE_PARAM, String(n));
      return next;
    });
  const clearFilters = () =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        FILTER_KEYS.forEach((k) => next.delete(k));
        return next;
      },
      { replace: true },
    );

  const typeCounts = new Map((facets.data?.types ?? []).map((f) => [String(f.value), f.count]));
  const statusCounts = new Map((facets.data?.status ?? []).map((f) => [String(f.value), f.count]));
  const filtered = hasActiveFilter(filters);

  return (
    <div className="page-stack">
      <section className="filter-bar" aria-label="筛选">
        <div className="filter-row">
          <input
            type="search"
            aria-label={LIBRARY_TEXT.searchLabel}
            placeholder={LIBRARY_TEXT.searchPlaceholder}
            value={qText}
            onChange={(e) => setQText(e.target.value)}
          />
          <label>
            <input
              type="checkbox"
              checked={filters.fulltext}
              onChange={(e) => update((p) => setOrDelete(p, "include_fulltext", e.target.checked ? "1" : null))}
            />{" "}
            {LIBRARY_TEXT.fulltext}
          </label>
          <label>
            <input
              type="checkbox"
              checked={filters.topOnly}
              onChange={(e) => update((p) => setOrDelete(p, "top_only", e.target.checked ? "1" : null))}
            />{" "}
            {LIBRARY_TEXT.topOnly}
          </label>
          <label>
            <input
              type="checkbox"
              checked={filters.hasPdf}
              onChange={(e) => update((p) => setOrDelete(p, "has_pdf", e.target.checked ? "1" : null))}
            />{" "}
            {LIBRARY_TEXT.hasPdf}
          </label>
        </div>
        <div className="filter-row">
          <YearInput
            label={LIBRARY_TEXT.yearFrom}
            value={filters.yearFrom}
            onCommit={(v) => update((p) => setOrDelete(p, "year_from", v.trim()))}
          />
          <span>—</span>
          <YearInput
            label={LIBRARY_TEXT.yearTo}
            value={filters.yearTo}
            onCommit={(v) => update((p) => setOrDelete(p, "year_to", v.trim()))}
          />
          <label>
            {LIBRARY_TEXT.type}{" "}
            <select
              value={filters.type ?? ""}
              onChange={(e) => update((p) => setOrDelete(p, "type", e.target.value))}
            >
              <option value="">{LIBRARY_TEXT.anyOption}</option>
              {Object.entries(PAPER_TYPE_LABELS).map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                  {typeCounts.has(k) ? `（${typeCounts.get(k)}）` : ""}
                </option>
              ))}
            </select>
          </label>
          <label>
            {LIBRARY_TEXT.status}{" "}
            <select
              value={filters.status ?? ""}
              onChange={(e) => update((p) => setOrDelete(p, "status", e.target.value))}
            >
              <option value="">{LIBRARY_TEXT.anyOption}</option>
              {Object.entries(PAPER_STATUS_LABELS).map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                  {statusCounts.has(k) ? `（${statusCounts.get(k)}）` : ""}
                </option>
              ))}
            </select>
          </label>
          <label>
            {LIBRARY_TEXT.sort}{" "}
            <select
              value={filters.sort}
              onChange={(e) => update((p) => setOrDelete(p, "sort", e.target.value === "added_desc" ? null : e.target.value))}
            >
              {(Object.keys(LIBRARY_TEXT.sortOptions) as SortKey[]).map((k) => (
                <option key={k} value={k}>
                  {LIBRARY_TEXT.sortOptions[k]}
                </option>
              ))}
            </select>
          </label>
          {filtered && (
            <button type="button" onClick={clearFilters}>
              {LIBRARY_TEXT.clear}
            </button>
          )}
        </div>
        <div className="filter-row">
          <FacetChips
            title={LIBRARY_TEXT.tags}
            options={facets.data?.tags ?? []}
            selected={filters.tags}
            onToggle={(v) => toggleIn("tag", v)}
          />
          <label>
            <input
              type="checkbox"
              checked={filters.tagAll}
              onChange={(e) => update((p) => setOrDelete(p, "tag_all", e.target.checked ? "1" : null))}
            />{" "}
            {LIBRARY_TEXT.tagAll}
          </label>
          <FacetChips
            title={LIBRARY_TEXT.journals}
            options={facets.data?.journals ?? []}
            selected={filters.journals}
            onToggle={(v) => toggleIn("journal", v)}
          />
        </div>
      </section>

      {list.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {list.isError && (
        <ErrorBanner>{list.error instanceof ApiError ? list.error.message : ERROR_TEXT.unknown}</ErrorBanner>
      )}
      {list.data && (
        <>
          <div className="muted" role="status">
            {LIBRARY_TEXT.count(list.data.total, list.data.library_total)}
          </div>
          {list.data.items.length === 0 ? (
            list.data.library_total === 0 ? (
              <EmptyState text={LIBRARY_TEXT.emptyLibrary} action={{ label: LIBRARY_TEXT.goIngest, to: "/ingest" }} />
            ) : (
              <EmptyState
                text={LIBRARY_TEXT.emptyFiltered}
                action={{ label: LIBRARY_TEXT.clear, onClick: clearFilters }}
              />
            )
          ) : (
            <div className="paper-list">
              {list.data.items.map((p) => (
                <PaperCard key={p.citekey} paper={p} />
              ))}
            </div>
          )}
          <Pagination page={page} pages={lastPage(list.data.total)} onPage={setPage} />
        </>
      )}
    </div>
  );
}
