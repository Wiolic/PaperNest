"""MCP 测试环境：offline 上下文 + JobRunner + SDK 内存客户端。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult

from papernest.interfaces.mcp.server import build_server
from papernest.services.context import ServiceContext
from papernest.services.jobs import JobRunner


@dataclass
class McpEnv:
    root: Path
    ctx: ServiceContext
    runner: JobRunner
    server: MCPServer

    def run(self, fn: Callable[[Client], Awaitable[Any]]) -> Any:
        """开一个内存会话跑一段异步脚本；同步测试里用。"""

        async def go() -> Any:
            async with Client(self.server) as client:
                return await fn(client)

        return asyncio.run(go())

    def call(self, tool: str, /, **args: Any) -> CallToolResult:
        async def one(client: Client) -> CallToolResult:
            return await client.call_tool(tool, args)

        return self.run(one)  # type: ignore[no-any-return]

    def ok(self, tool: str, /, **args: Any) -> dict[str, Any]:
        res = self.call(tool, **args)
        assert not res.is_error, res.content
        assert isinstance(res.structured_content, dict)
        return res.structured_content

    def err(self, tool: str, /, **args: Any) -> dict[str, Any]:
        res = self.call(tool, **args)
        assert res.is_error, res.structured_content
        body = res.structured_content
        assert isinstance(body, dict) and set(body) == {"error"}
        assert set(body["error"]) == {"code", "message", "details"}
        # 文本内容与结构化内容一致
        assert json.loads(res.content[0].text) == body  # type: ignore[union-attr]
        return body["error"]  # type: ignore[no-any-return]


def make_env(root: Path) -> McpEnv:
    def factory() -> ServiceContext:
        return ServiceContext.open(root, adapters="offline")

    ctx = factory()
    runner = JobRunner(factory)
    return McpEnv(root, ctx, runner, build_server(ctx, runner))


def library_digest(root: Path) -> dict[str, str]:
    """库内全部文件的内容摘要（不含 .papernest：索引、状态库、日志是可再生的派生数据）。"""
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and not rel.startswith(".papernest/"):
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out
