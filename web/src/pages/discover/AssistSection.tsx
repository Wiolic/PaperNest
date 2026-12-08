import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { client, unwrap } from "../../api/client";
import { pollEvery, qk, invalidateForJob } from "../../api/queries";
import { subscribeJob } from "../../api/sse";
import { AssistPanel, isAssistLive, type AssistLive } from "../../components/AssistPanel";
import { useToast } from "../../components/Toasts";
import { errorText } from "../../lib/errorText";
import { ASSIST_TEXT } from "../../text";

const poll = pollEvery(5000);

/** 一个协助下载任务的面板：初始快照来自 GET，之后由 SSE 的 snapshot 事件更新。 */
function AssistJob({ jobId, onClose }: { jobId: string; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const job = useQuery({
    queryKey: qk.job(jobId),
    queryFn: () => unwrap(client.GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  const [live, setLive] = useState<AssistLive | null>(null);
  const [finalStatus, setFinalStatus] = useState<string | null>(null);

  useEffect(
    () =>
      subscribeJob(jobId, {
        onSnapshot: (data) => {
          if (isAssistLive(data)) setLive(data);
        },
        onStatus: (e) => {
          setFinalStatus(e.status);
          // 清单与文献库随即刷新；任务记录里的最终 live 也重取一次
          void invalidateForJob(qc, "acquire_assist");
          void qc.invalidateQueries({ queryKey: [...qk.job(jobId)] });
        },
      }),
    [jobId, qc],
  );

  const fromJob = job.data?.live;
  const current = live ?? (isAssistLive(fromJob) ? fromJob : null);
  const status = finalStatus ?? job.data?.status;

  const end = async () => {
    try {
      await unwrap(client.POST("/api/v1/jobs/{job_id}/cancel", { params: { path: { job_id: jobId } } }));
    } catch (e) {
      toast({ text: errorText(e), kind: "error" });
    }
  };

  if (!current) return <div className="card muted">{ASSIST_TEXT.starting}</div>;
  return <AssistPanel live={current} status={status} onEnd={end} onClose={onClose} />;
}

/**
 * 待下载页顶部的协助下载面板：有运行中的 acquire_assist 任务时出现；
 * 任务结束后保留摘要，直到用户点"关闭"（规格 8.3）。
 */
export function AssistSection({ startedJobId }: { startedJobId?: string | null }) {
  const active = useQuery({
    queryKey: [...qk.jobs, "list", "assist-active"],
    queryFn: () =>
      unwrap(
        client.GET("/api/v1/jobs", {
          params: { query: { kind: "acquire_assist", status: ["running", "queued"], limit: 1 } },
        }),
      ),
    refetchInterval: poll,
  });
  const [shown, setShown] = useState<string | null>(null);
  // 用户关掉的任务不再被轮询结果拉回来
  const dismissed = useRef(new Set<string>());

  // 刚在本页发起的任务立刻接管显示，不必等下一次轮询
  const activeId = startedJobId ?? active.data?.[0]?.id;
  useEffect(() => {
    if (activeId && !dismissed.current.has(activeId)) setShown(activeId);
  }, [activeId]);

  if (!shown) return null;
  return (
    <AssistJob
      key={shown}
      jobId={shown}
      onClose={() => {
        dismissed.current.add(shown);
        setShown(null);
      }}
    />
  );
}
