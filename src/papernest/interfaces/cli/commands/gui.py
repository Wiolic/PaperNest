"""gui：打开桌面界面（PySide6，阶段 10c）。"""

from __future__ import annotations

import typer

from papernest.interfaces.cli.commands._common import LibraryOpt


def gui(ctx: typer.Context, library: LibraryOpt = None) -> None:
    """打开桌面界面（需要 `uv sync --extra gui`）。"""
    from papernest.interfaces.gui import launch

    root = library or (ctx.obj or {}).get("library")
    raise typer.Exit(launch(root))


def register(app: typer.Typer) -> None:
    app.command(name="gui")(gui)
