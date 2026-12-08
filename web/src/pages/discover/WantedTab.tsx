import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { client, unwrap } from "../../api/client";
import { pollEvery, qk } from "../../api/queries";
import type { components } from "../../api/schema";
import { AsyncButton } from "../../components/AsyncButton";
import { CitekeyLink } from "../../components/CitekeyLink";
import { EmptyState } from "../../components/EmptyState";
import { ErrorBanner } from "../../components/ErrorBanner";
import { ExtensionCard, useAcquireStatus } from "../../components/ExtensionCard";
import { JobProgress } from "../../components/JobProgress";
import { PlanApplyDialog } from "../../components/PlanApplyDialog";
import { useToast } from "../../components/Toasts";
import { errorText } from "../../lib/errorText";
import { COMMON_TEXT, DISCOVER_TEXT, outcomeLabel } from "../../text";
import { AssistDialog } from "./AssistDialog";
import { AssistSection } from "./AssistSection";

type Wanted = components["schemas"]["WantedItem"];
type AcquirePlan = components["schemas"]["AcquirePlan"];

const STATUS_ORDER = ["wanted", "downloading", "downloaded", "ingested", "failed", "dismissed"] as const;
const STATUS_REFRESH_MS = 30_000;

function StatusBar() {
  const q = useAcquireStatus(STATUS_REFRESH_MS);
  if (q.isPending) return <div className="card muted">{COMMON_TEXT.loading}</div>;
  if (q.isError) return <ErrorBanner>{DISCOVER_TEXT.statusError}</ErrorBanner>;
  const s = q.data;
  const nearLimit = s.daily_limit > 0 && s.today_institutional >= s.daily_limit * 0.8;
  return (
    <div className="card status-bar" aria-label={DISCOVER_TEXT.statusBar}>
      <span className={nearLimit ? "warn-text" : ""}>
        {DISCOVER_TEXT.institutionalToday(s.today_institutional, s.daily_limit)}
      </span>
      <span>{DISCOVER_TEXT.oaToday(s.today_oa)}</span>
      <span className="muted">{DISCOVER_TEXT.watchDir(s.watch_dir ?? "", s.watch_dir_exists === true)}</span>
      <ExtensionCard variant="compact" />
      {!s.contact_email_set && <span className="warn-text">{DISCOVER_TEXT.noEmail}</span>}
    </div>
  );
}

function OaDialog({
  ids,
  onClose,
  onJob,
}: {
  ids: string[];
  onClose: () => void;
  onJob: (id: string) => void;
}) {
  return (
    <PlanApplyDialog<AcquirePlan, { job_id: string }>
      title={DISCOVER_TEXT.oaTitle}
      plan={() =>
        unwrap(
          client.POST("/api/v1/acquire/plan", {
            body: { wanted_ids: ids, routes: ["oa"], ingest_after: true },
          }),
        )
      }
      renderPlan={(p) => (
        <div className="page-stack">
          <table className="jobs-table">
            <thead>
              <tr>
                <th>{DISCOVER_TEXT.colTitle}</th>
                <th>{DISCOVER_TEXT.colRoute}</th>
                <th>{DISCOVER_TEXT.colReason}</th>
              </tr>
            </thead>
            <tbody>
              {p.items.map((it) => (
                <tr key={it.wanted_id}>
                  <td>{it.title}</td>
                  <td>{DISCOVER_TEXT.routes[it.route] ?? it.route}</td>
                  <td>{it.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {(p.warnings ?? []).map((w, i) => (
            <div key={i} className="warn-text">
              {w}
            </div>
          ))}
        </div>
      )}
      apply={() =>
        unwrap(client.POST("/api/v1/acquire", { body: { wanted_ids: ids, routes: ["oa"], ingest_after: true } }))
      }
      onJob={onJob}
      onClose={onClose}
    />
  );
}

export default function WantedTab() {
  const qc = useQueryClient();
  const toast = useToast();
  const [, setParams] = useSearchParams();
  const [statuses, setStatuses] = useState<string[]>([]);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<"oa" | "assist" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [oaJob, setOaJob] = useState<string | null>(null);
  const [assistJob, setAssistJob] = useState<string | null>(null);

  const q = useQuery({
    queryKey: [...qk.wanted, "list", statuses],
    queryFn: () =>
      unwrap(client.GET("/api/v1/wanted", { params: { query: { status: statuses.length ? statuses : undefined } } })),
    refetchInterval: pollEvery(STATUS_REFRESH_MS),
  });

  const rows = q.data ?? [];
  const chosen = [...picked].filter((id) => rows.some((r) => r.id === id));

  const toggle = (id: string) =>
    setPicked((s) => {
      const n = new Set(s);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: [...qk.wanted] });
    void qc.invalidateQueries({ queryKey: [...qk.overview] });
  };

  const bulk = async (kind: "dismiss" | "reset") => {
    setError(null);
    try {
      if (kind === "dismiss") {
        const r = await unwrap(client.POST("/api/v1/wanted/dismiss", { body: { ids: chosen, keys: [], reason: "" } }));
        toast({ text: DISCOVER_TEXT.dismissedOk(r.length), kind: "ok", timeoutMs: 3000 });
      } else {
        const r = await unwrap(client.POST("/api/v1/wanted/reset", { body: { ids: chosen } }));
        toast({ text: DISCOVER_TEXT.resetOk(r.length), kind: "ok", timeoutMs: 3000 });
      }
      setPicked(new Set());
      refresh();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const toTab = () =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        p.set("tab", "hits");
        return p;
      },
      { replace: true },
    );

  const none = chosen.length === 0;

  return (
    <div className="page-stack">
      <StatusBar />
      <AssistSection startedJobId={assistJob} />
      {oaJob && <JobProgress key={oaJob} jobId={oaJob} />}

      <div className="row-between">
        <div className="filter-chips" role="group" aria-label={DISCOVER_TEXT.colStatus}>
          {STATUS_ORDER.map((s) => (
            <button
              key={s}
              type="button"
              aria-pressed={statuses.includes(s)}
              onClick={() => setStatuses((xs) => (xs.includes(s) ? xs.filter((x) => x !== s) : [...xs, s]))}
            >
              {DISCOVER_TEXT.wantedStatus[s]}
            </button>
          ))}
        </div>
        <div className="row-gap">
          <span className="muted">{DISCOVER_TEXT.selected(chosen.length)}</span>
          <button type="button" disabled={none} onClick={() => setDialog("oa")}>
            {DISCOVER_TEXT.downloadOa}
          </button>
          <button type="button" className="primary" disabled={none} onClick={() => setDialog("assist")}>
            {DISCOVER_TEXT.assist}
          </button>
          <AsyncButton disabled={none} onClick={() => bulk("dismiss")}>
            {DISCOVER_TEXT.dismiss}
          </AsyncButton>
          <AsyncButton disabled={none} onClick={() => bulk("reset")}>
            {DISCOVER_TEXT.reset}
          </AsyncButton>
        </div>
      </div>

      {error && <ErrorBanner>{error}</ErrorBanner>}
      {q.isPending && <div className="muted">{COMMON_TEXT.loading}</div>}
      {q.isError && <ErrorBanner>{errorText(q.error)}</ErrorBanner>}
      {q.isSuccess && rows.length === 0 && (
        <EmptyState text={DISCOVER_TEXT.wantedEmpty} action={{ label: DISCOVER_TEXT.wantedEmptyAction, onClick: toTab }} />
      )}
      {rows.length > 0 && (
        <table className="jobs-table">
          <thead>
            <tr>
              <th>
                <input
                  type="checkbox"
                  aria-label="全选"
                  checked={chosen.length === rows.length}
                  onChange={(e) => setPicked(e.target.checked ? new Set(rows.map((r) => r.id)) : new Set())}
                />
              </th>
              <th>{DISCOVER_TEXT.colTitle}</th>
              <th>{DISCOVER_TEXT.colJournal}</th>
              <th>{DISCOVER_TEXT.colYear}</th>
              <th>{DISCOVER_TEXT.colDoi}</th>
              <th>{DISCOVER_TEXT.colStatus}</th>
              <th>{DISCOVER_TEXT.colAttempts}</th>
              <th>{DISCOVER_TEXT.colReason}</th>
              <th>{DISCOVER_TEXT.colOa}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((w: Wanted) => {
              const st = w.status ?? "wanted";
              return (
                <tr key={w.id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`选择 ${w.title ?? w.id}`}
                      checked={picked.has(w.id)}
                      onChange={() => toggle(w.id)}
                    />
                  </td>
                  <td>
                    {w.title ?? w.doi ?? w.id}
                    {st === "ingested" && w.citekey && (
                      <>
                        {" "}
                        <CitekeyLink citekey={w.citekey} />
                      </>
                    )}
                  </td>
                  <td>{w.journal ?? "—"}</td>
                  <td>{w.year ?? "—"}</td>
                  <td className="mono">{w.doi ?? "—"}</td>
                  <td>{DISCOVER_TEXT.wantedStatus[st] ?? st}</td>
                  <td>{w.attempts ?? 0}</td>
                  <td>{st === "ingested" ? "" : outcomeLabel(w.failure_reason)}</td>
                  <td>{w.oa_url ? DISCOVER_TEXT.oa : ""}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      {dialog === "oa" && (
        <OaDialog
          ids={chosen}
          onClose={() => setDialog(null)}
          onJob={(id) => {
            setOaJob(id);
            setPicked(new Set());
          }}
        />
      )}
      {dialog === "assist" && (
        <AssistDialog
          wantedIds={chosen}
          onClose={() => setDialog(null)}
          onJob={(id) => {
            setAssistJob(id);
            setPicked(new Set());
          }}
        />
      )}
    </div>
  );
}
