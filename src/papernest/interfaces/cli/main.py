from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from papernest import __version__
from papernest.interfaces.cli import commands


def ensure_safe_output() -> None:
    """stdout/stderr 的编码装不下某些字符（GBK 管道遇 U+2011 等）时用 ? 代替，不要崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")


ensure_safe_output()

app = typer.Typer(help="PaperNest：文献精读笔记库", no_args_is_help=True, add_completion=False)


@app.callback()
def _root(
    ctx: typer.Context,
    library: Annotated[
        Path | None,
        typer.Option(
            "--library", help="文献库路径；缺省读环境变量 PAPERNEST_LIBRARY 与用户配置的默认库"
        ),
    ] = None,
) -> None:
    ctx.obj = {"library": library}


commands.register(app)


@app.command()
def version(
    as_json: Annotated[bool, typer.Option("--json", help="以 JSON 输出")] = False,
) -> None:
    """显示版本号。"""
    if as_json:
        typer.echo(json.dumps({"version": __version__}))
    else:
        typer.echo(f"PaperNest {__version__}")
