import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { client, unwrap } from "../../api/client";
import { ApiError } from "../../api/errors";
import { pollEvery, qk } from "../../api/queries";
import type { components } from "../../api/schema";
import { AsyncButton } from "../../components/AsyncButton";
import { EmptyState } from "../../components/EmptyState";
import { ErrorBanner } from "../../components/ErrorBanner";
import { JobProgress } from "../../components/JobProgress";
import { Modal } from "../../components/Modal";
import { useToast } from "../../components/Toasts";
import { errorText } from "../../lib/errorText";
import { formatDateTime } from "../../lib/format";
import { COMMON_TEXT, DISCOVER_TEXT, UI_TEXT } from "../../text";

type Run = components["schemas"]["DiscoveryRun"];
type Plan = components["schemas"]["DiscoverPlan"];
type Mode = "auto" | "incremental" | "backfill";

const poll = pollEvery(5000);

export function countsLine(run: Run): string {
  const c = run.counts ?? {};
  const n = (k: string) => (typeof c[k] === "number" ? (c[k] as number) : 0);
  if (typeof c.total !== "number") return "—";
  return DISCOVER_TEXT.countsLine(n("total"), n("new"), n("in_library"));
}

function PlanView({ plan }: { plan: Plan }) {
  const tooWide = plan.estimated.filter((e) => e.too_wide);
  const unresolved = plan.journals.filter((j) => j.how === "unresolved");
  return (
    <div className="page-stack">
      <div>
        {DISCOVER_TEXT.planRange(plan.from_date, plan.to_date)}（{DISCOVER_TEXT.runModes[plan.mode] ?? plan.mode}）
      </div>
      <div>{DISCOVER_TEXT.planRequests(plan.requests_estimate)}</div>
      <div className="muted">{plan.advances_watermark ? DISCOVER_TEXT.planAdvances : DISCOVER_TEXT.planNoAdvance}</div>
      {plan.estimated.length > 0 && (
        <details>
          <summary>{DISCOVER_TEXT.planQueries}</summary>
          <ul>
            {plan.estimated.map((e) => (
              <li key={e.query}>
                {e.query}（{e.count}）
              </li>
            ))}
          </ul>
        </details>
      )}
      {tooWide.length > 0 && (
        <div className="warn-text">
          {DISCOVER_TEXT.planTooWide}：{tooWide.map((e) => e.query).join("、")}
        </div>
      )}
      {unresolved.length > 0 && (
        <div className="warn-text">
          {DISCOVER_TEXT.planUnresolved}：{unresolved.map((j) => j.name).join("、")}
        </div>
      )}
      {(plan.warnings ?? []).map((w, i) => (
        <div key={i} className="warn-text">
          {w}
        </div>
      ))}
    </div>
  );
}

/** 新查新：先选领域与模式，预估请求数，确认后才建任务。 */
function NewRunDialog({
  fields,
  initialField,
  onClose,
  onStarted,
}: {
  fields: string[];
  initialField: string;
  onClose: () => void;
  onStarted: (jobId: string) => void;
}) {
  const toast = useToast();
  const [field, setField] = useState(initialField);
  const [mode, setMode] = useState<Mode>("auto");
  const [since, setSince] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [error, setError] = useState<string | null>(null);

  const body = (): components["schemas"]["DiscoverParams"] => ({
    field,
    mode,
    ...(mode === "backfill" && since.trim() ? { since: since.trim() } : {}),
  });

  const estimate = async () => {
    setError(null);
    try {
      setPlan(await unwrap(client.POST("/api/v1/discovery/plan", { body: body() })));
    } catch (e) {
      setError(errorText(e));
    }
  };

  const start = async () => {
    setError(null);
    try {
      const r = await unwrap(client.POST("/api/v1/discovery/runs", { body: body() }));
      toast({
        text: UI_TEXT.jobStarted(DISCOVER_TEXT.runStarted),
        kind: "info",
        action: { label: UI_TEXT.viewJob, to: `/jobs/${r.job_id}` },
      });
      onStarted(r.job_id);
      onClose();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <Modal
      title={DISCOVER_TEXT.newRunTitle}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            {UI_TEXT.cancel}
          </button>
          {plan ? (
            <>
              <button type="button" onClick={() => setPlan(null)}>
                {DISCOVER_TEXT.backToForm}
              </button>
              <AsyncButton className="primary" onClick={start}>
                {DISCOVER_TEXT.startRun}
              </AsyncButton>
            </>
          ) : (
            <AsyncButton className="primary" disabled={!field} onClick={estimate}>
              {DISCOVER_TEXT.estimate}
            </AsyncButton>
          )}
        </>
      }
    >
      {plan ? (
        <PlanView plan={plan} />
      ) : (
        <div className="form-stack">
          <label>
            {DISCOVER_TEXT.pickField}
            <select value={field} onChange={(e) => setField(e.target.value)}>
              {fields.map((f) => (
                <option key={f} value={f}>
                  {f}
                </option>
              ))}
            </select>
          </label>
          <label>
            {DISCOVER_TEXT.pickMode}
            <select value={mode} onChange={(e) => setMode(e.target.value as Mode)}>
              {(["auto", "incremental", "backfill"] as const).map((m) => (
                <option key={m} value={m}>
                  {DISCOVER_TEXT.runModes[m]}
                </option>
              ))}
            </select>
          </label>
          {mode === "backfill" && (
            <label>
              {DISCOVER_TEXT.since}
              <input value={since} placeholder="2024-01-01" onChange={(e) => setSince(e.target.value)} />
            </label>
          )}
        </div>
      )}
      {error && (
        <div className="error-text" role="alert">
          {error}
        </div>
      )}
    </Modal>
  );
}

export default function RunsTab() {
  const [, setParams] = useSearchParams();
  const [dialog, setDialog] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);

  const fields = useQuery({
    queryKey: [...qk.discovery, "fields"],
    queryFn: () => unwrap(client.GET("/api/v1/discovery/fields")),
  });
  const marks = useQuery({
    queryKey: [...qk.discovery, "watermarks"],
    queryFn: () => unwrap(client.GET("/api/v1/discovery/watermarks")),
  });
  const runs = useQuery({
    queryKey: [...qk.discovery, "runs"],
    queryFn: () => unwrap(client.GET("/api/v1/discovery/runs", { params: { query: { limit: 50 } } })),
    refetchInterval: (query) => (query.state.data?.some((r) => r.status === "running") ? poll() : false),
  });

  const sortedRuns = [...(runs.data ?? [])].sort((a, b) => b.started_at.localeCompare(a.started_at));
  const lastRunOf = (field: string) => sortedRuns.find((r) => r.field === field);
  const markOf = (field: string, fallback: string | null) =>
    marks.data?.find((m) => m.field === field)?.last_scanned ?? fallback;

  const openRun = (id: string) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        p.set("tab", "hits");
        p.set("run", id);
        return p;
      },
      { replace: true },
    );

  const fieldNames = (fields.data ?? []).map((f) => f.name);
  const firstError = [fields, runs].find((q) => q.isError)?.error;

  return (
    <div className="page-stack">
      <div className="row-between">
        <h3>{DISCOVER_TEXT.fields}</h3>
        <button type="button" className="primary" disabled={fieldNames.length === 0} onClick={() => setDialog(true)}>
          {DISCOVER_TEXT.newRun}
        </button>
      </div>

      {jobId && <JobProgress key={jobId} jobId={jobId} />}

      {(fields.isPending || runs.isPending) && !firstError && <div className="muted">{COMMON_TEXT.loading}</div>}
      {firstError !== undefined && (
        <ErrorBanner>{firstError instanceof ApiError ? firstError.message : errorText(firstError)}</ErrorBanner>
      )}

      {fields.isSuccess && fields.data.length === 0 && <EmptyState text={DISCOVER_TEXT.runsEmpty} />}
      {fields.isSuccess && fields.data.length > 0 && (
        <table className="jobs-table">
          <thead>
            <tr>
              <th>{DISCOVER_TEXT.colField}</th>
              <th>{DISCOVER_TEXT.colWatermark}</th>
              <th>{DISCOVER_TEXT.colLastRun}</th>
            </tr>
          </thead>
          <tbody>
            {fields.data.map((f) => {
              const last = lastRunOf(f.name);
              return (
                <tr key={f.name}>
                  <td>
                    {f.name}
                    {f.description && <div className="muted">{f.description}</div>}
                  </td>
                  <td>{markOf(f.name, f.last_scanned) ?? "—"}</td>
                  <td>{last ? formatDateTime(last.started_at) : DISCOVER_TEXT.neverRun}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      <h3>{DISCOVER_TEXT.runs}</h3>
      {runs.isSuccess && sortedRuns.length === 0 && <EmptyState text={DISCOVER_TEXT.runsEmpty} />}
      {sortedRuns.length > 0 && (
        <table className="jobs-table clickable-rows">
          <thead>
            <tr>
              <th>{DISCOVER_TEXT.colTime}</th>
              <th>{DISCOVER_TEXT.colField}</th>
              <th>{DISCOVER_TEXT.colMode}</th>
              <th>{DISCOVER_TEXT.colStatus}</th>
              <th>{DISCOVER_TEXT.colCounts}</th>
            </tr>
          </thead>
          <tbody>
            {sortedRuns.map((r) => (
              <tr key={r.id} onClick={() => openRun(r.id)}>
                <td>
                  {/* 点击冒泡到整行；按钮只为键盘可达 */}
                  <button type="button" className="link-button">
                    {formatDateTime(r.started_at)}
                  </button>
                </td>
                <td>{r.field}</td>
                <td>{DISCOVER_TEXT.runModes[r.mode] ?? r.mode}</td>
                <td>{DISCOVER_TEXT.runStatus[r.status ?? "running"] ?? r.status}</td>
                <td>{countsLine(r)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {dialog && (
        <NewRunDialog
          fields={fieldNames}
          initialField={fieldNames[0] ?? ""}
          onClose={() => setDialog(false)}
          onStarted={(id) => setJobId(id)}
        />
      )}
    </div>
  );
}
