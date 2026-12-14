# 阶段 10 规格：Word 插入与重排引用

执行档位：Sonnet（第 1 段的样式可行性结论、第 4 段的界面由架构档复核；第 6 段 ★ 手工验收由架构档主持、用户在场）。
前置：阶段 9 已完成。
前置阅读：`docs/ARCHITECTURE.md` 第 2、5、6、7 节；`docs/DATA_MODEL.md` 第 2、3.2、4、5、8、9、10 节；`docs/specs/07-knowledge.md` 第 1.1、2 节（选择器与引文献，本阶段复用）；`docs/specs/09-frontend.md` 第 3、6.5、6.8 节；`docs/LEGACY_MAP.md` 1.1 中 `word_insert_citation`、`word_auto_cite` 两行，第 2 节 Word 两行，R11，回归用例 `test_word_*` 四条与 `test_author_names_not_split_by_last_word`。

目标：在用户已打开的 Word 文档里插入"带身份"的引用（内容控件），引用与参考文献表随时按所选 CSL 样式全文重排；能按文档正文自动建议引用位置；能把引用转成纯文本交稿。顺带落地两项原"待用户决定"的裁决（第 0 节）。

## 0. 两项裁决（架构档，2026-12-09）

### 0.1 会议论文等非期刊条目

**定**：会议论文、预印本、书章、专著、学位论文都是正式条目，照常入库、出 citekey、可被引用与导出；只有"非学术文献"（手册、幻灯片、海报、专利、产品说明、技术报告等）仍按 `skip_non_journal` 跳过。

- `entry_type` 取值增为：`article`（默认）、`review`、`conference`（新）、`preprint`、`chapter`（新）、`book`、`thesis`、`other`。
- `journal` 字段对非期刊条目表示"出处"，不改键名：

| entry_type | `journal` 写什么 | citekey 中段（期刊缩写位） |
|---|---|---|
| article / review | 期刊全名 | `journals.yaml` 缩写（现行规则不变） |
| conference | 会议录名，没有就写会议名 | 出处在 `journals.yaml` 里则用其缩写，否则 `Conf` |
| preprint | 平台名（arXiv、ChemRxiv、bioRxiv…） | 同上，否则 `Preprint` |
| chapter | 书名 | 同上，否则 `Chapter` |
| book | 出版社 | 同上，否则 `Book` |
| thesis | 学位授予单位 | 同上，否则 `Thesis` |
| other | 任意出处 | 同上，否则 `unknown` |

  非 article/review 条目的出处**不**由 LLM 建议缩写、不自动收编进 `journals.yaml`（避免把会议名、书名灌进期刊表）；用户要专门缩写（如 `ChemRxiv`）就手动在词表里加一条。已有 citekey 一律不改。
- **P01**（`prompts/ingest_extract.py`）：`is_journal_article` 换成 `entry_type`（上面 8 个值之一；判定口径写进 prompt：会议论文看"Proceedings / Conference / Symposium"页眉，预印本看平台水印与"not peer-reviewed"字样，学位论文看封面"Thesis / Dissertation / 学位论文"，书章看"Chapter"与书名页眉；手册、幻灯片、海报、专利、说明书、技术报告判 `other`）。`PROMPT_VERSION` 递增。模型上保留只读属性 `is_journal_article = entry_type in {article, review}`，旧调用点不用改。必填项校验（tags 1–4、keywords 5–10 等）对除 `other` 外的 7 类都适用。
- **入库**：`ingest_commit` 写入 P01 给的 `entry_type`（目前一律写 `article`）。`[ingest] skip_non_journal` 的含义改为"跳过 `entry_type = other`"（键名与 CLI `--include-non-journal` 不变）；审核队列与跳过原因的中文文案改为"非学术文献"。
- **导出映射**（`services/exports.py`，三处同表，测试逐类断言）：

| entry_type | BibTeX | RIS `TY` | CSL `type` |
|---|---|---|---|
| article、review | `@article`，`journal` | `JOUR`，`JO` | `article-journal` |
| conference | `@inproceedings`，`booktitle` | `CPAPER`，`T2` | `paper-conference` |
| preprint | `@misc`，`howpublished` | `UNPB`，`T2` | `article`（`genre` = "Preprint"） |
| chapter | `@incollection`，`booktitle` | `CHAP`，`T2` | `chapter` |
| book | `@book`，`publisher` | `BOOK`，`PB` | `book`，`publisher` |
| thesis | `@phdthesis`，`school` | `THES`，`PB` | `thesis`，`publisher` |
| other | `@misc`，`howpublished` | `GEN`，`T2` | `document`（第 1 段核对后由 `article` 改定：Nature 把 `article` 当预印本输出残缺） |

  `CSL type` 一列由第 3.2 节的 `paper_to_csl` 用。
- **格式版本**：`entry_type` 新增取值、`journals.yaml` 新增 `iso_abbr`（第 3.2 节）都会让旧软件读不了新库，按 DATA_MODEL 第 10 节递增 `format_version` 到 **2**。迁移函数 `migrate_v1_to_v2`：笔记不动；`journals.yaml` 每条若无 `iso_abbr`，从 `aliases` 里取第一个"含句点且不等于全名"的写法填入（如 `J. Am. Chem. Soc.`），取不到就不写；写回走 `Vocab.save()`。自动备份由现有迁移框架负责。补一个 v1 样例库升级测试。
- 查新的 `work_types` 默认值不变（`[article, review]`）；用户想收预印本可自己加 `preprint`，进入入库时由 P01 判 `entry_type`。

### 0.2 Word 引文转纯文本

**定**：提供，叫"转纯文本副本"（第 7 节）。

- 对象：本软件插入的引用与参考文献表；以及文档里其他软件留下的引文域——EndNote（`ADDIN EN.CITE`、`ADDIN EN.REFLIST`）、Zotero（`ADDIN ZOTERO_ITEM`、`ADDIN ZOTERO_BIBL`）、Mendeley（`ADDIN CSL_CITATION`、`ADDIN Mendeley Bibliography CSL_BIBLIOGRAPHY`）、Word 自带（`CITATION`、`BIBLIOGRAPHY`）。
- 格式：**所见即所得**——转换只去掉域代码与控件，保留当前显示的文字和字符格式，不重新排版。要作者-年份还是编号，先用第 5.4 节切样式（只对本软件的引用有效），再转。其他软件的引文按它们当时显示的样子保留。
- 只在副本上做：原文档不改。副本存在原文件旁，名为 `<原名>-纯文本.docx`（重名加 `-2`、`-3`）。
- 不做"把 EndNote/Zotero 引文识别成本库条目"（需要按域里的 DOI 或标题去库里匹配，留待以后；记入 PLAN 阶段 12 之后的候选）。

### 0.3 网页条目（用户 2026-12-09 定）

用户要求网页也能入库与引用。数据模型部分并入库格式 v2，在本阶段**第 0b 段**实现；抓取与网址入库是独立的阶段 10b，见 `docs/specs/10b-web-ingest.md`。第 0b 段的内容即 10b 第 1 节：

- `entry_type` 增 `webpage`；frontmatter 增可选键 `url`、`accessed`（紧跟 `doi`，只在非空时写出，旧笔记不改写）；`core.models.normalize_url`。
- 主文件可为 `papers/<ck>.html`（`Library` 的主文件扩展名集合加 `html`）；citekey 中段回退词 `Web`。
- 导出映射：BibTeX `@misc` + `howpublished`/`url`/`urldate`；RIS `ELEC` + `T2`/`UR`/`Y2`；CSL `webpage` + `container-title`/`URL`/`accessed`。其他类型有 `url` 时的写法见 10b 第 1 节。
- `paper_to_csl` 按上表；`tests/fixtures/word/items.yaml` 加 1 条虚构网页条目，每个保留样式补期望文字（GB/T 7714 应出 `[EB/OL]` 与访问日期）。
- `index.db` 加 `url`、`accessed` 列；doctor `webpage_incomplete`；`url` 归一后相同视为重复（入库查重的 `url` 层在 10b 第 2 段接入）。

## 1. 范围

做：

- 连接已打开的 Word（不启动 Word、不开文件；唯一例外是第 7 节打开自己刚生成的副本），列出打开的文档，按名称选文档。
- 在光标处插入引用（一篇或多篇），与相邻引用合并。
- 按 CSL 样式渲染全部引用与参考文献表；切换样式；随时"刷新"（重新编号、删掉已不存在的条目）。
- 自动建议引用位置（复用阶段 7 引文献的拆论点、检索、判断），用户勾选后插入。
- 转纯文本副本；旧系统文档（`[n]` 文字标记 + `citemap.json`）升级为内容控件。
- REST、CLI、MCP 三入口；前端 Word 页；引文献页每条结果加"插入到 Word"。

不做：

- macOS / Word 网页版 / WPS（仅 Windows + 桌面版 Word，`pywin32`）。
- Word 加载项或功能区按钮（用户在 PaperNest 界面里操作，Word 只是被操作的对象）。
- 脚注、尾注、文本框、页眉页脚里的引用（第 5.3 节：不编号，原样不动，列为警告）。
- 页码定位（"[3, p. 12]"）、引用前后缀、"作者已在句中出现时只写年份"之类的单处修饰。
- 识别并接管 EndNote/Zotero 的引文（见 0.2）。

## 2. 文档内的数据（DATA_MODEL 第 9 节以此为准）

### 2.1 引用控件

- 每处引用是一个**富文本内容控件**：`Tag = "papernest:cite:<cite_id>"`，`Title = "PaperNest"`；`cite_id` 是 12 位小写十六进制随机串（`secrets.token_hex(6)`），插入时生成，**一经生成不变**——一处引用的文献集合改了（合并、改名修复）就换新 id，不改旧 id 的含义。
- 为什么 Tag 不直接存 citekey：Word 的 `Tag` 与 `Title` 上限 64 字符，库里已有 68 字符的 citekey，多篇合并更长。
- `LockContents = True`（显示文字由样式决定，防止用户手改后被刷新覆盖而不自知），`LockContentControl = False`（用户可整体删掉一处引用）。软件改写时临时解锁，改完锁回。
- 控件内文字的字符格式（上标、斜体）由渲染结果决定；字体、字号跟随插入点所在段落。

### 2.2 参考文献表控件

- 一个富文本内容控件，`Tag = "papernest:bibliography"`，`Title = "PaperNest 参考文献"`，同样锁内容。每条文献一个段落，段落样式用 Word 内置"书目"（`wdStyleBibliography`，`-266`）。
- 首次需要时（第一次插入引用后刷新）若文档里没有，就在文档末尾新起一段写标题（文字取 `[word] bibliography_heading`，样式"标题 1"），再在其后放控件。标题段不在控件内，此后不再碰。
- 用户可用"把参考文献表移到光标处"（第 5.5 节）改位置。
- 发现多于一个：用第一个，其余在状态里报警告，不删。

### 2.3 文档数据部件

所有引用身份与样式存在文档的一个**自定义 XML 部件**里（`Document.CustomXMLParts`，命名空间 `urn:papernest:word:v1`），随文档保存，不再有外置状态文件：

```xml
<papernest xmlns="urn:papernest:word:v1" version="1" style="american-chemical-society">
  <cite id="3fa9c01b7d2e" keys="2024-JACS-Foo-Bar;2023-Science-Baz"/>
  <item key="2024-JACS-Foo-Bar" doi="10.1021/jacs.4c00001">{"id": "...", "type": "article-journal", ...}</item>
</papernest>
```

- `cite`：每个仍出现在文档里的 cite_id 一行；`keys` 以 `;` 分隔，按插入时的顺序。
- `item`：每篇被引文献一行，`doi` 可空；元素文本是该篇的 CSL-JSON 快照（第 3.2 节），刷新时用库里最新数据覆盖。快照让文档换了机器或库里删了这篇时仍能渲染。
- 读写只在 `services/word/store.py`（纯函数：`parse(xml) -> DocStore`、`serialize(DocStore) -> str`），XML 用标准库 `xml.etree.ElementTree`，CSL-JSON 用 `json`；未知元素与属性读时忽略、写时丢弃。部件不存在视为空。
- 每次写回都整体替换部件（删旧部件、加新部件），文档里最多一个此命名空间的部件；多于一个时读第一个并报警告。

### 2.4 库侧登记表（state，纯增量）

用户常把段落从一份稿子复制到另一份：控件跟着走，但目标文档的数据部件里没有这个 cite_id。为此库里另记一份：

```sql
word_cites(cite_id TEXT PRIMARY KEY, citekeys TEXT NOT NULL, created TEXT NOT NULL)
```

- 插入引用时写一行（`citekeys` 以 `;` 连接）；只增不改，例外是 `maintenance.rename`/`merge` 同步改写其中的 citekey（与 `related`、topics 同一批替换）。
- state `schema_version` 递增，`State` 打开时自动建表（DATA_MODEL 第 10 节纯增量例外）。

### 2.5 解析一个 cite_id 的顺序

1. 文档数据部件的 `cite`；2. 库的 `word_cites`（命中则补进文档部件）；3. 都没有 → **未识别引用**：控件文字原样不动、不参与编号，在结果里列出（带显示文字与所在段落开头 30 字），界面提示"可删掉后重新插入"。

解析出的每个 citekey 再按顺序找文献：库里有 → 用库数据；库里没有但快照的 `doi` 在库里能找到唯一一篇（改名、合并后常见）→ 视为改名，换成新 citekey（该处引用换新 cite_id），结果里列"已按 DOI 修复"；仍没有但有快照 → 用快照渲染，列"库里已无，按文档快照渲染"；连快照都没有 → 用占位条目（标题写 citekey 本身）渲染，列为错误。

## 3. 样式与渲染（`services/word/render.py`，纯函数，不碰 COM）

### 3.1 内置样式

用 citeproc-py 与 CSL 样式文件。打包在 `src/papernest/word_styles/`（进 wheel），附 `README.md` 写明来源（`citation-style-language/styles` 仓库的固定提交号）与许可（CC BY-SA 3.0）：

| id | 显示名 | 类别 |
|---|---|---|
| `american-chemical-society` | ACS | 编号 |
| `nature` | Nature | 编号（上标） |
| `elsevier-with-titles` | Elsevier（带标题） | 编号 |
| `ieee` | IEEE | 编号 |
| `china-national-standard-gb-t-7714-2015-numeric` | GB/T 7714—2015 顺序编码 | 编号 |
| `china-national-standard-gb-t-7714-2015-author-date` | GB/T 7714—2015 著者-出版年 | 作者-年份 |
| `apa` | APA 7 | 作者-年份 |

第 1 段先做**可行性核对**：每个样式用第 3.5 节的样例条目渲染一遍，与人工写好的期望文字比对（期望文字按各期刊官方投稿指南写，放 `tests/fixtures/word/expected/<id>.txt`）。citeproc-py 渲染不对且无法用第 3.4 节的局部处理补救的样式，**从内置表里去掉**，在 STATUS 记下原因；剩余不少于 5 个（至少含 ACS、Nature、GB/T 顺序编码、一个作者-年份样式）即可继续，不足则停下报架构档。编号折叠（`[1–3]`）若 citeproc-py 不支持，接受不折叠，记 STATUS。

用户自定义：`[word] csl_dir`（默认空）指向一个文件夹，其中的 `*.csl` 以文件名（去扩展名）为 id 加入列表；与内置 id 重名时用户的优先。加载失败的文件在样式列表里标"不可用"并带原因，不影响其他样式。

### 3.2 `paper_to_csl(paper, journals) -> dict`

- `id` = citekey；`type` 按第 0.1 节表；`language` 见第 3.3a 节；`pages` 不含区间分隔符（`-`、`–`）且含字母或长度 ≥ 5 时视为文章号，**同时**写 `number` 与 `page`（第 1 段核对：IEEE、APA 靠 `number` 印出 `Art. no.`、`Article`；第 0b 段核对：只写 `number` 时 ACS、Nature、Elsevier、GB/T 丢文章号，两者都写七个样式都对）；`title`；`container-title` = `journal`；`container-title-short` = `journals.yaml` 里该刊的 `iso_abbr`（没有就不写，样式自动退回全名）；book/thesis 的 `journal` 写进 `publisher` 而不是 `container-title`；`volume`、`issue`、`page`（`pages`）、`DOI`、`issued` = `{"date-parts": [[year]]}`（`year` 为空不写）。
- 作者：`authors` 是"名 姓"全名串（DATA_MODEL 3.2），这里拆成 CSL 姓名。拆法抽成一个公共函数 `split_person_name(full) -> CslName`，放 `services/exports.py`，RIS 的 `AU` 改用它（与阶段 7 口径一致的增强，`test_author_names_not_split_by_last_word` 补例）：
  - 含 CJK 字符、只有一个词、或整串像机构名（含 `and`、`University`、`Consortium`、`Group`、`Institute`、`Laboratory`、`Collaboration`，不区分大小写）→ `{"literal": 原串}`；
  - 末尾的 `Jr.`、`Sr.`、`II`、`III`、`IV` → `suffix`；
  - 末词前紧挨着的小写连接词（`van`、`von`、`der`、`den`、`de`、`del`、`della`、`da`、`di`、`du`、`la`、`le`、`dos`、`das`、`ten`、`ter`、`bin`、`al`）连同末词作 `family`（如 `Johannes van der Waals` → family `van der Waals`）；
  - 其余：末词为 `family`，前面为 `given`。
- `journals.yaml` 新增可选键 `iso_abbr: str`（ISO 4 缩写，如 `J. Am. Chem. Soc.`），`Vocab` 读写；只在非空时写出。界面"词表"页本来就是编辑 YAML，不另做表单。

### 3.3 `render(style, items, cites) -> Rendered`

- 输入：样式 id；`items: dict[citekey, csl_json]`；`cites: list[list[str]]`（文档顺序的每处引用的 citekey 列表）。
- 用 citeproc-py：`CitationStylesBibliography`，按文档顺序逐处 `register` 再逐处 `cite`，编号类样式的编号即首次出现顺序；同一处里的多篇由样式决定排序与合并。
- 输出 `Rendered{citations: list[Runs], bibliography: list[Runs], style_kind}`；`Runs = list[Run]`，`Run{text, italic, bold, superscript, subscript, small_caps}`。
- 输出格式化：写一个自定义 citeproc formatter（或解析 citeproc-py `html` formatter 的有限标签集 `<i> <b> <sup> <sub> <span style="font-variant:small-caps">`），转成 `Runs`；除这些以外的标签当纯文本处理并写警告，不丢字。HTML 实体还原。
- 同一输入的输出必须确定（测试断言两次渲染逐 run 相等）。

**第 1 段核对结论（架构档 2026-12-09 确认）**：去掉 `angewandte-chemie`（上游该样式已改为 Chicago 式全刊名带标题，与 Angewandte 投稿格式不符，补救需专门分支），保留 7 个；编号折叠不支持，接受不折叠；`[J/OL]`（GB/T 对有 DOI 的期刊文章）按上游样式接受，★ 验收时请用户看。逐样式记录见 STATUS"阶段 10 第 1 段"。

### 3.3a 多语言 layout（第 0b 段实现）

GB/T 7714 要求西文文献用 `et al.`、中文用"等"。上游两个 GB/T 样式用 CSL-M 的多个 `<layout locale="…">` 表达，但把英文 layout 注释掉了（citeproc-py 不支持）。定：

- 内置的两个 GB/T 样式文件启用其自带的英文 layout（只取消注释，不改其他内容），在 `word_styles/README.md` 写明此改动（CC BY-SA 3.0 演绎作品，许可不变）。
- `render` 通用支持：样式的 `citation` 或 `bibliography` 下有多个 `layout` 且至少一个带 `locale` 时，按 layout 拆出若干变体样式（每个只留一个 layout），全部变体用同一组条目与同一引用序列渲染（编号与排序以无 `locale` 的默认变体为准），每条文献表条目取其 `language` 匹配的变体的输出，没有匹配的用默认变体；每处引用里所有条目语言一致时取该语言变体，否则取默认变体。任何样式都按此规则，不按样式 id 判断。
- `paper_to_csl` 写 `language`：标题含中日韩字符为 `zh`，否则 `en`。
- 缺 `[M]`（专著）、`[D]`（学位论文）的原因第 0b 段先查明：属 `paper_to_csl` 数据不足（如缺 `publisher-place`）的补数据；属 citeproc-py 缺陷且能用 3.4 通用修补的修；否则记 STATUS。
- 第 0b 段查明缺 `[M]` `[D]` `[Z]`（及无 DOI/网址的期刊 `[J]`）是 citeproc-py 的缺陷：`Group` 用静态检查判断"组内变量是否都为空"，把未走到的 `choose` 分支里的 `medium`/`URL`/`DOI` 也算进去，三者都没有时整组被丢。**定**：允许一个对 citeproc-py 的通用运行时补丁（第 2 段开头做），条件——集中在 `services/word/citeproc_patch.py`，注释写明缺陷与上游位置；只在 citeproc-py 版本等于测试过的版本时打补丁，版本不符时不打并记警告（`pyproject` 把 citeproc-py 锁到该小版本）；与样式无关；有单元测试覆盖补丁前后。这是第 3.4 节"只做输出后处理"之外的唯一例外。

### 3.4 局部处理（只在第 1 段核对证明需要时加，逐条写进代码注释与 STATUS）

允许在 citeproc-py 输出之后做与样式无关的小修补，例如去掉 citeproc-py 产生的多余空格、把 `..` 合并成 `.`。不允许为某个样式写专门的分支；某样式需要专门分支才对，就按 3.1 从表里去掉。

### 3.5 样例条目

`tests/fixtures/word/items.yaml`：虚构的 10 条，覆盖 8 种 entry_type、无卷期页、只有文章号、无年份、`van der Waals` 类姓名、中文姓名、机构作者、21 位作者（触发 et al.）、标题含斜体化学式写法（纯文本即可）。不用真实文献。

## 4. 模块结构与 Word 端口（`services/word/`）

### 4.1 目录

```
services/word/
  __init__.py      公开函数（第 5–8 节）
  port.py          WordPort / DocPort 协议与数据类（纯）
  com.py           pywin32 实现；全仓库只有这个文件可 import win32com / pythoncom / pywintypes
  store.py         第 2.3 节
  render.py        第 3 节
  refresh.py       第 5.3 节的纯算法：控件列表 + 数据部件 + 库 → 要写回的内容
  locate.py        第 6 节的句子切分与锚点（纯）
  autocite.py      第 6 节
  plain.py         第 7 节
  legacy.py        第 8 节
```

`tests/unit/test_layering.py` 增加一条：`win32com`、`pythoncom`、`pywintypes` 只能出现在 `services/word/com.py`。`com.py` 在非 Windows 上导入不报错（导入失败时 `get_word_port()` 抛 `not_supported`）。pyright 对 `com.py` 允许 `reportMissingImports` 级别的忽略（只此一个文件）。

### 4.2 端口

端口只暴露本阶段要用的最小操作；全部算法写在纯模块里对端口编程，测试用内存假实现 `tests/fakes/word.py`（`FakeWord`、`FakeDoc`：文档是一串段落，段落是文字片段与控件的序列，带光标位置、数据部件、域列表、`saved` 标志、撤销记录计数）。

```python
class DocInfo(BaseModel):
    key: str            # FullName；未保存的新文档为 Name（"文档1"）
    name: str
    path: str | None    # 未保存过为 None
    saved: bool         # Document.Saved
    active: bool
    read_only: bool

class ControlRef(BaseModel):
    handle: str         # ContentControl.ID（Word 会话内唯一）
    tag: str
    text: str
    story: Literal["main", "other"]
    para_index: int     # 主文中的段落序号（0 起）；other 为 -1

class ParagraphText(BaseModel):
    index: int
    text: str           # 段落可见文字；控件内文字用 U+FFFC 单字符占位，控件 handle 按出现顺序列在 controls
    controls: list[str]
    style_name: str     # 段落样式名（判断标题）
    in_table: bool

class WordPort(Protocol):
    def documents(self) -> list[DocInfo]: ...
    def open_document(self, key: str) -> DocPort: ...       # 只连接已打开的文档

class DocPort(Protocol):
    info: DocInfo
    track_revisions: bool
    def controls(self) -> list[ControlRef]: ...             # 文档顺序，含主文与其他文字流
    def paragraphs(self) -> list[ParagraphText]: ...        # 只主文
    def selection(self) -> SelectionInfo: ...               # 光标位置、是否在某控件内或紧邻其后（handle）
    def insert_control_at_selection(self, tag: str, runs: Runs) -> str: ...
    def insert_control_after_anchor(self, para_index: int, anchor: str, before_punct: bool, tag: str, runs: Runs) -> str | None: ...
    def set_control_runs(self, handle: str, runs: Runs) -> None: ...
    def set_control_tag(self, handle: str, tag: str) -> None: ...
    def delete_control(self, handle: str, keep_text: bool) -> None: ...
    def bibliography(self) -> list[str]: ...                # 参考文献表控件 handle
    def create_bibliography_at_end(self, heading: str) -> str: ...
    def move_bibliography_to_selection(self, handle: str) -> None: ...
    def set_bibliography(self, handle: str, entries: list[Runs]) -> None: ...
    def read_store(self) -> list[str]: ...                  # 本命名空间的部件 XML
    def write_store(self, xml: str) -> None: ...
    def fields(self) -> list[FieldRef]: ...                 # 第 7 节：域代码前 120 字符 + handle
    def find_text_in_paragraph(self, para_index: int, text: str) -> list[int]: ...   # 第 8 节，返回匹配序号
    def replace_marker_with_control(self, para_index: int, occurrence: int, marker: str, tag: str, runs: Runs) -> bool: ...
    def replace_paragraphs_with_bibliography(self, first: int, last: int) -> str: ...
    def undo_record(self, name: str) -> ContextManager[None]: ...
```

执行档可按实现需要增删端口方法，但每个方法都要在 `FakeDoc` 里有实现，且纯模块里不出现 COM 概念（Range、Find、偏移量换算）。

第 2 段实现时的增补（架构档 2026-12-10 确认，以 `port.py` 为准）：`DocInfo.protected`（`ProtectionType != wdNoProtection`；与 `read_only` 任一为真即报 `protected`）；`ControlRef.runs`（控件当前逐 run 格式，刷新据此判断是否要改写；参考文献表控件的 `text` 为各条以 `\n` 连接、`runs` 为空）；`DocPort.replace_control(handle, tag, runs)`（合并相邻引用时原位替换）；`create_bibliography_at_end("")` 表示不加标题段（第 5.5 节"无表时在光标处新建"即先建再移）。COM 线程初始化由 `com.com_session()` 提供，服务层取端口时包上（注入假端口时不包）。

第 3 段实现时的增补（架构档 2026-12-10 确认）：`WordPort.open_file(path)`（`Documents.Open`，可见、不进最近文档）；`DocPort.unlink_fields(handles)`（批量，按序号从大到小解除）、`delete_store()`、`save()`、`stop_tracking_revisions()`——后四个只用于第 7 节新生成的副本。标题样式与参考文献标题段的判断集中在 `services/word/headings.py`（第 6.2、8 节共用）。

### 4.3 COM 实现要点（`com.py`）

- 连接：`win32com.client.GetActiveObject("Word.Application")`，失败 → `word_unavailable`（`reason=not_running`）。不用 `Dispatch`（会启动 Word）。
- 线程：每次服务调用在当前线程 `pythoncom.CoInitialize()`，结束 `CoUninitialize()`；端口对象不跨线程传递。全进程一把 `threading.Lock` 串行化所有 Word 操作；同步请求等锁最多 5 秒，等不到报 `locked`（自动建议任务的写入阶段也拿这把锁）。
- 忙碌：Word 有模态对话框或正在编辑时 COM 调用返回 `RPC_E_CALL_REJECTED` / `RPC_E_SERVERCALL_RETRYLATER`；注册 `IMessageFilter`（或逐调用重试）最多等 10 秒，仍忙 → `word_unavailable`（`reason=busy`，文案"Word 正忙，请关掉 Word 里打开的对话框后再试"）。
- 只读或受保护文档（`ReadOnly`、`ProtectionType != wdNoProtection`）→ `word_unavailable`（`reason=protected`）。
- 撤销：每个写操作包在 `Application.UndoRecord.StartCustomRecord("PaperNest：<操作名>")` / `EndCustomRecord()` 里，用户在 Word 里一次 Ctrl+Z 撤掉整次操作。
- 屏幕刷新：写多处时 `Application.ScreenUpdating = False`，`finally` 里恢复。
- 修订：不改用户的"修订"开关；`track_revisions` 为真时结果带警告"修订模式开着，引用的改动会显示为修订"。
- 定位一律用 Word 对象模型（`ContentControls`、`Paragraphs(i).Range`、`Range.Find`），**不用 `Content.Text` 的字符偏移换算 `Range(start, end)`**（`test_word_references_heading_offset_with_fields_or_tables` 的根因）。`Find` 的查找串不超过 200 字符（`test_word_locate_sentence_over_255_chars`）。
- 段落分隔符是 `\r`（R11）；`paragraphs()` 返回的 `text` 去掉末尾 `\r`、把 `\x07`（表格单元格结束符）、`\x0b`（手动换行）规范成空格。
- 不保存文档（`Save` 只在第 7 节对副本调用）。
- `com.py` 不进单测覆盖率要求；它的行为由第 10 节手工清单验证。

## 5. 插入、刷新、换样式（无 LLM，同步）

### 5.1 选文档 `resolve_document(word, doc: str | None) -> DocPort`

- `doc` 为空：只开着一个文档就用它；多于一个用活动文档（`active`），这与旧系统"多个文档必须 `--doc`"不同——界面上总是显式传，CLI/MCP 不传时用活动文档并在输出里写明是哪份。
- `doc` 非空：先按 `key` 精确匹配，再按 `name` 精确匹配（不区分大小写），再按 `name` 子串唯一匹配；无匹配 → `not_found`；多个 → `word_unavailable`（`reason=ambiguous`，`details.documents` 列出）。
- 没有打开的文档 → `word_unavailable`（`reason=no_document`）。

### 5.2 插入 `insert_citation(ctx, doc, citekeys, merge_adjacent=True) -> InsertResult`

1. citekey 去重保序，逐个确认在库里，缺的 → `citekey_not_found`（`details.missing`）。1–20 篇，超过 → `invalid_argument`。
2. 光标在某个引用控件内，或紧挨在它后面（中间没有任何字符），且 `merge_adjacent`：合并——新集合 = 旧 keys + 新 keys（去重保序），删旧控件、在原位置插新控件（新 cite_id）。否则在光标处（选中文字时在选区末尾，不覆盖选中的文字）插入新控件。
3. `word_cites` 写新行，文档数据部件加 `cite` 与 `item` 快照。
4. 整份刷新（5.3），与插入同在一条撤销记录里。
5. 返回 `InsertResult{cite_id, merged: bool, rendered_text, refresh: RefreshResult}`。

### 5.3 刷新 `refresh_document(ctx, doc) -> RefreshResult`

纯算法在 `refresh.py`：输入控件列表、段落、数据部件、库查询函数、样式；输出"要写的东西"，由 `__init__` 交给端口执行。

1. 取 `controls()`，按 Tag 前缀分出引用控件、参考文献表控件；`story == "other"` 的引用控件不参与，列警告"脚注/文本框里的引用未处理"。
2. 按第 2.5 节解析每个 cite_id；按 DOI 修复的换新 cite_id（改 Tag、写 `word_cites`）。
3. 渲染：`items` 取解析到的全部文献（库数据优先，其次快照），`cites` 按文档顺序。
4. 只改显示文字不同的控件（逐 run 比较，`set_control_runs`）；参考文献表整体重写。有引用而没有表 → `create_bibliography_at_end`；没有任何引用 → 表清空但保留控件。
5. 数据部件重写：样式、仍在文档里的 `cite`（未识别的不写）、被引到的 `item`（快照用库里最新数据）。
6. `RefreshResult{style, citations, references, changed, unknown: [UnknownCite], repaired: [(old, new)], from_snapshot: [citekey], missing: [citekey], warnings: [str]}`。

性质（测试逐条断言）：

- 旧系统 R11 的意图天然满足：编号由渲染器整体算出再逐控件写回，不存在"旧号新号互相覆盖"，也无需占位符两阶段替换（`test_word_renumber_swap_no_clobber`：把第 1 处与第 7 处引用对调位置后刷新，编号与表都对）。
- 正文里用户手写的 `[1]`、化学式里的方括号永远不被碰（只动控件，`test_word_rebuild_ignores_non_citation_brackets` 以新口径实现：文档里混有手写 `[1]`、`[Fe(CN)6]` 时刷新前后这些文字逐字不变）。
- 删掉一处引用控件后刷新：只被它引的文献从表里消失，其余编号前移。
- 同一文献在多处引用：编号相同（编号类）。
- 刷新是幂等的：连刷两次，第二次 `changed == 0`、部件字节相同。

### 5.4 换样式 `set_style(ctx, doc, style) -> RefreshResult`

样式 id 不在列表里 → `invalid_argument`（`details.available`）；否则写进数据部件后刷新。新文档的样式默认取 `[word] default_style`。

### 5.5 参考文献表移到光标处 `move_bibliography_here(ctx, doc)`

有表 → 把表控件移到光标所在段落之后（标题段不动，用户自己处理）；没有表 → 在光标处新建（不加标题）。然后刷新。

### 5.6 状态 `document_status(ctx, doc) -> DocStatus`

不写文档：`DocInfo`、样式（无部件时为 `null`，显示"尚未使用"）、引用处数、文献数、未识别引用、库里已无的 citekey、非主文引用数、参考文献表个数、修订开关、旁边是否有旧系统的 `<名>.citemap.json`（第 8 节入口）。

## 6. 自动建议引用位置（LLM，任务）

### 6.1 接口

```python
class AutociteParams(BaseModel):
    doc: str | None = None
    scope: Literal["document", "selection"] = "document"   # selection = 只看当前选中的段落
    selection: PaperSelection = PaperSelection()
    max_candidates: int = 30
    confirm: bool = False

def estimate_autocite(ctx, params) -> AutociteEstimate     # 同步、无 LLM：段落数、字数、分块数、预计调用上限
def run_autocite(ctx, params, job) -> AutociteResult       # JobKind "word_autocite"，只读文档，不写
def apply_autocite(ctx, doc, job_id, choices: list[AutociteChoice]) -> AutociteApplyResult  # 同步，写文档
```

### 6.2 取正文

- 主文段落中：跳过空段、标题样式段（样式名以"标题"/"Heading"开头或为"Title"/"标题"）、参考文献表控件里的段落、以及"参考文献标题段"（段落文字去空白后为 `References`、`Reference`、`Bibliography`、`参考文献`，或等于 `bibliography_heading`）之后直到下一个同级标题的段落（R11 的 References 判断，按段落比较、不用正则跨行）；表格内段落默认跳过。
- 段落文字短于 40 字符的跳过。

### 6.3 流程

1. 分块：按段落顺序把段落拼成块，每块 ≤ 6000 字符（单段超长则单独成块），块内段落前加 `【P<index>】` 标记，便于人读日志，不要求模型返回。
2. 每块走阶段 7 引文献的**同一套**函数（拆论点 P07 → 检索 → P06 判断），不复制逻辑：把 `services/citations.py` 里"对一段文字做拆论点、检索、判断"的部分抽成可复用函数 `analyze_text(ctx, text, selection, max_candidates, job) -> list[ClaimResult]`，`run_cite` 与本节共用（行为不变，阶段 7 测试保持通过）。
3. 定位每条论点（`locate.py`，纯）：在块内各段落文字里找论点 `text` 的位置——先精确子串，再忽略空白与全半角标点差异的子串，再 `rapidfuzz.fuzz.partial_ratio_alignment` 取最高且 ≥ 85 的段落；找到后扩到所在句子（句末标点 `. ! ? 。！？；;` 后接空白或段尾；小数点、`et al.`、`Fig.`、`e.g.`、`i.e.`、单个大写字母加点不算句末）。定位失败的论点照样出现在结果里，标"未定位"。
4. 已有引用：句子范围内（含句末标点前后紧邻处）已有 U+FFFC 占位（即已有控件）的，标"已有引用"，默认不选。
5. 锚点：句子末尾（不含句末标点）往前取 ≤ 60 字符作 `anchor`；该锚点在所在段落里出现不止一次时向前加长到唯一（仍 ≤ 200 字符），仍不唯一标"未定位"。
6. 估算与确认：`estimate_autocite` 的"预计调用上限" = 块数（P07）+ 论点上限（每块 5 条）× ⌈`max_candidates`/10⌉（P06）；超过阶段 7 的确认阈值且 `confirm` 为假 → `confirmation_required`（沿用阶段 7 的机制与阈值）。
7. 结果：`AutociteResult{doc_key, doc_fingerprint, suggestions: list[Suggestion], skipped_paragraphs}`；`Suggestion{sid, para_index, sentence, anchor, claim, needs_citation, reason_if_not, located, already_cited, support: list[Judged], contradict: list[Judged], default_keys}`；`default_keys` = 第一条 support（与旧系统"每句只自动插第一条 support"一致），没有 support 为空。`doc_fingerprint` = 主文各段文字的 sha256。

### 6.4 写入 `apply_autocite`

- 读任务结果（任务须 `succeeded` 且 kind 为 `word_autocite`，否则 `invalid_argument`）；文档 key 不符 → `invalid_argument`。
- 指纹变了不拒绝，结果带警告"文档在建议之后改动过，已重新定位"。
- 每条 choice `{sid, citekeys}`（citekeys 非空、都在库里）：先在原 `para_index` 找锚点，找不到再在前后各 3 段找，再全文找；要求唯一匹配。插入位置：句末标点之前（`[word] cite_position = "before_punct"`，默认）或之后（`"after_punct"`）。句末已紧贴一个引用控件 → 合并进它（同 5.2 的合并）。
- 全部插完后刷新一次；整个写入是一条撤销记录。
- 返回 `inserted: [sid]`、`not_located: [{sid, sentence}]`（界面列出供手动插）、`refresh`。

## 7. 转纯文本副本（plan/apply）

- `plan_plain_copy(ctx, doc) -> PlainCopyPlan`：本软件引用处数、参考文献表数、其他软件引文域按类别计数（第 0.2 节的六类，域代码前缀不区分大小写匹配）、其他域数（不动）、副本路径。文档从未保存（`path is None`）→ `word_unavailable`（`reason=unsaved`，"请先保存文档"）；有未保存改动（`saved == False`）同样报 `unsaved`（副本取的是磁盘上的文件，必须与屏幕一致）。
- `apply_plain_copy(ctx, plan) -> Path`：
  1. 把原文件复制为副本路径（不覆盖已有文件）。
  2. `Documents.Open(副本)`（可见），在副本上：引用控件与表控件 `Delete(False)`（删控件留文字）；六类引文域 `Unlink()`（留显示结果）；删除本软件的数据部件。
  3. 保存副本，留着打开给用户看；原文档不碰。
  4. 返回路径与各类计数。
- 不在原文档上做；不提供"就地转换"。
- **阶段 10f 修订**（`specs/10f-word-adopt.md` 第 6 节）：`PlainCopyPlan` 加 `keep_trace`（默认真）。为真时先给每处引用加书签 `PN_<cite_id>`、参考文献表加 `PN_bib`、写痕迹部件，再去控件；日后对副本"接管"可按痕迹恢复。
- 第 3 段确认：副本扩展名沿用原文件（`.doc`/`.docm` 不改成 `.docx`）；引文域按 4 个软件 ×（引文、参考文献表）8 个细类计数；副本开着修订时先在副本上关掉再转换（原文档不动）；计划过期报 `invalid_argument`（`details.reason=plan_expired`）。

## 8. 旧文档升级（plan/apply）

旧系统文档：正文里是 `[n]` 文字标记，旁边有 `<文档名>.citemap.json`（`{"style": ..., "map": {citekey: n}}`，或旧扁平格式 `{citekey: n}`）。

- `plan_upgrade_legacy(ctx, doc) -> LegacyPlan`：
  - 找 citemap：文档目录下 `<stem>.citemap.json`；没有 → `not_found`。读取时两种格式都认。
  - 正文范围：第 6.2 节"参考文献标题段"之前的主文段落。
  - 在每段文字里找标记 `\[(\d+(?:\s*[,，]\s*\d+|\s*[-–—]\s*\d+)*)\]`（区间展开成逐个编号）。标记里**全部**编号都在 map 的值里 → 可转换，转成对应 citekey 列表；任一编号不在 → 原样不动，列进 `unknown_markers`（段落序号、标记、段落开头 30 字）。这是 `test_word_rebuild_ignores_non_citation_brackets` 的旧文档一侧。
  - map 里有但 citekey 已不在库的，按库里的 DOI 无法修复（旧 citemap 没有 DOI）→ 列 `missing`，对应标记不转换。
  - 旧参考文献小节：标题段之后到下一个"标题 1"或文末的段落，列出前 3 段文字供用户确认。
  - 旧样式 `nature`（上标无括号）→ 计划为空并说明"旧 Nature 样式的上标数字无法可靠识别，请手动重插"（R11）。
- `apply_upgrade_legacy(ctx, plan)`：逐个标记 `replace_marker_with_control`（按段落与出现序号定位，用 `Find` 而不是偏移）；旧参考文献小节的正文段落整体换成参考文献表控件（标题段保留）；样式按旧样式映射（`numbered`、`wiley` → `american-chemical-society`（Angewandte 样式在第 1 段核对后去掉，ACS 版式最接近），`gbt7714` → GB/T 顺序编码；不在表里时用 `default_style`）；刷新。不删 citemap 文件（结果里提示用户可自行删除）。一条撤销记录。

## 9. 配置、错误码、state

`papernest.toml` 新节（全部带默认值，不递增 `format_version`）：

```toml
[word]
default_style = "american-chemical-society"
bibliography_heading = "References"
cite_position = "before_punct"      # before_punct | after_punct（自动建议写入时）
csl_dir = ""                        # 用户自定义 CSL 文件夹，空 = 不用
```

新错误码：`word_unavailable` → HTTP **409**；`details.reason` ∈ `not_running`、`no_document`、`busy`、`ambiguous`、`unsaved`、`protected`。非 Windows 或未装 `pywin32` 仍用 `not_supported`（501）。指定的文档找不到用 `not_found`（404）。中文文案：

| reason | 文案 |
|---|---|
| not_running | 没有检测到正在运行的 Word，请先打开要编辑的文档 |
| no_document | Word 里没有打开的文档 |
| busy | Word 正忙，请关掉 Word 里打开的对话框后再试 |
| ambiguous | 有多份文档匹配，请选择其中一份 |
| unsaved | 请先保存文档 |
| protected | 文档是只读或受保护的 |

state：第 2.4 节 `word_cites`。JobKind：`word_autocite`。

## 10. 三入口

| 功能 | CLI | REST（`/api/v1`） | MCP | 改文档 |
|---|---|---|---|---|
| 状态与文档列表 | `word status` | `GET /word/status` | `word_status` | |
| 单份文档状态 | `word status --doc` | `GET /word/document?doc=` | `word_status`（带 `doc`） | |
| 样式列表 | `word styles` | `GET /word/styles` | `word_styles` | |
| 插入 | `word insert <citekey>... [--doc] [--no-merge]` | `POST /word/insert` | `word_insert` | 是（可撤销） |
| 刷新 | `word refresh [--doc]` | `POST /word/refresh` | `word_refresh` | 是（可撤销） |
| 换样式 | `word style <id> [--doc]` | `POST /word/style` | `word_set_style` | 是（可撤销） |
| 表移到光标处 | `word bibliography-here [--doc]` | `POST /word/bibliography/here` | — | 是（可撤销） |
| 估算自动建议 | `word autocite --estimate` | `POST /word/autocite/estimate` | `word_autocite`（`estimate=true`） | |
| 自动建议 | `word autocite [--doc] [--selection-only] [选择器] [--yes]` | `POST /word/autocite`（202） | `word_autocite` | |
| 写入建议 | `word autocite ... --apply`（直接用每条 `default_keys`） | `POST /word/autocite/apply` | `word_autocite_apply` | 是（可撤销） |
| 纯文本副本 | `word plain [--doc] [--apply]` | `POST /word/plain/plan`、`/word/plain/apply` | `word_plain`（`apply` 默认 false） | 只写副本 |
| 打开文档所在文件夹（第 4 段增补） | — | `POST /word/reveal` | — | |
| 旧文档升级 | `word upgrade-legacy [--doc] [--apply]` | `POST /word/legacy/plan`、`/word/legacy/apply` | `word_upgrade_legacy`（`apply` 默认 false） | 是（可撤销） |

- 插入、刷新、换样式在 Word 里一次 Ctrl+Z 可撤销，所以**不走** plan/apply（与"改库"的约定不同：这里改的是用户文档而非库，且等同于用户自己的编辑动作）；会生成副本或大面积改写的（纯文本、旧文档升级）走 plan/apply。
- MCP 可以操作 Word（agent 帮用户写稿是正当用途）；工具描述里写明"会修改用户已打开的 Word 文档，可在 Word 里撤销"。
- REST 同步路由在线程池里执行，遵守 4.3 的线程与锁规则。
- 新路由全部进 OpenAPI，`web/openapi.json` 与 `schema.d.ts` 重新生成。

## 11. 前端

### 11.1 Word 页 `/word`（替换阶段 9 的占位）

自上而下四张卡片，风格沿用规格 09 第 5 节：

1. **文档**：Word 未运行或非 Windows 时显示对应文案（第 9 节表）与"重新检测"按钮，其余卡片置灰。运行时：文档下拉（显示 `name`，悬停显示路径；默认活动文档；所选存 `sessionStorage`——第 4 段裁决：规格 09 的静态检查禁 `localStorage.setItem(`，不为此开例外；所选文档已不在列表时不传 `doc`，即用活动文档），下方一行状态：样式、"N 处引用 · M 篇文献"、警告（修订模式、未识别引用、库里已无、脚注里的引用），按钮"更新编号与参考文献"。页面可见时每 10 秒、窗口重新获得焦点时立即重新取状态。
2. **插入引用**：搜索框（复用文献库的检索接口与卡片的紧凑形态：标题、期刊·年份·citekey），点选加入"待插入"（chip，可删，最多 20）；"插入到光标处"按钮；勾选"与光标前的引用合并"（默认开）。成功 toast："已插入 <rendered_text>，参考文献已更新"。旁边样式下拉 + "应用样式"；"把参考文献表移到光标处"放在样式下方的次要按钮。
3. **自动建议引用位置**：范围（全文 / 当前选中段落）、选择器（标签、只看顶刊，复用引文献页的组件）→"估算"→ 显示段落数与预计调用次数 →"开始"（超阈值走确认对话框）→ 任务进度（`JobProgress`）→ 建议列表：每条显示句子（锚点部分加粗）、support 候选复选框（默认勾 `default_keys`；悬停或展开看理由）、contradict 折叠显示（不可勾）、"已有引用"、"未定位"灰显；顶部"全选默认 / 全不选"；"插入所选"→ 结果对话框列出未定位的句子（可复制）。
4. **定稿与旧文档**："生成纯文本副本"→ 预览对话框（各类计数、副本路径）→ 确认 → 显示路径、"复制路径"与"打开所在文件夹"（第 4 段增补 `POST /word/reveal {doc?}`：只打开 Word 已打开文档所在目录，不接受任意路径；副本与原文件同目录，传原文档 key）。检测到 citemap 时多一个"升级旧文档"按钮，预览展示可转换数、未知标记（列表）、旧参考文献前 3 段。

### 11.2 引文献页

每条 support / contradict 结果行加小按钮"插入到 Word"（Word 未运行时隐藏），调用插入接口，文档取 Word 页记住的那份（没有则活动文档）。

### 11.3 前端测试（vitest）

Word 未运行态、多文档下拉、插入成功 toast、合并开关透传、自动建议列表默认勾选与提交 payload、未定位结果展示、纯文本副本预览与路径展示、引文献页按钮在 Word 未运行时隐藏。

## 12. 测试（pytest，全部用 `FakeWord`，不需要 Word）

- `store`：往返、未知元素忽略、空部件、多部件取第一个并警告。
- `render`：每个保留下来的内置样式与期望文字逐字一致（第 3.1 节核对结果固化）；runs 的上标/斜体；确定性；用户 `csl_dir` 覆盖与坏文件标不可用。
- `paper_to_csl` / `split_person_name`：8 种 entry_type、姓名各类例子（含 `test_author_names_not_split_by_last_word` 新增的 `van der Waals`、`Jr.`、中文、机构名）。
- `refresh`：第 5.3 节"性质"五条；第 2.5 节解析顺序四种情况（部件、state 登记、DOI 修复、快照、占位）；脚注控件不动；无表自动建表；幂等。
- `insert`：光标在控件内、紧邻其后、选中文字时；citekey 不存在；超过 20 篇；合并后旧 id 不再出现在部件里、`word_cites` 新增一行。
- `locate`：句子切分（`et al.`、小数、`Fig. 2`、中文标点）；超过 255 字符的长句仍能定位（`test_word_locate_sentence_over_255_chars`）；锚点不唯一时加长；全半角差异；定位失败。
- `autocite`：替身 LLM；`analyze_text` 抽出后 `run_cite` 原测试全过；分块；已有引用标记；`confirmation_required`；`apply` 在段落增删后仍能找到、找不到的列出；合并进句末已有控件；一次撤销记录（`FakeDoc` 计数）。LLM 判断走结构化 JSON（`test_word_auto_cite_parses_structured_verdicts` 以新口径实现：模型多返回一条、缺一条、标题含 `[`/`*` 都不丢判断）。
- `plain`：六类域识别与计数；未保存报 `unsaved`；副本命名不覆盖；原文档的 `FakeDoc` 未被改动。
- `legacy`：两种 citemap 格式；`[1]`、`[1,2]`、`[1–3]`、`[2, 5]`；未知编号标记逐字保留；Nature 旧样式返回空计划；旧参考文献小节范围（`test_word_references_heading_offset_with_fields_or_tables` 以新口径实现：段落里有表格、域时范围按段落而非偏移计算）。
- 第 0.1 节：P01 新字段校验与 `PROMPT_VERSION`；入库写入 `entry_type`；`skip_non_journal` 只跳 `other`；citekey 中段回退词；BibTeX/RIS 逐类映射；v1 → v2 迁移（含 `iso_abbr` 回填与备份）。
- `maintenance.rename`/`merge` 同步改写 `word_cites`。
- 分层：`win32com` 只在 `com.py`。
- 三入口：REST（假端口注入 `ServiceContext`）各路由状态码与错误码；CLI `--json`；MCP 工具清单与 `apply` 默认值。

`LEGACY_MAP.md` 第 5 节里归属 `services.word` 的四条回归用例都要有同名测试（上面已逐条点名）。

## 13. 手工验收清单（PLAN 阶段 10 完成标志，Windows + Word，用户在场）

用一份**用户新建的测试文档**（不要用在写的真实稿件），库用真实库。

1. 未开 Word 时 Word 页显示"没有检测到正在运行的 Word"；打开两份文档后下拉里两份都在。
2. 在三处插入引用（其中一处一次插 2 篇），编号 1、2–3（或 2,3）、参考文献表出现在文末且带标题；Word 里 Ctrl+Z 一次撤掉最后一次插入。
3. 把第三处引用剪切粘贴到第一处之前，点"更新编号与参考文献"，编号与表顺序随之改变。
4. 删除一处引用，刷新，表里对应条目消失、编号连续。
5. 切换到 Nature（上标）、GB/T 7714 顺序编码、APA，三种显示都对；切回 ACS。
6. 手写一个 `[1]` 和 `[Fe(CN)6]` 在正文里，刷新后原样不动。
7. 把含引用的一段复制到另一份新文档，在那份上刷新，引用被识别（经库登记表）且那份文档有了自己的参考文献表。
8. 自动建议：选一段 3–5 句的文字（`scope=selection`），预计调用次数显示合理，跑完建议列表可读、默认勾选合理，插入后位置在句末；LLM 调用 ≤ 用户同意的额度。
9. 生成纯文本副本：副本里没有内容控件（"开发工具 → 设计模式"下看不到控件），文字与格式和原文一致；原文档不变。若用户手头有 EndNote 插入过引文的文档，用其副本一并验证域被去掉。
10. 若用户有旧系统处理过的文档（带 `citemap.json`），升级一份的**副本**，未知编号保留、其余变控件。没有则跳过并记录。
11. 修订模式打开时插入，状态与刷新结果里有提示；本软件对引用控件与参考文献表的写入**不记为修订**（第 5 段裁决：锁定控件里的修订记号"接受"静默无效），修订开关保持开着，用户自己的修改照常记修订。
12. Word 打开"另存为"对话框时点插入，界面在 10 秒内提示"Word 正忙"，不卡死。

## 14. 切分（执行档 Sonnet，每段一个或多个提交）

| 段 | 内容 | 依赖 | 备注 |
|---|---|---|---|
| 0 | 第 0.1 节全部：`entry_type` 新值、P01、入库写入、`skip_non_journal` 新含义、citekey 回退、导出映射、`iso_abbr`、`format_version` 2 与迁移；`split_person_name` | — | P01 改动由架构档审读 |
| 1 | 样式可行性核对（3.1）、内置 CSL 文件与 README、`render.py`、`paper_to_csl`、`store.py`、样例条目与期望文字 | 0 | 核对结论写 STATUS，样式表若有删减由架构档确认后再进第 2 段 |
| 0b | 第 0.3 节：`webpage` 数据模型、`url`/`accessed`、导出与 CSL 映射、网页样例与期望文字；第 1 段核对后的改定：删 Angewandte、`other` → `document`、文章号写 `number`、第 3.3a 节多语言 layout | 1 | 2026-12-09 插入；完成后阶段 10b 可与本阶段第 2–4 段并行 |
| 2 | 开头先做第 0b 段裁决的两项：文章号同时写 `page` 与 `number`（第 3.2 节）、citeproc-py `Group` 补丁（第 3.3a 节末条），并更新 7 份期望文字；然后 `port.py`、`tests/fakes/word.py`、`refresh.py`、插入/刷新/换样式/表移动/状态、`word_cites` 与 rename/merge 同步、`com.py`、配置节与错误码 | 1 | |
| 3 | `locate.py`、`analyze_text` 抽取、自动建议、纯文本副本、旧文档升级 | 2 | |
| 4 | 三入口、OpenAPI 再生成、前端 Word 页与引文献页按钮、vitest | 3 | 可与第 3 段后半并行（先做插入/刷新/样式的入口与界面） |
| 5 | 架构档自验：在架构档本机 Word 上用虚构样例库走第 13 节 1–7、9、11、12（不调真实 LLM） | 4 | |
| 6 | ★ 用户在场验收：第 13 节全部 | 5 | |
