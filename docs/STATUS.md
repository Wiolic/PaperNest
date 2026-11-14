# 进度日志

最新的记录写在最上面。

## 当前状态

- **已完成**：阶段 0、阶段 1、阶段 2（**已验收通过**）。阶段 4、5 的规格已提前写好（`docs/specs/04-adapters.md`、`05-ingest.md`）。阶段 3 进行中：规格 03 第 0 节 7 项核心修补已完成，旧笔记解析器（`migrate/legacy_parse.py`）已完成。
- **下一步**：阶段 3 续做——`legacy_fixture`（`tests/fixtures/legacy_small/`）、字段映射与 `legacy.analyze`/`apply`（第 4–7 节）、`report.py`、`verify.py`、`migrate-legacy` 命令。阶段 3 的真实库执行与 ★ 验收之后进入阶段 4。
- **新文献库位置**：未定。计划默认 `D:\Desktop\Reference\PaperNest-Library`，阶段 3 在真实库上执行前由用户确认。

## 待用户决定

- 新文献库放在哪。
- 本地仓库文件夹仍叫 `D:\Dev\papertrail`，是否改成 `D:\Dev\papernest`（需在会话外改，改后 `.venv` 要重建）。
- 旧 DeepSeek key 需要轮换（明文存在旧库的 `scripts/.local_config.json` 与 `.claude/settings.local.json`）。

## 待架构档决定

阶段 1 中规格没写清、按最保守做法处理的地方：

1. **React 版本**：ARCHITECTURE 第 7 节写 React 18，而 `npm create vite` 现在默认 React 19。选了 React 18（`react@18`、`@types/react@18`）。另外 npm 上 `typescript` 最新为 7.x、`vite` 为 8.x，均按最新装，构建通过；若要锁主版本需架构档定。
2. **前端手写而非 `npm create vite`**：为避免交互式向导，按 react-ts 模板最小形态手写（单个 `tsconfig.json`，没有模板里的 app/node 双 tsconfig 与 eslint）。ESLint 未引入，规格没提。
3. **`.gitignore`**：仓库已有一份（含 `.env`）。保留 `.env`，补充 `web/dist/`；规格要求的项均已覆盖。
4. **`ruff.toml` 排除 `web/`**：避免 ruff 扫到前端目录。
5. **`ErrorCode` 成员名**：规格只给了字符串值；成员名取值的大写形式（如 `CITEKEY_NOT_FOUND`），基于 `StrEnum`。
6. **错误码到 HTTP 状态的映射**写在 `interfaces/api/app.py` 里（如 `citekey_not_found`→404、`locked`→423、未知→500）；规格只要求"统一处理器"，该映射需架构档确认是否放到 ARCHITECTURE 第 7 节。**已裁决**：状态表写进 ARCHITECTURE 第 7 节，代码映射仍在 `app.py`（见"阶段 2 验收"记录）。
7. **wheel 打包**：`pyproject.toml` 用 hatch 的 `artifacts` 把被 gitignore 的 `web_dist` 纳入 wheel；阶段 11 打包时需验证。
8. **`serve`**：`--no-browser` 缺省时用 1 秒定时器打开浏览器；会话令牌与 Host 校验（ARCHITECTURE 第 7 节）阶段 1 未做。
9. `tests/fixtures/.gitkeep` 占位，保证目录入库。
10. CI 工作流未在 GitHub 上实际跑过（未 push）；Action 版本号（checkout@v4、setup-uv@v5、setup-node@v4）是按记忆写的，首次 push 后需看结果。CI 的 Node 用 `lts/*`，本机是 Node 26.13.1（winget 的"LTS"包）。

第 11–38 条（阶段 2 三段执行中记下的问题）已在阶段 2 验收时全部裁决，见下方"阶段 2 验收"记录；原文见 git 历史（提交 `ba7b031`）。

## 相对 `PLAN.md` 的调整

- 卷期页的 Crossref 补齐从"迁移时做"改为阶段 4 的独立命令 `papernest paper enrich`，因为迁移工具不触网，这样迁移结果可离线复现和校验。
- PDF 文本抽取从 PyMuPDF 换成 pypdfium2：PyMuPDF 是 AGPL 许可，不适合随 MIT 软件一起分发。

## 记录

### 阶段 3 第一段 — 核心修补 + 旧笔记解析器（执行档）

产出：提交 `71e9766`（规格 03 第 0 节 7 项，单独一个 `core` 提交）与 `migrate/legacy_parse.py` + `tests/unit/test_legacy_parse.py`（第 3 节规则逐条单测）、`tests/unit/test_core_fixes.py`（第 0 节测试）。pytest 340 项全过，ruff、pyright 无报错。样例库 `doctor --json` 修补前后逐字节相同。**未碰旧库，未运行迁移。**

实现要点：

- `state.py` `SCHEMA_VERSION` 升为 2；打开 v1 库时补 `jobs.heartbeat_at` 并升版本（新表由 `CREATE TABLE IF NOT EXISTS` 补）。
- 样例库 `vocab/characterization.yaml` 用 `save()` 重生成，前缀变为映射形式（别名为空，保持 doctor 输出不变）。`Library.create` 写出的默认文件带三个前缀的别名。
- `doctor` 新增 `doi_invalid`（warning），位置在 `duplicate_doi` 之后。
- `normalize_doi` 依赖 `textsim.is_missing_doi`，故 `models` 现在 import `textsim`（均在 core 内，分层测试通过）。

踩坑：

- 仓库里 `.py` 是 CRLF，用 Python 脚本改文件时换行会保持 CRLF；`ruff format` 会统一。bash 里套多层 heredoc 写含引号的长脚本容易整体失败，改用 Write/Edit。
- `ruff --fix` 会把 `while` 里的 if/elif 链自动合并成一个超长条件，需手动拆开。

**待架构档决定**（规格 03 第 3 节没写清，按保守做法处理）：

39. **列表值的 yaml 采纳条件**：`[...]` 的 `yaml.safe_load` 结果只有在"全是字符串"时才采用，否则（`yes`→True、`010`→8、`3`→3、`a: b`→映射）一律走回退切分以保留原文。后果是含纯数字关键词（如 `[2D, 3]`）的笔记会进"需人工看一眼"清单，数量可能比预期多。若报告里这类太多，可放宽为"整数按原文还原"。
40. **无方括号的列表值**（`tags: a, b`）：规格未说，按回退路径逗号切分并记入"需人工看一眼"。
41. **frontmatter 里既非空行也非 `键: 值` 的行**（如缩进续行）：解析器记入 `unparsed_lines`，分析阶段应判阻断（同"未知键"的不丢数据原则）；重复键记 `duplicate_keys`、后者覆盖前者，分析阶段是否阻断待定（建议警告）。
42. **标量去引号只去一层，不做转义还原**（`"a\"b"` 保持反斜杠）。旧笔记是手拼字符串写出的，不应有转义；若真实库里出现再裁决。

### 阶段 2 验收 + 阶段 4、5 规格（架构档）

**验收结论：阶段 2 通过。** 本会话复跑：pytest 274 项全过，`core/` 覆盖率 97.97%；ruff check、ruff format --check、pyright 0 错误；在样例库副本上 `doctor --json` 恰好报出预埋的 5 类问题（similar_titles、missing_main_file ×2、tag_not_in_vocab、characterization_unmapped、missing_text info ×10），退出码 0；`paper list --text Nickel` 命中 `2023-JACS-Nickel-Catalyst-Selective`。

**待决定第 11–38 条的裁决**（"采纳"= 保持执行档做法；需要改代码的已写进规格 03 第 0 节，在阶段 3 开工时先做）：

| 条 | 裁决 |
|---|---|
| 11、23、6 | 采纳新增错误码。再增 `invalid_argument`、`credentials_missing`、`credentials_invalid`、`job_not_found`、`review_not_found`、`review_closed`、`source_missing`、`cancelled`。错误码→HTTP 状态表写进 ARCHITECTURE 第 7 节，映射仍只在 `app.py` 维护一份。第 6 条随之关闭。 |
| 12 | 采纳（不写 Dumper 子类）。DATA_MODEL 3.3 改为"实现方式不限、必须能读回相同值"。 |
| 13 | 小节规则采纳；**改**：切小节时跳过围栏代码块（DATA_MODEL 3.1）。 |
| 14 | 采纳。 |
| 15 | **改**：str 与 list[str] 字段接受 YAML 整数并转字符串（手写 `volume: 12` 合法）；`year`、`rating` 仍只收整数，布尔与浮点仍拒绝（DATA_MODEL 3.2）。 |
| 16–19、21、22 | 采纳。 |
| 20 | 采纳。ARCHITECTURE 第 2 节写明：core 内部可直接用模块级 `atomic_write`，services 一律经 `Library`。 |
| 24、26、28、31、33、36 | 采纳。 |
| 25 | **改**：中文前缀要支持。`characterization.yaml` 的 `prefixes` 改为 `{name, aliases}`（兼容纯字符串），允许粘连写法（DATA_MODEL 第 5 节）。 |
| 27 | **改**：DOI 只保留一个归一化函数 `core.models.normalize_doi`，内含占位值 → None、URL 解码、多前缀、尾随标点；`Paper.doi` 用它。不合法 DOI 笔记校验不拒绝，doctor 新增 `doi_invalid`（DATA_MODEL 3.2）。 |
| 29 | 采纳（期刊缺失写 `unknown`，以 DATA_MODEL 为准；`preserve` 不写死）。入库时年份/期刊缺失先进审核，不直接生成 `unknown-` citekey（规格 05 第 3.3 节）。 |
| 30 | 采纳。不加"关闭全文索引"的配置项，DATA_MODEL 第 7 节删掉该说法并补记内部表。 |
| 32 | 采纳 state 行模型放 `state.py`（ARCHITECTURE 第 4 节已改）；非法取值改用 `invalid_argument`；`job_*` 签名在规格 05 第 2.1 节定，`wanted_*` 留到规格 08。 |
| 34、35 | 采纳（含额外的 `performance_invalid`、doctor 有 error 时退出码 1）。 |
| 37 | 采纳。`commands.py` 超过约 400 行再拆包；用户级默认库配置在规格 06 定。 |
| 38 | 采纳；适配器字段的 Protocol 类型与 `ServiceContext.open(adapters=...)` 见规格 04 第 7 节。 |

**文档改动**：

- `DATA_MODEL.md`：`[ingest].exclude_folder_names`；围栏代码块与小节规则；整数转字符串的宽松规则；DOI 单一归一化；表征方法前缀带别名；index 内部表；state 新增 `needs_ocr`、台账 `excluded`/`in_progress`、`jobs.heartbeat_at`、`extract_cache` 表；第 10 节新增"state.db 纯增量改动不递增 format_version"的规则。
- `ARCHITECTURE.md`：适配器可 import 的 core 模块清单、`adapters.base`/`http` 例外、`prompts` 层；错误码→HTTP 表；CLI 新增 `debug` 组与 `--library` 位置、错误输出约定；services 增加 `enrich`。
- `specs/03-migration.md`：新增第 0 节"核心层修补"（7 项）；旧 ingest 状态到台账的映射；新库 `exclude_folder_names=["电镜资料"]`。
- 新增 `specs/04-adapters.md`、`specs/05-ingest.md`。原计划在阶段 3 关口写，按用户要求提前；若阶段 3 的迁移结果暴露出影响 04/05 的问题，届时再修订。

**留给后续规格的问题**（不阻塞阶段 3–5）：

- 作者名的结构化存储（回归用例 `test_author_names_not_split_by_last_word` 要求 given/family）：`Paper.authors` 仍为 `list[str]`；Crossref 的结构化姓名目前只在入库时用来拼"名 姓"。阶段 7 写 exports/引用样式规格时决定是否加字段（属格式改动）。
- 用户级配置文件（默认库路径等）：规格 06。
- `paper list --text` 不搜 tags（tags 用 `tags_any` 过滤）。界面需要时在规格 09 决定。
- 第 1–10 条（阶段 1 遗留）本次未处理，仍待定。

### 阶段 2 第三段 — state + doctor + CLI（执行档）

产出：`core/state.py`、`services/context.py`、`services/doctor.py`、`interfaces/cli/commands.py`（library init/info、paper list/show、index rebuild、doctor）及 `test_state.py`、`test_doctor.py`、`test_cli.py`。models、note_io、library、vocab、textsim、citekey、index 未改。**阶段 2 验收清单四条通过**：pytest 274 项全过、`core/` 覆盖率 98.0%（≥90%）；ruff、ruff format、pyright 无报错；`test_layering` 通过；`doctor --json` 对样例库恰好报出：`similar_titles`（Hybrid-Membrane-Design 与 -2）、`missing_main_file`（Layered-Oxide-Transport、unknown-unknown-Sparse-Record）、`tag_not_in_vocab`（未收录标签）、`characterization_unmapped`（wacky probe）、`missing_text`（info，10 篇）；`paper list --text Nickel --json` 命中 `2023-JACS-Nickel-Catalyst-Selective`。回归用例同名测试：`test_ingest_resume_keyed_by_sha256`、`test_state_write_is_atomic`（state 部分）、`test_concurrent_writes_no_lost_update`（state 部分）。

踩坑：

- 两个 SQLite 连接同时首次打开 state.db，`PRAGMA journal_mode=WAL` 与建表会报 `database is locked`，且 `meta` 的初始插入会撞主键；改为重试加 `INSERT OR IGNORE`。
- 在样例库目录里直接跑 CLI 会生成 `tests/fixtures/library_small/.papernest/index.db`（已 gitignore），但会让 `test_sync_sample_library`（期望新增 12 篇）失败；手动跑完要删掉该目录。测试里一律用 `small_lib_path` 副本。
- 本机终端是 GBK，直接看 CLI 中文输出会乱码，用 `PYTHONIOENCODING=utf-8` 或 `--json | python` 查看。

### 阶段 2 第二段 — vocab + textsim + citekey + index（执行档）

产出：`core/vocab.py`、`core/textsim.py`、`core/citekey.py`、`core/index.py`、样例库词表三份，以及四份单元测试；`errors.py` 增加 `VOCAB_CONFLICT`。models、note_io、library 未改。pytest 236 项全过，`core/` 覆盖率 97.7%，ruff、ruff format、pyright、`test_layering` 通过。`find_similar_titles` 1 万条性能测试与 `sync` 增量测试（改一个文件只重解析一个）均已建。回归用例同名测试：`test_journal_abbr_canonical_mapping`、`test_top_journals_match_normalizes_journal_names`、`test_characterization_prefix_variants_normalized`、`test_unmapped_prefix_not_in_frontmatter`（vocab 与 index 两侧）、`test_citekey_collision_case_insensitive`、`test_dedupe_title_normalization`、`test_crossref_title_html_tags_stripped_on_ingest`（textsim 部分）、`test_missing_doi_placeholders_single_definition`（定义部分）、`test_title_dedupe_does_not_bleed_across_bib_entries`、`test_recent_added_not_affected_by_rewrite`、`test_keyword_index_counts_from_structured_lists`。

踩坑：

- 环境原先没有 numpy，`rapidfuzz.process.cdist` 不可用，后来按用户要求装上，见待决定第 28 条。
- SQLite 的 `bm25()` 只能在直接查询 FTS 表的语句里用，放进带 JOIN 的子查询会报"unable to use function bm25"；要用 `AS MATERIALIZED` 的 CTE 单独取分。
- 仓库有保存即格式化的钩子，Write 之后文件内容会被 ruff 改写，再 Edit 前要重新读。
- CI 跑 Python 3.11：不要用 PEP 695 的 `def f[T]()` 泛型语法。

### 阶段 2 第一段 — models + note_io + library（执行档）

产出：`core/models.py`、`core/note_io.py`、`core/library.py`、样例库 `tests/fixtures/library_small/`、`tests/conftest.py` 与三份单元测试。`core/` 覆盖率 97%；pytest 128 项、ruff、pyright、`test_layering` 全过。回归用例已建同名测试：`test_list_fields_with_commas_roundtrip`、`test_frontmatter_values_with_colon_roundtrip`、`test_empty_field_does_not_swallow_newline`、`test_notes_written_with_lf_only`、`test_author_names_not_split_by_last_word`、`test_concurrent_writes_no_lost_update`、`test_state_write_is_atomic`（库层原子写部分，`state` 部分留第三段）。

踩坑：

- 用 bash 的 heredoc 写含引号与反斜杠的测试文件会失败或被转义，改用 Write 工具。
- Windows 文件系统大小写不敏感，`X.PDF` 与 `X.pdf` 是同一个文件，测试不能依赖它们并存。
- 样例库由一次性脚本经 `dump_note` 生成（脚本不入库），所以样例笔记本身就是规范输出，测试断言 `dump(parse(文件)) == 文件`。


### 定名 PaperNest（架构档）

- 用户定名 **PaperNest**，取代"PaperTrail 2.0"。全部文档、代码、包名、命令、环境变量前缀、库内文件名已改（规则见 `ARCHITECTURE.md` 第 1 节）。指向旧系统的引用（旧库路径、旧启动器文件名）保持原样。
- git 身份定为 `Eggy`（仓库级），历史提交作者已全部改写为 Eggy。
- 新建公开仓库 `https://github.com/Wiolic/PaperNest` 并推送 `main`。旧仓库 `Wiolic/PaperTrail`（v1）未动。用户授权范围：只 push；不发版、不改仓库设置、不强推。

### 阶段 1 — 工程脚手架（执行档）

产出：规格第 1 节全部文件；环境新装 uv 0.13.8、Node 26.13.1（npm 11.20.0），均经用户同意。验收清单已逐条跑通（浏览器渲染未目测，用 HTTP 取回页面与 API 验证）。

踩坑：

- 新装的 uv/Node 不在已开终端的 PATH 里，需刷新 PATH 或重开终端。
- 构建出 `web_dist` 后，测试里在 `create_app()` 之后加路由会被 `/` 的静态挂载盖住；错误处理器测试因此先把 `WEB_DIST` 指到不存在的目录。
- 初次写 `.gitignore` 误覆盖了已有文件的 `.env` 行，已补回。

### 阶段 0 — 规格奠基（架构档）

产出：

- `docs/PLAN.md`：总路线图
- `docs/ARCHITECTURE.md`：分层、模块、约定、选型
- `docs/DATA_MODEL.md`：库格式 v1
- `docs/LEGACY_MAP.md`：旧功能对照与回归用例（由 Sonnet 子代理阅读旧代码后编写）
- `docs/specs/01-scaffold.md`、`02-core.md`、`03-migration.md`
- `CLAUDE.md`：开发约定

本机环境：git 2.55、Python 3.12.10、gh 已安装；**uv 与 Node 未安装**，阶段 1 第一步要装。

旧库中新增了一个文件 `REBUILD_PLAN.md`（计划副本，经用户同意）。

后续阶段的规格由谁在何时写：

| 规格 | 何时写 |
|---|---|
| 04 适配层、05 入库流水线 | 已于阶段 2 验收时写成 |
| 06 API/CLI/MCP、07 知识功能 | 阶段 5 验收关口 |
| 08 查新与下载、09 前端设计 | 阶段 7 结束后 |
| 10 Word、11 打包 | 阶段 9 结束后 |
