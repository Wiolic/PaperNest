import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useState } from "react";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { isHalted } from "../api/sessionState";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { WORD_TEXT, WORD_UNAVAILABLE_TEXT } from "../text";

export type WordDocInfo = components["schemas"]["DocInfo"];

/**
 * Word 页记住所选文档的存储键；引文献页的"插入到 Word"也读它。
 * 规格 10 写的是 localStorage，但规格 09 的静态检查禁止写 localStorage，这里取保守做法用 sessionStorage
 * （同一标签页内两页共用；关掉标签页后回到"活动文档"）。已记入回报，待架构档裁决。
 */
export const WORD_DOC_STORAGE_KEY = "papernest.word.doc";
/** 页面可见时重新取状态的间隔 */
export const WORD_POLL_MS = 10_000;

export function readStoredWordDoc(): string | null {
  try {
    return window.sessionStorage.getItem(WORD_DOC_STORAGE_KEY) || null;
  } catch {
    return null;
  }
}

export function storeWordDoc(key: string | null): void {
  try {
    if (key) window.sessionStorage.setItem(WORD_DOC_STORAGE_KEY, key);
    else window.sessionStorage.removeItem(WORD_DOC_STORAGE_KEY);
  } catch {
    // 存储不可用时就只在本次页面里生效
  }
}

/** Word 连接失败的中文提示：word_unavailable 按 reason 取文案，501 用不支持文案，其余用服务端 message。 */
export function wordErrorText(e: unknown): string {
  if (!(e instanceof ApiError)) return WORD_TEXT.unavailableFallback;
  if (e.code === "word_unavailable") {
    const reason = e.details.reason;
    return (typeof reason === "string" && WORD_UNAVAILABLE_TEXT[reason]) || e.message || WORD_TEXT.unavailableFallback;
  }
  if (e.code === "not_supported") return WORD_TEXT.notSupported;
  return e.message || WORD_TEXT.unavailableFallback;
}

/**
 * Word 里的文档列表。Word 没开 / 非 Windows 时后端返回 409 / 501，查询进入 error 态，
 * 调用方把 error 当"未连接"。poll 为真时页面可见每 10 秒刷新，窗口重新获得焦点时立即刷新。
 */
export function useWordStatus(poll = false) {
  return useQuery({
    queryKey: [...qk.word, "status"],
    queryFn: () => unwrap(client.GET("/api/v1/word/status")),
    retry: false,
    staleTime: poll ? 0 : 10_000,
    refetchOnWindowFocus: true,
    refetchInterval: poll
      ? () => (isHalted() || document.visibilityState === "hidden" ? false : WORD_POLL_MS)
      : false,
  });
}

/** 单份文档的状态（样式、引用数、警告、是否有旧 citemap）；与 Word 状态同样的刷新节奏。 */
export function useDocStatus(doc: string | undefined, shownKey: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: [...qk.word, "document", doc ?? shownKey ?? "active"],
    queryFn: () =>
      unwrap(client.GET("/api/v1/word/document", { params: { query: doc ? { doc } : {} } })),
    enabled,
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: () => (isHalted() || document.visibilityState === "hidden" ? false : WORD_POLL_MS),
  });
}

/** 所选文档 key：只在它仍在列表里时有效；无效（或没选过）返回 undefined，请求里就不传 doc。 */
export function useSelectedWordDoc(documents: WordDocInfo[] | undefined): {
  /** 传给接口的 doc；undefined = 活动文档 */
  doc: string | undefined;
  /** 界面上显示的那份 */
  shown: WordDocInfo | undefined;
  select: (key: string) => void;
} {
  const [stored, setStored] = useState<string | null>(readStoredWordDoc);
  useEffect(() => {
    const onStorage = () => setStored(readStoredWordDoc());
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);
  const select = useCallback((key: string) => {
    storeWordDoc(key);
    setStored(key);
  }, []);
  const chosen = documents?.find((d) => d.key === stored);
  const shown = chosen ?? documents?.find((d) => d.active) ?? documents?.[0];
  return { doc: chosen?.key, shown, select };
}

// ---- 自动建议任务结果（OpenAPI 里只是 dict，按用到的字段读） ----

export interface SuggestionJudged {
  citekey: string;
  title: string;
  journal: string | null;
  year: number | null;
  verdict: string;
  reason: string;
}

export interface SuggestionView {
  sid: string;
  para_index: number;
  sentence: string;
  anchor: string | null;
  claim: string;
  needs_citation: boolean;
  reason_if_not: string | null;
  located: boolean;
  already_cited: boolean;
  support: SuggestionJudged[];
  contradict: SuggestionJudged[];
  default_keys: string[];
}

export interface AutociteResultView {
  doc_key: string;
  doc_fingerprint: string;
  suggestions: SuggestionView[];
  skipped_paragraphs: number;
  llm_calls: number;
}

const isRecord = (x: unknown): x is Record<string, unknown> =>
  typeof x === "object" && x !== null && !Array.isArray(x);
const str = (x: unknown): string => (typeof x === "string" ? x : "");
const strOrNull = (x: unknown): string | null => (typeof x === "string" && x ? x : null);
const strList = (x: unknown): string[] =>
  Array.isArray(x) ? x.filter((k): k is string => typeof k === "string") : [];

function judged(x: unknown): SuggestionJudged[] {
  if (!Array.isArray(x)) return [];
  return x.filter(isRecord).map((j) => ({
    citekey: str(j.citekey),
    title: str(j.title),
    journal: strOrNull(j.journal),
    year: typeof j.year === "number" ? j.year : null,
    verdict: str(j.verdict),
    reason: str(j.reason),
  }));
}

/** 任务结果 → AutociteResultView；不是自动建议结果时返回 null。 */
export function parseAutociteResult(result: unknown): AutociteResultView | null {
  if (!isRecord(result) || !Array.isArray(result.suggestions)) return null;
  return {
    doc_key: str(result.doc_key),
    doc_fingerprint: str(result.doc_fingerprint),
    skipped_paragraphs: typeof result.skipped_paragraphs === "number" ? result.skipped_paragraphs : 0,
    llm_calls: typeof result.llm_calls === "number" ? result.llm_calls : 0,
    suggestions: result.suggestions.filter(isRecord).map((s) => ({
      sid: str(s.sid),
      para_index: typeof s.para_index === "number" ? s.para_index : -1,
      sentence: str(s.sentence),
      anchor: strOrNull(s.anchor),
      claim: str(s.claim),
      needs_citation: s.needs_citation !== false,
      reason_if_not: strOrNull(s.reason_if_not),
      located: s.located === true,
      already_cited: s.already_cited === true,
      support: judged(s.support),
      contradict: judged(s.contradict),
      default_keys: strList(s.default_keys),
    })),
  };
}

/** 一条建议能不能勾选：已定位且需要引用。 */
export const isSelectable = (s: SuggestionView): boolean => s.located && s.needs_citation;

/** 默认勾选：default_keys，但已有引用的默认不勾；不可勾选的一律空。 */
export function defaultChecked(s: SuggestionView): string[] {
  return isSelectable(s) && !s.already_cited ? s.default_keys : [];
}
