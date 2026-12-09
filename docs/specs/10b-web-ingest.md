# 阶段 10b 规格：网页条目与网址入库

执行档位：Sonnet（P01 用户消息的改动、第 6 节界面由架构档复核；第 9 节 ★ 手工验收由架构档主持、用户在场）。
前置：阶段 10 第 0b 段已完成（`webpage` 数据模型，见第 1 节）。与阶段 10 第 2–4 段改的文件基本不重叠，可并行（各用 worktree）；建议在阶段 10 ★ 验收前合入，库格式 v2 一次发布。
前置阅读：`docs/DATA_MODEL.md` 第 1、3.2、4、7、10 节；`docs/ARCHITECTURE.md` 第 2、5、6、7 节；`docs/specs/05-ingest.md`（入库流水线、查重、审核）；`docs/specs/08-discovery.md` 中"想要的文献"（wanted）一节；`docs/specs/10-word.md` 第 0.1、3.2 节。

## 0. 来由与裁决（用户 2026-12-09 定，架构档细化）

用户要求网页也能入库、被引用。用户定：要收的网页以**技术文档 / 数据库条目**（软件文档、NIST、Materials Project、标准页面等）与**新闻 / 机构公告**（期刊新闻、政府或公司发布的报告页、政策公告）为主；入库方式为**粘贴网址、软件抓取**。

架构档细化：

- 网页是正式条目，`entry_type = webpage`，照常生成 citekey、精读笔记、可检索、可引用、可导出。不按网页类别（文档 / 新闻 / 博客）再细分或过滤：凡是用户主动给的网址都收。
- 网页条目必须有 `url` 与 `accessed`（访问日期），引用样式（GB/T 7714 的 `[EB/OL]`、APA 的网址）靠这两项。
- 抓取只取**一次**并存快照，之后笔记、引用都以快照为准；不做定期重抓（以后需要再加"重新抓取"）。
- 不做浏览器扩展"一键收藏"（用户未选）。需登录才能看的页面抓不到，按第 3.3 节报"抓取失败"，用户可把页面另存为 PDF 走普通入库并手填网址。

## 1. 数据模型（阶段 10 第 0b 段实现，DATA_MODEL 以此为准）

- `entry_type` 增 `webpage`（库格式 v2 的一部分，不另升版本）。
- frontmatter 新增两个**可选键**，位置紧跟 `doi` 之后，**只在非空时写出**（旧笔记不必改写，读入时缺省为 null）：
  - `url: str | null`：经 `core.models.normalize_url` 归一（只允许 `http`/`https`；scheme 与主机名小写；去默认端口、去 `#片段`；保留查询串；不去尾斜杠）。任何 `entry_type` 都可有 `url`（如从网址入库的 PDF）；`webpage` 必须有。
  - `accessed: date | null`：抓取当天的本地日期，`YYYY-MM-DD`，不带引号写出、读入为 `date`。`webpage` 必须有，其他类型一般为空。
  - 校验：`entry_type = webpage` 而缺 `url` 或 `accessed` 时，笔记读入**不**拒绝（手写容错），由 doctor 报 `webpage_incomplete`（warning）。
- `journal` 对 `webpage` 表示"网站或发布机构名"（如 `NIST Chemistry WebBook`、`Materials Project`、`国家能源局`）。
- `year`：页面标明的发布或最后更新年份；没有就 null（不用访问年代替）。
- 主文件：`papers/<citekey>.html`，为抓取到的原始 HTML 字节（不含图片、样式表等附属资源），是真源。`text/<citekey>.txt` 为抽出的正文。`Library` 按 citekey 找主文件时，扩展名集合加入 `html`。
- citekey 中段：网站名在 `journals.yaml` 里就用其缩写，否则 `Web`。网站名不由 LLM 建议缩写、不收编进 `journals.yaml`（同 10-word 第 0.1 节非期刊条目）。
- 导出与引用映射（`services/exports.py` 与 `paper_to_csl`，测试逐项断言）：

| | BibTeX | RIS | CSL |
|---|---|---|---|
| 类型 | `@misc` | `TY  - ELEC` | `type: webpage` |
| 网站名 | `howpublished` | `T2` | `container-title` |
| 网址 | `url` | `UR` | `URL` |
| 访问日期 | `urldate`（`YYYY-MM-DD`） | `Y2`（`YYYY/MM/DD`） | `accessed: {"date-parts": [[y, m, d]]}` |

  其他 `entry_type` 有 `url` 时：BibTeX 写 `url`；RIS 写 `UR`（已有 DOI 链接时两条都写）；CSL **只在 `doi` 为空时**写 `URL`（避免 APA 等样式在有 DOI 时再印一遍网址）。
- `index.db`：`papers` 表加 `url`、`accessed` 两列，递增 index 的 `schema_version`（自动重建）。
- 查重：`url` 归一后完全相同即视为重复（与 DOI 相同同级），其余查重层照旧（标题相似）。

## 2. 抓取适配器（`adapters/web.py`）

- `WebFetcher` 协议：`fetch(url: str) -> FetchedPage{final_url, status, content_type, charset, body: bytes, fetched_at}`；实现用现有 `adapters/http.py` 的 httpx 客户端（User-Agent 与联系邮箱沿用 `[network]`；遵守现有缓存与重试，抓取结果**不进** HTTP 缓存）。
- 限制：只允许 `http`/`https`；跟随重定向 ≤ 5 次；单页 ≤ `[web] max_page_mb`（默认 10）；超时 30 秒；`Content-Type` 只接受 `text/html`、`application/xhtml+xml`、`application/pdf`，其余报 `unsupported_content`。
- 本机与内网地址一律拒绝：主机名解析后（含每次重定向的目标）落在回环、私有、链路本地、保留网段（IPv4 与 IPv6）的，报 `blocked_address`。为什么：入口有 MCP，网址可能来自模型或网页内容，不能让它借本软件去访问本机 API 或内网服务。
- 不执行 JavaScript、不用浏览器、不带用户 cookie。纯前端渲染的页面抓到的正文过短时按第 3.3 节报失败。
- 测试一律用替身（录制好的 HTML 样例，放 `tests/fixtures/web/`，虚构内容）；不触网。

## 3. 正文抽取与元数据（`services/web_extract.py`，纯函数）

### 3.1 抽取

- 用 trafilatura（Apache-2.0；新增可选依赖组 `web = ["trafilatura"]`，并入 `all`）从 HTML 抽正文与元数据。编码按 HTTP 头 → `<meta charset>` → trafilatura 自动判断的顺序取。
- 元数据优先级（逐项取第一个非空）：
  - 标题：`citation_title` → `og:title` → trafilatura 标题 → `<title>`（去掉" - 站点名"这类尾缀，只在尾缀与站点名一致时去）。
  - 作者：`citation_author`（多个）→ `<meta name="author">` → trafilatura 作者；机构作者原样保留（`split_person_name` 会当 literal）。拿不到为 `[]`。
  - 网站名（写 `journal`）：`og:site_name` → `citation_publisher` / `DC.publisher` → trafilatura sitename → 主机名（去 `www.`）。
  - 日期：`citation_publication_date` / `article:published_time` → `article:modified_time` / `dateModified` → trafilatura 日期；只取年份写 `year`。
- 结果 `WebExtract{title, authors, site_name, year, text, doi_hint, pdf_hint, warnings}`。

### 3.2 网址分流（`classify_fetched(page, extract) -> Route`）

按顺序判定：

1. `Content-Type` 为 PDF → `pdf`：存入 `inbox/`，走普通 PDF 入库，入库后在笔记里写 `url`（`accessed` 不写）。
2. HTML 里有 `citation_doi`、`dc.identifier`（DOI 形态）或 `citation_pdf_url` → `paper_landing`：这是论文落地页，**不**当网页收。DOI 已在库里则报"已在库中：<citekey>"；否则加入"想要的文献"（复用 `services/acquire_wanted.wanted_from_dois`），提示用户去下载页用协助下载或扩展取 PDF。
3. 正文少于 `[web] min_text_chars`（默认 500）→ `too_short`：报失败，原因写"正文过短，可能需要登录或页面靠脚本渲染；可在浏览器里另存为 PDF 后入库"。
4. 其余 → `webpage`。

### 3.3 失败与审核

- 抓取失败（网络错误、4xx/5xx、`blocked_address`、`unsupported_content`、`too_short`）不建审核项，只在计划与报告里逐条列出原因（中文）。
- `webpage` 条目进入入库流水线后，缺标题、查重命中等情况沿用阶段 5 的审核类别（`duplicate`、`metadata_missing` 等）；`metadata_missing` 对 `webpage` 只看标题，不看年份与出处（年份可缺，出处至少有主机名）。

## 4. 服务（`services/ingest_web.py`）

- `plan_ingest_urls(ctx, urls: list[str]) -> UrlIngestPlan`：同步执行，不调 LLM。逐条：归一网址 → 查库内 `url` 重复 → 抓取 → 抽取 → 分流。返回每条的 `route`、标题、网站名、失败原因，以及预计 LLM 调用次数（`webpage` 与 `pdf` 各 1 次 P01）。单次 ≤ 20 个网址；抓取逐个进行、同一主机间隔 ≥ 2 秒。抓到的页面暂存在 `.papernest/cache/web/<plan_id>/`，计划 1 小时内有效。
- `apply_ingest_urls(ctx, plan_id, selected: list[int] | None = None) -> Job`：提交任务 `ingest_url`（新 `JobKind`，登记进 `services/job_kinds.py`）。`pdf` 条目移入 `inbox/` 后复用现有入库任务的单篇处理；`webpage` 条目：
  - 文字：`extract.text`；交 P01 时在用户消息开头加一行"来源：网页快照（<网站名>，<url>，访问于 <日期>）。这不是期刊论文，请按网页内容写笔记。"（只改用户消息，不改 system；`PROMPT_VERSION` 不变，用户消息本就是缓存键的一部分）。
  - P01 返回后，代码把 `entry_type` 强制为 `webpage`；`title`/`authors`/`year`/`journal` 以第 3.1 节抽取结果为准，抽取为空的项才用 P01 的值；`doi` 一律为 null。
  - 写 `papers/<ck>.html`（原始字节）、`text/<ck>.txt`、笔记（`url`、`accessed`）走现有 `ingest_commit`（`Library.atomic_write`），不另写一套提交逻辑。
  - `paper_landing` 条目在 apply 时加入 wanted（已在库的跳过）。
- `regenerate`（阶段 7）对 `webpage` 条目：重读 `text/<ck>.txt`，保持 `entry_type`、`url`、`accessed` 不变。
- `maintenance.rename`/`merge`/`trash` 处理 `papers/<ck>.html` 与处理 pdf 相同（`Library` 方法统一负责）。
- doctor：`webpage_incomplete`（缺 url 或 accessed）；`papers/<ck>.html` 缺失按现有"主文件缺失"规则报。

## 5. 配置与错误码

- `[web]`（新节，键都有默认值，不升 `format_version`）：`max_page_mb = 10`、`min_text_chars = 500`、`per_host_interval_s = 2`。
- 错误码：抓取失败不抛错（逐条记原因）；网址不合法（非 http/https、解析失败）抛 `ErrorCode.INVALID_ARGUMENT`（沿用现有）；超过 20 个抛 `INVALID_ARGUMENT`；`trafilatura` 未安装抛 `NOT_SUPPORTED` 并提示安装 `web` 依赖组。

## 6. 三入口与前端

- REST：`POST /ingest/urls/plan`（`{urls}` → 计划）、`POST /ingest/urls/apply`（`{plan_id, selected}` → 任务）；`GET /papers/{citekey}/snapshot`：返回 `papers/<ck>.html`，响应头 `Content-Security-Policy: sandbox`、`X-Content-Type-Options: nosniff`（快照里的脚本不执行、不能访问本软件 API）。
- CLI：`papernest ingest url <URL>... [--yes] [--json]`：先打印计划，`--yes` 或确认后执行。
- MCP：`ingest_urls_plan`、`ingest_urls_apply`（与其他写工具一样，apply 需要显式确认参数）。
- 前端：
  - 入库页加"从网址入库"：多行输入框（每行一个网址）→"预览"显示计划表（标题、网站、分流结果与中文原因，可勾选）→"入库"。
  - 阅读窗格与文献卡片：`webpage` 条目把"PDF"按钮换成"原网页"（系统浏览器打开 `url`）与"快照"（新标签页打开 `/papers/{ck}/snapshot`）。
  - 类型显示名：`webpage` → "网页"（同时补上 `conference` 会议论文、`chapter` 书章等，如界面有显示 entry_type 的地方）。
- OpenAPI 再生成、vitest 覆盖输入与计划表。

## 7. 测试（pytest，全部替身，不触网）

- `normalize_url` 各例；frontmatter 往返（有 / 无 `url`、`accessed`，无时不写出键）；旧笔记读入不变。
- 适配器：重定向链、超限、内容类型、`blocked_address`（`localhost`、`127.0.0.1`、`10.x`、`192.168.x`、`[::1]`、重定向到内网）。
- 抽取：元数据优先级每项至少一例；中文页面编码（GBK 声明）；标题尾缀去除。
- 分流四类；落地页加入 wanted 与已在库两种情况。
- 服务：plan 不调 LLM；apply 写出的文件集合（html、txt、md）；`entry_type` 强制为 webpage；查重（同一网址第二次入库为 duplicate）；同主机间隔（假时钟）。
- 导出：BibTeX/RIS/CSL 的网页映射与"其他类型有 url"的规则；`paper_to_csl` 的 `accessed`。
- 渲染：第 0b 段已把网页样例条目加进 `tests/fixtures/word/items.yaml` 并为每个保留样式写了期望文字。
- 入口：REST 状态码与快照响应头；CLI `--json`；MCP 工具清单。

## 8. 切分

| 段 | 内容 | 依赖 | 备注 |
|---|---|---|---|
| （阶段 10 第 0b 段） | 第 1 节：数据模型、导出、`paper_to_csl`、样例与期望文字 | 阶段 10 第 1 段 | 在阶段 10 里做，库格式 v2 一起定 |
| 1 | 第 2、3 节：`adapters/web.py`、`web_extract.py`、配置 `[web]`、依赖组 | 0b | |
| 2 | 第 4、5 节：服务、任务、regenerate/maintenance/doctor 适配 | 1 | P01 用户消息改动由架构档审读 |
| 3 | 第 6 节：三入口、前端、OpenAPI | 2 | 界面由架构档复核 |
| 4 | ★ 用户在场验收（第 9 节） | 3 | |

## 9. 手工验收清单（用户在场，真实库，真实网络）

1. 一次粘贴 5 个网址：一个技术文档或数据库条目页、一个机构公告页、一个新闻页、一个期刊论文落地页、一个直链 PDF。预览分流正确（3 个网页、1 个落地页、1 个 PDF），每条有标题与网站名。
2. 入库后 3 个网页条目的笔记可读、标签与关键词合理；`url`、`accessed` 正确；"快照"能打开且页面里的脚本不运行；"原网页"用系统浏览器打开。
3. 落地页进了"想要的文献"（或提示已在库）；PDF 条目照常入库且笔记带 `url`。
4. 同一网址再入库一次，判为重复。
5. 一个需要登录的页面或纯脚本渲染的页面，预览里给出"正文过短……可另存为 PDF"的原因，不建条目。
6. 在 Word 里引用一个网页条目，切 GB/T 7714 顺序编码（显示 `[EB/OL]` 与访问日期）和 APA（显示网址），两种都对；导出 BibTeX/RIS 后 EndNote 能识别为网页类型。
