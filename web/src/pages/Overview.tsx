import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { qk } from "../api/queries";
import type { components } from "../api/schema";
import { DropZone } from "../components/DropZone";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { JobProgress } from "../components/JobProgress";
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
  const navigate = useNavigate();
  const location = useLocation();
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

  const noteLink = (citekey: string) => {
    const p = new URLSearchParams(location.search);
    p.set("open", citekey);
    return { pathname: location.pathname, search: `?${p.toString()}` };
  };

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
        {/* 入库流程属第 3 段页面；这里先跳转到 /ingest */}
        <div>
          <button type="button" disabled={d.inbox_files === 0} onClick={() => navigate("/ingest")}>
            {OVERVIEW_TEXT.previewIngest}
          </button>
        </div>
      </div>

      <section>
        <h3>{OVERVIEW_TEXT.recent}</h3>
        {d.recent.length === 0 ? (
          <EmptyState text={OVERVIEW_TEXT.noRecent} />
        ) : (
          d.recent.map((p) => (
            <div key={p.citekey} className="paper-mini">
              <div>
                <div>{p.title}</div>
                <div className="muted">
                  {[p.journal, p.year, p.citekey].filter((x) => x !== null && x !== "").join(" · ")}
                </div>
              </div>
              <Link to={noteLink(p.citekey)}>{OVERVIEW_TEXT.note}</Link>
            </div>
          ))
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
