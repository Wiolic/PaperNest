# 阶段 8 规格：查新与下载 ★

执行档位：Sonnet（回放数据、HTML 样例页由 Haiku 子代理整理；第 11 节 ★ 验收由架构档在用户在场时做，命令由 Haiku 跑）。
前置：阶段 6 已完成（新服务按 06 第 2 节的模式补三入口）；阶段 7 不是前置，两者可并行，但 CLI/REST/MCP 的文件会有合并冲突，按第 12 节的顺序避开。
前置阅读：`docs/PLAN.md`"机构下载（新功能）的边界"；`docs/ARCHITECTURE.md` 第 2、5、6、7 节；`docs/DATA_MODEL.md` 第 1、2、5、8、10 节（本阶段已改，标"阶段 8"）；`docs/specs/04-adapters.md` 第 2、3 节；`docs/specs/05-ingest.md` 第 2 节（任务框架）；`docs/specs/06-interfaces.md` 第 2、3、5 节；`docs/LEGACY_MAP.md` 1.1 中 `scan_new_papers`、`scan_state`、`parse_search_results` 三行，1.2"扩充/查新"行，第 2 节查新页一行，R04、R05、R24、R25、R39，以及第 5 节的 `test_classify_category_no_substring_false_positive`、`test_doi_normalization_for_candidates`、`test_missing_doi_placeholders_single_definition`、`test_user_agent_contact_from_config`。

目标：查新不再靠网页搜索与对话。按库里定义的"领域"用 OpenAlex 分页穷举"期刊 × 时间窗 × 检索式"，与库内、inbox、待下载清单去重，按规则粗分类，记录扫描水位；用户（或 agent）勾选想要的进"待下载"清单；开放获取的经 Unpaywall 直接下，订阅文献在用户自己登录的浏览器窗口里逐篇下；下好的文件进 `inbox/` 走现有入库流水线。

**测试一律不触网、不开真实浏览器**（CLAUDE.md 红线）。真实 OpenAlex、Unpaywall、出版商网站只在第 11 节验收里用，且用户在场。

## 0. 用户已定的取舍（2026-12-05）

| 问题 | 决定 |
|---|---|
| 机构登录 | Playwright 驱动系统自带 Edge，独立持久化配置目录 `<库>/.papernest/browser/`，**有界面**窗口；用户自己在窗口里登录学校统一认证、自己过验证码；软件不保存、不经手密码，只复用登录后的会话 |
| 页面自动化 | 允许软件在出版商页面上自动点击下载按钮，**但要采取措施降低被风控的可能**（见第 7.4 节；措施只限"像正常读者一样少量、慢速、可见地使用"，不做任何伪装或绕过） |
| 频率与批量 | 两次机构请求至少间隔 20 秒、每天至多 50 篇（`[acquire]` 已有默认值）；允许一次排队多篇、逐篇按间隔下载，单批上限 20 篇；遇验证码、登录失效或连续 3 次失败立即整批暂停 |
| 候选进 wanted | 查新结果先存成一次"查新记录"，由用户或 agent **勾选**后才进待下载清单；不要的可标"不要"，以后同一篇不再提示 |

## 1. 范围

做：

- `vocab/discovery.yaml` 的正式定义、读写与校验；分类器。
- `services/discovery.py`：plan / run（任务）、水位、去重、查新记录与命中、导出 xlsx 与 summary。
- `services/acquire.py`：待下载清单、下载路线（OA → 机构 → 手动）、限速与日限额、下载审计、下载后入库与状态回写。
- `adapters/browser.py`（含出版商规则数据）；`adapters/openalex.py`、`adapters/base.py` 的小扩展。
- 三入口、测试、★ 验收。

不做（写进 STATUS 留给以后）：

- "贴搜索结果文字 → LLM 抽候选"后备入口（P09/P10）。保留"贴 DOI 列表"后备入口（第 5.3 节），不需要 LLM。
- 按课题组 / 作者检索（R24 第 2 条的"按高产课题组检索"）。领域定义里留了 `authors` 键位但本阶段不实现，读到非空时 plan 给警告。
- SI 自动下载、定时自动查新、OpenAlex 付费 API 的 `from_created_date`。

## 2. 数据与配置（已写进 DATA_MODEL，标"阶段 8"）

### 2.1 `vocab/discovery.yaml`

```yaml
fields:
  - name: PEM催化剂                  # 领域名，即 scan_watermarks.field；库内唯一
    description: ""
    queries:                         # 检索式，每条独立检索，结果取并集（R24：不锚定单一元素词）
      - "iridium oxygen evolution acidic"
      - "low-iridium PEM water electrolysis"
      - "ruthenium oxide acidic oxygen evolution"
      - "acidic OER catalyst"
      - "proton exchange membrane water electrolysis anode"
    journals: top                    # top = journals.yaml 里 top: true 的全部；或显式列表（全名、缩写、别名均可）
    backfill_years: 5                # 首次（无水位）或 --mode backfill 时回溯的整年数，含当年
    search_scope: title_abstract     # title_abstract（默认）| all（OpenAlex 的全文 search，噪声大）
    work_types: [article, review]    # OpenAlex type 白名单
    categories:                      # 自上而下，第一条全部 patterns 都命中的胜出；都不中为 Unclear
      - { name: Ir-Ru-mixed, patterns: ["(?<![A-Za-z])(Ir|(?i:iridium))(?![a-z])", "(?<![A-Za-z])(Ru|(?i:ruthenium))(?![a-z])"] }
      - { name: Ir-based,    pattern:  "(?<![A-Za-z])(Ir|(?i:iridium))(?![a-z])" }
      - { name: Ru-based,    pattern:  "(?<![A-Za-z])(Ru|(?i:ruthenium))(?![a-z])" }
      - { name: Non-PGM,     pattern:  "(?i)\\b(cobalt|nickel|manganese|iron|non-?PGM|non-?precious|earth-abundant|platinum-group-metal-free|PGM-free)\\b|(?<![A-Za-z])(CoO|NiO|MnO|FeO)" }
    classify_on: title               # title（默认，同旧系统）| title_abstract
    authors: []                      # 预留，本阶段不实现
source_overrides:                    # 可选：期刊名 → OpenAlex source id（自动匹配不上时手填）
  "Some Journal Full Name": S0000000000    # 示例值；真实 id 在 OpenAlex 网站上查
```

- 模型 `DiscoveryConfig` / `DiscoveryField` / `CategoryRule` 放 `core/vocab.py`（全部 `extra="forbid"`），读写函数 `load_discovery(vocab_dir) -> DiscoveryConfig`、`save_discovery(vocab_dir, cfg)`（参数是 `<库>/vocab` 目录，与 `Vocab.load` 一致；第一段实现时裁定）（经 `atomic_write`，确定性输出）。**不并入 `Vocab` 对象**：`Vocab.save()` 照旧不碰它（现有注释保留）。`core/vocab.py` 顶部注释改为"discovery.yaml 由独立的 load/save 处理"。
- `pattern` 与 `patterns` 二选一（都给或都不给报 `config_invalid`）；`pattern` 是只有一条的简写。每条正则 `re.compile` 校验、长度 ≤ 300；`name` 不得是 `Unclear`。
- `fields[].name` 去首尾空白后唯一（大小写敏感）；`queries` 至少 1 条、每条 ≤ 200 字符，逗号替换为空格（OpenAlex filter 值里逗号是分隔符）。
- `journals` 是列表时每项经 `Vocab.journal_key` 解析；解析不到的**不报错**，原文保留，作为 OpenAlex 期刊名直接去匹配（用户可能关注词表外的期刊）。
- 默认 categories 里的正则就是 `test_classify_category_no_substring_false_positive` 要守住的口径：`Ir`/`Ru` 作为元素符号时大小写敏感、前面不能是字母、后面不能是小写字母（`IrO2`、`Ir-`、`Ir/C` 命中；`Iron`、`Irradiation`、`Ruddlesden`、`Rubber` 不命中）。`patterns` 全命中的 AND 语义替代旧代码"同时含 Ir 与 Ru → mixed"的特判。
- 迁移来的真实库是 `fields: []`。★ 验收前由用户用 `vocab set discovery`（预览后 `--apply`）把上面的 PEM催化剂 定义写进去，领域名必须与迁移来的水位行 `PEM催化剂` 一字不差。
- 设置服务（06 第 2 节"词表读写"）把 `discovery` 加进允许的词表名：`vocab show discovery`、`vocab set discovery <yaml>`、`GET/PUT /vocab/discovery`；校验走上面的模型。

### 2.2 `papernest.toml` 新键（均带默认值，不升 format_version）

```toml
[discovery]
overlap_days = 60            # 增量查新从"水位 − overlap_days"开始（OpenAlex 收录滞后，见 4.2）
max_results_per_query = 2000 # 单条检索式在一次运行里最多取多少条，超过就停这一条并警告"检索式过宽"
title_duplicate_threshold = 0.90   # 与库内标题比对（与 ingest 同值，单独可调；R05 口径）

[acquire]
min_interval_seconds = 20    # 已有
daily_limit = 50             # 已有；只计机构路线
institutional = false        # 新：机构下载总开关，默认关；用户在设置里打开
login_url = ""               # 新：学校统一认证 / 图书馆电子资源入口页；空则登录窗口打开 about:blank
jitter_seconds = 10          # 新：每次机构请求在最小间隔上再加 0–jitter 秒的随机等待
batch_limit = 20             # 新：一次排队最多多少篇
per_host_hourly_limit = 10   # 新：同一出版商主机每小时至多多少次机构请求
challenge_wait_minutes = 5   # 新：遇到验证码/人机验证时等用户处理的时长，超时整批暂停
max_pdf_mb = 100             # 新：单个下载文件上限
```

`LibraryConfig` 加 `DiscoveryCfg`，`AcquireCfg` 加新键；`PATCH /config/library` 的白名单加 `[discovery]`（06 第 2 节）。

### 2.3 `state.db`（纯增量，state `schema_version` +1，不升 format_version）

```sql
discovery_runs(id TEXT PRIMARY KEY,              -- "r-" + uuid4 前 12 位
               field TEXT, mode TEXT,            -- backfill | incremental
               from_date TEXT, to_date TEXT,     -- to_date 可空 = 不设上限
               params_json TEXT,                 -- 解析后的期刊（名 → source id）、检索式、work_types、未解析期刊
               job_id TEXT, status TEXT,         -- running | succeeded | failed | cancelled | interrupted（随任务）
               progress_json TEXT,               -- 已完成的 (检索式, 期刊批) 列表，续跑用
               counts_json TEXT,                 -- {total, new, in_library, in_inbox, excluded, wanted, dismissed, by_category{}}
               warnings_json TEXT, started_at TEXT, finished_at TEXT)
discovery_hits(run_id TEXT, key TEXT,            -- key = "doi:<doi>"，无 DOI 时 "openalex:<W…>"
               doi TEXT, openalex_id TEXT, title TEXT, authors_json TEXT,
               journal TEXT, year INT, publication_date TEXT,
               category TEXT, status TEXT,       -- new | in_library | in_inbox | excluded | wanted | dismissed
               matched_citekey TEXT, matched_by TEXT, similarity REAL,  -- 与库内的匹配（doi | title）
               wanted_id TEXT, first_seen_run TEXT,                     -- 该 key 第一次出现在哪次运行
               queries_json TEXT,                -- 命中它的检索式
               is_oa INT, oa_url TEXT, landing_url TEXT, abstract TEXT,
               PRIMARY KEY (run_id, key))
acquire_log(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, job_id TEXT, wanted_id TEXT,
            route TEXT,                          -- oa | institutional
            host TEXT, method TEXT,              -- direct | meta | template | click | user
            outcome TEXT,                        -- ok | not_pdf | too_large | not_found | login_required | no_access
                                                 -- | challenge | no_pdf_link | timeout | network | mismatch
            http_status INT, bytes INT, detail TEXT)
```

`wanted` 表加列（`ALTER TABLE … ADD COLUMN`）：`openalex_id, authors_json, landing_url, oa_url, source_run TEXT, attempts INT DEFAULT 0, last_attempt_at TEXT, failure_reason TEXT, inbox_path TEXT, sha256 TEXT, citekey TEXT`。`status` 枚举加 `downloading`：

| status | 含义 | 下一步 |
|---|---|---|
| `wanted` | 待下载 | acquire |
| `downloading` | 被任务占用，`detail` = job_id；占用它的任务已不在运行时视为 `wanted`（同 ledger `in_progress`） | — |
| `downloaded` | 文件已进 inbox，尚未入库（`inbox_path`、`sha256` 有值） | 入库后自动变 `ingested` |
| `ingested` | 已入库，`citekey` 有值 | 终态 |
| `failed` | 本次没下成，`failure_reason` 取 `acquire_log.outcome` 的值，或 `no_route`（无 OA 且机构下载关闭/不可用） | 可 `reset` 回 `wanted`，或用户手动下载放进 inbox（入库后同样自动变 `ingested`） |
| `dismissed` | 用户说不要 | `reset` 回 `wanted`；查新时据此标 `dismissed`，不再当新候选 |

`State` 实现 `wanted_add / wanted_get / wanted_list(status=…) / wanted_update / wanted_claim(ids, job_id)`（占用语义同 `ledger_claim`）、`discovery_run_*`、`discovery_hits_*`、`acquire_log_add / acquire_count(route, since, host=None)`，替换现有的 `_not_yet` 占位。行模型 `WantedItem`、`DiscoveryRun`、`DiscoveryHit`、`AcquireLogRow` 定义在 `state.py`。

`scan_watermarks` 表结构不变；`history_json` 的元素在旧格式 `{date, journals, note}` 之外可多出 `run_id, mode, from_date, to_date, counts`（读时全部可选，旧行原样可读）。

## 3. 适配层扩展

### 3.1 `adapters/base.py`

`WorkMeta` 加可选字段（默认 None）：`openalex_id: str | None`（`W…` 短 id）、`publication_date: date | None`、`is_oa: bool | None`、`oa_url: str | None`（OpenAlex `best_oa_location.pdf_url`，没有时 `open_access.oa_url`）、`landing_url: str | None`。Crossref 转换不填它们。

`OpenAlexClient.iter_works` 加参数：

```python
def iter_works(self, *, search: str | None, source_ids: list[str],
               from_date: date | None, to_date: date | None,
               search_scope: Literal["title_abstract", "all"] = "title_abstract",
               work_types: list[str] | None = None,
               job: JobHandleLike | None = None) -> Iterator[WorkMeta]: ...
def count_works(self, **同上不含 job) -> int        # per-page=1，取 meta.count；plan 用
```

- `title_abstract`：用 filter `title_and_abstract.search:<q>`（q 里的逗号先换空格）；`all`：用 `search=<q>` 参数（即现有行为）。
- `work_types`：filter `type:article|review`。
- `source_ids` 超过 50 个时由**服务层**分批（适配器不分批，超过 50 抛 `invalid_argument`），避免 URL 过长。
- `count_works` 缓存 1 小时；`iter_works` 仍不缓存。

### 3.2 `adapters/browser.py`

见第 7 节。可选依赖组 `acquire`（`playwright`），延迟 import，缺失时 `is_available()` 为假、调用抛 `NOT_SUPPORTED`（"机构下载需要 `uv sync --extra acquire`；不需要下载浏览器内核，使用系统自带 Edge"）。不执行 `playwright install`。

## 4. 查新：`services/discovery.py`

### 4.1 接口

```python
class DiscoverParams(_Model):
    field: str
    mode: Literal["auto", "backfill", "incremental"] = "auto"  # auto：有水位走增量，没有走回溯
    since: date | None = None        # 显式起点，只覆盖 from_date；记录的 mode 仍按 mode 参数解析（auto 看有无水位）
    queries: list[str] | None = None # 只跑其中几条（调试检索式用），不推进水位

class DiscoverPlan(_Model):
    field: str; mode: Literal["backfill", "incremental"]
    from_date: date; to_date: date | None
    journals: list[ResolvedJournal]          # name, source_id | None, how: vocab|override|search|unresolved
    queries: list[str]
    estimated: list[QueryEstimate]           # 每条检索式 meta.count；超过 max_results_per_query 的标出
    requests_estimate: int                   # 预计 OpenAlex 请求数
    advances_watermark: bool
    warnings: list[str]

def plan_discover(ctx, params: DiscoverParams) -> DiscoverPlan          # 只读网络，不写 state
def run_discover(ctx, params: DiscoverParams, job: JobHandle) -> DiscoverResult   # 任务，JobKind "discover"，resumable
def list_runs(ctx, field: str | None = None, limit: int = 20) -> list[DiscoveryRun]
def get_run(ctx, run_id) -> DiscoveryRun
def list_hits(ctx, run_id, *, status: list[HitStatus] | None = None, category: str | None = None) -> list[DiscoveryHit]
def export_run(ctx, run_id) -> ExportedRun        # xlsx + summary.txt 路径
def watermarks(ctx) -> list[Watermark]
def plan_set_watermark(ctx, field, last_scanned: date, note: str) / apply_set_watermark   # 手工校正
```

### 4.2 时间窗与水位

- **回溯**（`backfill`）：`from_date = <今年 − backfill_years + 1>-01-01`（5 年即 2022-01-01；旧"近 5 年 2021–2026"是含当年的 6 个日历年，旧口径以 history 为准，不纠结），`to_date = None`。
- **增量**（`incremental`）：`from_date = last_scanned − overlap_days`。OpenAlex 按 `publication_date` 过滤，而新论文收录到 OpenAlex 常滞后数周（`from_created_date` 需要付费 key，不用），所以重叠 60 天，重复的靠去重消化。
- `to_date` 一律不设：在线首发的论文 `publication_date` 可能是未来的卷期日期。
- **推进水位**：任务成功结束、且没有用 `params.queries` 子集时，`watermark_put(field, last_scanned=<任务开始当天>, note=…)`，history 追加 `{date, journals: [期刊名], note, run_id, mode, from_date, to_date: null, counts}`。失败、取消、中断不推进。note 自动生成："回溯 2022-01-01 起；新 12 篇（Ir-based 3、Ru-based 7、Unclear 2），已在库 31 篇"。
- `since` 早于水位时照跑，水位取 max(旧水位, 本次开始日)。水位只增不减，除非手工 `set_watermark`。

### 4.3 运行步骤

1. 读 `discovery.yaml` 找到领域（找不到 `invalid_argument`，列出已有领域名）。
2. **解析期刊**：`top` → `Vocab` 里 `top: true` 的全名；逐个先查 `source_overrides`，再 `openalex.find_source(全名)`，不中再试词表别名；仍不中记 `unresolved` 并警告（不中止）。全部解析失败报 `invalid_argument`。解析结果写进 `params_json`，续跑时不重解析。
3. 对每条检索式 × 每批（≤ 50 个 source id）：`iter_works(search_scope, work_types, from_date)`。每条检索式计数，到 `max_results_per_query` 停下这一条并警告；每完成一个 (检索式, 批) 写 `progress_json`，`job.progress(done, total)`，页间 `check_cancelled`。
4. **合并**：以 `key` 合并同一篇，`queries_json` 记全部命中它的检索式。同一 DOI 出现多个 OpenAlex id 时取第一个。`work_type` 不在白名单的、标题 `is_missing_title` 的丢弃（计入 warnings 的计数，不逐条记）。
5. **去重与状态**（4.4）、**分类**（4.5），批量写 `discovery_hits`。
6. 统计 `counts_json`，导出（4.6），推进水位（4.2）。

网络错误：单页 `EXTERNAL_SERVICE`（重试已由 http 层做完）→ 这一 (检索式, 批) 记 warning 跳过，继续；超过一半的 (检索式, 批) 失败则任务失败（不推进水位）。

### 4.4 去重：与库内、inbox、台账、待下载清单

按下表**自上而下**判定，先中先得；全部 DOI 比较前经 `normalize_doi`，缺失占位值走 `textsim.is_missing_doi` 那一份定义（`test_missing_doi_placeholders_single_definition`）：

| 顺序 | 比对对象 | 规则 | 状态 |
|---|---|---|---|
| 1 | `wanted` 中 `dismissed` | DOI 相等，或无 DOI 时标题相似度 ≥ 阈值 | `dismissed` |
| 2 | 索引 `papers` | DOI 相等 → `matched_by=doi`；否则标题 `title_similarity` ≥ `discovery.title_duplicate_threshold` → `matched_by=title` | `in_library` |
| 3 | 台账 `excluded` 行 | 该行 sha256 在 `extract_cache` 里有抽取结果、其 DOI 相等或标题相似（取最新一条缓存） | `excluded` |
| 4 | 台账 `pending_review`、`in_progress` 行与 `inbox/` 里已有 `wanted.downloaded` 文件 | 同上（抽取缓存）；或 `wanted.inbox_path` 对应 | `in_inbox` |
| 5 | `wanted` 其他状态 | DOI 相等或标题相似 | `wanted`（`wanted_id` 记上） |
| 6 | 其他 | — | `new` |

- 标题比对对全库 400 来篇做全量 rapidfuzz 足够快；预先 `normalize_title` 一次，不每条重算。
- `first_seen_run`：查该 key 在本领域以往运行里最早出现的 run_id；为空即本次首次出现。界面与 summary 据此区分"本次新出现"与"以前出现过、还没处理"。
- 去重只标状态，**不删、不改**任何库内文件（R05 红线：疑似重复只报告）。

### 4.5 分类

纯函数 `classify(title: str, abstract: str | None, rules: list[CategoryRule], on: str) -> str` 放 `core/vocab.py`：按 `classify_on` 取文本，自上而下第一条"`patterns` 全部 `re.search` 命中"的规则名，否则 `Unclear`。分类是粗分，summary 页脚照旧写"分类为关键词粗分，交叉体系请人工核实"（R25）。

### 4.6 导出

`export_run` 在运行结束时自动调用一次，用户也可再调：

- `exports/discovery/<领域>-<YYYYMMDD>-<run 短 id>.xlsx`：表单名 `candidates`，列 `Title, Authors, Journal, Year, DOI, Link, Status, Category, Note` 与宽度 `[55,35,30,8,22,35,18,14,30]`（R39）。`Status` 用本表状态值；`Link` 为 `https://doi.org/<doi>`，无 DOI 用 `landing_url`；`Note` 写匹配到的 citekey / "以前出现过（<日期>）"/ OA 标记。全部命中都列，`new` 在前，再按分类、年份倒序。
- 同名 `.summary.txt`：只列 `status=new`，按分类分组，每条一行 `- <Title> | <Journal> <Year> | <DOI>`；首行 `共 N 条候选, M 条需要下载（按分类列出, K 条已在库跳过）`（R39 原格式，K = `in_library`）。之后一行列出 `in_inbox / excluded / wanted / dismissed` 的计数。
- 写文件经 `Library.atomic_write`；xlsx 复用 `services/exports.py` 已有的 openpyxl 帮助函数（无则在 exports 里补一个，不在 discovery 里另写）。

## 5. 待下载清单：`services/acquire.py`（清单部分）

### 5.1 接口

```python
def wanted_from_hits(ctx, run_id: str, keys: list[str]) -> WantedAddResult     # 勾选进清单
def wanted_from_dois(ctx, dois: list[str], *, field: str | None = None) -> WantedAddResult  # 贴 DOI 列表
def list_wanted(ctx, status: list[WantedStatus] | None = None) -> list[WantedItem]
def dismiss(ctx, ids: list[str], reason: str = "") -> list[WantedItem]
def dismiss_hits(ctx, run_id: str, keys: list[str]) -> list[WantedItem]        # 不进清单直接"不要"
def reset(ctx, ids: list[str]) -> list[WantedItem]                               # failed/dismissed → wanted
def reconcile_wanted(ctx) -> ReconcileResult                                     # 见 5.4
```

清单操作只改 `state.db`，不动库文件，所以不走 plan/apply（与审核裁决同类）。

### 5.2 勾选进清单

- 只能勾 `new` 或 `excluded`（后者是"之前排除过、现在又想要"，结果里给警告）；勾 `in_library`、`in_inbox`、`wanted` 的跳过并在结果里说明原因，不报错。
- `dismissed` 的 key 再勾等于 `reset`。
- 新行 `id = "w-" + uuid4 前 12 位`，字段从命中复制，`source_run = run_id`，`category`、`source_field` 带上。命中行的 `status` 同步改成 `wanted`/`dismissed`，`wanted_id` 回填。

### 5.3 贴 DOI 列表

每个 DOI `normalize_doi`（不合法的列入 `invalid` 返回，不报错），`crossref.by_doi` 补标题、期刊、年份（网络失败或查不到 → 仍加入，标题留 DOI 本身，`detail` 记"未核实"）；然后走 4.4 同一套去重，已在库的不加入。（`test_doi_normalization_for_candidates` 的查新部分）

### 5.4 状态回写

`reconcile_wanted(ctx)`：对 `downloaded` 与 `failed` 的行——

1. `sha256` 在台账里且 outcome = `ingested` → `ingested`，`citekey` 取台账的；outcome = `duplicate` → `ingested`，`citekey` 取重复命中的那篇，`detail` 写"已在库（入库时判为重复）"；outcome = `excluded` → `dismissed`。
2. 否则按 DOI 查索引，命中 → `ingested`（覆盖"用户自己手动下载放进 inbox"的情况）。
3. `downloaded` 但 `inbox_path` 文件已不存在且台账无记录 → `failed`，`failure_reason = "missing_file"`。

在入库任务结束时（`run_ingest` 尾部调一次，失败只记 log）、`list_wanted` 时、acquire 任务结束时都调。这是入库服务唯一的改动。

## 6. 下载：`services/acquire.py`（下载部分）

### 6.1 接口

```python
Route = Literal["oa", "institutional"]
class AcquireParams(_Model):
    wanted_ids: list[str]                     # 空 = 全部 status=wanted，按 created_at 取前 batch_limit 个
    routes: list[Route] = ["oa", "institutional"]
    ingest_after: bool = True                 # 下完自动起入库任务

class AcquirePlanItem(_Model):
    wanted_id: str; doi: str | None; title: str
    route: Route | Literal["manual", "skip"]
    reason: str                               # "Unpaywall: publisher OA" / "无开放获取，走机构订阅" / "机构下载未开启" / "已在库"
    oa_url: str | None; landing_url: str | None

class AcquirePlan(_Model):
    items: list[AcquirePlanItem]
    institutional_today: int; daily_limit: int; estimated_minutes: float
    warnings: list[str]

def plan_acquire(ctx, params: AcquireParams) -> AcquirePlan            # 会查 Unpaywall（只读）
def run_acquire(ctx, params: AcquireParams, job: JobHandle) -> AcquireResult   # JobKind "acquire"，resumable
def acquire_status(ctx) -> AcquireStatus     # playwright 是否装了、Edge 是否找到、institutional 开关、今日已用/限额、浏览器会话是否开着
def open_login(ctx) -> None                  # 打开登录窗口（第 7.2 节）
```

### 6.2 路线选择（每篇）

1. `reconcile` 一次；不再是 `wanted`/`failed` 的跳过（`skip`）。
2. 无 DOI：只能 `manual`（给 `landing_url`）。
3. `"oa" in routes`：`unpaywall.lookup(doi)`。`contact_email` 为空时 Unpaywall 抛 `CREDENTIALS_MISSING`——plan 里转成一条 warning（"填写联系邮箱后才能查开放获取"），本篇继续看机构路线。有 `pdf_url` → `oa`。没有 `pdf_url` 但查新时 OpenAlex 给过 `oa_url` → 也走 `oa`（用该地址）。
4. 否则 `"institutional" in routes` 且 `[acquire] institutional = true` 且 `browser.is_available()` → `institutional`。
5. 否则 `manual`：`failure_reason = "no_route"`，结果里给 `https://doi.org/<doi>` 链接。

### 6.3 执行（任务）

- 开始先 `wanted_claim`（占用为 `downloading`），任务结束或异常时把仍是 `downloading` 的放回 `wanted`。
- **OA 路线**：`http.get_bytes(url, max_bytes=max_pdf_mb)`，不加机构间隔（只受 http 层按主机的礼貌间隔）。不是 PDF（6.4）时，若 Unpaywall 有 `landing_url` 且机构路线可用，转机构路线再试一次；否则 `failed`。
- **机构路线**：先过闸门（6.5），再 `browser.fetch_pdf(…)`（第 7 节），每次调用无论成败都写一条 `acquire_log`。
- **成功**：校验（6.4）→ `add_to_inbox(ctx, <文件名>, data, subdir="acquired-<YYYYMMDD>")`（`add_to_inbox` 加可选 `subdir` 参数，仍经 `Library.atomic_write`，相同内容不重复写）→ 行改 `downloaded`，写 `inbox_path`、`sha256`。文件名：`<年份>-<第一作者姓或 unknown>-<标题前 8 个词>.pdf`，交 `sanitize_filename` 净化。
- **结束**：若 `ingest_after` 且有新下载的文件且 LLM 可用 → 用 `JobRunner` 提交一个入库任务，`sources = [inbox/acquired-<YYYYMMDD>/]`（只处理这次下载的文件夹，不碰 inbox 里用户别的东西），`AcquireResult.ingest_job_id` 返回其 id；CLI 前台模式则接着同步跑入库。LLM 不可用时只提示"文件已在 inbox，设置密钥后运行入库"。
- 取消：每篇之间、等待间隔时（间隔用可中断的等待，每秒 `check_cancelled`）。

### 6.4 下载结果校验

1. 内容以 `%PDF-` 开头，否则 `not_pdf`（出版商常把 HTML 登录页以 200 返回）。
2. 大小 ≤ `max_pdf_mb`，否则 `too_large`。
3. `pdf_text.extract(max_pages=2)`：文字里 `find_dois` 含目标 DOI，或首两页文字与目标标题 `partial_ratio` ≥ 0.90 → 通过；文字可抽但两者都不中 → `mismatch`，**文件不进 inbox**，`failed`（防止把别的文章当成这篇）；疑似扫描件（抽不出字）→ 放行并在 `detail` 记"无法校验（扫描件）"，交给入库的 `needs_ocr` 流程。

### 6.5 机构路线闸门（任一不满足则本篇不发请求）

| 闸门 | 不满足时 |
|---|---|
| 距上一次机构请求 ≥ `min_interval_seconds` + 随机 `[0, jitter_seconds]`（随机源可注入） | 可中断地等待 |
| 今日（本地日）机构请求数 < `daily_limit`（以 `acquire_log` 计，失败也算） | 本篇及后续全部留 `wanted`，任务正常结束，结果写"今日额度已用完" |
| 该主机近 60 分钟机构请求数 < `per_host_hourly_limit` | 本篇推到队尾；队里只剩被限的主机时任务结束，留 `wanted` |
| 本批机构请求数 < `batch_limit` | 同"今日额度" |
| 未触发暂停（下行） | — |

**整批暂停**：`challenge`（验证码 / 人机验证在 `challenge_wait_minutes` 内未被用户处理完）、`login_required`（会话失效）、或连续 3 篇机构路线失败（任何 outcome ≠ ok），立即停止发起机构请求；剩余篇目留 `wanted`，任务以 `succeeded` 结束但 `AcquireResult.paused = {reason, at_wanted_id, hint}`，hint 如"请在浏览器窗口重新登录后再运行"。OA 路线的篇目不受暂停影响，照常跑完。

## 7. 机构下载：`adapters/browser.py`

### 7.1 Protocol（放 `adapters/base.py`）

```python
FetchOutcome = Literal["ok", "login_required", "no_access", "challenge", "no_pdf_link",
                       "not_pdf", "too_large", "timeout", "network"]

class BrowserFetch(BaseModel):
    outcome: FetchOutcome
    data: bytes | None
    method: Literal["meta", "template", "click", "user"] | None
    host: str; final_url: str
    http_status: int | None
    steps: list[str]              # 给 job_log 的可读步骤，不含 cookie、请求头、查询串

class BrowserSession(Protocol):
    def is_available(self) -> bool: ...
    def open_login(self, url: str | None) -> None: ...         # 打开/前置窗口并导航，立即返回
    def fetch_pdf(self, doi: str, *, max_bytes: int, timeout_s: float,
                  challenge_wait_s: float, job: JobHandleLike | None) -> BrowserFetch: ...
    def close(self) -> None: ...
```

`ServiceContext.browser` 的类型改为 `BrowserSession | None`；`online` 装配时只构造对象，**不启动浏览器**（首次调用才启动）。`require_browser()` 缺失时 `NOT_SUPPORTED`。

### 7.2 浏览器与会话

- `playwright.sync_api` 的 `chromium.launch_persistent_context(user_data_dir=<库>/.papernest/browser/profile, channel="msedge", headless=False, accept_downloads=True, downloads_path=<库>/.papernest/browser/downloads)`。**永远有界面**，不用 headless。
- Playwright 同步 API 绑定线程：`EdgeSession` 内部起一个专用线程持有 playwright 与 context，公开方法把调用投递到该线程并等待结果。API 服务里多个请求线程共用同一个会话对象；同一时刻只处理一个 `fetch_pdf`（锁）。
- 首次启动前在配置目录写好 Edge 偏好：关闭密码保存与表单自动填充（`credentials_enable_service: false`、`profile.password_manager_enabled: false`、`autofill.profile_enabled: false`、`autofill.credit_card_enabled: false`）。纯函数 `prepare_profile(dir)` 只改这几个键、保留其余，可单测。**软件代码里不出现任何读取、填写密码框的逻辑**。
- `open_login(url)`：启动（如未启动）→ 新开或复用唯一的标签页 → 导航到 `url`（缺省 `[acquire] login_url`，再缺省 `about:blank`）→ 窗口前置，立即返回。用户在窗口里登录统一认证、过验证码；软件不观察、不记录用户在登录页的输入。
- 会话就是 Edge 配置目录里的 cookie。`.papernest/browser/` 不进任何导出、备份、回收区；doctor 不读它。`acquire logout` 删除该目录（进回收区不合适——含会话 cookie；这里是直接删除，CLI 需 `--apply` 确认，消息写明"将清除浏览器登录会话"）。

### 7.3 `fetch_pdf` 流程

1. 导航 `https://doi.org/<quote(doi)>`，等 `domcontentloaded` + 网络空闲（上限 `timeout_s`），记录 `final_url` 与主机。
2. **人机验证检测**（纯函数 `detect_challenge(html, url) -> bool`）：Cloudflare 的 "Just a moment" / `cf-chl`、reCAPTCHA / hCaptcha / Turnstile 的 iframe、PerimeterX "Press & Hold"、出版商自己的"unusual traffic"页面。命中 → 窗口前置，`job.log("出版商要求人机验证，请在浏览器窗口里完成")`，每 3 秒复查一次，最多 `challenge_wait_s`；期间用户完成则继续第 3 步，超时返回 `challenge`。**任何情况下都不自动操作验证码**。
3. **按出版商规则**（7.5）判断是否无权访问：命中 `denied_markers`（"Access through your institution"、"Purchase PDF"、"Get access" 且页面无 PDF 入口）→ 若命中的是登录类标记返回 `login_required`，否则 `no_access`。
4. 取 PDF，依次尝试，第一个成功即止：
   - `meta`：页面 `<meta name="citation_pdf_url">`（纯函数 `extract_pdf_meta(html, base_url)`）。
   - `template`：规则里的 `pdf_url_template`（如 `https://pubs.acs.org/doi/pdf/{doi}`）。
   - `click`：规则里的 `click_selectors`，逐个找**可见**元素，滚动到可视区后点击，等待 `download` 事件或新开的 PDF 页面，取其字节。
   前两种用 `context.request.get(url)` 发请求（共享会话 cookie，`Referer` 为当前页），校验 `content-type`/魔数；第三种在页面内操作。都不成 → `no_pdf_link`，窗口保持在落地页，`steps` 写明"请在窗口里手动点下载"；此时若用户在 `challenge_wait_s` 内手动触发了下载，捕获该下载并返回 `method="user"`。
5. 读下载文件字节后立即删除 `downloads/` 里的临时文件。

### 7.4 降低风控的措施（只做这些，且只为"像正常读者那样少量使用"）

- 真实、可见的系统 Edge 与用户自己的持久化会话；同一时刻只有一个标签页、一次只下一篇；不开并发。
- 机构请求间隔与限额（6.5）：20 s + 随机 0–10 s，每天 50、每主机每小时 10、每批 20。
- 每篇只访问"DOI 落地页 + 它声明的 PDF 地址"两跳（点击路线多一次点击）；不翻目录页、不顺着参考文献或推荐链接走、不预取。
- 点击前等页面空闲并把目标元素滚入视野后再点；点击失败不重复狂点（每个选择器最多 1 次）。
- 遇到人机验证、登录失效、连续失败立即整批暂停（6.5），把窗口交给用户。

**明确不做**（写进模块文档字符串与测试，评审时逐条核对）：不使用 stealth 插件、不改 User-Agent 或浏览器指纹、不改 `navigator.webdriver`、不用代理或换 IP、不解或绕过验证码、不在 headless 下运行、不保存或代填密码、不批量爬取期刊目录、不下载用户没有勾选的文献。若某出版商的规则只能靠上述手段才能工作，就不支持它，走手动路线。

### 7.5 出版商规则

包内数据文件 `adapters/data/publisher_rules.yaml`（随 wheel 打包，`importlib.resources` 读；不在库内，不让用户改——规则错误会触发风控，改规则要发版）：

```yaml
- name: ACS
  hosts: [pubs.acs.org]
  pdf_url_template: "https://pubs.acs.org/doi/pdf/{doi}"
  click_selectors: []
  denied_markers: ["Log in to access", "Purchase PDF"]
  login_markers: ["Log in to access"]
```

首版覆盖 ACS、Wiley、Elsevier（ScienceDirect）、Springer Nature（nature.com、link.springer.com）、RSC、AAAS（science.org）、Cell Press。选择器与标记由执行档按公开页面结构写初版，第 11 节验收时用户在场逐家校准（只校准验收用到的那家即可，其余标"未校准"）。规则未覆盖的主机只尝试 `meta`。

规则解析、`detect_challenge`、`extract_pdf_meta`、`match_rule(host)`、`prepare_profile` 是纯函数，放 `browser.py` 顶层，单测用 `tests/fixtures/browser/*.html`（虚构页面，按真实结构裁剪，不复制出版商页面原文）。驱动 Playwright 的部分不进覆盖率统计（同 04 第 10.3 节对 browser 的豁免）。

## 8. 错误码与审计

- 新错误码 `rate_limited`（HTTP 429）：仅用于"今日机构下载额度已用完时用户仍单独发起一篇"这类整次请求被拒的情形；批量任务里撞额度不抛错（6.5）。ARCHITECTURE 第 7 节错误码表已补。
- 下载审计：`acquire_log` 每次机构请求、每次 OA 下载各一行；`detail` 不含 cookie、令牌、查询串（URL 只记主机与路径）。`acquire status` 显示今日计数。
- job_log 里不出现 cookie、请求头、完整 URL 查询串、页面 HTML。

## 9. 三入口

按 06 第 2 节模式补齐，并加进 `test_interface_parity.py`：

| 服务 | CLI | REST | MCP | 任务 |
|---|---|---|---|---|
| 领域列表与配置 | `discover fields`；配置用 `vocab show/set discovery` | `GET /discovery/fields`；`GET/PUT /vocab/discovery` | `discover_fields`；`vocab_show`（只读） | |
| `plan_discover` | `discover run <领域> [--mode auto\|backfill\|incremental] [--since D] [--query Q …]` | `POST /discovery/plan` | `discover`（`apply=false`） | |
| `run_discover` | 同上加 `--apply` | `POST /discovery/runs`（202） | `discover`（`apply=true`，返回 job_id） | 是 |
| 查新记录 | `discover runs [--field]`、`discover show <run> [--status new] [--category C]` | `GET /discovery/runs`、`GET /discovery/runs/{id}`、`GET /discovery/runs/{id}/hits` | `discover_runs`、`discover_show` | |
| 导出 | `discover export <run>` | `POST /discovery/runs/{id}/export` → `GET /exports/{path}` | `discover_export`（返回路径） | |
| 水位 | `discover watermark [<领域>]`；`discover watermark <领域> --set D --note N [--apply]` | `GET /discovery/watermarks`；`PUT /discovery/watermarks/{field}`（plan/apply） | `discover_watermarks`（只读） | |
| 勾选 / 贴 DOI | `acquire add --run R --key K …`、`acquire add --doi D …` | `POST /wanted`（判别联合：`{from: "hits", run_id, keys}` \| `{from: "dois", dois}`） | `wanted_add` | |
| 清单 | `acquire list [--status S]` | `GET /wanted` | `wanted_list` | |
| 不要 / 复原 | `acquire dismiss <id\|--run R --key K>`、`acquire reset <id>` | `POST /wanted/dismiss`、`POST /wanted/reset` | `wanted_dismiss`、`wanted_reset` | |
| `plan_acquire` | `acquire run [<id> …] [--route oa\|institutional]… [--no-ingest]` | `POST /acquire/plan` | `acquire`（`apply=false`） | |
| `run_acquire` | 同上加 `--apply` | `POST /acquire`（202） | `acquire`（`apply=true`，**只允许 `routes=["oa"]`**） | 是 |
| 状态 | `acquire status` | `GET /acquire/status` | `acquire_status` | |
| 登录窗口 | `acquire login [--url U]` | `POST /acquire/login` | 无 | |
| 清除会话 | `acquire logout [--apply]` | `DELETE /acquire/session` | 无 | |

- **MCP 不能发起机构下载、不能开登录窗口、不能清会话**：机构下载要用户在场看着窗口（验证码、登录），且 PLAN 要求"用户发起、逐篇"。MCP 的 `acquire` 收到含 `institutional` 的 `routes` 报 `invalid_argument`，消息"机构下载请在界面或命令行里由用户发起"。agent 能查新、能勾选、能下 OA。
- CLI `discover run` 前台跑时进度显示"检索式 3/5 · 期刊批 1/1 · 已取 412 条"；完成后打印 summary.txt 的内容与 xlsx 路径。
- REST 的 `POST /discovery/runs`、`POST /acquire` 与其他任务端点一致（06 第 3.3 节）。`POST /acquire/login` 在 serve 进程里打开窗口（窗口出现在运行 serve 的那台机器上，本机场景即用户桌面）。

## 10. 测试

### 10.1 替身与样例

- OpenAlex：回放 `tests/fixtures/http/openalex_works_*.json`，含两页游标分页、`title_and_abstract.search` 与 `type` filter 的参数、`meta.count`、无 DOI 的条目、`paratext` 类型条目、同一 DOI 两个 W id；`/sources` 搜索命中与不命中。全部虚构（DOI 前缀 `10.5555/`）。
- Unpaywall：有 `best_oa_location.url_for_pdf`、无 OA、404 三种回放。
- OA 下载：`httpx.MockTransport` 返回 minipdf 生成的 PDF（文字里含目标 DOI）、HTML 冒充 PDF、超大内容、另一篇文章的 PDF（`mismatch`）。
- 浏览器：`tests/helpers/fake_browser.py` 的 `FakeBrowserSession` 按脚本返回 `BrowserFetch`（ok / login_required / challenge / no_access / not_pdf …）并记录调用时刻；配合注入的时钟与随机源。不 import playwright。
- 纯函数：`tests/fixtures/browser/` 里 Haiku 手写的虚构 HTML：带 `citation_pdf_url` 的落地页、Cloudflare 挑战页、reCAPTCHA iframe 页、"Access through your institution" 页、正常可下载页。
- 小库：`tests/fixtures/library_small/` 补 `vocab/discovery.yaml`（一个虚构领域，类别规则用默认 Ir/Ru 口径）与 `top: true` 的期刊若干。

### 10.2 必须有的测试

- 回归用例同名：`test_classify_category_no_substring_false_positive`（Iron、Irradiation、Irregular、Ruddlesden、Rubber 不中；IrO2、Ir-Ru、RuO2、iridium 命中；Ir 与 Ru 同现 → Ir-Ru-mixed）、`test_doi_normalization_for_candidates`（贴 DOI 列表的前缀、尾标点、URL 编码）、`test_missing_doi_placeholders_single_definition`（discovery 去重只用 textsim 那一份）。
- discovery.yaml：两种 pattern 写法、非法正则、重复领域名、`Unclear` 作类名、确定性写回、`Vocab.save()` 不碰它。
- 时间窗：无水位 → backfill 起点；有水位 → 减 overlap；`since` 覆盖；`queries` 子集不推进水位；失败/取消不推进；水位只增不减；history 追加的结构；迁移来的旧 history 行可读。
- 运行：分批 50 个 source id、分页、`max_results_per_query` 截断警告、类型白名单、同 key 合并 queries、单页网络错误跳过、过半失败任务失败、取消后续跑只做剩下的 (检索式, 批)。
- 去重：表 4.4 每一行至少一例，含顺序优先级（既 dismissed 又在库 → dismissed）、标题阈值边界、`first_seen_run`。
- 导出：xlsx 列与宽度、summary 首行格式与只列 new。
- 清单：勾选各状态的处理、贴 DOI、dismiss/reset、命中行状态联动、`reconcile_wanted` 三种来源（台账 ingested、台账 duplicate、DOI 命中索引）与 `missing_file`。
- 下载：路线选择全部分支（无 DOI、无邮箱、OA、OpenAlex oa_url 兜底、机构关闭、playwright 缺失）；OA not_pdf 转机构；校验 `not_pdf`/`too_large`/`mismatch`/扫描件放行；`add_to_inbox` 子目录与同内容不重复；入库任务只指向本次子目录；LLM 缺失时不起入库。
- 闸门：间隔 + 抖动（注入时钟，断言两次机构调用间隔 ≥ 20 s）、日限额以本地日计且失败也计、每主机每小时、批上限、连续 3 次失败暂停、challenge 与 login_required 立即暂停且 OA 篇目照常、暂停后剩余篇目回 `wanted`。
- 审计：每次机构调用一行 `acquire_log`；`detail` 与 job_log 不含查询串（用带 `?token=SECRET` 的 URL 断言不泄漏）。
- MCP：`acquire` 带 `institutional` 报 `invalid_argument`；没有 `acquire_login` 工具。
- 浏览器纯函数：`detect_challenge` 各样例、`extract_pdf_meta` 相对地址、`match_rule`、`prepare_profile` 只改指定键且保留其他键。
- 静态检查：`adapters/browser.py` 源码里不出现 `stealth`、`webdriver`、`user_agent=`、`proxy`、`headless=True`（一条简单的源码文本测试，防止以后有人加）。
- 层级：`adapters/browser.py` 只 import `base`、`http` 与 core 纯模块（现有层级测试覆盖，确认即可）。

覆盖率：`--cov=papernest.services --cov-fail-under=85` 不降；`adapters/` ≥ 90%（不含 `browser.py` 的 Playwright 驱动部分，用 `# pragma: no cover` 圈定在 `EdgeSession` 类内）。

## 11. ★ 验收（用户在场；真实网络）

前置：第 12 节第 1–5 段完成，全量测试与检查通过；在真实库 `D:\Dev\papernest-library` 上执行前先把 `.papernest/state.db` 复制一份到库外备份。

### 11.1 重跑"PEM 催化剂"查新，覆盖旧结果

1. 用户用 `vocab set discovery`（预览、`--apply`）写入 2.1 节的 PEM催化剂 定义；`journals` 用迁移水位 history 里那 11 本（Science、Nature、Nature Materials、Nature Chemistry、Nature Energy、Nature Catalysis、Nature Nanotechnology、Nature Sustainability、Advanced Materials、JACS、Angewandte Chemie International Edition）的显式列表。`[network] contact_email` 由用户填。
2. `discover run PEM催化剂 --mode backfill --since 2021-01-01`：看 plan（期刊全部解析、每条检索式的数量、预计请求数），再 `--apply`。
3. **覆盖判据（必须全过）**：旧系统两份清单 `exports/PEM催化剂_近5年top journals扩充清单.xlsx` 与 `exports/Ir基酸性电解水催化剂_2025年后新文章候选_top journals.xlsx`（旧库只读，用 openpyxl 读）共 16 个 DOI，**全部**出现在本次命中里：其中已入新库的 9 个状态为 `in_library`，其余 7 个为 `new`（或 `wanted`/`dismissed`，若此前已勾选）。漏掉的逐个查原因（期刊未解析、检索式没覆盖、OpenAlex 缺 DOI），只允许通过改 `discovery.yaml`（检索式、`source_overrides`）补上，不允许在代码里为某篇开特例；改了配置就重跑。
4. **参考指标（记录，不设门槛）**：新库中期刊属这 11 本、年份 ≥ 2021、tags 含该领域标签（验收时由用户指定标签集合）的论文，有多少被本次命中为 `in_library`（召回率）；`new` 的总数与分类分布；架构档抽 20 条 `new` 核对是否切题与分类是否合理；总请求数与耗时。
5. 立即再跑一次 `discover run PEM催化剂`（auto → 增量）：没有 `first_seen_run` 为空的 `new`（或只有极少数，且能解释为两次运行之间 OpenAlex 新收录）；水位 history 多两条，`last_scanned` 为今天。
6. 产出 `exports/discovery/` 下的 xlsx 与 summary，用户过目 summary。

### 11.2 一篇订阅文献端到端下载入库

1. 从 11.1 的 `new` 里，用户挑 1 篇订阅期刊、Unpaywall 显示无 OA 的论文，再挑 1 篇有 OA 的；`acquire add --run R --key …` 进清单。
2. `uv sync --extra acquire`；`config library-set acquire.institutional true --apply`；`acquire status` 显示 Edge 可用。
3. `acquire login`：Edge 窗口打开，用户自己登录学校统一认证。
4. `acquire run <两篇 id>`（预览：一篇 oa、一篇 institutional）→ `--apply`。
5. **通过判据**：两篇都下到 `inbox/acquired-<日期>/`，校验通过；自动起的入库任务把两篇入库（产生审核项则当场裁决）；`acquire list` 中两篇为 `ingested` 且 `citekey` 正确；`acquire_log` 恰好 1 条 institutional、1 条 oa；笔记质量与阶段 5 同等（架构档过目）。
6. **边界抽查**：再挑 1 篇学校未订阅的（用户知道的），`acquire run` 结果为 `failed`（`no_access` 或 `no_pdf_link`），给出 DOI 链接，任务不卡住；用户在窗口里手动点下载可被 `method=user` 接住（若出版商允许）。
7. **合规核对**：`.papernest/browser/profile` 的 Edge 偏好里密码保存为关；库目录与日志中搜索用户的学号（用户自己在终端里搜，不告诉 Claude）无结果；`acquire_log` 无查询串。
8. 验收用到的那家出版商的规则标"已校准"，其余保持"未校准"。

LLM 用量：2 篇入库约 2–4 次调用。报告只在 STATUS 记结论与数字；xlsx、summary、下载的 PDF 都不进 git。

## 12. 切分建议

预计 5 个执行会话 + 1 个验收会话：

1. **数据与配置**：`discovery.yaml` 模型与 load/save、分类器（含回归用例）、`vocab set discovery`；`[discovery]`/`[acquire]` 新键；state 新表与 wanted 新列、`State` 的 wanted/run/hit/log 方法；`WorkMeta` 新字段与 OpenAlex `iter_works`/`count_works` 扩展及回放。（Sonnet）
2. **查新服务**：`services/discovery.py` 全部（时间窗、水位、去重、合并、导出），JobKind `discover`，CLI `discover …`。（Sonnet；回放数据派 Haiku）
3. **清单与 OA 下载**：`services/acquire.py` 清单部分、`reconcile_wanted` 与入库尾部挂钩、`add_to_inbox` 子目录、OA 路线、校验、闸门与暂停（用 `FakeBrowserSession`）、JobKind `acquire`，CLI `acquire …`（除 login/logout）。（Sonnet）
4. **浏览器适配器**：`adapters/browser.py`（纯函数 + `EdgeSession`）、`publisher_rules.yaml` 初版、`acquire login/logout/status`；HTML 样例派 Haiku。执行档在会话末尾**征得用户同意后**做一次手工冒烟：打开登录窗口、用户登录、对一篇用户指定的 DOI 跑 `fetch_pdf`（不入库）。（Sonnet）
5. **REST 与 MCP**：第 9 节全部路由与工具、对照测试。若阶段 7 第五段（07 第 8 节三入口）尚未合并，本段排在它之后，避免同改 `routers/`、`mcp/server.py`、`test_interface_parity.py` 冲突。（Sonnet）
6. **★ 验收**：第 11 节。（Opus 主持、Haiku 跑命令，用户在场）

每段结束按 `CLAUDE.md` 收尾；执行中遇到规格没写清的，按最保守做法继续并记进 STATUS"待架构档决定"。

## 13. 验收后修订（2026-12-07，架构档，用户要求）

★ 验收发现：ACS、Wiley 的登录入口与文章页在 Playwright 启动的 Edge 里卡在 Cloudflare 人机验证（学校 VPN 下也一样）；第 7.4 节禁止的规避手段一律不用。Unpaywall 的 `best_oa_location` 常指向出版商（Wiley `pdfdirect` 对普通 HTTP 客户端返回 403），本次查新 76 篇 OA 里 37 篇如此。本节两项修订优先于第 6、7 节的冲突之处；第 7 节的 `EdgeSession` 保留为**实验性**路线（`institutional` 默认仍为 false），不再作为订阅文献的主路线。

### 13.1 OA 多来源

- `adapters/base.py`：新增 `OaLocation(_Frozen)`：`url: str | None`、`pdf_url: str | None`、`host_type: Literal["publisher","repository"] | None`、`version: str | None`。`OaResult` 加 `locations: list[OaLocation] = []`，原有字段（取自 best）不变。
- `UnpaywallApi.lookup`：`locations` 取自 `oa_locations`，**仓储在前、出版商在后**，组内保持 Unpaywall 原顺序。
- 候选 PDF 地址（按序去重）：各 location 的 `pdf_url` → 查新时 OpenAlex 给的 `oa_url`（若不在前面）。每篇最多试 4 个。
- 规划：有任一候选即走 `oa`；`AcquirePlanItem.oa_url` 为第一个候选，新增 `oa_candidates: int`。
- 执行：逐个下载并按 6.4 校验，**第一个校验通过的即成功**；HTTP 4xx/5xx、`not_pdf`、`mismatch`、`too_large` 都换下一个。每次尝试写一条 `acquire_log`（route `oa`）。全部失败才按原规则处理（可转机构路线时转，否则 `failed`，`failure_reason` 取最后一次的 outcome）。

### 13.2 协助下载（`assist`）：用户自己的浏览器 + 软件接住

用户在自己日常用的浏览器里点下载（已登录、无自动化标记），软件只做三件事：**在用户默认浏览器里打开落地页**、**监视下载目录里新出现的 PDF**、**按 DOI/标题匹配到清单条目并复制进 inbox**。软件不驱动浏览器、不读浏览器的 cookie 与数据、不点击任何东西。

接口（`services/acquire_assist.py`）：

```python
class AssistParams(_Model):
    wanted_ids: list[str] = []          # 空 = 全部 status=wanted 且有 DOI，按 created_at 取前 batch_limit 个
    watch_dir: str | None = None        # 缺省读 [acquire] watch_dir，再缺省 <用户主目录>/Downloads
    tabs: int = 3                       # 同时打开的落地页数，1–10
    timeout_minutes: int = 30           # 1–240
    ingest_after: bool = True

class AssistPlanItem(_Model): wanted_id: str; doi: str; title: str; landing_url: str
class AssistPlan(_Model): items: list[AssistPlanItem]; skipped: list[str]; watch_dir: str; warnings: list[str]
class AssistItemResult(_Model): wanted_id: str; status: Literal["caught", "left"]; file: str | None; inbox_path: str | None
class AssistResult(_Model):
    items: list[AssistItemResult]; caught: int; left: int
    unmatched_files: list[str]          # 目录里出现、但对不上清单任何一篇的 PDF（原样不动）
    ingest_ready: bool; ingest_sources: list[str]; ingest_job_id: str | None = None; ingest_hint: str | None = None

def plan_assist(ctx, params) -> AssistPlan
def run_assist(ctx, params, job) -> AssistResult      # JobKind "acquire_assist"，不可续跑（要用户在场）
```

- **选篇**：同 `run_acquire` 的选篇，`wanted`/`failed` 且有 DOI；无 DOI 的进 `skipped`。开始时占用为 `downloading`，结束时没接住的放回原状态，`attempts` 不加。
- **打开**：`runtime.open_url(url)`（默认实现在 `adapters/desktop.py`：`webbrowser.open(url, new=2)`；测试注入替身）。先开前 `tabs` 篇，两次打开间隔 ≥ 3 秒；每接住一篇再开下一篇。地址用 `https://doi.org/<doi>`。
- **监视**：每 2 秒扫一次 `watch_dir`（不递归）。只看 `*.pdf`；忽略 `.crdownload`、`.part`、`.tmp` 与修改时间早于任务开始 5 秒以上的文件；同一文件大小连续两次不变才处理；处理过的不再看。目录不存在 → `invalid_argument`。
- **匹配**：按 6.4 的口径对**所有未接住的条目**判，**DOI 优先**：首两页文字所含 DOI 恰好命中一篇 → 接住；没有 DOI 命中时才看标题 `partial_ratio ≥ 0.90`，恰好命中一篇 → 接住；命不中或命中多篇 → 记进 `unmatched_files`，不动文件；抽不出字（扫描件）→ 同样记 unmatched，提示"请用 inbox add 手动放入"。大小超过 `max_pdf_mb` 的忽略并记 warning。
- **接住**：读字节 → `add_to_inbox(subdir="acquired-<YYYYMMDD>", 6.3 文件名)`（复制；**下载目录里的原文件不删**，它在库外，属于用户）→ 条目 `downloaded`，写 `inbox_path`、`sha256` → 写一条 `acquire_log`（route `assist`、method `user`、host 取 `doi.org` 跳转前的 `doi.org`、outcome `ok`、bytes）。`assist` 不计入机构日限额与主机限额（那些只按 route `institutional` 计）。
- **结束**：全部接住、超时或取消（取消视为正常结束，已接住的保留）。入库同 `run_acquire`：服务层只给 `ingest_ready`/`ingest_sources`；CLI 前台接着入库，REST 由入口层包装提交并回填 `ingest_job_id`（复用 `interfaces/shared.py` 的做法）。
- **进度**：`job.progress(done=接住数, total=篇数, message="已接住 2/4，等你在浏览器里点下载…")`；每接住一篇 `job.log` 一行。

配置（DATA_MODEL `[acquire]`）：新增 `watch_dir = ""`（空 = 系统登记的下载文件夹；Windows 读已知文件夹设置，读不到用 `~/Downloads`）。实现补充（2026-12-07 接受）：`AssistResult` 另有 `warnings`、`watch_dir`，`unmatched_files` 与 `file` 只存文件名；`AcquireStatus` 另有 `watch_dir`、`watch_dir_exists`；预览时目录不存在只给 warning，运行时才报 `invalid_argument`。`acquire_log.route` 取值加 `assist`。

三入口：

| 服务 | CLI | REST | MCP | 任务 |
|---|---|---|---|---|
| `plan_assist` | `acquire assist [<id> …] [--watch-dir D] [--tabs N] [--timeout M] [--no-ingest]` | `POST /acquire/assist/plan` | 无 | |
| `run_assist` | 同上加 `--apply`（前台，Ctrl-C 结束并保留已接住的） | `POST /acquire/assist`（202） | 无 | 是 |

MCP 不提供：要用户在场点下载。`acquire run` 的 plan 里 `manual` 条目的 reason 改为"无开放获取：运行 `acquire assist` 在你的浏览器里下载"；`acquire status` 增加一行 `watch_dir` 及其是否存在。

测试（虚构数据，不触网、不开浏览器）：替身 `open_url` 记录打开顺序与节奏；测试在注入的 sleep 钩子里往临时目录写 `minipdf` 生成的 PDF：按 DOI 接住、按标题接住、对不上的进 unmatched 且原文件不动、`.crdownload` 与旧文件被忽略、大小未稳定不处理、超时后未接住的回到 `wanted` 且 `attempts` 不变、`tabs` 滑动窗口、`acquire_log` route=assist 不影响机构日计数、`ingest_ready`。OA：仓储排在出版商前；第一个 403、第二个成功；四个都失败时 `failure_reason` 为最后一个 outcome；每次尝试一条 log。REST/对照测试补行。

### 13.3 验收补验（替代 11.2 第 2–5 步的机构部分）

1. `acquire run`（OA）对清单里 OA 链接在 Wiley 的一篇：应由仓储副本下到（若该篇确无仓储副本，换一篇有 PMC 副本的）。
2. `acquire assist --apply` 对 2 篇订阅文献：用户默认浏览器打开两页，用户各点一次下载；两篇被接住进 `inbox/acquired-<日期>/`，自动入库，`acquire list` 为 `ingested`，`acquire_log` 两条 route=assist。
3. 下载目录里放一个无关 PDF：进 `unmatched_files`，原文件不动。

**结果**（2026-12-07）：第 2、3 项通过，阶段 8 完成；第 1 项见 STATUS"阶段 8 补验与 8b 规格"。后续自动化见 `08b-extension.md`。
