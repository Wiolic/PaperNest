// 面向用户的中文文字集中放这里；组件里不散落字符串常量（一次性的长句除外）。

/** 后端任务种类（services/job_kinds.py 的 JOB_KIND_NAMES）→ 中文名。 */
export const JOB_KIND_LABELS: Record<string, string> = {
  ingest: "入库",
  cite: "引文献",
  topic_draft: "综述草拟",
  performance: "成效统计",
  regenerate: "重新生成笔记",
  discover: "查新",
  acquire: "下载文献",
  acquire_assist: "协助下载",
};

export function jobKindLabel(kind: string): string {
  return JOB_KIND_LABELS[kind] ?? kind;
}

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
  interrupted: "已中断",
};

export function jobStatusLabel(status: string): string {
  return JOB_STATUS_LABELS[status] ?? status;
}

export const NAV_ITEMS = {
  overview: "总览",
  library: "文献库",
  ingest: "入库与审核",
  cite: "引文献",
  topics: "综述",
  discover: "查新与下载",
  word: "Word",
  jobs: "任务",
  settings: "设置",
} as const;

export const ERROR_TEXT = {
  sessionExpiredTitle: "会话已失效",
  sessionExpired: "请回到运行 papernest serve 的窗口，用它打印的地址重新打开。",
  badHostTitle: "访问地址不被接受",
  badHost: "请改用 127.0.0.1 访问（例如 http://127.0.0.1:8765），不要用 localhost 或其他名字。",
  offline: "连不上 PaperNest（服务已停止？）",
  locked: "库正被其他任务占用，稍后再试",
  viewJobs: "查看任务",
  credentialsMissing: "还没有配置所需的密钥",
  goSettings: "去设置页配置",
  rateLimited: "今日机构下载额度已用完",
  unknown: "出了点问题，请重试",
} as const;
