import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { client, unwrap } from "../api/client";
import { invalidateForJob, pollEvery, qk } from "../api/queries";
import { jobKindLabel, UI_TEXT } from "../text";
import { useToast } from "./Toasts";

const fast = pollEvery(3000);
const slow = pollEvery(15000);

/** 顶栏任务指示：轮询活动任务；任务从活动集合消失时查终态并 toast。 */
export function JobIndicator() {
  const qc = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const known = useRef<Map<string, string>>(new Map());
  const seeded = useRef(false);

  const { data } = useQuery({
    queryKey: [...qk.jobsActive],
    queryFn: () =>
      unwrap(client.GET("/api/v1/jobs", { params: { query: { status: ["running", "queued"] } } })),
    refetchInterval: (q) => (q.state.data && q.state.data.length > 0 ? fast() : slow()),
  });

  useEffect(() => {
    if (!data) return;
    const current = new Map(data.map((j) => [j.id, j.kind]));
    if (seeded.current) {
      for (const [id, kind] of known.current) {
        if (current.has(id)) continue;
        void (async () => {
          try {
            const j = await unwrap(
              client.GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: id } } }),
            );
            if (j.status === "running" || j.status === "queued") return;
            const name = jobKindLabel(kind);
            const text =
              j.status === "succeeded"
                ? UI_TEXT.jobSucceeded(name)
                : j.status === "failed"
                  ? UI_TEXT.jobFailed(name)
                  : j.status === "cancelled"
                    ? UI_TEXT.jobCancelled(name)
                    : UI_TEXT.jobInterrupted(name);
            toast({
              text,
              kind: j.status === "succeeded" ? "ok" : j.status === "failed" ? "error" : "warn",
              action: { label: UI_TEXT.viewJob, to: `/jobs/${id}` },
            });
            void invalidateForJob(qc, kind);
          } catch {
            // 查不到终态就算了，下一轮不会再提示
          }
        })();
      }
    }
    seeded.current = true;
    known.current = current;
  }, [data, qc, toast]);

  const count = data?.length ?? 0;
  return (
    <div className="topbar-right">
      <button
        type="button"
        className={`job-indicator-btn ${count > 0 ? "busy" : ""}`}
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        {UI_TEXT.jobsLabel} {count}
      </button>
      {open && (
        <div className="job-dropdown">
          {count === 0 && <span className="muted">{UI_TEXT.noActiveJobs}</span>}
          {data?.map((j) => (
            <Link key={j.id} to={`/jobs/${j.id}`} onClick={() => setOpen(false)}>
              {jobKindLabel(j.kind)}
              {j.progress_total > 0 ? `（${j.progress_done}/${j.progress_total}）` : ""}
              {j.message ? ` ${j.message}` : ""}
            </Link>
          ))}
          <Link to="/jobs" onClick={() => setOpen(false)}>
            {UI_TEXT.allJobs}
          </Link>
        </div>
      )}
    </div>
  );
}
