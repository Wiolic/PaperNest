import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import type { components } from "../api/schema";
import type { JobStatusEvent } from "../api/sse";
import { ERROR_TEXT, jobStatusLabel, URL_INGEST_TEXT as T } from "../text";
import { AsyncButton } from "./AsyncButton";
import { CitekeyLink } from "./CitekeyLink";
import { JobProgress } from "./JobProgress";

type Plan = components["schemas"]["UrlIngestPlan"];
type PlanItem = components["schemas"]["UrlPlanItem"];

const MAX_URLS = 20;
const URL_RE = /^https?:\/\/\S+$/i;
// 进入 P01 的两类各算 1 次 LLM 调用（与服务端 llm_calls 同口径）
const LLM_ROUTES = new Set(["webpage", "pdf"]);

/** 分流结果的徽标颜色：成功 / 提示 / 警告 / 错误四档，沿用任务状态徽标的配色。 */
const ROUTE_TONE: Record<PlanItem["route"], string> = {
  webpage: "succeeded",
  pdf: "succeeded",
  paper_landing: "running",
  duplicate: "queued",
  too_short: "interrupted",
  failed: "failed",
  invalid: "failed",
};

/** 输入框里填了哪些网址、哪一行格式不对；空行忽略。 */
export function parseUrlLines(text: string): { urls: string[]; badLine: number | null } {
  const urls: string[] = [];
  let badLine: number | null = null;
  text.split(/\r?\n/).forEach((raw, i) => {
    const line = raw.trim();
    if (!line) return;
    urls.push(line);
    if (badLine === null && !URL_RE.test(line)) badLine = i + 1;
  });
  return { urls, badLine };
}

interface ResultRow {
  index: number;
  url: string;
  outcome: string;
  citekey?: string | null;
  review_id?: string | null;
  message?: string;
}

function RouteTag({ route }: { route: PlanItem["route"] }) {
  return <span className={`status-tag ${ROUTE_TONE[route]}`}>{T.routes[route] ?? route}</span>;
}

function reasonOf(it: PlanItem): string {
  return it.reason || (it.selectable ? (T.reasonFallback[it.route] ?? "") : "");
}

function PlanTable({
  plan,
  picked,
  onToggle,
}: {
  plan: Plan;
  picked: Set<number>;
  onToggle: (index: number) => void;
}) {
  return (
    <div className="url-table-wrap">
      <table className="jobs-table url-table">
        <colgroup>
          <col className="url-col-check" />
          <col />
          <col className="url-col-site" />
          <col className="url-col-route" />
        </colgroup>
        <thead>
          <tr>
            <th aria-hidden="true" />
            <th>{T.colTitle}</th>
            <th>{T.colSite}</th>
            <th>{T.colRoute}</th>
          </tr>
        </thead>
        <tbody>
          {plan.items.map((it) => {
            const title = it.title || it.url;
            const reason = reasonOf(it);
            return (
              <tr key={it.index} className={it.selectable ? undefined : "row-disabled"}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={T.selectRow(title)}
                    disabled={!it.selectable}
                    checked={it.selectable && picked.has(it.index)}
                    onChange={() => onToggle(it.index)}
                  />
                </td>
                <td className="cell-clip">
                  <div className="clip" title={title}>
                    {title}
                  </div>
                  {reason && (
                    <div className="clip muted url-reason" title={reason}>
                      {reason}
                    </div>
                  )}
                </td>
                <td className="cell-clip">
                  <div className="clip" title={it.site_name ?? ""}>
                    {it.site_name || "—"}
                  </div>
                </td>
                <td>
                  <RouteTag route={it.route} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function ResultView({ event, jobId, onReset }: { event: JobStatusEvent; jobId: string; onReset: () => void }) {
  const navigate = useNavigate();
  const raw = event.result && typeof event.result === "object" ? (event.result as { results?: ResultRow[] }) : {};
  const rows = raw.results ?? [];
  const firstReview = rows.find((r) => r.review_id)?.review_id ?? null;
  const errMsg =
    event.error && typeof event.error === "object" && typeof (event.error as { message?: unknown }).message === "string"
      ? (event.error as { message: string }).message
      : null;
  return (
    <div className="page-stack" aria-label={T.resultTitle}>
      <strong>{T.resultTitle}</strong>
      {event.status !== "succeeded" && (
        <p className="warn-text">
          {T.notDone(jobStatusLabel(event.status))}
          {errMsg ? `：${errMsg}` : ""}
        </p>
      )}
      <ul className="file-list">
        {rows.map((r) => (
          <li key={r.index}>
            <span className="status-tag">{T.outcomes[r.outcome] ?? r.outcome}</span>{" "}
            {r.citekey ? <CitekeyLink citekey={r.citekey} /> : <span className="clip-inline">{r.url}</span>}
            {r.message && <span className="muted">　{r.message}</span>}
          </li>
        ))}
      </ul>
      <div className="filter-row">
        {firstReview && (
          <button type="button" className="primary" onClick={() => navigate(`/ingest/review/${encodeURIComponent(firstReview)}`)}>
            {T.goReview}
          </button>
        )}
        <button type="button" className={firstReview ? undefined : "primary"} onClick={() => navigate("/library")}>
          {T.goLibrary}
        </button>
        <Link className="link-button" to={`/jobs/${encodeURIComponent(jobId)}`}>
          查看任务详情
        </Link>
        <button type="button" onClick={onReset}>
          {T.reset}
        </button>
      </div>
    </div>
  );
}

type Phase = "edit" | "previewing" | "planned" | "running" | "done";

/** 入库页的"从网址入库"卡片：多行输入 → 预览计划表 → 勾选入库 → 任务进度 → 结果（规格 10b 第 6 节）。 */
export function UrlIngest() {
  const [text, setText] = useState("");
  const [phase, setPhase] = useState<Phase>("edit");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [error, setError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const [finished, setFinished] = useState<JobStatusEvent | null>(null);

  const { urls, badLine } = parseUrlLines(text);
  const tooMany = urls.length > MAX_URLS;
  const problem = tooMany ? T.tooMany(urls.length) : badLine !== null ? T.badLine(badLine) : null;
  const canPreview = urls.length > 0 && problem === null;

  const msgOf = (e: unknown) => (e instanceof ApiError ? e.message : ERROR_TEXT.unknown);

  const preview = async () => {
    setError(null);
    setPhase("previewing");
    try {
      const p = await unwrap(client.POST("/api/v1/ingest/urls/plan", { body: { urls } }));
      setPlan(p);
      setPicked(new Set(p.items.filter((i) => i.selectable).map((i) => i.index)));
      setPhase("planned");
    } catch (e) {
      setError(`${T.previewFailed}：${msgOf(e)}`);
      setPhase("edit");
    }
  };

  const start = async () => {
    if (!plan) return;
    setError(null);
    try {
      const r = await unwrap(
        client.POST("/api/v1/ingest/urls/apply", {
          body: { plan_id: plan.plan_id, selected: [...picked].sort((a, b) => a - b) },
        }),
      );
      setJobId(r.job_id);
      setFinished(null);
      setPhase("running");
    } catch (e) {
      const expired = e instanceof ApiError && e.details.reason === "plan_expired";
      setError(expired ? T.planExpired : msgOf(e));
    }
  };

  const reset = () => {
    setPhase("edit");
    setPlan(null);
    setPicked(new Set());
    setJobId(null);
    setFinished(null);
    setError(null);
  };

  const selectable = plan?.items.filter((i) => i.selectable) ?? [];
  const llm = plan ? plan.items.filter((i) => picked.has(i.index) && LLM_ROUTES.has(i.route)).length : 0;
  const toggle = (index: number) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });

  return (
    <section className="card page-stack url-ingest" aria-label={T.title}>
      <h3>{T.title}</h3>

      {(phase === "edit" || phase === "previewing") && (
        <>
          <label className="url-input-label">
            <span className="visually-hidden">{T.inputLabel}</span>
            <textarea
              className="url-input"
              rows={5}
              value={text}
              placeholder={T.placeholder}
              aria-label={T.inputLabel}
              aria-invalid={problem !== null}
              disabled={phase === "previewing"}
              onChange={(e) => setText(e.target.value)}
            />
          </label>
          <div className="url-input-foot">
            <span className="muted">{T.hint}</span>
            <span className={problem ? "error-text" : "muted"} aria-live="polite">
              {T.count(urls.length)}
            </span>
          </div>
          {problem && (
            <p className="error-text" role="alert">
              {problem}
            </p>
          )}
          {error && (
            <p className="error-text" role="alert">
              {error}{" "}
              <button type="button" onClick={() => void preview()} disabled={!canPreview}>
                {T.retry}
              </button>
            </p>
          )}
          {phase === "previewing" && <div className="muted">{T.previewing}</div>}
          <div className="filter-row">
            <button type="button" className="primary" disabled={!canPreview || phase === "previewing"} onClick={() => void preview()}>
              {phase === "previewing" ? T.previewBusy : T.preview}
            </button>
          </div>
        </>
      )}

      {phase === "planned" && plan && (
        <>
          <div className="filter-row url-toolbar">
            <button type="button" onClick={() => setPicked(new Set(selectable.map((i) => i.index)))} disabled={selectable.length === 0}>
              {T.selectAll}
            </button>
            <button type="button" onClick={() => setPicked(new Set())} disabled={picked.size === 0}>
              {T.selectNone}
            </button>
            <span className="muted" aria-live="polite">
              {T.selected(picked.size, llm)}
            </span>
          </div>
          <PlanTable plan={plan} picked={picked} onToggle={toggle} />
          {plan.warnings && plan.warnings.length > 0 && (
            <ul className="file-list warn-text">
              {plan.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
          {selectable.length === 0 && <p className="muted">{T.nothingSelectable}</p>}
          {error && (
            <p className="error-text" role="alert">
              {error}
            </p>
          )}
          <div className="filter-row">
            <AsyncButton className="primary" disabled={picked.size === 0} onClick={start}>
              {T.start}
            </AsyncButton>
            <button type="button" onClick={reset}>
              {T.reset}
            </button>
          </div>
        </>
      )}

      {phase === "running" && jobId && <JobProgress jobId={jobId} key={jobId} onFinished={(e) => { setFinished(e); setPhase("done"); }} />}
      {phase === "done" && jobId && finished && <ResultView event={finished} jobId={jobId} onReset={reset} />}
    </section>
  );
}
