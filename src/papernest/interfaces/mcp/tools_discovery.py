"""查新与待下载清单、下载（规格 08 第 9 节）。

agent 能查新、勾选、下开放获取；不能发起机构下载、不能开登录窗口、不能清会话
（机构下载要用户在场看着窗口）。所以这里没有 login、logout 工具，acquire 只接受 oa 路线。

这里不用 `from __future__ import annotations`：SDK 靠函数签名生成参数 schema。
"""

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.mcp._common import preview, queued
from papernest.interfaces.mcp.results import run
from papernest.interfaces.shared import export_paths, install_acquire_ingest
from papernest.services import acquire as acquire_svc
from papernest.services import acquire_wanted as wanted_svc
from papernest.services import discovery as discovery_svc
from papernest.services.acquire import AcquireParams
from papernest.services.context import ServiceContext
from papernest.services.discovery import DiscoverParams
from papernest.services.discovery_export import export_refs
from papernest.services.jobs import JobRunner

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
ONLINE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
ADDITIVE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)

INSTITUTIONAL_REFUSAL = "机构下载请在界面或命令行里由用户发起"


def register(server: MCPServer, ctx: ServiceContext, runner: JobRunner) -> None:
    install_acquire_ingest()  # 下载任务完成后自动提交入库任务，回填 ingest_job_id

    @server.tool(annotations=READ_ONLY)
    def discover_fields() -> CallToolResult:
        """列出 discovery.yaml 里定义的查新领域：检索式、期刊范围、分类与上次扫描日期（水位）。

        只读，不改库。要改领域配置请用户在界面或 CLI（vocab set discovery）里改。
        """
        return run(lambda: discovery_svc.list_fields(ctx))

    @server.tool(annotations=ONLINE)
    def discover(
        field: str,
        mode: Literal["auto", "backfill", "incremental"] = "auto",
        since: str | None = None,
        queries: list[str] | None = None,
        apply: bool = False,
    ) -> CallToolResult:
        """对一个领域查新（用 OpenAlex 按期刊 × 时间窗 × 检索式穷举新发表的文献）。

        apply 缺省 false：只返回预览（时间窗、期刊解析、各检索式预计条数、请求数），
        会少量访问 OpenAlex 估数，不写库。apply=true 提交后台任务并立即返回
        {job_id, status: "queued"}，之后用 job_wait 等待；完成后用 discover_show 看候选。
        mode：auto（有水位走增量，否则回溯）、backfill、incremental。since 为显式起点
        YYYY-MM-DD。queries 只跑其中几条检索式（调试用，不推进水位）。
        """

        def body() -> dict[str, Any]:
            params = DiscoverParams.model_validate(
                {"field": field, "mode": mode, "since": since, "queries": queries}
            )
            if not apply:
                return preview(discovery_svc.plan_discover(ctx, params))
            return queued(runner.submit("discover", params.model_dump(mode="json")))

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def discover_runs(field: str | None = None, limit: int = 20) -> CallToolResult:
        """列出查新记录（新的在前），可按领域过滤。只读，不改库。"""
        return run(lambda: discovery_svc.list_runs(ctx, field=field, limit=limit))

    @server.tool(annotations=READ_ONLY)
    def discover_show(
        run_id: str, status: list[str] | None = None, category: str | None = None
    ) -> CallToolResult:
        """查看一次查新的概况与候选文献。只读，不改库。

        status 可多选：new、in_library、in_inbox、excluded、wanted、dismissed；
        category 按分类过滤。缺省返回全部候选。
        """

        def body() -> dict[str, Any]:
            hits = discovery_svc.list_hits(
                ctx,
                run_id,
                status=status,  # type: ignore[arg-type]  # 取值由服务层校验
                category=category,
            )
            return {"run": discovery_svc.get_run(ctx, run_id), "hits": hits}

        return run(body)

    @server.tool(annotations=ADDITIVE)
    def discover_export(run_id: str) -> CallToolResult:
        """把一次查新导出成 xlsx 与 summary.txt，返回它们在库里的路径（相对库根）与摘要。

        会在库的 exports/discovery/ 下写两个文件（可再生，同一次查新重复导出会覆盖）。
        """
        return run(lambda: export_paths(ctx, discovery_svc.export_run(ctx, run_id)))

    @server.tool(annotations=ADDITIVE)
    def discover_export_refs(
        run_id: str, format: Literal["ris", "bibtex"] = "ris", keys: list[str] | None = None
    ) -> CallToolResult:
        """把一次查新的候选导出成 RIS 或 BibTeX 文件（含摘要），给 Zotero/EndNote 读入。

        keys 取自 discover_show，缺省导出整次运行。文件写在库的 exports/discovery/ 下
        （可再生，同一次查新重复导出会覆盖），返回相对库根的路径。
        """

        def body() -> dict[str, str]:
            path = export_refs(ctx, run_id, format, keys)
            return {"path": path.resolve().relative_to(ctx.library.root.resolve()).as_posix()}

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def discover_watermarks() -> CallToolResult:
        """列出各领域的水位（上次扫描到哪一天）与修改历史。只读；改水位请用 CLI 或界面。"""
        return run(lambda: discovery_svc.watermarks(ctx))

    @server.tool(annotations=ONLINE)
    def wanted_add(
        run_id: str | None = None,
        keys: list[str] | None = None,
        dois: list[str] | None = None,
        field: str | None = None,
        citekey: str | None = None,
    ) -> CallToolResult:
        """把文献加进待下载清单。会改库（只新增清单行，可用 wanted_dismiss 撤销）。

        三选一：run_id + keys（勾选某次查新里的候选，keys 取自 discover_show），或 dois（一批 DOI；
        会查 Crossref 核实题名，查不到也照样加入并标"未核实"），或 citekey（为库内没有 PDF 的
        条目找 PDF：条目须有 DOI，下好后自动挂回该条目，citekey 不变）。
        field 贴 DOI 时可记下所属领域。
        已在库里（有 PDF 的）、inbox 里或清单里的会被跳过并说明原因。
        """

        def body() -> Any:
            if citekey:
                if dois or run_id or keys:
                    raise PaperNestError(
                        ErrorCode.INVALID_ARGUMENT, "citekey 不能与 run_id、keys、dois 同用"
                    )
                return wanted_svc.wanted_for_paper(ctx, citekey)
            if dois:
                if run_id or keys:
                    raise PaperNestError(
                        ErrorCode.INVALID_ARGUMENT, "请三选一：run_id + keys，或 dois，或 citekey"
                    )
                return wanted_svc.wanted_from_dois(ctx, dois, field=field)
            if not run_id or not keys:
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT, "请三选一：run_id + keys，或 dois，或 citekey"
                )
            return wanted_svc.wanted_from_hits(ctx, run_id, keys)

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def wanted_list(status: list[str] | None = None) -> CallToolResult:
        """列出待下载清单。status 可多选：wanted、downloading、downloaded、ingested、failed、
        dismissed；缺省全部。

        会先把已入库的条目回写成 ingested（只改清单状态，不动笔记与文件）。
        """
        return run(
            lambda: wanted_svc.list_wanted(ctx, status or None)  # type: ignore[arg-type]
        )

    @server.tool(annotations=ADDITIVE)
    def wanted_dismiss(
        ids: list[str] | None = None,
        run_id: str | None = None,
        keys: list[str] | None = None,
        reason: str = "",
    ) -> CallToolResult:
        """把清单条目标成"不要"（以后查新会据此标记，不再提示）。会改库，但可用 wanted_reset 复原。

        二选一：ids（清单编号），或 run_id + keys（直接对查新候选标"不要"，不必先进清单）。
        """

        def body() -> Any:
            if bool(ids) == bool(run_id or keys):
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "请二选一：ids，或 run_id + keys")
            if ids:
                return wanted_svc.dismiss(ctx, ids, reason)
            if not run_id or not keys:
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "run_id 与 keys 要一起给")
            return wanted_svc.dismiss_hits(ctx, run_id, keys, reason)

        return run(body)

    @server.tool(annotations=ADDITIVE)
    def wanted_reset(ids: list[str]) -> CallToolResult:
        """把失败或"不要"的清单条目放回待下载。会改库，可再用 wanted_dismiss 标回去。"""
        return run(lambda: wanted_svc.reset(ctx, ids))

    @server.tool(annotations=ONLINE)
    def acquire(
        wanted_ids: list[str] | None = None,
        routes: list[str] | None = None,
        no_ingest: bool = False,
        apply: bool = False,
    ) -> CallToolResult:
        """下载待下载清单里的文献。MCP 只允许开放获取（routes 缺省即 ["oa"]）；
        含 "institutional" 一律报 invalid_argument，机构下载只能由用户在界面或命令行发起。

        apply 缺省 false：只返回预览（每篇走哪条路线、预计耗时），不下载、不改库。
        apply=true 提交后台任务并立即返回 {job_id, status: "queued"}，之后用 job_wait 等待。
        wanted_ids 缺省为全部待下载条目。文件下到库的 inbox/；有新文件且已设置密钥时，
        下载任务结束后会自动再提交一个入库任务，其编号在下载结果的 ingest_job_id 里
        （no_ingest=true 则只下载不入库）。
        """

        def body() -> dict[str, Any]:
            chosen = routes or ["oa"]
            if "institutional" in chosen:
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, INSTITUTIONAL_REFUSAL)
            params = AcquireParams.model_validate(
                {"wanted_ids": wanted_ids or [], "routes": chosen, "ingest_after": not no_ingest}
            )
            if not apply:
                return preview(acquire_svc.plan_acquire(ctx, params))
            return queued(runner.submit("acquire", params.model_dump(mode="json")))

        return run(body)

    @server.tool(annotations=READ_ONLY)
    def acquire_status() -> CallToolResult:
        """下载相关状态：机构下载是否开启与可用、今日已用额度、开放获取下载数、清单各状态数量。

        只读，不改库。机构下载本身不能通过 MCP 发起。
        """
        return run(lambda: acquire_svc.acquire_status(ctx))
