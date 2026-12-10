import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../../api/client";
import { ApiError, isConfirmationRequired } from "../../api/errors";
import { qk } from "../../api/queries";
import type { components } from "../../api/schema";
import { AsyncButton } from "../../components/AsyncButton";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorBanner } from "../../components/ErrorBanner";
import { JobProgress } from "../../components/JobProgress";
import { emptySelection, SelectionFields, toSelection, type SelectionDraft } from "../../components/SelectionFields";
import { useToast } from "../../components/Toasts";
import { errorText } from "../../lib/errorText";
import { parseAutociteResult, wordErrorText } from "../../lib/word";
import { COMMON_TEXT, WORD_TEXT } from "../../text";
import { SuggestionList } from "./SuggestionList";

type Estimate = components["schemas"]["AutociteEstimate"];
type Params = components["schemas"]["AutociteParams"];
type Scope = "document" | "selection";

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

function AutociteJob({ jobId }: { jobId: string }) {
  const job = useQuery({
    queryKey: qk.job(jobId),
    queryFn: () => unwrap(client.GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  if (job.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (job.isError) return <ErrorBanner>{errorText(job.error)}</ErrorBanner>;
  const j = job.data;
  if (!TERMINAL.has(j.status)) return <JobProgress jobId={jobId} />;
  if (j.status === "succeeded") {
    const parsed = parseAutociteResult(j.result);
    return parsed ? (
      <SuggestionList jobId={jobId} result={parsed} />
    ) : (
      <ErrorBanner tone="warn">{WORD_TEXT.jobFailed}</ErrorBanner>
    );
  }
  const message = typeof j.error?.message === "string" ? j.error.message : null;
  return (
    <ErrorBanner tone={j.status === "cancelled" ? "warn" : "danger"}>
      {message ?? (j.status === "cancelled" ? WORD_TEXT.jobCancelled : WORD_TEXT.jobFailed)}
    </ErrorBanner>
  );
}

/** 卡片 3：范围与选择器 → 估算 → 开始（超阈值先确认）→ 进度 → 建议列表。 */
export function AutociteCard({ doc }: { doc: string | undefined }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [scope, setScope] = useState<Scope>("document");
  const [selection, setSelection] = useState<SelectionDraft>(emptySelection);
  const [error, setError] = useState<string | null>(null);
  const [estimate, setEstimate] = useState<{ key: string; value: Estimate } | null>(null);
  const [confirmCalls, setConfirmCalls] = useState<number | null | undefined>(undefined);
  const [jobId, setJobId] = useState<string | null>(null);

  const params = (confirm: boolean): Params => ({
    ...(doc ? { doc } : {}),
    scope,
    selection: toSelection(selection),
    max_candidates: 30,
    confirm,
  });
  const paramsKey = JSON.stringify(params(false));
  const shownEstimate = estimate && estimate.key === paramsKey ? estimate.value : null;

  const runEstimate = async () => {
    setError(null);
    try {
      const value = await unwrap(client.POST("/api/v1/word/autocite/estimate", { body: params(false) }));
      setEstimate({ key: paramsKey, value });
    } catch (e) {
      setError(wordErrorText(e));
    }
  };

  const send = async (confirm: boolean): Promise<void> => {
    const r = await unwrap(client.POST("/api/v1/word/autocite", { body: params(confirm) }));
    setConfirmCalls(undefined);
    setJobId(r.job_id);
    toast({ text: WORD_TEXT.started, kind: "info", action: { label: "查看任务", to: `/jobs/${r.job_id}` } });
    void qc.invalidateQueries({ queryKey: [...qk.jobs] });
  };

  const start = async (): Promise<void> => {
    setError(null);
    if (shownEstimate?.needs_confirmation) {
      setConfirmCalls(shownEstimate.estimated_calls_max);
      return;
    }
    try {
      await send(false);
    } catch (e) {
      if (isConfirmationRequired(e)) {
        const n = e.details.estimated_calls ?? e.details.estimated_calls_max;
        setConfirmCalls(typeof n === "number" ? n : null);
      } else setError(wordErrorText(e));
    }
  };

  return (
    <section className="card word-card" aria-label={WORD_TEXT.autoTitle}>
      <h4>{WORD_TEXT.autoTitle}</h4>
      <div className="form-stack">
        <div role="radiogroup" aria-label={WORD_TEXT.scope} className="form-stack">
          <span className="word-field-label">{WORD_TEXT.scope}</span>
          <div className="seg">
            <label>
              <input
                type="radio"
                name="word-scope"
                checked={scope === "document"}
                onChange={() => setScope("document")}
              />
              <span>{WORD_TEXT.scopeDocument}</span>
            </label>
            <label>
              <input
                type="radio"
                name="word-scope"
                checked={scope === "selection"}
                onChange={() => setScope("selection")}
              />
              <span>{WORD_TEXT.scopeSelection}</span>
            </label>
          </div>
        </div>
        <details>
          <summary>{WORD_TEXT.selectionTitle}</summary>
          <SelectionFields value={selection} onChange={setSelection} basic />
        </details>
        {error && <ErrorBanner>{error}</ErrorBanner>}
        {shownEstimate && (
          <div className="word-stats" data-testid="word-estimate">
            <div className="word-stat">
              <span className="num">{shownEstimate.paragraphs}</span>
              <span className="muted">{WORD_TEXT.statParagraphs}</span>
            </div>
            <div className="word-stat">
              <span className="num">{WORD_TEXT.statCallsUnit(shownEstimate.estimated_calls_max)}</span>
              <span className="muted">{WORD_TEXT.statCalls}</span>
            </div>
            <div className="word-stat">
              <span className="num">{WORD_TEXT.estimatePapers(shownEstimate.selected_papers)}</span>
              <span className="muted">{WORD_TEXT.statPapers}</span>
            </div>
          </div>
        )}
        <div className="row-gap">
          <AsyncButton onClick={runEstimate}>{WORD_TEXT.estimate}</AsyncButton>
          <AsyncButton className="primary" onClick={start}>
            {WORD_TEXT.start}
          </AsyncButton>
        </div>
        {jobId && <AutociteJob key={jobId} jobId={jobId} />}
      </div>

      {confirmCalls !== undefined && (
        <ConfirmDialog
          title={WORD_TEXT.confirmTitle}
          body={typeof confirmCalls === "number" ? WORD_TEXT.confirmBody(confirmCalls) : undefined}
          confirmText={WORD_TEXT.confirmButton}
          onClose={() => setConfirmCalls(undefined)}
          onConfirm={async () => {
            try {
              await send(true);
            } catch (e) {
              setConfirmCalls(undefined);
              setError(e instanceof ApiError ? wordErrorText(e) : errorText(e));
            }
          }}
        />
      )}
    </section>
  );
}
