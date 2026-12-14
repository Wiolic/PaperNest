"""MCP 服务器（规格 06 第 5 节）：stdio 传输，工具即规格第 2 节表格的 MCP 列。

官方 SDK 2.x：`FastMCP` 已改名 `mcp.server.mcpserver.MCPServer`。stdout 归协议，
日志只写 stderr 与库的 `.papernest/logs/mcp.log`。MCP 不提供写配置、词表、密钥、
切换库与执行命令的工具：agent 能改库内容（入库、裁决），不能改规则和凭据。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError, UnexpectedToolError
from mcp_types import CallToolResult, InputRequiredResult
from pydantic import ValidationError

from papernest import __version__
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.mcp import (
    tools_discovery,
    tools_export,
    tools_jobs,
    tools_knowledge,
    tools_maintenance,
    tools_read,
    tools_word,
    tools_write,
)
from papernest.interfaces.mcp.results import error_result
from papernest.services import papers as papers_service
from papernest.services import settings
from papernest.services.context import ServiceContext, remember_library, resolve_library_path
from papernest.services.jobs import JobRunner

# 白名单：测试与对照表据此断言工具集合，新增工具必须同时改规格第 2 节
TOOL_NAMES = (
    "library_info",
    "library_init",
    "paper_list",
    "paper_show",
    "paper_search",
    "paper_enrich",
    "export",
    "paper_delete",
    "paper_rename",
    "paper_merge",
    "trash_list",
    "cite",
    "topic_digest",
    "topic_draft",
    "topic_list",
    "topic_show",
    "topic_check",
    "topic_save",
    "topic_docx",
    "paper_regenerate",
    "perf_extract",
    "perf_query",
    "index_rebuild",
    "doctor",
    "ingest",
    "ingest_urls_plan",
    "ingest_urls_apply",
    "ingest_meta_plan",
    "ingest_meta_apply",
    "paper_attach_plan",
    "paper_attach_apply",
    "paper_clear_basis",
    "inbox_add",
    "inbox_list",
    "review_list",
    "review_show",
    "review_resolve",
    "job_list",
    "job_show",
    "job_cancel",
    "job_resume",
    "job_wait",
    "config_library_show",
    "profile_show",
    "vocab_show",
    "usage",
    "discover_fields",
    "discover",
    "discover_runs",
    "discover_show",
    "discover_export",
    "discover_export_refs",
    "discover_watermarks",
    "wanted_add",
    "wanted_list",
    "wanted_dismiss",
    "wanted_reset",
    "acquire",
    "acquire_status",
    "word_status",
    "word_styles",
    "word_insert",
    "word_refresh",
    "word_set_style",
    "word_autocite",
    "word_autocite_apply",
    "word_selection_target",
    "word_cite_selection",
    "word_cite_selection_apply",
    "word_plain",
    "word_upgrade_legacy",
)

INSTRUCTIONS = (
    "PaperNest 文献精读笔记库。典型流程：inbox_add 放入 PDF → ingest（先 apply=false 预览，"
    "再 apply=true 提交后台任务；网页用 ingest_urls_plan → ingest_urls_apply；"
    "只有题录没有 PDF 的条目用 "
    "ingest_meta_plan → ingest_meta_apply，之后 paper_attach_apply 或 wanted_add(citekey) 补 PDF）"
    "→ job_wait 等待 → "
    "review_list / review_resolve 处理待审核条目"
    " → paper_show 查看笔记。写论文时：cite 为一句话或一段文字找可引用的文献，"
    "topic_digest / topic_draft / topic_save 整理主题综述，perf_query 查性能数据。"
    "带 apply 的工具缺省只预览，不改库；会调用 LLM 的任务（cite、topic_draft、paper_regenerate、"
    "perf_extract）提交后台任务，用 job_wait 取结果，预览里写明预计调用次数。"
    "Word 引用：word_status 看文档；word_insert、word_refresh、word_set_style、"
    "word_autocite_apply、word_cite_selection_apply 会修改用户已打开的 Word 文档"
    "（可在 Word 里撤销）。"
)

_log = logging.getLogger(__name__)


class PaperNestServer(MCPServer):
    """SDK 自己产生的失败（未知工具、参数不符 schema）也按 {"error": {...}} 返回。"""

    papernest_ctx: ServiceContext | None = None

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        if self.papernest_ctx is not None:
            self.papernest_ctx.reload_vocab_if_changed()  # 同 REST：外部改了 vocab/ 要能看到
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError:
            _log.exception("工具 %s 内部错误", name)
            return error_result(ErrorCode.INTERNAL, "内部错误，详情见 .papernest/logs/mcp.log")
        except ToolError as e:
            cause = e.__cause__
            if isinstance(cause, ValidationError):
                # 只给出错字段与原因，不回显调用方传来的值
                errors = [
                    {"field": ".".join(str(p) for p in err["loc"]), "reason": err["msg"]}
                    for err in cause.errors(include_url=False, include_input=False)
                ]
                return error_result(
                    ErrorCode.INVALID_ARGUMENT,
                    f"工具 {name} 的参数不合法：{len(errors)} 处错误",
                    {"errors": errors},
                )
            return error_result(ErrorCode.INVALID_ARGUMENT, str(e), {"tool": name})


def build_server(ctx: ServiceContext, runner: JobRunner) -> MCPServer:
    """用已打开的上下文与任务执行器装配服务器（测试可注入 offline 上下文）。"""
    server = PaperNestServer(
        name="papernest", instructions=INSTRUCTIONS, version=__version__, log_level="WARNING"
    )
    server.papernest_ctx = ctx
    tools_read.register(server, ctx)
    tools_write.register(server, ctx, runner)
    tools_export.register(server, ctx)
    tools_maintenance.register(server, ctx)
    tools_knowledge.register(server, ctx, runner)
    tools_jobs.register(server, ctx, runner)
    tools_discovery.register(server, ctx, runner)
    tools_word.register(server, ctx, runner)
    _register_resources(server, ctx)
    return server


def _register_resources(server: MCPServer, ctx: ServiceContext) -> None:
    @server.resource("papernest://profile", mime_type="text/markdown", name="profile")
    def profile() -> str:
        """profile.md：课题背景。"""
        try:
            return settings.show_profile(ctx).text
        except PaperNestError as e:
            raise ResourceError(f"{e.code}: {e.message}") from e

    @server.resource("papernest://note/{citekey}", mime_type="text/markdown", name="note")
    def note(citekey: str) -> str:
        """一篇文献的笔记 Markdown 原文。"""
        try:
            return papers_service.read_note_text(ctx, citekey)
        except PaperNestError as e:
            raise ResourceError(f"{e.code}: {e.message}") from e


@contextmanager
def _file_log(ctx: ServiceContext) -> Iterator[None]:
    """把 papernest 的日志另写到库的 .papernest/logs/mcp.log；stderr 由 SDK 的根处理器负责。"""
    log_dir = ctx.library.state_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_dir / "mcp.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger = logging.getLogger("papernest")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        handler.close()


def serve_stdio(library: Path | None) -> None:
    """解析库、打开上下文与任务执行器，跑 stdio 服务；退出时按规格 3.3 收尾。"""
    root = resolve_library_path(library)

    def factory() -> ServiceContext:
        return ServiceContext.open(root, adapters="online")

    ctx = factory()
    try:
        runner = JobRunner(factory)
    except BaseException:
        ctx.close()
        raise
    try:
        remember_library(root)
        with _file_log(ctx):
            server = build_server(ctx, runner)
            _log.info("MCP 服务启动：%s", root)
            anyio.run(server.run_stdio_async)
            _log.info("MCP 服务退出")
    finally:
        runner.shutdown(wait=False)
        ctx.close()
