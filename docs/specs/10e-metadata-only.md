# 阶段 10e 规格：只有题录、没有 PDF 的条目

执行档位：Sonnet（第 4 节 P12 提示词由架构档审读；第 8 节界面由架构档复核；第 12 节 ★ 手工验收由架构档主持、用户在场）。
前置：阶段 10c 已验收、网页前端已退役（2026-12-13）。与阶段 10d（扩展自动登录）改的文件基本不重叠（10d 在 `extension/`、`acquire_*`、设置页"浏览器扩展"节；本阶段只在第 6.3 节碰 `acquire_wanted.py`），可并行，各用 worktree。
前置阅读：`docs/DATA_MODEL.md` 第 1、3、4、7、8、10 节；`docs/ARCHITECTURE.md` 第 2、6、7 节；`docs/specs/05-ingest.md`（查重、审核、提交）；`docs/specs/07-knowledge.md` 第 4 节（重生成）；`docs/specs/08-discovery.md` 中 wanted 与查新候选；`docs/specs/10b-web-ingest.md` 第 4 节（另一种"非 PDF 主文件"的先例）；`docs/specs/10c-frontend-redo.md` 第 2、5.2、5.3 节。

## 0. 来由与裁决

用户 2026-12-12（10c 第 7 段验收时）定方向，2026-12-13 本规格会话补定四项（标 ◆）：

- 允许"只有题录、没有 PDF"的条目入库，主要用途是在 Word 里直接引用。
- 来源三处：查新条目一键"只入题录"（详情与批量面板）；粘贴 DOI 时可选直接入库（向 Crossref/OpenAlex 取题录）；导入 RIS/BibTeX 文件（有 DOI 的先核对）。**待下载条目不转**。
- 笔记只按摘要让 LLM 写简版，标"仅据摘要，未读全文"；没有摘要就留空模板。
- 之后拿到 PDF（拖入或下载接住）时按 DOI 认出同一篇，挂到原条目、citekey 不变，收件里问是否按全文重写笔记。
- ◆ 文件导入（RIS/BibTeX，一次可能几百条）**默认只存题录、不调 LLM**；预览里可勾"按摘要写简版笔记"。粘贴 DOI 与查新"只入题录"默认写简版笔记。
- ◆ 题录带来的原文摘要存进笔记的**保留小节"摘要"**（同"研究笔记"的做法），LLM 不改它。
- ◆ "仅据摘要"的标记是 frontmatter 的一个键，界面与可读版导出画横幅；正文里不插提示行。
- ◆ 查新之后两条路任选（用户 2026-12-13 补）：**"只入题录（无 PDF）"**直接建条目，或**"下载 PDF 入库"**（加入待下载，接住后照常入库）；查新结果还可**导出 RIS/BibTeX 文件**（给 Zotero/EndNote 用）。
- ◆ 只有题录的条目可在文献页一键"找 PDF"（加入待下载，下好后自动挂回），也可"附上 PDF…"选本机文件直接挂。

架构档细化与顺带裁决：

- "只有题录"是**笔记的来历**，不是文件的有无：由 `note_basis` 记（第 1.1 节）。主文件本来就可以缺（doctor 以前一律报 warning），本阶段把"有意没有 PDF"与"PDF 丢了"分开。
- 挂回 PDF 不限于题录条目：任何**没有主文件**的非网页条目，PDF 按 DOI 认出后都挂回去（以前判为重复、PDF 留在 inbox）。只有题录条目才另问"按全文重写"。
- `serve.open_browser` 的去留（STATUS"清点失联对话改动"待架构档决定第 1 条）：见第 10 节。
- LEGACY_MAP 回归用例 `test_bib_nested_braces_and_entry_types` 原归属 `papernest.migrate`，但迁移从未读过 bib（旧库 bib 是派生物）。改归本阶段的题录解析器（第 2 节），LEGACY_MAP 同步改。

## 1. 数据模型（库格式 v3）

### 1.1 frontmatter 可选键 `note_basis`

- 取值：`abstract`（笔记由 LLM 仅据摘要写成）| `metadata`（没有摘要或没调 LLM，正文小节为空模板）。**缺省即全文笔记**，全文笔记不写这个键。读入时 `fulltext` 也接受，按缺省处理、写回时不写出。
- 位置：紧跟 `added` 之后（表末），只在非空时写出。
- 谁写：本阶段的题录入库（第 5 节）写 `abstract` 或 `metadata`；重生成按摘要写成功后 `metadata` → `abstract`；按全文写成功后删掉（第 7.1 节）；`paper_edit.clear_note_basis` 删掉（用户手动"去掉仅据摘要标记"）。别的地方不改它。
- 与文件的关系：`note_basis` 不随主文件增删变化。挂上 PDF 后若用户选"保留现有笔记"，它仍是 `abstract`（笔记确实只据摘要）。
- 新增可选键属于格式改动（模型禁止未知键，旧软件读不了）→ `format_version` 升到 **3**，`migrate_v2_to_v3` 只改版本号、不碰笔记（缺键即全文笔记，旧笔记本来就对）。补"从 v2 样例库升级"的测试。

### 1.2 保留小节"摘要"

- 二级标题固定为 `摘要`，内容是题录带来的原文摘要（第 3.3 节清洗后的纯文本，段落间空一行），不经 LLM、不翻译。
- 与"研究笔记"一样按"未知小节"读写（旧软件读写不丢），代码把它作为保留标题特殊对待：只有题录入库写它；LLM 生成、`regenerate`、重新入库、挂回 PDF 都不写、不删、不移动它。按全文重写后仍保留。
- 顺序：配置小节 → 其他未知小节 → `摘要` → `研究笔记`（研究笔记永远最后）。新建笔记时直接按此顺序写出；已有笔记里位置不对不纠正。
- 只在有摘要时写；没有就不出这个小节。
- `[note].sections` 的 `heading` 不得是 `摘要` 或 `研究笔记`：`LibraryConfig` 校验报 `config_invalid`（设置页"库配置"改小节时同样拦）。
- 索引：并入 `notes_fts` 的 `body`（与研究笔记同）。

### 1.3 主文件

- `papers/<ck>.<ext>` 仍是真源，但**可以没有**。DATA_MODEL 第 1 节注明：`note_basis` 非缺省的条目通常没有主文件；缺省的条目没有主文件由 doctor 报 `missing_main_file`。
- `Library.main_file` 不变（返回 `None`）。`Library` 增 `attach_main(citekey, src: Path, *, move: bool) -> Path`：目标 `papers/<ck>.pdf` 已存在时报 `FILE_EXISTS`；只收 `.pdf`；在库级写锁内原子落盘（复制到临时名再 `os.replace`；`move=True` 时成功后删源文件，源在 inbox 内才允许 move）。SI 挂回复用现有入库提交里写 SI 的 `Library` 方法。

### 1.4 index.db

- `papers` 表加 `note_basis TEXT`（全文笔记为 NULL），`schema_version` 加 1（自动重建）。
- `PaperQuery` 加 `note_basis: list[Literal["fulltext","abstract","metadata"]] | None`（`fulltext` 匹配 NULL）。选择器 `PaperSelection`、REST、CLI、MCP 的列表查询同步加这个筛选（CLI `--basis abstract,metadata`）。
- `has_pdf` 口径不变（主文件是 PDF；10c 第 2.5 节）。

### 1.5 state.db（纯增量，state `schema_version` 加 1，不动 `format_version`）

- `ingest_ledger.outcome` 增 `attached`：这个文件被挂到已有条目上（`citekey` 为目标）。
- `review_items.kind` 增 `meta_check`（第 5.4 节）、`fulltext_rewrite`（第 6.4 节）。
- `jobs.kind` 增 `ingest_meta`（登记进 `services/job_kinds.py`，界面中文名"导入题录"）。
- `wanted` 不加列；`citekey` 列在"为库内条目找 PDF"时预先填上目标（第 6.3 节）。

## 2. 题录文件解析（`services/refparse.py`，纯函数，不触网）

### 2.1 接口

```python
class RefRecord(BaseModel):          # 一条题录，字段都已清洗（第 2.4 节）
    index: int                       # 在文件里的序号（从 1）
    line: int                        # 起始行号，报错用
    source_type: str                 # 原始类型：BibTeX 的 entry type（小写）或 RIS 的 TY
    entry_type: EntryTypeName        # 按第 2.5 节映射
    title: str | None
    authors: list[str]               # "名 姓"全名，原文顺序
    year: int | None
    journal: str | None              # 出处，按 entry_type 的含义（DATA_MODEL 第 4 节表）
    doi: str | None                  # 已 normalize_doi；不合法的置 None 并记 warning
    url: str | None                  # 已 normalize_url；doi.org 链接转成 doi，不留作 url
    accessed: date | None            # BibTeX urldate / RIS Y2（只对 webpage 有用）
    volume: str | None; issue: str | None; pages: str | None   # pages 里的 -- 与 – 统一为 -
    abstract: str | None
    keywords: list[str]
    warnings: list[str]

class RefParseResult(BaseModel):
    format: Literal["bibtex", "ris"]
    records: list[RefRecord]
    errors: list[RefParseError]      # {index, line, message}：坏条目跳过，不影响其余

def parse_refs(data: bytes, filename: str = "") -> RefParseResult
```

- 格式判定看内容不看扩展名：去 BOM 与前导空白后，首个非注释行以 `@` 开头为 BibTeX，匹配 `^[A-Z][A-Z0-9]  -` 为 RIS；都不是报 `INVALID_ARGUMENT`（"认不出是 RIS 还是 BibTeX"）。
- 编码：依次试 `utf-8-sig`、`gb18030`；都失败用 `latin-1` 并在结果里加一条 warning。
- 上限：文件 ≤ 5 MB、条目 ≤ 2000，超出报 `INVALID_ARGUMENT`。

### 2.2 BibTeX

- 条目 `@type{key, name = value, …}` 与 `@type(key, …)` 两种定界；类型与字段名不区分大小写。
- 值：`{…}`（**嵌套花括号按层数配对**）、`"…"`（引号内的花括号也配对，`{"}` 不结束）、裸数字、`@string` 宏名、月份宏 `jan`…`dec`；`#` 连接。字段值可跨行，内部空白折叠为单个空格。
- `@string` 收进宏表；`@comment`、`@preamble` 跳过；条目外的文字忽略（BibTeX 本来就允许）。
- 坏条目（花括号不配对、缺逗号）记进 `errors` 后从下一个行首 `@` 续读。
- 字段对应：`title`；`author`（` and ` 分隔，第 2.4 节）；`year`（取 4 位数字）；`date`（biblatex，取年）；出处按类型取 `journal`/`journaltitle` → `booktitle` → `publisher` → `school`/`institution` → `howpublished` → `organization`（第一个非空）；`doi`；`url`；`urldate`；`volume`；`number`/`issue`；`pages`；`abstract`；`keywords`（按 `,` 或 `;` 切）；`eprint` + `archiveprefix = arXiv` 且无 doi 时 url 记 `https://arxiv.org/abs/<eprint>`。

### 2.3 RIS

- 行格式 `TAG  - value`（容忍 `TAG - value`、行尾空白、CRLF）；`ER` 结束一条；不以标签开头的行接到上一个字段后面（空格连接）。
- 字段对应：`TY` 类型；`TI`/`T1` 标题（都有时取 `TI`）；`AU`/`A1` 作者（逐行一个，`A2`/`ED` 编者不取）；`PY`/`Y1`/`DA` 年（取第一个 4 位数字）；出处 `T2` → `JO` → `JF` → `JA` → `BT` → `PB`（`BOOK`、`THES` 先取 `PB`）；`VL`；`IS`；`SP`/`EP` 合成 `SP-EP`（只有 `SP` 时就是 `SP`）；`DO`；`UR`（多条时第一条非 doi.org 的作 url，doi.org 的转 doi）；`Y2` 访问日期；`AB`/`N2` 摘要；`KW` 关键词（逐行）。

### 2.4 清洗

- **LaTeX 解码**（只对 BibTeX）：去掉保护大小写的花括号（`{Ir}O$_2$` → `IrO2`，`{DFT}` → `DFT`）；转义 `\& \% \_ \$ \# \{ \}` 还原；重音 `\'e` `{\"o}` `\~n` `\^a` `` \`a `` `\c{c}` `\v{s}` `\u{a}` `\={a}` `\.{z}` `\H{o}` 及 `\ss \o \O \aa \AA \ae \l \L \i` 转成 Unicode；`$…$` 内去掉 `_`、`^` 与花括号（`$_{2}$` → `2`，`$^{+}$` → `+`；界面不画上下标，10c 已定）；`\textsubscript{x}` `\textsuperscript{x}` `\emph{x}` `\textit{x}` `\textbf{x}` `\mathrm{x}` → `x`；`~` → 空格；`--`、`---` 在标题里 → `–`、`—`。其余未知命令 `\cmd{x}` → `x`，裸 `\cmd` 删去并在该条 warnings 记一次。
- **作者**：`Last, First` → `First Last`；`Last, Jr., First` → `First Last Jr.`；`First Last` 原样；整串被花括号包住的（`{IUPAC Commission}`）视为机构名原样；`others` 丢弃并记 warning。RIS 的 `AU` 同样规则。不猜姓、不拆中日韩姓名。
- **标题**：单行化；去掉末尾的句点（不去 `?`、`!`）。
- **摘要**：第 3.3 节。
- 年份不在 1800–2100 的置 None 并记 warning。

### 2.5 类型映射

| 来源 | → `entry_type` |
|---|---|
| BibTeX `article` | `article` |
| `inproceedings`、`conference`、`proceedings` | `conference` |
| `incollection`、`inbook` | `chapter` |
| `book` | `book` |
| `phdthesis`、`mastersthesis`、`thesis` | `thesis` |
| `online`、`electronic`、`www`，或 `misc` 带 `url` 且无 doi/eprint | `webpage` |
| `misc`/`unpublished` 带 arXiv/bioRxiv/ChemRxiv 线索（eprint、出处或 doi 前缀 `10.48550`、`10.1101`、`10.26434`） | `preprint` |
| 其余（`techreport`、`manual`、`misc` …） | `other` |
| RIS `JOUR`、`JFULL`、`EJOUR`、`MGZN` | `article` |
| `CPAPER`、`CONF` | `conference` |
| `CHAP` | `chapter` |
| `BOOK`、`EBOOK`、`EDBOOK` | `book` |
| `THES` | `thesis` |
| `UNPB`（含上述预印本线索） | `preprint`；否则 `other` |
| `ELEC`、`WEB`、`BLOG` | `webpage` |
| 其余 | `other` |
| Crossref `journal-article` | `article`（`posted-content` → `preprint`，`proceedings-article` → `conference`，`book-chapter` → `chapter`，`book`/`monograph`/`edited-book` → `book`，`dissertation` → `thesis`，其余 `other`） |
| OpenAlex `article` / `review` / `preprint` / `book-chapter` / `book` / `dissertation` | 同名或对应项，其余 `other` |

核对成功（第 3.2 节）时 Crossref 的类型优先于文件里的类型；写简版笔记时 LLM 只能在 `article` 与 `review` 之间改判（第 4 节）。

## 3. 题录的取得与核对（`services/ingest_meta.py`）

### 3.1 三种来源统一成候选

```python
MetaSource = Annotated[DoiSource | HitSource | FileSource, Field(discriminator="kind")]
DoiSource:  {kind: "doi",  dois: list[str]}                     # 粘贴；按空白切分，归一去重
HitSource:  {kind: "hit",  run_id: str, keys: list[str]}        # 查新候选
FileSource: {kind: "file", path: str} | {kind: "file", data_b64: str, filename: str}   # REST 上传用后者
```

每个候选有稳定的 `key`：`doi:<doi>`、`hit:<run_id>:<key>`、`file:<index>`。

### 3.2 核对规则（在任务里做，第 5.3 节）

- **DOI 粘贴**：Crossref `by_doi` → 查不到再 OpenAlex `work_by_doi` → 都查不到判"查无此 DOI"（不建条目，没有标题可用）。网络失败记 `failed`（可重试）。
- **查新候选**：已有 OpenAlex 的题录与摘要；有 DOI 时再查 Crossref，用它补卷期页、作者、出处并核对标题；查不到就用 OpenAlex 的。没有 DOI 的候选直接用 OpenAlex 的。
- **文件条目有 DOI**（"先核对"）：Crossref → OpenAlex 取记录，与文件标题比相似度（`textsim.title_similarity`，阈值 `[ingest] crossref_title_threshold`，默认 0.90）：
  - ≥ 阈值：**用查到的题录**（标题、作者、年、出处、卷期页、类型），文件只补查到记录里为空的项（摘要、url、关键词）。
  - < 阈值：进审核 `meta_check`（`reason: doi_mismatch`），两边题录都放进 payload，由用户选"按查到的"、"按文件的（整条用文件题录，DOI 也保留文件里的；10e 验收裁决，原为去掉 DOI）"或"跳过"。
  - 都查不到或网络失败：按文件题录入库，DOI 保留，条目 warnings 记"DOI 未核实：<原因>"。
- **文件条目无 DOI**：按文件题录入库，不查标题（避免几百次检索；以后可用 `paper enrich` 补）。

### 3.3 摘要

- 取用顺序：来源自带（文件 `abstract`/`AB`、查新候选的 `abstract`）→ Crossref 记录的 `abstract` → OpenAlex 记录的摘要。只在前一项为空时才看后一项；**为了摘要而单独多发的 OpenAlex 请求只在"写简版笔记"勾选时发**（只存题录时用手上已有的，不额外请求）。
- 清洗：去 JATS/HTML 标签（`<jats:p>` 等，段落边界保留为空行）、实体解码、空白折叠；去掉开头的 `Abstract`/`ABSTRACT`/`摘要` 字样；少于 50 个字符的视为没有。

### 3.4 查重

- 与 PDF 入库同一个 `services.dedupe.check(doi, title, url)`（DOI 完全相同、网址完全相同、标题相似三层）。
- `duplicate` → 不建条目，结果记 `duplicate`（命中 citekey）；查新候选按命中把状态记为 `in_library`。
- `suspect` → 进审核 `meta_check`（`reason: suspect_duplicate`），决定"仍然入库"或"跳过"。
- 同一批里两条 DOI 相同或标题相似 ≥ 阈值：只留第一条，其余记 `duplicate_in_batch`。

## 4. 按摘要写简版笔记（P12，`prompts/abstract_note.py`）

- 新提示词 P12（LEGACY_MAP 的 P01–P11 已占用编号），`PROMPT_VERSION = "abstract_note/1"`，用**总结档**（`model_summarize`，与 P01 一致）。由架构档审读后才可合入。
- system：沿用 P01 的课题背景（`profile.md`）、标签词表、表征方法词表、笔记语言注入方式；明确"你只看到题录与摘要，没有全文"。
- user：标题、作者（前 10 位）、年、出处、`entry_type`、摘要；没有摘要时只给题录，并说明"没有摘要，只按标题判断"。
- 返回模型 `AbstractExtraction`（pydantic 校验，失败重试一次，同 `complete_json`）：
  - `condensed_title`、`journal_abbr`（建议，规则同 P01）、`entry_type`（只许 `article`/`review`，且只在来源类型是这两者之一时采纳）、`type`、`tags`（1–4，取自词表）、`keywords`（5–10）、`methods`、`characterization`、`system`、`sections`。
  - `sections` 只许三个 id：`summary`、`problem_conclusion`、`relevance`（以 `[note].sections` 里存在的为准；配置里没有的 id 忽略）；其余配置小节由代码写成空串。没有摘要时 `sections` 必须全空。
  - 规则写进提示词：不得编造摘要里没有的数值、样品名、表征方法；摘要没说的方法与表征留空。
- 结果：有摘要 → `note_basis: abstract`；没摘要 → `metadata`（LLM 只用来定 citekey、标签、关键词等）。
- 缓存：`extract_cache` 以 `sha256(user 消息)` 为键（题录条目没有源文件哈希），续跑与审核裁决后复用。

### 4.1 不调 LLM 时（"只存题录"）

- `note_basis: metadata`；正文按 `[note].sections` 写全部空小节，有摘要时加 `摘要` 小节。
- `tags: []`，`keywords` 取文件里的关键词（去重，最多 10 个），`type: null`，`methods`/`system` 空串，`characterization` 空。
- citekey：提炼标题用现有 `_fallback_condensed(title)`（去停用词取前 5 个词）；出处缩写：词表有就用 → 非 `article`/`review` 用第 0.1 节固定词 → 期刊名的 Crossref 短名（`journal_short`）去掉非字母数字 → 期刊名各实词首字母大写拼接（`Journal of Membrane Science` → `JMS`）；后两种按 unreviewed 收编进 `journals.yaml`，与已有缩写冲突时 citekey 中段写 `unknown` 并在结果 warnings 里记一条（不进审核，几百条导入不能卡在缩写上；用户可事后用 `maintenance.rename` 或词表改）。

## 5. 服务与任务

### 5.1 计划（同步，不触网、不调 LLM）

```python
def plan_ingest_meta(ctx, source: MetaSource, *, write_notes: bool | None = None) -> MetaPlan
```

- `write_notes` 缺省：`file` → False，`doi`/`hit` → True。
- 做的事：解析文件（第 2 节）/ 归一 DOI / 读查新候选；用**手上已有的**题录做一次本地查重（DOI 与网址完全相同为 `duplicate`；标题相似留到任务里做，因为 DOI 粘贴此时还没有标题）；统计。
- `MetaPlan`：`plan_id`；`items: list[MetaPlanItem]`（`key`、`title`（DOI 粘贴为 null）、`year`、`journal`、`doi`、`entry_type`、`has_abstract`、`verdict: new | duplicate | invalid`、`match`、`reason`、`warnings`、`selected_default`）；`parse_errors`；`write_notes`；`llm_calls`（= 选中条数 × [write_notes]）；`network_calls_estimate`。
- 查新候选中状态已是 `in_library`/`wanted`/`dismissed` 的：`wanted` 的判 `invalid`（"待下载条目不转"），其余照状态判 `duplicate`/`invalid`。
- 计划存 `.papernest/cache/meta/<plan_id>.json`，1 小时有效（同 10b `ingest_web` 的做法：过期报 `INVALID_ARGUMENT` 并提示重新预览）。上传的文件内容随计划存下，任务不再读原路径。

### 5.2 执行

```python
def apply_ingest_meta(ctx, plan_id: str, selected: list[str] | None = None,
                      *, write_notes: bool | None = None, confirm: bool = False) -> JobRecord
```

- `selected` 缺省为 `selected_default` 为真的项。`write_notes` 可覆盖计划里的值。
- LLM 调用数 > 20 且未 `confirm` → `CONFIRMATION_REQUIRED`（与引文献等现有口径一致，`details` 带调用数）。
- 提交任务 `ingest_meta`（后台执行器，可取消、可续跑：续跑时已建条目的候选按查重判 `duplicate` 跳过）。

### 5.3 任务逐条

1. 取题录与核对（第 3.2 节）→ 摘要（第 3.3 节）→ 查重（第 3.4 节）。需要人判断的进 `meta_check`，继续下一条。
2. `write_notes` 时调 P12；LLM 失败（重试后仍失败）记 `failed`，不建条目（可重试，不落半成品）。
3. 组装笔记：复用 `ingest_commit` 的 `build_citekey`、`build_note`、`Vocab.absorb_characterization` 与标签归一（不另写一套）；`status: unread`、`rating: null`、`added` 为当前时间、`si_files: []`、`note_basis` 按第 4 节；`url`、`accessed` 按候选（`webpage` 且无 `accessed` 时用导入当天，并记 warning）。
4. 提交：`Library.atomic_write` 写笔记（**不写** `papers/`、`text/`）；`triage` 插一行（收件"新入库"，与 PDF 入库一致）；查新候选状态记 `in_library`、`matched_citekey`、`matched_by = "meta_ingest"`。
5. 进度每条一报；结果 `MetaIngestReport`：`created`（citekey、标题、note_basis、warnings）、`duplicates`、`reviews`（item id）、`failed`（key、原因）、`invalid`、`llm_calls`。

### 5.4 审核 `meta_check`

- payload：`reason`（`doi_mismatch` | `suspect_duplicate`）、`candidate`（文件或来源题录）、`found`（查到的记录，仅 `doi_mismatch`）、`match`（命中 citekey 与相似度，仅 `suspect_duplicate`）、`write_notes`、`similarity`。
- 决定（`services.review.resolve`）：`{"action": "skip"}`；`{"action": "ingest", "use": "found" | "candidate"}`（`use` 只对 `doi_mismatch` 有意义；`candidate` 时整条用文件题录，DOI 保留）。`ingest` 同步建条目（若 `write_notes` 则调一次 P12，与 PDF 审核裁决后调 LLM 的口径相同）。

## 6. 之后拿到 PDF

### 6.1 自动挂回（入库流水线）

- 现有入库在两处判重复：`prepare_main` 的首页 DOI 本地命中（LLM 之前），`finalize_paper` 的查重结果 `duplicate` 且 `layer = doi`。两处都改为：命中的条目**没有主文件**且 `entry_type != webpage` → 结果 `attached`，不再是 `duplicate`。
- `attached` 做的事（同一写锁内）：`Library.attach_main` 把 inbox 里的 PDF 移成 `papers/<ck>.pdf`；写 `text/<ck>.txt`（已抽出的文字）；本次带的 SI 按现有规则写成 `papers/<ck>_SI*.pdf` 并更新 `si_files`；**笔记其他字段不改**（citekey、题录、标签、正文都不动；卷期页为空也不从 PDF 侧回填——那是 `paper enrich` 的事）；`ingest_ledger` 记 `attached` + citekey；相关 wanted 记 `ingested`。
- 条目 `note_basis` 非缺省 → 开审核 `fulltext_rewrite`（第 6.4 节）。全文笔记丢了 PDF 再挂回的不开。
- 标题层命中（`suspect`）而命中条目没有主文件：照旧开 `duplicate` 审核，但决定多一个 `{"action": "attach"}`（"挂到这一篇"），只在命中条目仍无主文件时可选；执行同上。
- 入库报告与收件"入库结果"里 `attached` 显示为"已挂到 <citekey>"。
- 同一 DOI 对应多篇（doctor 的 `duplicate_doi`）时不自动挂，开 `duplicate` 审核让用户选。

### 6.2 手动"附上 PDF…"

```python
def plan_attach_pdf(ctx, citekey: str, path: Path) -> AttachPlan
def apply_attach_pdf(ctx, plan: AttachPlan) -> AttachResult
```

- 条目已有主文件 → `FILE_EXISTS`；`webpage` → `INVALID_ARGUMENT`；文件不是 PDF（看文件头）→ `INVALID_ARGUMENT`。
- 计划：抽首页 DOI；与条目 DOI 不同（两边都有）时计划里给 `warning: doi_differs`（不拦，用户确认即可）；扫描件给 `warning: scanned`（照挂，`text/` 不写）。
- 执行：同第 6.1 节"`attached` 做的事"，但源文件**复制**不移动（用户本机任意位置的文件不删），台账记 `attached`；`note_basis` 非缺省时开 `fulltext_rewrite`，返回其 id 以便界面就地追问。

### 6.3 "找 PDF"（加入待下载）

- `wanted_for_paper(ctx, citekey) -> WantedAddResult`：条目必须有 DOI（否则 `INVALID_ARGUMENT`"没有 DOI，无法下载，请用'附上 PDF'"）且没有主文件；加入 wanted，`citekey` 预填为该条目，`title`/`journal`/`year`/作者取笔记。
- `wanted_from_dois`、`wanted_from_hits` 的跳过规则改：命中库内条目但该条目**没有主文件**（非网页）时**不跳过**，照常加入并预填 `citekey`。
- `reconcile_wanted` 改：按 DOI 在库判 `ingested` 的兜底分支，只在命中条目**有主文件**时成立；台账 `attached` 与 `ingested` 同样处理。
- 下载接住后走普通入库 → 第 6.1 节自动挂回。

### 6.4 审核 `fulltext_rewrite`

- payload：`citekey`、`pdf_name`、`note_basis`、`pages`（PDF 页数）、`char_count`。
- 决定：`{"action": "rewrite"}` → 提交 `regenerate` 任务，参数为该 citekey、`force=True`、`include_read=True`（用户明确要重写），审核条目随即 `resolved`（任务失败不回滚审核，重生成自己记失败，可在任务里重试）；`{"action": "keep"}` → `resolved`，笔记不动。`dismiss` 等同 `keep`。

## 7. 其他服务的适配

### 7.1 重生成（`services/regenerate.py`）

- 文字来源顺序：`text/` → 主文件 PDF → **`note_basis` 非缺省且有 `摘要` 小节 → P12** → 都没有判 `no_text` 跳过（与现状同）。计划里 `RegenTarget.text_source` 增 `abstract`。
- 按全文（P01）写成功：删掉 `note_basis`；按摘要（P12）写成功：`metadata` → `abstract`（有摘要时）。
- 合并规则补一条：旧笔记 `tags` 为空时采用 LLM 给的标签（经词表归一）；非空时照旧不动。（只存题录的条目第一次重生成就能有标签。）
- `摘要` 小节同 `研究笔记` 一样原样保留。
- 输入哈希（续跑标记）对 P12 用 P12 的 `PROMPT_VERSION`。

### 7.2 doctor

- `missing_main_file`（warning）只报 `note_basis` 缺省的非网页条目。
- 新增 `metadata_only`（info）："N 篇只有题录（没有 PDF）"，列 citekey。
- 新增 `abstract_note_with_pdf`（info）："N 篇已有 PDF，但笔记仅据摘要，可按全文重写"。
- 设置页"维护"的分组与中文文案同步（`interfaces/gui/settings_data.py`）。

### 7.3 其他

- **导出**：BibTeX/RIS/Excel/CSL 只用题录，不受影响；可读版笔记在标题下加一行"> 仅据摘要，未读全文"（`abstract`）或"> 只有题录，还没有笔记"（`metadata`）；文件夹导出遇无主文件的条目照常出笔记、报告里计"N 篇没有 PDF"。
- **引文献**：候选照常参与；结果行带 `note_basis`，界面标"仅据摘要"。P06/P07 不改。
- **性能数据**：`note_basis` 非缺省且无 `text/` 的条目计划里跳过（原因"只有题录"），不调 LLM。
- **主题综述、Word**：不受影响（Word 只要题录）。
- **查新结果导出 RIS/BibTeX**：`discovery_export.export_refs(ctx, run_id, fmt, keys=None) -> Path`，写到 `exports/discovery/<领域>-<日期>.ris|.bib`（经 `Library.atomic_write`）；条目由候选题录（OpenAlex：标题、作者、年、出处、DOI、落地页网址、摘要）转成 `PaperRow` 形状后复用 `services/exports.py` 的 `render_ris_entry`/BibTeX 渲染（不另写一套；BibTeX 键用 `doi` 或 `openalex` 号，候选还没有 citekey），RIS 另写 `AB`、BibTeX 另写 `abstract`。导出的文件能被本阶段的 `refparse` 读回（测试往返）。
- **`paper_edit.clear_note_basis(ctx, citekey)`**：删掉 `note_basis` 键（用户自己读完全文、手改过笔记时用）；走现有 `paper_edit` 的写法与预览约定。
- **overview / inbox_feed**：总览计数加 `metadata_only`；收件"待审核"含两种新审核。

## 8. 桌面界面

- **文献页**（10c 第 5.2 节）：
  - 筛选胶囊加"仅题录"（`note_basis ∈ {abstract, metadata}`），与"有 PDF"互斥显示（选一个时另一个置灰）。
  - 表格标题格前加灰色小标"题录"（`abstract` 与 `metadata` 同一个标）。
  - 详情顶部横幅（主题色浅底，不用警告色）：`abstract` → "仅据摘要，未读全文"；`metadata` → "只有题录，还没有笔记"。已有 PDF 时横幅右侧按钮"按全文重写笔记"（打开审核里那条 `fulltext_rewrite`；没有则直接提交重生成，先确认）。
  - 按钮行：无主文件时"PDF"按钮换成"找 PDF"（有 DOI 才可点，否则悬停说明）与"附上 PDF…"（选文件 → 预览 → 挂上 → 若开了 `fulltext_rewrite` 就地问"现在按全文重写笔记吗？"，两个按钮"重写"/"先不"）。
  - "更多"菜单加"去掉'仅据摘要'标记"（只在 `note_basis` 非缺省时出现，先确认）。
  - 正文里 `摘要` 小节照常显示（在研究笔记之前）。
- **收件页**（10c 第 5.3 节）：
  - 添加条：拖入 `.ris`/`.bib`（或内容可判定的 `.txt`）不再当普通文件，而是打开"导入题录"对话框；"选择文件"旁加"导入题录…"按钮。
  - "导入题录"对话框：顶部"共 N 条，新 X，已在库 Y，无效 Z"；表格（勾选、标题、年、出处、DOI、判定与原因）；勾选框"按摘要写简版笔记（约 N 次 LLM）"（文件来源默认不勾）；"入库"按钮；超过 20 次 LLM 时再确认一次。
  - 粘贴 DOI 的预览对话框加单选："加入待下载"（默认，现状）/"只入题录（直接入库）"；后者下方同样有"按摘要写简版笔记"勾选框（默认勾）。
  - 查新详情与批量面板：两个并列主按钮"只入题录（无 PDF）"（打开同上对话框，来源为候选）与"下载 PDF 入库"（即现有"加入待下载"，改名；加入后详情里直接给"协助下载"）。批量面板两个按钮都显示所选条数。待下载条目没有"只入题录"。
  - 查新"⋯"菜单与批量面板加"导出 RIS/BibTeX…"（整次运行或所选条目，选格式与保存位置）。
  - 待审核：`meta_check` 两栏对照（文件题录 / 查到的题录，或候选 / 命中条目），按钮"按查到的入库""按文件的入库""跳过"（`suspect_duplicate` 只有"仍然入库""跳过"）；`fulltext_rewrite` 显示条目标题、PDF 页数，按钮"按全文重写"/"保留现有笔记"。
  - 入库结果里 `attached` 显示"已挂到 <标题>"，点击跳到文献页该条。
- **任务对话框**：`ingest_meta` 中文名"导入题录"，结果摘要"新建 X、重复 Y、待审核 Z、失败 W"。
- **使用说明**（`assets/help/`）：03（文献页：仅题录、找 PDF、附上 PDF）、04（收件：导入题录、只入题录、两种审核）、07（下载：已在库条目也可找 PDF）补写；新加一节"只有题录的条目"放在 04 之后。
- `test_gui_static` 继续过；新对话框与横幅的中文按 `cjk-text-centering` 的做法实测居中。

## 9. 三入口对照

| 服务 | REST（前缀 `/api/v1`） | CLI | MCP |
|---|---|---|---|
| `plan_ingest_meta` | `POST /ingest/meta/plan`（JSON：`source`、`write_notes`；文件用 `data_b64`+`filename`，受 `max_upload_mb`） | `papernest ingest meta (--doi D… \| --file F \| --hits RUN:KEY…) [--notes/--no-notes]` 打印计划 | `ingest_meta_plan`（`file` 给本机路径） |
| `apply_ingest_meta` | `POST /ingest/meta/apply` → 202 + job_id | 同上加 `--apply [--yes]`（`--yes` 即 `confirm`） | `ingest_meta_apply(plan_id, selected, write_notes, confirm, apply)` |
| `plan_attach_pdf` / `apply_attach_pdf` | `POST /papers/{ck}/attach/plan`（上传文件）、`/attach/apply` | `papernest paper attach <ck> <PDF> [--apply]` | `paper_attach_plan` / `paper_attach_apply`（本机路径） |
| `wanted_for_paper` | `POST /papers/{ck}/wanted` | 现有 `papernest acquire add` 加 `--citekey <ck>` | 现有 `wanted_add` 加参数 `citekey` |
| `clear_note_basis` | `POST /papers/{ck}/clear-basis` | `papernest paper edit <ck> --clear-basis` | `paper_clear_basis` |
| 审核 `meta_check`、`fulltext_rewrite` | 现有 `POST /review/{id}/resolve` | 现有 `papernest review resolve` | 现有 `review_resolve` |
| 查新结果导出 RIS/BibTeX（第 7.3 节） | `POST /discover/runs/{id}/export-refs`（`format`、`keys` 可选）→ 文件路径 | `papernest discover export <run> --format ris\|bibtex [--keys …]` | `discover_export_refs` |
| 列表筛选 `note_basis` | `GET /papers?basis=abstract,metadata` | `papernest paper list --basis …` | 现有 `paper_list` 加参数 `note_basis` |

- OpenAPI 快照 `docs/openapi.json` 再导出；`test_openapi_snapshot` 过。
- MCP 工具描述写明"只入题录"会调 LLM（若 `write_notes`）、会建条目。

## 10. 顺带裁决：`serve.open_browser`

网页前端退役后 `serve` 已无页面可开。裁决：

- `ServeCfg` 删掉 `open_browser` 字段；`UserConfig` 读入时**静默丢弃**旧文件里的 `serve.open_browser`（`model_validator(mode="before")`，不报错、不告警），下次写回用户配置时自然消失。
- `papernest config` 的显示去掉"打开浏览器"一行。
- `serve --no-browser` 保留为隐藏、无效果的选项（旧脚本不报错），不再计划删除。
- 补测试：带 `open_browser = false` 的旧用户配置能读入、写回后没有这个键。
- 用户配置不是库格式，不动 `format_version`；DATA_MODEL 不涉及（用户配置定义在规格 06）。

## 11. 测试（pytest，全部替身，不触网、不调真 LLM）

- **解析**：`test_bib_nested_braces_and_entry_types`（LEGACY_MAP 回归用例，改归 `services.refparse`）：嵌套花括号 `{Ir}O$_2$`、`{DFT}`、引号定界值、跨行字段、`@inproceedings`/`@book`/`@misc`/`@phdthesis`/`@online`、`@string` 与 `#`、月份宏、坏条目跳过续读。另：RIS 续行、多 `AU`、`SP`/`EP`、doi.org 的 `UR`、CRLF、GBK 编码文件、BOM、格式判定失败、超限；作者各写法；LaTeX 解码每类至少一例；类型映射表逐行。
- **样例文件**：`tests/fixtures/refs/` 放虚构的 `sample.bib`（约 15 条，覆盖上面各项）与 `sample.ris`（约 10 条，模仿 EndNote 与 Zotero 两种导出口味）。不用真实文献的题录整段（标题、作者全部虚构）。
- **核对与查重**：DOI 命中且标题一致 / 不一致（进 `meta_check`）/ 查不到（保留 DOI、记 warning）/ 网络失败；无 DOI 不查网；库内重复、批内重复、标题疑似重复。
- **摘要**：JATS 清洗、取用顺序、只存题录时不额外请求 OpenAlex（替身计数为 0）。
- **笔记**：P12 返回校验（多余小节 id 被拒、没摘要时 sections 非空被拒）；`note_basis` 写法；`摘要` 小节位置与研究笔记的相对顺序；不调 LLM 时的 citekey 与缩写回退（含冲突写 `unknown`）。
- **数据模型**：`note_basis` 往返（缺省不写出、`fulltext` 读入后不写出）；v2 → v3 迁移（笔记字节不变、版本号变、备份在）；`[note].sections` 用保留标题报 `config_invalid`；index 新列与筛选。
- **挂回**：首页 DOI 命中无主文件条目 → `attached`（PDF 移入、text 写出、笔记字节除 `si_files` 外不变、台账、wanted 记 ingested、开 `fulltext_rewrite`）；命中有主文件的仍是 `duplicate`；全文笔记缺 PDF 挂回不开审核；网页条目不挂；同 DOI 多篇不自动挂；`duplicate` 审核的 `attach` 决定；手动附上（复制不移动、DOI 不同警告、已有主文件拒绝）。
- **wanted**：库内无主文件条目可加入且预填 citekey；`reconcile_wanted` 不再把"DOI 在库但没 PDF"误判为 ingested。
- **重生成**：来源顺序；P12 路径；全文写成功删 `note_basis`；空标签补齐；`摘要` 保留。
- **doctor**：三个代码的口径。
- **入口**：REST 状态码（计划过期 422、确认 409）；CLI `--json`；MCP 工具清单；OpenAPI 快照。
- **界面**（`tests/gui`）：导入对话框的计数与勾选、粘贴 DOI 单选、横幅与按钮切换、两种审核渲染、任务中文名覆盖（`test_gui_static`）。
- `serve.open_browser` 旧配置读入（第 10 节）。

## 12. 手工验收清单（★ 用户在场，真实库副本 + 真实网络；LLM 用 flash）

在真实库的**副本**上做（`D:\Dev\papernest-library` 本体只读），副本由架构档在验收前复制好。

1. 从 Zotero 或 EndNote 导出一份 ≥ 30 条的 RIS 或 BibTeX（含 ≥ 3 条已在库、≥ 1 条会议论文、≥ 1 条没有 DOI），导入：预览计数对，已在库的判重复；不勾"写笔记"入库，条目出现在文献页"仅题录"筛选里，标题、作者、卷期页正确（抽 5 条对照出版商页面）。
2. 粘贴 3 个 DOI 选"只入题录"（写笔记）：笔记有"摘要"小节与简版总结，横幅"仅据摘要，未读全文"，标签合理；不编造摘要里没有的数据。
3. 查新里对 2 条候选点"只入题录（无 PDF）"：候选状态变"已在库"；另 1 条点"下载 PDF 入库"并协助下载接住入库；把这次查新导出 RIS，Zotero 或 EndNote 能读入。
4. 在 Word 里引用第 1、2 步的条目各一篇，切 ACS 与 GB/T 7714，参考文献表正确。
5. 对一条题录条目点"找 PDF"→ 协助下载（或扩展自动下载）接住：挂到原条目，citekey 不变，收件"待审核"出现"按全文重写"；选"按全文重写"后横幅消失、笔记七节齐全、"摘要"小节仍在。
6. 对另一条用"附上 PDF…"选本机文件：本机原文件仍在；选"先不"，横幅仍在，详情出现"按全文重写笔记"按钮。
7. 体检：只有题录的条目不再报"没有主文件"，改为 info 计数；第 6 步那条出现在"已有 PDF 可按全文重写"里。
8. 导出 BibTeX 后在 EndNote 或 Zotero 重新导入第 1 步的几条，字段与导入前一致。

## 13. 切分（执行档 Sonnet，每段一个对话或子代理；★ 为用户在场）

| 段 | 内容 | 依赖 | 备注 |
|---|---|---|---|
| 0 | 第 1 节数据模型（`note_basis`、保留小节"摘要"、`Library.attach_main`、v3 迁移、index 新列与筛选、state 枚举）；第 2 节解析器与样例文件、回归用例；第 10 节 `serve.open_browser` | — | 纯本地，先做 |
| 1 | 第 3、4、5 节：核对、摘要、查重、P12、计划与任务、`meta_check` | 0 | P12 提示词由架构档审读后合入 |
| 2 | 第 6、7 节：自动挂回、手动附上、找 PDF、`fulltext_rewrite`、重生成/doctor/导出/性能数据适配 | 1 | 改动入库提交路径，全量测试必须过 |
| 3 | 第 9 节三入口与 OpenAPI；第 7.3 节查新结果导出 RIS/BibTeX；第 8 节桌面界面与使用说明 | 2 | 界面由架构档复核、截图 `docs/screens/10e-*.png` |
| 4 | ★ 第 12 节手工验收 | 3 | 架构档主持 |

## 14. 验收追加：Word 参考文献表的文字格式（2026-12-14，用户在场定）

用户要求插入 Word 的引用与参考文献表"文字格式"照投稿稿件（JACS 稿：正文 Times New Roman 12 磅、2 倍行距、两端对齐；参考文献每条同正文、悬挂缩进 0.75 cm；小节标题为加粗 14 磅普通段落）。只改文字格式，不改引用样式（CSL）。为对其他文档同样适用，按"跟随文档"做，不写死数值：

- **引用号**：不变（只设上标等字符格式，字体字号跟随所在段落，原本如此）。
- **参考文献表**（`ComDoc.set_bibliography`，每次刷新都套）：先套内置"书目"样式，再照**第一处引用所在正文段**复制段落格式（行距、对齐、段前段后）与字体、字号（取该段第一个字符），另加悬挂缩进 21.25 磅（0.75 cm，左缩进 = 正文左缩进 + 21.25）；先清字符单位缩进。文档里还没有引用时只用"书目"样式。某项被 Word 拒绝时跳过，不影响刷新。
- **"参考文献"标题**（`create_bibliography_at_end` 新建表时）：从文末往前至多 300 段，找一个已有的小节标题（2–40 字、整段加粗、不以句号或冒号结尾、不在表格与控件里），照抄其样式、段落格式与字体；找不到才用"标题 1"。
- 本机 Word 自验（稿件副本，3 条 ACS）：表的段落为 `line=480`、`ind left=425 hanging=425`、`jc=both`，标题与稿件 "Acknowledgments" 相同（加粗 14 磅），与原稿参考文献逐项一致。COM 部分不进 pytest（同第 10 节 `com.py` 惯例，手工验收覆盖）。
