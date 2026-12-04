"""trash list / restore：回收区（只提供查看与恢复；永久删除留给用户在文件管理器里做）。"""

from __future__ import annotations

from typing import Annotated

import typer

from papernest.interfaces.cli.commands import _maintenance as mrender
from papernest.interfaces.cli.commands._common import JsonOpt, LibraryOpt, _context, _emit, _guard
from papernest.services import maintenance as mt
from papernest.services import maintenance_ops as ops

trash_app = typer.Typer(help="回收区", no_args_is_help=True)


@trash_app.command("list")
def trash_list(ctx: typer.Context, library: LibraryOpt = None, as_json: JsonOpt = False) -> None:
    """列出回收区里的条目。"""
    with _guard(as_json), _context(ctx, library) as sc:
        entries = mt.list_trash(sc)
        _emit(
            [e.model_dump(mode="json") for e in entries],
            as_json,
            lambda: mrender.trash_lines(entries),
        )


@trash_app.command("restore")
def trash_restore(
    ctx: typer.Context,
    trash_id: Annotated[str, typer.Argument(help="回收条目编号（trash list 里看）")],
    apply: Annotated[bool, typer.Option("--apply", help="真正恢复；缺省只输出预览")] = False,
    library: LibraryOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """把回收条目恢复到原位置（目标已存在的文件不覆盖，缺省只预览）。"""
    with _guard(as_json), _context(ctx, library) as sc:
        req = ops.RestoreRequest(trash_id=trash_id)
        plan = ops.plan_restore_request(sc, req)
        result = ops.apply_restore_request(sc, req) if apply else None
        mrender.emit_op(
            plan,
            result,
            as_json,
            mrender.restore_lines(plan),
            mrender.restore_result_lines(result) if result else [],
        )


def register(app: typer.Typer) -> None:
    app.add_typer(trash_app, name="trash")
