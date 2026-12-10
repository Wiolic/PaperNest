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
    gui,
    index,
    ingest,
    job,
    library,
    mcp,
    migrate,
    paper,
    paper_edit,
    perf,
    serve,
    tag,
    topic,
    trash,
    triage,
    usage,
    vocab,
    word,
)


def register(app: typer.Typer) -> None:
    for module in (
        library,
        paper,
        paper_edit,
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
        tag,
        triage,
        trash,
        cite,
        topic,
        perf,
        discover,
        acquire,
        serve,
        gui,
        mcp,
        word,
    ):
        module.register(app)
