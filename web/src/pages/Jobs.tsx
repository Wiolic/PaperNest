import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { pollEvery, qk } from "../api/queries";
import { EmptyState } from "../components/EmptyState";
import { ErrorBanner } from "../components/ErrorBanner";
import { StatusTag } from "../components/StatusTag";
import { formatDateTime, formatDuration } from "../lib/format";
import { COMMON_TEXT, ERROR_TEXT, JOB_STATUS_LABELS, JOBS_TEXT, jobKindLabel } from "../text";

type Status = "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
const STATUSES = Object.keys(JOB_STATUS_LABELS) as Status[];
const poll = pollEvery(3000);

const isActive = (s: string) => s === "running" || s === "queued";

export default function Jobs() {
  const [selected, setSelected] = useState<Status[]>([]);
  const q = useQuery({
    queryKey: [...qk.jobs, "list", selected],
    queryFn: () =>
      unwrap(
        client.GET("/api/v1/jobs", {
          params: { query: { status: selected.length > 0 ? selected : undefined, limit: 200 } },
        }),
      ),
    refetchInterval: (query) => (query.state.data?.some((j) => isActive(j.status)) ? poll() : false),
  });

  const toggle = (s: Status) =>
    setSelected((xs) => (xs.includes(s) ? xs.filter((x) => x !== s) : [...xs, s]));

  const rows = [...(q.data ?? [])].sort((a, b) => {
    const pa = isActive(a.status) ? 0 : 1;
    const pb = isActive(b.status) ? 0 : 1;
    if (pa !== pb) return pa - pb;
    return b.created_at.localeCompare(a.created_at);
  });

  return (
    <div className="page-stack">
      <div className="filter-chips" role="group" aria-label={JOBS_TEXT.filterLabel}>
        <button type="button" aria-pressed={selected.length === 0} onClick={() => setSelected([])}>
          {JOBS_TEXT.filterAll}
        </button>
        {STATUSES.map((s) => (
          <button key={s} type="button" aria-pressed={selected.includes(s)} onClick={() => toggle(s)}>
            {JOB_STATUS_LABELS[s]}
          </button>
        ))}
      </div>

      {q.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {q.isError && (
        <ErrorBanner>{q.error instanceof ApiError ? q.error.message : ERROR_TEXT.unknown}</ErrorBanner>
      )}
      {q.isSuccess && rows.length === 0 && (
        <EmptyState text={selected.length > 0 ? JOBS_TEXT.emptyFiltered : JOBS_TEXT.empty} />
      )}
      {rows.length > 0 && (
        <table className="jobs-table">
          <thead>
            <tr>
              <th>{JOBS_TEXT.colKind}</th>
              <th>{JOBS_TEXT.colStatus}</th>
              <th>{JOBS_TEXT.colProgress}</th>
              <th>{JOBS_TEXT.colCreated}</th>
              <th>{JOBS_TEXT.colDuration}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((j) => (
              <tr key={j.id}>
                <td>
                  <Link to={`/jobs/${j.id}`}>{jobKindLabel(j.kind)}</Link>
                </td>
                <td>
                  <StatusTag status={j.status} />
                </td>
                <td>{j.progress_total > 0 ? `${j.progress_done}/${j.progress_total}` : "—"}</td>
                <td>{formatDateTime(j.created_at)}</td>
                <td>{formatDuration(j.started_at, j.finished_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
