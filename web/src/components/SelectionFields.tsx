import { useQuery } from "@tanstack/react-query";
import { useId } from "react";
import { client, unwrap } from "../api/client";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { SELECTION_TEXT } from "../text";

type PaperSelection = components["schemas"]["PaperSelection"];
type ReadStatus = components["schemas"]["Status"];

/** 筛选表单的草稿：输入框里的原样文字，提交时才转成 PaperSelection。 */
export interface SelectionDraft {
  tags: string;
  journals: string;
  topJournals: boolean;
  titleRegex: string;
  keywordRegex: string;
  yearFrom: string;
  yearTo: string;
  status: ReadStatus[];
}

export const emptySelection: SelectionDraft = {
  tags: "",
  journals: "",
  topJournals: false,
  titleRegex: "",
  keywordRegex: "",
  yearFrom: "",
  yearTo: "",
  status: [],
};

const STATUSES: ReadStatus[] = ["unread", "skimmed", "read"];

const splitList = (s: string): string[] =>
  s
    .split(/[,，\n]/)
    .map((x) => x.trim())
    .filter(Boolean);

/** 草稿 → 请求体里的 selection；空项不发，规则合法性交给服务端。 */
export function toSelection(d: SelectionDraft): PaperSelection {
  const out: PaperSelection = { top_journals: d.topJournals };
  const tags = splitList(d.tags);
  if (tags.length > 0) out.tags = tags;
  const journals = splitList(d.journals);
  if (journals.length > 0) out.journals = journals;
  if (d.titleRegex.trim()) out.title_regex = d.titleRegex.trim();
  if (d.keywordRegex.trim()) out.keyword_regex = d.keywordRegex.trim();
  const from = Number.parseInt(d.yearFrom, 10);
  const to = Number.parseInt(d.yearTo, 10);
  if (!Number.isNaN(from) || !Number.isNaN(to)) {
    out.years = [Number.isNaN(from) ? 0 : from, Number.isNaN(to) ? 9999 : to];
  }
  if (d.status.length > 0) out.status = d.status;
  return out;
}

interface Props {
  value: SelectionDraft;
  onChange: (next: SelectionDraft) => void;
  /** 只显示标签与关键词正则（新建综述用）；其余收在"更多筛选"里 */
  basic?: boolean;
}

/** PaperSelection 的表单控件；标签输入带库内标签的候选提示（来自 /papers/facets，取不到就没有提示）。 */
export function SelectionFields({ value, onChange, basic }: Props) {
  const listId = useId();
  const facets = useQuery({
    queryKey: [...qk.facets, "selection-tags"],
    queryFn: () => unwrap(client.GET("/api/v1/papers/facets", { params: { query: {} } })),
    staleTime: 60_000,
    retry: false,
  });
  const set = (patch: Partial<SelectionDraft>) => onChange({ ...value, ...patch });

  const tagInput = (
    <label>
      {SELECTION_TEXT.tags}
      <input
        list={listId}
        value={value.tags}
        onChange={(e) => set({ tags: e.target.value })}
      />
      <datalist id={listId}>
        {(facets.data?.tags ?? []).map((t) => (
          <option key={String(t.value)} value={String(t.value)} />
        ))}
      </datalist>
    </label>
  );
  const keywordInput = (
    <label>
      {SELECTION_TEXT.keywordRegex}
      <input value={value.keywordRegex} onChange={(e) => set({ keywordRegex: e.target.value })} />
    </label>
  );
  const rest = (
    <>
      <label>
        {SELECTION_TEXT.journals}
        <input value={value.journals} onChange={(e) => set({ journals: e.target.value })} />
      </label>
      <label className="inline-check">
        <input
          type="checkbox"
          checked={value.topJournals}
          onChange={(e) => set({ topJournals: e.target.checked })}
        />
        {SELECTION_TEXT.topJournals}
      </label>
      <label>
        {SELECTION_TEXT.titleRegex}
        <input value={value.titleRegex} onChange={(e) => set({ titleRegex: e.target.value })} />
      </label>
      <div className="form-row">
        <label>
          {SELECTION_TEXT.yearFrom}
          <input
            inputMode="numeric"
            value={value.yearFrom}
            onChange={(e) => set({ yearFrom: e.target.value })}
          />
        </label>
        <label>
          {SELECTION_TEXT.yearTo}
          <input
            inputMode="numeric"
            value={value.yearTo}
            onChange={(e) => set({ yearTo: e.target.value })}
          />
        </label>
      </div>
      <fieldset className="chip-fieldset">
        <legend>{SELECTION_TEXT.status}</legend>
        {STATUSES.map((s) => (
          <label key={s} className="inline-check">
            <input
              type="checkbox"
              checked={value.status.includes(s)}
              onChange={(e) =>
                set({
                  status: e.target.checked ? [...value.status, s] : value.status.filter((x) => x !== s),
                })
              }
            />
            {SELECTION_TEXT.statusLabels[s]}
          </label>
        ))}
      </fieldset>
    </>
  );

  return (
    <div className="form-stack">
      {tagInput}
      {keywordInput}
      {basic ? (
        <details>
          <summary>{SELECTION_TEXT.more}</summary>
          <div className="form-stack">{rest}</div>
        </details>
      ) : (
        rest
      )}
    </div>
  );
}
