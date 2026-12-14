"""Word 引用工具（规格 10 第 10 节）。

会改文档的工具（插入、刷新、换样式、写入建议、旧文档升级）改的是用户已打开的 Word 文档，
可在 Word 里撤销，不改文献库；纯文本副本只写新文件。`word_plain` 与 `word_upgrade_legacy` 的
`apply` 缺省 false，只返回预览。自动建议调 LLM、只读文档，提交后台任务，用 job_wait 取结果，
再用 `word_autocite_apply` 写入。不提供"表移到光标处"（光标位置是用户在 Word 里的操作）。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

from dataclasses import asdict
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations

from papernest.core.models import Status
from papernest.interfaces.mcp._common import build_selection, done, preview, queued
from papernest.interfaces.mcp.results import run
from papernest.services import word
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobRunner
from papernest.services.word import AutociteChoice, AutociteParams, SelCiteParams

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
# 改 Word 文档，但可在 Word 里撤销（或只写新文件），不改库
DOC_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
# 调 LLM、只读文档
LLM_READ = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)

_UNDO = "会修改用户已打开的 Word 文档，可在 Word 里撤销。"
_DOC = "doc 是文档 key 或名字；缺省取唯一或活动文档（返回里写明是哪份）。"


def register(server: MCPServer, ctx: ServiceContext, runner: JobRunner) -> None:
    @server.tool(annotations=READ_ONLY)
    def word_status(doc: str | None = None) -> CallToolResult:
        """查看 Word 的状态。不带 doc：列出 Word 里打开的文档；带 doc：返回那一份的引用状态
        （样式、引用处数、文献数、未识别引用、库里已无的 citekey、参考文献表个数、修订开关）。

        只读，不改文档。Word 没运行报 word_unavailable（details.reason=not_running）。
        """

        def body() -> Any:
            if doc is None:
                return {"documents": word.list_documents(ctx)}
            return word.document_status(ctx, doc)

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def word_styles() -> CallToolResult:
        """列出可用的引用样式（id、名称、种类、是否可用）。只读，不需要 Word 在运行。"""
        return run(lambda: [asdict(s) for s in word.list_word_styles(ctx)])

    @server.tool(annotations=DOC_WRITE)
    def word_insert(
        citekeys: list[str], doc: str | None = None, merge_adjacent: bool = True
    ) -> CallToolResult:
        """在 Word 光标处插入 1–20 篇文献的引用，并刷新整份文档的编号与参考文献表。

        会修改用户已打开的 Word 文档，可在 Word 里撤销（一次 Ctrl+Z）。merge_adjacent 缺省
        true：光标在已有引用内或紧挨其后时合并成一处。citekey 不在库里报 citekey_not_found。
        """
        return run(lambda: word.insert_citation(ctx, doc, citekeys, merge_adjacent))

    @server.tool(annotations=DOC_WRITE)
    def word_refresh(doc: str | None = None) -> CallToolResult:
        """刷新整份文档的引用与参考文献表（库里文献变了、手动增删引用后用）。

        会修改用户已打开的 Word 文档，可在 Word 里撤销。
        """
        return run(lambda: word.refresh_document(ctx, doc))

    @server.tool(annotations=DOC_WRITE)
    def word_set_style(style: str, doc: str | None = None) -> CallToolResult:
        """给文档换引用样式并刷新。style 取自 word_styles 的 id，不在列表里报 invalid_argument。

        会修改用户已打开的 Word 文档，可在 Word 里撤销。
        """
        return run(lambda: word.set_style(ctx, doc, style))

    @server.tool(annotations=LLM_READ)
    def word_autocite(
        doc: str | None = None,
        selection_only: bool = False,
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
        max_candidates: int = 30,
        confirm: bool = False,
        estimate: bool = False,
    ) -> CallToolResult:
        """自动为 Word 文档里缺引用的句子在库里找文献。只读文档、不写。

        estimate=true 只估算（段落数、字数、分块数、预计最多调用 LLM 次数），不调 LLM。否则提交
        后台任务并返回 {job_id, status: "queued", estimated_calls_max}，用 job_wait 取结果：
        每句给出 support / contradict 的文献与默认引用 default_keys，已有引用的句子标
        already_cited，没定位到的标 located=false。预计调用超过 20 次须 confirm=true，否则报
        confirmation_required。要把建议写进文档，再调 word_autocite_apply（会修改 Word 文档）。
        selection_only=true 只分析光标所在的选中段落。选择条件限定候选文献范围，取交集。
        """

        def body() -> Any:
            params = AutociteParams(
                doc=doc,
                scope="selection" if selection_only else "document",
                selection=build_selection(
                    citekeys,
                    tags,
                    journals,
                    top_journals,
                    title_regex,
                    keyword_regex,
                    year_from,
                    year_to,
                    status,
                ),
                max_candidates=max_candidates,
                confirm=confirm,
            )
            if estimate:
                return word.estimate_autocite(ctx, params)
            est = word.prepare_autocite(ctx, params)
            job_id = runner.submit("word_autocite", params.model_dump(mode="json"))
            return {**queued(job_id), "estimated_calls_max": est.estimated_calls_max}

        return run(body)

    @server.tool(annotations=DOC_WRITE)
    def word_autocite_apply(
        job_id: str, choices: list[AutociteChoice], doc: str | None = None
    ) -> CallToolResult:
        """把 word_autocite 任务结果里选中的建议写进文档：choices 每项 {sid, citekeys}。

        会修改用户已打开的 Word 文档，可在 Word 里撤销（整批一次 Ctrl+Z）。任务必须已成功；
        文档与任务读取的不是同一份时报 invalid_argument。返回已插入的 sid、没定位到的句子
        （not_located，需用户手动插入）与刷新结果。
        """
        return run(lambda: word.apply_autocite(ctx, doc, job_id, choices))

    @server.tool(annotations=READ_ONLY)
    def word_selection_target(doc: str | None = None) -> CallToolResult:
        """读 Word 里用户选中的一句（没有选区时取光标所在的那一句），不调 LLM、不改文档。

        返回 sentence（要找文献的文字）、所在段落、是否已有引用、句末锚点（anchor 为空表示
        定位不到句末）。选区跨段、过短（< 8 字）、超过 600 字、在标题/表格/参考文献里都报
        invalid_argument。
        """
        return run(lambda: word.read_selection_target(ctx, doc))

    @server.tool(annotations=LLM_READ)
    def word_cite_selection(
        doc: str | None = None,
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
        keywords: list[str] | None = None,
        max_candidates: int = 30,
        confirm: bool = False,
    ) -> CallToolResult:
        """为 Word 里选中的一句（无选区取光标所在句）在库里找支持文献。只读文档、不写。

        当作一个论点处理（约 4 次 LLM 调用），提交后台任务并返回 {job_id, status: "queued"}，
        用 job_wait 取结果：target、support（前 5 条）、contradict、default_keys（第一条
        support）。max_candidates 超过 190 须 confirm=true，否则报 confirmation_required。
        要把引用写到该句句末，再调 word_cite_selection_apply（会修改 Word 文档）。
        keywords 给出时跳过自动取关键词。选择条件限定候选文献范围，取交集。
        """

        def body() -> Any:
            params = SelCiteParams(
                doc=doc,
                selection=build_selection(
                    citekeys,
                    tags,
                    journals,
                    top_journals,
                    title_regex,
                    keyword_regex,
                    year_from,
                    year_to,
                    status,
                ),
                keywords=keywords or [],
                max_candidates=max_candidates,
                confirm=confirm,
            )
            word.prepare_cite_selection(ctx, params)
            return queued(runner.submit("word_cite_selection", params.model_dump(mode="json")))

        return run(body)

    @server.tool(annotations=DOC_WRITE)
    def word_cite_selection_apply(job_id: str, citekeys: list[str]) -> CallToolResult:
        """把引用写到 word_cite_selection 任务所读那句话的句末（target 由服务端从任务结果取）。

        会修改用户已打开的 Word 文档，可在 Word 里撤销（一次 Ctrl+Z）。citekeys 1–20 篇，
        通常取结果里的 default_keys。任务必须已成功；文档不是取选区时的那份报 invalid_argument；
        那句话改动过找不到时返回 not_located=true 且不改文档；取目标时就没定位到句末的，才
        插在光标处并标 at_caret=true。
        """
        return run(lambda: word.apply_cite_selection_job(ctx, job_id, citekeys))

    @server.tool(annotations=DOC_WRITE)
    def word_plain(doc: str | None = None, apply: bool = False) -> CallToolResult:
        """把文档转成纯文本副本（本软件与 EndNote/Zotero 等的引用域变成普通文字），原文档不改。

        apply 缺省 false：只返回预览（各类引用与域的数量、副本路径）。apply=true 才生成副本并
        在 Word 里打开它，只写新文件，不改原文档。文档未保存报 word_unavailable
        （reason=unsaved）。
        """

        def body() -> dict[str, Any]:
            plan = word.plan_plain_copy(ctx, doc)
            if not apply:
                return preview(plan)
            return done(word.apply_plain_copy(ctx, plan))

        return run(body)

    @server.tool(annotations=DOC_WRITE)
    def word_upgrade_legacy(doc: str | None = None, apply: bool = False) -> CallToolResult:
        """把旧系统的 [n] 文字标记文档升级成本软件的引用，需要文档旁边的 <名>.citemap.json。

        apply 缺省 false：只返回预览（可转换的标记、原样保留的未知标记、库里已无的文献、旧参考
        文献小节）。apply=true 才执行：会修改用户已打开的 Word 文档，可在 Word 里撤销（一次
        Ctrl+Z）；不删除 citemap 文件。
        """

        def body() -> dict[str, Any]:
            plan = word.plan_upgrade_legacy(ctx, doc)
            if not apply:
                return preview(plan)
            return done(word.apply_upgrade_legacy(ctx, plan))

        return run(body)
