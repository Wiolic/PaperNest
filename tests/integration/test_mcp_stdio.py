"""`papernest mcp` 作为真实子进程经 stdio 跑一遍：命令已挂上、stdout 只有协议、日志写进库。"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from typer.testing import CliRunner

from papernest.interfaces.cli.main import app


def test_mcp_command_registered() -> None:
    # CI 上 rich 会输出 ANSI 样式码，把 "--library" 拆开；去掉样式码再比对
    res = CliRunner().invoke(app, ["mcp", "--help"], env={"NO_COLOR": "1", "COLUMNS": "200"})
    plain = re.sub(r"\x1b\[[0-9;]*m", "", res.output)
    assert res.exit_code == 0 and "--library" in plain


def test_stdio_roundtrip(small_lib_path: Path, tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-c",
            "from papernest.interfaces.cli.main import app; app()",
            "mcp",
            "--library",
            str(small_lib_path),
        ],
        env={"PAPERNEST_CONFIG_DIR": str(tmp_path / "cfg"), "PATH": os.environ.get("PATH", "")},
    )

    async def go() -> tuple[int, int]:
        async with Client(params) as client:
            tools = await client.list_tools()
            info = await client.call_tool("library_info", {})
            assert not info.is_error and info.structured_content is not None
            return len(tools.tools), info.structured_content["papers"]

    n_tools, papers = asyncio.run(asyncio.wait_for(go(), 60))
    assert n_tools == 60 and papers == 12
    assert (small_lib_path / ".papernest" / "logs" / "mcp.log").is_file()


def test_missing_library_is_clean_error(tmp_path: Path) -> None:
    res = CliRunner().invoke(app, ["mcp", "--library", str(tmp_path / "nope")])
    assert res.exit_code == 1
