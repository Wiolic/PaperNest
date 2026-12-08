# Changelog

本文件格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。尚未发版，下列均在 Unreleased；各阶段细节见 `docs/STATUS.md`。

## [Unreleased]

### Added

- **工程脚手架**（阶段 1）：包结构、错误类型 `PaperNestError`/`ErrorCode`、CLI、健康检查 API、前端空壳、CI。
- **核心库**（阶段 2）：数据模型、笔记读写、`Library`（原子写、回收区）、词表、citekey、全文索引、状态库、`doctor` 体检。
- **旧库迁移**（阶段 3）：`migrate-legacy` 先分析、`--apply` 才写，结束自动校验。
- **适配层**（阶段 4）：LLM（DeepSeek 兼容接口）、Crossref、OpenAlex、PDF 文本抽取（pypdfium2）、Word；`paper enrich` 补卷期页。
- **入库**（阶段 5）：inbox → 预览 → 入库；去重、DOI 核实、SI 配对、七节精读笔记、审核队列。
- **三入口**（阶段 6）：REST API（会话令牌 + Host 校验）、CLI、MCP 服务。
- **知识工具**（阶段 7）：引文献（support/partial/contradict）、主题综述与 docx 导出、重生成笔记、性能数据抽取、BibTeX/RIS/xlsx/文件夹导出、维护（改名、合并、删除、规范化）。
- **查新与下载**（阶段 8）：按领域用 OpenAlex 查新、待下载清单、开放获取下载、用户浏览器协助下载并自动接住入库。
- **浏览器扩展**（阶段 8b）：Edge/Chrome 扩展在出版商页面自动取 PDF 交给本机接收端；配对令牌存系统凭据库。
- **网页界面**（阶段 9）：总览、文献库（URL 驱动筛选、计数、分页、右侧阅读窗格）、入库与审核、引文献、综述（`[[citekey]]` 实时校验）、查新与下载（协助下载面板）、任务（SSE 进度、日志、取消）、设置（库、密钥、课题说明、词表、库配置、扩展配对、维护与回收区、用量）。后端补口：总览、facets、系统程序打开、最近的库、扩展配对、任务实时快照、建库预览、OpenAPI 导出与类型生成。

### Changed

- 界面配色改为 Claude 风格（暖米白底、衬线标题、白色卡片）+ 明亮蓝强调色，取代原定的蓝色莫兰迪（2026-12-09 用户决定）。
- PDF 文本抽取从 PyMuPDF 换成 pypdfium2（许可原因）。
- 订阅文献由"软件驱动浏览器下载"改为"用户浏览器协助下载 + 浏览器扩展"。

### Fixed

- 前端路由（如 `/library`）刷新或直接打开不再 404。
- 任务排队→运行的状态能实时显示；LLM 重试期间取消任务能及时生效。
- SSE 地址里的会话令牌不再出现在访问日志中。
