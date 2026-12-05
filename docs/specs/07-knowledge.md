# 阶段 7 规格：知识功能

执行档位：Sonnet（样例由 Haiku 子代理生成；四个 prompt 模块由架构档审读后才算完成；第 11 节的真实对比由 Haiku 跑、Opus 验收）。
前置：阶段 6 已完成（每个新服务按 06 第 2 节的模式补三入口）。
前置阅读：`docs/ARCHITECTURE.md` 第 2、6 节；`docs/DATA_MODEL.md` 第 1、3、6、8 节；`docs/specs/05-ingest.md` 第 4、9 节；`docs/specs/06-interfaces.md` 第 2、5 节；`docs/LEGACY_MAP.md` 1.1 中 `find_citations`、`build_topic_digest`、`md_to_docx`、`extract_performance`、`regenerate_notes`、`export_for_endnote`、`export_referable_folder`、`render_readable_notes`、`build_keyword_index`、`remove_citekeys`、`resolve_duplicate`、`rename_journal_abbr`、`map_characterization` 各行；R06、R07、R14、R16、R19–R21、R26、R27、R32、R33、R35、R37、R38；P05–P08；第 5 节归属 `services.citations`、`services.topics`、`services.performance`、`services.regenerate`、`services.exports`、`services.maintenance` 的全部回归用例。

目标：旧系统除入库、查新、下载、Word 以外的功能全部在新系统里有对应，且每项与旧系统在同一输入上对比过。

## 0. 阶段 5 遗留（先做，各一个提交）

### 0.1 SI 正文参与抽取

13.1 发现计算参数常只在 SI 里，笔记只能写"建议查 SI"。

- 入库时，主文献若在抽取前已按文件名配对到 SI（05 第 5.1 节的强配对），把 SI 文字附在主文后面一起交给 P01。孤儿 SI 内容识别、审核后绑定、`bind_si` 之后补绑的 SI 不回头重抽（需要时走第 4 节重生成）。
- 文字来源：`pdf_text` 适配器（pdf 与 docx 都已支持；`.doc` 不支持则跳过并写 job_log）。
- 预算：主文先占，最多 `llm.max_fulltext_chars`；SI 合计最多 `llm.max_si_chars`（新配置项，默认 60000），且主文 + SI 不超过 `max_fulltext_chars`。主文已占满则不附 SI。超出部分截断，截断如实告知模型。
- user 消息形态（`render_user` 增加参数 `si: list[tuple[str, str, int]]`，即 `(文件名, 已截断文字, 原长)`）：
  ```
  以下是论文的全文文字。……（主文）
  
  ===== 补充材料 1：<文件名>（共 N 字符，提供前 M 字符）=====
  ……
  ```
- system prompt 增加一条：方法要点与关键数据可引用补充材料，引用处标"（SI）"；补充材料与正文矛盾时以正文为准并在"质疑与局限"指出。`PROMPT_VERSION` 递增。
- 缓存键：有 SI 时 `extract_cache` 的 `sha256` 列存 `sha256("<主文 sha>|<SI sha 按字典序以 | 连接>")`，无 SI 时仍是主文 sha。不改表结构。
- 测试：替身 LLM 断言 user 消息含 SI 段与预算截断；有 SI 与无 SI 的缓存键不同；`.doc` SI 被跳过不报错。

### 0.2 对比脚本按期刊词表判定期刊一致

`scripts/compare_ingest.py`：期刊一致改为 `base_vocab.journal_key(a) == base_vocab.journal_key(b)`（用基准库的 `vocab/`），词表里查不到的才退回 `normalize_journal_name`。报告里期刊列旁标出走了哪种判据。测试用虚构词表覆盖"缩写对全名"一例。

## 1. 共用约定

### 1.1 文献选择器

多个服务按同一种条件挑文献，模型 `PaperSelection` 放 `services/papers.py`（阶段 6 已建）：

```python
class PaperSelection(BaseModel):
    citekeys: list[str] = []          # 给了就只用它，其余条件仍做交集
    tags: list[str] = []              # 任一命中（R14 语义，大小写不敏感）
    journals: list[str] = []          # 经词表归一后比对（test_top_journals_match_normalizes_journal_names）
    top_journals: bool = False        # 与 journals 互斥，都给报 invalid_argument
    title_regex: str | None = None
    keyword_regex: str | None = None  # 匹配 title + system + keywords 拼接（build_topic_digest 口径）
    years: tuple[int, int] | None = None
    status: list[Status] = []
def select_papers(ctx, sel: PaperSelection) -> list[IndexRow]   # 按 (year, citekey) 排序
```

- 用户给的正则：`re.compile` 失败报 `invalid_argument`；长度上限 300；只对索引里的短字段（标题、体系、关键词）匹配，不对全文用正则。
- `is_empty()` 为真时，导出文件夹（第 6 节）拒绝执行；其他服务允许全库。

### 1.2 LLM 任务的通用要求

- 都是 `JobKind`，有 `plan_*`（列出目标篇数与预计调用次数，不调 LLM）与任务本体。量大（> 20 次调用）时 CLI 与 MCP 的预览里写明调用次数（R10）。
- prompt 模块形态同 05 第 0.1 节：只依赖 `core`，`PROMPT_VERSION`、`render_system`、`render_user`、返回模型。小节一律按 id 引用并给出当前 heading。
- 返回模型的 `mode="before"` 校验要宽容常见形态偏差（列表与字符串互转等），省掉修正轮；语义校验（citekey 必须在候选集里、数值列必须是数）严格。
- 每次修正轮与重试写 job_log（05 第 13.2 节第 4 项的机制已有）。

### 1.3 state 新表 `task_marks`（DATA_MODEL 第 8 节，纯增量）

```sql
task_marks(task TEXT, citekey TEXT, input_hash TEXT, outcome TEXT, detail TEXT, at TEXT,
           PRIMARY KEY (task, citekey))
```

`task` 取 `performance` / `regenerate`；`input_hash` = 喂给 LLM 的文字与 `PROMPT_VERSION`、模型名一起算的 sha256；`outcome` ∈ `done` / `empty`（性能抽取得到 0 行）/ `error`。续跑时 `done`/`empty` 且 `input_hash` 未变的跳过；`--force` 忽略标记。state `schema_version` 递增，自动补建。

## 2. 引文献（services/citations.py，P06、P07）

### 2.1 接口

```python
class CiteParams(BaseModel):
    text: str                         # 一句或一段
    mode: Literal["sentence", "paragraph"] = "sentence"
    keywords: list[str] = []          # 单句模式可给；不给则用 P07 生成
    selection: PaperSelection = PaperSelection()
    max_candidates: int = 30          # 每条论点送判的候选上限
class ClaimResult(BaseModel):
    text: str; needs_citation: bool; reason_if_not: str | None
    keywords: list[str]
    judged: list[Judged]              # citekey, title, journal, year, verdict, reason, contradicts_clause
    skipped_candidates: int           # 检索到但超过上限未送判的篇数
class CiteResult(BaseModel):
    claims: list[ClaimResult]
def run_cite(ctx, params, job) -> CiteResult         # JobKind "cite"
```

### 2.2 流程

1. 拆论点：`paragraph` 模式调 P07（总结档）；`sentence` 模式且未给 `keywords` 时也调 P07，把整句当一条论点，只取它的关键词。文字超过 6000 字符先按段落切块，每块一次 P07。
2. 检索候选：P07 的 `keyword_regex` 按 `|` 切成同义词组，**每项当字面短语**（去掉正则元字符后）组成 FTS5 查询（`"短语1" OR "短语2"`），在 `notes_fts` 上查，字段范围取 title、system、keywords、`key_results` 节正文（旧 `find_citations` 口径）。与 `selection` 求交集，按 bm25 排序取前 `max_candidates`。不对用户文字或 LLM 输出跑正则（`test_citation_candidates_capped_and_regex_validated`）。
   - **按词匹配**（第七段改，第六段实测整串短语漏检 8/10）：每个短语按空白切词，各词作为独立的双引号词项用 AND 连接（词内连续汉字经 `_fts_text` 拆字后仍是一个相邻短语，不拆成单字 AND）——短语里的词全部出现在字段范围内即算该短语命中，不要求相邻、不要求顺序。各短语之间仍是 OR。
   - **排序**：先按命中的短语数降序，同数按 bm25（全部短语 OR 起来的查询）升序，再按 citekey。宽泛短语（如 "water electrolysis"）命中很多篇时，同时命中多个短语的篇排在前面。
   - `Index.phrase_hits` 返回 `(citekey, 命中短语数, bm25)`；短语去重（忽略大小写）后再计数。仍不解释任何查询语法（词项内部双引号转义）。
3. 判断：候选每 10 篇一批调 P06（总结档），输入每篇的 citekey、年份、期刊、标题、体系、`method_points`、`key_results` 两节。返回模型校验 citekey 在本批候选集里，缺漏的候选补一条 `unclear`（理由"模型未给出判断"）并写 job_log。
4. 不需要引用的论点照样出现在结果里，带 `reason_if_not`（R26）。
5. 输出排序：每条论点内 support → contradict → unclear，同档按检索排名。

### 2.3 P07 / P06 必须包含的约束

- P07：一段话通常 2–5 条，不过度拆分不遗漏；作者自己的创新点、纯逻辑推导、过渡句不需要引用；`text` 尽量原样摘录；`keyword_regex` 用 `|` 分隔，不要写正则语法。**同一概念同时给英文与中文写法**（笔记正文是中文、标题与关键词是英文；第七段改，原为"英文为主"），并给常见同义说法与缩写（如 `two-dimensional|2D|二维`、`proton conduction|Grotthuss|质子传导`）；每条 4–12 个短语，每个短语 1–4 个词，不写整句。
- P06：三值定义（R26）；理由只能基于给出的笔记内容；部分支持部分矛盾时拆开说并填 `contradicts_clause`；标题从输入原样照抄；同类表征在不同体系里趋势可能相反，不能只凭关键词判 support（R26 的坑）。
- P06 的 support 口径（第七段改，第六段实测 189/203 判 unclear）：**候选的笔记内容支持论点的核心主张即判 support**，不要求体系、材料牌号、器件类型、测试条件逐项吻合（如论点说 PEMWE、候选是 PEMFC，或论点泛称 Nafion、候选用 Aquivion，只要核心主张一致就是 support）；这些差别写进 `reason`。unclear 只用于笔记内容与核心主张无关或信息不足以判断；"关键词相同但结论方向相反"仍按 R26 判 contradict 或 unclear，不判 support。

### 2.4 文本输出

CLI 非 JSON 输出沿用旧格式：`citekey — 《标题》(期刊, 年份) [support]: 理由`；不需引用的论点写"无需引用：<原因>"。

## 3. 主题综述（services/topics.py，P08）

### 3.1 接口

```python
def topic_slug(name: str) -> str                    # 安全 slug；空或全被清掉报 invalid_argument
def build_digest(ctx, sel: PaperSelection) -> Digest                 # 无 LLM
def run_draft_topic(ctx, params: DraftParams, job) -> DraftResult    # JobKind "topic_draft"
def check_topic(ctx, markdown: str) -> TopicCheck                    # [[citekey]] 是否都在库里
def plan_save_topic(ctx, name, markdown) -> TopicSavePlan            # 新建或覆盖（覆盖时给 diff 摘要）
def apply_save_topic(ctx, plan) -> Path                              # topics/<slug>.md
def export_topic_docx(ctx, name) -> Path                             # exports/topics/<slug>.docx
def list_topics(ctx) -> list[TopicInfo]; def read_topic(ctx, name) -> str
```

### 3.2 digest

- 选择器至少给一个条件（tags、title_regex、keyword_regex 之一），否则 `invalid_argument`（旧行为）。
- 每篇：citekey、标题、年份、期刊、体系、`method_points` 与 `key_results` 两节；小节为空或以 `<!--` 开头视为空。
- 组内标题相似度 ≥ `ingest.title_duplicate_threshold` 的列为"疑似重复"，只提示。

### 3.3 P08 起草

- 总结档，输入 digest。返回结构化 JSON，不是 Markdown：
  ```
  {"groups": [{"heading": str, "summary": str, "points": [{"text": str, "citekeys": [str]}]}],
   "trends": {"summary": str, "points": [...]},
   "gaps": [str]}            # 资料不足、观点分歧、数据缺口
  ```
  每个 `citekeys` 必须是 digest 里的 citekey，否则校验失败进修正轮；`points` 不得为空引用。
- 服务把它渲染成 Markdown（`##` 分组、`###` 小标题、要点后缀 `[[ck1]] [[ck2]]`），写到 `exports/topics/<slug>.draft.md`（exports 可随时删，不算改库），并放进任务结果。
- 约束：归 3–6 类；只能用 digest 里的内容，不足写"资料不足"；写一节"方法-性能关联的整体趋势"（R33、P08）。

### 3.4 docx

按 LEGACY_MAP `md_to_docx` 一行的子集与样式实现（python-docx）：`#`–`####`、段落、`**粗体**`、`[[citekey]]`（斜体 Consolas 9.5pt、颜色 445588）、表格（`Light Grid Accent 1`，首行加粗）、`-`/`*` 列表、`---`、`>` 引用；正文微软雅黑 10.5pt（含 eastAsia）。不支持的语法原样当段落输出并在结果里列警告。生成后读回校验段落数、表格数、citekey run 为斜体，不符报 `internal`。保存前先 `check_topic`，有缺失 citekey 时仍生成但结果里列出。

## 4. 重生成笔记（services/regenerate.py，复用 P01）

```python
class RegenParams(BaseModel):
    selection: PaperSelection; include_read: bool = False; limit: int = 20; force: bool = False
    with_si: bool = True
def plan_regenerate(ctx, params) -> RegenPlan       # 目标、跳过原因（status=read、无 text/、已是最新）
def run_regenerate(ctx, params, job) -> RegenResult # JobKind "regenerate"
```

- 文字来自 `text/<ck>.txt`（缺则从 `papers/` 重抽并写回 `text/`）；`with_si` 时附 SI 文字，规则同 0.1。
- 只覆盖：全部正文小节、`keywords`、`type`、`methods`、`characterization`、`system`。R27 的保护字段一律不动（测试逐字段断言）。`tags` 不动。
- 默认跳过 `status: read`（`include_read` 才重写）。
- 写回前比对笔记哈希：与读入时不同（用户在此期间改了）则跳过并记 `changed`。
- P01 返回缺字段、空节、类型不对 → 校验已拒绝；修正轮仍失败则该篇记 `error`，旧笔记不动（`test_regenerate_rejects_incomplete_llm_output`）。
- 表征方法经 `Vocab.normalize_characterization`；映射不上的保留原文写进笔记，并以 `unreviewed` 加入词表候选（与入库同一函数）。
- 可读导出不是真源（第 6 节按需生成），所以 `test_regenerate_keeps_readable_export_fresh` 的期望改为：重生成后 `exports/readable/<ck>.md` 若存在则标记过期（结果里列出，导出命令重新生成时覆盖）。在测试里写明这个口径。

## 5. 性能数据（services/performance.py，P05）

```python
class PerfParams(BaseModel):
    selection: PaperSelection; limit: int = 20; force: bool = False
def plan_performance(ctx, params) -> PerfPlan
def run_performance(ctx, params, job) -> PerfResult  # JobKind "performance"
def query_performance(ctx, filters: PerfQuery) -> list[PerformanceRow]   # 走 index.performance
```

- 抽取档，输入 `text/<ck>.txt` 全文（上限 `max_fulltext_chars`）。P05 里"可能只有前几页"的旧措辞删掉，改为与截断情况相符的说法。
- 校验：`test_type` 受 DATA_MODEL 第 6 节词表约束（`device` → `MEA`）；数值列必须是数或 null：`"~80"`、`"1.5 V"` 这类在 `mode="before"` 里尝试取出唯一数字，取不出则置 null 并把原文以 `列名=原文` 追加到 `other_metrics`（`test_performance_numeric_fields_validated`）。
- 写回：一次任务结束（或每 10 篇）在库写锁内读全表 → 删除本批 citekey 的旧行 → 加新行 → 按 (citekey, n) 排序 → `atomic_write` 整个 CSV。删旧与写新在同一次原子写里（`test_performance_rerun_is_idempotent_and_crash_safe`）。`row_id` 按该篇行序 `<ck>#1..n` 重排。
- 已有行而未给 `force` 的篇跳过；0 行的篇记 `task_marks.outcome=empty`，续跑不重复调用。
- 读 CSV 遇非 UTF-8 字节报 `note_invalid`（不再 `errors="replace"`），由 doctor 报告位置。
- **样品列**（第七段加，第六段实测 78 行里约 30 行是对照样品、看不出是哪个）：CSV 末尾加 `sample`、`sample_role` 两列（DATA_MODEL 第 6 节）。P05 每行必须写 `sample`（论文里该样品的名字，原样照抄，如 `IrO2 monolayer`、`commercial IrO2`）与 `sample_role`（`main` = 本文提出的主催化剂或其变体，`control` = 对照、基准、商业样品或文献值）；模型给出其他值时 `sample_role` 置空并写 job_log。旧行两列留空，不回填。
- `PerfQuery` 加 `sample_role: Literal["main", "control"] | None = None`（None 不过滤；给值时只取该值的行，空值行不满足）。CLI `perf query` 加 `--role main|control`，REST/MCP 同名参数；表格输出加样品列。
- P05 提示词：载量列只填原文明确给出的催化剂载量（mg cm⁻²），溶出量、质量活性、负载百分比等不填这一列（第六段实测 Ir 溶出的 "10" 被填进载量列）。

## 6. 导出（services/exports.py，无 LLM）

全部写到 `exports/`，可覆盖同名导出物，不改真源；每个导出返回生成的路径清单。

| 导出 | 函数 | 规则 |
|---|---|---|
| BibTeX | `export_bib(ctx, sel) -> Path`（`exports/library.bib` 或 `exports/<名>.bib`） | R19；`entry_type` 决定 `@article/@inproceedings/@book/@misc`；作者用 `authors_full` 以 ` and ` 连接，缺则用 `authors`；特殊字符转义、保大小写花括号（`test_bib_export_roundtrip_with_braces`：不引新依赖，测试里用 `papernest.migrate.legacy_parse` 已有的 bib 解析器读回比对；服务代码不 import `migrate`）；有卷期页就写 `volume/number/pages` |
| RIS | `export_ris(ctx, sel)` | LEGACY_MAP `export_for_endnote` 一行的字段；DOI 为缺失占位值时不写 DO/UR；作者 `AU  - 姓, 名`：有结构化姓名（Crossref 来源）按结构化，否则原样输出整串，不猜姓（`test_author_names_not_split_by_last_word`；若 `Paper` 尚无结构化姓名字段，本阶段**不加字段**，只做"不猜"那一半，并在 STATUS 记待决定） |
| 文件夹 | `plan_export_folder(ctx, sel, dest)` / `apply_export_folder` | `export_referable_folder` 规则；`sel.is_empty()` 拒绝；`dest` 必须在库外或 `exports/` 下；只复制；缺失文件列警告 |
| 可读笔记 | `export_readable(ctx, sel)` → `exports/readable/<ck>.md` | R06 折行（宽度 `note.readable_wrap`），frontmatter 按结构化解析的边界（`test_make_readable_frontmatter_boundary`） |
| INDEX | `export_index(ctx)` → `exports/INDEX.md` | R20 行格式，"共 N 篇"来自索引（`test_index_count_with_digit_leading_citekeys`）；`|` 转义（`test_index_export_escapes_pipes`） |
| KEYWORDS | `export_keywords(ctx)` → `exports/KEYWORDS.md` | `build_keyword_index` 一行的三节格式；计数来自索引，同次数按字典序（`test_keyword_index_counts_from_structured_lists`） |
| xlsx | `export_xlsx(ctx, sel)` → `exports/<名>.xlsx` | 列：citekey、标题、作者、期刊、年份、DOI、类型、体系、tags、keywords、status、rating；首行冻结；列宽按内容截到 60 |

## 7. 维护（services/maintenance.py，无 LLM，全部 plan/apply）

一律在库写锁内、先暂存后替换；任一步失败按已执行步骤逆序回滚（扩展 `Library.commit_files` 支持"移动"与"删除进回收区"两种条目，回滚测试用故障注入）。删除一律进 `.papernest/trash/`。

### 7.1 删除 `plan_delete(ctx, citekeys)` / `apply_delete`

- 文件集合只用 `Library.files_of`（精确匹配，`test_remove_does_not_delete_prefix_siblings`）。
- 同时：入库台账里该 citekey 的行改 `excluded`（R38，重跑同一来源不再入库）；`performance.csv` 里该篇的行移入回收区目录里的 `performance_removed.csv`；其他笔记 `related` 里去掉它；`topics/` 里的 `[[ck]]` 不改，只在结果里列出（悬空引用由 doctor 报告）。
- 一次超过 5 篇时，预览结果标 `needs_confirmation=true`，CLI 在 `--apply` 时还要 `--yes`，API/MCP 要 `confirm=true`（R17）。

### 7.2 改名 `plan_rename(ctx, old, new)` / `apply_rename`

一次事务改全（`test_rename_updates_every_location`）：笔记文件名与 frontmatter `citekey`、papers 主文件与 SI 与 `si_files`、`text/`、台账 `citekey`、性能行 `citekey` 与 `row_id`、全库笔记 `related`、全库笔记正文与 `topics/` 里的 `[[old]]`。引用替换只匹配完整 citekey（`test_rename_text_replacement_respects_citekey_boundaries`）。`new` 经 `core.citekey` 校验，撞名（大小写不敏感）报 `citekey_exists`。

### 7.3 换期刊缩写 `plan_rename_journal_abbr(ctx, old_abbr, new_abbr)`

改词表里该期刊的 `abbr`，并对 citekey 第二段等于 `old_abbr` 的每篇做 7.2（只匹配 `^\d{4}-<old>-` 位置）。整体一个事务。

### 7.4 合并 `plan_merge(ctx, winner, loser)` / `apply_merge`

`resolve_duplicate` 规则（R16）：winner 缺 DOI 而 loser 有效则取 loser 的；winner keywords 空则取 loser 的；`si_files` 并集，loser 的 SI 文件改名成 winner 的下一个 SI 名后移入（`test_merge_duplicate_si_references_not_dangling`）；其余字段保留 winner；loser 其余文件进回收区；全库引用 `loser` 改成 `winner`（同 7.2 的替换）；台账 loser 的行改指 winner。合并后跑一次 doctor 的 SI 与引用检查，有问题回滚。

### 7.5 表征方法归一 `plan_normalize_characterization(ctx, sel)`

对选中笔记逐项 `Vocab.normalize_characterization`（含前缀变体，`test_characterization_prefix_variants_normalized`）；只改能映射的项；映射不上的列在结果里并以 `unreviewed` 进词表候选，笔记保留原文（`test_unmapped_prefix_not_in_frontmatter`）。

### 7.6 清理 inbox `plan_clear_inbox(ctx)` / `apply_clear_inbox`

列出 inbox 里的文件与子目录，`apply` 全部进回收区（`test_inbox_clear_goes_to_trash_with_confirmation`），需要与 7.1 相同的确认。

### 7.7 回收区

`list_trash(ctx)`、`plan_restore(ctx, trash_id)` / `apply_restore`（`Library.restore` 已有；目标已存在的文件报 `file_exists` 不覆盖）。清空回收区**不提供**（永久删除留给用户在文件管理器里做）。

## 8. 三入口

按 06 第 2 节模式补齐，并把下表加进 `test_interface_parity.py`：

| 服务 | CLI | REST | MCP | 任务 |
|---|---|---|---|---|
| 引文献 | `cite <文字> [--paragraph] [--keywords] [选择器选项]` | `POST /cite` | `cite` | 是 |
| digest | `topic digest <选择器>` | `POST /topics/digest` | `topic_digest` | |
| 起草 | `topic draft <名> <选择器>` | `POST /topics/{name}/draft` | `topic_draft` | 是 |
| 列/读/检查/保存 | `topic list/show/check/save` | `GET /topics`、`GET /topics/{name}`、`POST /topics/check`、`PUT /topics/{name}`（plan/apply） | `topic_list`、`topic_show`、`topic_check`、`topic_save` | |
| docx | `topic docx <名>` | `POST /topics/{name}/docx` → 返回文件下载地址 `GET /exports/{path}` | `topic_docx`（返回路径） | |
| 重生成 | `paper regenerate <选择器> [--include-read]` | `POST /regenerate/plan`、`POST /regenerate` | `paper_regenerate` | 是 |
| 性能抽取/查询 | `perf extract`、`perf query` | `POST /performance/plan`、`POST /performance`、`GET /performance` | `perf_extract`、`perf_query` | 抽取是 |
| 导出 | `export bib/ris/folder/readable/index/keywords/xlsx` | `POST /exports/{kind}`；`GET /exports/{path}` 下载 | `export`（`kind` 参数） | |
| 维护 | `paper delete/rename/merge`、`vocab rename-journal-abbr`、`vocab normalize-characterization`、`inbox clear`、`trash list/restore` | `POST /maintenance/{op}/plan`、`/apply` | `paper_delete`、`paper_rename`、`paper_merge`、`trash_list`（MCP 不给 `inbox_clear`、`rename_journal_abbr`、`trash_restore`） | |

选择器选项在 CLI 统一为 `--citekey`（可多次）、`--tag`、`--journal`、`--top-journals`、`--title-regex`、`--keyword-regex`、`--year-from/--year-to`、`--status`；做成一个可复用的 Typer 参数组。`GET /exports/{path}` 只允许 `exports/` 下的相对路径，规范化后仍须在 `exports/` 内。

## 9. 测试

- 样例：复用 `tests/fixtures/library_small/` 并由 Haiku 补到能覆盖：带 SI 的计算类论文（SI 里有泛函）、`status: read` 的笔记、含 `|` 与 `---` 的标题、两篇互为前缀的 citekey（`X` 与 `X-2`）、性能数据带 `"~80"` 的替身返回、`topics/` 里引用多篇的综述。全部虚构。
- 替身 LLM 按 prompt 模块返回预置 JSON；断言 user 消息内容（选了哪些节、批大小、SI 段）。
- 第 0 节、第 1.3 节、上文点名的回归用例，每条同名测试。
- 维护操作的故障注入：在 `commit_files` 第 k 步抛错，断言库与操作前逐字节一致（对比文件树哈希）。
- 覆盖率：`--cov=papernest.services --cov-fail-under=85` 不降。

## 10. prompt 审读（架构档）

`prompts/cite_segment.py`（P07）、`prompts/cite_judge.py`（P06）、`prompts/topic_draft.py`（P08）、`prompts/performance_extract.py`（P05）写完后单独一个提交，STATUS 里请架构档审读；审读通过前不做第 11 节。

## 11. 真实对比（PLAN 阶段 7 完成标志，需用户同意额度）

旧脚本不能在旧库上跑（旧库只读、旧脚本会写状态文件），因此"与旧系统同一输入对比"以**旧系统已有的产出**为基准，它们都已迁到新库：

1. **性能数据**：从新库 `performance.csv` 里有行的论文随机取 8 篇，复制到临时评估库（含 `text/`），`perf extract --force`（8 次抽取档）。逐行对比：数值一致率、条件绑定、有无编造（Opus 对照原文抽查）。
2. **主题综述**：用新库 `topics/` 里一篇旧综述的筛选口径（从其引用的 citekey 反推 tags/正则，或直接 `--citekey` 列表）跑 `topic draft`（1 次总结档）与 `topic docx`。对比：分组是否合理、引用是否都在库里、有无摘要外内容。
3. **引文献**：由用户给一段自己论文里的正文（或用旧综述里的一段），`cite --paragraph`（约 3–6 次总结档）。用户判断建议是否可用。
4. **重生成**：取 3 篇（1 篇带 SI 的计算类），`paper regenerate --force`（3 次总结档），对比方法要点里计算参数是否因 SI 补全。
5. **导出**：`export bib` 全库与旧库 `library.bib` 按 DOI 对比条目数与字段（不调 LLM）；`export ris` 抽 5 篇用 EndNote 手工导入（用户在场时）。
6. **维护**：在评估库上各跑一次删除、改名、合并、恢复，`doctor` 无新问题。

合计约 8 次抽取档 + 10 次总结档调用。报告与评估库在仓库外，STATUS 只记结论与数字。

**第七段复跑**（第六段第 1、3 项未过）：评估库与输入不变。

- 第 1 项：同一 8 篇（`perf_pick.txt`）`perf extract --force --apply`。看每行有无 `sample` 与 `sample_role`、对照行是否都标 `control`、`perf query --role main` 是否不再混入对照数值、数值仍无编造、载量列不再误填。
- 第 3 项：同一段文字 `cite --paragraph`。对照用户原文里在库的 10 篇（`cite/ref_map.json`），记进候选篇数、判 support 篇数，以及 support 总数里明显不成立的篇数（Opus 抽查理由）。用户判断建议是否可用。

## 12. 切分建议

预计 5–6 个会话：

1. 第 0 节两项 + 第 1 节（选择器、`task_marks`）+ 第 6 节导出。
2. 第 7 节维护（含 `commit_files` 扩展与故障注入测试）。
3. 第 5 节性能 + 第 4 节重生成。
4. 第 2 节引文献 + 第 3 节主题综述（含 docx）；四个 prompt 模块单独提交，等架构档审读。
5. 第 8 节三入口补齐 + 对照测试。
6. 第 11 节真实对比（Haiku 会话跑、Opus 验收）。
