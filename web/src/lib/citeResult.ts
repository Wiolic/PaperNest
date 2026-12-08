import { CITE_TEXT } from "../text";

// 任务结果在 OpenAPI 里只是 dict，服务端 `CiteResult`（services/citations.py）的形状在这里按用到的字段读，
// 读不出来的字段按缺省处理，不抛错。

export interface JudgedView {
  citekey: string;
  title: string;
  journal: string | null;
  year: number | null;
  verdict: string;
  reason: string;
  contradicts_clause: string | null;
}

export interface ClaimView {
  text: string;
  needs_citation: boolean;
  reason_if_not: string | null;
  keywords: string[];
  judged: JudgedView[];
  skipped_candidates: number;
}

export interface CiteResultView {
  claims: ClaimView[];
  llm_calls: number;
}

const isRecord = (x: unknown): x is Record<string, unknown> =>
  typeof x === "object" && x !== null && !Array.isArray(x);
const str = (x: unknown): string => (typeof x === "string" ? x : "");
const strOrNull = (x: unknown): string | null => (typeof x === "string" && x ? x : null);

/** 把任务结果读成 CiteResultView；不是引文献结果时返回 null。 */
export function parseCiteResult(result: unknown): CiteResultView | null {
  if (!isRecord(result) || !Array.isArray(result.claims)) return null;
  const claims: ClaimView[] = result.claims.filter(isRecord).map((c) => ({
    text: str(c.text),
    needs_citation: c.needs_citation !== false,
    reason_if_not: strOrNull(c.reason_if_not),
    keywords: Array.isArray(c.keywords) ? c.keywords.filter((k): k is string => typeof k === "string") : [],
    judged: Array.isArray(c.judged)
      ? c.judged.filter(isRecord).map((j) => ({
          citekey: str(j.citekey),
          title: str(j.title),
          journal: strOrNull(j.journal),
          year: typeof j.year === "number" ? j.year : null,
          verdict: str(j.verdict),
          reason: str(j.reason),
          contradicts_clause: strOrNull(j.contradicts_clause),
        }))
      : [],
    skipped_candidates: typeof c.skipped_candidates === "number" ? c.skipped_candidates : 0,
  }));
  return { claims, llm_calls: typeof result.llm_calls === "number" ? result.llm_calls : 0 };
}

export function verdictLabel(verdict: string): string {
  return CITE_TEXT.verdicts[verdict] ?? verdict;
}

export const venueOf = (j: JudgedView): string =>
  `${j.journal ?? "期刊未知"} · ${j.year ?? "年份未知"}`;

/** 一个论点转 Markdown：论点句 + 每个候选一行（`[[citekey]]` 可直接粘进综述）。 */
export function claimToMarkdown(claim: ClaimView, index: number): string {
  const lines = [`**${CITE_TEXT.claim(index + 1)}**：${claim.text}`];
  if (!claim.needs_citation) {
    lines.push("", `- ${CITE_TEXT.noNeed(claim.reason_if_not ?? "")}`);
  } else if (claim.judged.length === 0) {
    lines.push("", `- ${CITE_TEXT.noCandidates}`);
  } else {
    lines.push("");
    for (const j of claim.judged) {
      let line = `- [[${j.citekey}]] ${j.title}（${venueOf(j)}）【${verdictLabel(j.verdict)}】${j.reason}`;
      if (j.contradicts_clause) line += `（${CITE_TEXT.contradicts(j.contradicts_clause)}）`;
      lines.push(line);
    }
  }
  return lines.join("\n");
}

export function resultToMarkdown(result: CiteResultView): string {
  return result.claims.map(claimToMarkdown).join("\n\n");
}
