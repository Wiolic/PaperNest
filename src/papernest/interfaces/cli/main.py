from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from papernest import __version__
from papernest.interfaces.cli import commands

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
