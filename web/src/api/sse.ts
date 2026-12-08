import { isHalted } from "./sessionState";
import { getToken } from "./token";

export type JobStatusName = "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";

export interface JobProgressEvent {
  done: number;
  total: number;
  message: string;
  /** 任务当前状态（含 queued→running 的变化；缺省视为兼容旧后端） */
  status?: JobStatusName;
}
export interface JobLogEvent {
  seq: number;
  at: string;
  text: string;
}
export interface JobStatusEvent {
  status: JobStatusName;
  result: unknown;
  error: unknown;
}

export interface JobStreamHandlers {
  onProgress?: (e: JobProgressEvent) => void;
  onLog?: (e: JobLogEvent) => void;
  /** 任务的 live 快照（目前只有 acquire_assist） */
  onSnapshot?: (live: Record<string, unknown>) => void;
  /** 终态（succeeded/failed/cancelled/interrupted）；收到后连接已关闭，不再重连 */
  onStatus?: (e: JobStatusEvent) => void;
  /** 连接断开（将在 reconnectMs 后重连）与恢复 */
  onConnection?: (connected: boolean) => void;
}

export const RECONNECT_MS = 3000;

/**
 * 订阅任务事件流。EventSource 不能设请求头，令牌走 ?token=；
 * 断线后 3 秒重连，用 ?after=<最后一条日志 seq> 避免重复日志（后端同时认 Last-Event-ID 头，但浏览器 API 设不了）。
 * 返回取消订阅函数。
 */
export function subscribeJob(
  jobId: string,
  handlers: JobStreamHandlers,
  reconnectMs: number = RECONNECT_MS,
): () => void {
  let es: EventSource | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let lastSeq: number | null = null;
  let closed = false;

  const parse = (ev: MessageEvent): unknown => {
    try {
      return JSON.parse(String(ev.data));
    } catch {
      return null;
    }
  };

  const stop = () => {
    closed = true;
    if (timer) clearTimeout(timer);
    timer = null;
    es?.close();
    es = null;
  };

  const connect = () => {
    if (closed) return;
    const q = new URLSearchParams();
    const token = getToken();
    if (token) q.set("token", token);
    if (lastSeq !== null) q.set("after", String(lastSeq));
    const qs = q.toString();
    const source = new EventSource(`/api/v1/jobs/${encodeURIComponent(jobId)}/events${qs ? `?${qs}` : ""}`);
    es = source;

    source.addEventListener("open", () => handlers.onConnection?.(true));
    source.addEventListener("progress", (ev) => {
      const d = parse(ev as MessageEvent) as JobProgressEvent | null;
      if (d) handlers.onProgress?.(d);
    });
    source.addEventListener("log", (ev) => {
      const d = parse(ev as MessageEvent) as JobLogEvent | null;
      if (!d) return;
      lastSeq = d.seq;
      handlers.onLog?.(d);
    });
    source.addEventListener("snapshot", (ev) => {
      const d = parse(ev as MessageEvent) as Record<string, unknown> | null;
      if (d) handlers.onSnapshot?.(d);
    });
    source.addEventListener("status", (ev) => {
      const d = parse(ev as MessageEvent) as JobStatusEvent | null;
      if (!d) return;
      stop();
      handlers.onStatus?.(d);
    });
    source.addEventListener("error", () => {
      if (closed) return;
      // 自己控制重连：浏览器内置重连不会带上 after，也停不下来
      source.close();
      es = null;
      handlers.onConnection?.(false);
      if (isHalted()) return;
      timer = setTimeout(connect, reconnectMs);
    });
  };

  connect();
  return stop;
}
