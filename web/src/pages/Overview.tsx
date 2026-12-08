import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { DropZone } from "../components/DropZone";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { useIngestFlow } from "../components/IngestFlow";
import { JobProgress } from "../components/JobProgress";
import { PaperCard } from "../components/PaperCard";
import { COMMON_TEXT, ERROR_TEXT, OVERVIEW_TEXT } from "../text";

type Overview = components["schemas"]["Overview"];
const MAX_JOBS = 3;

function usageLine(rows: Overview["usage_7d"]): string {
  const byTier = new Map<string, { calls: number; tokens: number }>();
  for (const r of rows) {
    const t = byTier.get(r.tier) ?? { calls: 0, tokens: 0 };
    t.calls += r.calls;
    t.tokens += r.prompt_tokens + r.completion_tokens;
    byTier.set(r.tier, t);
  }
  if (byTier.size === 0) return OVERVIEW_TEXT.usageNone;
  return [...byTier]
    .map(([tier, t]) => OVERVIEW_TEXT.usageTier(tier, t.calls, t.tokens))
    .join("；");
}

function StatCard({ to, label, value, sub }: { to: string; label: string; value: number; sub?: string }) {
  return (
    <Link to={to} className="card stat-card">
      <span className="muted">{label}</span>
      <span className="num">{value}</span>
      {sub && <span className="muted">{sub}</span>}
    </Link>
  );
}

export default function OverviewPage() {
  // 与 /ingest 同一套预览入库流程；运行中的任务下面已列出，这里不重复画进度条
  const ingest = useIngestFlow({ showProgress: false });
  const ov = useQuery({
    queryKey: [...qk.overview],
    queryFn: () => unwrap(client.GET("/api/v1/overview")),
  });
  // 与顶栏 JobIndicator 同键同函数，共用缓存
  const active = useQuery({
    queryKey: [...qk.jobsActive],
    queryFn: () =>
      unwrap(client.GET("/api/v1/jobs", { params: { query: { status: ["running", "queued"] } } })),
  });

  if (ov.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (ov.isError) {
    return (
      <ErrorBanner>{ov.error instanceof ApiError ? ov.error.message : ERROR_TEXT.unknown}</ErrorBanner>
    );
  }
  const d = ov.data;
  const jobs = active.data ?? [];

  return (
    <div className="page-stack">
      {!d.llm_key_set && (
        <ErrorBanner tone="warn">
          {OVERVIEW_TEXT.noKey} <Link to="/settings/key">{OVERVIEW_TEXT.goSettings}</Link>
        </ErrorBanner>
      )}

      <div className="stat-cards">
        <StatCard
          to="/library"
          label={OVERVIEW_TEXT.cardPapers}
          value={d.papers_total}
          sub={OVERVIEW_TEXT.cardPapersSub(d.papers_with_pdf)}
        />
        <StatCard to="/ingest" label={OVERVIEW_TEXT.cardInbox} value={d.inbox_files} />
        <StatCard to="/ingest" label={OVERVIEW_TEXT.cardReviews} value={d.reviews_open} />
        <StatCard to="/settings/vocab" label={OVERVIEW_TEXT.cardKeywords} value={d.keywords_total} />
        <StatCard to="/discover" label={OVERVIEW_TEXT.cardWanted} value={d.wanted_counts.wanted ?? 0} />
      </div>

      <div className="page-stack">
        <DropZone large />
        <div>
          <button
            type="button"
            className={d.inbox_files > 0 ? "primary" : undefined}
            disabled={d.inbox_files === 0}
            onClick={ingest.openPreview}
          >
            {OVERVIEW_TEXT.previewIngest}
          </button>
        </div>
        {ingest.node}
      </div>

      <section>
        <h3>{OVERVIEW_TEXT.recent}</h3>
        {d.recent.length === 0 ? (
          <EmptyState text={OVERVIEW_TEXT.noRecent} />
        ) : (
          d.recent.map((p) => <PaperCard key={p.citekey} paper={p} compact />)
        )}
      </section>

      {jobs.length > 0 && (
        <section className="page-stack">
          <h3>{OVERVIEW_TEXT.runningJobs}</h3>
          {jobs.slice(0, MAX_JOBS).map((j) => (
            <JobProgress key={j.id} jobId={j.id} />
          ))}
          {jobs.length > MAX_JOBS && (
            <Link to="/jobs">{OVERVIEW_TEXT.moreJobs(jobs.length - MAX_JOBS)}</Link>
          )}
        </section>
      )}

      <div className="muted">
        {OVERVIEW_TEXT.usageTitle}：{usageLine(d.usage_7d)}
      </div>
    </div>
  );
}
