# PaperNest

文献精读笔记库：把 PDF 放进 inbox，PaperNest 抽取元数据、用 LLM 写一篇结构化精读笔记，存成纯文本 Markdown；再用全文索引、查新、协助下载、引文献、主题综述把这些笔记用起来。笔记是普通文件，可以放进 git、用任何编辑器打开。

> 开发中（0.1.0.dev0）：尚未发版，接口与库格式仍可能变化。进度见 [`docs/STATUS.md`](docs/STATUS.md)，路线图见 [`docs/PLAN.md`](docs/PLAN.md)。

## 能做什么

| 功能 | 说明 |
|---|---|
| 入库 | 拖 PDF/Word 进 inbox → 预览 → 入库：去重、DOI 核实（Crossref/OpenAlex）、SI 配对、生成 citekey 与七节精读笔记；拿不准的进审核队列由你裁决 |
| 只有题录的条目 | 查新结果"只入题录"、粘贴 DOI 直接入库、导入 RIS/BibTeX 文件；没有 PDF 也能在 Word 里引用，笔记按摘要写简版并标明"仅据摘要"；之后拿到 PDF 按 DOI 挂回原条目，可一键按全文重写 |
| 文献库 | 筛选（关键词/全文、标签、期刊、年份、类型、状态、顶刊、有无 PDF、仅题录）、右侧阅读窗格、系统阅读器打开 PDF |
| 维护 | 改名、合并、删除（进回收区可恢复）、补卷期页、重生成笔记、抽取性能数据、体检、重建索引、词表与期刊缩写规范化 |
| 引文献 | 贴一段正文，逐句在库里找可引用的文献并判断 support / partial / contradict |
| 主题综述 | 按标签或关键词圈定篇目，LLM 起草；编辑时实时校验 `[[citekey]]`；导出 docx |
| 查新与下载 | 按领域用 OpenAlex 扫期刊 × 时间窗 × 检索式；开放获取自动下载；订阅文献由你的浏览器（可配合 PaperNest 浏览器扩展）协助下载后自动接住入库 |
| 导出 | BibTeX、RIS（EndNote 可导入）、xlsx、PDF 文件夹；查新结果也可导出 RIS/BibTeX |
| 入口 | 桌面程序（`papernest gui`）、命令行、MCP 服务（`papernest mcp`，供 Claude Code 等 agent 使用）；REST API（`papernest serve`）供脚本与浏览器扩展 |

PaperNest 不代管出版商账号密码，不规避人机验证；机构订阅文献只在你自己已登录的浏览器里下载。

## 安装与运行（开发版）

需要 Python ≥ 3.11、[uv](https://docs.astral.sh/uv/)。

```
uv sync --all-extras --dev
uv run papernest gui
```

第一次打开没有库时，桌面程序会让你新建或打开一个文献库，并自动弹出"使用说明 → 快速上手"；之后启动直接打开上次用的库。在"设置 → LLM 密钥"填入密钥（存系统凭据库，不写文件）。任何页面按 `F1` 打开使用说明。

命令行要指定库时用 `--library <路径>`，或设环境变量 `PAPERNEST_LIBRARY`，或 `papernest config set-library <路径>`。

常用命令（每个子命令都有 `--help`；改库的命令先预览，加 `--apply` 才执行）：

```
uv run papernest inbox add paper.pdf       放入 inbox
uv run papernest ingest                    预览入库；--apply 执行
uv run papernest review list               审核队列
uv run papernest cite "一段正文"            找引用
uv run papernest discover run <领域>        查新
uv run papernest export bib                导出 BibTeX
uv run papernest doctor                    体检
uv run papernest mcp                       启动 MCP 服务（stdio）
```

## 界面

桌面程序（PySide6）：左侧栏是四个入口——文献、收件、写作、设置（`Ctrl+1`…`Ctrl+4`），下面是本页分类、任务卡与"使用说明"。

- **文献**：搜索与筛选、标签管理、打星、研究笔记、插入到 Word。
- **收件**：入库、待审核、查新、待下载、入库失败集中处理，可多选批量处理。
- **写作**：在 Word 里插入并自动编号引用、引文献、主题综述。
- **设置**：文献库（切换、新建）、密钥、课题说明、词表、库配置、浏览器扩展、维护、用量。

长任务在后台跑，侧栏任务卡显示进度，点开可看日志、取消或续跑。截图见 [`docs/screens/`](docs/screens/)（虚构样例库）。旧的网页界面已于阶段 10c 退役。

## 浏览器扩展（可选）

`extension/` 是 Edge/Chrome 扩展：在你打开的出版商页面上自动取 PDF 交给 PaperNest。安装与配对见 [`extension/README.md`](extension/README.md)，配对在"设置 → 浏览器扩展"。

## 文献库长什么样

```
my-library/
  papernest.toml    库配置
  profile.md        课题说明（写进笔记的"与我课题的关联"）
  notes/            每篇一个 <citekey>.md
  papers/           PDF 与 SI
  topics/           主题综述
  vocab/            标签、期刊、表征方法、查新领域词表（YAML）
  inbox/  exports/  data/  text/
  .papernest/       索引、任务与状态数据库（可重建的部分）
```

格式定义见 [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md)，分层与接口见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

## 开发

```
uv run pytest                      测试（全量同一时刻只跑一份）
uv run ruff check . && uv run ruff format --check . && uv run pyright
node --test extension/test
uv run python scripts/make_help_shots.py   重新生成使用说明配图（虚构样例库）
```

开发约定见 [`CLAUDE.md`](CLAUDE.md)，各阶段规格在 [`docs/specs/`](docs/specs/)。

## 许可

MIT，见 [`LICENSE`](LICENSE)。
