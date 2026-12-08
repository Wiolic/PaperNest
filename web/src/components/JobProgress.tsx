import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { client, unwrap } from "../api/client";
import { ApiError } from "../api/errors";
import { invalidateForJob, qk } from "../api/queries";
import {
  subscribeJob,
  type JobLogEvent,
  type JobProgressEvent,
  type JobStatusEvent,
} from "../api/sse";
import { jobStatusLabel, UI_TEXT } from "../text";
import { useToast } from "./Toasts";

export interface JobProgressProps {
  jobId: string;
  /** 任务终态（succeeded/failed/cancelled/interrupted）；此时相关查询已失效 */
  onFinished?: (e: JobStatusEvent) => void;
  /** 透传给任务详情页 */
  onSnapshot?: (live: Record<string, unknown>) => void;
  onLog?: (e: JobLogEvent) => void;
  /** 隐藏取消按钮（如已终态的历史任务） */
  hideCancel?: boolean;
}

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);

/** 进度条 + 最新消息 + 取消按钮；经 SSE 订阅任务事件。 */
export function JobProgress({ jobId, onFinished, onSnapshot, onLog, hideCancel }: JobProgressProps) {
  const qc = useQueryClient();
  const toast = useToast();
  const job = useQuery({
    queryKey: qk.job(jobId),
    queryFn: () => unwrap(client.GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  const [progress, setProgress] = useState<JobProgressEvent | null>(null);
  const [finalStatus, setFinalStatus] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);

  // 回调与 kind 放进 ref：订阅只随 jobId 重建，不因父组件重渲染而重连
  const kindRef = useRef<string>("");
  kindRef.current = job.data?.kind ?? kindRef.current;
  const cb = useRef({ onFinished, onSnapshot, onLog });
  cb.current = { onFinished, onSnapshot, onLog };

  useEffect(() => {
    const finish = (e: JobStatusEvent) => {
      setFinalStatus(e.status);
      void invalidateForJob(qc, kindRef.current);
      void qc.invalidateQueries({ queryKey: [...qk.job(jobId)] });
      cb.current.onFinished?.(e);
    };
    const unsubscribe = subscribeJob(jobId, {
      onProgress: setProgress,
      onLog: (e) => cb.current.onLog?.(e),
      onSnapshot: (live) => cb.current.onSnapshot?.(live),
      onStatus: finish,
    });
    return unsubscribe;
  }, [jobId, qc]);

  const status = finalStatus ?? progress?.status ?? job.data?.status ?? "running";
  const terminal = TERMINAL.has(status);
  const done = progress?.done ?? job.data?.progress_done ?? 0;
  const total = progress?.total ?? job.data?.progress_total ?? 0;
  const message = progress?.message ?? job.data?.message ?? "";
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;

  const cancel = async () => {
    setCancelling(true);
    try {
      await unwrap(client.POST("/api/v1/jobs/{job_id}/cancel", { params: { path: { job_id: jobId } } }));
    } catch (e) {
      setCancelling(false);
      toast({ text: e instanceof ApiError ? e.message : "取消失败", kind: "error" });
    }
  };

  return (
    <div className="job-progress">
      <div className="job-progress-row">
        <div
          className="progress-bar"
          style={{ flex: 1 }}
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={total}
          aria-valuenow={done}
        >
          <div style={{ width: `${terminal && status === "succeeded" ? 100 : pct}%` }} />
        </div>
        <span className="muted">{terminal || total === 0 ? jobStatusLabel(status) : `${done}/${total}`}</span>
        {!hideCancel && !terminal && (
          <button type="button" disabled={cancelling} onClick={() => void cancel()}>
            {cancelling ? UI_TEXT.cancelling : UI_TEXT.cancelJob}
          </button>
        )}
      </div>
      <div className="muted">{message}</div>
    </div>
  );
}
