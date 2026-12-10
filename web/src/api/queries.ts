import { QueryClient } from "@tanstack/react-query";
import { setJobAcceptedHandler } from "./client";
import { isHalted } from "./sessionState";

/** 查询键常量。按前缀失效：`["papers"]` 会连带 `["papers", ...]`。 */
export const qk = {
  overview: ["overview"] as const,
  papers: ["papers"] as const,
  paper: (citekey: string) => ["papers", "detail", citekey] as const,
  facets: ["papers", "facets"] as const,
  recent: ["library", "recent"] as const,
  inbox: ["inbox"] as const,
  reviews: ["reviews"] as const,
  topics: ["topics"] as const,
  vocab: ["vocab"] as const,
  discovery: ["discovery"] as const,
  wanted: ["wanted"] as const,
  acquire: ["acquire"] as const,
  extension: ["acquire", "extension"] as const,
  settings: ["settings"] as const,
  jobs: ["jobs"] as const,
  jobsActive: ["jobs", "active"] as const,
  job: (id: string) => ["jobs", "detail", id] as const,
  word: ["word"] as const,
} as const;

type Key = readonly unknown[];

/**
 * 任务种类 → 终态后要失效的查询键。种类名与后端 JOB_KIND_NAMES 一一对应
 * （services/job_kinds.py）；jobs 总是会被失效，不必列在这里。
 */
export const JOB_INVALIDATIONS: Record<string, readonly Key[]> = {
  ingest: [qk.papers, qk.overview, qk.inbox, qk.reviews, qk.recent, qk.topics],
  cite: [],
  word_autocite: [],
  topic_draft: [qk.topics],
  performance: [qk.overview],
  regenerate: [qk.papers, qk.overview, qk.recent],
  discover: [qk.discovery, qk.wanted, qk.overview],
  acquire: [qk.wanted, qk.papers, qk.overview, qk.inbox, qk.acquire],
  acquire_assist: [qk.wanted, qk.papers, qk.overview, qk.inbox, qk.acquire],
};

/** 未知种类（后端新增而前端未跟上）保守地刷新总览与文献。 */
const FALLBACK: readonly Key[] = [qk.overview, qk.papers];

export function invalidateForJob(qc: QueryClient, kind: string): Promise<void[]> {
  const keys = JOB_INVALIDATIONS[kind] ?? FALLBACK;
  return Promise.all(
    [...keys, qk.jobs].map((queryKey) => qc.invalidateQueries({ queryKey: [...queryKey] })),
  );
}

export function createQueryClient(): QueryClient {
  const qc = createClientInstance();
  setJobAcceptedHandler(() => void qc.invalidateQueries({ queryKey: [...qk.jobsActive] }));
  return qc;
}

function createClientInstance(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 10_000,
        refetchOnWindowFocus: true,
        // 4xx 是确定的答复，不重试；其余只重试一次
        retry: (count, error) => {
          const status = (error as { status?: number }).status;
          if (typeof status === "number" && status >= 400 && status < 500) return false;
          return count < 1;
        },
      },
    },
  });
}

/** 给 `refetchInterval` 用：401/421 之后返回 false 即停止轮询。 */
export function pollEvery(ms: number): () => number | false {
  return () => (isHalted() ? false : ms);
}
