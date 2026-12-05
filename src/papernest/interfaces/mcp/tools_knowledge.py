"""知识工具：引文献、主题综述、重生成、性能数据（规格 07 第 8 节）。

耗时的（cite、topic_draft、paper_regenerate、perf_extract）提交后台任务并返回 job_id，之后用
job_wait 等结果。改库的（paper_regenerate、perf_extract、topic_save）`apply` 缺省 false，
只返回预览；
预览里写明预计 LLM 调用次数。cite 预计调用超过 20 次时须 `confirm=true`。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import Status
from papernest.interfaces.mcp._common import build_selection, done, preview, queued
from papernest.interfaces.mcp.results import run
from papernest.services import cite_ops, topics
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobRunner
from papernest.services.knowledge_ops import (
    build_perf_query,
    preview_performance,
    preview_regenerate,
    save_topic_request,
    topic_docx_request,
)
from papernest.services.papers import select_papers
from papernest.services.performance import PerfParams, query_performance
from papernest.services.regenerate import RegenParams
from papernest.services.topics import DraftParams

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
# 调 LLM、写 exports/ 或任务表，但不改笔记
LLM_ADDITIVE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
# 会改库（重写笔记、覆盖性能数据）且调 LLM
LLM_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)
LOCAL_WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)
EXPORT = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


def register(server: MCPServer, ctx: ServiceContext, runner: JobRunner) -> None:
    @server.tool(annotations=LLM_ADDITIVE)
    def cite(
        text: str,
        mode: Literal["sentence", "paragraph"] = "sentence",
        keywords: list[str] | None = None,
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
    ) -> CallToolResult:
        """为一句话（mode=sentence）或一段文字（mode=paragraph）在库里找可引用的文献。

        会调用 LLM，提交后台任务并返回 {job_id, status: "queued", estimated_calls_max}；之后用
        job_wait 取结果：每条论点给出 support / contradict / unclear 的文献与理由，不需要引用的
        论点写明原因。不改笔记。keywords 是单句模式的检索短语（缺省由 LLM 生成）。选择条件
        （citekeys、tags、journals、top_journals、title_regex、keyword_regex、year_from、year_to、
        status）限定候选范围，取交集。预计最多调用 LLM 超过 20 次时必须 confirm=true，否则报
        confirmation_required（details.estimated_calls 是预计次数）、不调 LLM。
        """

        def body() -> dict[str, Any]:
            sel = build_selection(
                citekeys,
                tags,
                journals,
                top_journals,
                title_regex,
                keyword_regex,
                year_from,
                year_to,
                status,
            )
            req = cite_ops.CiteRequest(
                text=text,
                mode=mode,
                keywords=keywords or [],
                selection=sel,
                max_candidates=max_candidates,
                confirm=confirm,
            )
            params = cite_ops.prepare_cite(ctx, req)
            calls = cite_ops.plan_cite_request(ctx, req).plan.estimated_calls_max
            job_id = runner.submit("cite", params.model_dump(mode="json"))
            return {**queued(job_id), "estimated_calls_max": calls}

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def topic_digest(
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
    ) -> CallToolResult:
        """列出选中文献的综述素材（标题、体系、方法要点、关键结果、疑似重复）。只读，不调 LLM。

        至少要给 citekeys、tags、title_regex、keyword_regex 之一，不能直接取全库。
        """
        return run(
            lambda: topics.build_digest(
                ctx,
                build_selection(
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
            )
        )

    @server.tool(annotations=LLM_ADDITIVE)
    def topic_draft(
        name: str,
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
    ) -> CallToolResult:
        """让 LLM 为选中文献起草主题综述（1 次总结档调用），提交后台任务并返回 job_id。

        草稿写到 exports/topics/<名>.draft.md，不改 topics/ 与笔记；满意后用 topic_save 保存。
        选择条件同 topic_digest（至少给一个）。用 job_wait 取结果（含 Markdown 草稿）。
        """

        def body() -> dict[str, Any]:
            sel = build_selection(
                citekeys,
                tags,
                journals,
                top_journals,
                title_regex,
                keyword_regex,
                year_from,
                year_to,
                status,
            )
            params = DraftParams(name=name, selection=sel)
            topics.topic_slug(name)
            topics.build_digest(ctx, sel)  # 条件不合格在这里报错，不等任务失败
            return queued(runner.submit("topic_draft", params.model_dump(mode="json")))

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def topic_list() -> CallToolResult:
        """列出 topics/ 下的主题综述（引用篇数、缺失引用数、是否有 docx 与草稿）。只读。"""
        return run(lambda: topics.list_topics(ctx))

    @server.tool(annotations=READ_ONLY)
    def topic_show(name: str) -> CallToolResult:
        """读一篇主题综述的 Markdown 原文。只读。找不到时报 source_missing。"""

        def body() -> dict[str, Any]:
            return {
                "name": name,
                "slug": topics.topic_slug(name),
                "markdown": topics.read_topic(ctx, name),
            }

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def topic_check(name: str | None = None, markdown: str | None = None) -> CallToolResult:
        """检查综述里的 [[citekey]] 引用是否都在库里。name（已保存的综述）与 markdown（一段
        文字）二选一。返回出现的 citekey、缺失的 citekey 与 ok。只读。
        """

        def body() -> Any:
            if (name is None) == (markdown is None):
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "name 与 markdown 请二选一")
            text = markdown if markdown is not None else topics.read_topic(ctx, name or "")
            return topics.check_topic(ctx, text)

        return run(body)

    @server.tool(annotations=LOCAL_WRITE)
    def topic_save(name: str, markdown: str, apply: bool = False) -> CallToolResult:
        """把 Markdown 保存为 topics/<名>.md（新建或覆盖）。

        apply 缺省 false：只返回预览（新建还是覆盖、覆盖时的差异、引用检查），不写文件；
        apply=true 才写入。覆盖会替换原文，请先用 topic_show 读原文。
        """

        def body() -> dict[str, Any]:
            out = save_topic_request(ctx, name, markdown, apply)
            return done(out) if out.applied else preview(out)

        return run(body)

    @server.tool(annotations=EXPORT)
    def topic_docx(name: str) -> CallToolResult:
        """把已保存的综述转成 Word 文档，写到库的 exports/topics/<名>.docx，返回文件路径。

        缺失的 citekey 照样生成，并在 missing_citekeys 里列出。可覆盖、可再生，不改综述原文。
        """
        return run(lambda: topic_docx_request(ctx, name))

    @server.tool(annotations=LLM_WRITE)
    def paper_regenerate(
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
        include_read: bool = False,
        limit: int = 20,
        force: bool = False,
        with_si: bool = True,
        apply: bool = False,
    ) -> CallToolResult:
        """用 LLM 重写选中笔记的正文小节与抽取字段（保护字段如标题、作者、tags、status 不动）。

        apply 缺省 false：只返回预览（目标、跳过原因、预计 LLM 调用次数 estimated_llm_calls；
        超过 20 次时 notice 会写明）。apply=true 提交后台任务并返回 job_id，用 job_wait 等待。
        缺省跳过 status 为 read 的笔记（include_read=true 才重写）；force=true 忽略"已是最新"；
        with_si 决定是否把 SI 文字附进输入。选择条件同 topic_digest，都不给表示全库
        （受 limit 限制）。
        """

        def body() -> dict[str, Any]:
            sel = build_selection(
                citekeys,
                tags,
                journals,
                top_journals,
                title_regex,
                keyword_regex,
                year_from,
                year_to,
                status,
            )
            params = RegenParams(
                selection=sel,
                include_read=include_read,
                limit=limit,
                force=force,
                with_si=with_si,
            )
            if not apply:
                pv = preview_regenerate(ctx, params)
                return {
                    **preview(pv),
                    "estimated_llm_calls": pv.estimated_calls,
                    "notice": pv.notice,
                }
            select_papers(ctx, sel)
            return queued(runner.submit("regenerate", params.model_dump(mode="json")))

        return run(body)

    @server.tool(annotations=LLM_WRITE)
    def perf_extract(
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
        limit: int = 20,
        force: bool = False,
        apply: bool = False,
    ) -> CallToolResult:
        """从全文里抽取性能数据写入 data/performance.csv（每篇一次 LLM 调用）。

        apply 缺省 false：只返回预览（目标篇、跳过原因、预计 LLM 调用次数 estimated_llm_calls；
        超过 20 次时 notice 会写明）。apply=true 提交后台任务并返回 job_id，用 job_wait 等待。
        已有性能数据的篇缺省跳过，force=true 才重抽（会替换这些篇原有的行）。
        """

        def body() -> dict[str, Any]:
            sel = build_selection(
                citekeys,
                tags,
                journals,
                top_journals,
                title_regex,
                keyword_regex,
                year_from,
                year_to,
                status,
            )
            params = PerfParams(selection=sel, limit=limit, force=force)
            if not apply:
                pv = preview_performance(ctx, params)
                return {
                    **preview(pv),
                    "estimated_llm_calls": pv.estimated_calls,
                    "notice": pv.notice,
                }
            select_papers(ctx, sel)
            return queued(runner.submit("performance", params.model_dump(mode="json")))

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def perf_query(
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
        test_types: list[Literal["half-cell", "MEA", "full-cell", "unknown"]] | None = None,
        reaction: str | None = None,
        electrolyte: str | None = None,
        ranges: dict[str, list[float | None]] | None = None,
        sample_role: Literal["main", "control"] | None = None,
        limit: int = 100,
    ) -> CallToolResult:
        """按条件查性能数据（只读，不调 LLM）。各条件取交集，按 (citekey, 行号) 排序。

        reaction 忽略大小写整串相等；electrolyte 忽略大小写子串；ranges 形如
        {"overpotential_mV": [null, 300], "temperature_C": [60, null]}（含边界，null 不限，
        只能用数值列，值为空的行不满足范围条件）。sample_role 取 main（本文主样品）或 control
        （对照），不给则不过滤，样品角色为空的旧行不满足该条件。limit 缺省 100。
        """

        def body() -> Any:
            sel = build_selection(
                citekeys,
                tags,
                journals,
                top_journals,
                title_regex,
                keyword_regex,
                year_from,
                year_to,
                status,
            )
            query = build_perf_query(
                sel,
                test_types=test_types,
                reaction=reaction,
                electrolyte=electrolyte,
                ranges=ranges,
                sample_role=sample_role,
                limit=limit,
            )
            return query_performance(ctx, query)

        return run(body)
