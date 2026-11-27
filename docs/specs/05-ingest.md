# 阶段 5 规格：入库流水线

执行档位：Sonnet（测试样例由 Haiku 子代理生成；第 11 节的质量对比由 Haiku 跑、Opus 验收）。
前置阅读：`docs/ARCHITECTURE.md` 第 2、6 节；`docs/DATA_MODEL.md` 第 1、3、4、8 节；`docs/specs/04-adapters.md` 第 2、7 节；`docs/LEGACY_MAP.md` 1.1 中 `batch_ingest`、`ingest_from_meta`、`match_orphan_si`、`reconcile_state` 四行，1.2 "入库"行，R01–R05、R07、R08、R10、R14、R17、R18、R22、R34、R38，P01、P04，以及第 5 节归属 `services.ingest`、`services.si_pairing`、`services.dedupe`、`services.review` 的回归用例。

目标：把一个或多个来源文件夹（默认库的 `inbox/`）里的 PDF 变成库里的文献：抽文字 → LLM 抽取与写笔记 → Crossref 核实 → 三层查重 → 生成 citekey → SI 配对 → 原子落盘。有把握的自动完成，存疑的进审核队列，任务可在后台跑、可取消、可续跑。完成后不需要 Claude Code 在场即可入库。

本阶段只做服务层与 CLI；REST 与 MCP 在阶段 6。

## 0. 开工前修补（阶段 4 验收裁决，第一段最先做，单独一个提交）

1. `services/enrich.py`：`SkipReason` 增加 `changed`，`apply_enrich` 发现笔记在预览后被修改时用它（原先借用 `note_invalid`）。补一条测试。
2. `tests/unit/test_layering.py`：`prompts` 不得 import `core.library`、`core.index`、`core.state`、`core.vocab`（ARCHITECTURE 第 2 节已改）。
3. 其余阶段 4 遗留（待决定 49、51–56）保持现状，不改代码。

## 0.1 本阶段补充约定（架构档，2026-11-26）

- **抽取缓存接口**（`core/state.py`）：
  ```python
  State.extract_cache_get(sha256, prompt_version, model) -> dict | None
  State.extract_cache_put(sha256, prompt_version, model, result: dict) -> None   # 同键覆盖
  ```
  `model` 取库配置里该档位的模型名：入库抽取用 `llm.model_summarize`，孤儿 SI 识别用 `llm.model_extract`。不给 `LLMClient` 协议加方法。缓存只存校验通过的结果（`model_dump(mode="json")`）。
- **prompt 模块的形态**：只依赖 `core`（`models`、`textsim`），不 import `Vocab`、`Library`。由服务层把数据传进去：
  ```python
  # prompts/ingest_extract.py
  PROMPT_VERSION: str
  def render_system(tags: list[tuple[str, str]], profile: str | None,
                    sections: list[SectionCfg], language: str) -> str
  def render_user(text: str, total_chars: int) -> str      # text 已截断；total_chars 是原长，用于"前 N 字符"说明
  class IngestExtraction(BaseModel): ...                  # 4.3；小节 id 集合通过 model_validate(context=...) 传入
  ```
  `si_identify.py` 同形：`render_system()`、`render_user(first_page_text)`、`SiIdentification`。若需要在 `complete_json` 的修复重试中保持小节 id 校验，可在服务层用 `pydantic.create_model` 动态派生带校验器的子类，二者选其一，在 STATUS 里记下。
- **台账释放**：`ledger_release(sha256, job_id)` 仅在该行仍是 `in_progress` 且 `detail == job_id` 时**删除该行**，不恢复旧行（可被占用的旧值 `error`/`skipped`/无记录/失效占用，释放后都等价于"待处理"）。3.4 的"保存旧行以便恢复"作废；第 3.3 节第 13 步同理。
- **SI 的台账行**：`outcome=ingested`、`citekey` = 主文献 citekey、`detail="si_of"`。
- **并行段与 SQLite**：`State`、`Index` 的连接已带锁、`check_same_thread=False`，并行段线程可直接共用任务自己的 `ServiceContext`；并行段只读索引、只写台账与缓存，**不写库文件**。
- **CLI 位置**：`ingest`、`inbox`、`review`、`job` 四组命令放新文件 `interfaces/cli/ingest.py`，由 `main.py` 注册；不往 `commands.py`、`online.py` 里加。
- **`ingest --apply` 无密钥**：`ServiceContext.open(adapters="online")` 在没有密钥时 `llm` 为 None；`run_ingest` 开头 `require_llm()`，在任何占用之前就以 `credentials_missing` 失败（不写台账）。

## 1. 模块总览

| 模块 | 内容 |
|---|---|
| `services/jobs.py` | 阶段 4 的 `JobHandle` 协议之上，加后台执行器、任务注册、续跑与中断恢复 |
| `services/ingest.py` | 扫描与预览（`plan_ingest`）、执行（`run_ingest` 任务）、单篇落盘、inbox 上传 |
| `services/dedupe.py` | 三层查重（R01） |
| `services/si_pairing.py` | 文件名配对（R02）、孤儿 SI 内容识别（P04）、绑定 SI 到已有文献 |
| `services/review.py` | 审核队列的列出、查看、裁决 |
| `prompts/ingest_extract.py` | P01：system 模板、user 模板、返回模型 |
| `prompts/si_identify.py` | P04 |
| `core/state.py` | 补齐 `job_*`、`extract_cache_*`、台账占用接口 |
| `core/library.py` | 补 `commit_files`、`known_citekeys` |

## 2. 任务框架（services/jobs.py）

### 2.1 state 接口

```python
class JobRecord(BaseModel):          # 放 state.py
    id: str; kind: str; params: dict; status: JobStatus
    progress_done: int; progress_total: int; message: str
    result: dict | None; error: dict | None
    created_at: str; started_at: str | None; finished_at: str | None; heartbeat_at: str | None

State.job_create(kind, params) -> JobRecord            # status=queued，id 为 uuid4 hex
State.job_get(id) -> JobRecord | None
State.job_list(*, status=None, kind=None, limit=50) -> list[JobRecord]   # created_at 倒序
State.job_update(id, **fields) -> None                 # 只允许表中列；非法状态转换抛 INVALID_ARGUMENT
State.job_log(id, text) -> None                        # seq 自增
State.job_logs(id, after_seq=0) -> list[JobLogLine]
State.job_heartbeat(id) -> None
State.mark_stale_jobs_interrupted(stale_after=timedelta(seconds=60)) -> list[str]
```

状态转换：`queued → running → succeeded | failed | cancelled`；`queued | running → interrupted`（只由 `mark_stale_jobs_interrupted`）。终态不可再变。

### 2.2 执行器

```python
@dataclass(frozen=True)
class JobKind:
    name: str
    params_model: type[BaseModel]
    fn: Callable[[ServiceContext, BaseModel, JobHandle], BaseModel]   # 返回结果模型
    resumable: bool

def register(kind: JobKind) -> None
def get_kind(name) -> JobKind

class JobRunner:                                    # API 进程里一个实例（阶段 6 使用）
    def __init__(self, ctx_factory: Callable[[], ServiceContext], max_workers: int = 2)
    def submit(self, kind: str, params: dict) -> str                   # 校验 params 后入队
    def cancel(self, job_id: str) -> None                              # 设置取消标志；排队中的直接 cancelled
    def resume(self, job_id: str) -> str                               # 仅 interrupted/failed/cancelled 且 resumable；新建任务，params 复制并加 resumed_from
    def shutdown(self, wait: bool) -> None

def run_foreground(ctx, kind: str, params: dict, *, console: bool) -> JobRecord   # CLI 用
```

- 每个任务在执行线程里用 `ctx_factory()` 打开**自己的** `ServiceContext`（独立的 SQLite 连接），结束时关闭。
- `JobHandle` 的 state 实现：`progress` 合并写入（同一任务两次写 state 至少间隔 0.5 s，最后一次一定写）；后台线程每 10 s `job_heartbeat`；`check_cancelled` 读内存标志，已取消抛 `PaperNestError(CANCELLED)`。
- 任务函数抛 `CANCELLED` → `cancelled`；抛其他 `PaperNestError` → `failed`，`error` 存 `{code, message, details}`；其他异常 → `failed`，`code=internal`，日志写 traceback（不含密钥：`details` 与日志都经 4.6 的清洗）。正常返回 → `succeeded`，`result` 存结果模型的 JSON。
- `JobRunner` 构造时调 `mark_stale_jobs_interrupted()`。CLI 的 `run_foreground` 也调一次。
- `run_foreground`：建任务行、在当前线程执行，进度打到 stderr（`--json` 时静默），Ctrl+C → 取消标志 → 任务在下一个 `check_cancelled` 处退出，状态 `cancelled`，退出码 130。

## 3. 入库流程

### 3.1 参数与结果

```python
class IngestParams(BaseModel):
    sources: list[Path] = []  # 空 = 库的 inbox/
    recursive: bool = True
    limit: int | None = None  # 本次最多处理多少篇主文献（不含 SI）
    skip_non_journal: bool | None = None  # None = 读配置


class IngestReport(BaseModel):
    ingested: list[IngestedItem]  # citekey、源文件名、SI 列表、警告
    duplicates: list[DuplicateItem]  # 源文件名、命中的 citekey、命中层（doi_local|doi|title）
    review: list[str]  # 新建的审核条目 id
    skipped: list[SkippedItem]  # 已处理过、已排除、被占用
    errors: list[ErrorItem]  # 源文件名、code、message
    llm_calls: int
```

### 3.2 扫描与预览（不调 LLM、不触网、不写库）

`plan_ingest(ctx, params) -> IngestPlan`：

1. **收集文件**：遍历来源，候选扩展名 `{.pdf, .docx, .doc}`（不区分大小写）。跳过：
   - 名字在 `ingest.exclude_folder_names` 里的文件夹（整棵子树，不区分大小写）；
   - 库根目录下除 `inbox/` 以外的任何位置（来源与库重叠时防止把库自己的 `papers/` 再入一遍）；
   - 以 `.` 或 `~$` 开头的文件、零字节文件。
2. **按文件夹分组并做文件名配对**（第 5.1 节）：得到每个文件夹的主文献、已强配对的 SI、弱信号、未配对的 SI 候选。
3. **算 sha256 并查台账**：`ingested`、`duplicate`、`excluded` → "已处理"；`pending_review` → "等待审核"；`in_progress` 且占用任务仍在运行 → "被占用"；`error`、`skipped`、无记录、占用已失效的 `in_progress` → "待处理"。SI 文件也查台账（已作为某篇的 SI 入库的不再处理）。
4. `limit` 只截取"待处理"的主文献（按路径排序），它们强配对的 SI 跟随。

`IngestPlan` 列出每个文件的分类与原因，并给出 `llm_calls_estimate` = 待处理主文献数 + 未配对 SI 候选数（R10：量大先告知）。CLI 不带 `--apply` 时就输出这份预览。

### 3.3 执行：`run_ingest`（任务种类 `ingest`，`resumable=True`）

先重新做一遍 3.2（预览之后文件可能变了）。然后分两段：

**并行段**（线程池，大小 = `llm.max_concurrency`）——每篇主文献：

1. **占用**：`ledger_claim(sha256, original_name, job_id)` 原子地写 `in_progress`；已被有效占用 → 记 `skipped`（被占用），跳过。
2. **抽文字**：`pdf_text.extract(path)`（完整文字，不截断）。打不开 → 台账 `error`；`is_scanned` → 审核 `needs_ocr`，台账 `pending_review`，结束本篇。
3. **本地 DOI 预查**（零 LLM 成本）：对**第 1 页**文字 `find_dois`，逐个 `index.find_by_doi`；命中某篇 X 时，再看 X 的标题与第 1 页文字的 `rapidfuzz.fuzz.partial_ratio(normalize_title(X.title), normalize_title(第1页)) ≥ 90`——两者都满足才判"重复（doi_local）"，跳过 LLM。只命中 DOI 不命中标题的继续往下走（第 1 页常引用别人的 DOI）。
4. **LLM 抽取**（第 4 节）：先查 `extract_cache(sha256, PROMPT_VERSION, model)`，命中即用；否则调 `llm.complete_json("summarize", …)`，成功后写缓存。`LLMOutputError`、`EXTERNAL_SERVICE`、`CREDENTIALS_*` → 台账 `error`（`detail` 写错误码），本篇结束；`CREDENTIALS_*` 还会让整个任务以 `failed` 结束（后续每篇都会同样失败，没必要继续花时间）。
5. **非期刊**：`is_journal_article=false` 且 `skip_non_journal` → 审核 `non_journal`，台账 `pending_review`，结束本篇（回归用例 `test_ingest_from_meta_checks_non_journal_and_missing_year`）。
6. **Crossref 核实**（第 6 节）得到 `Resolved`（最终元数据 + 警告 + 是否需要审核）。

**串行段**（持 `library.write_lock()`，逐篇）：

7. `index.sync()`（只同步变化的文件，代价很小），确保同一批先落盘的文献对后面可见。
8. **查重**（第 7 节）：重复 → 台账 `duplicate`（`citekey` 记命中的那篇），来源清理（第 9 节）；存疑 → 审核 `duplicate` 或 `doi_unverified`。
9. **元数据缺失**：年份或期刊为空 → 审核 `metadata_missing`（不生成 `unknown-` citekey；用户在审核里可以填值或明确接受 `unknown`）。
10. **citekey**（第 8 节）；期刊缩写冲突 → 审核 `metadata_missing`（`reason=abbr_conflict`）。
11. **组装笔记**（第 4.4 节）与**落盘**（第 9 节）：主文件、SI、`text/`、笔记一次提交。成功 → 台账 `ingested`（主文献与每个 SI 的 sha256 各一行，SI 行的 `detail` 为 `si_of`），来源清理。

所有主文献处理完后：

12. **孤儿 SI**（第 5.2 节）：本批未配对的 SI 候选逐个内容识别，自动绑定或进审核。
13. 每处理完一个文件 `job.progress(done, total, 文件名)`；每篇之间 `check_cancelled()`。取消时，已经在并行段拿到结果但未落盘的条目释放占用（台账删除 `in_progress` 行），不丢已缓存的 LLM 结果。

**任何一篇出错都不中断批次**（除第 4 步的密钥错误）；台账 `error` 的文件下次运行会重试，而 LLM 结果已在缓存里，不重复花钱。

### 3.4 台账占用接口（core/state.py）

```python
State.ledger_claim(sha256, original_name, job_id) -> bool
    # 事务内：无记录、或 outcome ∈ {error, skipped}、或 in_progress 但 detail 指向的任务不在 running/queued
    #        或其 heartbeat 超过 60 s → 写 in_progress（detail=job_id），返回 True
    # 否则返回 False
State.ledger_release(sha256, job_id) -> None    # 仅当仍由该 job 占用时删除该行（见第 0.1 节）
```

两个进程同时入库同一文件，只有一个拿到占用（回归用例 `test_concurrent_writes_no_lost_update` 的入库部分：两个任务同时各入库一篇，两篇都在；同时入库同一篇，LLM 只调一次）。

## 4. LLM 抽取（prompts/ingest_extract.py，P01）

### 4.1 输入

- 全文：`PdfText.text()` 截到 `llm.max_fulltext_chars`；截断时在 user 消息开头注明"以下为全文的前 N 字符，后面的内容未提供"（R22：缺的部分要如实说明）。
- 注入 system 的上下文：标签词表（`name` 与 `description`，不含别名）；`profile.md` 全文，缺失或空白时写"未配置课题背景"；正文小节列表（来自 `[note].sections` 的 `id` 与 `heading`，顺序即输出顺序）；笔记语言（`[note].language`，本阶段只支持 `zh`，其他值抛 `NOT_SUPPORTED`）。
- `PROMPT_VERSION = "ingest_extract/1"`，prompt 文字改动必须递增（缓存键的一部分）。

### 4.2 prompt 必须包含的约束

由执行档用自己的话写成中文 system prompt（不照抄旧 prompt），**至少**覆盖下列各条；阶段验收时架构档审读：

1. 只输出一个 JSON 对象，不要解释、不要代码围栏。
2. 只根据给定文字判断，不用文字之外的知识补全；信息不足就明说。
3. 元数据缺失填 `null`，**绝不编造 DOI 或年份**。
4. `is_journal_article` 的判定标准（R08 全文列出的各类非期刊材料；研究论文与综述都算期刊论文；判 false 时其余字段能填多少填多少）。
5. `tags` 1–4 个，优先从词表里选，确实都不合适才新增 1 个；不为凑数硬塞。`keywords` 5–10 个，英文为主，避免近义词并存（R14）。
6. `characterization` 遵守 R07：缩写大写、前缀写 `in situ`/`operando`/`ex situ` 加单个空格、只列文中明确点名的技术、纯计算论文为 `[]`。
7. `condensed_title`：3–6 个英文词，连字符连接，元素符号与领域缩写保持规范大小写，其余首字母大写（R03）。`journal_abbr`：无空格无句点，业界惯用全大写的保持全大写，其余驼峰式；**不要**给出 `ACIE` 这类非规范缩写（仅作为词表里没有该期刊时的建议值）。
8. 正文各节：中文为主，术语、化学式、参数保留英文原写法（R34）；计算类方法要点必须写泛函、+U、k 点/ENCUT、模型尺寸，实验类必须写表征手段、关键条件、样品体系；具体数值只写文中明确出现的，没有就写"原文未提供该数值，建议查全文/SI"（R14）；"与我课题的关联"基于给定课题背景，关联度低就如实说，未配置课题背景要如实说；"质疑与局限""值得追的参考文献"读不到相应内容时使用 R22 的两句占位话。
9. 小节的键必须恰好是给定的 `id` 集合。

### 4.3 返回模型

```python
class IngestExtraction(BaseModel):  # extra="forbid"
    is_journal_article: bool
    title: str | None
    authors: list[str]  # "名 姓"，原文顺序
    year: int | None
    journal: str | None
    doi: str | None
    journal_abbr: str | None
    condensed_title: str | None
    type: Literal["computational", "experimental", "combined", "review"] | None
    tags: list[str]
    keywords: list[str]
    methods: str
    characterization: list[str]
    system: str
    sections: dict[str, str]
```

校验器（失败即触发阶段 4 的修复重试）：

- 字符串字段去首尾空白；`textsim.is_missing_title` / `is_missing_doi` 命中的值改为 None（模型偶尔仍会写 `unknown`、`N/A`）；`doi` 经 `normalize_doi`，不合法的置 None 并在结果里留警告（不判失败）。
- `is_journal_article=true` 时：`title`、`condensed_title` 非空；`tags` 1–4；`keywords` 5–10；`sections` 的键集合**恰好**等于配置的 id 集合且每节非空白。
- `is_journal_article=false` 时不检查数量与小节（这些条目只进审核）。
- `sections` 的键集合不对 → 校验错误要列出缺哪些、多哪些（回归用例 `test_regenerate_rejects_incomplete_llm_output` 的原则在入库同样适用）。

### 4.4 组装 `Note`

| 字段 | 来源 |
|---|---|
| `title` `authors` `year` `journal` `doi` `volume` `issue` `pages` | 第 6 节的 `Resolved` |
| `entry_type` | `article` |
| `type` `methods` `system` `keywords` | 抽取结果（keywords 保序去重） |
| `tags` | 逐个 `vocab.normalize_tag`；不在表内的保留原文，并 `vocab.add_tag(name, unreviewed=True)`（第 8.2 节统一保存词表） |
| `characterization` / `characterization_unmapped` | 逐个 `vocab.normalize_characterization`：在表内的规范名进前者，不在表内的原文进后者（不加任何前缀；回归用例 `test_unmapped_prefix_not_in_frontmatter`） |
| `status` | `skimmed`（AI 生成、未经人工验证，R14） |
| `rating` | null |
| `related` | `[]` |
| `si_files` | 第 9 节落盘的 SI 文件名 |
| `added` | 落盘时刻，本地时间，秒精度 |
| 正文 | 按配置顺序，`Section(id, heading, content)` |

## 5. SI 配对（services/si_pairing.py）

### 5.1 文件名配对（纯函数，R02）

```python
def classify_folder(files: list[Path], cfg: IngestCfg) -> FolderPairing
class FolderPairing(BaseModel):
    mains: list[Path]
    pairs: dict[Path, list[Path]]        # 主文献 → 强配对的 SI（按文件名排序）
    weak: dict[Path, Path]               # 主文献 → 弱信号 SI（只报告）
    unpaired_si: list[Path]
```

- SI 候选：`.docx`/`.doc` 一律算；`.pdf` 文件名（`textsim.normalize_filename` 之前的 token 切分）含 SI 标记词或匹配 `mmc\d+`、`moesm\d+` 的算。SI 标记词与正则用 `core.textsim` 里已有的唯一定义。
- 强配对：SI 去标记词后的归一化名与某主文献归一化名**两边**都 ≥ `si_filename_min_chars`、都非纯数字，且 `textsim` 相似度 ≥ `si_filename_threshold`；一个 SI 只配给相似度最高的那个主文献。
- 弱信号：文件夹里恰好 2 个文件、1 主 1 SI、未强配对 → `weak`。**不自动绑定**（R02），进审核 `si_pairing`。
- 其余 SI → `unpaired_si`，走 5.2。
- 配对只在同一文件夹内。

### 5.2 孤儿 SI 内容识别（P04）

```python
def identify_orphan(ctx, path: Path, job_id: str | None) -> OrphanMatch
class OrphanMatch(BaseModel):
    is_si: bool; candidate_title: str; confidence: Literal["high", "medium", "low"]
    best: tuple[str, float] | None      # (citekey, 相似度)
    alternatives: list[tuple[str, float]]   # 次优的至多 4 个，≥ 0.55
```

- 取首页文字（`max_pages=1, max_chars=3000`）；`.doc` 不支持 → 直接审核 `si_pairing`（`reason=unsupported_format`）。
- `prompts/si_identify.py`（`PROMPT_VERSION = "si_identify/1"`，抽取档，结果同样进 `extract_cache`）：只输出 JSON；识别不到所属主论文就 `candidate_title=""`，不编造。
- 用 `candidate_title` 与 `index.all_titles()` 求相似度：
  - ≥ `si_orphan_auto_threshold`（0.85）且 `is_si` → 自动绑定（5.3），台账 `ingested`，`detail=si_of`；
  - ≥ `si_orphan_report_threshold`（0.55）→ 审核 `si_pairing`，附候选；
  - 其余（含 `is_si=false`、识别不到）→ 审核 `si_pairing`（`reason=no_match` 或 `not_si`），保留源文件。主论文尚未入库属预期，审核里可"稍后重试"。

### 5.3 绑定 SI 到已有文献

```python
def plan_bind(ctx, citekey: str, si_paths: list[Path]) -> BindPlan     # 目标文件名列表
def apply_bind(ctx, plan: BindPlan) -> list[str]
```

- 命名：一篇文献的 SI 依次为 `<ck>_SI.<ext>`、`<ck>_SI2.<ext>`、`<ck>_SI3.<ext>` …，序号接着该文献已有 SI 的最大序号，**与扩展名无关**；扩展名一律小写（回归用例 `test_si_extension_case_normalized`、`test_multiple_si_same_extension_no_overwrite`）。
- 在写锁内：经 `commit_files` 复制 SI，再改写笔记的 `si_files`（追加，保序去重）。目标文件已存在 → `FILE_EXISTS`，不覆盖。

## 6. Crossref 核实（services/ingest.py 内部）

输入：抽取结果。输出：

```python
class Resolved(BaseModel):
    title: str
    authors: list[str]
    year: int | None
    journal: str | None
    doi: str | None
    volume: str | None
    issue: str | None
    pages: str | None
    source: Literal["crossref_doi", "crossref_title", "llm"]
    doi_status: Literal["verified", "unverified", "conflict", "none"]
    warnings: list[str]
    crossref_doi_title: str | None  # 用于 doi_unverified 的审核展示
```

1. 抽取有 DOI → `by_doi`。返回且 `work_type == journal-article` 且其标题与抽取标题相似度 ≥ `crossref_title_threshold` → 采信，`source=crossref_doi`，`doi_status=verified`。
2. 抽取有 DOI 但第 1 步未采信（查无、类型不符、标题不符）→ 再 `search_title`：
   - 命中且命中的 DOI 与抽取 DOI 相同 → 同 1；
   - 命中但 DOI 不同 → `doi_status=conflict`（抽到的 DOI 可能张冠李戴，R01）→ 串行段进审核 `doi_unverified`，两个 DOI 与各自的 Crossref 标题都放进 payload；
   - 未命中 → 保留抽取元数据，`doi_status=unverified`，记警告（**不**进审核：很多综述、学位论文本就查不到，R12）。
3. 抽取无 DOI → `search_title`：命中 → `source=crossref_title`、`verified`；未命中 → `source=llm`、`doi_status=none`。
4. 采信 Crossref 时覆盖 `doi`、`title`、`journal`、`year`、`authors`（`AuthorName.display()`）、`volume`、`issue`、`pages`（R04：Crossref 是 citekey 三要素的权威来源）；LLM 只负责其他字段。
5. Crossref 调用抛 `EXTERNAL_SERVICE` → 按"未命中"处理，警告"Crossref 不可用，元数据未核实"，`doi_status=unverified`（有 DOI）或 `none`。不打断批次。

## 7. 查重（services/dedupe.py，R01）

```python
class DedupeResult(BaseModel):
    verdict: Literal["new", "duplicate", "suspect"]
    layer: Literal["doi", "title"] | None
    match: str | None                       # 命中的 citekey
    similarity: float | None
    reason: str

def check(ctx, *, doi: str | None, title: str, exclude: Collection[str] = ()) -> DedupeResult
```

- 层一：`doi` 非空（`normalize_doi` 后）且 `index.find_by_doi` 命中 → `duplicate`。
- 层二：`title` 非占位值时，在 `index.all_titles()` 里找相似度 ≥ `title_duplicate_threshold` 的最高者（`textsim`；用 `rapidfuzz.process.extractOne` + `score_cutoff`）。命中且（任一方无 DOI，或两边 DOI 相同）→ `duplicate`。
- 层三：标题命中但两边 DOI 都有效且不同 → **独立核实两边**（R01）：分别 `crossref.by_doi`，若两个 DOI 都查得到、各自的 Crossref 标题与各自的笔记/抽取标题相似度都 ≥ `crossref_title_threshold`，说明确实是两篇标题相近的不同文献 → `new`，加警告"与 X 标题相似但 DOI 不同，已核实为不同文献"；否则 → `suspect`，进审核 `duplicate`，payload 带两边的 DOI、标题与 Crossref 核实结果。Crossref 不可用 → `suspect`。
- 标题与 DOI 的缺失占位值不参与比较（R05，回归用例 `test_missing_doi_placeholders_single_definition` 的消费方部分）。
- `exclude`：审核裁决"作为新文献入库"时排除指定的 citekey。

## 8. citekey 与词表

### 8.1 生成

1. 期刊缩写：`vocab.journal_abbr(journal)`。
2. 词表里没有该期刊：用抽取的 `journal_abbr`（清洗为 `[A-Za-z0-9]+`）调 `vocab.add_journal(journal, abbr, unreviewed=True)`（DATA_MODEL 第 4 节）。`VOCAB_CONFLICT`（缩写已被别的期刊占用）或抽取没给缩写 → 审核 `metadata_missing`，`reason=abbr_conflict`/`abbr_missing`，不让两个期刊共用缩写，也不临时编一个（回归用例 `test_journal_abbr_canonical_mapping` 的服务部分）。
3. 提炼标题：抽取的 `condensed_title` 按 `core.citekey` 的规则清洗，**不重新改大小写**（LLM 已按规则给出大小写；`condense_words` + `DEFAULT_PRESERVE` 只用于审核裁决里用户没给提炼标题、需从标题自动生成的情况）。清洗后为空 → 从 `title` 取前 5 个实词用 `condense_words` 生成。
4. `citekey.build(year, abbr, condensed)` → `citekey.uniquify(base, known)`，`known` = `library.known_citekeys()` ∪ 台账里出现过的全部 citekey（大小写不敏感，回归用例 `test_citekey_collision_case_insensitive`）。

`Library.known_citekeys() -> set[str]`（新增于 core）：`notes/*.md` 的文件名、`papers/` 文件名去掉扩展名与 `_SI\d*` 后缀、`text/*.txt` 的文件名、`.papernest/trash/*/notes/*.md` 的文件名。

### 8.2 词表保存

串行段里对 `Vocab` 的修改（新 tag、新期刊）在该篇落盘成功后 `vocab.save()`（仍在写锁内）。落盘失败时不保存本篇引入的词表改动（先在副本上改，成功后替换）。新增项一律 `unreviewed: true`，由 doctor 的 `unreviewed_vocab` 提示用户确认。

## 9. 落盘与来源清理

### 9.1 core：`Library.commit_files`

```python
def commit_files(self, items: list[tuple[Path, bytes | Path]], operation: str) -> None
```

- 目标必须在库内、且**不存在**（入库只新建文件；存在则 `FILE_EXISTS`，什么都不写）。源为 `Path` 时流式复制。
- 先把全部内容写到各目标同目录的 `.<name>.tmp` 并 fsync；全部成功后按给定顺序逐个 `os.replace`。
- 写临时文件阶段失败 → 删除已写的临时文件（临时文件不是库内容，可直接删），抛原错误。替换阶段失败 → 已替换到位的目标移入回收区（`operation` 为 `<operation>-rollback`），再抛原错误。
- 调用方必须已持有 `write_lock`（方法内断言）。

### 9.2 一篇文献的提交

顺序：`papers/<ck>.<ext小写>` → 各 SI → `text/<ck>.txt`（完整抽取文字，LF）→ `notes/<ck>.md`（`dump_note` 的字节）。笔记最后落盘：任何时刻只要笔记存在，这篇的其他文件一定已经齐全。复制后校验目标 sha256 与来源一致，不一致按失败回滚。

回归用例 `test_ingest_is_atomic_on_failure`：分别在复制 PDF、写 text、写笔记时注入异常，断言库内没有任何该 citekey 的文件残留（回收区里允许有回滚件）、台账为 `error`、索引里没有它。

### 9.3 来源清理（R17、R18）

- **只清理库 `inbox/` 内的来源文件**：成功入库的主文献与 SI、判定为重复的文件 → `library.trash([...], "ingest-inbox")`（回归用例 `test_inbox_clear_goes_to_trash_with_confirmation` 的入库部分：不硬删）。清理后若子文件夹为空则删除空文件夹（空目录不是数据）。
- **库外来源一律只读**：不移动、不删除、不改名、不改 mtime。测试：对外部来源目录做"文件列表 + 大小 + mtime"快照，入库前后一致。
- 进审核、出错、跳过的文件原样保留。

### 9.4 上传到 inbox

```python
def add_to_inbox(ctx, filename: str, data: bytes) -> Path
```

供阶段 6 的 API 拖拽上传使用，本阶段实现并测试（回归用例 `test_upload_filename_sanitized_and_no_overwrite` 的入库部分）：

- 文件名只取最后一段（去掉任何路径分隔符与 `..`），去控制字符与 Windows 保留字符 `<>:"/\|?*`，去首尾空格与点，保留原扩展名（小写）；为空或是 Windows 保留名（`CON`、`NUL`、`COM1` …）时改为 `upload-<sha256 前 8 位>`。
- sha256 与 inbox 里已有文件相同 → 返回已有路径，不重复写；同名不同内容 → 加 ` (2)`、` (3)`。
- 经 `atomic_write` 写入 `inbox/`。

## 10. 审核（services/review.py）

### 10.1 payload

所有 kind 共有：`source: {path, sha256, original_name}`、`job_id`、`extract_ref: {sha256, prompt_version, model} | None`、`resolved: Resolved | None`、`si: list[{path, sha256}]`、`message`（给人看的一句话中文说明）。各 kind 另加：

| kind | 附加字段 | 可选裁决（`action`） |
|---|---|---|
| `duplicate` | `match`、`similarity`、两边 DOI 与 Crossref 核实结果 | `skip`（确认重复）、`ingest`（作为新文献入库） |
| `doi_unverified` | 抽取 DOI、Crossref 按标题找到的 DOI、两者的 Crossref 标题 | `use_doi`（带 `doi`）、`no_doi`、`skip` |
| `si_pairing` | `reason`（`weak`/`ambiguous`/`no_match`/`not_si`/`unsupported_format`）、候选 `[(citekey, 相似度)]` | `bind`（带 `citekey`）、`ingest_as_paper`、`retry`（重新识别，适合主论文已入库后）、`skip` |
| `metadata_missing` | `reason`（`year`/`journal`/`abbr_conflict`/`abbr_missing`）、当前值 | `ingest`（可带 `year`、`journal`、`journal_abbr`、`condensed_title`；不给就按 `unknown` 生成） 、`skip` |
| `non_journal` | 抽取到的标题与类型线索 | `ingest`、`skip` |
| `needs_ocr` | 页数、字符数 | `skip`（处理掉这个文件）、`keep`（关闭条目但保留文件，留待用户自行 OCR 后重新放入） |

另外所有 kind 都接受 `exclude`：台账记 `excluded`，同一文件以后永不入库（R38）。

### 10.2 接口

```python
def list_items(ctx, *, status="open", kind=None) -> list[ReviewItem]
def get_item(ctx, item_id) -> ReviewItem                      # 不存在 → REVIEW_NOT_FOUND
def resolve(ctx, item_id: str, decision: dict, decided_by: str) -> ResolveResult
```

- `decision` 按 kind 用各自的 pydantic 模型校验（`action` 为判别字段），非法 → `INVALID_ARGUMENT`；条目已关闭 → `REVIEW_CLOSED`。
- `decided_by` 取 `user:cli`、`user:web`、`agent:mcp` 之一（入口层传入）。
- 会导致入库的裁决**在当前调用里同步完成**：复用 `extract_cache` 与 payload 里的 `resolved`，不再调 LLM（`retry` 除外）；从第 3.3 节第 7 步（串行段）接着走，但跳过已经被裁决解决的那项检查。源文件已不存在 → `SOURCE_MISSING`，条目保持 open。
- 关闭条目：`skip` → 台账 `duplicate`（duplicate 类）或 `skipped`，inbox 内的源文件进回收区；`exclude` → 台账 `excluded`，源文件进回收区（库外来源不动）；`keep` → 条目 `dismissed`、台账删除该行（文件以后若被替换为 OCR 版本，sha256 不同，自然当作新文件）。
- `ResolveResult`：`item`、`citekey | None`、`ledger_outcome`、`warnings`。

## 11. CLI

```
papernest ingest [路径 ...] [--limit N] [--include-non-journal] [--apply] [--json]
        不带 --apply：输出第 3.2 节的预览（含预计 LLM 调用次数）
        --apply：run_foreground 执行，结束输出 IngestReport
papernest inbox add <文件 ...>                       调 add_to_inbox（便于脚本把文件放进库）
papernest review list [--kind K] [--all] [--json]
papernest review show <id> [--json]
papernest review resolve <id> --action A [--citekey CK] [--doi D] [--year Y] [--journal J]
                        [--journal-abbr A] [--condensed-title T] [--json]
papernest job list [--status S] [--json]
papernest job show <id> [--logs] [--json]
papernest job resume <id> [--json]                   前台续跑
```

`ingest` 与 `review resolve` 用 `ServiceContext.open(..., adapters="online")`。

## 12. 测试

### 12.1 样例

`tests/fixtures/ingest/` 下**只放生成脚本的输入描述**（YAML：每个文件的路径、页文字、是否扫描件），由 `tests/helpers/ingest_fixture.py` 在临时目录里用 `minipdf` 与 python-docx 生成实际文件；对应的 `ScriptedLLM` 响应与 Crossref 回放数据放 `tests/fixtures/ingest/llm/`、`tests/fixtures/http/ingest_*.json`。全部虚构，DOI 用 `10.5555/` 前缀。库用 `library_small` 的副本作为"已有库"。

必须覆盖的来源情形（每种至少一个文件）：

1. 普通新论文，Crossref 按 DOI 核实通过；
2. 新论文无 DOI，按标题命中 Crossref；
3. Crossref 查不到的新论文（保留 LLM 元数据）；
4. 带 1 个强配对 SI（pdf，文件名大写扩展名 `.PDF`）；
5. 带 2 个同扩展名 SI 和 1 个 docx SI；
6. 与已有库某篇 DOI 相同（第 1 页含 DOI 且标题匹配 → `doi_local`，不调 LLM）；
7. 第 1 页引用了库中某篇的 DOI，但其实是另一篇新论文（不得误判）；
8. 与已有库某篇标题相似、本身无 DOI（层二重复）；
9. 与已有库某篇标题相似、DOI 不同且两边核实为不同文献（层三放行）；
10. 同上但核实不通过（层三进审核）；
11. 抽取 DOI 与 Crossref 按标题找到的 DOI 冲突（`doi_unverified`）；
12. 扫描件（`needs_ocr`）；
13. 非期刊材料（`non_journal`）；
14. 年份缺失（`metadata_missing`）；
15. 新期刊（词表自动新增 `unreviewed` 条目）与缩写冲突的期刊（审核）；
16. 弱信号文件夹（2 个文件，名字无关）；
17. 孤儿 SI：能自动绑定到已有库某篇（≥0.85）、只能进审核（0.55–0.85）、`.doc`；
18. 同一批里两份相同内容的 PDF（不同文件名）；
19. 位于 `exclude_folder_names` 文件夹里的 PDF（不出现在计划里）；
20. 库外来源目录（只读快照断言）与库内 inbox 来源（清理进回收区）。

### 12.2 必须有的测试

- 回归用例同名测试（服务部分）：`test_ingest_resume_keyed_by_sha256`（同一文件改名、换目录后第二次运行 0 次 LLM 调用、不重复入库）、`test_scanned_pdf_flagged_not_silently_skipped`、`test_si_extension_case_normalized`、`test_multiple_si_same_extension_no_overwrite`、`test_ingest_from_meta_checks_non_journal_and_missing_year`、`test_ingest_is_atomic_on_failure`、`test_upload_filename_sanitized_and_no_overwrite`、`test_journal_abbr_canonical_mapping`、`test_orphan_si_word_documents_text_extraction`、`test_concurrent_writes_no_lost_update`（入库部分）、`test_inbox_clear_goes_to_trash_with_confirmation`（入库部分）、`test_missing_doi_placeholders_single_definition`（dedupe 部分）、`test_citekey_collision_case_insensitive`（服务部分：与回收区里的 citekey 撞名也加后缀）、`test_unmapped_prefix_not_in_frontmatter`（入库部分）。
- 全流程：对 12.1 的样例跑一次 `run_ingest`，逐项断言台账、审核条目、笔记内容（frontmatter 各字段、小节齐全）、`papers/` 文件名、`si_files`、`text/`、索引条目数、词表新增项；然后 `doctor` 不报 `note_invalid`、`si_mismatch`、`orphan_file`。
- 续跑：在第 N 篇后取消；`job resume` 后完成剩余部分，已缓存的抽取不再调 LLM，总入库数与一次跑完相同。
- 中断恢复：伪造一条 `heartbeat_at` 过期的 running 任务和它占用的台账行，`mark_stale_jobs_interrupted` 后该文件可以被新任务处理。
- 审核：每个 kind 的每个 `action` 至少一条测试；对已关闭条目再裁决 → `REVIEW_CLOSED`；源文件被删后裁决 → `SOURCE_MISSING`。
- `LLMOutputError` 与密钥缺失：前者该篇 `error`、批次继续；后者任务 `failed`、错误码 `credentials_missing`。
- jobs：状态机非法转换、进度写入节流、取消、失败时 `error` 结构、`result` 可被 `JobRecord` 读回。
- prompt：`IngestExtraction` 的各条校验；system prompt 渲染结果包含词表、课题背景（与缺失时的固定说明）、全部小节 id；`PROMPT_VERSION` 存在。

覆盖率：`services/` ≥ 85%。

## 13. 验收清单

```
uv run pytest --cov=papernest.services --cov-fail-under=85    通过（全量测试同时全过）
uv run ruff check . && uv run ruff format --check . && uv run pyright    无报错
uv run papernest --library <临时库> ingest <生成的样例目录> --json          预览正确，库无变化
uv run papernest --library <临时库> ingest <生成的样例目录> --apply --json  结果与 12.1 预期一致
uv run papernest --library <临时库> review list --json                     条目与预期一致
```

### 13.1 真实质量对比（PLAN 阶段 5 完成标志）

前提：阶段 3 已在真实库上完成迁移；用户同意花费 LLM 额度（约 20 次总结档调用）。由 Haiku 会话执行，Opus 验收。

1. 从**新库**（迁移后的库，不是旧库）里由用户或脚本随机选 20 篇，要求覆盖：计算类与实验类各至少 5 篇、带 SI 的至少 3 篇、`unknown-` 开头的 1 篇。把它们的 `papers/` 文件**复制**到仓库外的临时目录（例如 `%TEMP%\papernest-eval\src\`），SI 与主文献放在同一文件夹。
2. `papernest library init <临时评估库>`，把新库的 `vocab/` 与 `profile.md` 复制过去，然后 `ingest <临时目录> --apply`。
3. 对比脚本 `scripts/compare_ingest.py <新库> <评估库> --map <对应表> --out <仓库外路径>`（执行档在本阶段写，只依赖 core，不入 wheel）：逐篇列出 title/year/journal/doi 是否一致、citekey 异同、tags 与 keywords 的交集、characterization 的差异、各小节字数，并把两边正文并排输出成 Markdown 供人读。
4. Opus 验收看：元数据一致率（DOI、年份、期刊应 ≥ 19/20 一致，不一致的要能解释）；无编造的 DOI 或数值；七节齐全且不空泛；计算类方法要点含泛函等要素；"与我课题的关联"基于 profile；SI 全部正确配对；无误判重复。
5. 报告与评估库都在仓库外，不进 git；只在 `STATUS.md` 记结论与数字。

### 13.2 13.1 验收后的修补（架构档，2026-11-27）

13.1 结论见 `STATUS.md`。下列三项在阶段 5 内由执行档做完，各一个提交：

1. **PhysRevB 那篇的 `TypeError`**：按 STATUS 记录的根因修复，带回归测试（虚构数据）。`internal` 错误要在任务日志里留下 traceback（只写 `.papernest/logs/`，不进 job 结果）。
2. **prompt 修订（`PROMPT_VERSION` 递增到 `ingest_extract/2`）**：
   - 小节一律按 `id` 引用并同时给出当前 `heading`，不在 prompt 文字里写死小节标题（第四段复核记的问题）。
   - "质疑与局限"改为**读者视角的批判性评估**：即使原文没有局限性段落，也要根据全文指出可检验的薄弱处（对照实验缺失、样本或测试时长不足、条件与实际器件差距、结论外推、数据不一致等），每条落在文中的具体内容上；只有全文被截断且已提供部分不足以判断时，才用 R22 占位话。占位话里的"摘录"改为与是否截断相符的说法（未截断时不写"摘录"）。
   - "值得追的参考文献"：列出文中被反复依赖或用作对比基准的文献，写出作者/年份/期刊或题目片段等能从正文识别的信息，不只写编号；参考文献列表不在提供的文字里时才用占位话。
3. **Crossref 标题空白**：Crossref 的 `title` 常在 `<sub>`/`<sup>` 两侧带换行与缩进，`strip_html` 折叠后得到 `Co 3 O 4`、`WS 2`。修 `core/textsim.strip_html`（或 crossref 适配器里在其之前加一步）：去掉 `<sub>`/`<sup>` 开标签前后与闭标签前的空白；闭标签后的空白若紧跟"元素符号串 + `<sub>`/`<sup>`"（如 `</sub>\n O\n <sub>`）也去掉，其余保留（`WS<sub>2</sub> and` 仍有空格）。单元测试至少覆盖 `Co3O4`、`Co2+/Co3+`、`WS2 and WSe2`、`HxIrOy`、普通 `<i>` 斜体。

4. **LLM 调用可追溯**：13.1 的 `llm_usage` 记了 36 次总结档调用，而 20 篇主文献只有 19 条抽取缓存，`job_logs` 为空，无法知道多出的 16 次是修正轮还是别的。`complete_json` 每进入修正轮、`_chat` 每次重试，都通过回调或返回值把原因（`finish_reason=length`、JSON 解析失败、字段校验失败的前 300 字、HTTP 状态）交给服务层写进 `job_log`（适配器自己不碰 state）；任务结果里的 `llm_calls` 计实际请求数（含修正轮），另给 `llm_repair_rounds`。

不做（记入后续阶段）：SI 正文参与抽取（13.1 发现计算参数常在 SI 里，笔记只能写"建议查 SI"）；对比脚本按期刊缩写词表判定期刊一致。

## 14. 切分建议

预计 3–4 个会话：

1. 第 0 节修补 + state 补齐（job、extract_cache、ledger_claim/release）+ `services/jobs.py` 执行器 + `Library.commit_files`/`known_citekeys`。
2. `si_pairing`（文件名配对、绑定）+ `dedupe` + 两个 prompt 模块与返回模型 + 样例生成助手。
3. `ingest`（plan/run/提交/清理/上传）+ `review` + CLI；全流程测试。
4. 补测试到覆盖率、`scripts/compare_ingest.py`、自动化验收；13.1 的真实对比另开 Haiku 会话。

每段结束按 `CLAUDE.md` 收尾。阶段 5 是 ★ 关口：13.1 的对比报告由架构档验收通过后，才写阶段 6、7 的规格。
