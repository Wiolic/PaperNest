import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { ApiError, isConfirmationRequired } from "../api/errors";
import { ERROR_TEXT, planKeyLabel, UI_TEXT } from "../text";
import { AsyncButton } from "./AsyncButton";
import { ConfirmDialog } from "./ConfirmDialog";
import { Modal } from "./Modal";
import { useToast } from "./Toasts";

export interface PlanApplyDialogProps<P, A> {
  title: string;
  /** 预览：不改库 */
  plan: () => Promise<P>;
  /** 执行。confirmed=true 表示用户已确认过服务端的 confirmation_required，调用方据此带确认参数重发 */
  apply: (confirmed: boolean) => Promise<A>;
  renderPlan?: (plan: P) => ReactNode;
  confirmText?: string;
  danger?: boolean;
  /** toast "已开始：<jobLabel>"；缺省用 title */
  jobLabel?: string;
  onClose: () => void;
  /** apply 成功后（对话框随即关闭） */
  onDone?: (result: A) => void;
  /** apply 返回 {job_id}（202）时 */
  onJob?: (jobId: string) => void;
}

function jobIdOf(x: unknown): string | null {
  if (x && typeof x === "object" && "job_id" in x) {
    const id = (x as { job_id: unknown }).job_id;
    if (typeof id === "string" && id) return id;
  }
  return null;
}

export function PlanApplyDialog<P, A>({
  title,
  plan,
  apply,
  renderPlan,
  confirmText = UI_TEXT.confirmApply,
  danger,
  jobLabel,
  onClose,
  onDone,
  onJob,
}: PlanApplyDialogProps<P, A>) {
  const toast = useToast();
  const [planData, setPlanData] = useState<{ value: P } | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | string | null>(null);
  const [confirmDetails, setConfirmDetails] = useState<Record<string, unknown> | null>(null);
  const planRef = useRef(plan);
  planRef.current = plan;

  useEffect(() => {
    let cancelled = false;
    planRef.current().then(
      (value) => {
        if (!cancelled) setPlanData({ value });
      },
      (e: unknown) => {
        if (!cancelled) setPlanError(e instanceof ApiError ? e.message : ERROR_TEXT.unknown);
      },
    );
    return () => {
      cancelled = true;
    };
  }, []);

  const run = async (confirmed: boolean): Promise<void> => {
    setError(null);
    try {
      const result = await apply(confirmed);
      const jobId = jobIdOf(result);
      if (jobId) {
        toast({
          text: UI_TEXT.jobStarted(jobLabel ?? title),
          kind: "info",
          action: { label: UI_TEXT.viewJob, to: `/jobs/${jobId}` },
        });
        onJob?.(jobId);
      }
      onDone?.(result);
      onClose();
    } catch (e) {
      setConfirmDetails(null);
      if (isConfirmationRequired(e) && !confirmed) {
        setConfirmDetails(e.details);
      } else {
        setError(e instanceof ApiError ? e : ERROR_TEXT.unknown);
      }
    }
  };

  const locked = typeof error === "object" && error !== null && error.code === "locked";
  const errorText = error === null ? "" : typeof error === "string" ? error : locked ? ERROR_TEXT.locked : error.message;

  return (
    <>
      <Modal
        title={title}
        onClose={onClose}
        actions={
          <>
            <button type="button" onClick={onClose}>
              {UI_TEXT.cancel}
            </button>
            <AsyncButton
              className={danger ? "danger" : "primary"}
              disabled={!planData || confirmDetails !== null}
              onClick={() => run(false)}
            >
              {confirmText}
            </AsyncButton>
          </>
        }
      >
        {planError && <p className="error-text">{planError}</p>}
        {!planData && !planError && <p className="muted">{UI_TEXT.planLoading}</p>}
        {planData && (renderPlan ? renderPlan(planData.value) : <GenericPlan plan={planData.value} />)}
        {error && (
          <div className="error-text" role="alert">
            <p>{errorText}</p>
            {locked && <Link to="/jobs">{ERROR_TEXT.viewJobs}</Link>}
          </div>
        )}
      </Modal>
      {confirmDetails && (
        <ConfirmDialog
          title={title}
          body="服务端要求再确认一次："
          details={confirmDetails}
          danger={danger}
          onClose={() => setConfirmDetails(null)}
          onConfirm={async () => {
            await run(true);
          }}
        />
      )}
    </>
  );
}

// ---- 通用渲染 ------------------------------------------------------------------

const TITLE_KEYS = ["title", "summary", "message", "description"];
const WARN_KEYS = ["warnings", "warning"];
const ITEM_LABEL_KEYS = ["title", "name", "citekey", "path", "file", "message", "description", "text"];

function isRecord(x: unknown): x is Record<string, unknown> {
  return typeof x === "object" && x !== null && !Array.isArray(x);
}

/** 已知的 TextChange：{changed, diff, ...} */
function isTextChange(x: unknown): x is { changed: boolean; diff: string; name?: string; path?: string } {
  return isRecord(x) && typeof x.diff === "string" && typeof x.changed === "boolean";
}

export function DiffView({ diff }: { diff: string }) {
  if (!diff) return <p className="muted">{UI_TEXT.planNoChange}</p>;
  return (
    <pre className="diff">
      {diff.split("\n").map((line, i) => {
        const cls = line.startsWith("@@")
          ? "hunk"
          : line.startsWith("+") && !line.startsWith("+++")
            ? "add"
            : line.startsWith("-") && !line.startsWith("---")
              ? "del"
              : "";
        return (
          <div key={i} className={cls}>
            {line || " "}
          </div>
        );
      })}
    </pre>
  );
}

function itemLabel(item: unknown): string {
  if (typeof item === "string" || typeof item === "number") return String(item);
  if (isRecord(item)) {
    for (const k of ITEM_LABEL_KEYS) {
      const v = item[k];
      if (typeof v === "string" && v) return v;
    }
  }
  return JSON.stringify(item);
}

/** 从常见结构猜字段渲染预览：标题 + 变更列表 + 警告；兜底折叠 JSON。 */
export function GenericPlan({ plan }: { plan: unknown }) {
  if (isTextChange(plan)) {
    return (
      <>
        {(plan.name || plan.path) && <p>{plan.name ?? plan.path}</p>}
        <DiffView diff={plan.diff} />
      </>
    );
  }
  const raw = <RawJson value={plan} />;
  if (!isRecord(plan)) {
    return (
      <>
        {typeof plan === "string" && <p>{plan}</p>}
        {raw}
      </>
    );
  }
  const heading = TITLE_KEYS.map((k) => plan[k]).find((v): v is string => typeof v === "string" && v !== "");
  const warnings = WARN_KEYS.flatMap((k) => (Array.isArray(plan[k]) ? (plan[k] as unknown[]) : []));
  const lists = Object.entries(plan).filter(
    ([k, v]) => Array.isArray(v) && !WARN_KEYS.includes(k) && v.length > 0,
  ) as [string, unknown[]][];
  return (
    <>
      {heading && <p>{heading}</p>}
      {lists.length > 0 && (
        <div>
          <strong>{UI_TEXT.planChanges}</strong>
          {lists.map(([k, items]) => (
            <div key={k}>
              <span className="muted">
                {planKeyLabel(k)}（{items.length}）
              </span>
              <ul>
                {items.map((it, i) => (
                  <li key={i}>
                    {isTextChange(it) ? (
                      <>
                        {it.name ?? it.path}
                        <DiffView diff={it.diff} />
                      </>
                    ) : (
                      itemLabel(it)
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
      {warnings.length > 0 && (
        <div className="warn-text">
          <strong>{UI_TEXT.planWarnings}</strong>
          <ul>
            {warnings.map((w, i) => (
              <li key={i}>{itemLabel(w)}</li>
            ))}
          </ul>
        </div>
      )}
      {raw}
    </>
  );
}

function RawJson({ value }: { value: unknown }) {
  return (
    <details>
      <summary>{UI_TEXT.planRaw}</summary>
      <pre>{JSON.stringify(value, null, 2)}</pre>
    </details>
  );
}
