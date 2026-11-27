"""index rebuild。"""

from __future__ import annotations

import typer

from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services.papers import rebuild_index

index_app = typer.Typer(help="索引", no_args_is_help=True)


@index_app.command("rebuild")
def index_rebuild(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """丢弃并重建索引。"""
    with _guard(as_json), _context(ctx, library) as sc:
        report = rebuild_index(sc)

        def render() -> str:
            lines = [f"索引已重建：新增 {len(report.added)} 篇，解析失败 {len(report.errors)} 篇"]
            lines += [f"  {e.citekey}：{e.error}" for e in report.errors]
            return "\n".join(lines)

        _emit(report, as_json, render)


def register(app: typer.Typer) -> None:
    app.add_typer(index_app, name="index")
