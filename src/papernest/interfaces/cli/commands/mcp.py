"""mcp：以 stdio 方式启动 MCP 服务器（规格 06 第 5 节）。stdout 归协议，不得输出别的东西。"""

from __future__ import annotations

import typer

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.interfaces.cli.commands._common import LibraryOpt, _guard, _library_root


def mcp(ctx: typer.Context, library: LibraryOpt = None) -> None:
    """启动 MCP 服务器（stdio），让 Claude Code 等 agent 使用这个库。"""
    with _guard(False):
        try:
            from papernest.interfaces.mcp.server import serve_stdio
        except ImportError as e:
            raise PaperNestError(
                ErrorCode.NOT_SUPPORTED,
                "未安装 mcp 依赖：运行 `uv sync --extra mcp`（或 `uv sync --all-extras`）。",
            ) from e
        serve_stdio(_library_root(ctx, library))


def register(app: typer.Typer) -> None:
    app.command("mcp")(mcp)
