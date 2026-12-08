import { jobStatusLabel } from "../text";

/** 任务状态彩色标签；颜色在 theme.css 里按状态名取主题变量。 */
export function StatusTag({ status }: { status: string }) {
  return <span className={`status-tag ${status}`}>{jobStatusLabel(status)}</span>;
}
