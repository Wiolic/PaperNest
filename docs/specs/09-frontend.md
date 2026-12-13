# 阶段 9 规格：前端

> **界面部分已被 `10c-frontend-redo.md` 取代（网页前端 2026-12-13 退役），后端补口与扩展部分仍有效。**

> 架构档，2026-12-08。执行档位：Sonnet（样例数据、截图核对派 Haiku）。
> 前置阅读：`docs/ARCHITECTURE.md` 第 2、6、7 节（REST、会话令牌、SSE、Web）；`docs/DATA_MODEL.md` 第 8 节（`jobs`、`wanted`、`acquire_log`）；`docs/specs/06-interfaces.md` 第 2、3 节；`docs/specs/08-discovery.md` 第 6、13 节；`docs/specs/08b-extension.md` 第 3–7 节；`docs/LEGACY_MAP.md` 第 2 节（旧面板对照）与回归用例 `test_no_arbitrary_shell_execution_endpoint`、`test_recent_added_not_affected_by_rewrite`、`test_inbox_clear_goes_to_trash_with_confirmation`、`test_upload_filename_sanitized_and_no_overwrite`。

## 目标

不碰命令行的用户只用浏览器就能完成日常工作：放 PDF 入库、裁决审核、浏览和读笔记、引文献、写综述、查新、勾选并下载文献（含扩展自动下载）、改课题说明与词表、看任务进度。前端只展示和收集输入，业务规则全在服务层。

**完成标志**（PLAN 阶段 9）：第 9 节体验清单逐项通过；第 11 节验收清单全过。

本阶段除第 0 段（扩展）与第 4 节"后端补口"外，**不新增业务功能**。Word 页只做占位（功能在阶段 10）。

---

## 0. 第 0 段：扩展 `download` 取法确认下载结果

8b ★ 验收遗留：`download` 取法交给浏览器后立刻报 `handoff`，下载 403 或落成 `.htm` 时软件只能等到超时。本段只改扩展（`extension/`），**不新增权限**（`downloads.onChanged`、`downloads.search` 都在已有的 `downloads` 权限内），软件侧协议与 Python 代码不变。

### 0.1 行为（替换 08b 第 5.4 节"然后 `report(handoff, method)`"一句）

对 `pdfUrls` 依次（至多 2 个，与 `fetch` 取法同一上限）：

1. `chrome.downloads.download({url, filename: "PaperNest/<DOI 净化>.pdf", conflictAction: "uniquify"})`，得 `downloadId`。调用本身抛错或返回空 → 本候选记 `network`，试下一个。
2. 把 `{downloadId, doi, method, 剩余候选, 截止时刻}` 写入 `storage.session`（service worker 被回收后由下面的事件唤醒并恢复），等 `downloads.onChanged` 中该 `downloadId` 的 `state` 变化：
   - `state.current === "complete"`：`downloads.search({id})` 取 `DownloadItem`，判 PDF（见 0.2）。是 → `report(handoff, method)`，结束本篇。不是 → 本候选记 `not_pdf`，试下一个。
   - `state.current === "interrupted"`：本候选记 `not_pdf`（`detail` 为固定短语"下载被中断（<error>）"，`<error>` 取 `DownloadItem.error` 的枚举值，如 `SERVER_FORBIDDEN`；`SERVER_FORBIDDEN` 时 `http_status=403`，`SERVER_UNAUTHORIZED` 时 401，其余不填），试下一个。
3. 等待上限 `download_wait_s = 180` 秒，计时用 `chrome.alarms`（与 `challenge_wait_s` 同一机制）。到时未结束 → `report(timeout, method)`，结束本篇；文件之后若下完，仍由软件的监视目录按 13.2 接住（软件侧已支持"`done` 之后仍可被接住"）。
4. 两个候选都不过 → `report(not_pdf, 最后一个 method)`，`detail` 取最后一个候选的短语。

`handoff` 的含义因此收紧为"浏览器已下完一个 PDF，等软件接住"。

### 0.2 判 PDF（纯函数 `downloadLooksPdf(item)`，放 `lib/limits.js`）

- `item.mime === "application/pdf"` → 是。
- `item.mime` 为 `application/octet-stream`、`binary/octet-stream` 或空，且 `item.filename` 以 `.pdf` 结尾（不区分大小写）→ 是（魔数由软件接住时再验）。
- 其余（`text/html`、文件名以 `.htm`/`.html` 结尾等）→ 否。
- 扩展**不读下载下来的文件内容**、**不删除**任何已下载文件（失败的 `.htm` 留给用户清理，README 写明）。

### 0.3 测试（`node --test`）

- `limits.test.js`：`downloadLooksPdf` 的上述各分支。
- `orchestrate.test.js`（`downloads` 以替身注入，事件可手动触发）：complete + pdf → `report(handoff)` 且只一次；interrupted（`SERVER_FORBIDDEN`）→ 试第二个候选 → complete + pdf → `handoff`；两个都 `text/html` → `report(not_pdf)`；超时 → `report(timeout)`；service worker"重启"（清空内存、保留 `storage.session`）后到达的 `onChanged` 仍被正确处理；不是本扩展发起的 `downloadId` 的事件被忽略；每篇 `downloads.download` 调用 ≤ 2 次。
- `static.test.js`：权限白名单不变（本段不得改 manifest 权限）；源码不出现 `downloads.removeFile`、`downloads.erase`、`downloads.open`。
- 改 `extension/README.md`："下载失败的网页文件（.htm）留在 `下载\PaperNest\`，可自行删除"。

---

## 1. 范围

| 页面 | 路由 | 主要来源 |
|---|---|---|
| 总览 | `/` | 第 4 节 `GET /overview` |
| 文献库 | `/library` | `GET /papers`、`GET /papers/facets` |
| 阅读窗格 | 任意页面加查询参数 `?open=<citekey>` | `GET /papers/{ck}` |
| 入库与审核 | `/ingest`、`/ingest/review/:id` | `/inbox`、`/ingest*`、`/reviews*` |
| 引文献 | `/cite` | `POST /cite` |
| 综述 | `/topics`、`/topics/:name` | `/topics*` |
| 查新与下载 | `/discover`（标签：查新 / 候选 / 待下载） | `/discovery*`、`/wanted*`、`/acquire*` |
| Word | `/word` | 无（占位） |
| 设置 | `/settings/:section` | `/config*`、`/vocab*`、`/library*`、维护类端点 |
| 任务 | `/jobs`、`/jobs/:id` | `/jobs*` |

不做：任意命令执行或"自然语言转命令"（LEGACY_MAP 第 2 节不继承）；笔记正文的在线编辑（笔记是真源，界面提供"用编辑器打开"，见 6.3）；多库同时打开；用户账号与权限；暗色主题；英文界面（文字集中放 `web/src/text.ts`，阶段 11 再做多语言）。

## 2. 技术栈与工程

### 2.1 依赖（只加这些，新增需改规格）

| 用途 | 包 | 说明 |
|---|---|---|
| 路由 | `react-router-dom@6` | 与 React 18 配套；用 `createBrowserRouter` |
| 数据 | `@tanstack/react-query@5` | 全部服务端数据经它；不用全局状态库 |
| API 类型与调用 | `openapi-typescript`（不进 devDependencies，见 2.3）、`openapi-fetch` | 类型从 OpenAPI 生成，不手写 |
| 测试补充 | `@testing-library/dom`（dev） | `@testing-library/react@16` 的必需 peer |
| 笔记渲染 | `react-markdown`、`remark-gfm` | **不**启用原始 HTML（不加 `rehype-raw`），链接一律 `target=_blank rel="noopener noreferrer"` |
| 测试 | `vitest`、`@testing-library/react`、`@testing-library/user-event`、`jsdom`（均 dev） | |

不引入 UI 组件库与 CSS 框架：手写 CSS，变量放 `web/src/theme.css`（第 5.1 节）。React 版本保持 18（STATUS 待定 1 就此定案）；`typescript`、`vite` 用当前已锁的主版本，`package-lock.json` 进 git。

### 2.2 目录

```
web/
  openapi.json                 由后端导出，进 git（2.3）
  src/
    main.tsx  App.tsx  router.tsx  theme.css  text.ts
    api/      schema.d.ts（生成，进 git）  client.ts  errors.ts  sse.ts  queries.ts
    components/  Layout  NavBar  JobIndicator  ReadingPane  PaperCard  Pagination
                 PlanApplyDialog  ConfirmDialog  Toasts  DropZone  JobProgress  EmptyState
                 ErrorBanner  MarkdownView  YamlEditor  ExtensionCard  AssistPanel
    pages/    Overview  Library  Ingest  Review  Cite  Topics  TopicEdit  Discover
              Word  Settings  Jobs  JobDetail
    test/     setup.ts  fakeApi.ts  *.test.tsx
```

### 2.3 类型生成

- 后端加 `papernest debug openapi [--out <文件>]`：不起服务，`create_app` 后输出 `app.openapi()` 的 JSON（键排序、缩进 2、LF 结尾）。
- `web/openapi.json` 与 `web/src/api/schema.d.ts` 都进 git。`npm run gen:api` 用 `npx` 钉版本运行 `openapi-typescript@7.13.0` + `typescript@5.9.3`（openapi-typescript 不兼容项目所用 TypeScript 7，第 2 段裁决），输出 `src/api/schema.d.ts`；首次运行需联网或 npm 缓存。
- pytest 新增 `tests/unit/test_openapi_snapshot.py`：当前导出与 `web/openapi.json` 逐字节相同，否则失败并提示"运行 `uv run papernest debug openapi --out web/openapi.json` 后 `cd web && npm run gen:api`"。CI 的前端作业跑 `npm run gen:api` 后 `git diff --exit-code web/src/api/schema.d.ts`。
- 所有路由已有 `response_model`（规格 06 第 3.1 节）；补口的新路由同样要有。

### 2.4 构建与 CI

- `npm run build` = `tsc -b && vite build`，产物到 `src/papernest/web_dist`（已有）。
- `npm test` = `vitest run`；`npm run typecheck` = `tsc -b --noEmit`。
- CI 新增 `web` 作业（Ubuntu + Windows，Node `lts/*`）：`npm ci` → `gen:api` 一致性 → `typecheck` → `test` → `build`。
- 开发：`uv run papernest serve --no-browser` + `cd web && npm run dev`（Vite 代理 `/api` 到 8765，已有）。

## 3. 与后端的约定

### 3.1 会话令牌

- 生产：读 `<meta name="papernest-token">`。开发（Vite 页面没有注入）：读地址栏 `#token=…`，存 `sessionStorage`，随即用 `history.replaceState` 清掉 hash。
- 每个请求带 `Authorization: Bearer <令牌>`；SSE 用 `?token=`（规格 06 第 3.2 节）。
- 任何请求得 401 → 全屏提示"会话已失效：请回到运行 `papernest serve` 的窗口，用它打印的地址重新打开"，停止一切轮询。421 同理（提示用 127.0.0.1 访问）。
- 令牌不写 `localStorage`、不进日志、不进错误上报。

### 3.2 错误

- `api/errors.ts` 把 `{"error": {code, message, details}}` 转成 `ApiError`。页面显示 `message`（服务端已是中文），`code` 只用于分支：
  - `confirmation_required` → 打开 `ConfirmDialog`（展示 `details` 里的数量或预计调用次数），用户确认后带确认参数重发；
  - `locked` → "库正被其他任务占用，稍后再试"，附"查看任务"链接；
  - `credentials_missing` → 提示并链接到设置页密钥一节；
  - `rate_limited` → 显示"今日机构下载额度已用完"；
  - 网络断开 → 页面顶端常驻 `ErrorBanner`"连不上 PaperNest（服务已停止？）"，恢复后自动消失。
- 不在前端复刻任何校验规则（slug、DOI、YAML 合法性等）；输入框只做"非空"一类的形式检查，其余靠服务端返回的 422 `message` 与 `details`。

### 3.3 预览与执行

所有改库操作走 `PlanApplyDialog`：先调 `plan`（或 `apply=false`），把返回的变更清单渲染出来（通用渲染：标题 + 变更列表 + 警告；已知结构给专门的小渲染器，如 `TextChange` 显示 diff），用户点"确认执行"才调 `apply`。执行中按钮禁用；返回 202 的转入任务（3.4）。

### 3.4 任务

- 返回 `202 {job_id}` 的操作：立刻 toast"已开始：<任务名>"，带"查看"链接；发起页面就地显示 `JobProgress`（进度条、最新一条消息、取消按钮）。
- `JobProgress` 用 SSE（`api/sse.ts`，`EventSource` + `?token=`）；连接断开 3 秒后重连并带 `Last-Event-ID`；收到 `status` 终态后关闭连接并 `invalidateQueries` 相关数据。
- 新事件 `snapshot`（第 4.2 节）：`data` 为任务的 `live` 对象，组件按任务种类渲染（目前只有 `acquire_assist`，见第 8 节）。
- 全局 `JobIndicator`（顶栏右侧）：`GET /jobs?status=running&status=queued`（`status` 可重复；现有路由只收单值，**第 2 段把它改为可重复的列表参数**，服务层按「任一命中」过滤，重导 `web/openapi.json`）每 3 秒轮询（无运行中任务时 15 秒），显示数量；点开列出并链接到详情。某任务从运行变为终态时弹 toast（成功 / 失败 / 已取消）。
- 取消：`POST /jobs/{id}/cancel`，按钮变"正在取消…"直到终态。`interrupted` 的任务在任务页提供"续跑"。

### 3.5 审核裁决来源

前端发起的 `review.resolve` 由 REST 入口传 `decided_by="user:web"`（入口层固定，前端不传）。检查现有 router，若写死为别的值则改为 `user:web`。

### 3.6 数据刷新

- 默认 `staleTime` 10 秒，窗口重新获得焦点时刷新。
- 任务终态时按任务种类失效相关查询（入库 → papers、overview、inbox、reviews；查新 → discovery；下载/assist → wanted、papers、overview …），映射表放 `api/queries.ts`。
- 不做乐观更新：改库操作都等服务端返回后再刷新。

## 4. 后端补口（第 1 段做）

均为薄服务函数 + REST 路由 + `response_model`；三入口对照表 `test_interface_parity.py` 加行（MCP、CLI 列按下表）。

| 服务函数 | REST | CLI | MCP | 说明 |
|---|---|---|---|---|
| `services/overview.py: overview(ctx)` | `GET /overview` | 无 | 无 | 4.1 |
| `papers.facets(ctx, query)` | `GET /papers/facets`（参数同 `GET /papers` 的筛选部分） | 无 | 无 | 返回已有 `core.index.Facets`：在当前筛选下各标签、期刊、年份的计数 |
| `papers.open_file(ctx, ck, which)` | `POST /papers/{ck}/open`，体 `{"which": "pdf" \| "note" \| "si", "si": int?}` | 已有 `paper open`（改为调此函数） | 无 | 4.3 |
| `settings.recent_libraries()` | `GET /library/recent` | `config show` 已含 | 无 | 用户级配置的 `recent_libraries`，附每个路径是否仍存在 |
| `acquire_extension.plan_pair` / `apply_pair` | `POST /acquire/extension/pair/plan`、`POST /acquire/extension/pair/apply` | 已有 | 无 | 第 7 节 |
| `acquire_extension.reveal_dir(ctx)` | `POST /acquire/extension/reveal` | 无（`acquire extension path` 已有） | 无 | 在资源管理器里打开扩展目录（`adapters/opener.open_path` 对目录），目录不存在 → `not_found` |
| `jobs` 快照（4.2） | `GET /jobs/{id}` 增 `live`；SSE 增 `snapshot` 事件 | `job show` 带出 `live` | `job_show`、`job_wait` 带出 `live` | |
| `review.resolve` 的 `decided_by` | 见 3.5 | | | |

`GET /library` 返回中若尚无"库名、路径、format_version、篇数"，补齐（只加字段）。

### 4.1 总览

```python
class Overview(BaseModel):
    library: LibraryInfo                 # 名称、路径
    papers_total: int
    papers_with_pdf: int
    inbox_files: int                     # 与 GET /inbox 同口径
    reviews_open: int
    keywords_total: int                  # 索引里不同关键词数（精确值，非旧面板估算）
    recent: list[PaperRow]               # 最近入库 5 条，按可靠的入库时间倒序（回归 test_recent_added_not_affected_by_rewrite）
    wanted_counts: dict[str, int]        # 与 AcquireStatus.wanted_counts 同口径
    jobs_running: int
    llm_key_set: bool
    usage_7d: list[UsageSummaryRow]      # 近 7 天，复用 settings.usage_summary
```

只读、不触网；单次调用在 400 篇库上 < 200 ms（测试用 `library_small` 断言字段正确，不测时间）。

### 4.2 任务快照 `live`

- `state.jobs` 加可空列 `live_json`（纯增量，DATA_MODEL 第 10 节：递增 state `schema_version`，不升 `format_version`）。`JobRecord` 加 `live: dict | None`。
- `JobHandle` 协议加 `snapshot(data: dict) -> None`：后台执行器写 `live_json`（节流：同一任务 ≥ 1 秒写一次，最后一次必写）；`NullJob`、`ConsoleJob` 实现为空操作（`ConsoleJob` 也可不打印）。
- SSE（规格 06 第 3.3 节）在 `progress` 之外推 `event: snapshot`（`live_json` 变化时）；连接建立时若已有快照先补发一次。
- 快照只放给界面看的状态，**不放令牌、cookie、带查询串的 URL、文件内容**。目前只有 `acquire_assist` 写快照（第 8.2 节）；其他任务以后按需加。

### 4.3 用系统程序打开

- `which="pdf"`：主 PDF；无 → `source_missing`（404，与 `paper_file_path` 一致；第 1 段实现，架构档 2026-12-08 认可）。`"si"`：第 `si` 个 SI（从 1 起）。`"note"`：笔记 `.md`（用系统默认程序，即用户配置的编辑器）。路径一律由 `Library` 的精确匹配方法给出。
- 调 `adapters/opener.open_path`；返回 `{"opened": "<文件名>"}`（只文件名，不返回绝对路径）。
- 只在 `serve` 进程所在机器上打开——前端与服务同机，符合"PDF 用系统阅读器打开"。
- 测试替身：`ServiceContext` 注入 `opener`（新增可注入项，默认 `adapters.opener.open_path`），测试断言被调用的路径。

## 5. 全局外观与布局

### 5.1 主题（`theme.css`）

2026-12-09 用户改定：版式与配色思路参照 Claude 的前端（暖米白纸色底、暖灰中性色、衬线标题、宽松留白、圆角卡片、细边框、克制阴影），强调色用**比原莫兰迪蓝更明亮的蓝**（取代 PLAN 体验清单的"蓝色莫兰迪"）。只做浅色，变量按以后可加深色的方式组织（颜色只经变量引用，组件里不写死色值）。

| 变量 | 值 | 用途 |
|---|---|---|
| `--bg` | `#FAF9F5` | 页面背景（暖米白） |
| `--sidebar` | `#F0EEE6` | 左侧导航底色 |
| `--card` | `#FFFFFF` | 卡片、对话框、窗格、输入框底 |
| `--card-hover` | `#F5F3EC` | 列表行、卡片悬停 |
| `--primary` | `#2E6BD1` | 主按钮、链接、选中态、焦点环 |
| `--primary-hover` | `#2459B3` | 主按钮悬停 |
| `--primary-soft` | `#E8EFFB` | 选中导航项底、标签块底、信息条底 |
| `--primary-2` | `#6F95D9` | 次要强调（标签块边框、进度条底轨上的已完成段以外的点缀） |
| `--line` | `#E5E2D8` | 分隔线、卡片边框 |
| `--line-strong` | `#D3CFC2` | 输入框边框、次按钮边框 |
| `--ink` | `#1F1E1B` | 正文 |
| `--muted` | `#6B6A63` | 次要文字 |
| `--warn` | `#B26B1F` | 警告（待审核、额度将满） |
| `--danger` | `#B54A3F` | 删除、失败 |
| `--ok` | `#3F7D53` | 成功 |

字体：正文 14 px、行高 1.6，无衬线栈 `"Microsoft YaHei UI", "PingFang SC", system-ui, sans-serif`；页面标题、卡片标题、窗格标题、对话框标题用衬线栈 `Georgia, "Source Han Serif SC", "Noto Serif SC", "Songti SC", "Microsoft YaHei UI", "PingFang SC", serif`（字重 600；西文走 Georgia，中文有思源宋体用之，否则回退雅黑——Windows 自带宋体在 14 px 粗体下发虚，不用）；等宽 `Consolas, ui-monospace`。圆角：卡片、对话框、窗格 12 px，按钮、输入框 8 px，标签块 6 px。阴影：卡片 `0 1px 2px rgba(31,30,27,.05)`，对话框与窗格 `0 8px 28px rgba(31,30,27,.12)`。主按钮实心 `--primary` 白字；次按钮白底 `--line-strong` 边框；危险按钮 `--danger`。对比度：`--ink`/`--bg` ≥ 15:1，`--muted`/`--bg` ≥ 5:1，白字/`--primary` ≥ 4.5:1（测试比对变量值并计算这三项对比度）。

### 5.2 布局

- 左侧固定导航（宽 180 px）：总览、文献库、入库与审核（待审核数红点）、引文献、综述、查新与下载、Word、任务、设置。底部显示当前库名。
- 顶栏：页面标题、全局搜索框（回车跳到 `/library?q=…`）、`JobIndicator`。
- 主区最大宽度不限，内容区左右留白 24 px；窗口宽 < 1100 px 时导航收为图标列。
- **全局拖放**：任意页面把文件拖进窗口 → 半透明遮罩"松开以放入 inbox"→ `POST /inbox`（多文件一次请求）→ toast"已放入 inbox N 个文件（M 个重复已跳过）"并带按钮"去入库"。只接受 `.pdf .docx .doc`，其余在 toast 里列出被拒文件名（服务端同样会拒）。
- **阅读窗格是全局的**：任意页面的查询参数 `open=<citekey>` 都会打开它（第 6.3 节），因此引文献、综述、总览里的 citekey 都可点开阅读，而不离开当前页面。

### 5.3 通用组件行为

- 按钮在请求进行中禁用并显示"…"；同一按钮不会重复提交。
- 空态 `EmptyState`：一句说明 + 一个下一步按钮（如文献库为空 → "去入库"）。
- 表格与列表数字用千分位不用；日期显示本地时间 `YYYY-MM-DD HH:mm`。
- 键盘：`Esc` 关闭窗格与对话框；对话框打开时焦点锁在对话框内，关闭后回到触发按钮；所有可点元素可 Tab 到达，有可见焦点环（`--primary` 2 px）。
- `prefers-reduced-motion` 时关闭动画。

## 6. 页面

### 6.1 总览 `/`

- 数字卡片一行：文献数（其中有 PDF 的）、inbox 待处理、待审核、关键词数、待下载（`wanted`）。每张可点进对应页面。
- 拖放区（大块虚线框，与全局拖放同一逻辑，另有"选择文件"按钮）+ "预览入库"按钮（inbox 为空时禁用）→ 走 6.4 的入库流程。
- 最近新增 5 条：`PaperCard` 精简版（标题、期刊·年份·citekey、"笔记"按钮）。
- 运行中的任务（`JobProgress` 列表，至多 3 个，多了显示"还有 N 个"）。
- 近 7 天 LLM 用量（按档位的调用次数与 token 合计，一行文字即可，不画图）。
- 未设密钥时顶部提示条"未设置 LLM 密钥，入库与引文献不可用"+"去设置"。

### 6.2 文献库 `/library`

- **筛选栏**（全部状态写在 URL 查询参数里，刷新、前进后退都还原）：关键词搜索 `q`（输入停顿 300 ms 后请求；复选"含正文"→ `include_fulltext`）、标签多选（`tag`，任一命中，与旧面板同语义；另有"全部命中"切换 → `tag_all`）、期刊多选、年份区间、类型、状态、"仅顶刊"、"有 PDF"（口径：主文件是 PDF 才算；网页条目的主文件是 html，不算，见规格 10c 第 2.5 节）；排序（入库时间新→旧（默认）、年份、标题）。标签、期刊选项与计数来自 `GET /papers/facets`（随当前筛选变化）。
- **计数**：列表上方"共 N 篇符合条件（库内 M 篇）"，N = `total`，M = `library_total`。
- **分页**：每页 50（`page` 参数）；上一页 / 下一页 / 页码跳转。
- **卡片** `PaperCard`：标题（粗体）；`期刊 · 年份 · citekey`（缺期刊显示"期刊未知"，缺年份显示"年份未知"）；标签小方块；关键词（灰字，逗号分隔，最多 2 行省略）；右侧两个按钮"笔记"（打开阅读窗格）与"PDF"（`POST /papers/{ck}/open {"which":"pdf"}`；无 PDF 时禁用并显示"无PDF"）。卡片紧凑：每卡高约 96 px，一屏 ≥ 7 张（1080p）。
- **保持位置**：打开、关闭阅读窗格只改 `open` 参数（`replace`，不新增历史记录），列表组件不卸载，滚动位置自然保留；在窗格里做了改库操作（重生成、改名、删除）后只失效数据、不跳页；删除导致当前页超出总页数时退到最后一页。从其他页面"后退"回文献库时恢复滚动位置（React Router `ScrollRestoration`，以 `location.key` 为键）。

### 6.3 阅读窗格（全局）

- 从右侧滑入（`transform` 过渡 200 ms），宽 `min(46vw, 760px)`、至少 480 px；窗格外是半透明遮罩，**点遮罩（空白处）关闭**，`Esc` 关闭，右上角 × 关闭。关闭只删 `open` 参数。
- 已开着时点另一篇的"笔记"：内容直接换成另一篇，不重新播放动画。
- 内容（`GET /papers/{ck}`）：标题；期刊 · 年份 · 卷(期) 页；作者（优先 `authors_full`，多于 8 位时折叠"等 N 人"可展开）；DOI（可点，`https://doi.org/<doi>`，新标签页打开；`N/A` 或空不显示）；标签；类型、方法关键词、表征方法、体系（中文标签显示，DATA_MODEL 第 3.2 节字段）；七节正文用 `MarkdownView` 渲染，小节标题比正文大 1 级即可（"缩小渲染"），内容不改写。
- 顶部按钮："打开 PDF"、"SI 1…n"（有几个显示几个）、"用编辑器打开笔记"（`which="note"`）、"复制 citekey"。
- "更多"菜单（都走 `PlanApplyDialog`）：重生成笔记（`/regenerate/plan` → `/regenerate`，任务）、抽取性能数据（`/performance/plan` → `/performance`，任务）、改名 citekey（`/rename/plan|apply`，输入新 citekey）、合并到另一篇（`/merge/plan|apply`，输入目标 citekey，可从搜索框选）、删除（`/delete/plan|apply`，进回收区，对话框里写"可在设置 → 维护 → 回收区恢复"）、补卷期页（`/papers/enrich/plan|apply`）。
- 改名成功后 `open` 参数换成新 citekey；删除、合并成功后关闭窗格。
- citekey 不存在（404）：窗格里显示"找不到这篇（可能已改名或删除）"，不弹全局错误。

### 6.4 入库与审核 `/ingest`

两栏：左 inbox，右审核队列。

- **inbox**（`GET /inbox`）：文件名、大小、放入时间；拖放区与"选择文件"按钮；"清理 inbox"（`/clear-inbox/plan|apply`，进回收区，带确认——回归 `test_inbox_clear_goes_to_trash_with_confirmation`）。
- **入库**："预览入库"→ `POST /ingest/plan` → 对话框列出将处理的文件、跳过的文件与原因、预计 LLM 调用次数（抽取档 / 总结档）；可勾"包含非期刊材料"（`include_non_journal`）与"本次最多 N 篇"（`limit`）。"开始入库"→ `POST /ingest`（任务），页面顶部 `JobProgress`。结束后弹出结果摘要：新入库 N（列出 citekey，可点开阅读窗格）、重复 N、进审核 N、出错 N。
- **审核队列**（`GET /reviews?status=open`，可按 kind 筛选）：每条显示种类（中文名：疑似重复 / DOI 待核实 / SI 配对 / 元数据缺失 / 非期刊材料 / 疑似扫描件）、源文件名、一句摘要、创建时间。点开 → `/ingest/review/:id`（右栏内展开，不离开页面）：
  - 按 kind 渲染 payload：疑似重复并排显示"新文件"与"库内已有"的标题、期刊、年份、DOI、相似度，库内那篇可点开阅读窗格；DOI 待核实列出各来源的 DOI；SI 配对列出候选主论文与分数；元数据缺失给出可填字段。
  - 决定按钮来自该 kind 的判别联合的 `action` 取值（从 OpenAPI 生成的类型里取，不手写列表），需要参数的（`citekey`、`doi`、`year`、`journal`、`journal_abbr`、`condensed_title`）显示对应输入框。
  - 提交 → `POST /reviews/{id}/resolve`。返回入库了的 → toast 带 citekey 链接；`source_missing` → 显示服务端消息，条目保持打开。裁决完自动跳到下一条未决项。

### 6.5 引文献 `/cite`

- 左：大文本框（贴一段正文）；选项（来自 `CiteRequest` 字段：仅顶刊、标签筛选、候选数上限等，按 OpenAPI 生成表单的字段名逐个做控件，不自造选项）。
- "开始"→ 先以预估模式调用（`confirm=false`）；`needs_confirmation` 或 409 `confirmation_required` → `ConfirmDialog` 显示预计调用次数，确认后再发；返回 202 → `JobProgress`。
- 结果：逐个论点（句）一块：原句、每个候选 citekey 一行（标题、期刊·年份、判断 support/partial/… 的中文、理由一句），citekey 可点开阅读窗格，旁边"复制 `[[citekey]]`"按钮。整块"复制为 Markdown"。
- 结果保留在任务结果里；页面上方"最近的引文献任务"列 5 条，可点回看（`GET /jobs?kind=cite`）。

### 6.6 综述 `/topics`、`/topics/:name`

- 列表：已有主题（名、篇数、更新时间）+ "新建主题"。
- 新建：主题名、标签多选、关键词正则（两者至少一个，由服务端校验）、"让 LLM 起草"复选框 → `POST /topics/digest`（预览命中篇目）→ 确认 → 起草任务（`POST /topics/{name}/draft`）或只生成 digest。主题名的 slug 合法性由服务端判（回归 `test_upload_filename_sanitized_and_no_overwrite`），前端只显示返回的错误。
- 编辑 `/topics/:name`：左边文本编辑器（`<textarea>`，等宽字体，不引入富文本编辑器），右边实时预览（`MarkdownView`，`[[citekey]]` 渲染为可点开阅读窗格的链接）。
- **实时校验 `[[citekey]]`**：输入停顿 500 ms 调 `POST /topics/check`；编辑器下方状态条："引用 N 篇，全部在库里 ✓" 或 "有 K 个找不到：<列表>"（警告色），点列表项定位到文中第一次出现的位置。
- 保存：`PUT /topics/{name}`（`apply=false` 显示 diff → 确认 `apply=true`）；离开页面有未保存修改时提示。
- "导出 docx" → `POST /topics/{name}/docx` → 返回路径后用 `GET /exports/{path}` 下载（浏览器下载，文件名用主题名）。

### 6.7 查新与下载 `/discover`

三个标签页（`?tab=runs|hits|wanted`）。

- **查新**：领域列表（`GET /discovery/fields`），每个显示扫描水位（`GET /discovery/watermarks`）与"上次运行"；"新查新"对话框：领域、模式（增量 / 回溯 + 起止日期）→ `POST /discovery/plan`（预估请求数）→ 确认 → `POST /discovery/runs`（任务）。运行历史表（`GET /discovery/runs`）：时间、领域、模式、状态、各类计数，点行进入"候选"标签并带上 `run`。
- **候选**（`GET /discovery/runs/{id}/hits`）：表格列 标题、期刊、年份、分类、状态（新 / 已在库 / 在 inbox / 已排除 / 已想要 / 已忽略）、OA 标记；按分类、状态筛选；多选后"加入待下载"（`POST /wanted`）；"导出 xlsx"（`POST /discovery/runs/{id}/export` → 下载）。已在库的行，标题旁 citekey 可点开阅读窗格。
- **待下载**：见第 8 节。

### 6.8 Word `/word`

占位：一段说明"在 Word 里插入与重排引用的功能将在下一版本（阶段 10）提供"，加 `EmptyState`。不调用任何接口。导航项照常显示。

### 6.9 设置 `/settings/:section`

左侧小目录，各节一个路由（`library`、`key`、`profile`、`vocab`、`config`、`extension`、`maintenance`、`usage`）：

- **文献库**：当前库（名、路径、format_version、篇数）；最近用过的库（`GET /library/recent`，不存在的灰显）→ "切换"（`POST /library/open`；有任务在跑时 423，提示"有任务在运行"，可勾"强制切换（运行中的任务会被中断）"→ `force=true`）；切换成功后整页刷新（`location.reload()`，避免旧库数据残留）。"新建库"：输入路径与库名 → `POST /library/init` 预览 → 确认。路径用文本框输入（浏览器拿不到本机目录路径），旁注"可从资源管理器地址栏复制"。
- **LLM 密钥**：显示"已设置 / 未设置"（`GET /config/key`，从不显示密钥本身）；密码框 + "保存到系统凭据库"（`PUT /config/key`，成功后立即清空输入框）；"删除"（确认对话框）。
- **课题说明**：`profile.md` 文本编辑器 + 预览；保存走 diff 预览 → 确认（`PUT /config/profile`）。提示"保存后下次入库生效；留空则笔记里写'未配置课题背景'"。
- **词表**：子标签 标签词表 / 期刊与顶刊 / 表征方法 / 查新分类规则（`GET|PUT /vocab/{name}`）。v1 统一用 `YamlEditor`（等宽 `<textarea>` + 行号），保存走 diff 预览 → 确认；服务端校验失败时把 422 的 `message` 与 `details` 里的行号显示在编辑器下方并高亮该行。期刊页在编辑器上方另有只读表格（全名、缩写、顶刊），方便查看。
- **库配置**（`GET /config/library`）：按节分组的表单（`[llm] [ingest] [note] [network] [acquire]` 已定义的键；控件按值类型：布尔 → 开关，数字 → 数字框，字符串 → 文本框）。改一项 → `PATCH /config/library {"key","value","apply":false}` 显示前后值 → 确认 `apply:true`。`format_version` 只读。
- **浏览器扩展**：第 7 节。
- **维护**：体检（`GET /doctor`，按严重程度分组列出问题，可勾"显示全部"）；重建索引（`POST /index/rebuild`）；规范化表征方法、改期刊缩写（plan/apply）；**回收区**（`GET /trash`：时间、内容、来源操作；"恢复" → `/restore/plan|apply`）；批量导出（`POST /exports/{kind}`，kind 取 bib / ris / xlsx / folder，完成后下载或显示导出目录）。
- **用量**：`GET /usage` 表格（日期、档位、模型、调用次数、token）。

### 6.10 任务 `/jobs`、`/jobs/:id`

- 列表：种类（中文名，映射表在 `text.ts`）、状态（彩色标签）、进度、创建时间、耗时；按状态筛选；运行中的置顶。
- 详情：参数（只读 JSON 折叠块）、`JobProgress`、日志（SSE 增量追加，自动滚到底；用户上滚时暂停自动滚动并显示"回到最新"按钮）、`live` 快照（有渲染器的种类显示专门视图，否则折叠 JSON）、结果（同上）、错误（`message` + 折叠的 `details`）。按钮：取消（运行中）、续跑（`interrupted`）。

## 7. 扩展配对（定案，08b 第 7 节留给本阶段）

**界面里可以完成配对**：在设置 → 浏览器扩展一节，界面生成令牌并显示**一次**，用户复制粘贴到扩展选项页。理由：前端与 REST 同源、只在本机、受会话令牌与 Host 校验保护，能调 REST 的一方本来就能发起 assist；让不碰命令行的用户也能配对。MCP 仍拿不到令牌、仍不能配对（agent 不经手凭据）。

### 7.1 REST

- `POST /acquire/extension/pair/plan`，体 `{"reset": bool}` → `PairPlan`（已有：是否已配对、是否会换新令牌、端口、说明）。
- `POST /acquire/extension/pair/apply`，体 `{"reset": bool}`：未配对 → 生成；已配对且 `reset=false` → 409 `confirmation_required`（`details: {"paired": true}`）；`reset=true` → 换新令牌（旧令牌立即失效）。响应 `{"paired": true, "port": int, "token": str}`，头 `Cache-Control: no-store`。
- **只有这一个响应含令牌**。`GET /acquire/status`、任务记录、快照、日志、错误体、OpenAPI 示例都不含令牌。响应体不经任何日志中间件（现有 uvicorn 访问日志只记路径与状态码；补一条测试断言 apply 调用后日志文件与 `state.db` 搜不到令牌）。
- assist 任务运行中（接收端在听）时 `apply` 返回 423 `locked`（"有协助下载正在运行，结束后再配对"），避免令牌在会话中途变化。

### 7.2 界面（`ExtensionCard`，设置页与"待下载"页共用一张精简版）

1. **状态行**：已配对 / 未配对；端口；扩展目录（`GET /acquire/status` 的字段 + `acquire extension path` 对应的目录，需要时在 `AcquireStatus` 里加 `extension_dir: str | None`）。
2. **安装步骤**（未配对时展开，已配对时折叠）：① "打开扩展文件夹"（`POST /acquire/extension/reveal`）② 在 Edge 打开 `edge://extensions`（界面上只显示这段文字并提供"复制"按钮——网页不能直接打开 `edge://` 地址）③ 打开"开发人员模式"→"加载解压缩的扩展"→ 选刚才的文件夹 ④ 点下方"生成配对令牌"。
3. **生成配对令牌**（未配对）/ **重新配对**（已配对，`reset=true`，确认对话框写"旧令牌立即失效，需要在扩展里重新粘贴"）→ 弹出 `TokenDialog`：
   - 令牌显示在只读输入框里，默认遮蔽，有"显示"与"复制"按钮；端口一并显示。
   - 说明："在 Edge 工具栏的 PaperNest 下载助手 → 扩展选项 里粘贴，点'测试连接'。这个令牌只显示这一次。"
   - 令牌只存在于这个对话框组件的 state：不进 TanStack Query 缓存（直接 `fetch` 或 `mutation` 的 `gcTime: 0` 并在关闭时清空）、不写任何 storage、不进 URL。关闭对话框即丢弃。
4. 测试连接在扩展一侧（08b 5.6），界面不做；但下次 assist 运行时 `live.extension.last_seen_at` 有值即说明扩展已连上（第 8 节）。

CLI `acquire extension pair` 保持不变，两条路径生成的是同一个凭据库键。

## 8. 协助下载与扩展状态（定案）

在"查新与下载 → 待下载"标签页。

### 8.1 页面结构

1. **顶部状态条**（`GET /acquire/status`，30 秒刷新）：今日机构 / 扩展下载 `today_institutional/daily_limit`（接近上限变警告色）；今日 OA 下载数；监视目录（路径与是否存在）；扩展（已配对 / 未配对，未配对时"去配对"链接到 7.2）；联系邮箱是否设置（OA 需要，未设时提示）。
2. **待下载清单**（`GET /wanted`）：按状态分组筛选（想要 / 下载中 / 已下载 / 已入库 / 失败 / 已忽略），列 标题、期刊、年份、DOI、状态、尝试次数、失败原因（`failure_reason` 映射成中文）、OA 标记；多选操作："下载开放获取"（`/acquire/plan` → `/acquire`，route=oa 的任务）、"协助下载"（8.2）、"忽略"（`/wanted/dismiss`）、"重置为想要"（`/wanted/reset`）。已入库的行，citekey 可点开阅读窗格。
3. **协助下载面板** `AssistPanel`（有运行中的 `acquire_assist` 任务时固定在清单上方；没有时收起）。

机构路线（Playwright，实验性、默认关）不在界面上提供入口：`/acquire/login`、`DELETE /acquire/session` 不接界面（需要时用 CLI）。

### 8.2 发起协助下载

- 选中若干条 → "协助下载" → `POST /acquire/assist/plan`（体含选中 id、`extension: true`）→ 对话框显示：篇数、将在浏览器里依次打开的落地页数、扩展状态（`plan.extension`：`ready` → "扩展已配对，将自动取 PDF"；`unpaired` → "扩展未配对，需要你在每个页面上手动点下载"+"去配对"；`disabled` → 同 unpaired 文案）、批上限与今日剩余额度、预计耗时（篇数 × 最小间隔）。复选"使用浏览器扩展"（默认勾，`unpaired` 时禁用）。
- 说明文字："PaperNest 会在你的默认浏览器里逐个打开文献页面。请保持 Edge 已登录出版商（机构登录）。遇到人机验证或登录页时会暂停，请在该页面处理。"
- 确认 → `POST /acquire/assist`（任务）。

### 8.3 运行中的展示（`live` 快照，`acquire_assist` 写）

`run_assist` 在状态变化时调用 `job.snapshot(...)`，结构固定（Pydantic 模型 `AssistLive`，放 `services/acquire_assist.py`，进 OpenAPI 以便生成类型——作为 `GET /jobs/{id}` 的 `live` 字段的已知变体之一，用 `kind` 判别）：

```python
class AssistLiveItem(BaseModel):
    wanted_id: str
    doi: str
    title: str
    state: Literal["waiting", "opened", "claimed", "handoff", "caught", "failed", "left"]
    via: Literal["watch", "extension"] | None
    outcome: str | None              # 最近一次 acquire_log.outcome 或 report.outcome
    citekey: str | None              # 入库后回填

class AssistLiveExtension(BaseModel):
    status: Literal["listening", "unpaired", "disabled", "port_busy", "stopped"]
    port: int | None
    last_seen_at: str | None         # 最近一次 GET /v1/session 的时间（接收端记录）
    next_claim_at: str | None        # 闸门预计下次放行时间（有等待时）

class AssistLive(BaseModel):
    kind: Literal["acquire_assist"] = "acquire_assist"
    items: list[AssistLiveItem]
    extension: AssistLiveExtension
    paused: AcquirePaused | None     # 复用 08 模型：reason + hint
    watch_dir: str
    deadline_at: str                 # 整个 assist 的超时时刻
    today_used: int
    daily_limit: int
```

- `state` 含义：`waiting` 未打开；`opened` 已在浏览器打开、等扩展或用户；`claimed` 扩展已获放行、正在取；`handoff` 浏览器已下完 PDF、等接住；`caught` 已接住（入库后 `citekey` 有值）；`failed` 扩展报了失败（`outcome`），仍可由用户手动下载接住；`left` 结束时仍未接住。
- 接收端在 `/v1/session` 时更新 `last_seen_at`（处理器内存值，随快照写出）。
- 快照写入时机：每篇状态变化、暂停/解除、扩展首次连上、闸门开始等待；节流见 4.2。

`AssistPanel` 渲染：

- **扩展状态灯**：`listening` 且 `last_seen_at` 在 60 秒内 → 绿"扩展已连接"；`listening` 但从未见过或超过 60 秒 → 黄"等待扩展连接（Edge 是否已打开？扩展是否已启用？）"；`unpaired`/`disabled` → 灰"未使用扩展：请在打开的页面上手动点下载"；`port_busy` → 黄"扩展接收端未启动（端口被占用），本次只能手动下载"；`stopped` → 灰"已结束"。
- **暂停横幅**（`paused` 非空）：警告色整行，显示 `hint`（服务端中文，如"出版商要求人机验证/登录，请在 Edge 里处理后重新运行协助下载"），按钮"结束本次"（取消任务）。
- **逐篇列表**：标题、状态徽标（中文：排队中 / 已打开 / 正在取 / 浏览器已下载 / 已接住 / 未取到 / 未接住）、方式（扩展 / 手动）、`outcome` 中文（`not_pdf` → "取到的不是 PDF"，`challenge` → "需要人机验证"，`login_required` → "需要登录"，`no_access` → "无权访问"，`no_pdf_link` → "页面上没有 PDF 链接"，`timeout` → "超时"，`network` → "网络错误"，`mismatch` → "文件与条目不符"）、入库后的 citekey 链接。
- **底部**：进度"已接住 X / N"、下一篇预计放行时间（`next_claim_at` 倒计时）、剩余时间（`deadline_at`）、"结束本次"按钮。
- 任务结束后面板保留结果摘要，直到用户点"关闭"；清单自动刷新。

### 8.4 不在界面里做的

- 不显示、不记录任何出版商页面地址的查询串（`landing_url` 显示时去掉查询串，服务端已有 `safe_url` 一类函数则复用）。
- 不提供"跳过闸门 / 立即下一篇"一类按钮；节奏只由服务端决定。
- 不在界面里重试被暂停的批次：用户处理完后重新发起协助下载（与 CLI 一致）。

## 9. 体验清单对照（PLAN 阶段 9）

| 体验 | 落在 | 验证 |
|---|---|---|
| 右侧阅读窗格：点空白处关闭、滑入动画 | 6.3 | 组件测试：点遮罩关闭、`Esc` 关闭；手工看动画 |
| 操作后不丢当前页面和滚动位置 | 6.2 保持位置 | 组件测试：第 3 页打开窗格→关闭，`page` 仍为 3；删除后不跳页；手工：滚到中部开关窗格位置不变 |
| 卡片信息密度与笔记/PDF 两个按钮 | 6.2 卡片 | 组件测试：无 PDF 时按钮禁用且文字"无PDF"；缺期刊/年份文案 |
| PDF 用系统阅读器打开 | 4.3、6.2、6.3 | pytest：`open_file` 调用替身 opener；手工点开 |
| "共 N 篇符合条件"计数 | 6.2 计数 | 组件测试：筛选后文案随 `total` 变 |
| 拖拽 PDF 入库 | 5.2 全局拖放、6.1、6.4 | 组件测试：drop 事件触发上传、非法扩展名列出；手工拖 2 个 PDF |
| 课题说明/词表/顶刊名单可在界面里改 | 6.9 | 组件测试：diff 预览 → 确认调用 `apply=true`；422 行号高亮 |
| 综述编辑时实时校验 `[[citekey]]` | 6.6 | 组件测试：输入停顿后调用 check、缺失项列出 |
| 配色（Claude 风格 + 明亮蓝，2026-12-09 改定） | 5.1 | `theme.css` 变量值与对比度由测试比对 |
| 长任务有进度且可取消 | 3.4、6.10 | 组件测试：SSE 替身推 progress/status；点取消调用 cancel |

## 10. 测试

### 10.1 后端（pytest）

- 第 4 节每个新路由：正常路径一例、错误一例（`not_found`、`locked`、`confirmation_required`）；`test_interface_parity.py` 加行。
- `jobs.live_json`：快照写入节流（注入时钟）、`GET /jobs/{id}` 带 `live`、SSE 推 `snapshot` 且连接时补发、旧库 state 打开时自动加列。
- `acquire_assist` 快照：用 `fake_receiver` 走一遍 claim → deliver、report(challenge) 暂停、handoff → 监视目录接住，断言快照序列里的 `state`、`via`、`paused`、`last_seen_at`；快照 JSON 里不含令牌、不含查询串。
- 配对：plan/apply 三种情形；assist 运行中 apply → 423；apply 后日志文件、`state.db`、任务记录里搜不到令牌；`GET /acquire/status` 不含 `token` 键；MCP 工具列表无配对工具。
- `test_openapi_snapshot.py`（2.3）。
- `review.resolve` 经 REST 时 `decided_by == "user:web"`。

### 10.2 前端（vitest + Testing Library，jsdom）

- `test/fakeApi.ts`：按 `openapi-fetch` 的接口做内存替身（按路径与方法返回固定数据，记录调用）；`EventSource` 用替身类，可手动推事件。**不起后端、不触网。**
- 每页至少：加载态、空态、错误态（422 / 409 / 网络断开）、主路径一条。
- 第 9 节表中"组件测试"各条。
- 令牌：从 meta 读、从 hash 读后 hash 被清除、401 时全屏提示且停止轮询；`TokenDialog` 关闭后组件树与 `sessionStorage`/`localStorage` 里都找不到令牌。
- `AssistPanel`：给定若干快照，状态灯、暂停横幅、逐篇徽标渲染正确。
- 静态检查（vitest 里读源码）：`web/src` 不出现 `dangerouslySetInnerHTML`、`rehype-raw`、`localStorage.setItem(`（令牌）、`eval(`。

### 10.3 扩展（node --test）

第 0.3 节。

## 11. 验收

```
uv run pytest                                   全过；services 覆盖率不降
uv run ruff check . && uv run ruff format --check . && uv run pyright
node --test extension/test
cd web && npm ci && npm run typecheck && npm test && npm run build
```

**架构档自验**（不需用户在场；在 `library_small` 的临时副本上，`papernest serve` + 内置浏览器）：逐页走第 6 节，按第 9 节体验清单逐项打勾，截图存 `docs/screens/`（只用虚构样例库，不截真实文献）。替身 LLM 不可用于 `serve`，故入库、引文献、综述起草这几步在自验中只验证到"预览 + 确认对话框 + 任务发起"，真实运行放下一步。

**用户在场**（真实库 `D:\Dev\papernest-library` 先备份 `state.db`；LLM 约 3–6 次调用，需用户同意额度）：

1. `papernest serve` 打开界面；文献库筛选、翻页、开关阅读窗格、打开 PDF。
2. 拖 1–2 个 PDF 入库，结果在文献库里出现；若有审核项在界面里裁决。
3. 设置 → 浏览器扩展：界面"重新配对"，把新令牌粘进扩展选项页，测试连接显示"已配对（软件未在等待）"。
4. 查新与下载：对 1–2 篇订阅文献（用户在 Edge 已能打开 PDF）发起协助下载，`AssistPanel` 显示"扩展已连接"、逐篇状态走到"已接住"并入库；第 0 段生效（`acquire_log` 那行先 `handoff` 后被接住更新为 `ok`；若遇 403 应显示"取到的不是 PDF"而非等到超时）。
5. 综述：打开一篇已有主题，改一个 `[[citekey]]` 为不存在的，状态条报警；改回，保存 diff 正确。
6. 用户主观评价界面可用。结论记 STATUS。

## 12. 切分（执行档 Sonnet）

| 段 | 内容 | 依赖 | 可并行 |
|---|---|---|---|
| 0 | 第 0 节：扩展 `download` 确认下载结果，`node --test` | 无 | 与 1 并行（只改 `extension/`） |
| 1 | 第 4 节后端补口全部：`overview`、`facets`、`open_file`（+ `ServiceContext.opener`）、`library/recent`、配对 REST（第 7.1 节）、`reveal`、`AcquireStatus.extension_dir`、`jobs.live_json` + `JobHandle.snapshot` + SSE `snapshot`、`AssistLive` 快照与 `last_seen_at`、`decided_by=user:web`、`debug openapi` + `web/openapi.json` + 快照测试、对照表；第 10.1 节测试 | 无 | 与 0 并行 |
| 2 | 前端地基：依赖、`gen:api`、`api/`（令牌、错误、SSE、查询失效表）、`Layout`/导航/主题/全局拖放/`JobIndicator`/toasts/`PlanApplyDialog`/`ConfirmDialog`/`JobProgress`/`EmptyState`、vitest 设置与 `fakeApi`、CI `web` 作业；页面：总览、任务（列表 + 详情）、Word 占位 | 1 | |
| 3 | 文献库 + 阅读窗格（含"更多"菜单的 plan/apply）+ 入库与审核 | 2 | 与 4、5 可并行（各用 worktree；`router.tsx`、`NavBar` 冲突由合并方解决） |
| 4 | 引文献、综述、查新与下载（含 `ExtensionCard`、`AssistPanel`、第 8 节） | 2 | 同上 |
| 5 | 设置全部各节（含 7.2 扩展配对界面、维护、回收区、导出、用量） | 2（`ExtensionCard` 若 4 未合并则在本段建，4 合并时以先合入者为准） | 同上 |
| 6 | 架构档自验 + 用户在场验收（第 11 节） | 0–5 | Opus 主持 |

每段按 `CLAUDE.md` 收尾；全量 pytest 同一时刻只跑一份（STATUS 8b 踩坑）。前端开发中只跑 `vitest` 相关文件与 `tsc`，收尾跑全量。规格没写清的按最保守做法继续，记进 STATUS"待架构档决定"。

## 13. 第 6 段裁决（架构档，2026-12-10；STATUS"阶段 9 第 3–5 段"待定 1–4）

### 13.1 补口（第 6 段派执行档做）

| 项 | 做法 |
|---|---|
| 建库预览 | 新增 `POST /library/init/plan`（体同 `/library/init`），返回服务层已有的 `InitPlan`（`path`、`name`、`will_create`）；目标已有库时 409 `library_exists`。设置 → 文献库"新建库"先调它，对话框列 `will_create`，确认后再 `POST /library/init`。CLI、MCP 不加（建库只在 CLI `init` 与界面）。 |
| 词表 422 行号 | `_validate_vocab` 捕获 `yaml.YAMLError` 时，有 `problem_mark` 则 `details.line = problem_mark.line + 1`（从 1 起）。结构性错误（未知键、Vocab 校验）不给行号。前端 `extractErrorLines` 已读 `details.line`，`message` 正则保留作兜底。 |
| 节奏参数 | `AssistPlan` 加 `batch_limit: int`、`min_interval_seconds: int`、`today_remaining: int`；`AcquireStatus` 加 `batch_limit: int`、`min_interval_seconds: int`。值取自库配置 `[acquire]` 现有键，不新增配置键。前端改读这些字段，不再为此读 `GET /config/library`。 |
| `POST /cite` 的 409 | 路由声明 `responses={409: {"model": ErrorBody}}`（`ErrorBody` 为现有统一错误体模型；没有则用 `app.py` 处理器输出的形状建一个），重导 `web/openapi.json`。 |

### 13.2 接受现状（规格正文按此理解，不再改代码）

- 综述"只生成 digest"：没有落盘接口，界面改为"新建空白综述"（命中篇目只在预览里看）。
- 查新回溯只有起始日期（`DiscoverParams` 无结束日期）：6.7 的"起止日期"读作"起始日期"。
- `CiteResult` 在 OpenAPI 里是任务结果 dict：保留 `lib/citeResult.ts` 手写宽松解析（唯一手写结构）；阶段 10 若给任务结果加判别联合再换生成类型。
- `ScrollRestoration` 改为自写 `ScrollKeeper`（以 `location.key` 为键）；作者字段用 `authors`（无 `authors_full`）；维护类路由在 `/maintenance/...`；`IngestPlan` 只有一个 `llm_calls_estimate`；"包含非期刊材料" ↔ `skip_non_journal:false`；用量表无日期列，另加 `since` 筛选。
- 窗格重生成发 `force:true, include_read:false`、性能数据 `force:false`，不加"强制覆盖"开关；合并方向"当前篇为 loser"；删除、清理 inbox 先 `confirm:false`，409 再弹确认；任务详情页的 `AssistPanel` 不放"结束本次"；`AssistParams`/`AcquireParams`/`DismissBody` 的缺省值在前端写死（后端改缺省值时同步，`test_openapi_snapshot` 会提示）。

### 13.3 下载函数统一

`lib/download.ts` 只留一个保存原语 `saveBlob(blob, filename)`（延迟释放 object URL）与 `downloadFromUrl(url, filename)`（取 Blob 后调 `saveBlob`）；维护节的导出下载改用 `downloadFromUrl`（传 `/api/v1/exports/<rel>`），不再各自取 Blob。
