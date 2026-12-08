import { useSyncExternalStore } from "react";

/**
 * 全局连接状态：
 * - ok：正常
 * - offline：fetch 抛网络错误；下一次成功请求后自动回到 ok
 * - expired：收到 401（令牌失效），粘住，直到刷新页面
 * - bad_host：收到 421（用了 localhost 之类的非法 Host），同样粘住
 */
export type SessionStatus = "ok" | "offline" | "expired" | "bad_host";

let status: SessionStatus = "ok";
const listeners = new Set<() => void>();

export function getSessionStatus(): SessionStatus {
  return status;
}

export function setSessionStatus(next: SessionStatus): void {
  if (next === status) return;
  // 粘住的状态只能被 resetSession 清除
  if (status === "expired" || status === "bad_host") return;
  status = next;
  listeners.forEach((l) => l());
}

/** 测试用：回到初始状态。 */
export function resetSession(): void {
  status = "ok";
  listeners.forEach((l) => l());
}

export function subscribeSession(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** 会话已被服务端拒绝（401/421）：一切请求与轮询都应停止。 */
export function isHalted(): boolean {
  return status === "expired" || status === "bad_host";
}

export function useSessionStatus(): SessionStatus {
  return useSyncExternalStore(subscribeSession, getSessionStatus, getSessionStatus);
}
