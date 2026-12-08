import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { client, unwrap } from "../../api/client";
import type { components } from "../../api/schema";
import { PlanApplyDialog } from "../../components/PlanApplyDialog";
import { useAcquireStatus } from "../../components/ExtensionCard";
import { stripQuery } from "../../lib/urlText";
import { DISCOVER_TEXT } from "../../text";

type Plan = components["schemas"]["AssistPlan"];

/** AssistParams 的服务端缺省值（OpenAPI 生成的类型把有缺省的字段标成必填，这里原样写出）。 */
const ASSIST_DEFAULTS = { ingest_after: true, tabs: 3, timeout_minutes: 30 } as const;

/** 取库配置里 acquire 的两个数（取不到就不显示对应行）。 */
function useAcquireLimits(): { batchLimit: number | null; intervalS: number | null } {
  const cfg = useQuery({
    queryKey: ["settings", "config", "library"],
    queryFn: () => unwrap(client.GET("/api/v1/config/library")),
    staleTime: 60_000,
    retry: false,
  });
  const acquire = (cfg.data?.config as Record<string, unknown> | undefined)?.acquire as
    | Record<string, unknown>
    | undefined;
  const num = (k: string) => (typeof acquire?.[k] === "number" ? (acquire[k] as number) : null);
  return { batchLimit: num("batch_limit"), intervalS: num("min_interval_seconds") };
}

/** 协助下载确认对话框（规格 8.2）：先 plan，显示篇数、扩展状态、额度与预计耗时，确认后才起任务。 */
export function AssistDialog({
  wantedIds,
  onClose,
  onJob,
}: {
  wantedIds: string[];
  onClose: () => void;
  onJob: (jobId: string) => void;
}) {
  const [useExtension, setUseExtension] = useState(true);
  const [extReady, setExtReady] = useState(false);
  const status = useAcquireStatus();
  const { batchLimit, intervalS } = useAcquireLimits();

  const renderPlan = (plan: Plan) => {
    const paired = plan.extension === "ready";
    const n = plan.items.length;
    const left = status.data ? Math.max(0, status.data.daily_limit - status.data.today_institutional) : null;
    const minutes = intervalS !== null ? Math.ceil((n * intervalS) / 60) : null;
    return (
      <div className="page-stack">
        <div>{DISCOVER_TEXT.assistPages(n, n)}</div>
        {plan.skipped.length > 0 && <div className="warn-text">{DISCOVER_TEXT.assistSkipped(plan.skipped.length)}</div>}
        <div>
          {paired ? (
            DISCOVER_TEXT.extReady
          ) : (
            <>
              {DISCOVER_TEXT.extUnpaired} <Link to="/settings/extension">{DISCOVER_TEXT.goPair}</Link>
            </>
          )}
        </div>
        <label className="inline-check">
          <input
            type="checkbox"
            checked={paired && useExtension}
            disabled={!paired}
            onChange={(e) => setUseExtension(e.target.checked)}
          />
          {DISCOVER_TEXT.useExtension}
        </label>
        <div className="muted row-gap">
          {batchLimit !== null && <span>{DISCOVER_TEXT.batchLimit(batchLimit)}</span>}
          {left !== null && <span>{DISCOVER_TEXT.quotaLeft(left)}</span>}
          {minutes !== null && <span>{DISCOVER_TEXT.estimatedTime(minutes)}</span>}
        </div>
        <ul className="plain-list">
          {plan.items.map((it) => (
            <li key={it.wanted_id}>
              {it.title}
              <div className="muted">{stripQuery(it.landing_url)}</div>
            </li>
          ))}
        </ul>
        {(plan.warnings ?? []).map((w, i) => (
          <div key={i} className="warn-text">
            {w}
          </div>
        ))}
        <p className="muted">{DISCOVER_TEXT.assistNote}</p>
      </div>
    );
  };

  return (
    <PlanApplyDialog<Plan, { job_id: string }>
      title={DISCOVER_TEXT.assistTitle}
      confirmText={DISCOVER_TEXT.assistStart}
      plan={async () => {
        const p = await unwrap(
          client.POST("/api/v1/acquire/assist/plan", { body: { ...ASSIST_DEFAULTS, wanted_ids: wantedIds, extension: true } }),
        );
        setExtReady(p.extension === "ready");
        return p;
      }}
      renderPlan={renderPlan}
      apply={() =>
        unwrap(
          client.POST("/api/v1/acquire/assist", {
            // 未配对时扩展不可用，不管复选框状态
            body: { ...ASSIST_DEFAULTS, wanted_ids: wantedIds, extension: extReady && useExtension },
          }),
        )
      }
      onJob={onJob}
      onClose={onClose}
    />
  );
}
