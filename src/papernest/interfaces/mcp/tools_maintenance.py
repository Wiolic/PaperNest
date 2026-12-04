"""维护工具：删除、改名、合并、列回收区。

不给 inbox_clear、rename_journal_abbr、trash_restore、normalize_characterization：
这些留给 CLI 与界面，agent 只做单篇级的维护。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations

from papernest.interfaces.mcp.results import run
from papernest.services import maintenance as mt
from papernest.services import maintenance_ops as ops
from papernest.services.context import ServiceContext

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)


def _preview(value: Any) -> dict[str, Any]:
    return {"applied": False, "preview": value}


def _done(value: Any) -> dict[str, Any]:
    return {"applied": True, "result": value}


def register(server: MCPServer, ctx: ServiceContext) -> None:
    @server.tool(annotations=WRITE)
    def paper_delete(
        citekeys: list[str], apply: bool = False, confirm: bool = False
    ) -> CallToolResult:
        """删除文献：笔记、主文件、SI、全文缓存进回收区，并清掉其他笔记 related 里的引用。

        apply 缺省 false：只返回预览（将删的文件、被改的笔记、仍引用它们的综述），不改库；
        apply=true 才执行。一次删除超过 5 篇时必须同时 confirm=true，否则报 invalid_argument、
        不执行。删除进回收区、不是永久删除，可在 CLI（trash restore）或界面里恢复。
        """

        def body() -> dict[str, Any]:
            req = ops.DeleteRequest(citekeys=citekeys, confirm=confirm)
            if not apply:
                return _preview(ops.plan_delete_request(ctx, req))
            return _done(ops.apply_delete_request(ctx, req))

        return run(body)

    @server.tool(annotations=WRITE)
    def paper_rename(old: str, new: str, apply: bool = False) -> CallToolResult:
        """改 citekey，同步改笔记与主文件、SI、全文缓存的文件名，以及全库的引用、台账和性能数据。

        apply 缺省 false：只返回预览，不改库；apply=true 才执行。new 必须是合法 citekey 且
        不与现有的重名（大小写不敏感）。执行是一个事务，失败会回滚。
        """

        def body() -> dict[str, Any]:
            req = ops.RenameRequest(old=old, new=new)
            if not apply:
                return _preview(ops.plan_rename_request(ctx, req))
            return _done(ops.apply_rename_request(ctx, req))

        return run(body)

    @server.tool(annotations=WRITE)
    def paper_merge(winner: str, loser: str, apply: bool = False) -> CallToolResult:
        """把重复的 loser 合并进 winner：winner 缺的 DOI 与关键词取自 loser，SI 并入，
        全库对 loser 的引用改指 winner，loser 其余文件进回收区。

        apply 缺省 false：只返回预览，不改库；apply=true 才执行。执行后会复核 SI 与引用，
        有新问题则整体回滚。loser 的文件进回收区，可在 CLI（trash restore）或界面里恢复。
        """

        def body() -> dict[str, Any]:
            req = ops.MergeRequest(winner=winner, loser=loser)
            if not apply:
                return _preview(ops.plan_merge_request(ctx, req))
            return _done(ops.apply_merge_request(ctx, req))

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def trash_list() -> CallToolResult:
        """列出回收区里的条目（编号、产生它的操作、时间、文件）。只读，不改库。

        恢复回收条目请用 CLI 的 trash restore 或界面；MCP 不提供恢复与清空。
        """
        return run(lambda: mt.list_trash(ctx))
