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

// ---- 第 3 段：文献库、阅读窗格、入库与审核 ----
import type { components } from "./api/schema";

export const PAPER_TYPE_LABELS: Record<components["schemas"]["PaperType"], string> = {
  computational: "计算",
  experimental: "实验",
  combined: "计算+实验",
  review: "综述",
};

export const PAPER_STATUS_LABELS: Record<components["schemas"]["Status"], string> = {
  unread: "未读",
  skimmed: "略读",
  read: "已读",
};

export const LIBRARY_TEXT = {
  searchLabel: "关键词搜索",
  searchPlaceholder: "标题、作者、关键词…",
  fulltext: "含正文",
  tags: "标签",
  tagAll: "全部命中",
  journals: "期刊",
  yearFrom: "起始年份",
  yearTo: "截止年份",
  type: "类型",
  status: "状态",
  anyOption: "不限",
  topOnly: "仅顶刊",
  hasPdf: "有 PDF",
  sort: "排序",
  sortOptions: { added_desc: "入库时间（新→旧）", year_desc: "年份（新→旧）", title: "标题" },
  clear: "清除筛选",
  count: (total: number, library: number) => `共 ${total} 篇符合条件（库内 ${library} 篇）`,
  emptyLibrary: "文献库还是空的",
  emptyFiltered: "没有符合条件的文献",
  goIngest: "去入库",
  journalUnknown: "期刊未知",
  yearUnknown: "年份未知",
  note: "笔记",
  pdf: "PDF",
  noPdf: "无PDF",
  prevPage: "上一页",
  nextPage: "下一页",
  pageInfo: (page: number, pages: number) => `第 ${page} / ${pages} 页`,
  jumpTo: "跳到页码",
  opened: (name: string) => `已用系统程序打开：${name}`,
  openFailed: "打开失败",
} as const;

export const PANE_TEXT = {
  label: "阅读窗格",
  close: "关闭",
  notFound: "找不到这篇（可能已改名或删除）",
  openPdf: "打开 PDF",
  noPdf: "无PDF",
  openSi: (n: number) => `SI ${n}`,
  openNote: "用编辑器打开笔记",
  copyKey: "复制 citekey",
  copied: "已复制",
  more: "更多",
  authorsMore: (n: number) => `等 ${n} 人（展开）`,
  authorsLess: "收起",
  tags: "标签",
  type: "类型",
  methods: "方法关键词",
  characterization: "表征方法",
  system: "体系",
  noBody: "（笔记还没有正文）",
  regenerate: "重生成笔记",
  performance: "抽取性能数据",
  rename: "改名 citekey",
  merge: "合并到另一篇",
  delete: "删除",
  enrich: "补卷期页",
  preview: "预览",
  newCitekey: "新的 citekey",
  targetCitekey: "合并到哪一篇（目标 citekey）",
  mergeHint: "当前这篇会并入目标文献，并移入回收区。可输入标题或 citekey 搜索。",
  deleteBody: "这篇会被移入回收区，可在设置 → 维护 → 回收区恢复。",
  regenLead: (calls: number) => `将重新生成笔记，预计 LLM 调用 ${calls} 次。`,
  perfLead: (calls: number) => `将抽取性能数据，预计 LLM 调用 ${calls} 次。`,
  skipped: "跳过",
  noTargets: "没有需要处理的目标",
} as const;

export const REVIEW_KIND_LABELS: Record<components["schemas"]["ReviewItem"]["kind"], string> = {
  duplicate: "疑似重复",
  doi_unverified: "DOI 待核实",
  si_pairing: "SI 配对",
  metadata_missing: "元数据缺失",
  non_journal: "非期刊材料",
  needs_ocr: "疑似扫描件",
};

/** 裁决按钮文字。键类型取自生成的 OpenAPI 判别联合：后端新增 action 时这里会编译报错。 */
export type ResolveBody = components["schemas"]["Skip"]
  | components["schemas"]["Exclude"]
  | components["schemas"]["Keep"]
  | components["schemas"]["IngestMeta"]
  | components["schemas"]["UseDoi"]
  | components["schemas"]["NoDoi"]
  | components["schemas"]["Bind"]
  | components["schemas"]["IngestAsPaper"]
  | components["schemas"]["Retry"];

export const REVIEW_ACTION_LABELS: Record<ResolveBody["action"], string> = {
  skip: "跳过（确认重复 / 丢弃）",
  exclude: "永不入库",
  keep: "保留文件，稍后处理",
  ingest: "入库",
  use_doi: "用这个 DOI 入库",
  no_doi: "不用 DOI 入库",
  bind: "绑定为 SI",
  ingest_as_paper: "当作主论文入库",
  retry: "重新识别",
};

export const INGEST_TEXT = {
  inboxEmpty: "inbox 里没有待处理的文件",
  colName: "文件名",
  colSize: "大小",
  colTime: "放入时间",
  previewIngest: "预览入库",
  clearInbox: "清理 inbox",
  clearBody: (n: number) => `将把 inbox 里的 ${n} 个文件移入回收区（可恢复）。`,
  clearDone: (n: number) => `已把 ${n} 个文件移入回收区`,
  previewTitle: "预览入库",
  willProcess: (n: number) => `将处理 ${n} 个文件`,
  willSkip: (n: number) => `跳过 ${n} 个`,
  estimate: (n: number) => `预计 LLM 调用约 ${n} 次`,
  nothingToDo: "没有可处理的文件",
  includeNonJournal: "包含非期刊材料",
  limit: "本次最多",
  limitUnit: "篇",
  start: "开始入库",
  summaryTitle: "入库结果",
  summaryIngested: (n: number) => `新入库 ${n} 篇`,
  summaryDuplicates: (n: number) => `重复 ${n}`,
  summaryReview: (n: number) => `进审核 ${n}`,
  summaryErrors: (n: number) => `出错 ${n}`,
  summaryNotDone: (status: string) => `入库任务未正常结束：${status}`,
  reviews: "审核队列",
  reviewsEmpty: "没有待审核项",
  allKinds: "全部",
  kindFilter: "按种类筛选",
  closeDetail: "关闭详情",
  source: "源文件",
  newFile: "新文件",
  existing: "库内已有",
  titleLabel: "标题",
  journalLabel: "期刊",
  yearLabel: "年份",
  doiLabel: "DOI",
  similarity: "相似度",
  candidates: "候选主论文",
  extractedDoi: "抽取到的 DOI",
  foundDoi: "Crossref 找到的 DOI",
  fillable: "可补充的字段",
  year: "年份",
  journal: "期刊",
  journalAbbr: "期刊缩写",
  condensedTitle: "简短标题",
  doi: "DOI",
  citekey: "citekey",
  pages: "页数",
  chars: "字符数",
  resolved: (key: string | null) => (key ? `已入库：` : "已处理"),
  excludeTitle: "永不入库",
  excludeBody: "这个文件以后不会再被入库，确定吗？",
  noMoreReviews: "审核队列已清空",
  notFound: "找不到这个审核条目",
} as const;
