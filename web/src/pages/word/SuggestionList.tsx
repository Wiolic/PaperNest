import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { qk } from "../../api/queries";
import type { components } from "../../api/schema";
import { AsyncButton } from "../../components/AsyncButton";
import { CitekeyLink } from "../../components/CitekeyLink";
import { Modal } from "../../components/Modal";
import { useToast } from "../../components/Toasts";
import { copyText } from "../../lib/clipboard";
import {
  defaultChecked,
  isSelectable,
  wordErrorText,
  type AutociteResultView,
  type SuggestionJudged,
  type SuggestionView,
} from "../../lib/word";
import { WORD_TEXT } from "../../text";

type ApplyResult = Pick<components["schemas"]["AutociteApplyResult"], "inserted" | "not_located" | "warnings">;

type Checked = Record<string, string[]>;

const initialChecked = (r: AutociteResultView): Checked =>
  Object.fromEntries(r.suggestions.map((s) => [s.sid, defaultChecked(s)]));

/** 句子里把锚点部分加粗；找不到锚点就原样显示。 */
function Sentence({ s }: { s: SuggestionView }) {
  const i = s.anchor ? s.sentence.lastIndexOf(s.anchor) : -1;
  if (!s.anchor || i < 0) return <p className="cite-claim-text">{s.sentence}</p>;
  return (
    <p className="cite-claim-text">
      {s.sentence.slice(0, i)}
      <strong>{s.anchor}</strong>
      {s.sentence.slice(i + s.anchor.length)}
    </p>
  );
}

function Candidate({ j, checked, disabled, onToggle }: {
  j: SuggestionJudged;
  checked: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  return (
    <li className="word-cand" title={j.reason}>
      <label>
        <input type="checkbox" checked={checked} disabled={disabled} onChange={onToggle} />
        <CitekeyLink citekey={j.citekey} />
        <span>
          {j.title}
          <span className="muted word-cand-reason"> {j.reason}</span>
        </span>
      </label>
    </li>
  );
}

function ApplyDialog({ result, onClose }: { result: ApplyResult; onClose: () => void }) {
  const toast = useToast();
  const notLocated = result.not_located;
  const copy = async () => {
    const ok = await copyText(notLocated.map((n) => n.sentence).join("\n"));
    toast(ok ? { text: WORD_TEXT.copied, kind: "ok", timeoutMs: 2500 } : { text: WORD_TEXT.copyFailed, kind: "error" });
  };
  return (
    <Modal
      title={WORD_TEXT.applyTitle}
      onClose={onClose}
      actions={
        <button type="button" className="primary" onClick={onClose}>
          {WORD_TEXT.close}
        </button>
      }
    >
      <p>{WORD_TEXT.appliedLine(result.inserted.length)}</p>
      {(result.warnings ?? []).length > 0 && (
        <ul className="warn-text">
          {result.warnings!.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      )}
      {notLocated.length > 0 && (
        <div data-testid="not-located">
          <p>{WORD_TEXT.notLocatedTitle(notLocated.length)}</p>
          <ul>
            {notLocated.map((n) => (
              <li key={n.sid}>{n.sentence}</li>
            ))}
          </ul>
          <button type="button" onClick={() => void copy()}>
            {WORD_TEXT.copy}
          </button>
        </div>
      )}
    </Modal>
  );
}

/** 建议列表：默认勾选 default_keys（已有引用的不勾），未定位或不需要引用的灰显不可勾；插入所选 → 结果对话框。 */
export function SuggestionList({ jobId, result }: { jobId: string; result: AutociteResultView }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [checked, setChecked] = useState<Checked>(() => initialChecked(result));
  const [applied, setApplied] = useState<ApplyResult | null>(null);

  const toggle = (sid: string, ck: string) =>
    setChecked((c) => {
      const cur = c[sid] ?? [];
      return { ...c, [sid]: cur.includes(ck) ? cur.filter((x) => x !== ck) : [...cur, ck] };
    });

  const selectedCount = result.suggestions.reduce(
    (n, s) => n + (isSelectable(s) ? (checked[s.sid] ?? []).length : 0),
    0,
  );

  const apply = async () => {
    const choices = result.suggestions
      .map((s) => ({ sid: s.sid, citekeys: isSelectable(s) ? (checked[s.sid] ?? []) : [] }))
      .filter((c) => c.citekeys.length > 0);
    if (choices.length === 0) {
      toast({ text: WORD_TEXT.needNone, kind: "warn" });
      return;
    }
    try {
      const r = await unwrap(
        client.POST("/api/v1/word/autocite/apply", {
          body: { doc: result.doc_key, job_id: jobId, choices },
        }),
      );
      setApplied({ inserted: r.inserted, not_located: r.not_located, warnings: r.warnings });
      void qc.invalidateQueries({ queryKey: [...qk.word] });
    } catch (e) {
      toast({ text: wordErrorText(e), kind: "error" });
    }
  };

  return (
    <div className="page-stack" data-testid="autocite-result">
      <h4>{WORD_TEXT.suggestTitle}</h4>
      <div className="word-toolbar">
        <button type="button" onClick={() => setChecked(initialChecked(result))}>
          {WORD_TEXT.selectDefaults}
        </button>
        <button type="button" onClick={() => setChecked(Object.fromEntries(result.suggestions.map((s) => [s.sid, []])))}>
          {WORD_TEXT.selectNone}
        </button>
        <span className="spacer" />
        <AsyncButton className="primary" onClick={apply}>
          {WORD_TEXT.insertSelected(selectedCount)}
        </AsyncButton>
      </div>
      {result.suggestions.length === 0 && <p className="muted">{WORD_TEXT.suggestEmpty}</p>}
      {result.suggestions.map((s) => {
        const selectable = isSelectable(s);
        return (
          <article
            key={s.sid}
            className="card cite-claim"
            data-testid={`suggestion-${s.sid}`}
            style={selectable ? undefined : { opacity: 0.55 }}
          >
            <div className="word-sentence">
              <Sentence s={s} />
              {s.already_cited && <span className="status-tag info">{WORD_TEXT.alreadyCited}</span>}
              {!s.located && <span className="status-tag warn">{WORD_TEXT.notLocated}</span>}
            </div>
            {!s.needs_citation ? (
              <p className="muted">{WORD_TEXT.noNeed(s.reason_if_not ?? "")}</p>
            ) : s.support.length === 0 ? (
              <p className="muted">{WORD_TEXT.noSupport}</p>
            ) : (
              <ul className="word-cand-list">
                {s.support.map((j) => (
                  <Candidate
                    key={j.citekey}
                    j={j}
                    checked={(checked[s.sid] ?? []).includes(j.citekey)}
                    disabled={!selectable}
                    onToggle={() => toggle(s.sid, j.citekey)}
                  />
                ))}
              </ul>
            )}
            {s.contradict.length > 0 && (
              <details>
                <summary>{WORD_TEXT.contradictFold(s.contradict.length)}</summary>
                <ul className="cite-judged">
                  {s.contradict.map((j) => (
                    <li key={j.citekey}>
                      <CitekeyLink citekey={j.citekey} /> {j.title}
                      <div className="muted">{j.reason}</div>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </article>
        );
      })}
      {result.skipped_paragraphs > 0 && <p className="muted">{WORD_TEXT.skippedParagraphs(result.skipped_paragraphs)}</p>}
      {applied && <ApplyDialog result={applied} onClose={() => setApplied(null)} />}
    </div>
  );
}
