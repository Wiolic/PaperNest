# PaperNest 数据模型（库格式 v3）

本文件是数据格式的唯一权威定义。

## 1. 库目录布局

```
<库>/
  papernest.toml            库配置 + format_version
  profile.md                 课题背景（注入 LLM 提示词）
  notes/<citekey>.md         ★真源：元数据 (YAML frontmatter) + 精读笔记正文
  papers/<citekey>.<ext>     ★真源：主文件（pdf；网页条目为抓取到的 html 快照，v2）；可以没有（v3，只有题录的条目）
  papers/<citekey>_SI.<ext>  ★真源：补充材料；多个时 _SI2、_SI3 …
  text/<citekey>.txt         全文文字缓存（可由 papers/ 重新抽取，但保留以省时间）
  topics/<名称>.md           主题综述，用 [[citekey]] 引用
  data/performance.csv       结构化性能数据（每行一组测试条件）
  vocab/tags.yaml            标签词表
  vocab/journals.yaml        期刊全名、缩写、别名、是否顶刊
  vocab/characterization.yaml 表征方法规范名与别名
  vocab/discovery.yaml       查新领域定义与分类规则
  inbox/                     待入库文件
  exports/                   导出物（bib、RIS、docx、xlsx、可读版笔记…），可随时删除；查新清单在 exports/discovery/（阶段 8）
  .papernest/
    index.db                 可重建索引
    state.db                 运行状态（不可重建）
    cache/                   HTTP 缓存
    trash/<时间戳>-<操作>/   回收区
    backups/<时间戳>/        格式迁移前的自动备份
    browser/                 机构登录用的浏览器会话目录（阶段 8：profile/ 为 Edge 配置目录，downloads/ 为临时下载目录）；
                             含会话 cookie，不进任何导出、备份、回收区
    logs/
    lock                     库级写锁文件
```

规则：

- 一篇文献的身份是 citekey。它的文件集合是：`notes/<ck>.md`、`papers/<ck>.<ext>`、`papers/<ck>_SI*.<ext>`、`text/<ck>.txt`。查找时按这四种确切模式匹配，**禁止** `glob(ck + "*")`（`X` 与 `X-2` 是两篇不同文献）。
- 文本文件一律 UTF-8 无 BOM、LF 换行。
- `library.bib`、`INDEX.md`、`KEYWORDS.md`、`notes-readable/` 在 v1 中不存在于库内，需要时由 `exports` 生成到 `exports/`。
- 扩展名统一小写。
- 主文件可以没有（v3，`specs/10e-metadata-only.md`）：`note_basis` 非缺省（第 3.2 节）的条目通常只有笔记；`note_basis` 缺省的条目没有主文件由 doctor 报 `missing_main_file`。之后拿到 PDF 时挂成 `papers/<ck>.pdf`，citekey 不变。

## 2. papernest.toml

```toml
[library]
format_version = 3                  # 阶段 10e 起为 3（见第 10 节）
name = "我的文献库"

[llm]
base_url = "https://api.deepseek.com"
model_extract = "deepseek-v4-flash"      # 抽取档
model_summarize = "deepseek-v4-pro"      # 总结档
max_concurrency = 4
timeout_seconds = 120
max_fulltext_chars = 200000
max_si_chars = 60000          # 阶段 7：入库/重生成时附带的 SI 文字上限（计入 max_fulltext_chars）

[ingest]
skip_non_journal = true       # 阶段 10 起只跳过 entry_type = other（非学术文献）；会议论文、预印本等照常入库
title_duplicate_threshold = 0.90
si_filename_threshold = 0.82
si_filename_min_chars = 10
si_orphan_auto_threshold = 0.85
si_orphan_report_threshold = 0.55
crossref_title_threshold = 0.90
exclude_folder_names = []     # 扫描来源时整体跳过的文件夹名（精确匹配，不区分大小写）
max_upload_mb = 200           # 阶段 6：API 上传单文件上限

[note]
language = "zh"
readable_wrap = 60
# 正文小节：id 是程序用的稳定标识，heading 是写进文件的二级标题
sections = [
  { id = "summary",            heading = "三句话总结" },
  { id = "problem_conclusion", heading = "研究问题与核心结论" },
  { id = "method_points",      heading = "方法要点" },
  { id = "key_results",        heading = "关键图表与数据" },
  { id = "relevance",          heading = "与我课题的关联" },
  { id = "caveats",            heading = "质疑与局限" },
  { id = "further_reading",    heading = "值得追的参考文献" },
]

[network]
contact_email = ""            # 可选，用于 Crossref/OpenAlex/Unpaywall 的礼貌池

[discovery]                   # 阶段 8
overlap_days = 60             # 增量查新从"水位 − overlap_days"开始（OpenAlex 收录滞后）
max_results_per_query = 2000  # 单条检索式一次运行最多取多少条
title_duplicate_threshold = 0.90

[acquire]
min_interval_seconds = 20     # 机构下载两次请求的最小间隔
daily_limit = 50              # 每本地日机构请求上限（失败也计）
institutional = false         # 阶段 8：机构下载总开关
login_url = ""                # 阶段 8：学校统一认证 / 图书馆入口页
jitter_seconds = 10           # 阶段 8：间隔上再加 0–jitter 秒随机等待
batch_limit = 20              # 阶段 8：一次排队上限
per_host_hourly_limit = 10    # 阶段 8：同一出版商主机每小时上限
challenge_wait_minutes = 5    # 阶段 8：等用户处理人机验证的时长
max_pdf_mb = 100              # 阶段 8：单个下载文件上限
watch_dir = ""                # 阶段 8 修订：协助下载监视的目录，空 = 系统登记的下载文件夹
extension_port = 47615        # 阶段 8b：扩展接收端端口（只绑 127.0.0.1，只在 assist 期间监听）
claim_wait_seconds = 60       # 阶段 8b：扩展请求放行时接收端最多阻塞等待的秒数

[word]                        # 阶段 10
default_style = "american-chemical-society"   # 新文档的引用样式（CSL 样式 id）
bibliography_heading = "References"          # 首次自动建参考文献表时写的标题
cite_position = "before_punct"               # 自动建议写入时引用放在句末标点之前或之后（after_punct）
csl_dir = ""                                 # 用户自定义 CSL 样式文件夹，空 = 不用
```

API 密钥不在此文件中，存系统凭据库（服务名 `papernest`，键名 `llm_api_key`）。阶段 8b 的扩展配对令牌同样只在凭据库（键名 `extension_token`）。阶段 10d 的学校账号密码也只在凭据库（键名 `institution_username`、`institution_password`）；自动登录的非秘密设置（认证主机、IdP entityID、选择器）属于用户，存**用户级配置** `[autologin]`，不进本文件，见 `specs/08c-autologin.md` 第 2 节。出版商规则（随包发布）新增字段 `sso_platform`、`sso_url_template`（可选覆盖）、`sso_calibrated`；平台模板在随包数据文件 `adapters/data/sso_platforms.yaml`。

## 3. 笔记文件

### 3.1 结构

```
---
<YAML frontmatter>
---

## <小节标题 1>
<正文>

## <小节标题 2>
…
```

- 正文是 Markdown。按 `papernest.toml` 的 `[note].sections` 顺序排列二级标题。读取时未知的二级标题原样保留在末尾（用户手写的额外小节不能丢）。
- 小节内容允许为空字符串。
- 切分小节时，围栏代码块（以 ```` ``` ```` 或 `~~~` 开头的行到对应的闭合行）里的 `## ` 行不算小节标题。
- 配置里有、文件里没有的小节不补空节；同一标题重复出现时，只有第一个对应配置的 `id`，其余作为未知小节保留。
- **摘要**（阶段 10e，v3）：标题固定为 `摘要` 的二级小节，放题录带来的原文摘要（清洗后的纯文本），只由题录入库写；LLM 生成、`regenerate`、重新入库、挂回 PDF 一律不写、不删、不移动它。与研究笔记一样按未知小节读写、并入全文检索。顺序：配置小节 → 其他未知小节 → `摘要` → `研究笔记`。
- `[note].sections` 的 `heading` 不得是保留标题 `摘要`、`研究笔记`（`config_invalid`）。
- **研究笔记**（阶段 10c）：标题固定为 `研究笔记` 的二级小节，归用户所有，放在正文最后。它不在 `[note].sections` 里，按"未知小节"读写（因此旧版本读写也不会丢，**不改 `format_version`**）；但代码把它作为保留标题特殊对待：LLM 生成、`regenerate`、重新入库一律不写、不删、不移动它；`services/paper_edit.py` 是唯一写它的服务。索引把它的文本并入全文检索，并记 `has_research_note`（index `schema_version` 加 1）。

### 3.2 frontmatter 字段（固定顺序）

| 键 | 类型 | 必填 | 约束 | 旧系统对应 |
|---|---|---|---|---|
| `citekey` | str | 是 | 见第 4 节；必须等于文件名 | citekey |
| `title` | str | 是 | 非空，单行 | title |
| `authors` | list[str] | 是 | "名 姓"全名，原文顺序；未知时 `[]` | authors_full（旧 `authors` 显示串丢弃，改为派生） |
| `year` | int \| null | 是 | 1800–2100；未知为 null。取**卷期年**（Crossref 优先 `published-print`，再 `published-online`、`published`、`issued`），与引用格式一致；只有在线首发年时用在线年。旧库多为在线年，不回改 | year（旧 `unknown` → null） |
| `journal` | str \| null | 是 | 期刊全名；非期刊条目为"出处"（会议录、预印本平台、书名、出版社、学位授予单位，按 `entry_type` 见第 4 节表） | journal（旧 `unknown` → null） |
| `doi` | str \| null | 是 | 小写、不带 `https://doi.org/` 前缀；无则 null | doi（旧 `N/A` 等占位值 → null） |
| `url` | str \| null | 否（可选键，v2） | 只在非空时写出；`core.models.normalize_url` 归一（仅 http/https，scheme 与主机名小写，去默认端口与 `#片段`）；`webpage` 必须有，其他类型可有（如从网址入库的 PDF） | 新增 |
| `accessed` | date \| null | 否（可选键，v2） | 只在非空时写出；`YYYY-MM-DD` 不带引号，读入为 date；网页抓取当天的本地日期，`webpage` 必须有 | 新增 |
| `volume` | str \| null | 是 | | 新增 |
| `issue` | str \| null | 是 | | 新增 |
| `pages` | str \| null | 是 | 页码范围或文章号 | 新增 |
| `entry_type` | str | 是 | `article`（默认）\| `review` \| `conference` \| `preprint` \| `chapter` \| `book` \| `thesis` \| `webpage` \| `other`（`conference`、`chapter`、`webpage` 为 v2 新增）；由入库 P01 判定，用于 citekey 回退词、导出与引用样式 | 新增，迁移时一律 `article` |
| `type` | str \| null | 是 | `computational` \| `experimental` \| `combined` \| `review` | 类型：计算 / 实验 / 计算+实验（含 实验+计算）/ 综述 |
| `tags` | list[str] | 是 | 入库时 1–4 个；取值应在 `vocab/tags.yaml` 中 | tags |
| `keywords` | list[str] | 是 | 入库时 5–10 个，可为 `[]` | keywords |
| `methods` | str | 是 | 可为空串 | 方法关键词 |
| `characterization` | list[str] | 是 | 规范名，可带前缀 `in situ` / `operando` / `ex situ` + 空格 | 表征方法（去掉 `unmapped:` 的项） |
| `characterization_unmapped` | list[str] | 是 | 未能归一化的原文写法 | 表征方法里带 `unmapped:` 前缀的项（去前缀） |
| `system` | str | 是 | 可为空串 | 体系 |
| `status` | str | 是 | `unread` \| `skimmed` \| `read` | status |
| `rating` | int \| null | 是 | 1–5 | rating（`★` 的个数） |
| `related` | list[str] | 是 | citekey 列表 | related |
| `si_files` | list[str] | 是 | `papers/` 下的文件名 | si_files |
| `added` | datetime | 是 | ISO 8601 本地时间，秒精度，如 `2026-07-18T14:03:22` | added（日期）+ 旧文件 mtime 的时间部分 |
| `note_basis` | str \| null | 否（可选键，v3） | `abstract`（笔记仅据摘要）\| `metadata`（只有题录、正文空模板）；缺省 = 全文笔记，此时不写出（读入 `fulltext` 也按缺省）。写入方见 `specs/10e-metadata-only.md` 第 1.1 节 | 新增 |

- 可选键（`url`、`accessed`、`note_basis`）缺失时按 null 读入，为 null 时不写出；其余键必须出现。`entry_type = webpage` 而缺 `url` 或 `accessed` 时笔记读入不拒绝，由 doctor 报 `webpage_incomplete`（warning）。
- 模型禁止未知键（`extra="forbid"`）。读到未知键时报校验错误而不是静默丢弃。
- `tags` 1–4、`keywords` 5–10 是**入库时**对 LLM 输出的要求，不是文件校验规则；文件校验只要求类型正确。
- `doi` 的唯一归一化函数是 `core.models.normalize_doi`：URL 解码；去 `https://doi.org/`、`http://dx.doi.org/`、`doi:` 等前缀；去首尾空白与尾随的 `.,;:`（以及不成对的尾随 `)`、`]`）；转小写；R05 的缺失占位值（`textsim.is_missing_doi`）→ null。不符合 `^10\.\d{4,9}/\S+$` 的值：笔记校验**不**拒绝（避免手写或旧数据整篇读不进来），由 doctor 报 `doi_invalid`（warning）；入库与查新入口按 null 处理并记警告。
- 读入时的宽松规则（只此一条）：类型为 str 或 list[str] 的字段，若 YAML 读出的是整数（不含布尔、浮点），转成十进制字符串（手写 `volume: 12` 合法，写回时为 `volume: "12"`）。`year`、`rating` 只接受整数。
- 界面显示的中文标签（"类型：计算+实验"）由前端按 `type` 的值翻译，文件里只存英文代码。

### 3.3 YAML 输出规则（确定性）

- 键顺序按上表。
- 字符串：凡含 `: `、`#`、首尾空格、以特殊字符开头、或会被解析成非字符串（`true`、`null`、数字、日期样式）的，一律双引号；其余不加引号。实现方式不限（现实现为手工逐键输出、逐个标量判定是否加引号），写完后必须能被 `yaml.safe_load` 读回完全相同的值（测试强制）。
- 列表用行内流式 `[a, b, c]`，元素按同样规则加引号；空列表 `[]`。不折行（`width` 设为极大）。
- null 写作空值（`rating:`），`added` 写不带引号的 ISO 字符串并在读取时按 datetime 解析。
- `---` 与正文之间空一行；文件以单个换行结尾。

示例：

```yaml
---
citekey: 2024-SciAdv-Water-Resistant-OPD-Vital-Sign
title: "A water-resistant, ultrathin, conformable organic photodetector for vital sign monitoring"
authors: [Baocai Du, Sixing Xiong, Takao Someya]
year: 2024
journal: Science Advances
doi: 10.1126/sciadv.adp2679
volume:
issue:
pages:
entry_type: article
type: experimental
tags: [半导体光电, 高分子]
keywords: [water-resistant, organic photodetector, ultrathin]
methods: 器件制备；TOF-SIMS；AFM；光电性能测试
characterization: [TOF-SIMS, AFM]
characterization_unmapped: [J-V measurements, EQE, detectivity, SCLC]
system: "PBDTTT-OFT:N2200:SEBS ultrathin organic photodetector"
status: skimmed
rating:
related: []
si_files: []
added: 2026-07-18T14:03:22
---
```

## 4. citekey

- 形式：`<年份>-<期刊缩写>-<提炼标题>[-<n>]`。
- 校验正则：`^(\d{4}|unknown)-[A-Za-z0-9]+-[A-Za-z0-9]+(-[A-Za-z0-9]+)*$`。
- 年份未知写 `unknown`；期刊未知时缩写写 `unknown`。
- 期刊缩写取自 `vocab/journals.yaml`；表里没有时由 LLM 建议，并作为待确认项写入词表（标 `unreviewed: true`）。同一期刊只能有一个缩写。
- 非期刊条目（v2，`specs/10-word.md` 第 0.1 节）：出处在 `journals.yaml` 里就用其缩写；否则按 `entry_type` 用固定词——`conference` → `Conf`，`preprint` → `Preprint`，`chapter` → `Chapter`，`book` → `Book`，`thesis` → `Thesis`，`webpage` → `Web`，`other` → `unknown`。这些出处不由 LLM 建议缩写、不自动收编进 `journals.yaml`。

| entry_type | `journal` 的含义 | BibTeX | RIS `TY` | CSL `type` |
|---|---|---|---|---|
| article、review | 期刊全名 | `@article` | `JOUR` | `article-journal` |
| conference | 会议录名（没有则会议名） | `@inproceedings` | `CPAPER` | `paper-conference` |
| preprint | 预印本平台 | `@misc` | `UNPB` | `article` |
| chapter | 书名 | `@incollection` | `CHAP` | `chapter` |
| book | 出版社 | `@book` | `BOOK` | `book` |
| thesis | 学位授予单位 | `@phdthesis` | `THES` | `thesis` |
| webpage | 网站或发布机构名 | `@misc`（`url`、`urldate`） | `ELEC`（`UR`、`Y2`） | `webpage`（`URL`、`accessed`） |
| other | 任意出处 | `@misc` | `GEN` | `document` |

其他类型有 `url` 时：BibTeX 写 `url`，RIS 写 `UR`，CSL 只在 `doi` 为空时写 `URL`（详见 `specs/10b-web-ingest.md` 第 1 节）。
- 提炼标题：3–6 个英文词，连字符连接；元素符号与领域缩写保持原大小写，其余首字母大写。
- 撞名时追加 `-2`、`-3`…
- citekey 一经生成即为稳定标识。改名只能通过 `maintenance.rename`，它负责同步全部文件、`related`、`topics/` 里的 `[[…]]`、`performance.csv` 和 `state.db`。

## 5. 词表文件

```yaml
# vocab/tags.yaml
tags:
  - name: OER
    aliases: []            # 归一化时别名 → name
    description: ""
    unreviewed: false      # 自动收编、尚未被用户确认的标 true
```

```yaml
# vocab/journals.yaml
journals:
  - name: Journal of the American Chemical Society
    abbr: JACS
    aliases: [J. Am. Chem. Soc., JACS]
    iso_abbr: J. Am. Chem. Soc.   # v2 新增，可选：ISO 4 缩写，供引用样式的期刊简称用；只在非空时写出
    top: true              # "top journals" 名单
    unreviewed: false
```

```yaml
# vocab/characterization.yaml
prefixes:                  # 规范前缀；aliases 不区分大小写，可含中文
  - { name: in situ,  aliases: [in-situ, insitu, 原位] }
  - { name: operando, aliases: [工况下, 工况] }
  - { name: ex situ,  aliases: [ex-situ, exsitu, 非原位, 离线] }
methods:
  - name: XRD
    aliases: [PXRD, powder XRD, GIXRD, SXRD]
    parent:                # 可选的上位技术
    unreviewed: false      # 阶段 7：表征归一时自动收编的候选标 true；仅为 true 时写出（旧文件格式不变）
```

收编为 `unreviewed` 的表征方法与 tags、journals 的待确认项一样**照常参与归一**（下次归一时笔记里的原文会映射到它），只是 doctor 列为待确认，等用户确认、改名或删除。

```yaml
# vocab/discovery.yaml（阶段 8 正式定义，见 specs/08-discovery.md 第 2.1 节）
fields:
  - name: PEM催化剂          # 即 scan_watermarks.field，库内唯一
    description: ""
    queries: ["iridium oxygen evolution acidic", "low-iridium PEM water electrolysis", "acidic OER catalyst"]
    journals: top            # top = journals.yaml 里 top: true 的全部；或显式列表（全名/缩写/别名）
    backfill_years: 5        # 无水位或回溯模式时回溯的整年数（含当年），默认 5
    search_scope: title_abstract   # title_abstract（默认）| all
    work_types: [article, review]  # OpenAlex type 白名单，默认如此
    categories:              # 自上而下，第一条 patterns 全部命中的胜出；都不中为 Unclear
      - { name: Ir-Ru-mixed, patterns: ["(?<![A-Za-z])(Ir|(?i:iridium))(?![a-z])", "(?<![A-Za-z])(Ru|(?i:ruthenium))(?![a-z])"] }
      - { name: Ir-based, pattern: "(?<![A-Za-z])(Ir|(?i:iridium))(?![a-z])" }   # pattern 是只有一条的简写
    classify_on: title       # title（默认）| title_abstract
    authors: []              # 预留，阶段 8 不实现
source_overrides: {}         # 可选：期刊名 → OpenAlex source id
```

- 阶段 8 之前没有代码读写过此文件（迁移只写出 `fields: []`），这里是第一次正式定义，**不递增 `format_version`**（见第 10 节）。除 `name`、`queries`、`journals` 外的键都可省略、取上面的默认值。
- 由 `core.vocab.load_discovery` / `save_discovery` 读写，不属于 `Vocab` 对象，`Vocab.save()` 不碰它。
- `pattern` 与 `patterns` 二选一；正则长度 ≤ 300 且必须能编译；类名不得为 `Unclear`；领域名唯一。
- 正则里可写占位符 `@EL@`，编译时展开成元素符号表，用来命中连写合金（`RuIrOx`、`Ru0.5Ir0.5O2`）；内置与用户自定义规则都可用（阶段 8b 第 0 段）。

`prefixes` 的元素也可以是纯字符串（等同于 `aliases: []`），读入时接受两种写法，写出一律用映射形式。前缀后可跟空格、连字符或直接粘连（中文前缀常见"原位Raman"）；归一化输出 `<规范前缀> <规范方法名>`。

期刊名比较做归一化（忽略大小写、首尾空格、开头的 The），不再要求与笔记里逐字一致。

## 6. data/performance.csv

列（顺序固定；前 15 列与旧系统相同，末两列阶段 7 第七段加）：

`citekey,row_id,test_type,reaction,electrolyte,temperature_C,catalyst_loading_mg_cm2,current_density_ref_mA_cm2,overpotential_mV,cell_voltage_V,tafel_slope_mV_dec,stability_duration_h,degradation_rate,other_metrics,source_location,sample,sample_role`

- `row_id` = `<citekey>#<n>`。`test_type` ∈ `half-cell` | `MEA` | `full-cell` | `unknown`。
- 数值列（空单元格 = null）：`temperature_C`、`catalyst_loading_mg_cm2`、`current_density_ref_mA_cm2`、`overpotential_mV`、`cell_voltage_V`、`tafel_slope_mV_dec`、`stability_duration_h`。其余列为自由文本。`degradation_rate` 是文本（带单位或描述，如 `1.0 mV/h`、`0.15 mV/cycle`、`stable operation`），不是数值。
- 每个 `citekey` 必须存在于 `notes/`（doctor 检查）。
- `sample`：该行对应的样品名，原样照抄论文写法；`sample_role` ∈ `main`（本文提出的主催化剂或其变体）| `control`（对照、基准、商业样品、文献值）| 空。两列都是自由文本，旧行（阶段 7 第七段之前抽取或迁移来的）留空，不回填。
- 读到只有前 15 列的旧 CSV 时，两列按空处理；下次写回时补齐表头。

## 7. index.db（可重建）

```sql
meta(key TEXT PRIMARY KEY, value TEXT)                 -- schema_version（不符即删库重建；阶段 10e 加 note_basis 列时加 1）, built_at
papers(citekey TEXT PRIMARY KEY, title, year INT, journal, journal_norm, doi,
       url, accessed,                                  -- v2（阶段 10 第 0b 段），schema_version 随之加 1
       volume, issue, pages, entry_type, type, methods, system, status, rating INT,
       added TEXT, has_pdf INT, si_count INT, is_top_journal INT,
       note_basis TEXT,                                -- 阶段 10e：全文笔记为 NULL
       note_size INT, note_mtime REAL, note_hash TEXT)
paper_authors(citekey, position INT, name)
paper_tags(citekey, tag)
paper_keywords(citekey, keyword)
paper_characterization(citekey, method, mapped INT)
paper_related(citekey, related_citekey)
sections(citekey, section_id, content)                 -- 正文各节
notes_fts USING fts5(citekey UNINDEXED, title, authors, keywords, body)
fulltext_fts USING fts5(citekey UNINDEXED, text)       -- 来自 text/
fulltext_state(citekey TEXT PRIMARY KEY, size INT, mtime REAL)
index_errors(citekey TEXT PRIMARY KEY, error, size INT, mtime REAL, hash TEXT)
performance(row_id TEXT PRIMARY KEY, citekey, …同 CSV 列…)    -- 数值列 REAL，其余（含 degradation_rate）TEXT
```

- `meta` 另存 `vocab_hash`、`performance_sig`；词表文件变化时下次 `sync` 重新解析全部笔记。
- FTS 对汉字在入库与查询两侧都按单字切开；全文检索默认不参与 `text` 查询，需显式 `include_fulltext`。

- 同步：遍历 `notes/`，size + mtime 未变的跳过，变了的比对内容哈希后重新解析；库里已不存在的文件对应行删除。
- 解析失败的笔记不进索引，记入 `index_errors(citekey, error)`，由 doctor 报告。
- 用户直接用编辑器改笔记是受支持的用法：下次打开库或调用 `index.sync()` 时生效。

## 8. state.db（不可重建，迁移与备份对象）

```sql
meta(key, value)                                        -- schema_version
jobs(id TEXT PRIMARY KEY, kind, params_json, status,    -- queued|running|succeeded|failed|cancelled|interrupted
     progress_done INT, progress_total INT, message,
     result_json, error_json, created_at, started_at, finished_at,
     heartbeat_at,                                      -- 运行中每 ≤10 秒刷新；超过 60 秒未刷新的 running 视为 interrupted
     live_json)                                         -- 阶段 9 新增，可空：任务的结构化实时状态（如 acquire_assist 的 AssistLive），给界面看
job_logs(job_id, seq INT, at, text)
review_items(id TEXT PRIMARY KEY, kind,                 -- duplicate|doi_unverified|si_pairing|metadata_missing|non_journal|needs_ocr|meta_check|fulltext_rewrite（10e）
             job_id, payload_json, status,              -- open|resolved|dismissed
             decision_json, decided_by, created_at, decided_at)
ingest_ledger(sha256 TEXT PRIMARY KEY, original_name, outcome,  -- ingested|duplicate|skipped|excluded|error|pending_review|in_progress|attached（10e）
              citekey, detail, at)                      -- in_progress 时 detail 为占用它的 job_id
extract_cache(sha256 TEXT, prompt_version TEXT, model TEXT,     -- LLM 抽取结果缓存，续跑与审核裁决后复用
              result_json, at, PRIMARY KEY (sha256, prompt_version, model))
scan_watermarks(field TEXT PRIMARY KEY, last_scanned TEXT, history_json)
wanted(id TEXT PRIMARY KEY, doi, title, journal, year, category, source_field,
       status,                                          -- wanted|downloading|downloaded|ingested|failed|dismissed（downloading 为阶段 8 新增）
       detail, created_at, updated_at,                  -- 查新产出的"待下载"清单
       openalex_id, authors_json, landing_url, oa_url,  -- 以下为阶段 8 新增列
       source_run, attempts INT DEFAULT 0, last_attempt_at,
       failure_reason,                                  -- acquire_log.outcome 的值，或 no_route、missing_file
       inbox_path, sha256, citekey)
discovery_runs(id TEXT PRIMARY KEY, field, mode,        -- 阶段 8；mode: backfill|incremental
               from_date, to_date, params_json, job_id, status,
               progress_json, counts_json, warnings_json, started_at, finished_at)
discovery_hits(run_id, key,                             -- 阶段 8；key = "doi:<doi>" 或 "openalex:<W…>"
               doi, openalex_id, title, authors_json, journal, year INT, publication_date,
               category, status,                        -- new|in_library|in_inbox|excluded|wanted|dismissed
               matched_citekey, matched_by, similarity REAL, wanted_id, first_seen_run,
               queries_json, is_oa INT, oa_url, landing_url, abstract,
               PRIMARY KEY (run_id, key))
acquire_log(id INTEGER PRIMARY KEY AUTOINCREMENT, at,   -- 阶段 8：每次 OA 下载与机构请求一行，日限额据此计
            job_id, wanted_id, route,                   -- route: oa|institutional|assist（08 第 13 节）|extension（08b）
            host, method,                               -- method: direct|meta|template|click|user
            outcome,                                    -- ok|not_pdf|too_large|not_found|login_required|no_access|challenge|no_pdf_link|timeout|network|mismatch|handoff（08b）
            http_status INT, bytes INT, detail)         -- detail 不含 cookie、令牌、URL 查询串
llm_usage(at, job_id, tier, model, prompt_tokens INT, completion_tokens INT)
task_marks(task TEXT, citekey TEXT, input_hash TEXT,    -- 阶段 7：performance / regenerate 的续跑标记
           outcome TEXT, detail TEXT, at TEXT,          -- outcome: done|empty|error
           PRIMARY KEY (task, citekey))
word_cites(cite_id TEXT PRIMARY KEY,                    -- 阶段 10：Word 引用控件身份登记（第 9 节），只增不改
           citekeys TEXT NOT NULL, created TEXT NOT NULL)  -- citekeys 以 ; 连接；rename/merge 同步改写
triage(citekey TEXT PRIMARY KEY, added_at TEXT NOT NULL,  -- 阶段 10c：收件"新入库待过目"
       cleared_at TEXT)                                 -- 用户按"通过"时写；删除文献时连带删行
tag_colors(tag TEXT PRIMARY KEY, color TEXT NOT NULL)   -- 阶段 10c：界面上标签的颜色（#RRGGBB）；改名/合并同步改键
research_note_meta(citekey TEXT PRIMARY KEY,            -- 阶段 10c：研究笔记最近修改时间，供排序
                   updated_at TEXT NOT NULL)
```

- `ingest_ledger.outcome`：`excluded` 是用户明确排除（旧系统 `excluded_by_user`），同一文件以后不再入库；`in_progress` 是任务占用标记，占用它的任务已不在运行（见 `jobs.heartbeat_at`）时视为空闲。
- `review_items.kind` 的 `needs_ocr`：疑似扫描件，抽不出文字。`meta_check`：题录入库时 DOI 与标题对不上或疑似重复；`fulltext_rewrite`：只有题录的条目挂上 PDF 后问是否按全文重写（阶段 10e，纯增量）。
- `ingest_ledger.outcome` 的 `attached`：这个文件被挂到已有的、原本没有主文件的条目上（`citekey` 为目标，阶段 10e，纯增量）。
- `wanted.citekey`：为库内没有 PDF 的条目找 PDF 时预先填上目标（阶段 10e）。
- `wanted.status` 的 `downloading` 是任务占用标记，`detail` 为 job_id；占用它的任务已不在运行时视为 `wanted`（同 `ingest_ledger.in_progress`）。
- `acquire_log`：机构日限额与每主机每小时上限按 route ∈ {`institutional`, `extension`} 合计（08b 第 6 节）；`assist`、`oa` 不计。`handoff` 表示扩展交给浏览器下载且浏览器已下完一个 PDF（阶段 9 第 0 段起扩展用 `downloads.onChanged` 确认；被中断或不是 PDF 时报 `not_pdf`）；文件在下载目录的 `PaperNest/` 子文件夹被接住时就地把这一行更新为 `ok`，不另记 `assist` 行（8b ★ 验收改）；在下载目录本身接住的仍另记 `assist`/`user`，这一行保持 `handoff`。
- `jobs.live_json`：阶段 9 新增，纯增量（递增 state `schema_version`）。只放界面要看的状态，不含令牌、cookie、带查询串的 URL、文件内容；结构由写它的任务定义（`specs/09-frontend.md` 第 4.2、8.3 节）。
- `triage`、`tag_colors`、`research_note_meta`：阶段 10c 新增，纯增量（递增 state `schema_version`，不动 `format_version`）。`triage` 只在 10c 之后的入库提交时插入，升级时不给旧文献补行。规格见 `specs/10c-frontend-redo.md` 第 2 节。
- `scan_watermarks.history_json` 的元素：旧格式 `{date, journals, note}`；阶段 8 起追加的元素另有可选键 `run_id, mode, from_date, to_date, counts`。读时全部按可选处理。

## 9. Word 文档内的引用（阶段 10 定稿，细节见 `specs/10-word.md` 第 2 节）

- 每处引用是一个富文本内容控件：`Tag = "papernest:cite:<cite_id>"`，`Title = "PaperNest"`。`cite_id` 为 12 位小写十六进制随机串，插入时生成，一经生成含义不变（文献集合变了就换新 id）。Tag 不直接存 citekey，因为 Word 的 Tag 上限 64 字符。控件锁内容、不锁删除。
- 参考文献表是一个富文本内容控件，`Tag = "papernest:bibliography"`；每条文献一段，段落样式用 Word 内置"书目"。首次自动创建时在其前加一段标题（`[word] bibliography_heading`，"标题 1"），标题不在控件内。
- 引用身份与样式存文档的一个自定义 XML 部件（命名空间 `urn:papernest:word:v1`）：根元素 `papernest`（属性 `version="1"`、`style="<CSL 样式 id>"`），子元素 `cite`（属性 `id`、`keys`，keys 以 `;` 分隔）与 `item`（属性 `key`、`doi`，元素文本为该篇的 CSL-JSON 快照）。每次写回整体替换。
- 库侧另有 `state.word_cites`（第 8 节）登记每个 cite_id 对应的 citekey，用于段落被复制到另一份文档时识别引用。解析顺序：文档部件 → `word_cites` → 未识别（不动、不编号、报出）；citekey 不在库时按快照 DOI 找改名后的条目，再退回快照渲染。
- 文档旁不再有外置状态文件。旧系统的 `<文档名>.citemap.json` 只在"旧文档升级"时读取，不写、不删。
- 阶段 10f（`specs/10f-word-adopt.md`）：数据部件可选子元素 `adopted`（属性 `at`、`from` ∈ `superscript`·`bracket`·`trace`），记录这份文档是接管来的。"转纯文本副本"默认留**痕迹**：另一个自定义 XML 部件（命名空间 `urn:papernest:word:trace:v1`，根元素 `papernest-trace`，子元素 `cite`（`id`、`keys`、`text`）、`ref`（`n`、`key`）、`item`（同上））加书签——每处引用 `PN_<cite_id>`、参考文献表 `PN_bib`。痕迹只含 citekey、DOI 与书目快照；再接管时优先按痕迹恢复，成功后删痕迹部件与书签。
- 阶段 10g（`specs/10g-word-selection-cite.md`）：文档内数据格式**不变**（选中文字插入的引用与普通插入相同）。state 的任务表新增任务种类取值 `word_cite_selection`（枚举型文本列新增取值，按第 10 节例外不递增 `format_version`）；`papernest.toml` 不加键，快捷键存界面设置 `gui.ini`。

## 10. 格式演进

- 任何改变本文件第 1–6、8 节的改动都要：递增 `format_version`、在 `core/library.py` 的迁移表里登记一个 `migrate_vN_to_vN+1(library)` 函数、补一个从旧版样例库升级的测试。
- 新增可选的 frontmatter 字段也算格式改动（因为禁止未知键）。
- 例外：`state.db` 的**纯增量**改动（新表、给已有表加可空列、给枚举型文本列新增取值）不递增 `format_version`，只递增 state 自己的 `schema_version`，由 `State` 打开时自动补建（`CREATE TABLE IF NOT EXISTS`、`ALTER TABLE … ADD COLUMN`）。删列、改列含义、删除枚举取值仍按上一条处理。
- 例外：`papernest.toml` 新增**带默认值**的配置键（如 `max_si_chars`、`max_upload_mb`）不递增 `format_version`：缺这个键的旧文件按默认值读。删除键或改键含义仍按第一条处理。
- `index.db` 的任何改动只递增其 `schema_version`（不符即重建），不算格式改动。
- **v2**（阶段 10）：`entry_type` 新增 `conference`、`chapter`；`journals.yaml` 新增可选键 `iso_abbr`；`[ingest] skip_non_journal` 改为只跳过 `other`；`entry_type` 新增 `webpage`，frontmatter 新增可选键 `url`、`accessed`，主文件可为 `html`（网页条目，`specs/10b-web-ingest.md`）。`migrate_v1_to_v2` 不改笔记，只给 `journals.yaml` 各条从 `aliases` 里第一个含句点且不等于全名的写法回填 `iso_abbr`。
- **v3**（阶段 10e，`specs/10e-metadata-only.md`）：frontmatter 新增可选键 `note_basis`；保留小节 `摘要`；主文件可以没有。`migrate_v2_to_v3` 只改版本号，不碰笔记（缺 `note_basis` 即全文笔记）。
- 例外（阶段 8，一次性）：`vocab/discovery.yaml` 在阶段 8 首次被代码读写，其新增键全部可选、旧内容 `fields: []` 仍合法，因此第一次定义它不递增 `format_version`。此后对它的改动按第一条处理。
