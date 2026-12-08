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

export const UI_TEXT = {
  appName: "PaperNest",
  searchPlaceholder: "搜索文献库…",
  jobsLabel: "任务",
  noActiveJobs: "没有运行中的任务",
  allJobs: "全部任务",
  confirm: "确认",
  cancel: "取消",
  close: "关闭",
  confirmApply: "确认执行",
  planLoading: "正在生成预览…",
  planWarnings: "注意",
  planChanges: "将要改动",
  planNoChange: "没有需要改动的内容",
  planRaw: "详细数据",
  viewJob: "查看",
  jobStarted: (name: string) => `已开始：${name}`,
  jobSucceeded: (name: string) => `${name}已完成`,
  jobFailed: (name: string) => `${name}失败`,
  jobCancelled: (name: string) => `${name}已取消`,
  jobInterrupted: (name: string) => `${name}被中断`,
  cancelJob: "取消",
  cancelling: "正在取消…",
  dropRelease: "松开以放入 inbox",
  dropHint: "把 PDF 或 Word 文件拖到这里，或",
  chooseFiles: "选择文件",
  goIngest: "去入库",
  uploadedToInbox: (n: number, dup: number) =>
    dup > 0 ? `已放入 inbox ${n} 个文件（${dup} 个重复已跳过）` : `已放入 inbox ${n} 个文件`,
  rejectedFiles: (names: string[]) => `只接受 .pdf .docx .doc，已拒绝：${names.join("、")}`,
  noLibrary: "未打开文献库",
  reviewsOpen: (n: number) => `${n} 项待审核`,
  pending: "…",
} as const;

export const PAGE_TITLES: Record<string, string> = {
  "/": NAV_ITEMS.overview,
  "/library": NAV_ITEMS.library,
  "/ingest": NAV_ITEMS.ingest,
  "/cite": NAV_ITEMS.cite,
  "/topics": NAV_ITEMS.topics,
  "/discover": NAV_ITEMS.discover,
  "/word": NAV_ITEMS.word,
  "/jobs": NAV_ITEMS.jobs,
  "/settings": NAV_ITEMS.settings,
};

/** 按路径前缀取页面标题（`/settings/key` → 设置）。 */
export function pageTitle(pathname: string): string {
  if (pathname === "/") return PAGE_TITLES["/"]!;
  const seg = "/" + (pathname.split("/")[1] ?? "");
  return PAGE_TITLES[seg] ?? UI_TEXT.appName;
}

export const COMMON_TEXT = {
  loading: "加载中…",
  noPdfSuffix: "其中有 PDF",
} as const;

export const OVERVIEW_TEXT = {
  noKey: "未设置 LLM 密钥，入库与引文献不可用",
  goSettings: "去设置",
  cardPapers: "文献",
  cardPapersSub: (withPdf: number) => `其中 ${withPdf} 篇有 PDF`,
  cardInbox: "inbox 待处理",
  cardReviews: "待审核",
  cardKeywords: "关键词",
  cardWanted: "待下载",
  previewIngest: "预览入库",
  recent: "最近新增",
  noRecent: "还没有文献，先把 PDF 拖进来吧",
  note: "笔记",
  runningJobs: "运行中的任务",
  moreJobs: (n: number) => `还有 ${n} 个`,
  usageTitle: "近 7 天 LLM 用量",
  usageNone: "近 7 天没有 LLM 调用",
  usageTier: (tier: string, calls: number, tokens: number) => `${tier} ${calls} 次 / ${tokens} token`,
  emptyLibrary: "文献库还是空的",
} as const;

export const JOBS_TEXT = {
  colKind: "种类",
  colStatus: "状态",
  colProgress: "进度",
  colCreated: "创建时间",
  colDuration: "耗时",
  filterLabel: "按状态筛选",
  filterAll: "全部",
  empty: "还没有任务",
  emptyFiltered: "没有符合条件的任务",
  params: "参数",
  logs: "日志",
  noLogs: "（暂无日志）",
  backToLatest: "回到最新",
  live: "实时状态",
  result: "结果",
  error: "错误",
  errorDetails: "详细信息",
  resume: "续跑",
  resumed: (name: string) => `已开始续跑：${name}`,
  back: "返回任务列表",
  notFound: "找不到这个任务",
} as const;

export const WORD_TEXT = {
  intro: "在 Word 里插入与重排引用的功能将在下一版本（阶段 10）提供。",
  empty: "暂时还不能在这里使用 Word 功能",
  action: "去文献库",
} as const;
