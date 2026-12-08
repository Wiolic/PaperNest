import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { JobLogEvent } from "../api/sse";
import { AssistPanel, isAssistLive } from "../components/AssistPanel";
import { AsyncButton } from "../components/AsyncButton";
import { ErrorBanner } from "../components/ErrorBanner";
import { JobProgress } from "../components/JobProgress";
import { JsonFold } from "../components/JsonFold";
import { StatusTag } from "../components/StatusTag";
import { useToast } from "../components/Toasts";
import { COMMON_TEXT, ERROR_TEXT, JOBS_TEXT, jobKindLabel } from "../text";

const BOTTOM_SLACK = 8;

/** 按任务种类分派 live 快照的专门渲染器；目前只有 acquire_assist（任务页自带取消，面板不再放"结束本次"）。 */
function renderLive(kind: string, live: Record<string, unknown>): ReactNode {
  if (kind === "acquire_assist" && isAssistLive(live)) return <AssistPanel live={live} />;
  return <JsonFold title={JOBS_TEXT.live} value={live} open />;
}

function LogBox({ initial, live }: { initial: JobLogEvent[]; live: JobLogEvent[] }) {
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const [atBottom, setAtBottom] = useState(true);

  // 初始日志与 SSE 日志按 seq 去重合并
  const bySeq = new Map<number, JobLogEvent>();
  for (const l of [...initial, ...live]) bySeq.set(l.seq, l);
  const lines = [...bySeq.values()].sort((a, b) => a.seq - b.seq);

  useEffect(() => {
    const el = box.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [lines.length]);

  const onScroll = () => {
    const el = box.current;
    if (!el) return;
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight <= BOTTOM_SLACK;
    stick.current = bottom;
    setAtBottom(bottom);
  };
  const toLatest = () => {
    const el = box.current;
    if (el) el.scrollTop = el.scrollHeight;
    stick.current = true;
    setAtBottom(true);
  };

  return (
    <div className="log-wrap">
      <div className="log-box" ref={box} onScroll={onScroll} data-testid="job-log">
        {lines.length === 0 ? (
          <span className="muted">{JOBS_TEXT.noLogs}</span>
        ) : (
          lines.map((l) => <div key={l.seq}>{l.text}</div>)
        )}
      </div>
      {!atBottom && (
        <button type="button" onClick={toLatest}>
          {JOBS_TEXT.backToLatest}
        </button>
      )}
    </div>
  );
}

function Detail({ id }: { id: string }) {
  const navigate = useNavigate();
  const toast = useToast();
  const job = useQuery({
    queryKey: [...qk.job(id)],
    queryFn: () => unwrap(client.GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: id } } })),
  });
  const logs = useQuery({
    queryKey: [...qk.job(id), "logs"],
    queryFn: () =>
      unwrap(client.GET("/api/v1/jobs/{job_id}/logs", { params: { path: { job_id: id } } })),
    staleTime: Infinity,
  });
  // SSE 只由 JobProgress 开一条连接；日志与快照经回调透传
  const [liveLogs, setLiveLogs] = useState<JobLogEvent[]>([]);
  const [snapshot, setSnapshot] = useState<Record<string, unknown> | null>(null);
  const onLog = useCallback((e: JobLogEvent) => setLiveLogs((xs) => [...xs, e]), []);

  const resume = async () => {
    try {
      const r = await unwrap(
        client.POST("/api/v1/jobs/{job_id}/resume", { params: { path: { job_id: id } } }),
      );
      toast({
        text: JOBS_TEXT.resumed(jobKindLabel(job.data?.kind ?? "")),
        kind: "ok",
        action: { label: "查看", to: `/jobs/${r.job_id}` },
      });
      navigate(`/jobs/${r.job_id}`);
    } catch (e) {
      toast({ text: e instanceof ApiError ? e.message : ERROR_TEXT.unknown, kind: "error" });
    }
  };

  if (job.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (job.isError) {
    const notFound = job.error instanceof ApiError && job.error.status === 404;
    return (
      <div className="page-stack">
        <ErrorBanner>
          {notFound
            ? JOBS_TEXT.notFound
            : job.error instanceof ApiError
              ? job.error.message
              : ERROR_TEXT.unknown}
        </ErrorBanner>
        <Link to="/jobs">{JOBS_TEXT.back}</Link>
      </div>
    );
  }
  const j = job.data;
  const live = snapshot ?? j.live ?? null;
  const err = j.error ?? null;
  const errMessage = err && typeof err.message === "string" ? err.message : null;

  return (
    <div className="page-stack">
      <div>
        <Link to="/jobs">{JOBS_TEXT.back}</Link>
      </div>
      <h3>
        {jobKindLabel(j.kind)} <StatusTag status={j.status} />
      </h3>

      <JsonFold title={JOBS_TEXT.params} value={j.params} />
      <JobProgress jobId={id} onLog={onLog} onSnapshot={setSnapshot} />
      {j.status === "interrupted" && (
        <div>
          <AsyncButton onClick={resume}>{JOBS_TEXT.resume}</AsyncButton>
        </div>
      )}

      {err && (
        <div className="page-stack">
          <ErrorBanner>{errMessage ?? JOBS_TEXT.error}</ErrorBanner>
          <JsonFold title={JOBS_TEXT.errorDetails} value={err.details ?? err} />
        </div>
      )}

      <section>
        <h4>{JOBS_TEXT.logs}</h4>
        <LogBox initial={logs.data ?? []} live={liveLogs} />
      </section>

      {live && renderLive(j.kind, live)}
      {j.result != null && <JsonFold title={JOBS_TEXT.result} value={j.result} />}
    </div>
  );
}

export default function JobDetail() {
  const { id } = useParams<{ id: string }>();
  // key：续跑跳到新任务时重置日志与快照状态
  return id ? <Detail key={id} id={id} /> : null;
}
