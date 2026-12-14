# 阶段 10f 规格：Word 接管已有参考文献表 ★

> 架构档，2026-12-14。前置：规格 10（第 2、4、5、7、8 节）、10e（只有题录的条目、`ingest_meta`）、10b（网址入库）、10e 第 14 节（参考文献表跟随正文格式）。本规格只增不改 10 的既有行为，第 7 节"转纯文本副本"按本规格第 6 节**修订**（加痕迹）；冲突处以本规格为准。

## 0. 背景与目标

用户的稿件多数不是用本软件写的：正文里是普通上标数字或 `[n]`，文末是手打或别的软件转成文字的参考文献表。10 的"旧文档升级"只认旧系统的 `citemap.json`，对这类稿件无能为力。10f 让软件**接管**这样一份稿件：逐条认出参考文献表里的文献（库里有的对上，没有的只入题录），把正文的引用标记换成本软件的引用控件、原表换成参考文献表控件，之后就能随时换样式、插新引用、自动重排。

用户另提（2026-12-14）：**留痕迹**。接管过的文档本来就带数据部件；"转纯文本副本"也要在副本里留隐藏痕迹，日后对这份副本（例如投稿后返修拿回来的版本）再接管时，按痕迹直接恢复，不靠文字匹配。

**完成标志**（PLAN 阶段 10f）：用户在场，用其 JACS 投稿稿件**副本**（40 条参考文献、上标号含 `4–6` 这类区间）接管，引用与参考文献表和原稿一致；换样式再换回不走样；转纯文本副本后再接管能按痕迹完全恢复。

### 0.1 验收样例的结构（架构档 2026-12-14 用 python-docx 只读检查副本所得，原稿未动）

- 98 段；"References" 一段是 `Normal` 样式（不是标题样式），其后 40 段 `(1) 作者. 标题. 期刊 年, 卷, 页.`（ACS 格式、**没有 DOI**），手打编号、不是 Word 自动编号；之后是图注段落。
- 无域代码、无内容控件。
- 正文上标 run 91 个，其中引用是 `1`、`2,3`、`4–6`、`16–18`、`26,28`、`11,31` 一类（逗号、en dash 区间）；**非引用**上标有化学价态与电荷 `+`、`-2`、`-1`、注册商标 `®`，以及可能的单位指数（`cm2` 一类的 `2`）。
- 第 21–23 条是网页（机构报告，带网址、无期刊）。

由此定下：参考文献标题段不能只认标题样式；引用标记与上标化学式要分开；匹配不能依赖 DOI；网页条目要有出路。

## 1. 范围与取舍

| 问题 | 决定 |
|---|---|
| 支持的正文引用形式 | **上标数字**（`n`、`n,m`、`n–m`、混合，允许空格，连字符 `-` `–` `—` 都认）与**方括号数字**（`[n]`、`[n,m]`、`[n–m]`，复用 10 第 8 节的正则）。不支持作者-年份（`Smith et al., 2020`）与圆括号数字 `(n)`（与公式编号、条目编号混淆），列为以后。 |
| 支持的参考文献表形式 | 参考文献标题段之后连续的编号段落：手打编号 `(n)`、`[n]`、`n.`、`n `，或 Word 自动编号列表（读 `ListString`）。编号必须从 1 起连续；断号、重号列为问题，不执行。 |
| 有其他软件的引文域 | EndNote/Zotero/Mendeley/Word 引文域（10 第 0.2 节六类）存在 → 不接管，提示"先用'转纯文本副本'去掉域，再对副本接管"。 |
| 认文献 | 先 DOI（条目文字里有）→ 再"标题 + 年 + 第一作者姓"对库内全部条目打分（纯函数、无 LLM、不触网）；有把握的自动对上，存疑的给候选，认不出的由用户处理（第 4 节）。 |
| 认不出的出路 | 用户选库里一篇；或"在 Crossref 上找"（按整条文字 `query.bibliographic`，给候选让用户确认）→ 只入题录（10e）；或带网址的"按网址入库"（10b）；或"按这条文字建只有题录的条目"（LLM 拆字段，flash 档）。**被正文引用的条目不允许跳过**（跳过会让编号错位）；没被引用的条目可以跳过（接管后从表里消失，结果里列出）。 |
| 改文档的方式 | 走 plan/apply（大面积改写）。apply 前把磁盘上的原文件另存一份备份；在**原文档**上改（用户要的就是继续在这份稿子里写），全部改动包在一条撤销记录里。 |
| 编号与样式 | 接管时样式默认按标记形式猜：上标 → `american-chemical-society`；方括号 → `[word] default_style`；用户可在预览里改。按首次出现排号与原稿一致时，结果编号不变；不一致的在预览里列出"接管后编号会变的条目"。 |
| LLM | 只有用户对某条点"按这条文字建条目"时调用（flash 档，开发期一律 `deepseek-v4-flash`）；只入题录生成简版笔记沿用 10e。匹配与改文档全程不用 LLM。 |

## 2. 模块与端口

### 2.1 新模块（`services/word/`）

```
adopt.py      plan_adopt / lookup_adopt / apply_adopt（服务入口，对端口编程）
refmatch.py   纯函数：拆参考文献条目文字、对库打分（第 4 节）
markers.py    纯函数：判定上标/方括号标记、展开区间、可疑判断（第 3 节）
trace.py      纯函数：痕迹部件的读写（第 6 节，`store.py` 的姊妹）
```

`headings.py` 加 `is_references_heading_loose(text)`：去掉首尾空白与末尾冒号后，不区分大小写等于 `References`、`Reference`、`References and Notes`、`Notes and References`、`Bibliography`、`Literature Cited`、`参考文献`、`参 考 文 献`，或等于 `[word] bibliography_heading`；**不要求标题样式**（样例里是 Normal）。只在接管时用，10 既有调用点不改。

### 2.2 端口增补（`port.py`，`FakeDoc` 同步实现；纯模块里仍不出现 COM 概念）

```python
class ParagraphText(BaseModel):      # 加一个字段
    list_string: str = ""            # Word 自动编号的显示文字（Range.ListFormat.ListString），无编号为空

class MarkSpan(BaseModel):
    para_index: int
    occurrence: int                  # 该段内同文字、同格式片段的第几次出现（0 起），用 Find 定位
    text: str
    before: str                      # 片段前 15 个可见字符（同段内）
    after: str                       # 片段后 15 个可见字符
    superscript: bool

class BookmarkRef(BaseModel):
    name: str
    para_index: int                  # 起点所在主文段落；不在主文为 -1
    text: str

class DocPort(Protocol):             # 新增方法
    def superscript_spans(self, first: int, last: int) -> list[MarkSpan]: ...
    def replace_span_with_control(self, span: MarkSpan, tag: str, runs: Runs) -> str | None: ...
    def bookmarks(self) -> list[BookmarkRef]: ...
    def add_bookmark_on_control(self, handle: str, name: str) -> None: ...
    def add_bookmark_on_paragraphs(self, first: int, last: int, name: str) -> None: ...
    def replace_bookmark_with_control(self, name: str, tag: str, runs: Runs) -> str | None: ...
    def read_trace(self) -> list[str]: ...       # 痕迹命名空间部件的 XML
    def write_trace(self, xml: str) -> None: ...
    def delete_trace(self) -> None: ...
```

- `superscript_spans`：在段落区间内找**连续的上标 run 片段**（相邻上标 run 合并成一个片段），只返回文字里含数字的片段；COM 实现用 `Range.Find`（`Font.Superscript = True`、`Format = True`、按段落逐段找），不逐字符遍历 run（98 段的稿子也要在 2 秒内）。
- `replace_span_with_control`：按段落 + 出现序号 + 文字再 `Find` 一次定位，核对上标属性与文字一致才替换；对不上返回 `None`（计入结果的"未替换"）。新控件内的上标与否由渲染决定（同 10 第 2.1 节）。
- 方括号标记复用 10 第 8 节的 `find_text_in_paragraph` / `replace_marker_with_control`。
- 参考文献表整段替换复用 `replace_paragraphs_with_bibliography(first, last)`（10 第 8 节），标题段保留。
- 书签名规则见第 6.2 节；`add_bookmark_*` 遇同名先删旧的。

## 3. 找参考文献表与引用标记（`plan_adopt` 的前半，纯算法 + 端口读）

### 3.1 参考文献表

1. 在主文段落里找**最后一个**满足 `is_references_heading_loose` 的段落为标题段（稿件前文偶尔有"References"字样的句子，按整段比较已排除；取最后一个避免目录里的同名项）。找不到 → 计划报 `no_bibliography`，界面提示"选中参考文献表的全部条目后再点'接管'"（此时用选区的段落范围，第 7 节参数 `ref_range`）。
2. 标题段之后逐段读条目：段首匹配 `^\s*[\(\[]?(\d{1,3})[\)\]\.]?\s+`（或 `list_string` 非空且含数字）即为一条，编号取该数字；遇到第一个不匹配的非空段即止（样例里止于图注）。条目内允许 `\x0b` 手动换行；空段跳过但连续两个空段视为结束。
3. 校验：编号从 1 起连续、无重号；条目数 ≥ 1。不通过 → `bad_numbering`（列出断处），不允许执行。
4. 已经有本软件的参考文献表控件 → `already_managed`（这份文档已被接管或用本软件写过，用刷新即可）。

### 3.2 正文引用标记

范围：主文全部段落，**除去**参考文献标题段与条目段（标题段之前的正文、之后的图注、表格、附录都算）。

**上标形式**：对 `superscript_spans` 的每个片段，去空白后匹配 `^\d{1,3}(\s*[,，;]\s*\d{1,3}|\s*[-–—]\s*\d{1,3})*$` 才算候选；展开区间（`4–6` → 4,5,6；区间倒序或跨度 > 50 视为非引用）。全部编号都在 1..N 内才算标记，否则不是。
**方括号形式**：同 10 第 8 节，编号全部在 1..N 内才算。

两种形式都有候选时，取候选多的一种为本稿形式；另一种的候选列为"未处理"（不改）。

**可疑标记**（预览里默认不勾，用户可勾上）：
- 片段紧跟在单位或化学式后：前一个字符是字母，且 `before` 末尾的词属于单位表（`m`、`cm`、`mm`、`nm`、`μm`、`km`、`s`、`g`、`mg`、`kg`、`L`、`mL`、`mol`、`A`、`V`、`W`、`J`、`K`、`Pa`，及其乘除组合如 `mg cm`、`A cm`）；或前一个字符是数字或右括号（如 `10^2`、`(OH)2` 的上标写法）。
- 编号首次出现违反"递增引入"：某编号 k 首次出现时，此前出现过的最大编号 < k − 1（跳号引入）。
- 同一段里与前一个标记之间没有任何字符（两个上标片段紧贴但格式断开）——合并为一个标记，记一条提示，不算可疑。
- 不可疑的直接勾上。预览里每个标记显示 `before` + **标记** + `after`，可逐个勾选。

### 3.3 预览里的编号核对

按勾选的标记、文档顺序模拟"首次出现排号"：若得到的编号与原编号一致，标"编号不变"；否则列出"接管后编号会变"的条目（原 n → 新 m）。这只是提示，不阻止执行（例如原稿把某条首次引用放在图注里）。

## 4. 认文献（`refmatch.py`，纯函数）

### 4.1 拆条目文字

`parse_reference_text(text) -> RefGuess`：去掉编号前缀；抽 DOI（`10\.\d{4,9}/\S+`，去尾标点）、网址（`https?://\S+`）、四位年份（1900–当年+1，取最后一个独立出现的）、第一作者姓（第一个 `,` 或 `;` 之前的末词；GB/T 的"姓 名缩写"取首词；中文作者取前两到三字）、标题候选（按 `. ` 与 `.` 后接大写切段，取长度 ≥ 20 字符的前两段；中文按 `.` `．` `[J]` 切）。不调用 LLM。

### 4.2 打分与判定

对每条，按序：
1. 有 DOI 且库里有该 DOI → **确定**（`by="doi"`）。
2. 对库内每篇算 `score = title_similarity(标题候选, paper.title)` 的最大值（`core.textsim`，已有）；年份相同 +0.05，第一作者姓出现在该篇作者里 +0.05，年份不同 −0.1，封顶 1。
3. 最高分 ≥ 0.92 且比第二名高 ≥ 0.05 → **确定**（`by="title"`）；0.75–0.92 或与第二名差 < 0.05 → **候选**（前 3 名给用户选）；< 0.75 → **认不出**。
4. 两条参考文献对到同一篇 → 两条都降为候选，标"可能重复"。

样例库 + `tests/fixtures/word/refstrings.json`（Haiku 按虚构样例条目生成 ACS、RSC、Nature、Angewandte、APA、GB/T 7714 六种格式的条目文字，含中文、含网页、含无 DOI）做回归：确定的全对，认错率 0。

### 4.3 认不出时的出路（第 7 节 `lookup_adopt` 与 `apply_adopt` 的 `decisions`）

| 动作 | 说明 |
|---|---|
| `match` | 用户在候选或全库搜索里选一篇。 |
| `ingest_doi` | "在 Crossref 上找"：任务 `word_adopt_lookup` 对选中的若干条用整条文字做 `query.bibliographic`（`adapters/crossref` 已有 `search_title` 的同类调用，加一个按整串查询的方法），每条给前 3 个候选（标题、期刊、年、DOI、相似度），用户确认一个 → apply 时按 10e 的"粘贴 DOI 只入题录"路径建条目。 |
| `ingest_url` | 条目里有网址：按 10b 网址入库建网页条目。 |
| `ingest_text` | "按这条文字建只有题录的条目"：LLM 把条目文字拆成 RIS 字段（新 prompt P13，只抽不编，输出过 `RefRecord` 校验）→ 10e `ingest_meta` 路径；`note_basis = abstract`、没有摘要就空模板。 |
| `skip` | 只允许没被任何勾选标记引用的条目。 |

## 5. 执行（`apply_adopt`，任务 `word_adopt`）

前提与 10 第 7 节相同：文档已保存且无未保存改动（`unsaved`）、未受保护；计划过期（文档 `Saved` 变了或段落文字摘要变了）→ `invalid_argument`（`details.reason=plan_expired`）。

1. **备份**：把磁盘上的原文件复制为 `<原名>-接管前.docx`（扩展名沿用原文件，重名加 `-2`…，不覆盖）。失败即中止，不改文档。
2. **建条目**：按 `decisions` 依次只入题录 / 网址入库 / 按文字建条目（各自原有服务，计入本任务进度）。任一失败 → 中止，已建的条目保留（结果里列出），文档不改。
3. **改文档**（拿 Word 锁，一条撤销记录"PaperNest：接管参考文献"）：
   - 逐个勾选的标记换成引用控件（`cite_id` 新生成，`keys` = 编号对应的 citekey，按编号升序），登记 `word_cites`；
   - 参考文献条目段落整体换成参考文献表控件（标题段保留，不改其文字与格式）；
   - 写数据部件：样式 = 预览里定的样式；另加 `<adopted at="ISO 时间" from="superscript|bracket|trace"/>`（`store.py` 加该可选元素，读时保留）；
   - 删痕迹部件（若有，第 6 节）；
   - 刷新（10 第 5.3 节；参考文献表格式跟随正文，10e 第 14 节）。
4. **对照报告**：刷新后逐条比较"原条目文字（去编号）"与"新渲染文字"的 `title_similarity`，< 0.9 的列出（多半是库里的题录与原稿写法不同，如作者截断、期刊缩写），供用户核对；不自动改。

结果 `AdoptResult`：备份路径、新建条目（citekey 与来源）、替换的标记数与未替换（定位失败）的、跳过的条目、编号变化、对照报告、警告（修订模式开着等）。

## 6. 痕迹（修订 10 第 7 节"转纯文本副本"）

### 6.1 痕迹部件

自定义 XML 部件，命名空间 `urn:papernest:word:trace:v1`（与在用的 `urn:papernest:word:v1` 分开，免得副本被当成"在管文档"去刷新）：

```xml
<papernest-trace xmlns="urn:papernest:word:trace:v1" version="1" style="american-chemical-society" created="2026-12-14T10:00:00">
  <cite id="3fa9c01b7d2e" keys="2024-JACS-Foo-Bar;2023-Science-Baz" text="2,3"/>
  <ref n="1" key="2024-JACS-Foo-Bar"/>
  <item key="2024-JACS-Foo-Bar" doi="10.1021/jacs.4c00001">{CSL-JSON 快照}</item>
</papernest-trace>
```

- `cite`：每处引用一行（`text` 为转换时的显示文字）；`ref`：转换时参考文献表的编号与条目对应（作者-年份样式时 `n` 为表中顺序）；`item`：同在用部件。
- 只含 citekey、DOI 与公开的书目快照；**不含**库路径、用户名、机器名、时间以外的任何环境信息。读写只在 `trace.py`。

### 6.2 书签

- 每处引用在转换前给控件范围加书签 `PN_<cite_id>`（15 字符，Word 书签名上限 40、须以字母开头），再 `Delete(False)` 去控件留文字，书签随文字保留。
- 参考文献表控件范围加书签 `PN_bib`。
- 书签与部件在 Word 里都看不见、不打印；期刊编辑在 Word 里改稿一般会保留，转 PDF 后消失。

### 6.3 转纯文本副本的改动

- `PlainCopyPlan` 加 `keep_trace: bool = True`（界面"留接管痕迹"复选默认勾，说明"副本里留下看不见的引用记录，日后可把这份副本重新接管；只含文献信息"）；CLI `word plain-copy --no-trace`；REST/MCP 参数 `keep_trace`。
- `keep_trace` 时：先加书签、写痕迹部件，再按原步骤去控件、解除其他软件的域、删在用部件。其他软件的引文域不留痕迹。

### 6.4 按痕迹再接管

`plan_adopt` 先看痕迹部件：

1. 有痕迹 → 模式 `trace`：每个 `PN_<cite_id>` 书签对应 `cite` 行的 keys → 标记（书签文字为空或书签丢失的列为"痕迹缺失"）；`PN_bib` 书签所覆盖的段落 → 参考文献表范围（书签丢失时退回第 3.1 节找表）。
2. 痕迹缺失的标记：退回第 3.2 节按文字找，编号经 `ref` 行映射到 citekey（不做文献匹配）；正文里新增的、痕迹里没有的编号同样按 `ref` 映射，`ref` 里也没有的列为"认不出"。
3. 每个 citekey 按 10 第 2.5 节的顺序解析（库里有 → 用库；按快照 DOI 找到改名后的 → 换新 citekey；都没有 → 预览里列出，可只入题录（快照有 DOI）或用快照渲染）。
4. 执行同第 5 节（备份、改文档、删痕迹部件、写在用部件 `from="trace"`、刷新）。书签在替换后删除。

完成标志里"按痕迹完全恢复"的判据：再接管后数据部件的 `cite` 集合（每处引用的 keys）与转副本前的在用部件逐处相同，参考文献表渲染文字逐条相同。

## 7. 三入口与界面

| 服务 | CLI | REST | MCP |
|---|---|---|---|
| `plan_adopt(ctx, doc, ref_range=None, style=None) -> AdoptPlan` | `word adopt [--doc] [--style] [--ref-range a-b]`（只预览，打印概览、条目对照、可疑标记） | `POST /word/adopt/plan` | `word_adopt_plan` |
| `lookup_adopt(ctx, plan_id, numbers) -> job_id`（Crossref 候选） | `word adopt … --lookup 3,7,21` | `POST /word/adopt/lookup` | `word_adopt_lookup` |
| `apply_adopt(ctx, plan_id, decisions, markers, style) -> job_id` | `word adopt … --decisions file.json --apply` | `POST /word/adopt` | `word_adopt_apply`（描述写明会改用户文档并新建条目） |

- `AdoptPlan` 存进程内（同 10 第 7 节的计划缓存，10 分钟过期），含 `plan_id`、文档摘要、模式（`superscript`/`bracket`/`trace`）、样式猜测、条目对照（每条：编号、原文字、判定 `sure`/`candidates`/`unknown`、候选、被引用次数）、标记列表（含可疑标记与默认勾选）、编号核对、问题（`no_bibliography`、`bad_numbering`、`already_managed`、`has_foreign_fields`）。
- `decisions` JSON：`[{"n": 5, "action": "match", "citekey": "…"} | {"n": 7, "action": "ingest_doi", "doi": "…"} | {"n": 21, "action": "ingest_url"} | {"n": 9, "action": "ingest_text"} | {"n": 40, "action": "skip"}]`；没列的条目按 `sure` 结果；有 `candidates`/`unknown` 而未决定的被引条目 → 拒绝执行（`invalid_argument`，`details.reason=undecided`）。
- **桌面界面**（写作页 Word 卡）：文档无本软件引用、且找到参考文献表或有痕迹时，卡片上出现"接管这份稿件的引用"按钮 → 向导对话框（统一卡片风格，10e 验收第 16 条）：
  1. 概览：找到 N 条参考文献、M 处引用（形式）、痕迹与否、备份将存到哪、样式选择；
  2. 条目对照：左原文字、右库内条目（或候选下拉、"搜索库""在 Crossref 上找""按网址入库""按文字建条目""跳过"），顶部计数"已对上 a / 待定 b"；
  3. 引用标记：只列可疑的与"编号会变"的，带前后文，可勾选；
  4. 执行 → 任务进度 → 结果：备份路径（可打开所在文件夹）、对照报告（可逐条定位到 Word 里那一条）。
- 使用说明加"接管已有稿件"一节；"转纯文本副本"一节补"留接管痕迹"。

## 8. 配置、数据与文档同步

- 不改库格式、不改 state 表结构（`word_cites` 照常写）。无新配置键。
- DATA_MODEL 第 9 节补：数据部件可选元素 `adopted`；痕迹部件命名空间与书签规则（本规格第 6 节）。
- ARCHITECTURE Word 小节补：接管与转副本带痕迹都走 plan/apply；接管会在原文件旁写一份备份（软件对用户文件夹唯一的另一种写入，与纯文本副本同类）。
- 新 prompt P13（`ingest_text`），按 `docs/` 里 prompt 审读流程由架构档审。
- LEGACY_MAP 无对应旧功能，不改。

## 9. 测试（pytest，全部 `FakeWord`，不需要 Word）

- `FakeDoc` 支持：run 级上标、`list_string`、书签（随文字移动、被删文字时消失）、痕迹部件；`superscript_spans` 与 `replace_span_with_control` 的定位语义与 COM 一致（同文字多次出现按序号）。
- `test_word_markers.py`：区间展开（`4–6`、`4-6`、`4—6`、`16–18`、混合 `2,5–7`）、倒序与跨度过大判非引用、电荷 `+`/`-2`/`2+`、`®`、单位 `cm2`/`mg cm-2`/`m2` 判可疑、跳号引入判可疑、紧贴片段合并、方括号与上标并存取多者。
- `test_word_refmatch.py`：`refstrings.json` 六种格式；DOI 优先；同分降候选；两条对同一篇降候选；中文条目；网页条目抽网址；不同年份扣分。
- `test_word_adopt.py`：概览各问题（无表、断号、重号、已在管、有外来域）；`ref_range` 手选；`decisions` 校验（被引条目不许 skip、未决拒绝）；执行顺序（备份失败不改文档、建条目失败不改文档）；一条撤销记录；标记全部替换且 `word_cites` 登记；标题段不动；编号变化提示；对照报告；`unsaved`/`plan_expired`。
- `test_word_trace.py`：痕迹部件读写往返、未知元素忽略；**往返验收用例**：在管文档（ACS）→ 转纯文本副本（`keep_trace`）→ 对副本 `plan_adopt` 得 `trace` 模式 → 执行 → `cite` 集合与参考文献表渲染逐处相同；删掉一半书签后仍能按 `ref` 映射恢复；副本里 citekey 被改名后按快照 DOI 修复；`keep_trace=False` 时副本无书签无部件（10 既有测试不变）。
- 三入口：CLI `word adopt` 预览与 `--apply`、REST 三条路由、MCP 三个工具；`test_interface_parity.py` 补行。
- 界面（pytest-qt，替身服务）：向导四步的切换与"执行"按钮在有未决被引条目时禁用；可疑标记默认不勾。
- `com.py` 新方法不进单测覆盖率，由第 10 节手工验证。

## 10. ★ 验收（用户在场，本机 Word，真实库副本）

前置：第 11 节第 1–3 段完成，pytest、ruff、pyright 全过。**原稿 `D:\Desktop\Manuscript\submit_JACS\Manuscript_1202_H_JACS.docx` 只读**：架构档把它复制到 `D:\Dev\accept10f\`（库外、桌面外），只在副本上做；真实库另做副本 `D:\Dev\papernest-accept10f`，桌面程序打开副本库。LLM 用 deepseek-v4-flash。

1. 打开稿件副本，写作页出现"接管"按钮；概览：40 条、上标形式、样式猜 ACS；`+`、`-2`、`®` 不在标记里；单位类上标（若有）在可疑里默认不勾。
2. 条目对照：库里有的自动对上（抽查 5 条全对）；认不出的走"在 Crossref 上找"只入题录，第 21–23 条网页走按网址入库或按文字建条目；全部决定后执行。
3. 结果：备份文件在；正文每处引用变成控件，编号与原稿逐处一致（用户对照原稿抽查含 `4–6`、`16–18`、`26,28` 的段落）；参考文献表 40 条顺序一致，对照报告里的差异用户认可；Word 一次 Ctrl+Z 撤回全部、再 Ctrl+Y 恢复。
4. 换成 GB/T 7714 顺序编码再换回 ACS：引用与参考文献表与第 3 步逐字相同。
5. 转纯文本副本（留痕迹）→ 打开副本，看起来与原稿一致、无控件；对副本接管 → 概览显示"按痕迹恢复"、无需对照 → 执行 → 与第 3 步的在管文档逐处相同（第 6.4 节判据）。
6. 在副本里删掉一句含引用的话、再把一段含引用的文字复制到别处，再转副本、再接管：删掉的不出现，复制的按书签或 `ref` 映射恢复。

## 11. 切分（执行档 Sonnet）

1. **纯算法**：`markers.py`、`refmatch.py`、`trace.py`、`headings.is_references_heading_loose`、`store.py` 的 `adopted` 元素、`refstrings.json`（Haiku 生成样例）、第 9 节对应单测。不碰端口与 COM。
2. **端口与服务**：`port.py` 增补、`FakeDoc`、`com.py` 新方法、`adopt.py`（plan/lookup/apply）、转纯文本副本加痕迹、Crossref 整串查询、P13、三入口、`test_word_adopt.py`/`test_word_trace.py`；本机 Word 用一份**虚构**稿件（Haiku 用 python-docx 生成，结构仿第 0.1 节）自验 `com.py`。
3. **界面与说明**：写作页按钮与向导、转副本对话框"留接管痕迹"、使用说明、界面测试、截图 `docs/screens/10f-*.png`。
4. **★ 验收**：第 10 节（Opus 主持，用户在场）。

每段按 `CLAUDE.md` 收尾；规格没写清的按最保守做法继续，记进 STATUS"待架构档决定"。
