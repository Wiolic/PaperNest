"""CLI 命令包：每个主题一个模块，各自提供 register(app)。"""

from __future__ import annotations

import typer

from papernest.interfaces.cli.commands import (
    config,
    debug,
    doctor,
    index,
    ingest,
    job,
    library,
    mcp,
    migrate,
    paper,
    serve,
    usage,
    vocab,
)


def register(app: typer.Typer) -> None:
    for module in (
        library,
        paper,
        index,
        doctor,
        migrate,
        config,
        debug,
        usage,
        ingest,
        job,
        vocab,
        serve,
        mcp,
    ):
        module.register(app)
