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

// ---- 第 5 段：设置页 ----
export const SETTINGS_TEXT = {
  title: "设置",
  sections: {
    library: "文献库",
    key: "LLM 密钥",
    profile: "课题说明",
    vocab: "词表",
    config: "库配置",
    extension: "浏览器扩展",
    maintenance: "维护",
    usage: "用量",
  } as Record<string, string>,
  saved: "已保存",
  save: "保存",

  // 文献库
  libCurrent: "当前库",
  libName: "库名",
  libPath: "路径",
  libFormat: "格式版本",
  libPapers: "篇数",
  libRecent: "最近用过的库",
  libRecentNone: "没有最近用过的库",
  libMissing: "（不存在）",
  libSwitch: "切换",
  libCurrentTag: "当前",
  libBusy: "有任务在运行，暂时不能切换。",
  libForce: "强制切换（运行中的任务会被中断）",
  libForceGo: "强制切换",
  libCreate: "新建库",
  libCreatePath: "新库路径",
  libCreateName: "库名",
  libCreateHint: "可从资源管理器地址栏复制",
  libCreatePreview: "预览新建",
  libCreateTitle: "新建文献库",
  libCreateWill: (path: string, name: string) => `将在 ${path} 创建名为「${name}」的空库`,
  libCreated: (root: string) => `已创建：${root}`,
  libSwitchToNew: "切换到新库",
  libPathRequired: "请填写路径",

  // 密钥
  keyState: "密钥状态",
  keySet: "已设置",
  keyUnset: "未设置",
  keySource: { env: "来自环境变量", keyring: "来自系统凭据库", none: "" } as Record<string, string>,
  keyInput: "新的 LLM 密钥",
  keySave: "保存到系统凭据库",
  keyDelete: "删除密钥",
  keyDeleteTitle: "删除 LLM 密钥",
  keyDeleteBody: "将从系统凭据库删除已保存的密钥，之后入库与引文献不可用，直到重新设置。",
  keyEnvNote: "当前密钥来自环境变量，删除操作只影响系统凭据库。",
  keyNote: "密钥只写入系统凭据库，界面不会再显示它。",
  keyEmpty: "请输入密钥",
  keySaved: "密钥已保存",
  keyDeleted: "密钥已删除",

  // 课题说明
  profileHint: "保存后下次入库生效；留空则笔记里写“未配置课题背景”。",
  profileEdit: "编辑（Markdown）",
  profilePreview: "预览",
  profileSaveTitle: "保存课题说明",

  // 词表
  vocabTabs: {
    tags: "标签词表",
    journals: "期刊与顶刊",
    characterization: "表征方法",
    discovery: "查新分类规则",
  } as Record<string, string>,
  vocabSaveTitle: (name: string) => `保存词表：${name}`,
  vocabErrorLines: (lines: number[]) => `出错位置：第 ${lines.join("、")} 行`,
  vocabJournals: "期刊一览（只读）",
  colJournalName: "全名",
  colJournalAbbr: "缩写",
  colJournalTop: "顶刊",
  yes: "是",
  editorLabel: "YAML 编辑器",

  // 库配置
  cfgApply: "应用",
  cfgReadonly: "只读",
  cfgSectionOther: "其他",
  cfgNeedNumber: "请输入数字",
  cfgNeedJson: "请输入合法的 JSON 数组",
  cfgTitle: (key: string) => `修改配置：${key}`,
  cfgOld: "修改前",
  cfgNew: "修改后",
  cfgNoChange: "与当前值相同，没有变化。",
  cfgDone: (key: string) => `已更新 ${key}`,

  // 维护
  doctorTitle: "体检",
  doctorRun: "开始体检",
  doctorRerun: "重新体检",
  doctorAll: "显示全部（含提示）",
  doctorOk: "没有发现问题",
  doctorSeverity: { error: "错误", warning: "警告", info: "提示" } as Record<string, string>,
  indexTitle: "重建索引",
  indexRun: "重建索引",
  indexResult: (added: number, updated: number, removed: number, unchanged: number) =>
    `新增 ${added}，更新 ${updated}，移除 ${removed}，未变 ${unchanged}`,
  indexErrors: (n: number) => `${n} 篇出错`,
  normTitle: "规范化表征方法",
  normRun: "规范化表征方法…",
  normDone: (n: number) => `已规范化 ${n} 篇`,
  normNone: "没有需要改动的文献",
  normUnmapped: "未能映射",
  normCandidates: "新增候选词",
  abbrTitle: "改期刊缩写",
  abbrOld: "旧缩写",
  abbrNew: "新缩写",
  abbrRun: "预览改名…",
  abbrRequired: "请填写新旧缩写",
  abbrDone: (n: number) => `已改名 ${n} 篇`,
  abbrRenames: "将改名",
  abbrNoteEdits: "将改的笔记",
  abbrTopicEdits: "将改的综述",
  trashTitle: "回收区",
  trashEmpty: "回收区是空的",
  trashColTime: "时间",
  trashColFiles: "内容",
  trashColOp: "来源操作",
  trashRestore: "恢复",
  trashRestoreTitle: "恢复回收区内容",
  trashConflicts: "已存在同名文件，恢复会失败：",
  trashPerf: (n: number) => `将同时恢复 ${n} 行成效数据`,
  trashRestored: (n: number) => `已恢复 ${n} 个文件`,
  exportTitle: "批量导出",
  exportKind: "格式",
  exportKinds: { bib: "BibTeX（.bib）", ris: "RIS（.ris）", xlsx: "Excel（.xlsx）", folder: "PDF 文件夹" } as Record<string, string>,
  exportName: "文件名（可空，不含扩展名）",
  exportDest: "导出目录（绝对路径）",
  exportDestRequired: "请填写导出目录",
  exportRun: "导出全部文献",
  exportFolderTitle: "导出到文件夹",
  exportDownload: "下载",
  exportDone: "导出完成",
  exportFolderDone: (dest: string) => `已导出到：${dest}`,
  exportItems: (n: number) => `将复制 ${n} 个文件`,
  exportNoDownload: "文件在库外，不能在界面下载。",

  // 用量
  usageSince: "起始日期（可空）",
  usageEmpty: "还没有 LLM 调用记录",
  colTier: "档位",
  colModel: "模型",
  colCalls: "调用次数",
  colPrompt: "输入 token",
  colCompletion: "输出 token",

  // 扩展
  extPaired: "已配对",
  extUnpaired: "未配对",
} as const;
