"""CLI 命令包：每个主题一个模块，各自提供 register(app)。"""

from __future__ import annotations

import typer

from papernest.interfaces.cli.commands import (
    acquire,
    cite,
    config,
    debug,
    discover,
    doctor,
    export,
    index,
    ingest,
    job,
    library,
    mcp,
    migrate,
    paper,
    perf,
    serve,
    topic,
    trash,
    usage,
    vocab,
    word,
)


def register(app: typer.Typer) -> None:
    for module in (
        library,
        paper,
        index,
        doctor,
        export,
        migrate,
        config,
        debug,
        usage,
        ingest,
        job,
        vocab,
        trash,
        cite,
        topic,
        perf,
        discover,
        acquire,
        serve,
        mcp,
        word,
    ):
        module.register(app)
