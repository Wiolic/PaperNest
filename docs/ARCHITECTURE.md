# PaperNest 架构

本文件定义模块边界、依赖方向和通用约定。数据格式见 `DATA_MODEL.md`，旧功能对照见 `LEGACY_MAP.md`，各阶段的落地细节见 `specs/`。三者冲突时以 `DATA_MODEL.md` 为准，其次本文件。

## 1. 总体形态

- 名称：**PaperNest**，旧系统 PaperTrail（v1）的重写版，原计划名"PaperTrail 2.0"。旧仓库 `Wiolic/PaperTrail` 保留给 v1，新仓库为 `Wiolic/PaperNest`。所有标识统一用新名：包与命令 `papernest`、环境变量前缀 `PAPERNEST_`、库配置 `papernest.toml`、库内目录 `.papernest/`、凭据服务名 `papernest`、错误基类 `PaperNestError`。文中提到"旧系统""旧库"时仍指 PaperTrail v1 及其路径 `D:\Desktop\Reference\PaperTrail`。
- 一个 Python 包 `papernest`（Python ≥ 3.11），MIT 许可。
- 软件与数据分离：软件安装在系统里；"文献库"是用户选定的一个文件夹（下称库）。一个进程同一时刻只打开一个库。
- 各入口共用同一服务层，任何功能都必须先是一个服务函数，再被入口暴露：
  - 桌面界面（阶段 10c 起的主界面）：`papernest gui` / `papernest-gui`，PySide6 原生窗口，**在进程内直接调用服务**，不经 HTTP。
  - ~~Web UI~~（阶段 9–10b）：已退役（阶段 10c，2026-12-13），由桌面界面取代。
  - REST API：`papernest serve` 启动的本机 HTTP 服务（供脚本与浏览器扩展相关接口使用，不再托管页面）。
  - CLI：`papernest <命令>`，全部支持 `--json`。
  - MCP server：`papernest mcp`，供 agent 调用。

## 2. 分层与依赖方向

```
interfaces/   api  cli  mcp  gui(PySide6，阶段 10c)
     │  只调用 services，不直接碰 core 的写操作
services/     ingest dedupe si_pairing review acquire discovery citations topics
              performance regenerate exports maintenance enrich doctor word jobs
              overview（阶段 9：总览页的只读汇总）
              refparse ingest_meta（阶段 10e：RIS/BibTeX 解析、只有题录的条目入库）
     │  调用 adapters 和 core
adapters/     base http llm crossref openalex unpaywall pdf_text secrets browser receiver web
     │  只依赖 core 的纯模块与第三方库；除 base、http 外互不依赖
core/         models note_io library index state vocab citekey textsim
              不依赖上面任何一层，不做网络访问
```

规则：

- 依赖只能向下。`core` 不 import `adapters`/`services`；`adapters` 之间不互相 import，例外是共享的 `adapters.base`（Protocol 与数据类）和 `adapters.http`。
- `adapters` 只可 import core 的纯模块：`core.models`、`core.errors`、`core.textsim`，以及 `core.library` 的模块级函数 `atomic_write`；不得使用 `Library`、`Index`、`State`、`Vocab` 实例（需要的东西由服务层以参数传入，例如缓存目录、联系邮箱、用量回调）。
- `prompts/` 只依赖 `core`（`models`、`textsim` 等纯函数模块；不 import `library`、`index`、`state`、`vocab`），被 `services` 使用。
- `core` 内部可以直接调用模块级 `atomic_write`（`note_io` 即如此）；`services` 写文件一律经 `Library` 的方法。
- 入口层不含业务逻辑：参数解析、调服务、格式化输出，仅此而已。
- 所有对外部世界的访问（网络、LLM、Word、浏览器、系统凭据）都在 `adapters/` 或 `services/word`，并以 Protocol 接口注入服务，测试里用假实现替换。
- `services/word` 是一个包（阶段 10）：算法写在纯模块里，对 `port.py` 的 `WordPort`/`DocPort` 协议编程；`win32com`、`pythoncom`、`pywintypes` 只允许出现在 `services/word/com.py`（`test_layering.py` 检查）。细节见 `specs/10-word.md` 第 4 节。
- `papernest.migrate` 是独立的一次性工具，只依赖 `core`。
- `PySide6` 只允许出现在 `interfaces/gui/`；`interfaces/gui` 与其他入口一样只调 `services`（不 import `adapters`），长任务走 `services.jobs.JobRunner`，主线程不做文件、索引、网络、COM（`test_layering.py` 与 `test_gui_static.py` 检查，细节见 `specs/10c-frontend-redo.md` 第 4、6 节）。

## 3. 目录结构

```
papernest/                      仓库根
  pyproject.toml  uv.lock  README.md  LICENSE  CLAUDE.md
  src/papernest/
    __init__.py  __main__.py
    core/        models.py note_io.py library.py index.py state.py
                 vocab.py citekey.py textsim.py errors.py
    adapters/    base.py http.py llm.py crossref.py openalex.py unpaywall.py
                 pdf_text.py secrets.py browser.py receiver.py web.py
    services/    <上面列出的每个服务一个模块>  context.py
    prompts/     <每个 LLM 任务一个模块：system 模板 + pydantic 返回模型>
    word_styles/ 内置 CSL 样式文件与来源/许可说明（阶段 10，进 wheel）
    interfaces/  api/ (app.py routers/) cli/ (main.py commands.py → 超过约 400 行时拆成 commands/ 包) mcp/ (server.py)
                 gui/ (阶段 10c：app.py splash.py theme.py session.py main_window.py pages/ dialogs/ widgets/ assets/)
    migrate/     legacy.py legacy_parse.py report.py verify.py
  extension/     Edge 扩展（Manifest V3，纯 JS，无构建；阶段 8b，打包进 wheel 的 papernest/extension/）
  tests/         unit/ integration/ fixtures/ gui/（pytest-qt，阶段 10c）
  docs/          PLAN.md ARCHITECTURE.md DATA_MODEL.md LEGACY_MAP.md STATUS.md specs/
  packaging/     PyInstaller 与 Inno Setup 配置（阶段 11）
```

## 4. 核心层职责

| 模块 | 职责 |
|---|---|
| `models` | pydantic v2 模型：`Paper`（frontmatter）、`Note`（Paper + 正文各节）、`Attachment`、`PerformanceRow`、`LibraryConfig` 等笔记与库文件的模型；DOI 归一化 `normalize_doi`。所有笔记校验规则集中在这里。 |
| `note_io` | 笔记文件的读与写。读用 YAML 解析器，写用确定性输出（字段顺序固定、LF、UTF-8 无 BOM）。同一份 `Note` 写出的字节永远相同。 |
| `library` | 库的目录布局、路径计算、打开与创建、`papernest.toml` 读写、原子写（临时文件 + `os.replace`）、库级写锁、回收区。按 citekey 找文件一律精确匹配，禁止前缀通配。 |
| `index` | SQLite 索引（含 FTS5）。可随时删除重建；按笔记文件的大小 + mtime + 内容哈希做增量同步。只读查询接口供服务层使用。 |
| `state` | 不可重建的运行状态：任务、审核队列、入库台账（以源文件 sha256 为键）、抽取缓存、扫描水位、LLM 用量。行模型（`LedgerEntry`、`ReviewItem`、`JobRecord`、`Watermark` 等）定义在 `state.py` 内。 |
| `vocab` | 标签词表、期刊表（全名、缩写、别名、是否顶刊）、表征方法词表、查新分类规则的加载、校验与归一化。 |
| `citekey` | 生成（年份-期刊缩写-提炼标题）、校验、撞名加后缀。 |
| `textsim` | 标题与文件名的归一化和相似度。全系统只有这一份实现，阈值来自库配置。 |

`Library` 的主文件写入只有两条路：入库提交与 `attach_main`（阶段 10e：给原本没有主文件的条目挂 PDF，见 `specs/10e-metadata-only.md` 第 1.3 节）。

## 5. 适配层

| 模块 | 说明 |
|---|---|
| `llm` | OpenAI 兼容协议客户端。两个档位：`extract`（便宜，做结构化抽取）与 `summarize`（强，写给人看的内容与判断），模型名来自库配置。统一提供：超时、指数退避重试、并发上限、用量记录；`complete_json(tier, system, user, schema)` 用 pydantic 模型校验返回，校验失败带着错误信息重试一次，仍失败抛 `LLMOutputError`。 |
| `crossref` `openalex` `unpaywall` | 基于共享的 `http` 模块（httpx、礼貌限速、磁盘缓存到 `.papernest/cache/`）。联系邮箱从配置读，默认不带。 |
| `pdf_text` | PDF 文本抽取（pypdfium2）与 docx 文本抽取。返回文本 + 是否疑似扫描件。 |
| `secrets` | 通过 `keyring` 读写系统凭据库。环境变量 `PAPERNEST_LLM_API_KEY` 优先。任何地方都不把密钥写入库目录、日志或任务记录。阶段 10d 起另存学校账号密码（`institution_username`、`institution_password`），只写不读，唯一读出明文的路径是扩展接收端在自动登录时下发给已配对扩展（`specs/08c-autologin.md` 第 4.3 节）。 |
| `browser` | **实验性，默认关**（阶段 8 验收：对 Cloudflare 站点无效）。纯函数（规则、人机验证检测、`citation_pdf_url` 抽取）供 8b 共用。Playwright 驱动系统自带 Edge（`channel="msedge"`，有界面，持久化用户目录在 `.papernest/browser/profile`）。只提供"打开登录窗口"与"按 DOI 取回一篇 PDF"两件事；后者可读页面声明的 PDF 地址、按包内出版商规则点击下载按钮（阶段 8 用户裁定允许），遇人机验证或登录失效交还用户。不做任何伪装或绕过（无 stealth、不改 UA/指纹、不解验证码、不碰密码），细则见 `specs/08-discovery.md` 第 7 节。 |
| `receiver` | 阶段 8b：浏览器扩展的本机接收端（标准库 HTTP 服务，只绑 `127.0.0.1`，只在 `acquire assist` 运行期间监听）。校验 Host、扩展 Origin、配对令牌，只收 PDF 且有大小上限；清单、闸门、入库判断由服务层以处理器对象注入。细则见 `specs/08b-extension.md` 第 3 节。 |
| `web` | 阶段 10b：按网址抓取网页或 PDF（共享 `http` 客户端，不进缓存，不执行脚本、不带 cookie）。只允许 http/https，拒绝解析到本机与内网的地址（含重定向目标），有大小与重定向上限。细则见 `specs/10b-web-ingest.md` 第 2 节。 |
| `base` | 各适配器的 Protocol 与返回数据类（`WorkMeta`、`PdfText`、`OaResult`、`UsageRecord` …），服务层与测试替身都以它为准。 |
| `http` | 共享 HTTP 客户端：httpx、按主机的最小请求间隔、磁盘缓存、User-Agent。 |

细节见 `specs/04-adapters.md`。

## 6. 服务层约定

- 每个服务模块导出若干纯函数，第一个参数是 `ctx: ServiceContext`。`ServiceContext` 持有打开的库、索引、状态库、词表和各适配器实例。入口层负责构造它。
- 耗时操作（涉及 LLM、网络、批量文件）写成任务函数：`def run(ctx, params, job: JobHandle) -> Result`。`JobHandle` 提供 `progress(done, total, message)`、`log(text)`、`check_cancelled()`。`JobHandle` 协议在阶段 4 定义（`services/jobs.py`），后台执行器在阶段 5 实现，见 `specs/05-ingest.md` 第 2 节。
  - API 下由 `services.jobs` 的后台线程池执行，状态落 `state`，可查询、可取消、进程重启后未完成的标记为 `interrupted` 并可续跑。
  - 阶段 9 第 6 段：执行器运行任务时把 `handle.check_cancelled` 放进 `adapters/base.py` 的 `cancel_check`（ContextVar），适配层的重试退避每秒查一次，取消在 LLM 重试期间也能 ≤ 1–2 秒生效；适配层不 import services。ContextVar 不进线程池，入库等并发调用路径仍在下一检查点响应。
  - CLI 下同一个函数同步执行，进度打到终端。
- 修改库的操作分两步：`plan_*` 返回将要发生的变更清单（预览），`apply_*` 执行。API 与 CLI 默认只预览，显式确认才执行。
- 写操作在库级写锁内完成；一组相关文件变更先写临时文件，全部成功后再逐个替换；删除一律移动到回收区。
- 需要人判断的情况不抛错、不猜：生成 `ReviewItem` 进审核队列，任务继续处理下一项。裁决由 `services.review.resolve(item_id, decision)` 完成，UI、CLI、MCP 都走它。
- 外来题录文件（RIS/BibTeX）的解析只在 `services/refparse.py`（纯函数，不触网）；导出写 bib/RIS 仍在 `services/exports.py`。题录入库与 PDF 入库共用 `dedupe`、`ingest_commit` 的 citekey 与笔记组装，不另写一套（阶段 10e）。

## 7. 入口层约定

### REST API

- 前缀 `/api/v1`，FastAPI 自动生成 OpenAPI。只监听 `127.0.0.1`。
- 启动时生成随机会话令牌并打印到控制台（阶段 10c 前注入网页前端）；API 校验令牌与 `Host` 头，防止其他网页跨站调用本机服务。CLI/MCP 不经过 HTTP，不需要令牌。SSE 只能把令牌放查询串（`EventSource` 不能设头），`serve` 给 `uvicorn.access` 日志装过滤器，把 `token=` 抹成 `token=REDACTED`（阶段 9 第 6 段）。
- 错误统一为 `{"error": {"code": "...", "message": "...", "details": {...}}}`，`code` 取自 `core.errors` 的枚举。错误码到 HTTP 状态的映射只在 `interfaces/api/app.py` 维护一份，取值如下（表外的码一律 500）：

| 状态 | 错误码 |
|---|---|
| 400 | `credentials_missing` |
| 401 | `unauthorized`（阶段 6 新增：会话令牌缺失或不符） |
| 404 | `library_not_found`、`citekey_not_found`、`job_not_found`、`review_not_found`、`source_missing`、`not_found`（阶段 8 新增：wanted、查新运行、候选等非 citekey 对象找不到） |
| 409 | `citekey_exists`、`library_exists`、`file_exists`、`vocab_conflict`、`library_format_too_new`、`review_closed`、`cancelled`、`confirmation_required`（阶段 7 新增：数量或调用次数超过阈值、未带确认）、`word_unavailable`（阶段 10 新增：Word 未运行、无文档、正忙、文档不唯一、未保存、受保护，`details.reason` 区分） |
| 422 | `note_invalid`、`citekey_invalid`、`config_invalid`、`invalid_argument` |
| 421 | `bad_host`（阶段 6 新增：`Host` 头不是本机地址） |
| 423 | `locked` |
| 429 | `rate_limited`（阶段 8 新增：机构下载今日额度已用完时单独发起的请求） |
| 501 | `not_supported` |
| 502 | `external_service`、`llm_output_invalid`、`credentials_invalid` |
- 耗时操作返回 `202` + `job_id`；进度通过 `GET /api/v1/jobs/{id}/events`（SSE）推送，事件 `progress`（阶段 9 第 6 段起带当前 `status`，排队→运行即使进度未变也推一帧）、`log`、`status`（只在终态推），阶段 9 加 `snapshot`（任务的结构化实时状态 `jobs.live_json`，由 `JobHandle.snapshot()` 写，节流 ≥ 1 秒；不含令牌、cookie、带查询串的 URL，见 `specs/09-frontend.md` 第 4.2 节）。
- 不再托管静态前端（阶段 10c 第 9 节退役）：`/` 返回 404。OpenAPI 快照 `docs/openapi.json` 进 git，`papernest debug openapi --out docs/openapi.json` 导出，pytest 逐字节比对防漂移。

### CLI

- Typer。命令按名词分组：`papernest library|paper|ingest|review|discover|acquire|cite|topic|export|doctor|word|job|config|debug|serve|mcp|migrate-legacy`。`debug` 只放开发调试命令（直接调 LLM、抽 PDF 文字、查 Crossref），不承担业务。
- 每条命令支持 `--json`（机器可读，stdout 只有一个 JSON 文档）和 `--library <路径>`（全局或子命令后均可，局部优先；否则读环境变量 `PAPERNEST_LIBRARY`，再否则读用户级配置里的默认库——用户级配置文件在阶段 6 规格里定）。
- 出错时退出码 1；`--json` 下错误体 `{"error": {...}}` 写 stdout，否则错误信息写 stderr。
- 会修改库的命令默认预览，加 `--apply` 才执行。

### MCP

- 官方 `mcp` Python SDK，stdio 传输。工具与 CLI 命令一一对应，返回结构化 JSON。破坏性工具同样有 `apply` 参数，默认 false。
- 阶段 8：MCP 不能发起机构下载、不能开登录窗口或清除浏览器会话（需用户在场看着窗口）；agent 可查新、勾选待下载、下载开放获取文献。
- 阶段 8b：MCP 不能发起协助下载，也拿不到扩展配对令牌；`acquire_status` 只报是否已配对。
- 阶段 10e：MCP 可以导入题录（`ingest_meta_plan`/`ingest_meta_apply`，`file` 为本机路径）、给条目附上 PDF（复制，不动原文件）；与其他写工具一样默认只预览。
- 阶段 10：MCP 可以操作用户已打开的 Word 文档（插入、刷新、换样式、自动建议写入），这些改动在 Word 里一次 Ctrl+Z 可撤销；生成纯文本副本、旧文档升级仍需 `apply=true`。工具描述写明会修改用户文档。

### Word（阶段 10）

- 只连接已打开的 Word（`GetActiveObject`），不启动 Word、不打开用户文件（唯一例外：打开软件自己生成的纯文本副本）、不保存用户文档。
- 所有 Word 操作在全进程一把锁内串行执行；每次调用在当前线程 `CoInitialize`，端口对象不跨线程。每个写操作是 Word 里的一条自定义撤销记录。
- 插入、刷新、换样式改的是用户文档而非库，且可撤销，**不走** plan/apply；会生成副本或大面积改写的（纯文本副本、旧文档升级、阶段 10f 接管已有参考文献表）走 plan/apply。文档内数据格式见 `DATA_MODEL.md` 第 9 节。
- 阶段 10f：接管前把磁盘上的原文件复制为 `<原名>-接管前.docx`，与纯文本副本同属"在用户文档旁写软件自己生成的文件"，不覆盖已有文件；接管本身在原文档上做、一条撤销记录。认文献是纯函数（标题、年、第一作者打分），不触网、不用 LLM；只有用户对某条点"在 Crossref 上找"或"按文字建条目"时才走网络或 LLM。
- 阶段 10g（`specs/10g-word-selection-cite.md`）：选中文字引文献在 `services/word/selcite.py`，与自动建议共用 `analyze_text` 和句末插入（`sentence_insert.py`）；只读选区（端口 `SelectionInfo.text`、`sentence_at_caret`），插入是同步写、一条撤销记录，不走 plan/apply。全局快捷键（Win32 `RegisterHotKey`）只在 `interfaces/gui/hotkey.py`，键位存 `gui.ini`，不进库配置。

### 扩展接收端（阶段 8b）

- 与 REST API 是两个端口：REST 给脚本，接收端只给 PaperNest 扩展，端口 `[acquire] extension_port`，只在 assist 任务期间监听。
- 认证用配对令牌（系统凭据库 `extension_token`，由 CLI `acquire extension pair` 在终端显示一次，或由界面设置页经 `POST /api/v1/acquire/extension/pair/apply` 生成、在对话框里显示一次——阶段 9 定，见 `specs/09-frontend.md` 第 7 节；这是唯一含令牌的 REST 响应，MCP 仍拿不到），另校验 `Host` 与 `chrome-extension://` Origin；不设 CORS 头。
- 协议见 `specs/08b-extension.md` 第 3.3 节，版本前缀 `/v1`。
- 阶段 10d：协议加 `/v1/login/begin|credentials|result` 三个端点（仍是 `v1`，纯增量）。`credentials` 是全仓库唯一把学校密码交出进程的地方，六个前提缺一不可（`specs/08c-autologin.md` 第 4.3 节）；响应 `Cache-Control: no-store`，不进任何日志。自动登录设置属于用户而不属于库，存用户级配置 `[autologin]`，REST 与 MCP 只能看状态、不能写入或读出账号密码。

### 桌面界面（阶段 10c）

- PySide6（Qt Widgets，可选依赖组 `gui = PySide6-Essentials`，不含 WebEngine）。入口 `papernest.interfaces.gui:main`；单实例（QLocalServer）；启动画面；logo 唯一源 `interfaces/gui/assets/logo.svg`。
- 进程内持有 `ServiceContext` 与 `JobRunner`；读写都在工作线程（QThreadPool），结果用信号回主线程；任务进度轮询 state（与 REST 的 SSE 同一数据源）。
- 色板、字体、自绘控件、文字按墨迹居中的规则见 `specs/10c-frontend-redo.md` 第 3 节；界面状态存 `%APPDATA%\PaperNest\gui.ini`（QSettings IniFormat），日志 `%LOCALAPPDATA%\PaperNest\logs\gui.log`，都不进库、不含密钥。
- 笔记用 `QTextBrowser` + `QTextDocument.setMarkdown` 显示，不渲染原始 HTML，链接只认 `papernest://paper/<citekey>` 与经确认的 http/https。
- 测试用 pytest-qt（离屏），服务用样例库或替身；CI 只在 Windows 作业跑 `tests/gui`。

### Web（已退役，阶段 10c）

- 阶段 9–10b 的 React 单页前端已于 2026-12-13 按 `specs/10c-frontend-redo.md` 第 9 节删除（`web/`、`web_dist`、CI `web` 作业）；源码见 git 历史。`papernest serve` 只提供 REST API，不再开浏览器；用户配置的 `serve.open_browser` 已删（读入旧配置时静默丢弃），`--no-browser` 为隐藏的无效选项（`specs/10e-metadata-only.md` 第 10 节）。

## 8. 技术选型

| 用途 | 选择 | 理由 |
|---|---|---|
| 依赖与构建 | uv + hatchling，锁文件进 git | 可复现安装，一条命令建环境 |
| 数据模型 | pydantic v2 | 校验、JSON Schema、OpenAPI 一套搞定 |
| YAML | PyYAML（safe_load + 自定义确定性输出） | 够用且稳定 |
| 索引 | 标准库 sqlite3 + FTS5 | 零额外依赖 |
| 相似度 | rapidfuzz | 比 difflib 快两个数量级，许可宽松 |
| PDF 文本 | pypdfium2 | 旧系统用的 PyMuPDF 是 AGPL，不适合随 MIT 软件分发 |
| 网页正文 | trafilatura（可选依赖组 `web`，阶段 10b） | 正文与元数据抽取质量好，Apache-2.0；不用浏览器、不执行脚本 |
| HTTP | httpx | 同步异步通用，测试易打桩 |
| LLM | openai SDK（指向任意兼容端点） | DeepSeek 等供应商均兼容 |
| API | FastAPI + uvicorn | OpenAPI 自动生成 |
| CLI | Typer | 与 pydantic 风格一致 |
| 文档导出 | python-docx、openpyxl | 沿用，许可宽松 |
| 引用样式 | citeproc-py + CSL 样式文件（内置一组，打包在 `word_styles/`，CC BY-SA 3.0；用户可用 `[word] csl_dir` 另加） | 真实的期刊样式 |
| Word | pywin32（仅 Windows，可选依赖组 `word`） | COM 自动化 |
| 浏览器 | playwright（可选依赖组 `acquire`，用系统 Edge，不下载浏览器） | 机构登录会话（实验性） |
| 浏览器扩展 | Manifest V3 纯 JavaScript（`// @ts-check` + JSDoc），`node --test` | 无构建、无 npm 依赖，审阅面小 |
| 凭据 | keyring | Windows 凭据管理器 / macOS 钥匙串 |
| 检查与测试 | ruff（lint + format）、pytest、pyright（basic） | |
| 桌面界面 | PySide6-Essentials（Qt Widgets，LGPL，动态链接） | 原生窗口，不依赖浏览器与缓存；与用户已有的 XAFSmith 同一技术 |
| 打包 | PyInstaller 目录包 + Inno Setup | 面向不用命令行的用户 |

## 9. 测试策略

- `tests/unit`：core 与 services 的纯逻辑，不触网、不调 LLM。
- `tests/integration`：在临时目录建一个小库，走完整流程；LLM 与 HTTP 用录制好的回放数据。
- `tests/fixtures/library_small/`：十来篇人工构造的笔记，覆盖各种边界（标题含冒号、带逗号的列表值、`unknown` 年份、撞名后缀、多个 SI）。不使用真实文献的 PDF。
- `LEGACY_MAP.md` 第 5 节的每条回归用例都必须有同名测试。
- 需要真实 Word 或真实浏览器的功能另有手工验收清单，不进 CI。Word 的算法测试用内存假文档 `tests/fakes/word.py`（`FakeWord`/`FakeDoc`），CSL 渲染用虚构条目与期望文字逐字比对（`specs/10-word.md` 第 12 节）。
- 界面：pytest-qt（`tests/gui`，见第 7 节桌面界面）；网页前端的 vitest 已随前端退役。
- 浏览器扩展：纯函数与编排逻辑用 `node --test "extension/test/*.test.js"`（CI 同跑；Node 22 不接受目录参数）；页面判定的期望值放 `tests/fixtures/browser/expected.json`，Python 与 JS 两边读同一份，防止口径漂移。
- CI：GitHub Actions，Windows 与 Linux，Python 3.11 与 3.12。

## 10. 版本与升级

- 软件版本遵循语义化版本，`CHANGELOG.md` 记录。
- 库有独立的 `format_version`（整数）。软件打开库时：版本相同直接用；库较旧则先把 `notes/`、`vocab/`、`papernest.toml` 与 `.papernest/state.db` 备份到 `.papernest/backups/<时间戳>/`，再依次执行迁移函数；库比软件新则拒绝打开并提示升级软件。
- 索引库有自己的 `schema_version`，不匹配时直接删除重建。
