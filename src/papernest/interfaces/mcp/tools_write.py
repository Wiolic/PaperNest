"""会改库的工具。带 `apply` 的一律缺省 false：只返回预览或"将要执行的动作"，不改任何东西。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.mcp._common import done, preview, queued
from papernest.interfaces.mcp.results import run
from papernest.services import attach as attach_service
from papernest.services import enrich as enrich_service
from papernest.services import inbox as inbox_service
from papernest.services import ingest_meta as meta_service
from papernest.services import ingest_web as web_service
from papernest.services import paper_edit as edit_service
from papernest.services import papers as papers_service
from papernest.services import review as review_service
from papernest.services import review_preview, settings
from papernest.services.context import ServiceContext
from papernest.services.enrich import EnrichRequest
from papernest.services.ingest_meta import DoiSource, FileSource, HitSource, MetaSource
from papernest.services.ingest_plan import IngestParams, plan_ingest
from papernest.services.jobs import JobRunner

WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)
ADDITIVE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
ONLINE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)


def register(server: MCPServer, ctx: ServiceContext, runner: JobRunner) -> None:
    @server.tool(annotations=ADDITIVE)
    def library_init(path: str, name: str = "我的文献库", apply: bool = False) -> CallToolResult:
        """在 path 新建一个空文献库（不会切换当前库）。

        apply 缺省 false：只预览将创建的内容；apply=true 才真正建库。
        目标位置已有库时报 library_exists。
        """

        def body() -> dict[str, Any]:
            if not apply:
                return preview(settings.plan_init_library(Path(path), name))
            return done(settings.init_library(Path(path), name))

        return run(body)

    @server.tool(annotations=ONLINE)
    def paper_enrich(
        citekeys: list[str] | None = None,
        all: bool = False,
        find_doi: bool = False,
        overwrite: bool = False,
        apply: bool = False,
    ) -> CallToolResult:
        """补齐文献的卷期页等元数据（查 Crossref）。citekeys 与 all 二选一。

        apply 缺省 false：只返回将要做的修改；apply=true 才写笔记。find_doi=true 时
        也为缺 DOI 的文献按题名查 DOI；overwrite=true 允许覆盖已有字段。
        """

        def body() -> dict[str, Any]:
            req = EnrichRequest(citekeys=citekeys, all=all, find_doi=find_doi, overwrite=overwrite)
            if not apply:
                return preview(enrich_service.plan_enrich_request(ctx, req))
            return done(enrich_service.apply_enrich_request(ctx, req))

        return run(body)

    @server.tool(annotations=WRITE)
    def index_rebuild(apply: bool = False) -> CallToolResult:
        """丢弃并重建检索索引（索引可再生，不动笔记与文件）。

        apply 缺省 false：只说明将要做什么；apply=true 才重建。
        """

        def body() -> dict[str, Any]:
            if not apply:
                return preview(
                    {
                        "action": "丢弃并重建索引",
                        "papers": len(ctx.library.list_citekeys()),
                        "note": "只重建 .papernest 下的派生数据，笔记与 PDF 不动。",
                    }
                )
            return done(papers_service.rebuild_index(ctx))

        return run(body)

    @server.tool(annotations=ONLINE)
    def ingest(
        sources: list[str] | None = None,
        recursive: bool = True,
        limit: int | None = None,
        skip_non_journal: bool | None = None,
        apply: bool = False,
    ) -> CallToolResult:
        """把来源文件夹或文件里的 PDF 入库；sources 缺省为库的 inbox/。

        apply 缺省 false：只返回入库预览（哪些文件会处理、预计 LLM 调用次数），不调 LLM。
        apply=true 提交后台任务并立即返回 {job_id, status: "queued"}；之后用 job_wait 等待
        结果，用 review_list 查看需要裁决的条目。limit 为本次最多处理的主文献篇数。
        """

        def body() -> dict[str, Any]:
            params = IngestParams(
                sources=[Path(s) for s in sources or []],
                recursive=recursive,
                limit=limit,
                skip_non_journal=skip_non_journal,
            )
            if not apply:
                return preview(plan_ingest(ctx, params))
            job_id = runner.submit("ingest", params.model_dump(mode="json"))
            return {"applied": True, "job_id": job_id, "status": "queued"}

        return run(body)

    @server.tool(annotations=ONLINE)
    def ingest_urls_plan(urls: list[str]) -> CallToolResult:
        """抓取网址并分流（1–20 个）：网页、PDF、论文落地页、失败各给出原因。
        会联网抓取，但不改库、不调 LLM。

        返回 plan_id 与逐条 route、标题、网站、中文原因、selectable；计划 1 小时内有效。
        本机与内网地址一律拒绝。确认后用 ingest_urls_apply 入库。
        """
        return run(lambda: web_service.plan_ingest_urls(ctx, urls))

    @server.tool(annotations=ONLINE)
    def ingest_urls_apply(
        plan_id: str, selected: list[int] | None = None, apply: bool = False
    ) -> CallToolResult:
        """按 ingest_urls_plan 的计划入库（会调 LLM、会写库）。
        selected 为条目序号，缺省全部可入库的条目。

        apply 缺省 false：只说明将入库哪些条目、预计 LLM 调用次数，不改任何东西；
        apply=true 提交后台任务并返回 {job_id, status: "queued"}，之后用 job_wait 取结果。
        """

        def body() -> dict[str, Any]:
            plan = web_service.get_plan(ctx, plan_id)
            chosen = [
                it
                for it in plan.items
                if it.selectable and (selected is None or it.index in selected)
            ]
            if not apply:
                return preview(
                    {
                        "plan_id": plan_id,
                        "items": [it.model_dump(mode="json") for it in chosen],
                        "llm_calls": sum(1 for it in chosen if it.route in ("pdf", "webpage")),
                    }
                )
            rec = web_service.apply_ingest_urls(ctx, plan_id, selected, runner=runner)
            return queued(rec.id)

        return run(body)

    @server.tool(annotations=ADDITIVE)
    def ingest_meta_plan(
        dois: list[str] | None = None,
        file: str | None = None,
        run_id: str | None = None,
        keys: list[str] | None = None,
        write_notes: bool | None = None,
    ) -> CallToolResult:
        """“只入题录”的预览：不写库、不触网、不调 LLM。来源三选一：dois（粘贴的 DOI）、
        file（本机的 RIS/BibTeX 文件路径）、run_id + keys（查新候选，keys 取自 discover_show）。

        返回 plan_id（1 小时有效）与逐条判定（新 / 已在库 / 无效）、预计 LLM 调用数。
        write_notes 缺省：文件为 false（只存题录），DOI 与查新候选为 true（按摘要写简版笔记）。
        确认后用 ingest_meta_apply 入库（会建条目；write_notes 为真时会调 LLM）。
        """

        def body() -> Any:
            if sum([bool(dois), file is not None, bool(run_id or keys)]) != 1:
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT, "请三选一：dois、file，或 run_id + keys"
                )
            src: MetaSource
            if dois:
                src = DoiSource(kind="doi", dois=dois)
            elif file is not None:
                src = FileSource(kind="file", path=file)
            else:
                if not run_id or not keys:
                    raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "run_id 与 keys 要一起给")
                src = HitSource(kind="hit", run_id=run_id, keys=keys)
            return meta_service.plan_ingest_meta(ctx, src, write_notes=write_notes)

        return run(body)

    @server.tool(annotations=ONLINE)
    def ingest_meta_apply(
        plan_id: str,
        selected: list[str] | None = None,
        write_notes: bool | None = None,
        confirm: bool = False,
        apply: bool = False,
    ) -> CallToolResult:
        """按 ingest_meta_plan 的计划“只入题录”：会联网核对题录、会建没有 PDF 的条目；
        write_notes 为真时每条调一次 LLM 写简版笔记。
        selected 为计划里的条目 key，缺省按计划默认勾选。

        apply 缺省 false：只说明将入库哪些条目、预计 LLM 调用次数，不改任何东西；
        apply=true 提交后台任务并返回 {job_id, status: "queued"}，之后用 job_wait 取结果。
        预计 LLM 调用超过 20 次时必须 confirm=true，否则报 confirmation_required。
        """

        def body() -> dict[str, Any]:
            plan = meta_service.get_plan(ctx, plan_id)
            if not apply:
                chosen = [
                    i
                    for i in plan.items
                    if (i.key in selected if selected is not None else i.selected_default)
                ]
                write = write_notes if write_notes is not None else plan.write_notes
                return preview(
                    {
                        "plan_id": plan_id,
                        "items": [i.model_dump(mode="json") for i in chosen],
                        "write_notes": write,
                        "llm_calls": sum(1 for i in chosen if i.verdict == "new") if write else 0,
                    }
                )
            rec = meta_service.apply_ingest_meta(
                ctx, plan_id, selected, write_notes=write_notes, confirm=confirm, runner=runner
            )
            return queued(rec.id)

        return run(body)

    @server.tool(annotations=ADDITIVE)
    def paper_attach_plan(citekey: str, path: str) -> CallToolResult:
        """预览：把本机的 PDF 挂到一篇没有主文件的条目上（不写库）。path 为本机 PDF 路径。

        返回页数、字数与警告（doi_differs：PDF 的 DOI 与条目不同；scanned：疑似扫描件）。
        确认无误后用 paper_attach_apply 挂上（复制文件，不移动原文件）。
        """
        return run(lambda: attach_service.plan_attach_pdf(ctx, citekey, Path(path)))

    @server.tool(annotations=ADDITIVE)
    def paper_attach_apply(citekey: str, path: str, apply: bool = False) -> CallToolResult:
        """把本机的 PDF 挂到没有主文件的条目上：复制到 papers/，写全文缓存，原文件保留。

        apply 缺省 false：只返回预览（同 paper_attach_plan）；apply=true 才挂上。
        条目笔记若只据摘要，结果里带 review_id（fulltext_rewrite 审核），可用 review_resolve
        决定是否按全文重写笔记。
        """

        def body() -> dict[str, Any]:
            plan = attach_service.plan_attach_pdf(ctx, citekey, Path(path))
            if not apply:
                return preview(plan)
            return done(attach_service.apply_attach_pdf(ctx, plan))

        return run(body)

    @server.tool(annotations=WRITE)
    def paper_clear_basis(citekey: str, apply: bool = False) -> CallToolResult:
        """去掉笔记上的“仅据摘要”标记（用户自己读完全文、改好笔记之后）。

        apply 缺省 false：只说明会不会有变化；apply=true 才写笔记。
        """

        def body() -> dict[str, Any]:
            if not apply:
                return preview(edit_service.plan_clear_note_basis(ctx, citekey))
            return done(edit_service.apply_clear_note_basis(ctx, citekey))

        return run(body)

    @server.tool(annotations=ADDITIVE)
    def inbox_add(paths: list[str]) -> CallToolResult:
        """把本机文件（.pdf .docx .doc）复制进库的 inbox/。会改库（只新增文件）。

        文件名会被净化，相同内容不重复写；只要有一个文件不合格就整批不写。
        """
        return run(lambda: inbox_service.add_local_files(ctx, [Path(p) for p in paths]))

    @server.tool(annotations=ONLINE)
    def review_resolve(
        item_id: str, decision: dict[str, Any], apply: bool = False
    ) -> CallToolResult:
        """裁决一个审核条目。decision 是带 action 的对象，可选 action 见 review_show 的 actions。

        各 action 的参数：use_doi 需要 doi；bind 需要 citekey；ingest 可带 year、journal、
        journal_abbr、condensed_title，网页条目还可带 title（补标题）；
        skip、exclude、keep、no_doi、ingest_as_paper、retry、attach、rewrite 无参数；
        meta_check 的 ingest 可带 use（found 或 candidate）。
        apply 缺省 false：只校验决定体并说明会发生什么，不改任何东西；apply=true 才执行，
        会导致入库的裁决当场完成。
        """

        def body() -> dict[str, Any]:
            if not apply:
                return preview(review_preview.preview_resolve(ctx, item_id, decision))
            return done(review_service.resolve(ctx, item_id, decision, "agent:mcp", runner=runner))

        return run(body)
