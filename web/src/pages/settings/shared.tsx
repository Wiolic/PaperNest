import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { ApiError } from "../../api/errors";
import { ErrorBanner } from "../../components/ErrorBanner";
import { COMMON_TEXT, ERROR_TEXT } from "../../text";

/** 任意错误 → 给用户看的中文：服务端 message 优先，断网给统一提示。 */
export function errText(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof TypeError) return ERROR_TEXT.offline;
  return ERROR_TEXT.unknown;
}

/** 查询的加载态与错误态；成功时渲染 children(data)。 */
export function QueryBoundary<T>({
  query,
  children,
}: {
  query: UseQueryResult<T>;
  children: (data: T) => ReactNode;
}) {
  if (query.isPending) return <div className="muted">{COMMON_TEXT.loading}</div>;
  if (query.isError) return <ErrorBanner>{errText(query.error)}</ErrorBanner>;
  return <>{children(query.data as T)}</>;
}

export function SettingsCard({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <section className="settings-card">
      {title && <h3>{title}</h3>}
      {children}
    </section>
  );
}
