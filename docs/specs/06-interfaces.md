# 阶段 6 规格：REST API、CLI 补齐、MCP

执行档位：Sonnet（MCP 与 API 的全流程测试样例由 Haiku 子代理整理）。
前置阅读：`docs/ARCHITECTURE.md` 第 2、6、7 节；`docs/DATA_MODEL.md` 第 1、2、8 节；`docs/specs/05-ingest.md` 第 2、10、11 节；`docs/LEGACY_MAP.md` 第 2 节，回归用例 `test_no_arbitrary_shell_execution_endpoint`、`test_secrets_never_written_plaintext`、`test_upload_filename_sanitized_and_no_overwrite`。

目标：阶段 0–5 已有的全部服务，经 REST API、CLI、MCP 三个入口都能用；长任务有进度推送、可取消、可续跑。完成后不开前端、不开 Claude Code，仅用 CLI 或 MCP 客户端就能走完"放 PDF → 入库 → 审核裁决 → 查看笔记"。

本阶段**不新增业务功能**。阶段 7 的服务出来后按本规格的模式各自补入口（阶段 7 规格里逐项列出）。

## 0. 开工前修补（单独一个提交）

1. `interfaces/cli/commands.py` 现约 330 行，本阶段新增命令后会超过 400 行：按 ARCHITECTURE 第 3 节拆成 `interfaces/cli/commands/` 包（`library.py`、`paper.py`、`index.py`、`doctor.py` …），`ingest.py`、`online.py` 一并移入。纯搬家，不改行为，测试不改。

## 1. 用户级配置（ARCHITECTURE 第 7 节留给本阶段）

- 文件：Windows `%APPDATA%\PaperNest\config.toml`；其他系统 `$XDG_CONFIG_HOME/papernest/config.toml`（缺省 `~/.config/papernest/config.toml`）。环境变量 `PAPERNEST_CONFIG_DIR` 可覆盖目录（测试用）。不引入 `platformdirs`，手写这两条规则。
- 内容（全部可选）：
  ```toml
  default_library = "D:/Dev/papernest-library"
  recent_libraries = ["D:/Dev/papernest-library"]   # 最多 10 个，最近在前
  [serve]
  port = 8765
  open_browser = true
  ```
- 模型 `UserConfig` 放 `core/models.py`；读写函数放 `core/library.py` 的模块级函数 `load_user_config()` / `save_user_config(cfg)`（经 `atomic_write`）。不放密钥。文件不存在等于全默认。
- 库路径解析顺序（所有入口共用一个函数 `resolve_library_path(explicit: Path | None) -> Path`，放 `services/context.py`）：显式参数 → `PAPERNEST_LIBRARY` → `default_library` → 报 `library_not_found`，消息提示用 `papernest config set-library`。
- 成功打开一个库后把它推到 `recent_libraries` 头部（CLI 只读命令也推；失败不报错，只写 debug 日志）。

CLI：`papernest config set-library <路径>`（校验是库再写）、`papernest config show`（打印用户配置与解析出的当前库，`--json`）。

## 2. 服务清单与三入口对照

下表是本阶段的完成定义。每行一个服务函数，三个入口都要有；"任务"列为是的走 `JobRunner`（API 返回 202、MCP 返回 `job_id`、CLI 前台同步跑并打进度）。

| 服务 | CLI | REST | MCP 工具 | 任务 |
|---|---|---|---|---|
| `library.info` | `library info` | `GET /library` | `library_info` | |
| `Library.create` | `library init <路径>` | `POST /library/init` | `library_init` | |
| 打开另一个库 | （`--library`） | `POST /library/open` | 无（MCP 进程启动时定库） | |
| 列文献（index 查询） | `paper list` | `GET /papers` | `paper_list` | |
| 看一篇 | `paper show <ck>` | `GET /papers/{ck}` | `paper_show` | |
| 取 PDF / SI 文件 | `paper open <ck> [--si N]`（系统默认程序打开） | `GET /papers/{ck}/files/{name}` | 无（返回路径即可，见 `paper_show`） | |
| 全文检索 | `paper search <q>` | `GET /search?q=` | `paper_search` | |
| `plan_enrich`/`apply_enrich` | `paper enrich` | `POST /papers/enrich/plan`、`/apply` | `paper_enrich` | |
| 重建索引 | `index rebuild` | `POST /index/rebuild` | `index_rebuild` | |
| `doctor.check` | `doctor` | `GET /doctor` | `doctor` | |
| `plan_ingest` | `ingest <源>` | `POST /ingest/plan` | `ingest`（`apply=false`） | |
| `run_ingest` | `ingest <源> --apply` | `POST /ingest` | `ingest`（`apply=true`） | 是 |
| `add_to_inbox` | `inbox add <文件…>` | `POST /inbox`（multipart，可多文件） | `inbox_add`（参数是本机路径，复制进 inbox） | |
| 列 inbox | `inbox list` | `GET /inbox` | `inbox_list` | |
| `review.list_items`/`get_item` | `review list`/`show` | `GET /reviews`、`GET /reviews/{id}` | `review_list`、`review_show` | |
| `review.resolve` | `review resolve <id> <决定>` | `POST /reviews/{id}/resolve` | `review_resolve` | |
| 任务列/看/取消/续跑 | `job list/show/cancel/resume` | `GET /jobs`、`GET /jobs/{id}`、`POST /jobs/{id}/cancel`、`POST /jobs/{id}/resume` | `job_list`、`job_show`、`job_cancel`、`job_resume` | |
| 任务日志 | `job show --log` | `GET /jobs/{id}/logs?after=<seq>` | `job_show`（带 `log_after`） | |
| 任务事件流 | 前台进度条 | `GET /jobs/{id}/events`（SSE） | `job_wait`（见第 5.3 节） | |
| 密钥状态/设置/删除 | `config key-status/set-key/delete-key` | `GET /config/key`、`PUT /config/key`、`DELETE /config/key` | 无（密钥不经 agent） | |
| 库配置读写 | `config library-show` / `config library-set <键> <值>` | `GET /config/library`、`PATCH /config/library` | `config_library_show`（只读） | |
| `profile.md` 读写 | `config profile [--edit-file <路径>]` | `GET /config/profile`、`PUT /config/profile` | `profile_show`（只读） | |
| 词表读写 | `vocab show <名>` / `vocab set <名> <yaml 文件>` | `GET /vocab/{name}`、`PUT /vocab/{name}` | `vocab_show`（只读） | |
| LLM 用量 | `usage` | `GET /usage` | `usage` | |

说明：

- 表中尚无服务函数的（"列 inbox""全文检索""库配置读写""profile 读写""词表读写""usage" 若尚未在服务层）先在 `services/` 补一个薄函数，入口不得直接读写库文件。新增服务函数放 `services/settings.py`（配置、profile、词表）与 `services/papers.py`（列表、查看、检索、取文件路径）。
- 写库配置、profile、词表都要：校验（`LibraryConfig`、`Vocab` 的现有校验）→ `Library.atomic_write` → 词表变化时让索引下次 `sync` 重解析（DATA_MODEL 第 7 节的 `vocab_hash` 机制已有，确认即可）。`PATCH /config/library` 只接受 `[llm] [ingest] [note] [network] [acquire]` 下已定义的键；`format_version` 不可改。
- MCP 不提供写配置、写词表、写密钥的工具：agent 能改库内容（入库、裁决），不能改规则和凭据。
- `review resolve` 的决定体是 05 第 10.2 节的判别联合，三入口共用同一个 pydantic 模型，CLI 以 `--decision '<json>'` 或子命令选项传入（现有实现保持）。

## 3. REST API

### 3.1 结构

```
interfaces/api/
  app.py            create_app(library_path, *, token) ；错误处理；挂载静态前端
  deps.py           get_ctx()、require_token()、get_runner()
  security.py       令牌与 Host 校验
  sse.py            任务事件流
  routers/          library.py papers.py ingest.py reviews.py jobs.py config.py vocab.py doctor.py usage.py
```

- 前缀 `/api/v1`，每个 router 一个文件，函数体只做：取参数 → 调服务 → 返回 pydantic 模型。响应模型直接用服务层的 pydantic 模型，不在入口层另写一套。
- 进程内只有一个 `ServiceContext`（`adapters="online"`）与一个 `JobRunner`，`create_app` 时建立，挂在 `app.state`；`POST /library/open` 关闭旧的（`JobRunner.shutdown(wait=False)`，运行中的任务标 `interrupted`）再开新的。有任务在跑时 `library/open` 返回 423 `locked`（与 ARCHITECTURE 第 7 节错误码表一致），除非 `force=true`。
- `ServiceContext` 在多个请求线程间共用：State、Index 已带锁；写库操作本来就在库级写锁内。不新增锁。
- OpenAPI：`GET /api/v1/openapi.json`。所有路由要有 `response_model`，前端（阶段 9）据此生成类型。

### 3.2 安全（ARCHITECTURE 第 7 节）

- 只监听 `127.0.0.1`（`serve --host` 只允许 `127.0.0.1`、`localhost`、`::1`，其他值报 `invalid_argument`）。
- 启动时 `secrets.token_urlsafe(32)` 生成会话令牌；前端页面由服务端在 `index.html` 里注入 `<meta name="papernest-token" content="...">`（读文件后字符串替换一个占位注释，不用模板引擎）。
- 除 `GET /api/v1/health` 外，所有 `/api/v1` 请求须带 `Authorization: Bearer <令牌>` 或 `X-PaperNest-Token`；SSE 因 EventSource 不能带头，允许 `?token=`。缺失或不符 → 401，错误码新增 `unauthorized`。
- `Host` 头必须是 `127.0.0.1:<port>`、`localhost:<port>` 或 `[::1]:<port>`，否则 421，错误码新增 `bad_host`（防 DNS 重绑定）。
- 不设 CORS（同源即可）。
- 文件下载 `GET /papers/{ck}/files/{name}`：`name` 只允许该篇的 `notes`/`papers`/SI 文件名之一（由 `Library` 的精确匹配方法给出），其他一律 404，杜绝路径穿越。
- 上传 `POST /inbox`：单文件上限 200 MB（`[ingest] max_upload_mb`，新增配置项，默认 200），扩展名限 `.pdf .docx .doc`；文件名清洗与去重沿用 `add_to_inbox`。
- 错误码表补两行：401 `unauthorized`；421 `bad_host`。改 ARCHITECTURE 第 7 节表格（架构档本次已改）。

### 3.3 任务与 SSE

- `POST /ingest`（及阶段 7 的所有任务型端点）返回 `202 {"job_id": "..."}`，`Location: /api/v1/jobs/{id}`。
- `GET /jobs/{id}/events`：`text/event-stream`。事件：
  ```
  event: progress   data: {"done": 3, "total": 20, "message": "..."}
  event: log        data: {"seq": 17, "at": "...", "text": "..."}
  event: status     data: {"status": "succeeded", "result": {...} | null, "error": {...} | null}
  ```
  连接时先补发当前进度、`Last-Event-ID`（= 日志 seq）之后的全部日志，再推增量；终态推一条 `status` 后关闭。实现靠轮询 state（每 0.5 秒），不在 `JobRunner` 里加订阅机制。每 15 秒发一次注释行 `: ping` 保活。
- 取消：`POST /jobs/{id}/cancel` 立即返回 202；任务在下一次 `check_cancelled()` 结束。
- 进程退出（Ctrl+C、`/library/open` 切库）时 `JobRunner.shutdown(wait=False)`，未完成任务下次启动时按 05 第 2 节标 `interrupted`，`resume` 可续。

### 3.4 `serve` 命令

`papernest serve [--library] [--port] [--no-browser]`：解析库（第 1 节）→ 生成令牌 → `create_app` → uvicorn。启动时打印地址（带令牌的 URL 形如 `http://127.0.0.1:8765/#token=...`，前端从 hash 读，读完清掉）。`--port` 缺省读用户配置，端口被占用时报错退出，不自动换端口。

## 4. CLI 补齐

- 第 2 节表里 CLI 列尚不存在的命令补上：`paper open`、`paper search`、`inbox list`、`job cancel`、`job show --log`、`config set-library/show/library-show/library-set/profile`、`vocab show/set`、`usage`（若已有则跳过）。
- 一律遵守 ARCHITECTURE 第 7 节：`--json` 时 stdout 只有一个 JSON 文档；会改库的默认预览、`--apply` 才执行（`config library-set`、`vocab set`、`config profile --edit-file` 也算改库：默认打印差异，`--apply` 才写）。
- 前台任务：`ConsoleJob` 已有；Ctrl+C 时调 `job.cancel` 并等任务在下一个检查点退出，退出码 130，任务状态 `cancelled`。
- 退出码统一：成功 0；业务错误 1；用法错误 2（Typer 默认）；被取消 130。

## 5. MCP（interfaces/mcp/server.py）

### 5.1 形态

- 官方 `mcp` SDK 的 `FastMCP`，stdio 传输。命令 `papernest mcp [--library]`，启动时解析库并打开 `ServiceContext(adapters="online")` 与一个 `JobRunner`。stdout 归协议，所有日志写 stderr 和 `.papernest/logs/mcp.log`。
- 工具名为第 2 节 MCP 列，`snake_case`。每个工具的入参是一个 pydantic 模型（优先直接复用服务层参数模型），返回服务层结果模型的 `model_dump(mode="json")`。工具描述（docstring）用中文写清：做什么、会不会改库、`apply` 默认值。
- 出错时返回 MCP 错误结果（`isError=true`），内容为 `{"error": {"code", "message", "details"}}`，与 API 同构。
- 破坏性工具（`ingest`、`review_resolve`、`paper_enrich`、`job_cancel`、`index_rebuild`、`library_init`）都有 `apply: bool = False`；`apply=false` 返回预览或"将要执行的动作"描述，不改任何东西。`review_resolve` 的预览 = 校验决定体合法并说明会发生什么。

### 5.2 资源（可选，有余力再做）

`papernest://note/{citekey}` 返回笔记 Markdown 原文；`papernest://profile` 返回 `profile.md`。没做不影响验收。

### 5.3 长任务

- `ingest(apply=true)` 提交任务后立即返回 `{"job_id", "status": "queued"}`。
- `job_wait(job_id, timeout_seconds=60, log_after=0)`：阻塞至终态或超时（上限 300 秒），返回当前状态、进度、`log_after` 之后的日志、终态时的结果。agent 循环调用它即可，不需要 MCP 的通知机制。
- MCP 进程退出时同 3.3 处理。

### 5.4 不做

- 不暴露密钥、库配置写、词表写、`library/open`、任意命令执行（LEGACY_MAP 第 2 节"命令页不继承"）。

## 6. 测试

- `tests/integration/test_api_*.py`：用 FastAPI `TestClient` 对临时库跑：令牌缺失 401、错 Host 421、各 router 正常路径各一条、错误码映射（每个状态码至少一条）、上传清洗与不覆盖、文件下载路径穿越被拒（`../`、绝对路径、别的 citekey 的文件名）。
- SSE：提交一个替身任务（注册一个测试用 `JobKind`，分 3 步推进度与日志），读事件流，断言事件顺序与 `Last-Event-ID` 续传。
- 全流程（替身 LLM + 回放 Crossref，复用阶段 5 的样例生成助手）：
  1. API：`POST /inbox` 上传 3 个样例文件 → `POST /ingest` → SSE 等到终态 → `GET /reviews` 有预期条目 → `POST /reviews/{id}/resolve` → `GET /papers` 篇数正确。
  2. MCP：用 `mcp` SDK 的内存客户端（`mcp.shared.memory` 或 SDK 提供的测试会话）连 server，走 `inbox_add` → `ingest(apply=false)` → `ingest(apply=true)` → `job_wait` → `review_list` → `review_resolve(apply=true)` → `paper_show`。
  3. CLI：已有，补 `job cancel` 与 Ctrl+C 路径（向任务发取消，断言退出码 130 与状态 `cancelled`）。
- 对照测试 `test_interface_parity.py`：读一个写在测试里的表（第 2 节的三列），断言每个 CLI 命令存在、每个 REST 路由存在于 OpenAPI、每个 MCP 工具存在于 server 的工具列表。阶段 7 往表里加行。
- 回归用例：`test_no_arbitrary_shell_execution_endpoint`（OpenAPI 与 MCP 工具列表里没有执行命令类端点：断言路由与工具名白名单即第 2 节表）、`test_secrets_never_written_plaintext`（`PUT /config/key` 后库目录、日志、任务记录里搜不到该值）、`test_upload_filename_sanitized_and_no_overwrite`（API 路径再测一遍）。
- 用户级配置：`PAPERNEST_CONFIG_DIR` 指向临时目录，测解析顺序与 `recent_libraries` 去重截断。

## 7. 验收清单

```
uv run pytest                                              全过；services 覆盖率不低于阶段 5（--cov-fail-under=85）
uv run ruff check . && uv run ruff format --check . && uv run pyright    无报错
uv run papernest serve --library <临时库> --no-browser     curl 不带令牌 401；带令牌 /api/v1/library 返回库信息
```

手工（需用户在场，真 LLM，约 2–3 次总结档调用，需用户同意额度）：

1. 新建临时库，复制新库的 `vocab/`、`profile.md`。
2. **只用 CLI**：`inbox add` 2 篇 PDF → `ingest --apply` → `review list` → 若有审核项则 `review resolve` → `paper show`。
3. **只用 MCP**：在 Claude Code 里以 `claude mcp add papernest -- uv run --directory D:\Dev\papertrail papernest mcp --library <临时库>` 接入，让 agent 入库另 1 篇 PDF 并展示笔记。
4. 两条路径都不打开前端、不手改文件。结果记 STATUS。

## 8. 切分建议

1. 第 0 节拆包 + 第 1 节用户级配置 + 第 4 节 CLI 补齐（含 `services/settings.py`、`services/papers.py`）。
2. 第 3 节 REST（安全、routers、SSE）+ API 测试。
3. 第 5 节 MCP + 对照测试 + 全流程测试；手工验收另开会话（需用户在场）。
