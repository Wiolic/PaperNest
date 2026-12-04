"""导出工具。导出物可再生，覆盖同名文件不算破坏；folder 才会写到库外。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations

from papernest.core.models import Status
from papernest.interfaces.mcp.results import run
from papernest.services import export_ops
from papernest.services.context import ServiceContext
from papernest.services.export_ops import DestPolicy, ExportKind, ExportRequest
from papernest.services.papers import PaperSelection

EXPORT = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)


def build_selection(
    citekeys: list[str] | None,
    tags: list[str] | None,
    journals: list[str] | None,
    top_journals: bool,
    title_regex: str | None,
    keyword_regex: str | None,
    year_from: int | None,
    year_to: int | None,
    status: list[Status] | None,
) -> PaperSelection:
    """只给一端年份时另一端取开放值；其余校验交给 select_papers。"""
    years: tuple[int, int] | None = None
    if year_from is not None or year_to is not None:
        years = (0 if year_from is None else year_from, 9999 if year_to is None else year_to)
    return PaperSelection(
        citekeys=citekeys or [],
        tags=tags or [],
        journals=journals or [],
        top_journals=top_journals,
        title_regex=title_regex,
        keyword_regex=keyword_regex,
        years=years,
        status=status or [],
    )


def register(server: MCPServer, ctx: ServiceContext) -> None:
    @server.tool(annotations=EXPORT)
    def export(
        kind: ExportKind,
        citekeys: list[str] | None = None,
        tags: list[str] | None = None,
        journals: list[str] | None = None,
        top_journals: bool = False,
        title_regex: str | None = None,
        keyword_regex: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        status: list[Status] | None = None,
        name: str | None = None,
        dest: str | None = None,
        apply: bool = False,
    ) -> CallToolResult:
        """导出文献清单与副本。只写库的 exports/，不改笔记与文件。

        kind：bib、ris、xlsx（可用 name 指定文件名，不含扩展名）；readable（折行笔记，
        每篇一个文件）；index、keywords（全库索引，忽略选择条件）；folder（把选中文献的
        主文件与可读笔记复制到 exports/ 下的子文件夹，必须至少给一个选择条件）。
        folder 的 dest 可省略，缺省为 exports/folder-<时间戳>；给出时必须是绝对路径，
        且位于该库的 exports/ 之内，否则报 invalid_argument（错误信息里有该库 exports/ 的路径）。
        选择条件（citekeys、tags、journals、top_journals、title_regex、keyword_regex、
        year_from、year_to、status）取交集；都不给表示全库（folder 除外）。
        folder 的 apply 缺省 false：只返回将要复制的清单；apply=true 才写。其他 kind
        直接生成（导出物可覆盖、可再生）。返回 kind、applied、paths（库内为相对库根的路径）。
        """

        def body() -> object:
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
            req = ExportRequest(selection=sel, name=name, dest=dest, apply=apply)
            return export_ops.run_export(ctx, kind, req, dest_policy=DestPolicy.EXPORTS_ONLY)

        return run(body)
