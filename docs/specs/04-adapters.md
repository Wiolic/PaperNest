# 阶段 4 规格：适配层

执行档位：Sonnet（回放数据与样例 PDF 可派 Haiku 子代理）。
前置阅读：`docs/ARCHITECTURE.md` 第 2、5、6 节；`docs/DATA_MODEL.md` 第 2、3.2、8 节；`docs/LEGACY_MAP.md` R04、R05、R09、R10、R12、P01 的"通用"段，以及第 5 节归属 `adapters.*` 的回归用例。

目标：对外访问全部收进 `papernest.adapters`，以 Protocol 注入服务层；`ServiceContext` 能按库配置装配真实适配器；提供 `papernest paper enrich`（卷期页补齐）、密钥管理与调试命令。完成后阶段 5 的入库流水线只需拼装，不再碰网络细节。

**测试一律不触网、不调真实 LLM**（CLAUDE.md 红线）。真实服务只在第 10 节的手工冒烟里用，由用户在场时执行。

## 1. 依赖与边界

- 依赖：`httpx`、`keyring` 已在主依赖；`openai`（extra `llm`）、`pypdfium2` 与 `python-docx`（extra `pdf`）已在可选组。适配器对可选依赖**延迟 import**，缺失时抛 `NOT_SUPPORTED`，`message` 写明 `uv sync --extra llm` 之类的安装提示。
- 层级（ARCHITECTURE 第 2 节）：适配器只 import `core.models`、`core.errors`、`core.textsim`、`core.library.atomic_write`，以及 `adapters.base`、`adapters.http`。扩展 `tests/unit/test_layering.py`：
  - `adapters` 内各模块之间除 `base`、`http` 外不得互相 import；
  - `adapters` 不得 import `core.index`、`core.state`、`core.vocab`、`core.note_io`、`core.citekey`；
  - 新增 `prompts` 层：不得 import `adapters`、`services`、`interfaces`。
- 不持有库对象。缓存目录、联系邮箱、模型名、用量回调等一律由构造参数传入。

## 2. adapters/base.py

只放 Protocol 与 pydantic 数据类（`extra="forbid"`，冻结），服务层和测试替身都以它为准。

```python
Tier = Literal["extract", "summarize"]

class UsageRecord(BaseModel):
    at: datetime; tier: Tier; model: str
    prompt_tokens: int; completion_tokens: int; job_id: str | None

class LLMClient(Protocol):
    def complete_json(self, tier: Tier, system: str, user: str, schema: type[M], *,
                      job_id: str | None = None) -> M: ...
    def complete_text(self, tier: Tier, system: str, user: str, *,
                      job_id: str | None = None) -> str: ...

class AuthorName(BaseModel):
    given: str | None; family: str | None; literal: str | None   # 机构作者只有 literal
    def display(self) -> str                                     # "名 姓"，写进 Paper.authors

class WorkMeta(BaseModel):          # Crossref / OpenAlex 的统一书目记录
    source: Literal["crossref", "openalex"]
    doi: str | None                 # 已经 normalize_doi
    title: str                      # 已去 HTML、折叠空白、NFC
    authors: list[AuthorName]
    year: int | None                # 见 3.2 的单一取值规则
    journal: str | None             # 期刊全名
    journal_short: str | None
    volume: str | None; issue: str | None; pages: str | None    # pages 缺失时用 article-number
    work_type: str                  # 来源原样的类型，如 journal-article
    issn: list[str]
    abstract: str | None            # OpenAlex 倒排索引还原；Crossref 的 JATS 去标签
    url: str | None

class CrossrefClient(Protocol):
    def by_doi(self, doi: str) -> WorkMeta | None: ...
    def search_title(self, title: str, *, threshold: float) -> TitleMatch | None: ...

class TitleMatch(BaseModel):
    work: WorkMeta; similarity: float

class PdfText(BaseModel):
    pages: list[str]                # 每页文字，已归一化（4.3）
    page_count: int
    char_count: int                 # 全部页 strip 后的字符数
    is_scanned: bool                # char_count < 50（R09）
    truncated: bool                 # 因 max_chars / max_pages 截断
    def text(self) -> str           # 页间以 "\n\n" 连接

class PdfTextExtractor(Protocol):
    def extract(self, path: Path, *, max_chars: int | None = None,
                max_pages: int | None = None) -> PdfText: ...

class OaResult(BaseModel):
    doi: str; is_oa: bool; pdf_url: str | None; landing_url: str | None
    license: str | None; host_type: Literal["publisher", "repository"] | None

class UnpaywallClient(Protocol):
    def lookup(self, doi: str) -> OaResult | None: ...

class OpenAlexClient(Protocol):     # 阶段 8 用；本阶段实现最小集合
    def work_by_doi(self, doi: str) -> WorkMeta | None: ...
    def find_source(self, journal_name: str) -> SourceRef | None: ...
    def iter_works(self, *, search: str | None, source_ids: list[str],
                   from_date: date | None, to_date: date | None,
                   job: JobHandleLike | None = None) -> Iterator[WorkMeta]: ...

class SourceRef(BaseModel):
    id: str; display_name: str; issn_l: str | None
```

`JobHandleLike` 是只含 `check_cancelled()` 的最小 Protocol，避免适配器依赖服务层。

## 3. adapters/http.py 与三个书目客户端

### 3.1 共享 HTTP 客户端

```python
class HttpClient:
    def __init__(self, *, cache_dir: Path | None, contact_email: str = "",
                 min_interval: dict[str, float] | None = None, timeout: float = 10.0,
                 transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None
    def get_json(self, url: str, params: dict[str, str] | None = None, *,
                 cache_ttl: timedelta | None = None) -> HttpResult
    def get_bytes(self, url: str, *, max_bytes: int) -> HttpResult     # 阶段 8 下载用
    def close(self) -> None

class HttpResult(BaseModel):
    status: int; data: Any; from_cache: bool
```

- **User-Agent**：`PaperNest/<版本> (+https://github.com/Wiolic/PaperNest)`；配置了 `contact_email` 时追加 `; mailto:<邮箱>`。代码、测试、回放数据里不出现真实邮箱，测试用 `someone@example.org`（回归用例 `test_user_agent_contact_from_config`）。
- **限速**：按主机的最小请求间隔，默认 `api.crossref.org` 0.2 s、`api.openalex.org` 0.15 s、`api.unpaywall.org` 0.2 s；同一 `HttpClient` 实例在多线程间共享该间隔（锁 + 记录上次发出时刻）。`clock`/`sleep` 可注入，测试不真等待。
- **重试**：连接错误、超时、429、502/503/504 重试 3 次，指数退避 1、2、4 s，有 `Retry-After` 时取二者较大值（上限 60 s）。其余 4xx 不重试。
- **缓存**：仅 GET。键 = sha256(`URL` + 按键排序的参数，**不含** `mailto` 与 User-Agent)。文件 `<cache_dir>/<主机>/<键前 2 位>/<键>.json`，内容 `{url, params, status, fetched_at, data}`，用 `atomic_write` 写。只缓存 200 与 404；`cache_ttl=None` 不缓存。读到过期或损坏的缓存文件当作未命中。`cache_dir=None` 时不缓存。
- **错误**：重试用尽或非 2xx/404 → 抛 `PaperNestError(EXTERNAL_SERVICE, details={host, status})`，消息不含查询参数里的邮箱。404 正常返回 `status=404`。

### 3.2 adapters/crossref.py

`CrossrefApi(http: HttpClient)` 实现 `CrossrefClient`。

- `by_doi(doi)`：`normalize_doi` 后为 None 直接返回 None；请求 `https://api.crossref.org/works/<quote(doi, safe="/")>`，缓存 30 天；404 → None。
- `search_title(title, threshold)`：`is_missing_title` → None；`query.bibliographic=<title>`、`rows=5`、超时 10 s，缓存 1 天。从结果里先丢弃非白名单类型，再对剩下的按 `title_similarity` 取最高者，≥ threshold 才返回。（R04）
- **类型白名单**：只采信 `journal-article`。同一标题既有 `posted-content`（预印本）又有 `journal-article` 时自然选后者（回归用例 `test_crossref_adopts_only_journal_articles`）。`by_doi` 不按类型过滤（用户给的 DOI 就是那篇），但 `WorkMeta.work_type` 原样带出，由服务层决定。
- **网络失败的语义**（R04）：`by_doi`、`search_title` 遇 `EXTERNAL_SERVICE` **不吞**，原样抛；"查不到不打断批次"由服务层负责（服务层捕获后按未命中处理并记警告）。这样调用方能区分"查无此文"和"没查成"。
- **字段转换**（单一定义，供入库与查新共用）：
  - 标题：`title[0]`，经 `textsim.strip_html` + 折叠空白 + NFC（回归用例 `test_crossref_title_html_tags_stripped_on_ingest` 的适配器部分）。
  - 年份：`select_year(message)` 为模块级公开函数，依次取 `published-print`、`published-online`、`published`、`issued` 的 `date-parts[0][0]`；**不取** `created`（DOI 注册日期，可能早于正式发表）。（回归用例 `test_year_selection_consistent_across_ingest_and_discovery`，OpenAlex 的 `publication_year` 不走此函数）
  - 作者：`given`/`family`，只有 `name` 的作为 `literal`。
  - 期刊：`container-title[0]`；`journal_short`：`short-container-title[0]`。
  - 页码：`page`，缺失时取 `article-number`。
  - 摘要：`abstract` 去 JATS 标签后折叠空白。

### 3.3 adapters/openalex.py

`OpenAlexApi(http, contact_email)`。请求带 `mailto` 参数（有配置时）。

- `work_by_doi`：`/works/https://doi.org/<doi>`，缓存 30 天。
- `find_source`：`/sources?search=<名称>`，在结果里按期刊名归一化后精确匹配（把 `core.vocab.normalize_journal_name` 移到 `core.textsim`，`core.vocab` 从 textsim 导入同名函数以保持原调用方不变；适配器只从 textsim 取） `display_name` 或 `alternate_titles`，否则 None。缓存 30 天。
- `iter_works`：`/works`，`filter=primary_location.source.id:<ids 用 | 连接>,from_publication_date:…,to_publication_date:…`，`search=` 可选，`per-page=200`，游标分页（`cursor=*` 起步）直到没有 `next_cursor`。每页之间调一次 `job.check_cancelled()`。不缓存（结果随时间变化）。
- 转换：`publication_year` → year；`authorships[].author.display_name` 作 `literal`（OpenAlex 不分名姓）；`abstract_inverted_index` 还原成摘要；`type` 原样进 `work_type`；DOI 去前缀后 `normalize_doi`。

阶段 8 的查新逻辑不在本阶段做；这里只要客户端与转换正确。

### 3.4 adapters/unpaywall.py

`UnpaywallApi(http, contact_email)`。Unpaywall 要求 `email` 参数：`contact_email` 为空时构造成功，但 `lookup` 抛 `CREDENTIALS_MISSING`，消息提示"在设置里填写联系邮箱后才能查询开放获取"。`/v2/<doi>`，缓存 7 天；404 → None。取 `best_oa_location`。

## 4. adapters/pdf_text.py

`PdfiumExtractor()` 实现 `PdfTextExtractor`，同时处理 docx。

### 4.1 PDF

- pypdfium2 逐页 `get_textpage().get_text_range()`；`max_pages` 限页，`max_chars` 按累计字符截断（截断发生时 `truncated=True`）。全文上限的缺省值由调用方传入（入库用配置 `llm.max_fulltext_chars` 只限制喂给 LLM 的部分，`text/` 缓存存完整文字，见规格 05）。
- 打不开（加密、损坏）→ 抛 `PaperNestError(NOT_SUPPORTED, details={path, reason})`，不返回空文本冒充扫描件。
- `is_scanned = char_count < 50`（R09；回归用例 `test_scanned_pdf_flagged_not_silently_skipped` 的抽取部分只要求正确标记，"进审核"在规格 05）。

### 4.2 docx 与 doc

- `.docx`：python-docx 读段落与表格单元格文字，整个文档算一"页"；`max_chars` 同样生效。
- `.doc`：抛 `NOT_SUPPORTED`，消息"不支持旧版 .doc，请另存为 .docx 或 PDF"（回归用例 `test_orphan_si_word_documents_text_extraction` 的抽取部分）。
- 其他扩展名：`NOT_SUPPORTED`。扩展名判断不区分大小写。

### 4.3 文字归一化

换行统一 LF；去掉 `\x00` 与除 `\n`、`\t` 外的 C0 控制字符；连字符断行不合并（保持原文，避免误合并化学式）；每页去尾部空白。不做 NFC 以外的 Unicode 变换。

### 4.4 本地 DOI 识别

模块级纯函数 `find_dois(text: str) -> list[str]`：正则 `\b10\.\d{4,9}/[^\s"'<>]+`，每个匹配再经 `normalize_doi`（去尾随标点与不成对括号），去重保序。（来自旧 `reconcile_state.py`，LEGACY 1.1）

## 5. adapters/llm.py

`OpenAICompatLLM` 实现 `LLMClient`。

```python
class OpenAICompatLLM:
    def __init__(self, cfg: LlmCfg, api_key: str, *,
                 usage_sink: Callable[[UsageRecord], None] | None = None,
                 http_client: httpx.Client | None = None,     # 测试注入 MockTransport
                 sleep: Callable[[float], None] = time.sleep,
                 max_retries: int = 4) -> None
```

- 模型：`extract` → `cfg.model_extract`，`summarize` → `cfg.model_summarize`；`base_url`、`timeout_seconds` 来自配置。`temperature=0`。`complete_json` 带 `response_format={"type": "json_object"}`。不发送 `reasoning_effort`（旧系统发 `low`，据旧文档实际被映射为 high，无意义）。
- **并发**：实例内 `BoundedSemaphore(cfg.max_concurrency)`，所有线程共享。
- **重试**（回归用例 `test_llm_retry_ratelimit_and_output_validation`）：可重试 = 连接错误、超时、429、500/502/503/504；最多 `max_retries` 次，退避 2、4、8、16 s（上限 60 s），有 `Retry-After` 取较大值。401/403 → `CREDENTIALS_INVALID`；其余 4xx → `EXTERNAL_SERVICE`。用尽 → `EXTERNAL_SERVICE`，`details` 含最后一次状态码。openai SDK 自带的重试关掉（`max_retries=0`），只用我们这一层。
- **输出校验**：
  1. 取 `choices[0].message.content`；去掉首尾空白与可能的 ```` ```json ```` 围栏；`json.loads`；`schema.model_validate`。
  2. 失败（JSON 解析或校验）→ **修复重试一次**：在原对话后追加 assistant 原输出与一条 user 消息"上一次输出不合法：<错误摘要，≤1500 字符>。只输出修正后的完整 JSON 对象。"
  3. 仍失败 → 抛 `LLMOutputError(PaperNestError)`，`code=llm_output_invalid`，`details={"errors": [...], "raw_excerpt": 前 2000 字符}`。不返回半成品。
  4. `finish_reason == "length"`（输出被截断）直接算失败，进第 2 步。
- `complete_text`：同样的重试与并发，没有 JSON 校验；空输出算失败（重试一次）。
- **用量**：每次成功或失败的 HTTP 往返只要有 `usage` 就调 `usage_sink(UsageRecord(...))`，修复重试也计。sink 抛出的异常吞掉并 `logging.warning`，不影响主流程。
- **密钥卫生**：`api_key` 不进任何异常消息、`details`、日志、`repr`。测试：用一个可识别的假密钥跑全部失败路径，断言它不出现在异常的 `str`、`details` 的 JSON 序列化与 `caplog` 里。

## 6. adapters/secrets.py

```python
SERVICE = "papernest"
def get_secret(name: str) -> str | None
def set_secret(name: str, value: str) -> None
def delete_secret(name: str) -> None
def get_llm_api_key() -> str | None        # 环境变量 PAPERNEST_LLM_API_KEY 优先，其次 keyring 的 llm_api_key
def llm_key_source() -> Literal["env", "keyring", "none"]
```

- 只经 `keyring`；`keyring` 无可用后端（某些 Linux CI）时，`get_*` 返回 None，`set_secret` 抛 `NOT_SUPPORTED`。
- 不写任何文件，不打日志（回归用例 `test_secrets_never_written_plaintext`：测试装一个内存 keyring 后端，`set` 后扫描临时库目录与 `caplog`，断言值不出现）。

## 7. ServiceContext 装配与 JobHandle

### 7.1 services/context.py

- 适配器字段改为 Protocol 类型：`llm: LLMClient | None`、`crossref: CrossrefClient | None`、`openalex: OpenAlexClient | None`、`unpaywall: UnpaywallClient | None`、`pdf_text: PdfTextExtractor | None`、`browser: object | None`（阶段 8 再定类型）。
- `ServiceContext.open(root, *, adapters: Literal["none", "offline", "online"] = "none")`：
  - `none`：同阶段 2，全部 None（doctor、只读 CLI 用）。
  - `offline`：只装 `pdf_text`。
  - `online`：再装 `HttpClient(cache_dir=<库>/.papernest/cache, contact_email=config.network.contact_email)` 与三个书目客户端；有 LLM 密钥时装 `OpenAICompatLLM`，`usage_sink` 接 `state.usage_add`，否则 `llm=None`。
- 服务需要某适配器而它为 None 时，统一调 `ctx.require_llm()` 等辅助方法：LLM 缺失抛 `CREDENTIALS_MISSING`（"未设置 LLM 密钥：运行 `papernest config set-key` 或设置环境变量 PAPERNEST_LLM_API_KEY"），其他缺失抛 `NOT_SUPPORTED`。
- `close()` 关闭 `HttpClient`。

### 7.2 core/state.py：`usage_add`

实现 `usage_add(record_like)`（参数用基本类型：`at, job_id, tier, model, prompt_tokens, completion_tokens`，core 不 import adapters）与 `usage_summary(since: datetime | None) -> list[UsageSummaryRow]`（按 tier+model 汇总）。

### 7.3 services/jobs.py（最小部分）

只定义协议与两个同步实现，后台执行器留给阶段 5：

```python
class JobHandle(Protocol):
    job_id: str | None
    def progress(self, done: int, total: int, message: str = "") -> None: ...
    def log(self, text: str) -> None: ...
    def check_cancelled(self) -> None: ...      # 已取消则抛 PaperNestError(CANCELLED)

class NullJob:  ...                              # 什么都不做，测试与小操作用
class ConsoleJob: ...                            # 打到 stderr；--json 时静默；Ctrl+C 设置取消标志
```

## 8. services/enrich.py：卷期页补齐

迁移不触网，卷期页留空（规格 03 第 4 节）；本服务从 Crossref 补齐。

```python
class EnrichChange(BaseModel):
    citekey: str
    fields: dict[str, tuple[str | None, str | None]]   # 字段 → (现值, 新值)
    source_doi: str | None
    similarity: float | None

class EnrichSkip(BaseModel):
    citekey: str
    reason: Literal["no_doi", "not_found", "title_mismatch", "network_error", "nothing_to_fill", "note_invalid"]
    detail: str = ""

class EnrichPlan(BaseModel):
    changes: list[EnrichChange]; skipped: list[EnrichSkip]

def plan_enrich(ctx, citekeys: list[str] | None, *, find_doi: bool = False,
                overwrite: bool = False, job: JobHandle = NullJob()) -> EnrichPlan
def apply_enrich(ctx, plan: EnrichPlan) -> EnrichResult      # written: list[str], failed: list[EnrichSkip]
```

- 字段只有 `volume`、`issue`、`pages`；`find_doi=True` 时 `doi` 为 null 的笔记可以补 `doi`。默认只填 null 字段，`overwrite=True` 才覆盖已有值。**不**改 title、authors、year、journal（那些是迁移核对过的值；不一致只在 plan 里以 `title_mismatch` 报告）。
- 有 DOI：`by_doi`；Crossref 标题与笔记标题相似度 < `ingest.crossref_title_threshold` → `title_mismatch`（DOI 可能张冠李戴，R01），不提议任何改动。
- 无 DOI：`find_doi=False` → `no_doi`；否则 `search_title`，命中才提议 `doi` 与卷期页。
- 网络错误：该篇记 `network_error`，继续下一篇。每篇之间 `job.check_cancelled()`，`job.progress`。
- `apply_enrich`：在 `library.write_lock()` 内逐篇重读笔记——若现值已与 plan 里的"现值"不同（用户期间手改过），该篇跳过并记入 `failed`；否则只改这几个字段，`write_note`。结束后 `index.sync()`。`added`、正文不动。

## 9. CLI

全部支持 `--json`、`--library`。中文输出。

```
papernest config set-key                    交互式隐藏输入（或从 stdin 读一行）；不接受作为命令行参数
papernest config key-status                 输出 env | keyring | none，不输出密钥本身
papernest config delete-key
papernest paper enrich [CK ...] [--all] [--find-doi] [--overwrite] [--apply]
                                            不带 --apply 只输出 plan；CK 与 --all 二选一
papernest debug llm "<文本>" [--tier extract|summarize] [--system "<文本>"]
papernest debug pdf-text <文件> [--max-chars N] [--pages N]     输出页数、字符数、是否扫描件、前 500 字
papernest debug crossref (--doi <doi> | --title "<标题>")
papernest debug unpaywall <doi>
papernest usage [--since YYYY-MM-DD]        LLM 用量汇总
```

`debug` 命令可以不带库运行（`crossref`、`pdf-text`）；需要配置的（`llm`、`unpaywall`）读 `--library` 的配置，没给库则用 `LibraryConfig()` 默认值。

## 10. 测试

### 10.1 回放数据

- `tests/fixtures/http/<名称>.json`：`[{"request": {"method", "url", "params"}, "response": {"status", "headers", "json"|"text"}}]`。`tests/helpers/replay.py` 据此构造 `httpx.MockTransport`：按 (method, url, 规范化参数) 匹配，**未匹配的请求让测试失败**。
- 回放数据**手写**，按真实接口的结构裁剪到用到的字段；DOI 用 Crossref 测试前缀 `10.5555/`，标题、作者全部虚构。不录制真实响应进仓库。
- LLM 回放：`tests/helpers/fake_llm.py` 提供基于 `httpx.MockTransport` 的假 OpenAI 端点（按调用顺序返回预置的响应、状态码、`Retry-After`），以及一个直接实现 `LLMClient` 的 `ScriptedLLM` 供服务层测试用。
- `tests/conftest.py` 增加 autouse 防护：把 `socket.socket.connect` 打成抛错（`127.0.0.1` 也禁止，FastAPI TestClient 不走 socket），确保任何漏网的真实请求立即失败。

### 10.2 样例文件

`tests/helpers/minipdf.py`：不依赖第三方库，按模板生成单页或多页、含指定 ASCII 文字的最小合法 PDF（Helvetica，手算 xref）；无文字的页即"扫描件"。docx 样例在测试里用 python-docx 现场生成。不提交二进制 PDF。

### 10.3 必须有的测试

- 回归用例同名测试（适配器部分）：`test_llm_retry_ratelimit_and_output_validation`、`test_crossref_adopts_only_journal_articles`、`test_crossref_title_html_tags_stripped_on_ingest`、`test_year_selection_consistent_across_ingest_and_discovery`、`test_doi_normalization_for_candidates`、`test_user_agent_contact_from_config`、`test_secrets_never_written_plaintext`、`test_scanned_pdf_flagged_not_silently_skipped`（标记部分）、`test_orphan_si_word_documents_text_extraction`（抽取部分）。
- http：限速间隔（注入时钟）、429 + `Retry-After`、缓存命中/过期/损坏、`mailto` 不进缓存键、404 缓存。
- llm：JSON 围栏剥离、修复重试成功、修复重试仍失败、`finish_reason=length`、401 → `credentials_invalid`、并发上限（8 线程 / 上限 2，观察同时在途数）、用量记录次数、密钥不泄漏。
- pdf_text：多页、截断、加密/损坏 PDF 报错、docx、`.doc`、大写扩展名、`find_dois`（尾随标点、括号、重复）。
- enrich：只填 null、`overwrite`、`title_mismatch`、`find_doi`、网络错误继续、apply 时发现手改则跳过、apply 后索引更新、正文字节不变。
- context：三种 `adapters` 模式；无密钥时 `require_llm` 的错误码。
- 层级测试扩展（第 1 节）。

覆盖率：`adapters/` ≥ 90%（不含 `browser.py`）。

## 11. 验收清单

```
uv run pytest --cov=papernest.adapters --cov-fail-under=90     通过（全量测试同时全过）
uv run ruff check . && uv run ruff format --check . && uv run pyright    无报错
uv run papernest debug pdf-text <minipdf 生成的样例> --json      页数、字符数正确
uv run papernest --library <样例库副本> paper enrich --all --json
                                                               无网络时每篇 network_error，命令退出码 0，库文件字节不变
```

手工冒烟（不进 CI，执行档在会话末尾**征得用户同意后**由用户提供密钥再跑；结果只贴摘要，不把响应存进仓库）：

1. `papernest config set-key` 后 `papernest debug llm "只回答 ok" --tier extract` 返回且 `papernest usage` 有记录。
2. `papernest debug crossref --doi <任一公开 DOI>` 返回合理的标题、年份、卷期页。
3. `papernest debug pdf-text <本机任一论文 PDF 的副本>` 字符数合理。

## 12. 切分建议

预计 2–3 个会话：

1. `base`、`http`、`crossref`、`openalex`、`unpaywall`、回放助手与网络防护、层级测试扩展。
2. `pdf_text`（含 minipdf）、`secrets`、`llm`、`state.usage_add`、`context` 装配、`jobs` 协议。
3. `enrich`、CLI（config / paper enrich / debug / usage）、验收与冒烟。

每段结束按 `CLAUDE.md` 收尾。
