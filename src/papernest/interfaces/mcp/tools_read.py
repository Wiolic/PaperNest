"""只读工具：不改库内容（paper_list/search 会按需同步索引，索引是可再生的派生数据）。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

from datetime import date, datetime
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import SearchQuery, SortKey
from papernest.core.models import PaperType, Status
from papernest.interfaces.mcp.results import run
from papernest.services import doctor as doctor_service
from papernest.services import papers as papers_service
from papernest.services import review as review_service
from papernest.services import settings
from papernest.services.context import ServiceContext
from papernest.services.ingest_plan import list_inbox

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)


def _since(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"since 须为 YYYY-MM-DD：{value}", {"since": value}
        ) from None
    return datetime(d.year, d.month, d.day)


def register(server: MCPServer, ctx: ServiceContext) -> None:
    @server.tool(annotations=READ_ONLY)
    def library_info() -> CallToolResult:
        """查看当前文献库：路径、名称、格式版本、文献篇数、词表条目数。只读。"""
        return run(lambda: settings.library_info(ctx))

    @server.tool(annotations=READ_ONLY)
    def paper_list(
        text: str | None = None,
        fulltext: bool = False,
        tag: Annotated[list[str] | None, Field(description="含任一标签")] = None,
        tag_all: Annotated[list[str] | None, Field(description="同时含全部标签")] = None,
        journal: list[str] | None = None,
        top_only: bool = False,
        year_from: int | None = None,
        year_to: int | None = None,
        type: list[PaperType] | None = None,
        status: list[Status] | None = None,
        has_pdf: bool | None = None,
        note_basis: Annotated[
            list[Literal["fulltext", "abstract", "metadata"]] | None,
            Field(description="笔记来历：fulltext 全文笔记、abstract 仅据摘要、metadata 只有题录"),
        ] = None,
        sort: SortKey = "added_desc",
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=500)] = 50,
    ) -> CallToolResult:
        """按条件列出文献（标签、期刊、年份、类型、状态、关键词，可含全文）。只读。

        返回 total 与本页的文献摘要；用 offset/limit 翻页。看单篇详情请用 paper_show。
        """
        return run(
            lambda: papers_service.list_papers(
                ctx,
                SearchQuery(
                    text=text,
                    include_fulltext=fulltext,
                    tags_any=tag or [],
                    tags_all=tag_all or [],
                    journals=journal or [],
                    top_journals_only=top_only,
                    year_from=year_from,
                    year_to=year_to,
                    types=type or [],
                    status=status or [],
                    has_pdf=has_pdf,
                    note_basis=note_basis or None,
                    sort=sort,
                    offset=offset,
                    limit=limit,
                ),
            )
        )

    @server.tool(annotations=READ_ONLY)
    def paper_show(citekey: str) -> CallToolResult:
        """查看一篇文献：元数据、各分节、笔记正文，以及 PDF 与 SI 文件的本机路径。只读。"""
        return run(lambda: papers_service.show_paper(ctx, citekey))

    @server.tool(annotations=READ_ONLY)
    def paper_search(
        query: str,
        fulltext: bool = False,
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
    ) -> CallToolResult:
        """按相关度检索文献；fulltext=true 时同时查 PDF 全文缓存。只读。"""
        return run(
            lambda: papers_service.search_papers(ctx, query, include_fulltext=fulltext, limit=limit)
        )

    @server.tool(annotations=READ_ONLY)
    def doctor() -> CallToolResult:
        """检查库的健康状况（笔记格式、文件对应、索引一致性等），返回问题清单。只读。"""
        return run(lambda: doctor_service.check(ctx))

    @server.tool(annotations=READ_ONLY)
    def inbox_list() -> CallToolResult:
        """列出 inbox 里待入库的文件。只读。"""
        return run(lambda: list_inbox(ctx))

    @server.tool(annotations=READ_ONLY)
    def review_list(status: str = "open", kind: str | None = None) -> CallToolResult:
        """列出审核条目（入库时需要裁决的情形）。只读。

        status 取 open（缺省）、resolved、dismissed、all；kind 取 duplicate、doi_unverified、
        si_pairing、metadata_missing、non_journal、needs_ocr。
        """
        return run(lambda: review_service.list_items(ctx, status=status, kind=kind))

    @server.tool(annotations=READ_ONLY)
    def review_show(item_id: str) -> CallToolResult:
        """查看一个审核条目的全部内容与可选的裁决 action。只读。"""

        def body() -> dict[str, object]:
            item = review_service.get_item(ctx, item_id)
            return {**item.model_dump(mode="json"), "actions": review_service.ACTIONS[item.kind]}

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def config_library_show() -> CallToolResult:
        """查看库配置（papernest.toml 的全部内容，不含密钥）。只读；MCP 不提供修改。"""
        return run(lambda: settings.show_library_config(ctx))

    @server.tool(annotations=READ_ONLY)
    def profile_show() -> CallToolResult:
        """查看 profile.md（课题背景，入库时提供给 LLM）。只读；MCP 不提供修改。"""
        return run(lambda: settings.show_profile(ctx))

    @server.tool(annotations=READ_ONLY)
    def vocab_show(name: str) -> CallToolResult:
        """查看词表的 YAML 原文；name 取 tags、journals、characterization、discovery。

        只读，MCP 不提供修改。
        """
        return run(lambda: settings.show_vocab(ctx, name))

    @server.tool(annotations=READ_ONLY)
    def usage(since: str | None = None) -> CallToolResult:
        """汇总 LLM 调用用量（按档位与模型）；since 为 YYYY-MM-DD，缺省统计全部。只读。"""
        return run(lambda: settings.usage_summary(ctx, _since(since)))
