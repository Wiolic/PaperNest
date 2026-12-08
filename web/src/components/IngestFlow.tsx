import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import type { JobStatusEvent } from "../api/sse";
import { ERROR_TEXT, INGEST_TEXT, ingestSkipLabel, jobStatusLabel, UI_TEXT } from "../text";
import { AsyncButton } from "./AsyncButton";
import { CitekeyLink } from "./CitekeyLink";
import { JobProgress } from "./JobProgress";
import { Modal } from "./Modal";
import { useToast } from "./Toasts";

type IngestParams = components["schemas"]["IngestParams"];
type PlanFile = components["schemas"]["PlanFile"];

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

const isProcessed = (f: PlanFile) => f.role === "main" && f.status === "pending";

function PreviewDialog({ onClose, onStarted }: { onClose: () => void; onStarted: (jobId: string) => void }) {
  const toast = useToast();
  const [includeNonJournal, setIncludeNonJournal] = useState(false);
  const [limitText, setLimitText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const limitDebounced = useDebounced(limitText, 300);

  const limit = Number(limitDebounced);
  const params: IngestParams = {
    recursive: true,
    // 勾选 = 本次把非学术文献也入库（skip_non_journal=false）；不勾 = 沿用库配置
    ...(includeNonJournal ? { skip_non_journal: false } : {}),
    ...(Number.isInteger(limit) && limit > 0 ? { limit } : {}),
  };

  const plan = useQuery({
    queryKey: [...qk.inbox, "plan", params],
    queryFn: () => unwrap(client.POST("/api/v1/ingest/plan", { body: params })),
    gcTime: 0,
    staleTime: 0,
  });
  const files = plan.data?.files ?? [];
  const todo = files.filter(isProcessed);
  const skipped = files.filter((f) => !isProcessed(f));

  const start = async () => {
    setError(null);
    try {
      const r = await unwrap(client.POST("/api/v1/ingest", { body: params }));
      toast({
        text: UI_TEXT.jobStarted("入库"),
        kind: "info",
        action: { label: UI_TEXT.viewJob, to: `/jobs/${r.job_id}` },
      });
      onStarted(r.job_id);
      onClose();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : ERROR_TEXT.unknown);
    }
  };

  return (
    <Modal
      title={INGEST_TEXT.previewTitle}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            {UI_TEXT.cancel}
          </button>
          <AsyncButton className="primary" disabled={!plan.data || todo.length === 0} onClick={start}>
            {INGEST_TEXT.start}
          </AsyncButton>
        </>
      }
    >
      <div className="filter-row">
        <label>
          <input
            type="checkbox"
            checked={includeNonJournal}
            onChange={(e) => setIncludeNonJournal(e.target.checked)}
          />{" "}
          {INGEST_TEXT.includeNonJournal}
        </label>
        <label>
          {INGEST_TEXT.limit}{" "}
          <input
            type="number"
            min={1}
            className="year-input"
            aria-label={INGEST_TEXT.limit}
            value={limitText}
            onChange={(e) => setLimitText(e.target.value)}
          />{" "}
          {INGEST_TEXT.limitUnit}
        </label>
      </div>
      {plan.isPending && <p className="muted">{UI_TEXT.planLoading}</p>}
      {plan.isError && (
        <p className="error-text">{plan.error instanceof ApiError ? plan.error.message : ERROR_TEXT.unknown}</p>
      )}
      {plan.data && (
        <>
          <p>
            <strong>{todo.length > 0 ? INGEST_TEXT.willProcess(todo.length) : INGEST_TEXT.nothingToDo}</strong>
            {todo.length > 0 && <span className="muted">；{INGEST_TEXT.estimate(plan.data.llm_calls_estimate)}</span>}
          </p>
          <ul className="file-list">
            {todo.map((f) => (
              <li key={f.path}>{f.name}</li>
            ))}
          </ul>
          {skipped.length > 0 && (
            <div className="warn-text">
              <strong>{INGEST_TEXT.willSkip(skipped.length)}</strong>
              <ul className="file-list">
                {skipped.map((f) => (
                  <li key={f.path}>
                    {f.name}：{f.detail || ingestSkipLabel(f.reason || f.status)}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
    </Modal>
  );
}

interface Report {
  ingested?: { citekey: string }[];
  duplicates?: unknown[];
  review?: unknown[];
  errors?: { source?: string; path?: string; message?: string }[];
  skipped?: { source?: string; path?: string; reason?: string; detail?: string }[];
}

const SHOW_MAX = 20;

const baseName = (x: { source?: string; path?: string }): string => {
  const raw = x.source || x.path || "";
  return raw.split(/[\/]/).pop() || raw;
};

function DetailList({ lines, jobId, onClose }: { lines: string[]; jobId: string | null; onClose: () => void }) {
  if (lines.length === 0) return null;
  const more = lines.length - SHOW_MAX;
  return (
    <>
      <ul className="file-list">
        {lines.slice(0, SHOW_MAX).map((t, i) => (
          <li key={i}>{t}</li>
        ))}
      </ul>
      {more > 0 &&
        (jobId ? (
          <p className="muted">
            {INGEST_TEXT.moreItems(more)}{" "}
            <Link to={`/jobs/${encodeURIComponent(jobId)}`} onClick={onClose}>
              {INGEST_TEXT.viewJobDetail}
            </Link>
          </p>
        ) : (
          <p className="muted">{INGEST_TEXT.moreItems(more)}</p>
        ))}
    </>
  );
}

function SummaryDialog({ event, jobId, onClose }: { event: JobStatusEvent; jobId: string | null; onClose: () => void }) {
  const r = (event.result && typeof event.result === "object" ? event.result : {}) as Report;
  const ingested = r.ingested ?? [];
  const errMsg =
    event.error && typeof event.error === "object" && typeof (event.error as { message?: unknown }).message === "string"
      ? ((event.error as { message: string }).message)
      : null;
  return (
    <Modal
      title={INGEST_TEXT.summaryTitle}
      onClose={onClose}
      actions={
        <button type="button" className="primary" onClick={onClose}>
          {UI_TEXT.close}
        </button>
      }
    >
      {event.status !== "succeeded" && (
        <p className="warn-text">
          {INGEST_TEXT.summaryNotDone(jobStatusLabel(event.status))}
          {errMsg ? `：${errMsg}` : ""}
        </p>
      )}
      <p>
        {INGEST_TEXT.summaryIngested(ingested.length)}；{INGEST_TEXT.summaryDuplicates((r.duplicates ?? []).length)}；
        {INGEST_TEXT.summaryReview((r.review ?? []).length)}；{INGEST_TEXT.summaryErrors((r.errors ?? []).length)}
      </p>
      {(r.errors ?? []).length > 0 && (
        <>
          <strong>{INGEST_TEXT.errorsHeading}</strong>
          <DetailList
            lines={(r.errors ?? []).map((x) => `${baseName(x)}：${x.message ?? ""}`)}
            jobId={jobId}
            onClose={onClose}
          />
        </>
      )}
      {(r.skipped ?? []).length > 0 && (
        <>
          <strong>{INGEST_TEXT.skippedHeading}</strong>
          <DetailList
            lines={(r.skipped ?? []).map((x) => `${baseName(x)}：${x.detail || ingestSkipLabel(x.reason ?? "")}`)}
            jobId={jobId}
            onClose={onClose}
          />
        </>
      )}
      {ingested.length > 0 && (
        <ul className="file-list">
          {ingested.map((it) => (
            // 点 citekey 会打开阅读窗格；先收起本对话框，免得窗格被遮住
            <li key={it.citekey} onClickCapture={onClose}>
              <CitekeyLink citekey={it.citekey} />
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

/**
 * 预览入库 → 开始入库任务 → 进度 → 结果摘要（规格 09 第 6.4 节）。总览与 /ingest 共用。
 * `node` 放进页面任意位置；`showProgress=false` 时进度条不显示（页面自己已列出运行中的任务），但仍监听结束。
 */
export function useIngestFlow({ showProgress = true }: { showProgress?: boolean } = {}): {
  openPreview: () => void;
  node: ReactNode;
} {
  const [previewing, setPreviewing] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [summary, setSummary] = useState<JobStatusEvent | null>(null);

  const node = (
    <>
      {jobId && (
        <div className={showProgress ? undefined : "visually-hidden"}>
          <JobProgress jobId={jobId} key={jobId} onFinished={(e) => setSummary(e)} />
        </div>
      )}
      {previewing && <PreviewDialog onClose={() => setPreviewing(false)} onStarted={setJobId} />}
      {summary && <SummaryDialog event={summary} jobId={jobId} onClose={() => setSummary(null)} />}
    </>
  );
  return { openPreview: () => setPreviewing(true), node };
}
