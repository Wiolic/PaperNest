import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { client, unwrap } from "../api/client";
import { ApiError, isConfirmationRequired } from "../api/errors";
import { qk } from "../api/queries";
import { AsyncButton } from "../components/AsyncButton";
import { CiteResult } from "../components/CiteResult";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorBanner } from "../components/ErrorBanner";
import { JobProgress } from "../components/JobProgress";
import { emptySelection, SelectionFields, toSelection, type SelectionDraft } from "../components/SelectionFields";
import { StatusTag } from "../components/StatusTag";
import { useToast } from "../components/Toasts";
import { parseCiteResult } from "../lib/citeResult";
import { errorText } from "../lib/errorText";
import { formatDateTime } from "../lib/format";
import { CITE_TEXT, COMMON_TEXT, UI_TEXT } from "../text";

type Mode = "sentence" | "paragraph";

const splitList = (s: string): string[] =>
  s
    .split(/[,，\n]/)
    .map((x) => x.trim())
    .filter(Boolean);

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

/** 一个引文献任务：运行中显示进度，成功后渲染结果，失败显示错误。 */
function CiteJob({ jobId }: { jobId: string }) {
  const job = useQuery({
    queryKey: qk.job(jobId),
    queryFn: () => unwrap(client.GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  if (job.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (job.isError) return <ErrorBanner>{errorText(job.error)}</ErrorBanner>;
  const j = job.data;
  if (!TERMINAL.has(j.status)) return <JobProgress jobId={jobId} />;
  if (j.status === "succeeded") {
    const parsed = parseCiteResult(j.result);
    return parsed ? <CiteResult result={parsed} /> : <ErrorBanner tone="warn">{CITE_TEXT.jobFailed}</ErrorBanner>;
  }
  const message = typeof j.error?.message === "string" ? j.error.message : null;
  return (
    <ErrorBanner tone={j.status === "cancelled" ? "warn" : "danger"}>
      {message ?? (j.status === "cancelled" ? CITE_TEXT.jobCancelled : CITE_TEXT.jobFailed)}
    </ErrorBanner>
  );
}

function RecentJobs({ onOpen, current }: { onOpen: (id: string) => void; current: string | null }) {
  const q = useQuery({
    queryKey: [...qk.jobs, "list", "cite"],
    queryFn: () => unwrap(client.GET("/api/v1/jobs", { params: { query: { kind: "cite", limit: 5 } } })),
  });
  const rows = (q.data ?? []).slice(0, 5);
  return (
    <section className="card">
      <h4>{CITE_TEXT.recent}</h4>
      {q.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {q.isError && <div className="error-text">{errorText(q.error)}</div>}
      {q.isSuccess && rows.length === 0 && <div className="muted">{CITE_TEXT.recentNone}</div>}
      <ul className="plain-list">
        {rows.map((j) => {
          const text = typeof j.params?.text === "string" ? j.params.text : "";
          return (
            <li key={j.id} className="row-between">
              <span>
                {formatDateTime(j.created_at)} <StatusTag status={j.status} />{" "}
                <span className="muted">{text.slice(0, 30)}</span>
              </span>
              <button type="button" disabled={current === j.id} onClick={() => onOpen(j.id)}>
                {CITE_TEXT.recentOpen}
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export default function Cite() {
  const qc = useQueryClient();
  const toast = useToast();
  const [text, setText] = useState("");
  const [mode, setMode] = useState<Mode>("sentence");
  const [keywords, setKeywords] = useState("");
  const [maxCandidates, setMaxCandidates] = useState("30");
  const [selection, setSelection] = useState<SelectionDraft>(emptySelection);
  const [error, setError] = useState<string | null>(null);
  const [confirmDetails, setConfirmDetails] = useState<Record<string, unknown> | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);

  const send = async (confirm: boolean): Promise<void> => {
    const max = Number.parseInt(maxCandidates, 10);
    const r = await unwrap(
      client.POST("/api/v1/cite", {
        body: {
          text,
          mode,
          keywords: splitList(keywords),
          selection: toSelection(selection),
          max_candidates: Number.isNaN(max) ? 30 : max,
          confirm,
        },
      }),
    );
    setConfirmDetails(null);
    setJobId(r.job_id);
    toast({
      text: UI_TEXT.jobStarted("引文献"),
      kind: "info",
      action: { label: UI_TEXT.viewJob, to: `/jobs/${r.job_id}` },
    });
    void qc.invalidateQueries({ queryKey: [...qk.jobs] });
  };

  const start = async (): Promise<void> => {
    setError(null);
    if (!text.trim()) {
      setError(CITE_TEXT.needText);
      return;
    }
    try {
      await send(false);
    } catch (e) {
      if (isConfirmationRequired(e)) setConfirmDetails(e.details);
      else setError(errorText(e));
    }
  };

  const estimated = confirmDetails?.estimated_calls;

  return (
    <div className="page-stack">
      <RecentJobs onOpen={setJobId} current={jobId} />

      <div className="cite-layout">
        <div className="form-stack">
          <label>
            {CITE_TEXT.textLabel}
            <textarea
              className="cite-text"
              rows={10}
              value={text}
              placeholder={CITE_TEXT.textPlaceholder}
              onChange={(e) => setText(e.target.value)}
            />
          </label>
          <fieldset className="chip-fieldset">
            <legend>{CITE_TEXT.mode}</legend>
            <label className="inline-check">
              <input type="radio" name="cite-mode" checked={mode === "sentence"} onChange={() => setMode("sentence")} />
              {CITE_TEXT.modeSentence}
            </label>
            <label className="inline-check">
              <input
                type="radio"
                name="cite-mode"
                checked={mode === "paragraph"}
                onChange={() => setMode("paragraph")}
              />
              {CITE_TEXT.modeParagraph}
            </label>
          </fieldset>
          <label>
            {CITE_TEXT.keywords}
            <input value={keywords} onChange={(e) => setKeywords(e.target.value)} />
          </label>
          <label>
            {CITE_TEXT.maxCandidates}
            <input
              inputMode="numeric"
              value={maxCandidates}
              onChange={(e) => setMaxCandidates(e.target.value)}
            />
          </label>
          <details>
            <summary>{CITE_TEXT.selectionTitle}</summary>
            <SelectionFields value={selection} onChange={setSelection} />
          </details>
          {error && <ErrorBanner>{error}</ErrorBanner>}
          <div>
            <AsyncButton className="primary" onClick={start}>
              {CITE_TEXT.start}
            </AsyncButton>
          </div>
        </div>

        <div>{jobId && <CiteJob key={jobId} jobId={jobId} />}</div>
      </div>

      {confirmDetails && (
        <ConfirmDialog
          title={CITE_TEXT.confirmTitle}
          body={typeof estimated === "number" ? CITE_TEXT.confirmBody(estimated) : undefined}
          details={typeof estimated === "number" ? null : confirmDetails}
          confirmText={CITE_TEXT.confirmButton}
          onClose={() => setConfirmDetails(null)}
          onConfirm={async () => {
            try {
              await send(true);
            } catch (e) {
              setConfirmDetails(null);
              setError(e instanceof ApiError ? e.message : errorText(e));
            }
          }}
        />
      )}
    </div>
  );
}
