"""CLI 命令共用的选项类型与辅助函数。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.services.context import AdapterMode, ServiceContext

JsonOpt = Annotated[bool, typer.Option("--json", help="以 JSON 输出（stdout 只有一个 JSON 文档）")]
LibraryOpt = Annotated[
    Path | None,
    typer.Option("--library", help="文献库路径；缺省读环境变量 PAPERNEST_LIBRARY"),
]


def _dump(obj: Any) -> str:
    if isinstance(obj, BaseModel):
        obj = obj.model_dump(mode="json")
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _emit(obj: Any, as_json: bool, text: Callable[[], str]) -> None:
    typer.echo(_dump(obj) if as_json else text())


@contextmanager
def _guard(as_json: bool) -> Iterator[None]:
    """把可预期错误转成退出码 1 与统一的错误输出。"""
    try:
        yield
    except PaperNestError as e:
        if as_json:
            typer.echo(
                _dump({"error": {"code": e.code, "message": e.message, "details": e.details}})
            )
        else:
            typer.echo(f"错误：{e.message}", err=True)
        raise typer.Exit(1) from e


def _library_root(ctx: typer.Context, local: Path | None) -> Path:
    obj: dict[str, Any] = ctx.obj or {}
    root = local or obj.get("library") or os.environ.get("PAPERNEST_LIBRARY")
    if not root:
        raise PaperNestError(
            ErrorCode.LIBRARY_NOT_FOUND,
            "未指定文献库：请用 --library <路径> 或设置环境变量 PAPERNEST_LIBRARY。",
        )
    return Path(root)


@contextmanager
def _context(
    ctx: typer.Context, local: Path | None, adapters: AdapterMode = "none"
) -> Iterator[ServiceContext]:
    sc = ServiceContext.open(_library_root(ctx, local), adapters=adapters)
    try:
        yield sc
    finally:
        sc.close()
